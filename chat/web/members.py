"""계정을 만들고 고치고 지우는 일. 가입·계정 설정·관리 화면·재설정이 함께 쓴다(화면마다 다른 부분은 각 파일에).

설정 파일에 적힌 계정(관리자)은 설정 파일을 고쳐 쓰고(write_config), 가입으로 생긴 계정은 저장소를 고친다.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path
import re
import secrets
import shlex
import sqlite3
import sys
import time
from typing import Any

from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .. import configfile, mailer
from . import guard
from .site import Site

log = logging.getLogger('rnd-chat')

SIGNUP_NAME = re.compile(r'[A-Za-z0-9가-힣][A-Za-z0-9가-힣._-]{1,31}')
SIGNUP_EMAIL = re.compile(r'[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+')
MIN_PASSWORD = 8
CODE_SECONDS, RESET_SECONDS, PASSKEY_SECONDS = 600, 1800, 300      # 메일 확인 코드, 비밀번호 재설정 링크, 패스키 확인의 유효 시간


def masked(address: str) -> str:
    name, _, domain = address.partition('@')
    return f'{name[:2]}***@{domain}' if domain else ''


def account_commands(site: Site, name: str) -> list[str]:
    """이 서버에서 그 신청을 터미널로 승인·거절하는 명령(관리자에게 보내는 메일에 싣는다). 아이디는 가입할 때 글자를 가려 받아 그대로 써도 된다."""
    root = Path(__file__).resolve().parent.parent.parent          # 저장소 폴더
    python = Path(sys.executable)
    program = shlex.quote(str(python.relative_to(root)) if python.is_relative_to(root) else str(python))
    elsewhere = f' --config {shlex.quote(site.settings.config)}' if site.settings.config and Path(site.settings.config) != root / 'config.toml' else ''
    return [f'cd {shlex.quote(str(root))} && {program} -m chat.accounts{elsewhere} {action} {name}' for action in ('approve', 'reject')]


def adopt(site: Site, name: str) -> None:
    """터미널에서 승인한 계정(python -m chat.accounts approve)을, 그 사람이 로그인할 때 서버가 알아보게 한다."""
    if site.database is None or site.users.taken(name):
        return
    account = next((entry for entry in site.database.accounts('active') if entry['name'] == name), None)
    if account is not None and site.users.add(account['name'], account['password_hash']):
        site.emails.setdefault(account['name'], account['email'])


def notice_task(site: Site, to: str, subject: str, page: str, plain: str) -> BackgroundTask | None:
    """알림 메일을 응답을 보낸 뒤에 보낸다. 못 보내도 신청·승인은 그대로다(화면에서 볼 수 있다)."""
    if not (to and site.settings.mail.username):
        return None

    async def deliver() -> None:
        try:
            await asyncio.to_thread(mailer.send, site.settings.mail, to, subject, page, plain)
        except Exception as exc:
            log.warning('notice mail failed subject=%r: %s', subject, type(exc).__name__)
    return BackgroundTask(deliver)


def register(site: Site, entry: dict[str, Any], now: float, ip: str, verified: bool = True) -> Response:
    """신청을 저장소에 남기고(검토 대기) 관리자에게 알린다."""
    name, email = entry['name'], entry['email']
    known = site.database.accounts()
    if sum(account['status'] == 'pending' for account in known) >= site.settings.signup.max_pending:
        return JSONResponse({'error': '지금은 신청을 받을 수 없습니다. 잠시 뒤 다시 해 보거나 관리자에게 문의해 주세요.'}, status_code=429)
    try:
        if site.users.taken(name) or name.casefold() in {account['name'].casefold() for account in known}:
            raise sqlite3.IntegrityError
        site.database.add_account(name, email, entry['hash'], now, verified=now if verified else 0)
    except sqlite3.IntegrityError:                       # 그사이 같은 아이디로 신청이 들어왔다
        return JSONResponse({'error': '이미 쓰이고 있는 아이디입니다.', 'field': 'username'}, status_code=409)
    log.info('signup asked name=%r ip=%s verified=%s', name, ip, verified)
    approve, reject = account_commands(site, name)
    page, plain = mailer.notice(
        '가입 신청이 들어왔습니다', [('아이디', name), ('메일', email + (' (확인됨)' if verified else '')), ('신청한 때', time.strftime('%Y-%m-%d %H:%M', time.localtime(now)))],
        f'{site.briefing.app_url}/?view=accounts' if site.briefing.app_url else '', '검토하러 가기',
        guide=[('화면에서 등록하기', [f'{site.settings.signup.admin} 계정으로 로그인합니다.', '왼쪽 메뉴의 "계정"을 엽니다.', f'"{name}" 줄에서 승인 또는 거절을 누릅니다.'], []),
               ('서버 터미널에서 등록하기', ['서버에 접속해 아래 명령을 그대로 실행합니다. 서버를 다시 띄울 필요는 없습니다.'], [approve, reject]),
               ('알아 둘 것', ['승인하면 그 아이디로 바로 로그인할 수 있고, 신청한 사람에게 승인 메일이 갑니다.',
                             '거절하면 신청이 지워지고, 신청한 사람에게는 알리지 않습니다.',
                             '이미 등록한 계정을 지우는 일은 화면의 "계정" 메뉴에서만 됩니다(그 계정의 대화와 문서도 함께 지워집니다).'], [])])
    return JSONResponse({'ok': True}, background=notice_task(site, site.settings.signup.notify or site.emails.get(site.settings.signup.admin, ''), f'가입 신청: {name}', page, plain))


def resettable(site: Site, user: str = '') -> bool:
    """비밀번호를 메일로 재설정할 수 있는지. 패스키로만 들어오는 계정은 메일만으로 비밀번호를 되살릴 수 없게 막는다."""
    if user and user in site.users.configured and not site.settings.config:      # 고쳐 쓸 설정 파일이 없다
        return False
    return bool(site.settings.mail.username and (site.database is not None or not user)) and (not user or (bool(site.emails.get(user)) and user not in site.users.passkey_only))


def registered(site: Site, user: str) -> dict[str, Any] | None:
    return next((entry for entry in site.database.accounts() if entry['name'] == user), None) if site.database is not None else None


def write_config(site: Site, user: str, values: dict[str, Any]) -> None:
    if not site.settings.config:
        raise configfile.ConfigError('설정 파일 없이 띄운 서버라 바꿀 수 없습니다')
    configfile.set_user(site.settings.config, user, values)
    for entry in site.settings.users:                    # 서버가 들고 있는 설정 값도 맞춘다(다시 띄우지 않아도 되게)
        if isinstance(entry, dict) and entry.get('name') == user:
            for key, value in values.items():
                if value is None:
                    entry.pop(key, None)
                else:
                    entry[key] = value


def save_password(site: Site, user: str, hashed: str) -> None:
    if user in site.users.configured:
        write_config(site, user, {'password_hash': hashed, 'password': None})
    else:
        site.database.set_account(user, password_hash=hashed)
    site.users.set_hash(user, hashed)
    site.sessions.drop_user(user)                        # 다른 곳의 로그인은 모두 끊는다(바꾼 사람에게는 새 로그인을 준다)
    for key in [key for key, entry in site.reset_tokens.items() if entry['user'] == user]:
        site.reset_tokens.pop(key, None)


def save_email(site: Site, user: str, address: str) -> None:
    if user in site.users.configured:
        write_config(site, user, {'email': address})
    else:
        site.database.set_account(user, email=address, verified=time.time())
    site.emails[user] = address


def password_problem(user: str, password: str) -> str:
    if not MIN_PASSWORD <= len(password) <= 256 or password.casefold() == user.casefold():
        return f'비밀번호는 {MIN_PASSWORD}자 이상이고 아이디와 달라야 합니다.'
    return ''


def remove_account(site: Site, name: str) -> None:
    """가입으로 생긴 계정을 지운다: 로그인도, 남긴 것도 모두(같은 아이디로 다시 가입한 사람이 물려받지 않게)."""
    site.database.delete_account(name)
    site.users.remove(name)
    site.emails.pop(name, None)
    site.sessions.drop_user(name)
    for answer in site.runs.running(name):               # 만들던 답이 지운 계정의 대화를 되살리지 않게
        if answer.task is not None:
            answer.task.cancel()
    site.conversations.purge(name)
    site.store.purge(name)
    site.database.forget(name)
    site.checklists.forget(name)
    site.email_codes.pop(name, None)                     # 보내 둔 확인 코드·재설정 링크도(같은 아이디로 다시 가입한 사람이 쓰지 못하게)
    for key in [key for key, entry in site.reset_tokens.items() if entry['user'] == name]:
        site.reset_tokens.pop(key, None)


def reset_link(site: Site, user: str, request: Request) -> BackgroundTask | None:
    base = site.briefing.app_url or ('' if any('*' in host for host in site.settings.web.allowed_hosts) else guard.relying_party(request)[1])
    if not base:
        log.warning('password reset link skipped: app_url empty and allowed_hosts contains wildcard')
        return None
    token = secrets.token_urlsafe(32)
    for key in [key for key, entry in site.reset_tokens.items() if entry['until'] < time.time()]:
        site.reset_tokens.pop(key, None)
    site.reset_tokens[hashlib.sha256(token.encode()).hexdigest()] = {'user': user, 'until': time.time() + RESET_SECONDS}
    page, plain = mailer.notice('비밀번호 재설정', [('아이디', user), ('유효 시간', f'{RESET_SECONDS // 60}분')], f'{base}/reset?token={token}', '새 비밀번호 정하기')
    return notice_task(site, site.emails[user], '비밀번호 재설정', page, plain)
