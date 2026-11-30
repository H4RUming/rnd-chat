"""설정 파일(config.toml)의 [[users]] 항목 하나를 고쳐 쓴다(관리자 계정의 비밀번호·메일·패스키 전용 설정).

설정 파일에는 주석과 다른 비밀값(메일 계정 등)이 함께 있으므로 파일을 통째로 다시 만들지 않고, 그 계정 항목 안의 해당 줄만
바꾸거나 더하거나 지운다. 고친 결과를 다시 읽어 보고 값이 맞을 때만 바꿔 넣으며(임시 파일 → 이름 바꾸기), 바꾸기 전 파일은
같은 폴더의 `<이름>.bak` 에 한 벌 남긴다. 두 파일 모두 서버를 돌리는 계정만 읽을 수 있게(600) 둔다.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import tomllib
from typing import Any

_HEADER = re.compile(r'^\s*\[')
_KEY = re.compile(r'^\s*([A-Za-z0-9_-]+)\s*=')
_USERS = re.compile(r'^\s*\[\[\s*users\s*\]\]\s*(#.*)?$')


class ConfigError(ValueError):
    pass


def _literal(value: Any) -> str:
    if isinstance(value, bool):
        return 'true' if value else 'false'
    text = str(value)
    if any(ord(char) < 0x20 for char in text):
        raise ConfigError('설정 값에 줄바꿈 같은 제어 문자를 넣을 수 없습니다')
    return '"' + text.replace('\\', '\\\\').replace('"', '\\"') + '"'


def _blocks(lines: list[str]) -> list[tuple[int, int]]:
    """[[users]] 항목마다 (시작 줄, 끝 줄 다음) 범위."""
    found, start = [], None
    for number, line in enumerate(lines):
        if _HEADER.match(line):
            if start is not None:
                found.append((start, number))
                start = None
            if _USERS.match(line):
                start = number
    if start is not None:
        found.append((start, len(lines)))
    return found


def set_user(path: str | os.PathLike, name: str, values: dict[str, Any]) -> None:
    """name 계정 항목의 값들을 바꾼다. 값이 None 이면 그 줄을 지운다."""
    path = Path(path)
    original = path.read_text(encoding='utf-8')
    lines = original.splitlines(keepends=True)
    block = None
    for start, end in _blocks(lines):
        if any((match := _KEY.match(line)) and match.group(1) == 'name' and tomllib.loads(line).get('name') == name for line in lines[start:end]):
            block = (start, end)
            break
    if block is None:
        raise ConfigError(f'설정 파일에 {name} 계정 항목이 없습니다')
    start, end = block
    body = lines[start + 1:end]
    while body and not body[-1].strip():                 # 항목 뒤의 빈 줄은 그대로 뒤에 둔다
        body.pop()
    tail = lines[start + 1 + len(body):end]
    if body and not body[-1].endswith('\n'):            # 파일 끝에 줄바꿈이 없던 경우(뒤에 줄을 넣을 수 있게)
        body[-1] += '\n'
    for key, value in values.items():
        at = next((index for index, line in enumerate(body) if (match := _KEY.match(line)) and match.group(1) == key), None)
        if value is None:
            if at is not None:
                body.pop(at)
        elif at is not None:
            body[at] = f'{key} = {_literal(value)}\n'
        else:                                            # 마지막 값 바로 뒤에 넣는다(다음 표 앞에 붙은 주석 뒤로 가지 않게)
            last = max((index for index, line in enumerate(body) if _KEY.match(line)), default=-1)
            body.insert(last + 1, f'{key} = {_literal(value)}\n')
    updated = ''.join(lines[:start + 1] + body + tail + lines[end:])
    try:
        entry = next(user for user in tomllib.loads(updated).get('users', []) if user.get('name') == name)
    except (tomllib.TOMLDecodeError, StopIteration) as exc:
        raise ConfigError('고친 설정 파일을 다시 읽지 못했습니다') from exc
    if any(entry.get(key) != value for key, value in values.items()):
        raise ConfigError('고친 설정 파일의 값이 맞지 않습니다')
    backup = path.with_name(path.name + '.bak')
    backup.write_text(original, encoding='utf-8')
    backup.chmod(0o600)
    temporary = path.with_name(path.name + '.tmp')
    with open(temporary, 'w', encoding='utf-8') as handle:
        handle.write(updated)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.chmod(0o600)
    os.replace(temporary, path)
