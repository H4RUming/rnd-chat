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

from . import conditions, interests, mailer
from .llm import background_gate, careful
from .tools import ToolResult

DAYS = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')
DAY_NAMES = dict(zip(DAYS, '월화수목금토일'))
_DAY_WORDS = {**{name: key for key, name in DAY_NAMES.items()}, **{f'{name}요일': key for key, name in DAY_NAMES.items()},
              'monday': 'mon', 'tuesday': 'tue', 'wednesday': 'wed', 'thursday': 'thu', 'friday': 'fri', 'saturday': 'sat', 'sunday': 'sun'}
NOTIFY = ('always', 'new')
QUIET = '새 소식 없음'
MAX_SEEN = 3000                  # 일 하나가 기억하는 "이미 보여 준 자료" 수
STATE = ('last', 'last_now', 'last_ok', 'seen', 'created', 'feedback', 'added', 'pblntf_seen')      # 실행하면서 붙는 값(모델이 고치는 값이 아니다)
# added: 데일리 보고의 topics 가운데 에이전트가 스스로 더한 것(화면에 표시한다). 모델은 save_task 로 이 값을 바꾸지 못한다
MAX_NOTES, NOTE_CHARS = 30, 200  # 메모의 수와 길이
REACTIONS = {'up': '좋았다', 'down': '별로였다'}
DAILY, DAILY_TITLE = 'daily', '데일리 보고'
NOTICE_COLUMNS = ('공고명', '지역', '신청 마감', '사업 내용', '지원 금액', '준비할 것', '내 조건')      # 데일리 보고의 공고 표(메일은 이것을 공고마다 카드로 싣는다).
# 8라운드: "내용 요약" → "사업 내용"(제목만으로는 무슨 사업인지 모른다는 사용자 의견). 메일·화면은 칸을 머리글 이름으로 찾아 옛 보고도 읽는다
# 9라운드: "지원 금액"을 따로 둔다(메일에 금액도 나오면 좋겠다는 사용자 의견 — 단계·연차별로 얼마씩, 공고에 적힌 총액)
# 신청 대상은 칸으로 두지 않는다(받는 공고가 이미 사용자에게 맞춘 것이라, 판정을 가르는 조건만 내 조건의 이유에 적는다)
NOTICE_HEADER = '| ' + ' | '.join(NOTICE_COLUMNS) + ' |'


# 데일리 보고의 공고 한 줄을 공고마다 따로 쓰게 할 때의 칸 규칙(rows.py). 지원 금액은 공고문 전체로 따로 쓴다(money_one)
CELL_RULES = """- 지역: 공고의 대상 지역(전국 공고면 "전국").
- 사업 내용: 제목만으로는 무슨 사업인지 알기 어려우니 두 문장으로 풀어 씁니다(문장마다 70자 안팎, 합쳐 150자 이내).
  첫 문장은 어떤 사업이고 뽑힌 기업이 실제로 무엇을 받거나 하게 되는지(컨설팅을 받는다, 시제품을 만든다, 해외 전시에 나간다 등)를 쉬운 말로,
  둘째 문장은 무엇을 지원받는지(금액은 쓰지 않습니다. 금액은 따로 씁니다).
  예: "제조 중소기업이 공장 설비에 AI를 붙이도록 전문기관이 진단부터 실증까지 함께하는 사업. 선정 기업은 공정 진단 컨설팅과 AI 솔루션 구축비를 지원받는다."
  제목을 되풀이하지 않습니다. 약어·사업 이름(예: SECaaS, GRC)은 발췌에 풀이가 있을 때만 풀어 씁니다.
  발췌(overview·support)에 적힌 대로 쓰고, 발췌에 없는 목적·대상·조건은 쓰지 않습니다. 발췌에 지원 내용이 없으면 둘째 문장은 "지원 내용 공고문 확인 필요".
- 준비할 것: 신청할 때 내거나 갖춰야 할 것을 짧은 명사로 2~5개, " · "로 잇습니다(예: "사업계획서 · 중소기업확인서 · 국세·지방세 납세증명서").
  제출 서류는 발췌의 documents, 사전 요건(예: 사전 진단 완료, 기업부설연구소 보유)은 eligibility 에서 공고문의 말 그대로. 서식 번호·비고·부수 빼기.
  흔히 내는 서류라도 발췌에 없으면 넣지 않습니다. 찾지 못하면 "공고문 확인"이라고만.
- 내 조건: 가능 / 확인 필요 / 불가 가운데 하나 + " — 이유". 판정은 위 내 정보 안내대로 하고, 이유는 110자 이내로 그 공고의 판정을 가르는
  신청 자격(발췌의 eligibility)과 내 정보가 그에 비해 어떤지를 함께 적습니다. 예:
  "가능 — 강원 소재 중소기업 대상, 춘천 소재 법인 중소기업으로 충족"
  "확인 필요 — 제조업·정보통신업 중소기업만 신청 가능, 업종 미입력"
  "업종 미입력"처럼 빈 항목 이름만 적지 않고 공고의 조건을 앞에 둡니다. 내 정보가 비어 있거나 판정에 필요한 항목을 모르면 "가능"이라 쓰지 않고
  "확인 필요 — " 뒤에 공고문의 핵심 신청 자격을 적습니다. 내 정보를 알려 달라는 말은 쓰지 않습니다."""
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


# 새 공고가 맨 위(12-16 교수: 마감보다 새 공고가 중요하다)
SECTIONS = (('새 공고', '새 공고'), ('대화', '대화에서 찾던 공고'), ('마감', '이번 주 마감'), ('접수 중', '지금 신청할 수 있는 공고'), ('예정', '접수 예정'))
RECENT_DAYS = 14                 # "대화에서 찾던 공고"가 돌아보는 대화 기간
RECENT_QUESTIONS, RECENT_NOTICES = 15, 20


def section_key(title: str) -> str:
    """데일리 보고의 부분 제목 → 부분 이름(SECTIONS 의 앞 값). 공고 부분이 아니면(챙길 일 등) 빈 글."""
    title = re.sub(r'\s+', ' ', title or '')
    if '공시' in title:                                   # IRIS 인터넷 공시 부분(코드가 쓴 것)은 공고 부분이 아니다
        return ''
    if '대화' in title or '찾던' in title:
        return '대화'
    if '예정' in title:
        return '예정'
    if '마감' in title:
        return '마감'
    if '새' in title:
        return '새 공고'
    return '접수 중' if re.search(r'신청\s*(?:할\s*수\s*있는|가능)|접수', title) else ''


REQUIRED_SECTIONS = ('새 공고', '마감', '접수 중', '예정')      # 실을 것이 없어도 "없음"으로 남기는 부분(대화에서 찾던 공고·챙길 일은 없으면 뺀다)


def is_daily_order(question: str) -> bool:
    """데일리 보고를 쓰라는 글(daily_instruction)인가."""
    return (question or '').startswith('[맡긴 일 실행]') and '데일리 보고' in (question or '')[:200]


def missing_sections(answer: str, report: bool = False) -> list[str]:
    """데일리 보고(표로 쓴 것이든 고르기만 한 것이든)에서 빠진 부분의 제목(REQUIRED_SECTIONS 가운데 제목 줄이 없는 것). 부분 제목이 하나도 없으면 빈 목록.
    report 가 참이면(데일리 보고를 쓰라고 시킨 답) 부분 제목이 하나도 없는 글도 모든 부분이 빠진 것으로 본다
    (12-11 실측: 부분 없이 글머리표 요약만 쓴 보고가 그대로 나갔다)."""
    counts = tally(answer)
    if not counts:                                       # 부분 제목이 하나도 없는 글(보고가 아닌 답)
        return [title for key, title in SECTIONS if key in REQUIRED_SECTIONS] if report and (answer or '').strip() and not is_quiet(answer) else []
    return [title for key, title in SECTIONS if key in REQUIRED_SECTIONS and key not in counts]


def sections_note(missing: list[str]) -> str:
    """빠진 부분이 있는 보고를 한 번 돌려보낼 때의 글."""
    names = ', '.join(f'"{title}"' for title in missing)
    return (f'[답을 내기 전 확인] 보고에 {names} 부분이 없습니다. 이 부분은 실을 것이 없어도 굵은 제목과 "없음" 한 줄로 남깁니다. '
            '빠진 부분을 정해진 차례 자리에 넣어 보고 전체를 다시 쓰세요. 앞에서 찾은 결과에서 고르고(필요하면 더 찾아도 됩니다), '
            '앞 부분에 이미 실은 공고는 다시 싣지 않습니다. 나머지 부분은 그대로 둡니다.')


def tally(answer: str) -> dict[str, int]:
    """데일리 보고의 부분별 공고 수(공고 표의 줄 수). {'대화': n, '마감': n, '새 공고': n, '접수 중': n, '예정': n} 가운데 찾은 것만.
    공고 표(머리글에 공고명과 마감이 있는 표)만 센다(같은 부분 아래 다른 표가 있어도 공고 수에 넣지 않는다)."""
    counts: dict[str, int] = {}
    current, table = '', None                           # table: 지금 읽는 표가 공고 표인지(None 이면 표 밖)
    for line in (answer or '').split('\n'):
        stripped = line.strip()
        heading = _SECTION.match(stripped) if (stripped.startswith('#') or (stripped.startswith('**') and stripped.rstrip().endswith('**'))) else None
        if heading:
            title = heading.group(1)
            current = section_key(title)
            if current:
                counts.setdefault(current, 0)
            table = None
            continue
        if not stripped.startswith('|'):
            table = None
            rest = _REST.match(stripped)
            if current and rest:                        # "그 밖에 N건": 메일에 싣지 않은 나머지도 그 부분의 공고 수다
                counts[current] += int(rest[1])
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
    notices = pblntf_count(answer)
    if counts or notices:
        parts = [f'{name} {counts[key]}건' for key, name in (('새 공고', '새 공고'), ('마감', '이번 주 마감')) if counts.get(key)]
        if notices:
            parts.insert(0, f'새 인터넷 공시 {notices}건')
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
                      others: list[dict[str, Any]] | None = None, checklists: list[dict[str, Any]] | None = None,
                      recent: dict[str, Any] | None = None) -> str:
    """데일리 보고를 쓰게 하는 글. 새 소식이 없는 날에도 쓸모 있는 보고가 나오게, 챙겨 볼 것을 차례대로 시킨다.
    conditions: 사용자가 고른 검색 조건 한 줄. others: 그 밖에 맡아 둔 일. checklists: 준비 중인 것({title, due, done, total}).
    recent: 최근 대화({'questions': [{day, question}], 'notices': [{n, title, end, day, talk}]}) — "대화에서 찾던 공고"의 근거.
    notices 의 n 은 이 대화의 출처 번호다(코드가 미리 출처로 올려 둔다)."""
    today = date.fromisoformat(day)
    soon = (today + timedelta(days=6)).isoformat()
    topics = ', '.join(task.get('topics') or []) or '(정하지 않음 — 검색 조건과 메모에 맞는 공고 전반)'
    fresh = (f'{since} 이후 새로 등록된 공고(posted_from 에 {since})' if since else '최근 2주 사이에 새로 등록된 공고')
    tracking = '\n'.join(f'- {entry["title"]} · {when_text(entry)}: {entry["what"][:160]}' for entry in others or []) or '- (없음)'
    preparing = '\n'.join(f'- {entry.get("title")}' + (f' · 마감 {entry["due"]}' if entry.get('due') else '')
                          + (f' · {entry.get("done", 0)}/{entry.get("total", 0)} 준비함' if entry.get('total') else '') for entry in checklists or []) or '- (없음)'
    chores = ('6. 챙길 일: 위 "맡아 둔 다른 일"과 "준비 중인 것" 가운데 오늘 짚을 것(마감이 다가오는 것, 아직 준비하지 못한 것).' if others or checklists
              else '6. 챙길 일: 맡아 둔 다른 일도 준비 중인 것도 없으니 이 부분은 쓰지 않습니다.')
    asked = '\n'.join(f'- ({entry["day"]}) {entry["question"]}' for entry in (recent or {}).get('questions') or []) or '- (없음)'
    seen = '\n'.join(f'- [{entry["n"]}] {entry["title"]} · 마감 {entry.get("end") or "상시"} · {entry["day"]} 대화 "{entry["talk"]}"'
                     for entry in (recent or {}).get('notices') or []) or '- (없음)'
    return f'''[맡긴 일 실행] 오늘은 {day}({DAY_NAMES[DAYS[today.weekday()]]}요일)입니다. 사용자에게 매일 보내는 데일리 보고를 쓸 차례입니다.
이 보고는 새 소식이 없는 날에도 메일로 갑니다. "{QUIET}"으로 끝내지 말고, 오늘 사용자가 챙겨 볼 것을 정리합니다.

챙겨 보는 분야·주제: {topics}
검색 조건: {conditions or '전국 · 접수 중'}
{_about(task, notes)}
지금 맡아 둔 다른 일:
{tracking}

준비 중인 것:
{preparing}

최근 {RECENT_DAYS}일 동안 사용자가 대화에서 물은 것:
{asked}

최근 대화에서 답에 실렸던 공고(아직 마감 전, 번호는 이 대화의 출처 번호):
{seen}

담을 것(차례대로):
1. 새 공고: {fresh}.
2. 대화에서 찾던 공고: 위 "대화에서 물은 것"·"답에 실렸던 공고"와 직접 이어지는 공고(지금 신청할 수 있거나 접수 예정인 것).
   물은 내용에 맞는 공고를 도구로 새로 찾아도 됩니다. 물은 것과 낱말만 스치는 공고는 싣지 않습니다. 없으면 이 부분은 뺍니다.
3. 이번 주 마감: 오늘부터 {soon} 사이에 신청이 마감되는 공고.
4. 지금 신청할 수 있는 공고: 지금 접수 중인 것 가운데 앞에 싣지 않은 것.
5. 접수 예정: 신청 시작일이 오늘 뒤인 공고 가운데 앞에 싣지 않은 것.
{chores}

고르는 법(가장 중요. 많이 싣는 것보다 맞는 것만 싣는 것이 낫습니다):
- 분야·주제가 공고의 지원 대상·내용과 직접 맞는 것만 싣습니다. 제목에 낱말이 스치기만 한 것(전시회 참가, 정부 포상, 학위과정 모집,
  분야와 무관한 인증·장비 사업 등)은 싣지 않습니다.
- 내 정보(기업 정보)가 있으면 공고문의 신청 자격과 대조해 불가인 것은 빼고, 확인 필요인 것은 이유를 적어 싣습니다.
- 한 공고는 한 부분에만 싣습니다(위 차례에서 먼저 해당하는 곳). 같은 공고의 재공고·수정 공고는 최신 것 하나만 싣습니다.
- 부분마다 맞는 정도가 높은 공고부터 차례로 적습니다. 많으면 모두 적습니다(앞의 7건은 메일 표에, 나머지는 전체 목록에 실립니다).
- 도구로 직접 찾습니다. 결과가 많으면 전체 확인(review_all)으로 끝까지 본 뒤 고릅니다.
- 실을 만한 공고는 공고 ID 들을 get_history_requirements 에 한꺼번에 넣어 발췌를 받고, 신청 자격을 내 정보와 대조해 고릅니다.

쓰는 법(공고 표와 칸은 코드가 공고문을 읽어 공고마다 따로 씁니다. 여기서는 어느 공고를 어느 부분에 실을지만 정합니다):
- 부분마다 굵은 제목("**새 공고**", "**대화에서 찾던 공고**", "**이번 주 마감**", "**지금 신청할 수 있는 공고**", "**접수 예정**", "**챙길 일**")을 달고,
  그 아래 실을 공고를 한 줄에 하나씩 출처 번호로만 적습니다: "- [12]"
  실을 것이 없는 부분은 "없음" 한 줄만(관계없는 자료로 채우기 금지).
- "대화에서 찾던 공고"의 줄에만 번호 뒤에 찾던 이유를 40자 안팎으로 붙입니다: 어느 날 무엇을 물은 것과 이어지는지
  (예: "- [3] 12-03 '의료영상 AI 실증' 질문", "- [5] 12-05 대화 답에 실린 공고"). 위 목록에 없는 날짜·질문은 쓰지 않습니다.
  "대화 답에 실린 공고"는 위 "답에 실렸던 공고" 목록에 번호가 있는 공고에만 씁니다. 새로 찾은 공고는 이어지는 질문을 적습니다.
- "챙길 일"은 짧은 글머리표로 씁니다.
- 요점 줄, 공고 제목, 사업 내용·금액·준비할 것·판정, 표는 쓰지 않습니다(코드가 씁니다).
- 인사·맺음말·되묻기·출처 주소 목록 금지(출처는 번호만).'''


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


class _NoticeIds:
    """글·주소에서 공고 번호를 찾는다: 기업마당 PBLN_…, IRIS IRIS_…(IRIS 주소의 ancmId=… 도 IRIS_… 로 읽는다).
    search 는 [0] 이 공고 번호인 것(없으면 None), findall 은 공고 번호 목록을 준다."""
    _FOUND = re.compile(r'PBLN_\d{6,20}|IRIS_\d{4,10}|iris\.go\.kr/[^\s"\'<>)]*?[?&]ancmId=(\d{4,10})')

    def _id(self, match: re.Match) -> str:
        return 'IRIS_' + match[1] if match[1] else match[0]

    def search(self, text: str) -> tuple[str] | None:
        match = self._FOUND.search(text or '')
        return (self._id(match),) if match else None

    def findall(self, text: str) -> list[str]:
        return [self._id(match) for match in self._FOUND.finditer(text or '')]


_PBLN = _NoticeIds()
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



# ── 지원 금액: 발췌에 적힌 금액·기간만 남기기 ───────────────────────
# 9라운드(사용자 의견 "메일에 금액도"): 단계·연차별로 얼마씩, 총 얼마인지를 따로 칸에 적는다. 모델은 금액을 더하거나 단위를 바꾸다
# 틀리기 쉬워, 발췌에 없는 금액·비율·기간·낱말이 든 항목은 통째로 뺀다. 그래서 총액도 공고에 적힌 것만 남는다(코드가 더해 만들지 않는다 —
# 다음 단계에는 일부만 올라가는 사업이 많아 더한 값은 받는 돈이 아니다). 글을 지어 넣지 않고 모델이 쓴 항목을 덜어 낼 뿐이다.
UNKNOWN_MONEY = '공고문 확인'
MONEY_ITEMS, MONEY_CHARS = 4, 170
_MONEY_SPLIT = re.compile(r'\s+[·•ㆍ]\s+|\s*;\s*|\n')
# 비율은 지원·부담에 대한 것일 때만 금액으로 친다(실측 12-02: "10개사(강원 소재 50%, 그 외 50%)"처럼 뽑는 몫의 비율이 금액 칸에 남았다)
_PRICED_RATE = re.compile(r'지원|부담|보조|분담|비용|사업비|매칭|감면|할인')
# 돈을 받지 않고 서비스·장비를 쓰는 사업은 "무상", "부담 없음"이 이 칸의 알맹이다(실측 12-03: "고성능 컴퓨터(HPC) 무상 이용 지원"이
# 금액이 없다고 "공고문 확인"이 됐다). 이 말도 낱말 검사를 거쳐 공고문에 있을 때만 남는다
_FREE = re.compile(r'무상|무료|전액|부담\s*(?:없음|없이|없는)|비용\s*없')
_COUNTED = re.compile(r'\d+(?:\.\d+)?\s*(?:개월|년\s*차|차\s*년도|년|주|일|회|개사|개\s*기업|명|단계|차)')
# 금액 앞뒤에 붙는 흔한 말(공고문에 그 글자가 없어도 뜻을 지어내지 않는다)
_MONEY_WORDS = {'최대', '최고', '이내', '이하', '내외', '한도', '까지', '상당', '수준', '약', '총', '총액', '합계', '월', '연', '연간', '매월', '매년',
                '지원', '지원금', '정부', '정부지원금', '국비', '보조금', '자부담', '부담', '기업부담', '사업비', '총사업비', '현금', '현물', '원',
                '기업당', '과제당', '업체당', '팀당', '개사당', '인당', '건당', '기업', '과제', '등', '및', '각', '또는', '부터', '협약일', '협약',
                '기간', '단계', '차', '년차', '차년도', '의', '중', '내', '별'}


def _unbacked_word(item: str, bare_backing: str) -> str:
    """금액·비율·횟수를 뺀 나머지 낱말(단계에서 하는 일 등) 가운데 발췌에 글자로 없는 첫 낱말(끝의 조사는 떼고 본다). 모두 있으면 ''."""
    rest = _PERCENT.sub(' ', _MONEY.sub(' ', _COUNTED.sub(' ', item)))
    for raw in re.split(r'[\s·・‧/:：()\[\]~,.\-→>]+', rest):
        word = _bare(raw)
        if not word or any(char.isdigit() for char in word) or word in _MONEY_WORDS:
            continue
        stem = _PARTICLE.sub('', word)
        if word in bare_backing or (len(stem) >= 2 and stem in bare_backing) or stem in _MONEY_WORDS or len(stem) < 2:
            continue
        return raw.strip()
    return ''


def _backed_words(item: str, bare_backing: str) -> bool:
    return not _unbacked_word(item, bare_backing)


# R&D 공고는 금액을 "[단위 : 억원] … 12.9(11.02+1.88) 132.75(113.75+19)"처럼 단위를 표 머리에만 적는다(실측 12-03: 대구 AX R&D).
# 그 단위 뒤의 수는 그 단위의 금액으로 본다(공고문에 있는 수만 더할 뿐 새 금액을 만들지 않는다).
# 표 머리의 단위는 "(단위 : 천원)", "지원금액(천원)"처럼도 적는다(실측 12-03: 스마트 휴머니제이션 공고)
_TABLE_UNIT = re.compile(r'단위\s*[:：]?\s*(억|천만|백만|만|천)\s*원|[(（]\s*(억|천만|백만|만|천)\s*원\s*[)）]')
_LINE_UNIT = re.compile(r'(억|천만|백만|만|천)\s*원')
_LAYOUT_TABLE = re.compile(r'\[표 \d+ 시작\](.*?)\[표 \d+ 끝\]', re.S)      # read_history_layout 의 표 자리
_TABLE_NUMBER = re.compile(r'(?<![\d.,])(\d+(?:,\d{3})*(?:\.\d+)?)(?![\d.,]|\s*(?:%|원|조|억|천|백|만|년|월|일|개|명|차|단계|건|회|시|분|쪽))')


def _table_money(text: str) -> set[int]:
    """수와 단위가 떨어져 적힌 금액(원). (1) 표 머리의 단위 표기 뒤 600자 안의 수를 그 단위로, (2) 한 줄 안에 단위("백만원")와 수가
    함께 있으면 그 수를 그 단위로 셈한다 — PDF 표에서 뽑은 글은 칸 순서가 섞여 "최대 백만원 건50"처럼 된다(실측 12-03).
    공고문에 있는 수와 단위를 짝지을 뿐 새 수를 만들지 않는다."""
    values = set()
    text = text or ''
    for found in _TABLE_UNIT.finditer(text):
        unit = found.group(1) or found.group(2)
        for number in _TABLE_NUMBER.findall(text[found.end():found.end() + 600]):
            values.add(round(float(number.replace(',', '')) * _UNITS[unit]))
    for segment in _LAYOUT_TABLE.findall(text):          # 표 머리의 단위는 그 표 안의 수 모두에 붙는다
        units = {first or second for first, second in _TABLE_UNIT.findall(segment)}
        for number in _TABLE_NUMBER.findall(segment) if units else []:
            values.update(round(float(number.replace(',', '')) * _UNITS[unit]) for unit in units)
    for line in text.split('\n'):
        units = set(_LINE_UNIT.findall(line))
        if not units:
            continue
        for number in _TABLE_NUMBER.findall(line):
            values.update(round(float(number.replace(',', '')) * _UNITS[unit]) for unit in units)
    return values


# "현금"은 우리가 내는 몫(현금 부담 10% 이상)에 흔히 쓰여 낱말 검사를 지나간다. 받는 돈을 현금이라 한 항목은 공고문이 현금으로
# 준다고 적었을 때만 남긴다(사용자 의견 12-03: R&D 연구개발비를 현금으로 주는 것처럼 읽히면 안 된다)
_CASH_CLAIM = re.compile(r'현금(?!\s*(?:으로\s*)?(?:부담|매칭|출자|비율|대응))')
_CASH_BACKED = re.compile(r'현금\s*(?:으로\s*)?(?:지원|지급|지원금|보조)')


# 돈을 주지 않는 사업(기술지도·교육·장비 이용)은 "공고문 확인" 대신 "금액 지원 없음 — 무엇을 지원"으로 적는다(사용자 의견 12-03: 금액이
# 없으면 공고를 확인하라는 말이 아니라 금액 지원이 아닌 공고라고 알려야 한다). 공고문 전체를 읽은 칸에서만 받는다(발췌는 일부라
# 금액 대목이 빠져 있을 수 있다). 공고문에 지원·사업비 같은 말과 함께 적힌 금액이나 단위 표기("단위 : 억원")가 있으면 받지 않는다.
NO_MONEY = '금액 지원 없음'
_NO_MONEY = re.compile(r'^\s*(?:금액|현금|자금)\s*지원\s*(?:없음|없는\s*사업|아님)\s*[—–\-:：]?\s*')
_SUPPORT_LINE = re.compile(r'지원|한도|규모|사업비|보조|출연|국비|상금|바우처')


_NOT_SUPPORT_MONEY = re.compile(r'(?:매출|자산|자본|부채|투자|수출|연봉|임금|급여|보증|과태료|위약)[^\n]{0,12}$')


def _support_money(backing: str) -> bool:
    """공고문에 지원 금액으로 보이는 것이 있는가(지원·사업비 같은 말이 있는 줄의 금액, 또는 금액표의 단위 표기).
    "매출액 120억원 이하"처럼 자격 조건의 금액은 지원 금액으로 치지 않는다."""
    if _TABLE_UNIT.search(backing or ''):
        return True
    for line in (backing or '').split('\n'):
        if not _SUPPORT_LINE.search(line):
            continue
        if any(not _NOT_SUPPORT_MONEY.search(line[:found.start()]) for found in _MONEY.finditer(line) if _money(found.group(0))):
            return True
    return False


def _money_items(cell: str) -> list[str]:
    text = ' '.join(re.sub(r'\[\d{1,3}(?:\s*,\s*\d{1,3})*\]|\*\*|<br\s*/?>', ' ', str(cell or '')).split())
    return [item for item in (part.strip(' .,') for part in _MONEY_SPLIT.split(text)) if item and _bare(item) != _bare(UNKNOWN_MONEY)]


class _Backing:
    """근거 글에서 한 번만 셈해 두는 것: 아는 금액·비율, 견줄 모양. whole: 공고문 전체인가(발췌가 아닌가)."""

    def __init__(self, backing: str, whole: bool = False):
        self.text = str(backing or '')
        self.no_money = whole and not _support_money(self.text)
        self.money = _money(self.text) | _table_money(self.text)
        self.rates = {float(rate) for rate in _PERCENT.findall(self.text)}
        self.bare = _bare(self.text)
        self.cash = bool(_CASH_BACKED.search(self.text))


_HAN = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+')


def _item_problem(item: str, known: _Backing) -> str:
    """항목이 근거 글로 확인되지 않는 까닭(모델에 되물을 때 쓴다). 확인되면 ''."""
    said = _NO_MONEY.match(item)
    if said:
        if not known.no_money:
            return '공고문에 지원 금액이 적혀 있습니다' if known.text and _support_money(known.text) else '금액 지원이 없는지 공고문 전체로 확인하지 못했습니다'
        item = item[said.end():]
        if not item.strip():
            return ''
    unknown_money = [found.group(0).strip() for found in _MONEY.finditer(item) if not _money(found.group(0)) <= known.money]
    if unknown_money:
        return '공고문에서 찾지 못한 금액: ' + ', '.join(unknown_money)
    unknown_rates = [f'{rate}%' for rate in _PERCENT.findall(item) if float(rate) not in known.rates]
    if unknown_rates:
        return '공고문에서 찾지 못한 비율: ' + ', '.join(unknown_rates)
    unknown_counts = [found for found in _COUNTED.findall(item) if _bare(found) not in known.bare]
    if unknown_counts:
        return '공고문에서 찾지 못한 기간·수: ' + ', '.join(unknown_counts)
    foreign = [run for run in _HAN.findall(item) if run not in known.text]      # 실측 12-08: 모델이 "사업화연계是直接지원"처럼 한자를 섞어 썼다
    if foreign:
        return f'공고문에 없는 글자: "{foreign[0]}"'
    word = _unbacked_word(item, known.bare)
    if word:
        return f'공고문에 없는 말: "{word}"'
    if _CASH_CLAIM.search(item) and not known.cash:
        return '공고문은 현금으로 준다고 적지 않았습니다'
    return ''


def money_problems(cell: str, backing: str, whole: bool = True) -> list[tuple[str, str]]:
    """지원 금액 칸의 항목 가운데 근거 글로 확인되지 않는 것과 그 까닭: [(항목, 까닭)]. whole: 근거가 공고문 전체인가."""
    known = _Backing(backing, whole)
    return [(item, problem) for item in _money_items(cell) for problem in [_item_problem(item, known)] if problem]


def checked_money(cell: str, backing: str, whole: bool = False) -> str:
    """지원 금액 칸을 근거 글(발췌·출처 요약)로 맞춘다. 항목(" · " 로 나뉜 것)마다 금액·비율이 발췌에 있고, 기간·단계 같은 수(6개월, 2단계)와
    나머지 낱말도 발췌에 있을 때만 남긴다. 앞에서부터 MONEY_ITEMS 개, MONEY_CHARS 자까지. 금액·비율이 든 항목이 하나도 남지 않으면 "공고문 확인".
    whole(근거가 공고문 전체)일 때만 "금액 지원 없음 — …" 항목을 받는다(공고문에 지원 금액이 없을 때)."""
    if not str(backing or '').strip():
        return UNKNOWN_MONEY
    known = _Backing(backing, whole)
    kept: list[str] = []
    priced = False
    for item in _money_items(cell):
        if _item_problem(item, known):
            continue
        money, rates = _money(item), {float(rate) for rate in _PERCENT.findall(item)}
        said = _NO_MONEY.match(item)
        if said:                                         # 모양을 "금액 지원 없음 — …"으로 맞춘다
            item = NO_MONEY + (' — ' + item[said.end():].strip() if item[said.end():].strip() else '')
        if len(kept) >= MONEY_ITEMS or len(' · '.join([*kept, item])) > MONEY_CHARS:
            break
        kept.append(item)
        priced = priced or bool(said) or bool(money) or bool(rates and _PRICED_RATE.search(item)) or bool(_FREE.search(item))
    return ' · '.join(kept) if priced else UNKNOWN_MONEY


# 우리 쪽이 내는 몫은 기업 형태마다 다르다("중소기업 25% 이상, 중견기업 30% 이상"). 내 기업 형태가 아닌 형태의 비율만 적힌 항목은 뺀다
# (실측 12-03: 예비창업자 보고에 "중소기업은 25% 이상 기관부담"이 실렸다 — 프롬프트로 시켜도 모델이 지키지 않았다)
_SHARE_TYPE = re.compile(r'중소\s*기업|중견\s*기업|(?<![가-힣])대\s*기업|공기업|비영리|대학|연구\s*기관|예비\s*창업자|소상공인|개인\s*사업자')
_MY_TYPES = {'예비창업자': ('예비창업자',), '개인사업자': ('개인사업자', '소상공인', '중소기업'), '법인 중소기업': ('중소기업', '소상공인'),
             '중견기업': ('중견기업',), '대학·연구기관': ('대학', '연구기관', '비영리')}


def mine_only(cell: str, applicant: str) -> str:
    """지원 금액 칸에서, 기업 형태 이름이 붙은 비율 항목 가운데 내 기업 형태(applicant)가 아닌 것만 가리키는 항목을 뺀다.
    기업 형태를 모르면 그런 항목은 모두 뺀다. 금액·비율이 든 항목이 하나도 남지 않으면 "공고문 확인"."""
    if not cell or cell == UNKNOWN_MONEY:
        return cell
    mine = _MY_TYPES.get(applicant or '', ())
    kept = []
    for item in cell.split(' · '):
        names = {re.sub(r'\s', '', name) for name in _SHARE_TYPE.findall(item)} if _PERCENT.search(item) else set()
        if names and not any(own in name for name in names for own in mine):
            continue
        kept.append(item)
    if any(_money(item) or _PERCENT.search(item) or _FREE.search(item) or _NO_MONEY.match(item) for item in kept):
        return ' · '.join(kept)
    return UNKNOWN_MONEY


# ── 지원 금액: 공고마다 공고문 전체를 읽혀 쓰기 ───────────────────────
# 사용자 의견 12-03: 대구 AX R&D 공고는 금액·자부담이 PDF 공고문 뒤쪽에 있었는데 발췌가 놓쳐 칸이 비었다. 보고를 쓰는 모델에 공고문을
# 다 넣기에는 길어(접수 중 공고문 중간값 7천 자, 상위 10% 2.7만 자 이상), 보고를 다 쓴 뒤 공고마다 따로 공고문 전체를 주고 이 칸만 쓰게 한다.
# 그 결과도 공고문 전체와 대조해(checked_money) 공고문에 없는 금액·비율·낱말이 든 항목은 뺀다.
READ_DOCUMENT = 'read_history_document'
MONEY_DOC_CHARS = 200000         # 공고문을 이만큼까지 읽힌다(사실상 전체. 이보다 긴 공고문은 앞쪽만)
MONEY_TIMEOUT = 600.0            # 이 칸을 쓰는 데 쓰는 시간 전체(넘으면 다 쓴 것까지만 쓰고, 나머지는 보고에 적힌 대로 둔다)
MONEY_PROMPT = """아래는 지원사업 공고문 전문입니다. 이 공고에 뽑히면 받는 지원을, 메일의 "지원 금액" 칸에 넣을 한 줄로 적어 주세요.

- 현금(지원금)으로 받는 것이 아니면 맨 앞 항목에 받는 방식을 공고문의 말로 적습니다(예: 연구개발비, 바우처, 컨설팅, 융자, 무상 이용).
  공고문에 그 말이 없으면 붙이지 않습니다(연구개발 과제가 아닌 사업을 "연구개발비"라 하지 않습니다).
- 우리 쪽이 내는 금액(이용료·기업부담금)은 받는 금액과 헷갈리지 않게 "기업부담금", "이용료"처럼 공고문의 말을 붙입니다.
- 얼마를 얼마 동안 받는지 공고문에 적힌 금액·비율·기간을 그대로 옮깁니다. 금액이 "[단위 : 억원]" 같은 표에 수만 있으면 그 단위를 붙입니다.
- 단계·연차·차수별로 금액이 다르면 단계마다 한 항목으로 "단계(기간) 하는 일: 금액" 꼴로 적습니다. 하는 일은 공고문에 적힌 말로 짧게.
- 우리 쪽이 함께 내야 하는 몫(기관부담·민간부담·자부담·매칭)이 있으면, 우리 기업 형태({applicant})에 맞는 비율 하나만 기업 형태 이름과 함께 적습니다.
  공고문에 우리 기업 형태의 비율이 없으면 이 항목은 쓰지 않습니다.
- 총액은 공고문에 적혀 있을 때만 적습니다. 단계별 금액을 더하거나 월 금액에 개월 수를 곱해 총액을 만들지 않습니다.
- 금액은 공고문의 단위 그대로 옮깁니다("10,000천원"은 그대로 적거나 "1천만 원"으로).
- 항목은 " · "로 잇고 4개, 170자를 넘지 않게 씁니다. 설명·인사·따옴표 없이 그 한 줄만 답합니다.
- 돈(지원금·사업비)을 주지 않고 기술지도·컨설팅·교육·장비 이용처럼 다른 것을 지원하는 사업이면 "금액 지원 없음 — " 뒤에 무엇을
  지원받는지 공고문의 말로 짧게 적습니다(예: "금액 지원 없음 — 기술지도(1시간 수준) · 협약체결일 ~ 2026. 11. 15.").
- 금액이 있는지 공고문에서 확인하지 못했으면 "공고문 확인"이라고만 답합니다.

예:
연구개발비(국비+지방비) '26년 12.9억 원 · 총 132.75억 원(2030년까지) · 중소기업은 25% 이상 기관부담(민간부담금 매칭)
1단계(6개월) 진단·설계: 최대 5천만 원 · 2단계(1년) 구축·실증: 최대 2억 원
기업당 최대 5천만 원(사업비의 70%, 자부담 30%) · 협약일부터 8개월
바우처 기업당 최대 3천만 원 · 자부담 20%

공고명: {title}
우리 기업 형태: {applicant}

공고문:
{document}"""


LAYOUT, PARTS = 'read_history_layout', 'view_history_parts'
MONEY_IMAGES = 4                 # 공고 하나에 그림으로 붙이는 표·그림 조각 수
_PART_HEAD = re.compile(r'지원\s*금액|지원\s*규모|지원\s*한도|지원\s*내용|연구\s*비|사업\s*비|예산|부담\s*금|매칭|보조금|출연금')
_PART_MONEY = re.compile(r'\d[\d,.]*\s*(?:조|억|천만|백만|만|천)?\s*원|금액|부담|\d\s*%|한도')
MONEY_LAYOUT_NOTE = ('\n\n공고문의 "[표 n 시작] … [표 n 끝]" 사이 글은 PDF 표에서 뽑은 것이라 칸 순서가 섞여 있을 수 있습니다. '
                     '금액과 관계있는 표·그림({names})은 아래에 그림으로 붙였으니, 표는 그림을 보고 읽습니다.')
MONEY_REPAIR = """방금 쓴 줄에서 아래 항목은 공고문에서 확인되지 않았습니다.
{problems}
공고문(붙인 표 그림 포함)에 적힌 말과 금액 그대로, 같은 꼴의 한 줄을 다시 써 주세요. 사업·항목 이름은 공고문의 글자 그대로 쓰고,
공고문에서 확인할 수 없는 항목은 지어내지 말고 뺍니다. 설명 없이 그 한 줄만 답합니다."""


def money_parts(parts: list[dict[str, Any]]) -> list[int]:
    """read_history_layout 의 표·그림 조각 가운데 금액과 관계있는 것(그림으로 붙일 것)의 번호. 표 안의 금액·머리말과
    바로 앞 줄의 단위 표기로 점수를 매겨 MONEY_IMAGES 개까지(실측 12-03: 대구 AX 공고는 표 16개 가운데 금액표가 앞쪽이 아니었다)."""
    def score(part: dict[str, Any]) -> int:
        body, before = str(part.get('text') or ''), str(part.get('before') or '')
        return (len(_PART_MONEY.findall(body)) + 3 * len(_PART_HEAD.findall(body)) + 2 * len(_PART_HEAD.findall(before))
                + 5 * bool(_TABLE_UNIT.search(before + body[:200])))
    ranked = sorted((part for part in parts if isinstance(part, dict) and isinstance(part.get('n'), int) and score(part) >= 3),
                    key=score, reverse=True)[:MONEY_IMAGES]
    return sorted(part['n'] for part in ranked)


async def _read_whole(hub: Any, tool: str, notice: str, document: str) -> tuple[str, dict[str, Any]]:
    """자료 서버의 읽기 도구로 글을 MONEY_DOC_CHARS 자까지 이어 읽는다. (글, 첫 응답). 못 읽으면 ('', {})."""
    parts, offset, first = [], 0, {}
    while offset is not None and offset < MONEY_DOC_CHARS:
        result = await hub.call(tool, {'notice_id': notice, 'document_id': document, 'offset': offset,
                                       'limit': min(30000, MONEY_DOC_CHARS - offset)})
        if result.is_error:
            break
        try:
            data = json.loads(result.text)
        except ValueError:
            break
        first = first or data
        parts.append(str(data.get('content') or ''))
        offset = data.get('next_offset')
    return ''.join(parts), first


async def notice_document(hub: Any, notice: str, excerpt: dict[str, Any]) -> tuple[str, list[tuple[str, str]], list[str]]:
    """공고문 글과, PDF 면 금액과 관계있는 표·그림 조각의 그림. 돌려주는 것: (글, [(mime, base64)], 조각 이름들).
    PDF 는 표 칸 순서가 섞이지 않게 표·그림을 따로 잘라 받는다(read_history_layout). 그 밖의 문서(HWP 등)는 글만 받는다."""
    document = str(excerpt.get('document_id') or '')
    if str(excerpt.get('document') or '').lower().endswith('.pdf') and LAYOUT in getattr(hub, 'tools', {}):
        text, first = await _read_whole(hub, LAYOUT, notice, document)
        if text.strip():
            names, images = [], []
            chosen = money_parts(first.get('parts') or [])
            if chosen and PARTS in hub.tools:
                result = await hub.call(PARTS, {'notice_id': notice, 'document_id': document, 'parts': chosen})
                if not result.is_error and result.images:
                    kinds = {part['n']: part.get('kind') for part in first.get('parts') or [] if isinstance(part, dict)}
                    names = [('그림' if kinds.get(number) == 'figure' else '표') + f' {number}' for number in chosen][:len(result.images)]
                    images = result.images[:len(names)]
            return text, images, names
    text, _ = await _read_whole(hub, READ_DOCUMENT, notice, document)
    return text, [], []


async def notice_money(llm: Any, hub: Any, excerpts: dict[str, dict[str, Any]], applicant: str,
                       timeout: float = MONEY_TIMEOUT) -> dict[str, dict[str, str]]:
    """공고마다 공고문 전체(PDF 면 금액 표·그림은 그림으로도)를 모델에 주고 지원 금액 칸을 쓰게 한다.
    돌려주는 것: 공고 번호 → {'cell': 모델이 쓴 칸, 'backing': 공고문 글}. 모델·자료 서버가 없거나 공고문이 없는 공고는 빠진다.
    쓴 칸에 공고문으로 확인되지 않는 항목이 있으면 그 까닭을 짚어 한 번 다시 쓰게 한다(사용자 의견 12-03: 모델이 공고문에 없는 이름을
    붙이면 그 줄의 맞는 금액까지 통째로 빠졌다 — "연구개발비 최대 16,000천원"이 정부지원금인데 연구개발비라 붙여서). 다시 쓴 것이
    확인되는 항목을 더 많이 남기면 그것을 쓴다."""
    found: dict[str, dict[str, str]] = {}
    if llm is None or hub is None or READ_DOCUMENT not in getattr(hub, 'tools', {}):
        return found
    async def one(notice: str, excerpt: dict[str, Any]) -> None:
        async with background_gate(llm):
            read = await money_one(llm, hub, notice, excerpt, applicant)
        if read:
            found[notice] = read
    jobs = [one(notice, excerpt) for notice, excerpt in excerpts.items() if money_ready(excerpt)]
    try:
        await asyncio.wait_for(asyncio.gather(*jobs, return_exceptions=True), timeout)
    except Exception:                                    # 시간이 넘어도 다 쓴 것까지는 쓴다
        pass
    return found


def money_ready(excerpt: Any) -> bool:
    """공고문을 읽어 지원 금액 칸을 쓸 수 있는 발췌인가(공고문 파일이 있다)."""
    return isinstance(excerpt, dict) and not excerpt.get('error') and bool(excerpt.get('document_id'))


async def money_one(llm: Any, hub: Any, notice: str, excerpt: dict[str, Any], applicant: str) -> dict[str, str] | None:
    """공고 하나의 지원 금액 칸: 공고문 전체(PDF 면 금액 표·그림은 그림으로도)를 모델에 주고 쓰게 한다. {'cell', 'backing'} 또는 None.
    쓴 칸에 공고문으로 확인되지 않는 항목이 있으면 그 까닭을 짚어 한 번 다시 쓰게 하고, 확인되는 항목을 더 많이 남기는 쪽을 쓴다."""
    if llm is None or hub is None or READ_DOCUMENT not in getattr(hub, 'tools', {}) or not money_ready(excerpt):
        return None
    document, images, names = await notice_document(hub, notice, excerpt)
    if not document.strip():
        return None
    prompt = MONEY_PROMPT.format(applicant=applicant or '모름', title=str(excerpt.get('title') or ''), document=document)
    content: Any = prompt
    if images:
        content = [{'type': 'text', 'text': prompt + MONEY_LAYOUT_NOTE.format(names=', '.join(names))}]
        for name, (mime, data) in zip(names, images):
            content += [{'type': 'text', 'text': f'{name}:'}, {'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{data}'}}]
    messages = [{'role': 'user', 'content': content}]
    reply = await llm.complete(messages, max_tokens=600, **careful(llm))
    cell = ' '.join(str(reply.get('content') or '').split()).strip('"“”')
    problems = money_problems(cell, document)
    if cell and problems:
        listed = '\n'.join(f'- {item} — {why}' for item, why in problems)
        messages += [{'role': 'assistant', 'content': cell}, {'role': 'user', 'content': MONEY_REPAIR.format(problems=listed)}]
        again = ' '.join(str((await llm.complete(messages, max_tokens=600, **careful(llm))).get('content') or '').split()).strip('"“”')
        if again and len(_money_items(checked_money(again, document, True))) >= len(_money_items(checked_money(cell, document, True))):
            cell = again
    return {'cell': cell, 'backing': document} if cell else None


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
_CONDITION = re.compile(r'대상|만\s*(?:신청|지원|가능|해당|$)|한정|전용|이상|이하|이내|미만|초과|제외|불가|우선|필요|요건|조건|자격|제한|소재\s*(?:기업|법인|업체)|보유\s*(?:법인\s*)?(?:기업|업체|사업자|법인)')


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
               excerpts: dict[str, dict[str, Any]] | None = None, money: dict[str, dict[str, str]] | None = None) -> tuple[str, int]:
    """데일리 보고의 공고 표(머리글에 공고명과 마감)를 줄마다 원자료와 맞춘다. 바꾼 칸 수를 함께 돌려준다.
    - 신청 마감: 그 줄이 가리키는 출처의 접수 마감일과 다르면(또는 비었으면) 출처의 날짜로.
    - 내 조건: 공고문 발췌(excerpts: 공고 번호 → get_history_requirements 결과)의 신청 자격과 내용 요약을 근거로
      interests.fix_judgements 를 다시 돌린다(모르는 사실로 "가능"이라 하지 않는다). missing 이 None 이면(내 정보를 모르는 실행) 건드리지 않는다.
    - 사업 내용(옛 보고는 내용 요약): 발췌가 있으면, 발췌에 없는 금액·비율을 뺀다. 문장마다 길이를 줄인다(short_description).
    - 지원 금액: 공고마다 공고문 전체로 쓴 칸(money: 공고 번호 → notice_money 결과)이 있으면 그것을 공고문과 대조해 쓰고, 없거나 남는 것이
      없으면 보고의 칸을 발췌와 대조한다. 발췌·공고문에 있는 금액·비율·기간·낱말로만 된 항목만 남긴다(checked_money). 내 기업 형태가 아닌
      형태의 비율 항목은 뺀다(mine_only, 내 정보를 아는 실행만). 근거가 없으면 "공고문 확인".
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
        money_at = columns.get('money')
        if money_at is not None and money_at < len(cells):
            backing = ' '.join(str(part) for value in (excerpt or {}).values() for part in (value if isinstance(value, list) else [value])
                               if isinstance(part, (str, int, float))) if excerpt else ''
            snippet = str((item or {}).get('snippet') or '')
            read = (money or {}).get(key[0]) if key else None
            whole = checked_money(read['cell'], f"{read['backing']} {snippet}", whole=True) if read else UNKNOWN_MONEY
            cells[money_at] = whole if whole != UNKNOWN_MONEY else checked_money(cells[money_at], f'{backing} {snippet}')
            if missing is not None:
                cells[money_at] = mine_only(cells[money_at], (company or {}).get('applicant') or '')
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
            cells[judge_at] = interests.unfield(cells[judge_at])      # 내 정보 칸이 아닌 것의 "미입력"(품목허가 등) → 미확인(이유를 남겨도)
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




def _first_section(line: str) -> bool:
    """공고 부분의 제목 줄("**대화에서 찾던 공고**", "**이번 주 마감**" 등)인가."""
    stripped = line.strip()
    heading = _SECTION.match(stripped) if (stripped.startswith('#') or (stripped.startswith('**') and stripped.endswith('**'))) else None
    return bool(heading) and bool(section_key(heading.group(1))) and len(heading.group(1)) <= 20


def trim_preamble(answer: str) -> str:
    """보고 앞에 붙은 작업 메모를 뗀다. 보고는 요점 한 줄("이번 주 마감 N건 …")로 시작해야 하는데, 실측에서 모델이 고르던 메모
    (공고 번호 목록, "분류:", "제외합니다")를 그 앞에 그대로 적어 메일·대화에 실렸다. 요점 줄(어느 부분의 "N건"으로 시작)이 있으면 그 앞을,
    없으면 첫 공고 부분 제목("**대화에서 찾던 공고**", "**이번 주 마감**" 등) 앞을 뗀다. 둘 다 없으면 그대로 둔다."""
    lines = (answer or '').split('\n')
    summary = re.compile(r'^[\s*#>-]*(?:' + '|'.join(words for _, words in _COUNT_WORDS) + r')\s*\d+\s*건')      # 요점 줄: 어느 부분의 "N건"으로 시작
    start = next((at for at, line in enumerate(lines) if summary.match(line)), None)
    if start is None:
        section = next((at for at, line in enumerate(lines) if _first_section(line)), None)
        # 요점 줄이 "오늘 보고 요점: …이번 주 마감 2건…"처럼 다른 말로 시작해도(12-09 새 모델) 첫 공고 부분 앞에 부분별 "N건"이 든 줄이면 요점 줄로 둔다
        counted = re.compile(r'(?:' + '|'.join(words for _, words in _COUNT_WORDS) + r')\s*\d+\s*건')
        start = next((at for at, line in enumerate(lines[:section]) if counted.search(line) and not line.lstrip().startswith('|')), section)
        if start is not None:
            lines[start] = _SUMMARY_LABEL.sub('', lines[start])
    if not start or not any(line.strip() for line in lines[:start]):
        return '\n'.join(lines)
    return '\n'.join(lines[start:]).strip()


_SUMMARY_LABEL = re.compile(r'^(\s*)(?:오늘(?:의)?\s*)?(?:보고\s*)?요점\s*[:：]\s*')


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


def newest_first(answer: str, sources: list[dict[str, Any]], excerpts: dict[str, dict[str, Any]] | None) -> str:
    """공고 표마다 줄을 등록일이 최근인 것부터 다시 늘어놓는다(9라운드 사용자 의견: 마감순보다 최신순). 모델이 차례를 지키지 않을 때가 있어
    코드가 맞춘다. 등록일은 발췌(get_history_requirements 의 posted_at)에서 읽고, 모르는 줄은 쓴 차례대로 맨 뒤에 둔다. 줄의 글은 바꾸지 않는다."""
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    lines = (answer or '').split('\n')

    def posted(line: str) -> str:
        key = _PBLN.search(str((_row_source(_cells(line), items) or {}).get('url') or ''))
        found = re.match(r'\s*(20\d{2}-\d{2}-\d{2})', str(((excerpts or {}).get(key[0]) or {}).get('posted_at') or '')) if key else None
        return found[1] if found else ''
    index = 0
    while index < len(lines):
        if _TABLE_RULE.match(lines[index]) and index and _TABLE_ROW.match(lines[index - 1]) and mailer.notice_columns(_cells(lines[index - 1])):
            end = index + 1
            while end < len(lines) and _TABLE_ROW.match(lines[end]):
                end += 1
            rows = lines[index + 1:end]
            dated = sorted((row for row in rows if posted(row)), key=posted, reverse=True)      # sorted 는 같은 날짜끼리 쓴 차례를 지킨다
            lines[index + 1:end] = dated + [row for row in rows if not posted(row)]
            index = end
        index += 1
    return '\n'.join(lines)


_COUNT_WORDS = (('대화', r'대화에서\s*찾던(?:\s*공고)?'), ('마감', r'이번\s*주\s*마감'), ('새 공고', r'새\s*공고'),
                ('접수 중', r'지금\s*신청(?:할\s*수\s*있는(?:\s*공고)?|\s*가능)?'), ('예정', r'접수\s*예정'))


def _filter_rows(answer: str, keep: Callable[[list[str], dict[str, Any]], bool]) -> tuple[str, int]:
    """공고 표(머리글에 공고명과 마감이 있는 표)의 줄 가운데 keep(칸, 칸 자리)이 거짓인 줄을 지운다. 줄이 다 빠진 표는 "없음" 한 줄로.
    (고친 글, 지운 줄 수)를 돌려준다."""
    lines = (answer or '').split('\n')
    dropped = 0
    index = 0
    while index < len(lines):
        columns = (mailer.notice_columns(_cells(lines[index - 1]))
                   if _TABLE_RULE.match(lines[index]) and index and _TABLE_ROW.match(lines[index - 1]) else None)
        if columns:
            end = index + 1
            while end < len(lines) and _TABLE_ROW.match(lines[end]):
                end += 1
            kept = [row for row in lines[index + 1:end] if keep(_cells(row), columns)]
            dropped += end - index - 1 - len(kept)
            if kept:
                lines[index + 1:end] = kept
                index += 1 + len(kept)
            else:                                        # 표가 비었다: 머리글·구분 줄까지 "없음" 한 줄로
                lines[index - 1:end] = ['없음']             # 다음에 볼 줄은 그대로 index 자리
            continue
        index += 1
    return '\n'.join(lines), dropped


def one_section_each(answer: str, sources: list[dict[str, Any]]) -> str:
    """한 공고는 한 부분에만: 앞 부분(새 공고 > 이번 주 마감 > 지금 신청할 수 있는 공고)에 이미 실은 공고의 줄을 뒤 표에서 지운다.
    실측(프롬프트 정리 뒤): 같은 공고를 "이번 주 마감"과 "새 공고"에 거듭 싣고 둘째 줄을 "(위와 동일)"로 채웠다(3번에 1번).
    줄이 다 빠진 표는 "없음"으로 바꾸고, 지운 줄이 있으면 첫 줄 요점의 부분별 건수를 표의 줄 수로 다시 적는다."""
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    seen: set[str] = set()

    def keep(cells: list[str], columns: dict[str, Any]) -> bool:
        found = _PBLN.search(str((_row_source(cells, items) or {}).get('url') or ''))
        name = 'name:' + re.sub(r'\[\d{1,3}\]|\s+', '', cells[0] if cells else '')
        # 공고 번호를 알면 번호로, 모르면 이름으로 가린다(이름이 같아도 번호가 다르면 다른 공고)
        if (found[0] if found else name) in seen:
            return False
        seen.update({name} | ({found[0]} if found else set()))
        return True
    text, dropped = _filter_rows(answer, keep)
    return recount(text) if dropped else answer


_REFUSED = re.compile(r'^[\s*_]*불가(?![가-힣])')


def drop_impossible(answer: str) -> str:
    """내 조건이 "불가"인 공고 줄을 데일리 보고에서 뺀다. 보고 지시는 불가인 공고를 빼라고 하는데, 실측(12-09, xhigh)에서
    다섯 번 가운데 네 번 불가 줄이 남았다(접수 예정·새 공고·대화에서 찾던 공고). 코드가 판정을 낮춘 줄(fix_report)은 이미 확인 필요다."""
    def keep(cells: list[str], columns: dict[str, Any]) -> bool:
        at = columns.get('verdict')
        return at is None or at >= len(cells) or not _REFUSED.match(cells[at])
    text, dropped = _filter_rows(answer, keep)
    return recount(text) if dropped else answer


def _refresh_summary(text: str) -> str:
    """요점 줄을 마지막 모양의 보고에 맞춘다. 코드가 만든 요점("새 공고 2건 · 지금 신청할 수 있는 공고 5건")이면 새로 만들고(접수 예정으로 옮기며
    생긴 부분도 들어가게. 코드 검토 12-09: 표는 12줄인데 요점 합은 11건), 모델이 쓴 문장이면 건수만 고친다(recount)."""
    from . import rows
    lines = text.split('\n')
    head = next((at for at, line in enumerate(lines) if line.strip()), None)
    if head is None or lines[head].lstrip().startswith(('|', '**', '#')):
        return text
    line = lines[head].strip()
    if line == '오늘 실을 공고 없음' or all(re.fullmatch(r'[가-힣 ]+ \d+건', part.strip()) for part in line.split('·')):
        lines[head] = rows.summary(text)
        return '\n'.join(lines)
    return recount(text)


def recount(text: str) -> str:
    """첫 줄 요점의 부분별 건수("새 공고 3건")를 지금 보고의 건수(tally: 표의 줄 + "그 밖에 N건")로 다시 적는다."""
    lines = text.split('\n')
    counts = tally(text)
    head = next((at for at, line in enumerate(lines) if line.strip()), None)
    if head is not None and not lines[head].lstrip().startswith('|'):
        line = lines[head]
        for key, words in _COUNT_WORDS:
            if key in counts:
                line = re.sub(rf'({words})\s*\d+\s*건', lambda match: f'{match[1]} {counts[key]}건', line)
        # 실측(12-09): 줄을 뺀 뒤에도 "표에 총 11건"이 남았다(실제 9건). 표 전체 건수를 말한 대목도 다시 센다
        line = re.sub(r'(표에\s*(?:실은\s*(?:공고\s*)?)?(?:총\s*)?)\d+\s*건', lambda match: f'{match[1]}{sum(counts.values())}건', line)
        lines[head] = line
    return '\n'.join(lines)


# ── 데일리 보고의 "그 밖에 N건"과 전체 목록 ──
# 메일은 부분마다 7건까지만 카드로 싣고, 나머지는 "그 밖에 N건: [12] [15]"처럼 번호로만 적게 한다. 그 번호들로 전체 목록(웹 페이지·엑셀)을 만든다.
_REST = re.compile(r'^\s*(?:[-*]\s*)?(?:\*\*)?\(?\s*그\s*밖에\s*(\d+)\s*건')
REST_COLUMNS = ('부분', '공고명', '지역', '접수 시작', '신청 마감', '사업 내용', '지원 금액', '준비할 것', '내 조건', '찾던 이유', '공고 주소')


def _day_of(value: Any) -> str:
    found = re.search(r'(20\d{2})[-.](\d{1,2})[-.](\d{1,2})', str(value or ''))
    return f'{found[1]}-{int(found[2]):02d}-{int(found[3]):02d}' if found else ''


def source_window(item: dict[str, Any] | None) -> tuple[str, str]:
    """출처가 알려 주는 (신청 시작일, 마감일). 출처 카드의 "접수"는 "시작 ~ 마감"이라 둘 다 적혀 있을 때만 읽는다."""
    facts = {label: text for label, text in (item or {}).get('facts') or [] if isinstance(label, str)}
    start, _, end = str(facts.get('접수') or '').partition('~')
    return (_day_of(start), _day_of(end)) if end else ('', '')


def source_fact(item: dict[str, Any] | None, label: str) -> str:
    return next((str(text) for name, text in (item or {}).get('facts') or [] if name == label), '')


def _key_of(item: dict[str, Any] | None, cells: list[str] | None = None) -> str:
    """공고 하나를 가리는 열쇠: 공고 번호, 없으면 주소, 그것도 없으면 공고명."""
    url = str((item or {}).get('url') or '')
    found = _PBLN.search(url)
    if found:
        return found[0]
    if url:
        return 'url:' + url
    return 'name:' + re.sub(r'\[\d{1,3}\]|\s+', '', (cells or [''])[0])


def _layout(lines: list[str]) -> list[dict[str, Any]]:
    """보고의 공고 표들: [{section, head: 머리글 줄 자리, start: 첫 줄 자리, end: 끝 다음 자리, header: 칸 이름}]."""
    tables, section, index = [], '', 0
    while index < len(lines):
        stripped = lines[index].strip()
        heading = _SECTION.match(stripped) if (stripped.startswith('#') or (stripped.startswith('**') and stripped.endswith('**'))) else None
        if heading:
            section = section_key(heading.group(1))
        elif _TABLE_RULE.match(lines[index]) and index and _TABLE_ROW.match(lines[index - 1]) and mailer.notice_columns(_cells(lines[index - 1])):
            end = index + 1
            while end < len(lines) and _TABLE_ROW.match(lines[end]):
                end += 1
            tables.append({'section': section, 'head': index - 1, 'start': index + 1, 'end': end, 'header': _cells(lines[index - 1])})
            index = end
            continue
        index += 1
    return tables


def fix_rest(answer: str, sources: list[dict[str, Any]], day: str) -> str:
    """"그 밖에 N건" 줄을 그 줄에 적힌 출처 번호로 맞춘다: 표에 이미 실은 공고, 앞의 "그 밖에"에 있던 공고, 출처가 아닌 번호,
    마감이 지난 공고는 빼고 N 을 남은 번호 수로 고친다. 남은 번호가 없으면 줄을 지운다(근거 없는 건수를 메일에 싣지 않는다)."""
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    lines = (answer or '').split('\n')
    if not any(_REST.match(line) for line in lines):
        return answer
    shown = {_key_of(_row_source(_cells(row), items), _cells(row)) for table in _layout(lines) for row in lines[table['start']:table['end']]}
    used: set[str] = set()
    out = []
    for line in lines:
        if not _REST.match(line):
            out.append(line)
            continue
        keep = []
        for number in mailer.cited_numbers(line):
            item = items.get(number)
            if not item or not item.get('url'):
                continue
            key = _key_of(item)
            end = source_window(item)[1]
            if key in shown or key in used or (end and end < day):
                continue
            used.add(key)
            keep.append(number)
        if keep:
            out.append(f'그 밖에 {len(keep)}건: ' + ' '.join(f'[{number}]' for number in keep))
    return recount('\n'.join(out))


def move_upcoming(answer: str, sources: list[dict[str, Any]], day: str) -> str:
    """"지금 신청할 수 있는 공고" 표에 실린, 신청 시작일이 오늘 뒤인 공고를 "접수 예정" 표로 옮긴다(없으면 만든다).
    모델이 아직 시작하지 않은 공고를 접수 중으로 적는 일이 실측돼, 코드가 출처의 신청 시작일로 가린다."""
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    lines = (answer or '').split('\n')
    tables = _layout(lines)
    moving: list[tuple[list[str], list[str]]] = []          # (머리글, 줄의 칸들)
    for table in reversed([table for table in tables if table['section'] == '접수 중']):
        kept = []
        for row in lines[table['start']:table['end']]:
            cells = _cells(row)
            start = source_window(_row_source(cells, items))[0]
            if start and start > day:
                moving.insert(0, (table['header'], cells))
            else:
                kept.append(row)
        if len(kept) != table['end'] - table['start']:
            lines[table['head']:table['end']] = ([lines[table['head']], lines[table['head'] + 1], *kept] if kept else ['없음'])
    if not moving:
        return answer
    target = next((table for table in _layout(lines) if table['section'] == '예정'), None)
    header = target['header'] if target else moving[0][0]

    def fitted(source_header: list[str], cells: list[str]) -> str:
        values = {re.sub(r'\s+', '', name): value for name, value in zip(source_header, cells)}
        return '| ' + ' | '.join(values.get(re.sub(r'\s+', '', name), '') for name in header) + ' |'
    rows = [fitted(source_header, cells) for source_header, cells in moving]
    if target:
        lines[target['end']:target['end']] = rows
        return recount('\n'.join(lines))
    table = ['| ' + ' | '.join(header) + ' |', '|' + '---|' * len(header), *rows]
    section, at = '', None
    for index, line in enumerate(lines):                    # 접수 예정 부분이 "없음"으로 있으면 그 자리에, 없으면 챙길 일 앞(없으면 끝)에
        stripped = line.strip()
        heading = _SECTION.match(stripped) if (stripped.startswith('#') or (stripped.startswith('**') and stripped.endswith('**'))) else None
        if heading:
            section = section_key(heading.group(1))
            if section == '' and at is None and '챙길' in heading.group(1):
                lines[index:index] = ['**접수 예정**', *table, '']
                return recount('\n'.join(lines))
        elif section == '예정' and stripped.strip('-* ') in ('없음', '없습니다'):
            lines[index:index + 1] = table
            return recount('\n'.join(lines))
    lines += ['', '**접수 예정**', *table]
    return recount('\n'.join(lines))


def _rest_row(item: dict[str, Any], number: int, header: list[str]) -> str:
    columns = mailer.notice_columns(header) or {}
    cells = [''] * len(header)
    cells[columns['title']] = f'{" ".join(str(item.get("title") or "").split())} [{number}]'.replace('|', '/')
    if columns.get('region') is not None:
        cells[columns['region']] = source_fact(item, '지역').replace('|', '/')
    cells[columns['due']] = source_window(item)[1]
    return '| ' + ' | '.join(cells) + ' |'


def expand(answer: str, sources: list[dict[str, Any]]) -> str:
    """전체 목록: "그 밖에 N건: [번호]…" 줄을 그 번호의 공고 줄(공고명·지역·마감만, 출처에 있는 그대로)로 바꿔 바로 위 표에 잇는다.
    위에 같은 부분의 표가 없으면 표를 새로 만든다."""
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    lines = (answer or '').split('\n')
    if not any(_REST.match(line) for line in lines):
        return answer
    out: list[str] = []
    section, last = '', None                                # last: 지금 부분의 마지막 공고 표 {header, end(out 의 자리)}
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        heading = _SECTION.match(stripped) if (stripped.startswith('#') or (stripped.startswith('**') and stripped.endswith('**'))) else None
        if heading:
            section, last = section_key(heading.group(1)), None
        elif _TABLE_RULE.match(line) and index and _TABLE_ROW.match(lines[index - 1]) and mailer.notice_columns(_cells(lines[index - 1])):
            end = index + 1
            while end < len(lines) and _TABLE_ROW.match(lines[end]):
                end += 1
            out += lines[index:end]
            last = {'header': _cells(lines[index - 1]), 'end': len(out)}
            index = end
            continue
        elif _REST.match(line):
            header = last['header'] if last else list(NOTICE_COLUMNS)
            rows = [_rest_row(items[number], number, header) for number in mailer.cited_numbers(line) if number in items]
            if last:
                out[last['end']:last['end']] = rows
                last['end'] += len(rows)
            elif rows:
                if out and out[-1].strip().strip('-* ') in ('없음', '없습니다'):
                    out.pop()
                out += [NOTICE_HEADER, '|' + '---|' * len(NOTICE_COLUMNS), *rows]
                last = {'header': header, 'end': len(out)}
            index += 1
            continue
        out.append(line)
        index += 1
    return '\n'.join(out)


# 이유 칸의 날짜("12-05", "12월 5일"). "AI 바우처 3.0"처럼 점으로 쓴 판 번호는 날짜로 읽지 않는다(코드 검토 12-09)
_MONTH_DAY = re.compile(r'(?<![\d.])(\d{1,2})[-/](\d{1,2})(?![\d.])|(\d{1,2})\s*월\s*(\d{1,2})\s*일')


_SHOWN_CLAIM = re.compile(r'답(?:변)?\s*(?:에|에서)\s*(?:실린|실렸|나온|나왔|있던|소개|안내|추천)|대화\s*답|(?:안내|소개|추천)(?:한|했던|드린)\s*공고')


def check_reasons(answer: str, sources: list[dict[str, Any]], recent: dict[str, Any] | None) -> str:
    """"대화에서 찾던 공고" 표의 "찾던 이유" 칸을 대화 기록과 맞춘다. 대화 기록에 없는 날짜를 댄 이유는 지운다. 대화 답에 실렸다고
    했는데 실제로는 실리지 않은 공고는(실측: 6줄 가운데 5줄이 "12-05 대화 답에 실린 공고"였지만 실제로 실린 것은 1건) 그날의
    질문을 이유로 바꾼다(그날 질문이 없으면 지운다). 대화 답에 실렸던 공고(recent 의 notices)는 이유가 비면
    "MM-DD 대화 답에 실린 공고"로 채운다(코드가 아는 사실만)."""
    recent = recent or {}
    days = {entry.get('day') for entry in [*(recent.get('questions') or []), *(recent.get('notices') or [])] if entry.get('day')}
    shown = {entry['n']: entry for entry in recent.get('notices') or [] if 'n' in entry}
    asked: dict[str, str] = {}
    for entry in recent.get('questions') or []:
        asked.setdefault(entry.get('day') or '', ' '.join(str(entry.get('question') or '').split()))
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    lines = (answer or '').split('\n')
    for table in _layout(lines):
        at = next((at for at, name in enumerate(table['header']) if '찾던' in name), None)
        if table['section'] != '대화' or at is None:
            continue
        for index in range(table['start'], table['end']):
            cells = _cells(lines[index])
            if at >= len(cells):
                continue
            named = {f'{int(a or c):02d}-{int(b or d):02d}' for a, b, c, d in _MONTH_DAY.findall(cells[at])
                     if 1 <= int(a or c) <= 12 and 1 <= int(b or d) <= 31}
            reason = cells[at] if named <= days and cells[at].strip(' -—–') else ''      # "-"는 빈 칸(_row 가 비운 자리에 쓴다)
            item = _row_source(cells, items)
            seen = shown.get((item or {}).get('n'))
            if reason and not seen and _SHOWN_CLAIM.search(reason):
                day = next((value for value in sorted(named) if asked.get(value)), '')
                question = asked.get(day, '')
                reason = f'{day} "{question[:30] + ("…" if len(question) > 30 else "")}" 질문' if question else ''
            if not reason.strip() and seen:
                reason = f'{seen["day"]} 대화 답에 실린 공고'
            if reason != cells[at]:
                cells[at] = reason
                lines[index] = '| ' + ' | '.join(cells) + ' |'
    return '\n'.join(lines)


def mail_text(answer: str) -> str:
    """메일에 싣는 보고: "그 밖에 N건: [번호]…"의 번호를 뗀다(그 공고들은 메일 끝의 전체 목록에 있다)."""
    return '\n'.join(f'그 밖에 {found[1]}건' if (found := _REST.match(line)) else line for line in (answer or '').split('\n'))


def has_rest(answer: str) -> bool:
    return any(_REST.match(line) for line in (answer or '').split('\n'))


def full_rows(answer: str, sources: list[dict[str, Any]]) -> list[list[str]]:
    """전체 목록의 엑셀 줄(REST_COLUMNS 차례): 보고의 공고 표와 "그 밖에" 공고 모두. 출처 번호는 떼고 공고 주소를 칸으로 둔다."""
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    names = dict(SECTIONS)
    lines = expand(answer, sources).split('\n')
    rows = []
    for table in _layout(lines):
        columns = mailer.notice_columns(table['header']) or {}
        reason_at = next((at for at, name in enumerate(table['header']) if '찾던' in name or '이유' in name), None)
        for row in lines[table['start']:table['end']]:
            cells = _cells(row)
            item = _row_source(cells, items) or {}

            def cell(at: int | None) -> str:
                return re.sub(r'\s*\[\d{1,3}(?:\s*,\s*\d{1,3})*\]', '', cells[at]).strip() if at is not None and at < len(cells) else ''
            rows.append([names.get(table['section'], ''), cell(columns.get('title')), cell(columns.get('region')),
                         source_window(item)[0], cell(columns.get('due')), cell(columns.get('summary')), cell(columns.get('money')),
                         cell(columns.get('prepare')), cell(columns.get('verdict')), cell(reason_at), str(item.get('url') or '')])
    return rows


async def settle_report(answer: str, sources: list[dict[str, Any]], local: Any, day: str, llm: Any = None, topics: list[str] | None = None) -> str:
    """데일리 보고를 내보내기 전에 공고 표를 원자료와 맞춘다(fix_report). 내 정보는 local.profile(interests.profile_state)로,
    발췌는 local.hub 의 자료 서버에서 직접 받는다. llm 을 주면 지원 금액 칸을 공고마다 공고문 전체로 다시 쓴다(notice_money).
    에이전트가 고르기만 한 글(rows.is_selection)이면 공고마다 칸을 따로 써서 표를 조립한 뒤(rows.build) 같은 검사를 거친다."""
    from . import rows                                   # rows 가 이 모듈을 읽으므로 여기서 읽는다
    answer = trim_references(trim_preamble(answer))
    missing, company = interests.profile_state(local)
    if rows.is_selection(answer):
        answer, excerpts, money = await rows.build(answer, sources, local, day, llm, topics)
    else:
        if '|' not in (answer or ''):
            return answer
        hub = getattr(local, 'hub', None)
        excerpts = await notice_excerpts(hub, report_notices(answer, sources))
        money = await notice_money(llm, hub, excerpts, (company or {}).get('applicant') or '')
    settled = one_section_each(drop_impossible(fix_report(answer, sources, day, missing, company, excerpts, money)[0]), sources)
    report = _refresh_summary(newest_first(fix_rest(move_upcoming(settled, sources, day), sources, day), sources, excerpts))
    try:
        today = date.fromisoformat(_day_of(day))
    except ValueError:
        today = date.today()
    return conditions.fix_start_words(conditions.fix_weekdays(report, today), today)


UPCOMING_TITLE = '곧 공고될 사업'
UPCOMING_MAX = 8
UPCOMING_FIRST_DAYS = 14             # 처음 쓰는 보고는 최근 이만큼 사이에 올라온 공모예고를 본다


def _eok(won: Any) -> str:
    try:
        value = int(won or 0)
    except (TypeError, ValueError):
        return ''
    return f'{value / 10 ** 8:g}억' if value >= 10 ** 8 else (f'{value // 10 ** 4:,}만' if value else '')


def upcoming_lines(previews: list[dict[str, Any]], limit: int = UPCOMING_MAX) -> list[str]:
    """공모예고(IRIS) → 보고의 한 줄씩: 사업명 · 부처/전문기관 · 공고 예정 시기 · 과제당 연구비 · 지원 기간. 숫자는 자료의 칸 그대로 옮긴다."""
    out = []
    for item in previews[:limit]:
        if not isinstance(item, dict) or not item.get('title'):
            continue
        low, high = _eok(item.get('budget_per_project_min_won')), _eok(item.get('budget_per_project_max_won'))
        money = (f'과제당 {low}~{high} 원' if low and high and low != high else f'과제당 {high or low} 원') if (low or high) else ''
        where = '/'.join(part for part in (item.get('ministry'), item.get('agency')) if part)
        parts = [' '.join(str(item['title']).split()), where, f'공고 예정 {item["expected_call"]}' if item.get('expected_call') else '',
                 money, f'지원 기간 {item["period"]}' if item.get('period') else '']
        out.append('- ' + ' · '.join(part for part in parts if part))
    return out


async def upcoming_section(hub: Any, topics: list[str], since: str, day: str) -> str:
    """데일리 보고 끝에 붙이는 "곧 공고될 사업": IRIS 공모예고 가운데 관심 분야에 맞고 지난 보고 뒤에 새로 올라온 것. 없거나 자료가 없으면 빈 글.
    모델이 아니라 코드가 자료 칸 그대로 쓴다(지어낼 틈이 없게)."""
    words = [' '.join(str(topic).split()) for topic in topics or [] if str(topic).strip()]
    if hub is None or not words or 'upcoming_rnd' not in getattr(hub, 'tools', {}):
        return ''
    try:
        start = since or (date.fromisoformat(_day_of(day)) - timedelta(days=UPCOMING_FIRST_DAYS)).isoformat()
    except ValueError:
        return ''
    result = await hub.call('upcoming_rnd', {'kind': 'previews', 'query_text': '|'.join(words), 'posted_from': start,
                                              'limit': UPCOMING_MAX + 1, 'match': 'main'})      # 사업 내용에 한 번 스친 사업은 뺀다(12-11 실측: AI 관심에 수재해관리 사업)
    try:
        found = json.loads(result.text) if not result.is_error else {}
    except ValueError:
        return ''
    previews = ((found or {}).get('previews') or {}).get('results') or []
    lines = upcoming_lines(previews)
    if not lines:
        return ''
    total = int(((found or {}).get('previews') or {}).get('total') or len(lines))
    more = [f'그 밖에 {total - len(lines)}건은 IRIS 공모예고에서 볼 수 있습니다.'] if total > len(lines) else []
    return '\n'.join(['', f'**{UPCOMING_TITLE}**', '', *lines, *more])


PBLNTF_TITLE = 'IRIS 인터넷 공시'                    # 새로 올라온 공시(관심 분야와 상관없이 전부)
PBLNTF_OPEN_TITLE = '관심 분야 인터넷 공시 · 의견 접수 중'      # 관심 분야에 맞고 지금 의견을 받는 공시(새 공시 바로 아래)
PBLNTF_MAX = 10
PBLNTF_TOOL = 'iris_rfp_notices'


def _short_clock(value: Any) -> str:
    """'2026-12-18 23:59' → '12-18 23:59'(날짜만 있으면 '12-18')."""
    text = str(value or '')
    return text[5:16] if re.match(r'^\d{4}-\d{2}-\d{2}', text) else text


def pblntf_lines(notices: list[dict[str, Any]], matched: dict[str, list[str]], limit: int = PBLNTF_MAX) -> list[str]:
    """인터넷 공시 → 보고의 한 줄씩: 공시명 · 전문기관 · 과제 수(정부지원금 합) · 의견 접수 기간 · 담당자. 관심 분야에 맞는 과제는 아래에 이름을 단다.
    숫자는 자료의 칸 그대로 옮긴다."""
    out = []
    for item in notices[:limit]:
        if not isinstance(item, dict) or not item.get('title'):
            continue
        count, total = int(item.get('task_count') or 0), _eok(item.get('total_amount_won'))
        tasks_text = (f'과제 {count}개' + (f'(정부지원금 합 {total} 원)' if total else '')) if count else ''
        start, end = _short_clock(item.get('opinion_start')), _short_clock(item.get('opinion_end'))
        period = f'의견 접수 {start}~{end}' if start and end else (f'의견 접수 ~{end}' if end else '')
        title = ' '.join(str(item['title']).split()).replace('[', '〔').replace(']', '〕')
        if re.fullmatch(r'[0-9]{1,12}', str(item.get('pblntf_id') or '')):      # 우리 화면의 공시 쪽으로 가는 링크(로그인한 사용자만 본다)
            title = f'[{title}](/rfp/{item["pblntf_id"]})'
        parts = [title, str(item.get('agency') or ''), tasks_text, period,
                 f'담당 {item["manager"]}' if item.get('manager') else '']
        names = matched.get(str(item.get('pblntf_id') or ''), [])
        if names:      # 같은 줄에 단다(메일에서 따로 떨어진 줄은 다른 공시처럼 보였다)
            parts.append('관심 분야 과제: ' + '; '.join(names[:3]) + (f' 외 {len(names) - 3}개' if len(names) > 3 else ''))      # 과제명에 쉼표가 있어 ; 로 잇는다
        out.append('- ' + ' · '.join(part for part in parts if part))
    return out


# 주력 제품·기술 글에서 버리는 말: 어느 공시에나 나와 가려 주지 못한다
_PRODUCT_STOP = frozenset('기반 기술 제품 제조 개발 생산 판매 서비스 솔루션 시스템 플랫폼 장비 기기 부품 소재 관련 분야 전문 사업 운영 설계 제작 공급 '
                          '활용 이용 지원 연구 응용 고도화 국산화 상용화 사업화 차세대 스마트 디지털 신규 주력 자사 당사 기업 회사 업체 '
                          'SW HW SYSTEM SOLUTION SERVICE PLATFORM'.split())
PRODUCT_WORDS = 6


def product_words(text: Any, known: list[str] | None = None) -> list[str]:
    """내 정보의 주력 제품·기술 한 줄 → 공시를 고르는 낱말(12-17 사용자: 회사 정보도 관심 공시를 고르는 데 쓴다).
    띄어쓰기·구두점으로 나누고, 어디에나 나오는 말(_PRODUCT_STOP)과 한 글자짜리는 버린다. 낱말을 지어내지 않는다(적힌 글자 그대로).
    known: 이미 있는 관심 분야 태그(같은 말은 다시 넣지 않는다)."""
    seen = {' '.join(str(word).split()).upper() for word in known or []}
    out: list[str] = []
    for word in re.split(r'[\s,·/()\[\]{}<>:;|&+"\'‘’“”、。.!?~]+', str(text or '')):
        word = re.sub(r'(?<=[가-힣]{2})(?:용|형|류|및|등)$', '', word.strip('-_'))      # 식품용 → 식품
        if len(word) < 2 or word.upper() in _PRODUCT_STOP or word in ('및', '등') or re.fullmatch(r'[\d.%-]+', word) or word.upper() in seen:
            continue
        seen.add(word.upper())
        out.append(word)
    return out[:PRODUCT_WORDS]


async def pblntf_section(hub: Any, topics: list[str], since: str, day: str, seen: list[str] | None = None) -> tuple[str, list[str]]:
    """데일리 보고의 "IRIS 인터넷 공시": 지난 보고 뒤에 처음 올라온 공시 전부(관심 분야와 상관없이. 12-16 교수: 공시 업데이트가 가장 중요).
    관심 분야에 맞는 과제가 있으면 그 이름을 단다. 없거나 자료가 없으면 빈 글. 모델이 아니라 코드가 자료 칸 그대로 쓴다.
    seen: 지난 보고들에 이미 실은 공시 ID(지난 보고 날 새벽에 올라온 공시가 다음 날 또 실리지 않게). 돌려주는 것: (글, 이번에 실은 공시 ID들)."""
    if hub is None or PBLNTF_TOOL not in getattr(hub, 'tools', {}):
        return '', []
    try:
        start = since or (date.fromisoformat(_day_of(day)) - timedelta(days=UPCOMING_FIRST_DAYS)).isoformat()
    except ValueError:
        return '', []
    already = set(seen or [])

    async def ask(arguments: dict[str, Any]) -> dict[str, Any]:
        result = await hub.call(PBLNTF_TOOL, arguments)
        try:
            found = json.loads(result.text) if not result.is_error else {}
        except ValueError:
            return {}
        return found if isinstance(found, dict) else {}

    found = await ask({'new_since': start, 'limit': 100, 'tasks': False})
    notices = [item for item in found.get('results') or [] if isinstance(item, dict) and str(item.get('pblntf_id') or '') not in already]
    if not notices:
        return '', []
    matched: dict[str, list[str]] = {}
    words = [' '.join(str(topic).split()) for topic in topics or [] if str(topic).strip()]
    if words:
        hits = await ask({'new_since': start, 'query_text': '|'.join(words), 'limit': 100})
        for item in hits.get('results') or []:
            if isinstance(item, dict):
                matched[str(item.get('pblntf_id') or '')] = [str(task.get('name') or '') for task in item.get('tasks') or []
                                                             if isinstance(task, dict) and task.get('name')]
    lines = pblntf_lines(notices, matched)
    if not lines:
        return '', []
    total, shown = len(notices), min(len(notices), PBLNTF_MAX)
    more = [f'그 밖에 {total - shown}건은 [인터넷 공시 목록](/rfp)에서 볼 수 있습니다.'] if total > shown else []
    return '\n'.join(['', f'**새 {PBLNTF_TITLE}**', '', *lines, *more]), [str(item.get('pblntf_id') or '') for item in notices]


async def pblntf_open_section(hub: Any, topics: list[str], day: str, skip: list[str] | None = None) -> str:
    """데일리 보고의 "관심 분야 인터넷 공시 · 의견 접수 중": 관심 분야 낱말이 공시·과제·RFP 글에 나오고 지금 의견을 받는 공시(12-17 교수: 새 공시 바로 아래).
    skip: 바로 위 "새 공시"에 이미 실은 공시 ID(두 번 싣지 않는다). 의견 접수가 먼저 끝나는 것부터. 관심 분야가 없거나 맞는 것이 없으면 빈 글."""
    words = [' '.join(str(topic).split()) for topic in topics or [] if str(topic).strip()]
    if hub is None or PBLNTF_TOOL not in getattr(hub, 'tools', {}) or not words:
        return ''
    try:
        result = await hub.call(PBLNTF_TOOL, {'state': 'open', 'query_text': '|'.join(words), 'limit': 100})
        found = json.loads(result.text) if not result.is_error else {}
    except ValueError:
        return ''
    today, skipped = _day_of(day), set(skip or [])
    notices = [item for item in (found.get('results') if isinstance(found, dict) else None) or []
               if isinstance(item, dict) and str(item.get('pblntf_id') or '') not in skipped and item.get('still_posted') is not False
               and str(item.get('opinion_end') or '')[:10] >= today]      # 자료 서버의 판정에 더해 날짜로 한 번 더 본다(끝난 것을 접수 중이라 하지 않게)
    notices.sort(key=lambda item: str(item.get('opinion_end') or ''))
    matched = {str(item.get('pblntf_id') or ''): [str(task.get('name') or '') for task in item.get('tasks') or [] if isinstance(task, dict) and task.get('name')]
               for item in notices if item.get('tasks_matched')}
    lines = pblntf_lines(notices, matched)
    if not lines:
        return ''
    more = [f'그 밖에 {len(notices) - len(lines)}건은 [인터넷 공시 목록](/rfp)에서 볼 수 있습니다.'] if len(notices) > len(lines) else []
    return '\n'.join(['', f'**{PBLNTF_OPEN_TITLE}**', '', *lines, *more])


def pblntf_count(answer: str, title: str = PBLNTF_TITLE) -> int:
    """보고에 실은 새 인터넷 공시 줄 수(코드가 쓴 "IRIS 인터넷 공시" 부분의 '- ' 줄). "그 밖에 n건" 도 더한다. title 을 주면 그 부분을 센다."""
    count, inside = 0, False
    for line in (answer or '').split('\n'):
        if re.match(r'^\s*(?:#{1,6}\s*)?\*\*[^*]+\*\*\s*$', line):
            inside = title in line
        elif inside and line.startswith('- '):
            count += 1
        elif inside and (more := re.match(r'^그 밖에 (\d+)건은 ', line)):
            count += int(more[1])
    return count


def with_pblntf(report: str, section: str) -> str:
    """인터넷 공시 부분(새 공시, 그 아래 관심 분야·접수 중 공시)을 맨 위(첫 부분 앞. 부분이 없으면 끝)에 넣는다 — 새 공시 > 관심 공시 > 나머지(12-17 교수)."""
    if not section:
        return report
    lines = (report or '').split('\n')
    heads = [index for index, line in enumerate(lines) if re.match(r'^\s*(?:#{1,6}\s*)?\*\*[^*]+\*\*\s*$', line)]
    at = heads[0] if heads else None
    if at is None:
        return (report or '').rstrip() + '\n' + section
    return '\n'.join(lines[:at]).rstrip() + '\n' + section + '\n\n' + '\n'.join(lines[at:])


def with_interest(report: str) -> str:
    """관심 분야에 맞는 것을 한데 모은다: "지금 신청할 수 있는 공고" 부분을 인터넷 공시 부분 바로 뒤(공시 부분이 없으면 맨 앞 부분 자리)로 옮긴다.
    메일은 이 둘을 "관심 분야" 한 칸에 색으로 나눠 싣는다(12-17 사용자). 옮길 부분이 없으면 그대로."""
    lines = (report or '').split('\n')
    heads = [index for index, line in enumerate(lines) if re.match(r'^\s*(?:#{1,6}\s*)?\*\*[^*]+\*\*\s*$', line)]
    start = next((index for index in heads if section_key(lines[index]) == '접수 중'), None)
    if start is None:
        return report
    end = next((index for index in heads if index > start), len(lines))
    block, rest = lines[start:end], lines[:start] + lines[end:]
    while block and not block[-1].strip():
        block.pop()
    heads = [index for index, line in enumerate(rest) if re.match(r'^\s*(?:#{1,6}\s*)?\*\*[^*]+\*\*\s*$', line)]
    at = next((index for index in heads if '공시' not in rest[index]), len(rest))      # 공시 부분들 다음의 첫 부분 앞
    return '\n'.join(rest[:at]).rstrip() + '\n\n' + '\n'.join(block) + ('\n\n' + '\n'.join(rest[at:]) if at < len(rest) else '\n')


def with_upcoming(report: str, section: str) -> str:
    """"곧 공고될 사업"을 "챙길 일" 앞(없으면 끝)에 넣는다."""
    if not section:
        return report
    lines = (report or '').split('\n')
    at = next((index for index, line in enumerate(lines) if re.match(r'^\s*(?:#{1,6}\s*|\*\*)\s*챙길\s*일', line)), None)
    if at is None:
        return (report or '').rstrip() + '\n' + section
    return '\n'.join(lines[:at]).rstrip() + '\n' + section + '\n\n' + '\n'.join(lines[at:])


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
