"""에이전트에게 맡긴 일: 사용자가 에이전트와의 대화에서 말로 맡기면 적어 두고, 정해진 요일·시각에 찾아서 그 대화에 올린다.

- 일은 사용자가 맡기거나(에이전트가 save_task 를 부른다) 화면에서 고칠 때, 그리고 첫 만남(start)에서 데일리 보고를 만들 때만 생긴다.
- 일 하나: 제목(title), 무엇을 찾아 정리할지(what), 요일(days)과 시각(time), 알릴 조건(notify: 항상 | 새 것이 있을 때만),
  메일로도 보낼지(mail), 멈춰 둘지(paused). 그 밖에 실행 기록(last, last_ok)과 지난 실행에서 보여 준 자료 주소(seen)를 함께 둔다.
- 한 번만 하는 일(date): 그날 정한 시각에 한 번 하고 목록에서 빠진다(결과는 대화에 남는다). 예: 마감 사흘 전에 알려 주기.
- 데일리 보고(kind 'daily'): 계정마다 하나. 새 소식이 없는 날에도 매일 보고를 써서 메일로 보낸다. topics 는 챙겨 보는 분야·주제
  (사용자가 고른 것과, 보통 대화에서 자주 물은 것을 에이전트가 스스로 더한 것).
- "새 것이 있을 때만"은 두 가지로 가린다: 모델이 새 소식이 없다고 답했거나, 답이 가리킨 자료가 모두 지난 실행에서 이미 보여 준 것일 때 알리지 않는다.
- 메모: 에이전트가 사용자의 취향·사정을 적어 두는 짧은 글들(save_note). 일을 할 때마다, 에이전트와 이야기할 때마다 읽는다. 사용자가 화면에서 보고 고치고 지울 수 있다.
- 오늘: 그날 올라온 결과를 카드로 간추린 것(headline)과 사용자의 반응(좋아요·별로예요, 다음 실행에 반영).
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
import json
import re
import secrets
import time
from typing import Any, Awaitable, Callable

from . import interests, mailer
from .tools import ToolResult

DAYS = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')
DAY_NAMES = dict(zip(DAYS, '월화수목금토일'))
_DAY_WORDS = {**{name: key for key, name in DAY_NAMES.items()}, **{f'{name}요일': key for key, name in DAY_NAMES.items()},
              'monday': 'mon', 'tuesday': 'tue', 'wednesday': 'wed', 'thursday': 'thu', 'friday': 'fri', 'saturday': 'sat', 'sunday': 'sun'}
NOTIFY = ('always', 'new')
QUIET = '새 소식 없음'
MAX_SEEN = 3000                  # 일 하나가 기억하는 "이미 보여 준 자료" 수
STATE = ('last', 'last_now', 'last_ok', 'seen', 'created', 'feedback', 'added')      # 실행하면서 붙는 값(모델이 고치는 값이 아니다)
# added: 데일리 보고의 topics 가운데 에이전트가 스스로 더한 것(화면에 표시한다). 모델은 save_task 로 이 값을 바꾸지 못한다
MAX_NOTES, NOTE_CHARS = 30, 200  # 메모의 수와 길이
REACTIONS = {'up': '좋았다', 'down': '별로였다'}
DAILY, DAILY_TITLE = 'daily', '데일리 보고'
NOTICE_COLUMNS = ('공고명', '지역', '신청 마감', '사업 내용', '준비할 것', '내 조건')      # 데일리 보고의 공고 표(메일은 이것을 공고마다 카드로 싣는다).
# 8라운드: "내용 요약" → "사업 내용"(제목만으로는 무슨 사업인지 모른다는 사용자 의견). 메일·화면은 칸을 머리글 이름으로 찾아 옛 보고도 읽는다
# 신청 대상은 칸으로 두지 않는다(받는 공고가 이미 사용자에게 맞춘 것이라, 판정을 가르는 조건만 내 조건의 이유에 적는다)
NOTICE_HEADER = '| ' + ' | '.join(NOTICE_COLUMNS) + ' |'
MAX_TOPICS, TOPIC_CHARS = interests.MAX_TAGS, interests.TAG_CHARS      # 데일리 보고가 챙겨 보는 주제의 수와 길이(= 내 정보의 관심 분야 태그)

SPECS = [
    {'type': 'function', 'function': {
        'name': 'save_task',
        'description': '''사용자가 계속 챙겨 달라고 맡긴 일을 저장하거나(새로 맡길 때는 task_id 없이), 이미 맡긴 일을 고친다(task_id 를 준다).
저장해 두면 정해진 요일·시각마다 그 일을 해서 이 대화에 결과를 올린다. "매일 알려줘", "새로 뜨면 알려줘", "매주 월요일에 정리해줘" 같은 말에 쓴다.
"마감 사흘 전에 알려줘", "12월 3일에 다시 챙겨줘"처럼 정한 날에 한 번만 해 달라는 말에는 date 를 주어 저장한다(그날 한 번 하고 목록에서 빠진다).
지금 한 번만 찾아 달라는 말에는 쓰지 않고 그 자리에서 찾아 답한다.

- title: 목록에 보일 짧은 이름(예: "강원 드론 지원사업").
- what: 그때마다 할 일을 그것만 읽고도 할 수 있게 구체적으로 적는다. 무엇을(공고인지 과제인지), 어떤 조건으로(지역·대상·분야),
  어떻게 정리할지(빼 달라고 한 것, 꼭 넣어 달라고 한 것)를 사용자가 말한 대로 담는다. 말하지 않은 조건을 지어내지 않는다.
  사용자가 목록에서 읽는 글이므로 도구 이름이나 검색 인자(query=… 같은 것)는 적지 않고 보통 말로 적는다.
- days: 하는 요일. ["mon","thu"] 처럼 준다. 매일이면 생략하거나 빈 목록, 평일이면 ["mon","tue","wed","thu","fri"].
- date: 한 번만 하는 날 "YYYY-MM-DD"(오늘이거나 그 뒤). 주면 days 는 쓰지 않는다. 마감 알림이면 what 에 어느 공고의 마감인지(이름·마감일)를 적는다.
- time: 하는 시각 "HH:MM"(24시간). 사용자가 말하지 않았으면 생략한다(기본 시각이 쓰인다).
- notify: "always" 면 할 때마다 결과를 올리고, "new" 면 새로 올라온 것이 있을 때만 올린다. "새로 뜨면", "변동 있으면" 같은 말이면 "new".
- mail: 결과를 메일로도 보낼지. 사용자가 메일로 받겠다고 했을 때만 true.
- paused: 잠시 멈춰 달라고 하면 true, 다시 해 달라고 하면 false.
- topics: 데일리 보고에서만 쓴다. 챙겨 볼 분야·주제의 전체 목록(예: ["인공지능", "드론 실증"]). 사용자의 관심 분야(내 정보의 태그)와 같은 것이라
  고치면 관심 분야도 함께 바뀐다. 사용자가 주제를 더하거나 빼 달라고 하면 지금 목록에 반영한 전체를 준다.
고칠 때는 바꿀 값만 주면 나머지는 그대로 남는다. 사용자가 결과를 보고 "이건 빼줘", "더 자세히" 라고 하면 그 일의 what 을 고쳐 저장한다.''',
        'parameters': {'type': 'object', 'properties': {
            'task_id': {'type': 'string', 'description': '고칠 일의 id(새로 맡길 때는 생략)'},
            'title': {'type': 'string'}, 'what': {'type': 'string'},
            'days': {'type': 'array', 'items': {'type': 'string', 'enum': list(DAYS)}},
            'date': {'type': 'string', 'description': '한 번만 하는 날 "YYYY-MM-DD"'},
            'time': {'type': 'string', 'description': '"HH:MM"'}, 'notify': {'type': 'string', 'enum': list(NOTIFY)},
            'mail': {'type': 'boolean'}, 'paused': {'type': 'boolean'},
            'topics': {'type': 'array', 'items': {'type': 'string'}, 'description': '데일리 보고가 챙겨 볼 분야·주제(데일리 보고에서만)'}}}}},
    {'type': 'function', 'function': {
        'name': 'delete_task',
        'description': '맡긴 일을 지운다. 사용자가 그 일을 더 하지 말라고(그만, 삭제, 취소) 했을 때만 쓴다. 잠시 멈추는 것은 save_task 의 paused 로 한다.',
        'parameters': {'type': 'object', 'properties': {'task_id': {'type': 'string'}}, 'required': ['task_id']}}},
]
RUN_SPECS = [
    {'type': 'function', 'function': {
        'name': 'run_task_now',
        'description': '''맡아 둔 일을 정해진 때를 기다리지 않고 지금 한 번 한다. 결과는 몇 분 뒤 이 대화에 올라오고, 메일을 받을 수 있는 계정이면 메일로도 간다.
"데일리 보고 어떻게 오는지 메일로 보내줘", "그 일 지금 한 번 돌려 봐" 같은 말에 쓴다. 이 도구는 시작만 하고 바로 돌아오므로,
결과를 지어내지 말고 곧 이 대화와 메일로 온다고만 알린다.''',
        'parameters': {'type': 'object', 'properties': {'task_id': {'type': 'string'}}, 'required': ['task_id']}}},
]
NOTE_SPECS = [
    {'type': 'function', 'function': {
        'name': 'save_note',
        'description': '''사용자에 대해 앞으로도 계속 기억해 둘 것을 메모로 적는다(note_id 를 주면 그 메모를 고친다). 메모는 맡긴 일을 할 때마다, 이 대화에서 답할 때마다 읽힌다.
적을 것: 사용자의 사정(지역, 업종·기업 규모, 하는 일), 늘 빼 달라거나 꼭 넣어 달라는 것, 결과를 정리하는 방식에 대한 취향. 사용자가 그렇게 말했을 때만 적는다.
적지 않을 것: 한 가지 일에만 해당하는 조건(그 일의 what 을 고친다), 한 번 묻고 만 질문, 짐작한 것, 주민번호·비밀번호 같은 민감한 정보.
한 메모에는 한 가지만, 사용자가 읽어도 되게 사실대로 짧게 적는다(예: "경기도 화성의 제조 중소기업", "마감이 지난 공고는 보여 주지 않는다").''',
        'parameters': {'type': 'object', 'properties': {'text': {'type': 'string'}, 'note_id': {'type': 'string', 'description': '고칠 메모의 id(새로 적을 때는 생략)'}},
                       'required': ['text']}}},
    {'type': 'function', 'function': {
        'name': 'delete_note',
        'description': '적어 둔 메모를 지운다. 사용자가 그 내용이 더는 맞지 않다고 하거나 잊어 달라고 했을 때 쓴다.',
        'parameters': {'type': 'object', 'properties': {'note_id': {'type': 'string'}}, 'required': ['note_id']}}},
]
NAMES = tuple(spec['function']['name'] for spec in SPECS + RUN_SPECS + NOTE_SPECS)


class TaskError(ValueError):
    """맡긴 일을 받아들일 수 없을 때. 메시지는 모델(또는 화면)에 그대로 돌려준다."""


def _days(value: Any) -> list[str]:
    if value in (None, '', 'daily', 'everyday', '매일'):
        return []
    if value in ('weekdays', '평일'):
        return list(DAYS[:5])
    if isinstance(value, str):
        value = re.split(r'[\s,·/]+', value.strip())
    if not isinstance(value, list):
        raise TaskError('days 는 ["mon","thu"] 같은 요일 목록이어야 합니다')
    wanted = set()
    for entry in value:
        key = _DAY_WORDS.get(str(entry).strip().lower(), str(entry).strip().lower()[:3])
        if key not in DAYS:
            raise TaskError(f'days 에 모르는 요일이 있습니다: {entry}. mon tue wed thu fri sat sun 가운데서 씁니다')
        wanted.add(key)
    return [] if len(wanted) == 7 else [day for day in DAYS if day in wanted]


def _clock(value: Any, default: str) -> str:
    found = re.fullmatch(r'\s*(\d{1,2})\s*[:시]\s*(\d{1,2})?\s*분?\s*', str(value)) if value not in (None, '') else None
    if value in (None, ''):
        return default
    if not found or int(found[1]) > 23 or int(found[2] or 0) > 59:
        raise TaskError('time 은 "09:30" 같은 24시간 시각이어야 합니다')
    return f'{int(found[1]):02d}:{int(found[2] or 0):02d}'


def _date(value: Any) -> str:
    if value in (None, ''):
        return ''
    try:
        return date.fromisoformat(str(value).strip()[:10]).isoformat()
    except ValueError:
        raise TaskError('date 는 "2026-12-03" 같은 날짜(YYYY-MM-DD)여야 합니다') from None


def clean_topics(value: Any) -> list[str]:
    """챙겨 볼 주제 목록을 다듬는다(겹치는 것은 하나만, 길이와 수에 상한). 관심 분야 태그와 같은 규칙이다(정해 둔 분야는 그 이름으로)."""
    return interests.clean_tags(value)


def same_topic(topic: str) -> str:
    """주제를 견줄 때 쓰는 모양(띄어쓰기·대소문자·가운뎃점을 가리지 않는다)."""
    return interests.same(topic)


def clean(entry: dict[str, Any], known: dict[str, Any] | None = None, default_time: str = '10:00') -> dict[str, Any]:
    """모델이나 화면이 준 값을 일 하나로 다듬는다. known 이 있으면 고치는 것이라, 주지 않은 값은 그대로 둔다."""
    if not isinstance(entry, dict):
        raise TaskError('일의 내용을 읽지 못했습니다')
    base = known or {}

    def text(key: str, limit: int) -> str:
        return ' '.join(str(entry[key]).split())[:limit] if isinstance(entry.get(key), str) and entry[key].strip() else str(base.get(key) or '')
    kind = str(base.get('kind') or '') if known else (DAILY if entry.get('kind') == DAILY else '')      # 고칠 때는 종류가 바뀌지 않는다
    once = _date(entry['date']) if 'date' in entry and kind != DAILY else str(base.get('date') or '')
    task = {'id': base.get('id') or secrets.token_urlsafe(6), 'title': text('title', 60), 'what': text('what', 1200),
            'days': [] if once else _days(entry['days']) if 'days' in entry else list(base.get('days') or []),
            'time': _clock(entry.get('time'), str(base.get('time') or default_time)),
            'notify': entry.get('notify') if entry.get('notify') in NOTIFY else base.get('notify') or 'always',
            'mail': entry['mail'] if isinstance(entry.get('mail'), bool) else bool(base.get('mail')),
            'paused': entry['paused'] if isinstance(entry.get('paused'), bool) else bool(base.get('paused')),
            'kind': kind, 'date': once,
            'topics': (clean_topics(entry['topics']) if 'topics' in entry else list(base.get('topics') or [])) if kind == DAILY else []}
    if kind == DAILY or once:
        task['notify'] = 'always'                       # 데일리 보고는 새 소식이 없는 날에도, 한 번만 하는 일은 그날 꼭 알린다
    if not task['what']:
        raise TaskError('what 에 그때마다 무엇을 찾아 정리할지 적어야 합니다')
    task['title'] = task['title'] or task['what'][:30]
    kept = {key: base[key] for key in STATE if key in base}
    if 'added' in kept:                                 # 스스로 더한 주제 가운데 목록에서 빠진 것은 지운다
        kept['added'] = added_topics({**kept, **task})
    return {**kept, 'created': base.get('created') or time.time(), **task}


def added_topics(task: dict[str, Any]) -> list[str]:
    """데일리 보고의 topics 가운데 에이전트가 스스로 더한 것(지금 topics 에 남아 있는 것만, topics 에 적힌 모양으로)."""
    wanted = {same_topic(topic) for topic in task.get('added') or [] if isinstance(topic, str)}
    return [topic for topic in task.get('topics') or [] if same_topic(topic) in wanted]


def daily_what(topics: list[str], where: str = '', applicant: str = '') -> str:
    """데일리 보고의 what(목록에서 사용자가 읽는 설명)."""
    about = ' · '.join(part for part in (', '.join(topics), where, applicant) if part)
    return '매일 새 공고, 이번 주 마감, 지켜보는 일과 준비할 것을 정리해 보고한다.' + (f' 관심: {about}.' if about else '')


def when_text(task: dict[str, Any]) -> str:
    if task.get('date'):
        return f'{int(task["date"][5:7])}월 {int(task["date"][8:10])}일 {task["time"]} 한 번'
    days = task.get('days') or []
    if not days:
        return f'매일 {task["time"]}'
    if days == list(DAYS[:5]):
        return f'평일 {task["time"]}'
    return f'매주 {"·".join(DAY_NAMES[day] for day in days)} {task["time"]}'


def minutes_late(task: dict[str, Any], now: datetime, earliest: str = '') -> int | None:
    """오늘 이 일을 할 시각에서 몇 분 지났는지. 오늘 하는 날이 아니면 None, 아직 때가 안 됐으면 음수.
    earliest: 그날 자료 갱신이 도는 시각. 그보다 이르게 잡은 일은 그 시각에 맞춘다(갱신된 자료로 찾게)."""
    days = task.get('days') or []
    if task.get('date') and task['date'] != now.strftime('%Y-%m-%d'):     # 한 번만 하는 일은 그날에만
        return None
    if days and DAYS[now.weekday()] not in days:
        return None
    hours, minutes = (int(part) for part in max(str(task.get('time') or '10:00'), earliest or '00:00').split(':'))
    return now.hour * 60 + now.minute - (hours * 60 + minutes)


def clean_note(text: Any) -> str:
    cleaned = ' '.join(str(text or '').split())[:NOTE_CHARS]
    if not cleaned:
        raise TaskError('메모에 적을 글이 없습니다')
    return cleaned


def put_note(notes: list[dict[str, Any]], text: Any, note_id: str = '', by: str = 'assistant') -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """메모를 더하거나(note_id 없이) 고친 새 목록과 그 메모. by: 누가 적었는지(assistant | user)."""
    cleaned = clean_note(text)
    if note_id:
        if not any(entry['id'] == note_id for entry in notes):
            raise TaskError('그 note_id 의 메모가 없습니다')
        saved = [{**entry, 'text': cleaned, 'by': by, 'at': time.time()} if entry['id'] == note_id else entry for entry in notes]
        return saved, next(entry for entry in saved if entry['id'] == note_id)
    if any(entry['text'] == cleaned for entry in notes):
        return notes, next(entry for entry in notes if entry['text'] == cleaned)
    if len(notes) >= MAX_NOTES:
        raise TaskError(f'메모는 {MAX_NOTES}개까지입니다. 비슷한 메모를 하나로 합치거나 맞지 않게 된 것을 지운 뒤 적으세요')
    entry = {'id': secrets.token_urlsafe(5), 'text': cleaned, 'by': by, 'at': time.time()}
    return [*notes, entry], entry


def notes_text(notes: list[dict[str, Any]], ids: bool = False) -> str:
    return '\n'.join(f'- {"note_id " + entry["id"] + ": " if ids else ""}{entry["text"]}' for entry in notes)


def react(task: dict[str, Any], day: str, value: str) -> dict[str, Any]:
    """그날 결과에 대한 사용자의 반응을 적은 일(같은 것을 다시 누르면 지운다). 다음에 할 때 반영한다."""
    kept = [entry for entry in task.get('feedback') or [] if entry.get('day') != day]
    again = any(entry.get('day') == day and entry.get('value') == value for entry in task.get('feedback') or [])
    return {**task, 'feedback': (kept if again else [*kept, {'day': day, 'value': value}])[-5:]}


def headline(answer: str, limit: int = 260) -> str:
    """결과의 맨 위 두세 줄(카드에 싣는다). 표·제목 기호와 출처 번호는 뺀다."""
    lines = []
    for line in (answer or '').strip().split('\n'):
        line = line.strip()
        if line.startswith('|') or (lines and (line.startswith('#') or re.fullmatch(r'-{3,}', line))):
            break
        line = re.sub(r'\[\d{1,3}(?:\s*,\s*\d{1,3})*\]', '', re.sub(r'^#{1,6}\s*|\*\*|`', '', line)).strip()
        if line:
            lines.append(re.sub(r'^[-*•]\s+', '', line))
        if sum(len(kept) for kept in lines) >= limit or len(lines) >= 4:
            break
    text = re.sub(r'^(오늘\s*)?(가장\s*)?눈여겨\s*볼\s*것\s*[:：—-]?\s*', '', ' '.join(lines))      # 모델이 머리말로 붙이곤 하는 말
    return text if len(text) <= limit else text[:limit].rstrip() + '…'


def gist(answer: str, limit: int = 40) -> str:
    """결과의 맨 첫 줄(데일리 보고의 요점 한 줄). 메일 제목에 붙인다. 표나 빈 답이면 빈 글."""
    for line in (answer or '').strip().split('\n'):
        line = line.strip()
        if not line or re.fullmatch(r'-{3,}', line):
            continue
        if line.startswith('|'):
            return ''
        line = re.sub(r'\[\d{1,3}(?:\s*,\s*\d{1,3})*\]', '', re.sub(r'^#{1,6}\s*|\*\*|`', '', line))
        line = re.sub(r'^[-*•]\s+', '', line).strip().rstrip('.:：')
        line = re.sub(r'^(오늘의?\s*)?(데일리\s*보고|요점|요약)\s*[:：—-]\s*', '', line).strip()
        return line if len(line) <= limit else line[:limit].rstrip() + '…'
    return ''


_SECTION = re.compile(r'^\s*(?:#{1,6}\s*|\*\*)\s*(?:\d+[.)]\s*)?(.+?)\s*(?:\*\*)?\s*$')


def tally(answer: str) -> dict[str, int]:
    """데일리 보고의 부분별 공고 수(공고 표의 줄 수). {'마감': n, '새 공고': n, '접수 중': n} 가운데 찾은 것만.
    공고 표(머리글에 공고명과 마감이 있는 표)만 센다(같은 부분 아래 다른 표가 있어도 공고 수에 넣지 않는다)."""
    counts: dict[str, int] = {}
    current, table = '', None                           # table: 지금 읽는 표가 공고 표인지(None 이면 표 밖)
    for line in (answer or '').split('\n'):
        stripped = line.strip()
        heading = _SECTION.match(stripped) if (stripped.startswith('#') or (stripped.startswith('**') and stripped.rstrip().endswith('**'))) else None
        if heading:
            title = heading.group(1)
            current = '마감' if '마감' in title else '새 공고' if '새' in title else '접수 중' if '신청할 수 있는' in title or '접수' in title else ''
            if current:
                counts.setdefault(current, 0)
            table = None
            continue
        if not stripped.startswith('|'):
            table = None
            continue
        if re.fullmatch(r'\|?[\s:|-]+\|?', stripped):
            continue
        if table is None:                               # 표의 첫 줄은 머리글
            table = mailer.notice_columns([cell.strip() for cell in stripped.strip('|').split('|')]) is not None
            continue
        if current and table:
            counts[current] += 1
    return counts


def subject(task: dict[str, Any], day: str, answer: str) -> str:
    """결과 메일의 제목. 데일리 보고는 요점을 붙인다(예: "데일리 보고 · 12월 1일 — 이번 주 마감 2건 · 새 공고 3건").
    요점은 모델이 쓴 첫 줄에 기대지 않고 표의 줄 수로 만든다(첫 줄에 다른 말이 오는 일이 실측됐다). 표가 없으면 첫 줄."""
    label = f'{task["title"]} · {int(day[5:7])}월 {int(day[8:10])}일'
    if task.get('kind') != DAILY:
        return label
    counts = tally(answer)
    if counts:
        parts = [f'{name} {counts[key]}건' for key, name in (('마감', '이번 주 마감'), ('새 공고', '새 공고')) if counts.get(key)]
        point = ' · '.join(parts) or ('새로 마감되거나 올라온 공고 없음' if '마감' in counts or '새 공고' in counts else '')
    else:
        point = gist(answer)
    return f'{label} — {point}' if point else label


def expired(task: dict[str, Any], day: str) -> bool:
    """한 번만 하는 일인데 그날이 지났는가(하지 못하고 지나간 것은 목록에서 뺀다)."""
    return bool(task.get('date')) and task['date'] < day


def _about(task: dict[str, Any], notes: list[dict[str, Any]] | None) -> str:
    about = ('\n사용자에 대해 적어 둔 것(결과에 반영합니다):\n' + notes_text(notes) + '\n') if notes else ''
    reaction = (task.get('feedback') or [{}])[-1]
    if reaction.get('value') == 'down':
        about += f'\n지난 결과({reaction["day"]})를 사용자가 별로라고 했습니다. 같은 구성을 되풀이하지 말고, 맡긴 내용에 꼭 맞는 것만 더 간추려 싣습니다.\n'
    elif reaction.get('value') == 'up':
        about += f'\n지난 결과({reaction["day"]})를 사용자가 좋다고 했습니다. 그 구성을 유지합니다.\n'
    return about


def daily_instruction(task: dict[str, Any], day: str, since: str = '', notes: list[dict[str, Any]] | None = None, conditions: str = '',
                      others: list[dict[str, Any]] | None = None, checklists: list[dict[str, Any]] | None = None) -> str:
    """데일리 보고를 쓰게 하는 글. 새 소식이 없는 날에도 쓸모 있는 보고가 나오게, 챙겨 볼 것을 차례대로 시킨다.
    conditions: 사용자가 고른 검색 조건 한 줄. others: 그 밖에 맡아 둔 일. checklists: 준비 중인 것({title, due, done, total})."""
    today = date.fromisoformat(day)
    soon = (today + timedelta(days=6)).isoformat()
    topics = ', '.join(task.get('topics') or []) or '(정하지 않음 — 검색 조건과 메모에 맞는 공고 전반)'
    fresh = (f'{since} 이후 새로 등록된 공고(posted_from 에 {since})' if since else '최근 2주 사이에 새로 등록된 공고')
    tracking = '\n'.join(f'- {entry["title"]} · {when_text(entry)}: {entry["what"][:160]}' for entry in others or []) or '- (없음)'
    preparing = '\n'.join(f'- {entry.get("title")}' + (f' · 마감 {entry["due"]}' if entry.get('due') else '')
                          + (f' · {entry.get("done", 0)}/{entry.get("total", 0)} 준비함' if entry.get('total') else '') for entry in checklists or []) or '- (없음)'
    return f'''[맡긴 일 실행] 오늘은 {day}({DAY_NAMES[DAYS[today.weekday()]]}요일)입니다. 사용자에게 매일 보내는 데일리 보고를 쓸 차례입니다.
이 보고는 새 소식이 없는 날에도 메일로 갑니다. "{QUIET}"으로 끝내지 말고, 오늘 사용자가 챙겨 볼 것을 정리합니다.

챙겨 보는 분야·주제: {topics}
검색 조건: {conditions or '전국 · 접수 중'}
{_about(task, notes)}
지금 맡아 둔 다른 일:
{tracking}

준비 중인 것:
{preparing}

담을 것(차례대로):
1. 이번 주 마감: 오늘부터 {soon} 사이에 신청이 마감되는 공고.
2. 새 공고: {fresh}.
3. 지금 신청할 수 있는 공고: 접수 중인 것 가운데 1·2에 싣지 않은 것을 마감이 가까운 순으로.
4. 챙길 일: 위 "맡아 둔 다른 일"과 "준비 중인 것" 가운데 오늘 짚을 것(마감이 다가오는 것, 아직 준비하지 못한 것). 둘 다 없으면 이 부분은 뺍니다.

고르는 법(가장 중요합니다. 많이 싣는 것보다 맞는 것만 싣는 것이 낫습니다):
- 분야·주제가 공고의 지원 대상·내용과 직접 맞는 것만 싣습니다. 제목에 낱말이 스치기만 한 것(전시회 참가, 정부 포상, 학위과정 모집,
  분야와 무관한 인증·장비 사업 등)은 싣지 않습니다.
- 내 정보(기업 정보)가 있으면 공고문의 신청 자격과 대조해 신청할 수 없는 것(불가)은 싣지 않고, 확인이 필요한 것은 이유를 적어 싣습니다.
- 한 공고는 한 부분에만 싣습니다(이번 주 마감 > 새 공고 > 지금 신청할 수 있는 공고 순으로 먼저 해당하는 곳). 같은 공고의 재공고·수정 공고는 최신 것 하나만.
- 부분마다 7건까지 싣고, 넘으면 맞는 정도가 높은 것부터 고른 뒤 표 아래에 "그 밖에 N건"이라고만 적습니다.

쓰는 법:
- 맨 첫 줄에는 오늘 보고의 요점을 한 줄로만 씁니다(예: "이번 주 마감 2건 · 새 공고 3건"). 건수 확인 문장("확인한 N건 가운데 …")은 이 보고에서는 쓰지 않습니다.
- 그 아래에 부분마다 굵은 제목("**이번 주 마감**", "**새 공고**", "**지금 신청할 수 있는 공고**", "**챙길 일**")을 달고 표로 정리합니다.
  공고 표의 칸은 이 여섯 개를 이 차례로 씁니다(내 정보가 비어 있어도 같습니다): {NOTICE_HEADER}
  신청 대상(누가 신청하는지)은 칸으로 따로 두지 않습니다. 내 조건은 늘 맨 끝 칸입니다.
  - 공고명: 공고 제목을 글자 그대로 적고 끝에 출처 번호(예: [3])를 붙입니다.
  - 지역: 공고의 대상 지역(전국 공고면 "전국").
  - 신청 마감: 접수 마감일을 YYYY-MM-DD 로만 적습니다(남은 날수는 적지 않습니다). 마감일이 없는 공고는 "상시".
  - 사업 내용: 제목만으로는 무슨 사업인지 알기 어려우므로 두 문장으로 풀어 씁니다(문장마다 70자 안팎, 합쳐 150자를 넘지 않게).
    첫 문장은 어떤 사업인지 — 무엇을 하려는 사업이고 뽑힌 기업이 실제로 무엇을 받거나 하게 되는지(컨설팅을 받는다, 시제품을 만든다,
    장비·서비스를 써 본다, 해외 전시에 나간다 등)를 쉬운 말로. 둘째 문장은 받는 것 — 지원 내용과 금액·비율·기간.
    예: "제조 중소기업이 공장 설비에 AI를 붙이도록 전문기관이 진단부터 실증까지 함께하는 사업. 기업당 최대 5천만 원, 사업비의 70% 지원."
    제목을 되풀이하지 않습니다. 약어·사업 이름(예: SECaaS, GRC)은 발췌에 풀이가 있을 때만 풀어 씁니다.
    get_history_requirements 발췌(overview·support)에 적힌 대로 쓰고, 발췌에 없는 목적·금액·대상·조건은 쓰지 않습니다.
    금액은 공고문의 단위 그대로 옮깁니다(예: "10,000천원"은 그대로 적거나 "1천만 원"으로. 천원 단위를 만 원으로 바꾸다 10배 틀리기 쉽습니다).
    발췌에 지원 내용이 없으면 둘째 문장은 "지원 내용 공고문 확인 필요"라고 적습니다.
  - 준비할 것: 신청할 때 내거나 갖춰야 할 것(제출 서류·사전 요건)을 짧은 명사로 2~5개, " · "로 이어 적습니다
    (예: "사업계획서 · 중소기업확인서 · 사업자등록증 · 국세·지방세 납세증명서").
    제출 서류는 발췌의 documents 에서, 사전 요건(예: 사전 진단 완료, 기업부설연구소 보유)은 eligibility 에서 공고문에 적힌 말 그대로 옮깁니다.
    서식 번호·비고·부수는 적지 않습니다. 발췌에서 찾지 못하면 "공고문 확인"이라고만 적습니다. 흔히 내는 서류라도 발췌에 없으면 넣지 않습니다.
  - 내 조건: 가능 / 확인 필요 / 불가 가운데 하나로 시작해 " — 이유"를 붙입니다. 이유는 110자 이내로, 그 공고의 판정을 가르는 신청 자격
    (발췌의 eligibility)과 내 정보가 그에 비해 어떤지를 함께 적습니다. 예:
    "가능 — 강원 소재 중소기업 대상, 춘천 소재 법인 중소기업으로 충족"
    "확인 필요 — 제조업·정보통신업 중소기업만 신청 가능, 업종 미입력"
    "확인 필요 — AI 탑재 의료기기(SW) 제조기업 대상, 주력 제품·기술 미입력"
    "불가 — 사업자등록(법인설립) 완료 기업 대상, 예비창업자(미등록)는 해당 없음"
    "업종 미입력"처럼 빈 항목 이름만 적지 않고 공고의 조건을 앞에 둡니다. 이 칸의 길이와 예는 내 정보 안내의 "30자 안팎"과 그 예보다 이 설명을 따릅니다.
    판정하는 법은 내 정보 안내의 "내 조건" 칸 설명을 따릅니다. 내 정보가 비어 있거나 판정에 필요한 항목을
    모르면 "가능"이라 쓰지 않고 "확인 필요 — " 뒤에 공고문의 핵심 신청 자격을 적습니다(예: "확인 필요 — 강원 소재 제조업 중소기업 대상").
    내 정보가 비어 있다는 안내나 정보를 알려 달라는 말은 따로 쓰지 않습니다(메일에 회사 정보를 고르는 단추가 따로 붙습니다).
- 표에 실을 공고를 고른 뒤, 그 공고 ID 들을 get_history_requirements 에 한꺼번에 넣어 발췌를 받고 사업 내용·준비할 것·내 조건을 그 발췌대로 씁니다.
- 도구로 직접 찾습니다. 결과가 많으면 전체 확인(review_all)으로 끝까지 본 뒤 고릅니다.
- 어느 부분에 실을 것이 없으면 그 부분에는 "없음" 한 줄만 적습니다. 관계없는 자료로 채우지 않습니다.
- 인사, 맺음말, 되묻기, 출처 주소 목록은 쓰지 않습니다(출처는 번호만 붙입니다).'''


def instruction(task: dict[str, Any], day: str, since: str = '', notes: list[dict[str, Any]] | None = None, **daily: Any) -> str:
    """맡긴 일을 하게 하는 글(모델에 사용자 차례로 준다). since: 지난번에 한 날(없으면 처음). notes: 사용자에 대해 적어 둔 메모.
    daily: 데일리 보고에만 쓰는 것(conditions, others, checklists — daily_instruction 참고)."""
    if task.get('kind') == DAILY:
        return daily_instruction(task, day, since, notes, **daily)
    today = date.fromisoformat(day)
    soon = (today + timedelta(days=7)).isoformat()
    if task.get('date'):
        scope = f'''사용자가 오늘 한 번 해 달라고 맡긴 일입니다(예: 마감 알림). 맡긴 내용을 사용자에게 알리고, 도구로 지금 상태(마감일, 공고가
바뀌었는지)를 확인해 덧붙입니다. 알릴 것이 없다고 끝내지 않습니다.'''
        quiet = ''
    elif since:
        scope = f'''지난번({since})에 한 번 정리했습니다. 이번에는 그 뒤의 변화를 다룹니다.
- 공고: {since} 이후 새로 등록된 것(posted_from 에 {since}), 그리고 오늘부터 {soon} 사이에 마감되는 것.
- 과제: 올해 등록된 것 가운데 맞는 것을 최근 것부터.
- 맡긴 내용이 범위를 따로 정했으면(예: "매번 전체 현황") 그 범위를 따릅니다.'''
    else:
        scope = f'''처음 하는 일입니다. 맡긴 내용에 기간이 없으면 지금 신청할 수 있는 것과 최근 1년 사이의 것을 정리합니다.
오늘부터 {soon} 사이에 마감되는 것은 따로 짚습니다.'''
    if not task.get('date'):
        quiet = (f'\n- 새로 올라온 것도 마감이 가까운 것도 없으면, 다른 말 없이 "{QUIET}" 한 줄만 씁니다.' if task.get('notify') == 'new' and since else
                 f'\n- 알릴 것이 없으면 "{QUIET}" 한 줄만 씁니다.')
    return f'''[맡긴 일 실행] 오늘은 {day}({DAY_NAMES[DAYS[today.weekday()]]}요일)입니다. 사용자가 에이전트에게 맡겨 둔 일을 할 차례입니다.

맡긴 일: {task["title"]}
내용: {task["what"]}
{_about(task, notes)}
{scope}

쓰는 법:
- 도구로 직접 찾습니다. 결과가 많으면 전체 확인(review_all)으로 끝까지 본 뒤 고릅니다.
- 맨 위에 가장 눈여겨볼 것을 두세 줄로 먼저 적고(새로 올라온 것, 마감이 가장 가까운 것), 그 아래에 건수를 밝히는 한 문장과 표를 둡니다
  (공고는 이름·지역·소관·신청 마감, 과제는 이름·수행기관·부처·기간·연구비). 표에는 15건까지 싣습니다.
- 맡긴 내용에 맞는 자료가 없으면 관계없는 자료로 채우지 않습니다.{quiet}
- 인사, 맺음말, 되묻기는 쓰지 않습니다.'''




_NO_NEWS = re.compile(r'새\s*소식[은이]?\s*(없음|없습니다)|새로\s*(뜬|올라온|등록된|나온)[^.\n|]{0,24}(없음|없습니다)')


def is_quiet(answer: str) -> bool:
    """모델이 알릴 것이 없다고 답했는가. 시킨 대로 한 줄만 쓴 경우와, 자료를 하나도 가리키지 않고 표 없이 짧게 "새로 뜬 것 없음"이라고 쓴 경우."""
    text = (answer or '').strip()
    if re.sub(r'[\s.*`"\']', '', text) == QUIET.replace(' ', ''):
        return True
    return len(text) < 600 and '|' not in text and not re.search(r'\[\d{1,3}', text) and bool(_NO_NEWS.search(text[:300]))


def nothing_new(task: dict[str, Any], answer: str, cited: list[str]) -> bool:
    """새 것이 있을 때만 알리는 일에서, 이번 결과를 알리지 않아도 되는가."""
    if task.get('notify') != 'new':                    # 할 때마다 알리는 일은 "새 소식 없음"도 그대로 올린다
        return False
    seen = set(task.get('seen') or [])
    return is_quiet(answer) or (bool(task.get('last_ok')) and bool(cited) and all(url in seen for url in cited))


def remember(task: dict[str, Any], cited: list[str]) -> list[str]:
    """이번에 보여 준 자료를 더한 "이미 보여 준 자료" 목록(오래된 것부터 밀려난다)."""
    return list(dict.fromkeys([*(task.get('seen') or []), *cited]))[-MAX_SEEN:]


# ── 데일리 보고의 공고 표를 원자료와 맞추기 ──────────────────────────
# 모델이 쓴 표를 그대로 믿지 않는다: 마감일은 출처(자료 서버의 접수 기간)대로, 내 조건은 공고문 발췌로 한 번 더 맞추고(interests.fix_judgements),
# 사업 내용의 금액·비율이 발췌에 없으면 그 말만 뺀다(지어낸 숫자를 싣지 않는다).
REQUIREMENTS = 'get_history_requirements'
REQUIREMENTS_BATCH = 30
_PBLN = re.compile(r'PBLN_\d{6,20}')
_TABLE_ROW = re.compile(r'^\s*\|.*\|\s*$')
_TABLE_RULE = re.compile(r'^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$')
_UNITS = {'조': 10 ** 12, '억': 10 ** 8, '천만': 10 ** 7, '백만': 10 ** 6, '만': 10 ** 4, '천': 10 ** 3}
_MONEY = re.compile(r'(?:\d+(?:,\d{3})*(?:\.\d+)?\s*(?:조|억|천만|백만|만|천)\s*)+(?:\d+(?:,\d{3})*\s*)?원?|\d+(?:,\d{3})*\s*원')
_MONEY_PART = re.compile(r'(\d+(?:,\d{3})*(?:\.\d+)?)\s*(조|억|천만|백만|만|천)?')
_PERCENT = re.compile(r'(\d+(?:\.\d+)?)\s*%')
_AROUND = (r'(?:(?:기업|과제|업체|팀|건|개사|인|컨소시엄)당\s*|\d+\s*개\s*(?:기업|사)\s*|연간?\s*|총\s*|최대\s*|최고\s*|약\s*'
           r'|(?:정부\s*)?(?:사업비|지원금|지원\s*금액|지원\s*한도|출연금|국비)\s*[:：]?\s*)*')      # 뺄 금액 앞에 붙은 말(함께 뺀다)
_AFTER = r'(?:\s*(?:이내|이하|내외|한도|까지|수준|상당))*'


def _cells(row: str) -> list[str]:
    return [cell.strip() for cell in row.strip().strip('|').split('|')]


def _money(text: str) -> set[int]:
    """글에 나온 금액(원). 단위(억·만 …)나 "원"이 붙은 수만 금액으로 본다("3천" 처럼 단위가 천뿐이고 원이 없으면 뺀다)."""
    values = set()
    for found in _MONEY.finditer(text or ''):
        expression = found.group(0)
        units = _MONEY_PART.findall(expression)
        if not expression.rstrip().endswith('원') and all(unit in ('', '천') for _, unit in units):
            continue
        total = 0.0
        for number, unit in units:
            total += float(number.replace(',', '')) * _UNITS.get(unit, 1)
        values.add(round(total))
    return values


def _unbacked(summary: str, backing: str) -> str:
    """사업 내용(요약)에서 근거 글(backing)에 없는 금액·비율을 뺀 글. 뺄 것이 없으면 그대로. 뺀 말이 괄호 안에 있었고 남은 말이 짧으면
    (예: "(1개사 최대 2억 원)") 괄호째 뺀다."""
    known_money, known_rate = _money(backing), {float(rate) for rate in _PERCENT.findall(backing or '')}
    text = summary
    for found in list(_MONEY.finditer(summary)):
        value = _money(found.group(0))
        if value and not value <= known_money:
            text = re.sub(_AROUND + re.escape(found.group(0).strip()) + _AFTER, '\x00', text)
    for rate in _PERCENT.findall(summary):
        if float(rate) not in known_rate:
            text = re.sub(_AROUND + re.escape(rate) + r'\s*%' + _AFTER, '\x00', text)
    if text == summary:
        return summary

    def bracket(match: re.Match) -> str:
        inside = match.group(1)
        if '\x00' not in inside:
            return match.group(0)
        rest = re.sub(r'[\x00\s,·/~-]+', ' ', inside).strip()
        return '' if len(rest.replace(' ', '')) <= 5 else f'({rest})'
    text = re.sub(r'\(([^()]*)\)', bracket, text).replace('\x00', ' ')
    text = re.sub(r',\s*\(', ' (', re.sub(r'\s+([,.)])', r'\1', re.sub(r'\s{2,}', ' ', text))).strip(' ,·')
    return text if len(re.sub(r'\W', '', text)) >= 4 else '지원 내용 공고문 확인 필요'


SUMMARY_CHARS, SUMMARY_MAX = 70, 110                       # 내용 요약: 이보다 길면 쉼표로 나뉜 앞 대목만(금액이 든 대목은 SUMMARY_MAX 까지 남긴다)
REASON_CHARS = 110                                       # 내 조건의 이유: 공고의 조건과 내 정보의 대조를 함께 적을 만큼(7라운드, 60자로는 "○○ 미입력"만 남았다)
_EXCLUSION = re.compile(r'제외|불가|우선|제한|예외')


def short_summary(text: str, limit: int = SUMMARY_CHARS, money_limit: int = 0) -> str:
    """요약·이유를 짧게: 괄호 밖의 쉼표로 나눈 대목을 앞에서부터 limit 자까지 남긴다(첫 대목은 늘 남긴다). money_limit 를 주면
    금액·비율이 든 대목은 그 길이까지 남기고, 제외·우선 같은 조건 대목은 뺀다. 실측: 표 점검(RECHECK)이 빠진 조건을 요약 칸에 더해
    "…지원, 펫 영양제·간식…, 상호출자제한기업집단 제외"처럼 150자를 넘겼다(자격 조건은 내 조건 칸이 맡는다).
    글을 지어 넣지 않고 대목을 덜어 낼 뿐이라 뜻이 바뀌지 않는다. 수 안의 쉼표(16,000)에서는 나누지 않는다."""
    text = ' '.join(str(text or '').split())
    if len(text) <= limit:
        return text
    parts, depth, start = [], 0, 0
    for at, char in enumerate(text):
        depth += 1 if char in '([' else -1 if char in ')]' and depth else 0
        if char in ',;' and depth == 0 and not (text[at - 1:at].isdigit() and text[at + 1:at + 2].isdigit()):
            parts.append(text[start:at].strip())
            start = at + 1
    parts.append(text[start:].strip())
    kept = parts[0]
    for part in parts[1:]:
        priced = bool(money_limit) and bool(_money(part) or _PERCENT.search(part)) and not _EXCLUSION.search(part)
        if len(kept) + 2 + len(part) <= (money_limit if priced else limit) and not (money_limit and _EXCLUSION.search(part)):
            kept += ', ' + part
        elif not money_limit:                            # 이유는 앞에서부터 차례대로만(가운데를 건너뛰지 않는다)
            break
    return kept


DESCRIBE_CHARS, DESCRIBE_ONE, DESCRIBE_MONEY = 200, 85, 110  # 사업 내용: 두 문장을 합친 상한, 한 문장뿐일 때(옛 보고)의 길이
_SENTENCE_END = re.compile(r'(?<=[.!?。])\s+(?=\S)|(?<=[다요음함임])\.(?=\S)')


def short_description(text: str) -> str:
    """사업 내용(두 문장: 어떤 사업인지 + 받는 것)을 짧게. 문장 안에서는 자르지 않는다 — 실측(8라운드): 쉼표 대목으로 덜어 내니
    "선정 기업은 가속기·스토리지(기본 50TB), AI 개발도구"처럼 문장이 목록 가운데서 끊겼다. 첫 문장은 늘 남기고, 둘째 문장은 합쳐
    DESCRIBE_CHARS 를 넘지 않을 때만, 셋째 문장부터는 뺀다. 한 문장뿐인 옛 "내용 요약"은 예전처럼 쉼표 대목으로 줄인다.
    글을 지어 넣지 않고 덜어 낼 뿐이다. "3.5억" 같은 수 안의 점에서는 나누지 않는다."""
    text = ' '.join(str(text or '').split())
    sentences = [part.strip() for part in _SENTENCE_END.split(text) if part.strip()]
    if len(sentences) <= 1:
        return short_summary(text, DESCRIBE_ONE, DESCRIBE_MONEY)
    first = sentences[0] if sentences[0].endswith(('.', '!', '?')) else sentences[0] + '.'
    return f'{first} {sentences[1]}' if len(first) + 1 + len(sentences[1]) <= DESCRIBE_CHARS else first



# ── 준비할 것: 발췌에 적힌 서류·요건만 남기기 ───────────────────────
# 모델이 "흔히 내는 서류"(사업자등록증, 재무제표 …)를 발췌에 없는데도 적을 수 있다. 글자로 발췌에 있는 것만 남기고, 하나도 없으면 "공고문 확인".
UNKNOWN_PREPARE = '공고문 확인'
PREPARE_ITEMS, PREPARE_CHARS = 5, 90
PREPARE_KEYS = ('documents', 'eligibility', 'support', 'overview')      # 근거로 보는 발췌
_PREPARE_SPLIT = re.compile(r'\s+·\s+|\s*[,;/]\s*|\s*、\s*')            # 항목 사이(" · ")와 모델이 쓰곤 하는 쉼표. "국세·지방세"처럼 붙은 가운뎃점은 항목 안이다
_PARTICLE = re.compile(r'(?:으로|에서|이나|이며|및|등|을|를|이|가|은|는|의|와|과|로|에|도)$')
_GUARD, _UNGUARD = str.maketrans(',;/·、', '\x01\x02\x03\x04\x05'), str.maketrans('\x01\x02\x03\x04\x05', ',;/·、')
_FILLER = {'등', '및', '각', '각종', '또는', '그리고', '1부', '사본', '원본'}


def _bare(text: str) -> str:
    """견줄 때 쓰는 모양: 띄어쓰기·문장부호를 뺀 글(한글·영문·숫자만)."""
    return re.sub(r'[^0-9A-Za-z가-힣]', '', str(text or '')).lower()


def _backed_item(item: str, backing: str) -> bool:
    """항목이 근거 글(_bare 모양)에 글자로 있는가. 통째로 있거나, 띄어 쓴 낱말마다(끝의 조사는 떼고) 있으면 있는 것으로 본다
    (예: "국세·지방세 납세증명서" ↔ "국세 및 지방세 납세증명서", "사전 진단 완료" ↔ "사전진단을 완료한 기업")."""
    whole = _bare(item)
    if len(whole) < 2:
        return False
    if whole in backing:
        return True
    words = [_bare(word) for word in re.split(r'[\s·・‧]+', item)]
    words = [word for word in words if word and word not in _FILLER]
    if len(words) < 2:
        return False
    for word in words:
        if word in backing:
            continue
        stem = _PARTICLE.sub('', word)
        if len(stem) < 2 or stem not in backing:
            return False
    return True


def checked_prepare(cell: str, excerpt: dict[str, Any] | None) -> str:
    """준비할 것 칸을 발췌로 맞춘다. 발췌(documents·eligibility·support·overview)에 글자로 있는 항목만 앞에서부터 PREPARE_ITEMS 개,
    PREPARE_CHARS 자까지 남긴다. 괄호 안 비고(서식 번호 등)는 발췌에 있을 때만 남긴다. 발췌가 없거나 남는 항목이 없으면 "공고문 확인".
    글을 지어 넣지 않고 모델이 쓴 항목을 덜어 낼 뿐이다."""
    texts = [str(part) for key in PREPARE_KEYS for value in [(excerpt or {}).get(key)]
             for part in (value if isinstance(value, list) else [value]) if isinstance(part, str) and part.strip()]
    backing = _bare(' '.join(texts))
    text = ' '.join(re.sub(r'\[\d{1,3}(?:\s*,\s*\d{1,3})*\]|\*\*|<br\s*/?>', ' ', str(cell or '')).split())
    if not backing or not text:
        return UNKNOWN_PREPARE
    kept: list[str] = []
    seen: set[str] = set()
    guarded = re.sub(r'\([^()]*\)', lambda found: found.group(0).translate(_GUARD), text)      # 괄호 안의 쉼표·가운뎃점에서는 나누지 않는다
    for raw in (piece.translate(_UNGUARD) for piece in _PREPARE_SPLIT.split(guarded)):
        notes = re.findall(r'\(([^()]*)\)', raw)
        item = ' '.join(re.sub(r'\([^()]*\)', ' ', raw).split()).strip(' .·-')
        if not item or _bare(item) == _bare(UNKNOWN_PREPARE) or not _backed_item(item, backing) or _bare(item) in seen:
            continue
        shown = item + ''.join(f'({note.strip()})' for note in notes if note.strip() and _bare(note) and _bare(note) in backing)
        if len(kept) >= PREPARE_ITEMS or len(' · '.join([*kept, shown])) > PREPARE_CHARS:
            break
        kept.append(shown)
        seen.add(_bare(item))
    return ' · '.join(kept) or UNKNOWN_PREPARE


def _prepare_at(columns: dict[str, Any], header: list[str]) -> int | None:
    """준비할 것 칸의 자리. mailer.notice_columns 의 prepare 를 먼저 보고, 없으면 머리글에서 찾는다(옛 보고는 None)."""
    if columns.get('prepare') is not None:
        return columns['prepare']
    taken = {value for key, value in columns.items() if key != 'extra' and isinstance(value, int)}
    return next((at for at, cell in enumerate(header) if at not in taken and re.search(r'준비|서류', re.sub(r'[\s*_]', '', cell))), None)


# ── 내 조건: 코드가 짧게 바꾼 이유에 공고의 조건을 되살리기 ────────────
# interests.fix_judgements 는 모르는 사실로 "가능"이라 한 칸을 "확인 필요 — 업종 미입력"처럼 바꾼다. 판정은 맞지만 공고의 조건이 사라져
# 메일에서 쓸모가 줄었다(7라운드 소유자 지적). 모델이 쓴 이유 가운데 공고의 조건을 말한 대목만 앞에 되살린다. 채팅 답에는 손대지 않는다.
_TERSE = re.compile(r'^(확인\s*필요)\s*—\s*([^,—]{1,40})$')       # 코드가 쓴 짧은 이유("업종 미입력", "기업부설연구소 없음" 등)
_AFFIRM = re.compile(r'충족|해당(?!\s*(?:없|안|않|아님))|맞음|맞다|부합|일치|만족|있음|(?:으로|로)\s*가능')
_RULE_POSSIBLE = re.compile(r'(?:신청|지원|미만|이상|이하|이내|초과|만)\s*가능$')      # "…만 신청 가능"은 공고의 조건이다(단정이 아니다)
_CONDITION = re.compile(r'대상|만\s*(?:신청|지원|가능|해당|$)|한정|전용|이상|이하|이내|미만|초과|제외|불가|우선|필요|요건|조건|자격|제한|소재\s*(?:기업|법인|업체)')


def _reason_parts(reason: str) -> list[str]:
    """이유를 괄호 밖 쉼표로 나눈 대목들. "업종 미입력(제조업 대상)"처럼 미입력 대목에 딸린 괄호 속 조건은 따로 대목으로 꺼낸다."""
    parts, depth, start = [], 0, 0
    for at, char in enumerate(reason):
        depth += 1 if char in '([' else -1 if char in ')]' and depth else 0
        if char in ',;' and depth == 0 and not (reason[at - 1:at].isdigit() and reason[at + 1:at + 2].isdigit()):
            parts.append(reason[start:at].strip())
            start = at + 1
    parts.append(reason[start:].strip())
    found = []
    for part in parts:
        if '미입력' in re.sub(r'\([^()]*\)', '', part):
            found.extend(inner.strip() for inner in re.findall(r'\(([^()]*)\)', part))
        else:
            found.append(part)
    return [part for part in found if part]


_UNFILLED = re.compile(r'([^,·(]{1,20}?)\s*미입력')


def _keeps_reason(written: str, coded: str, missing: list[str], company: dict[str, Any] | None) -> bool:
    """판정이 "확인 필요" 그대로인데 코드가 이유만 고쳐 쓴 경우(interests 의 _relax), 모델이 쓴 자세한 이유를 그대로 둘 것인가.
    실측(7라운드): "제조업·정보통신업 중소기업만 신청 가능, 업종 미입력"이 "제조업·업종 미입력 · 기업 형태 충족(중소기업)"으로,
    "AI 융합 의료기기 제조·R&D 중소기업 대상, 주력 제품·기술 미입력"이 "AI 융합 의료기기 제조·주력 제품·기술 미입력 · …"으로
    가운뎃점에서 잘려 뜻이 망가졌다. 이유에 실제로 비어 있는 항목의 "미입력"이 들어 있으면 판정의 근거가 맞으므로 모델의 글을 둔다.
    "미입력"이라 한 항목이 내 정보에 있으면(지난 정보로 쓴 것) 코드의 글을 따른다."""
    if not (re.match(r'^[\s*_]*확인\s*필요', written or '') and re.match(r'^[\s*_]*확인\s*필요', coded or '')):
        return False
    named = [found.strip() for found in _UNFILLED.findall(written.partition('—')[2])]
    if not named:
        return False
    for name in named:
        if re.search(r'제품|기술', name):
            if (company or {}).get('product'):
                return False
            continue
        keys = [key for key, words in interests._FACT_WORDS.items() if re.search(words, name)]
        if not keys or any(key not in missing for key in keys):
            return False
    return True


def enrich_reason(original: str, changed: str, limit: int = REASON_CHARS) -> str:
    """코드가 "확인 필요 — ○○ 미입력"으로 바꾼 칸(changed)에, 모델이 처음 쓴 이유(original)에서 공고의 조건을 말한 대목을 앞에 붙인다.
    사실을 단정한 대목(충족·해당·맞음·부합·가능)과 다른 "미입력" 대목은 뺀다(코드가 그 단정을 믿지 않아 바꾼 것이다).
    조건을 말하지 않는 대목(예: "강원 소재" 처럼 내 정보를 되풀이한 말)도 붙이지 않는다. 붙일 것이 없으면 changed 그대로.
    예: "가능 — 의료기기 제조기업 대상, AI 진단 SW로 충족" → "확인 필요 — 의료기기 제조기업 대상, 주력 제품·기술 미입력"."""
    terse = _TERSE.match(' '.join(str(changed or '').split()))
    if not terse or '—' not in (original or '') or original.strip() == changed.strip():
        return changed
    tail = terse.group(2)
    kept: list[str] = []
    for part in _reason_parts(' '.join(original.partition('—')[2].split())):
        affirms = bool(_AFFIRM.search(part)) or (part.endswith('가능') and not _RULE_POSSIBLE.search(part))
        if '미입력' in part or affirms or not _CONDITION.search(part) or _bare(part) in {_bare(entry) for entry in kept}:
            continue
        if len(', '.join([*kept, part, tail])) > limit:
            break
        kept.append(part)
    return f'확인 필요 — {", ".join([*kept, tail])}' if kept else changed


def _source_end(item: dict[str, Any] | None, excerpt: dict[str, Any] | None) -> str:
    """출처가 알려 주는 접수 마감일(YYYY-MM-DD). 출처 카드의 "접수"는 시작 ~ 마감이라 둘 다 있을 때만 마감으로 읽는다."""
    found = re.fullmatch(r'\s*(20\d{2}-\d{2}-\d{2})', str((excerpt or {}).get('application_end') or ''))
    if found:
        return found[1]
    facts = {label: text for label, text in (item or {}).get('facts') or [] if isinstance(label, str)}
    window = str(facts.get('접수') or '')
    if '~' in window:
        found = re.search(r'(20\d{2}-\d{2}-\d{2})\s*$', window)
        if found:
            return found[1]
    return ''


def _row_source(cells: list[str], items: dict[int, dict[str, Any]]) -> dict[str, Any] | None:
    """줄이 가리키는 출처(공고명 칸의 번호를 먼저 본다)."""
    for number in mailer.cited_numbers(' '.join(cells)):
        if number in items:
            return items[number]
    return None


def report_notices(answer: str, sources: list[dict[str, Any]]) -> list[str]:
    """보고의 공고 표 줄들이 가리키는 기업마당 공고 번호(나온 차례대로, 겹치지 않게)."""
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    found: list[str] = []
    columns = None
    lines = (answer or '').split('\n')
    for index, line in enumerate(lines):
        if _TABLE_RULE.match(line) and index and _TABLE_ROW.match(lines[index - 1]):
            columns = mailer.notice_columns(_cells(lines[index - 1]))
            continue
        if not _TABLE_ROW.match(line):
            columns = None
            continue
        if columns is None:
            continue
        item = _row_source(_cells(line), items)
        key = _PBLN.search(str((item or {}).get('url') or ''))
        if key and key[0] not in found:
            found.append(key[0])
    return found


def fix_report(answer: str, sources: list[dict[str, Any]], day: str, missing: list[str] | None, company: dict[str, Any] | None,
               excerpts: dict[str, dict[str, Any]] | None = None) -> tuple[str, int]:
    """데일리 보고의 공고 표(머리글에 공고명과 마감)를 줄마다 원자료와 맞춘다. 바꾼 칸 수를 함께 돌려준다.
    - 신청 마감: 그 줄이 가리키는 출처의 접수 마감일과 다르면(또는 비었으면) 출처의 날짜로.
    - 내 조건: 공고문 발췌(excerpts: 공고 번호 → get_history_requirements 결과)의 신청 자격과 내용 요약을 근거로
      interests.fix_judgements 를 다시 돌린다(모르는 사실로 "가능"이라 하지 않는다). missing 이 None 이면(내 정보를 모르는 실행) 건드리지 않는다.
    - 사업 내용(옛 보고는 내용 요약): 발췌가 있으면, 발췌에 없는 금액·비율을 뺀다. 문장마다 길이를 줄인다(short_description).
    - 준비할 것: 발췌에 글자로 있는 항목만 남긴다(checked_prepare). 발췌가 없으면 "공고문 확인".
    - 코드가 내 조건을 "확인 필요 — ○○ 미입력"으로 바꾸면 모델이 쓴 공고의 조건을 앞에 되살린다(enrich_reason)."""
    if '|' not in (answer or ''):
        return answer, 0
    today = date.fromisoformat(day)
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    lines, fixed, columns, prepare_at = (answer or '').split('\n'), 0, None, None
    for index, line in enumerate(lines):
        if _TABLE_RULE.match(line) and index and _TABLE_ROW.match(lines[index - 1]):
            columns = mailer.notice_columns(_cells(lines[index - 1]))
            prepare_at = _prepare_at(columns, _cells(lines[index - 1])) if columns is not None else None
            continue
        if not _TABLE_ROW.match(line):
            columns = None
            continue
        if columns is None:
            continue
        cells = _cells(line)
        before = list(cells)
        item = _row_source(cells, items)
        key = _PBLN.search(str((item or {}).get('url') or ''))
        excerpt = (excerpts or {}).get(key[0]) if key else None
        excerpt = excerpt if isinstance(excerpt, dict) and not excerpt.get('error') else None
        due = columns['due']
        end = _source_end(item, excerpt)
        if end and due < len(cells):
            written = mailer.due_date(cells[due], today)
            if written is None or written.isoformat() != end:
                cells[due] = end
        summary_at, judge_at = columns.get('summary'), columns.get('verdict')
        summary = cells[summary_at] if summary_at is not None and summary_at < len(cells) else ''
        if excerpt and summary:
            backing = ' '.join(str(part) for value in excerpt.values() for part in (value if isinstance(value, list) else [value]) if isinstance(part, (str, int, float)))
            cells[summary_at] = summary = _unbacked(summary, backing + ' ' + str((item or {}).get('snippet') or ''))
        if summary:
            cells[summary_at] = short_description(summary)          # 내 조건 판정(아래)에는 줄이기 전의 글을 쓴다
        if judge_at is not None and judge_at < len(cells) and missing is not None:
            if not cells[judge_at].strip():
                cells[judge_at] = '확인 필요 — 신청 자격 공고문 확인'
            eligibility = ' '.join(str(part) for part in (excerpt or {}).get('eligibility') or [] if isinstance(part, str)) if excerpt else ''
            requirement = ' '.join(f'{eligibility} {summary}'.replace('|', '/').split())
            mini = f'| 신청 자격 | 내 조건 |\n|---|---|\n| {requirement} | {cells[judge_at].replace("|", "/")} |'
            changed, count = interests.fix_judgements(mini, missing, company, today)
            if count:
                written = cells[judge_at]
                coded = _cells(changed.split('\n')[2])[-1]
                cells[judge_at] = written if _keeps_reason(written, coded, missing, company) else enrich_reason(written, coded)
        if prepare_at is not None and prepare_at < len(cells):
            cells[prepare_at] = checked_prepare(cells[prepare_at], excerpt)
        if judge_at is not None and judge_at < len(cells) and '—' in cells[judge_at]:
            head, _, reason = cells[judge_at].partition('—')        # 이유도 앞 대목만(실측: 조건을 줄줄이 적어 120자를 넘겼다)
            cells[judge_at] = f'{head.strip()} — {short_summary(reason.strip(), REASON_CHARS)}'
        if cells != before:
            fixed += sum(1 for old, new in zip(before, cells) if old != new)
            indent = line[:len(line) - len(line.lstrip())]
            lines[index] = indent + '| ' + ' | '.join(cells) + ' |'
    return '\n'.join(lines), fixed


_SUMMARY_LINE = re.compile(r'^[\s*#>-]*이번\s*주\s*마감\s*\d+\s*건')
_FIRST_SECTION = re.compile(r'^\s*(?:#{1,6}\s*|\*\*)\s*(?:\d+[.)]\s*)?이번\s*주\s*마감\s*(?:\*\*)?\s*[:：]?\s*$')


def trim_preamble(answer: str) -> str:
    """보고 앞에 붙은 작업 메모를 뗀다. 보고는 요점 한 줄("이번 주 마감 N건 …")로 시작해야 하는데, 실측에서 모델이 고르던 메모
    (공고 번호 목록, "분류:", "제외합니다")를 그 앞에 그대로 적어 메일·대화에 실렸다. 요점 줄이 있으면 그 앞을, 없으면 첫 부분 제목
    ("**이번 주 마감**") 앞을 뗀다. 둘 다 없으면 그대로 둔다."""
    lines = (answer or '').split('\n')
    start = next((at for at, line in enumerate(lines) if _SUMMARY_LINE.match(line)), None)
    if start is None:
        start = next((at for at, line in enumerate(lines) if _FIRST_SECTION.match(line)), None)
    if not start or not any(line.strip() for line in lines[:start]):
        return answer
    return '\n'.join(lines[start:]).strip()


async def notice_excerpts(hub: Any, ids: list[str], timeout: float = 90.0) -> dict[str, dict[str, Any]]:
    """공고문 발췌를 자료 서버에서 직접 받는다(공고 번호 → 결과). 서버가 없거나 답하지 않으면 받은 것까지만."""
    found: dict[str, dict[str, Any]] = {}
    if hub is None or not ids or REQUIREMENTS not in getattr(hub, 'tools', {}):
        return found

    async def batch(part: list[str]) -> None:
        result = await hub.call(REQUIREMENTS, {'notice_ids': part})
        if result.is_error:
            return
        try:
            data = json.loads(result.text)
        except ValueError:
            return
        for entry in data.get('results') or [] if isinstance(data, dict) else []:
            key = _PBLN.search(str(entry.get('notice_id') or '')) if isinstance(entry, dict) else None
            if key:
                found[key[0]] = entry
    try:
        await asyncio.wait_for(asyncio.gather(*(batch(ids[start:start + REQUIREMENTS_BATCH]) for start in range(0, len(ids), REQUIREMENTS_BATCH))), timeout)
    except Exception:                                    # 발췌를 못 받아도 보고는 낸다(마감일·내 조건의 다른 장치는 그대로 돈다)
        pass
    return found


_REFERENCE_LINE = re.compile(r'^\s*(?:[-*]\s*)?\[\d{1,3}\]\s*<?https?://\S+?>?\s*$')


def trim_references(answer: str) -> str:
    """보고 끝에 붙은 출처 주소 목록("[1] https://…" 줄들)을 뗀다. 출처는 앱의 출처 카드와 메일 카드의 링크가 따로 보여 준다
    (실측 7라운드: 모델이 보고 끝에 주소 9줄을 적어 메일 아래에 주소가 줄줄이 실렸다). 끝에 이어진 주소만 있는 줄만 뗀다."""
    lines = (answer or '').rstrip().split('\n')
    end = len(lines)
    while end and (not lines[end - 1].strip() or _REFERENCE_LINE.match(lines[end - 1])):
        end -= 1
    if not any(_REFERENCE_LINE.match(line) for line in lines[end:]):
        return answer
    return '\n'.join(lines[:end]).rstrip()


async def settle_report(answer: str, sources: list[dict[str, Any]], local: Any, day: str) -> str:
    """데일리 보고를 내보내기 전에 공고 표를 원자료와 맞춘다(fix_report). 내 정보는 local.profile(interests.profile_state)로,
    발췌는 local.hub 의 자료 서버에서 직접 받는다."""
    answer = trim_references(trim_preamble(answer))
    if '|' not in (answer or ''):
        return answer
    excerpts = await notice_excerpts(getattr(local, 'hub', None), report_notices(answer, sources))
    missing, company = interests.profile_state(local)
    return fix_report(answer, sources, day, missing, company, excerpts)[0]


def daily_mail(company: dict[str, Any], where: str, topics: list[str], app_url: str) -> dict[str, str]:
    """데일리 보고 메일의 머리에 넣을 것(mailer.render 의 scope·setup): 검색 조건 한 줄(지역 · 기업 형태 · 관심 분야)과,
    아는 회사 정보가 적은 사용자에게 줄 "회사 정보 고르기" 주소(앱의 /?profile=1 이 질문지를 연다)."""
    shown = topics[:1] + ([f'외 {len(topics) - 1}'] if len(topics) > 1 else [])
    scope = ' · '.join(part for part in (where, company.get('applicant') or '', ' '.join(shown)) if part)
    return {'scope': scope, 'setup': f'{app_url}/?profile=1' if app_url and mailer.sparse(company) else ''}


def from_interests(interests: list[dict[str, Any]], at: str, mail: bool, paused: bool) -> dict[str, Any] | None:
    """예전 아침 브리핑의 주제들을 맡긴 일 하나로 옮긴다."""
    lines = [f'{number}. {item["topic"]} — 찾는 것: {item.get("kind") or "공고"}' + (f', 조건: {item["conditions"]}' if item.get('conditions') else '')
             for number, item in enumerate(interests, 1) if isinstance(item, dict) and item.get('topic')]
    if not lines:
        return None
    return clean({'title': '아침 브리핑', 'what': '다음 주제마다 새 소식을 찾아, 주제별로 굵은 제목과 표로 정리한다. ' + ' '.join(lines),
                  'time': at, 'notify': 'always', 'mail': mail, 'paused': paused}, default_time=at)


def started_at(task: dict[str, Any]) -> float | None:
    """지금 하고 있는 실행이 시작된 때(epoch 초). 정해진 실행(last)과 지금 하기(last_now) 가운데 하는 중인 기록의 것."""
    moments = [float(record.get('at') or 0) for record in (task.get('last') or {}, task.get('last_now') or {}) if record.get('status') == 'running']
    return max(moments) if moments and max(moments) else None


def shown(task: dict[str, Any], running: bool = False) -> dict[str, Any]:
    """화면에 보내는 일 하나(기억해 둔 주소 목록 같은 것은 빼고). started: 하는 중이면 시작한 때(epoch 초), 아니면 None.
    added: 데일리 보고의 topics 가운데 에이전트가 스스로 더한 것."""
    last = task.get('last') or {}
    now = task.get('last_now') or {}
    return {**{key: task.get(key) for key in ('id', 'title', 'what', 'days', 'time', 'notify', 'mail', 'paused')}, 'when': when_text(task),
            'now': {key: now.get(key) for key in ('day', 'status', 'at', 'note')} if now else None,      # 지금 하라고 한 것의 기록(정해진 실행과 따로)
            'kind': task.get('kind') or '', 'date': task.get('date') or '', 'topics': list(task.get('topics') or []), 'added': added_topics(task),
            'running': running, 'started': started_at(task) if running else None, 'last': {key: last.get(key) for key in ('day', 'status', 'at', 'note')} if last else None,
            'feedback': {entry['day']: entry['value'] for entry in task.get('feedback') or []}}


def note(tasks: list[dict[str, Any]], limit: int, mail_ok: bool, default_time: str, now: datetime | None = None,
         notes: list[dict[str, Any]] | None = None) -> str:
    """에이전트 대화에서 모델에 덧붙이는 안내: 여기가 어떤 대화인지, 지금 맡은 일이 무엇인지."""
    now = now or datetime.now()

    def line(task: dict[str, Any]) -> str:
        kind = ' · 데일리 보고(매일 보내는 보고, 새 소식이 없어도 보냄)' if task.get('kind') == DAILY else ''
        notify = '' if kind else (' · 새 것이 있을 때만 알림' if task['notify'] == 'new' else ' · 할 때마다 알림')
        topics = f'\n  챙겨 보는 주제(topics): {", ".join(task.get("topics") or []) or "(없음)"}' if task.get('kind') == DAILY else ''
        return (f'- task_id {task["id"]}: "{task["title"]}" · {when_text(task)}{kind}{notify}'
                f'{" · 메일로도 보냄" if task.get("mail") else ""}{" · 멈춰 둠" if task.get("paused") else ""}\n  내용: {task["what"]}{topics}')
    listing = '\n'.join(line(task) for task in tasks) or '- (아직 없음)'
    return f'''

여기는 사용자의 에이전트 대화입니다. 지금은 {now.strftime("%Y-%m-%d")}({DAY_NAMES[DAYS[now.weekday()]]}요일) {now.strftime("%H:%M")}입니다.
- 사용자가 계속 챙겨 달라고 하는 일은 save_task 로 맡아 두고, 무엇을 언제 알려 줄지 한두 문장으로 확인해 줍니다. 시각을 말하지 않았으면 {default_time} 입니다.
- 정한 날에 한 번만 알려 달라는 말(예: "마감 사흘 전에 알려줘")은 save_task 에 date 를 주어 맡습니다. 공고의 마감일에서 날을 셈해 정합니다.
- 맡아 둔 일의 결과는 이 대화에 "[맡긴 일 실행]"으로 시작하는 차례 뒤에 올라옵니다. 사용자가 그 결과를 보고 바꿔 달라고 하면 그 일의 what 을 고쳐 저장합니다.
- 데일리 보고에 분야·주제를 더하거나 빼 달라고 하면 그 일의 topics 를 고쳐 저장합니다(사용자의 관심 분야도 함께 바뀝니다).
- 맡아 둔 일을 지금 한 번 해 보라거나 어떻게 오는지 받아 보고 싶다고 하면 run_task_now 를 부릅니다.
- 한 번만 찾아 달라는 말이나 보통 질문에는 평소처럼 도구로 찾아 답합니다. 일을 저장하지 않습니다.
- 맡을 수 있는 일은 데일리 보고 말고 {limit}개까지입니다.{"" if mail_ok else " 이 계정은 메일을 받을 수 없어(주소가 없거나 메일 받기를 꺼 둠) 결과를 메일로는 보낼 수 없습니다."}
- task_id 는 답에 쓰지 않고 일의 이름으로 말합니다.
- 아래 목록이 지금 실제로 맡아 둔 일의 전부입니다. 앞선 대화에서 저장했다고 한 일이라도 목록에 없으면 사용자가 지운 것이니, 다시 맡기면 새로 저장합니다.
  저장했다거나 고쳤다고 말하려면 이번 차례에 save_task 를 불러 성공해야 합니다.

- 사용자가 앞으로도 계속 적용할 자기 사정이나 취향을 말하면 save_note 로 메모해 둡니다. 한 가지 일에만 해당하면 메모가 아니라 그 일의 what 을 고칩니다.
  메모는 사용자가 화면에서 볼 수 있습니다. 답할 때 메모를 반영하되 note_id 는 답에 쓰지 않습니다.

지금 맡아 둔 일:
{listing}

지금 적어 둔 메모:
{notes_text(notes or [], ids=True) or "- (아직 없음)"}'''


class Desk:
    """에이전트 대화에서만 모델에 주는 도구(맡긴 일 저장·지우기·지금 하기, 메모). load/save/remove 는 그 계정의 일을 읽고 쓰는 함수다.
    run_now: 일 하나를 지금 하기 시작하는 함수(task_id → 모델에 돌려줄 한 줄). 없으면 run_task_now 를 주지 않는다."""

    def __init__(self, load: Callable[[], list[dict[str, Any]]], save: Callable[[dict[str, Any]], None], remove: Callable[[str], None],
                 limit: int = 10, mail_ok: bool = False, default_time: str = '10:00',
                 notes: Callable[[], list[dict[str, Any]]] | None = None, keep_notes: Callable[[list[dict[str, Any]]], None] | None = None, earliest: str = '',
                 run_now: Callable[[str], Awaitable[str]] | None = None):
        self.load, self.save, self.remove, self.limit, self.mail_ok, self.default_time = load, save, remove, limit, mail_ok, default_time
        self.earliest = earliest                             # 그날 자료 갱신이 도는 시각(minutes_late 참고)
        self.notes, self.keep_notes = notes, keep_notes      # 메모를 읽고 쓰는 함수(없으면 메모 도구를 주지 않는다)
        self.run_now = run_now

    def specs(self) -> list[dict[str, Any]]:
        return SPECS + (RUN_SPECS if self.run_now else []) + (NOTE_SPECS if self.notes and self.keep_notes else [])

    def _note(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        notes, wanted = self.notes(), str(arguments.get('note_id') or '').strip()
        try:
            if name == 'delete_note':
                found = next((entry for entry in notes if entry['id'] == wanted), None)
                if found is None:
                    raise TaskError('그 note_id 의 메모가 없습니다')
                self.keep_notes([entry for entry in notes if entry['id'] != wanted])
                return ToolResult(json.dumps({'deleted': found['text']}, ensure_ascii=False), summary={'note': found['text'][:60], 'deleted': True})
            saved, entry = put_note(notes, arguments.get('text'), wanted)
        except TaskError as exc:
            listing = notes_text(notes, ids=True) or '없음'
            return ToolResult(f'{exc}. 지금 적어 둔 메모:\n{listing}', is_error=True)
        self.keep_notes(saved)
        return ToolResult(json.dumps({'noted': entry['text'], 'note_id': entry['id']}, ensure_ascii=False), summary={'note': entry['text'][:60]})

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult | None:
        if name not in NAMES:
            return None
        if name in ('save_note', 'delete_note'):
            return self._note(name, arguments) if self.notes and self.keep_notes else None
        if name == 'run_task_now' and not self.run_now:
            return None
        known = self.load()
        wanted = str(arguments.get('task_id') or '').strip()
        found = next((task for task in known if task['id'] == wanted), None)
        listing = ', '.join(f'{task["id"]}("{task["title"]}")' for task in known) or '없음'
        if wanted and found is None:
            return ToolResult(f'그 task_id 의 일이 없습니다. 지금 맡아 둔 일: {listing}', is_error=True)
        if name == 'delete_task':
            if found is None:
                return ToolResult(f'지울 일의 task_id 를 주세요. 지금 맡아 둔 일: {listing}', is_error=True)
            self.remove(found['id'])
            return ToolResult(json.dumps({'deleted': found['title']}, ensure_ascii=False), summary={'task': found['title'], 'deleted': True})
        if name == 'run_task_now':
            if found is None:
                return ToolResult(f'지금 할 일의 task_id 를 주세요. 지금 맡아 둔 일: {listing}', is_error=True)
            told = await self.run_now(found['id'])
            return ToolResult(json.dumps({'started': found['title'], 'note': told}, ensure_ascii=False), summary={'task': found['title'], 'started': True})
        if found is None and sum(task.get('kind') != DAILY for task in known) >= self.limit:
            return ToolResult(f'맡을 수 있는 일은 {self.limit}개까지입니다. 지금 맡아 둔 일: {listing}. 하나를 지우거나 고치겠느냐고 사용자에게 물으세요.', is_error=True)
        arguments = {key: value for key, value in arguments.items() if key != 'kind'}      # 데일리 보고는 화면의 첫 만남에서만 만든다
        today = datetime.now().strftime('%Y-%m-%d')
        try:
            task = clean(arguments, found, self.default_time)
            if task.get('date') and task['date'] < today and arguments.get('date'):
                raise TaskError(f'date 는 오늘({today})이거나 그 뒤여야 합니다')
        except TaskError as exc:
            return ToolResult(f'{exc}. 고쳐서 다시 호출하세요.', is_error=True)
        remark = ''
        if task['mail'] and not self.mail_ok:
            task['mail'], remark = False, ' 이 계정에는 메일 주소가 없어(또는 메일 받기를 꺼 두어) 메일로는 보내지 못합니다(대화에만 올립니다). 사용자에게 그렇게 알리세요.'
        if arguments.get('topics') is not None and task.get('kind') != DAILY:
            remark += ' topics 는 데일리 보고에만 씁니다(이 일에는 적용하지 않았습니다).'
        self.save(task)
        late = minutes_late(task, datetime.now(), self.earliest)
        if not task['paused'] and late is not None and late >= 0 and (task.get('last') or {}).get('day') != today:
            remark += ' 오늘 할 시각이 이미 지나서, 잠시 뒤 첫 결과가 이 대화에 올라옵니다. 사용자에게 그렇게 알리세요.'
        result = {'saved': task['title'], 'task_id': task['id'], 'schedule': when_text(task), 'notify': task['notify'], 'mail': task['mail'],
                  'paused': task['paused'], **({'topics': task['topics']} if task.get('kind') == DAILY else {}),
                  'note': '저장했습니다. 무엇을 언제 알려 줄지 한두 문장으로 확인해 주세요.' + remark}
        return ToolResult(json.dumps(result, ensure_ascii=False), summary={'task': task['title'], 'when': when_text(task)})
