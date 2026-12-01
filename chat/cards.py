"""화면에 카드로 나가는 두 가지: 질문 카드(ask_user)와 준비할 것 체크리스트(save_checklist).

- 질문 카드: 공고에 신청할 수 있는지 따지다가 메모·조건·공고문으로 정할 수 없는 것만 사용자에게 묻는다. 모델이 ask_user 를
  부르면 카드를 띄우고 그 차례를 끝낸다(agent.py 가 CardResult.end_turn 을 보고 멈춘다). 답은 /api/chat 의 ask_id·answers 로 온다.
- 체크리스트: 공고 하나를 신청하려고 준비할 것(제출 서류, 일정)을 계정마다 따로 둔다. 문서 파일이 아니라 화면의 패널에 보인다.
  같은 chat.sqlite3 안의 checklists 표에 둔다(저장소 없이 띄운 서버에서는 메모리 안의 SQLite).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import json
import re
import secrets
import sqlite3
import time
from typing import Any, Callable

from . import interests
from .tools import ToolResult

ASK, CHECKLIST = 'ask_user', 'save_checklist'
NAMES = (ASK, CHECKLIST)
MAX_QUESTIONS, MIN_OPTIONS, MAX_OPTIONS = 4, 2, 5
MAX_CHECKLISTS, MAX_ITEMS, MAX_SCHEDULE = 20, 30, 10
MAX_ANSWER_CHARS = 1000
SKIPPED = '건너뜀'
ACTIONS = ('file', 'link', 'draft')
_ID = re.compile(r'[A-Za-z0-9_-]{1,24}')

SPECS = [
    {'type': 'function', 'function': {
        'name': ASK,
        'description': '''사용자에게 질문 카드를 띄워 고를 수 있는 답과 함께 묻는다. 부르면 이번 차례는 여기서 끝나고, 사용자의 답은 다음 메시지로 온다.
공고에 신청할 수 있는지 따질 때처럼, 사용자의 사정을 알아야만 정할 수 있는 것을 물을 때 쓴다.

- 내 정보·메모·검색 조건·공고문으로 이미 정할 수 있는 것은 묻지 않는다. 그런 것은 답에서 근거와 함께 판정한다.
- 기준 하나에 질문 하나. 한 번에 1~4개.
- why 에는 이 질문이 공고문의 어느 대목에서 나왔는지 적는다(예: "공고문 2쪽 · 공고일 기준 횡성군 소재").
- options 는 짧은 답 문구 2~5개(예: "예, 횡성군에 있음", "아니오", "모름"). 여럿을 고를 수 있으면 multi 를 true 로.
  사용자는 고르지 않고 직접 써서 답하거나 건너뛸 수도 있다.
- 답이 내 정보 항목(소재지, 기업 형태, 설립일, 상시근로자 수, 매출, 업종, 인증·보유, 대표자)이면 다음에 다시 묻지 않게 update_profile 로 저장한다.
  그 밖에 앞으로도 쓸 사정은 save_note 로 메모해 둔다(그 도구가 있는 대화에서).
- 카드 앞에 쓰는 글은 한두 문장으로 짧게 한다. 질문을 글로 되풀이하지 않는다.''',
        'parameters': {'type': 'object', 'properties': {
            'questions': {'type': 'array', 'minItems': 1, 'maxItems': MAX_QUESTIONS, 'items': {'type': 'object', 'properties': {
                'id': {'type': 'string', 'description': '질문을 가리키는 짧은 영문 id(생략하면 붙여 준다)'},
                'question': {'type': 'string'},
                'why': {'type': 'string', 'description': '근거가 된 공고문 대목(쪽수 · 조건)'},
                'options': {'type': 'array', 'minItems': MIN_OPTIONS, 'maxItems': MAX_OPTIONS, 'items': {'type': 'string'}},
                'multi': {'type': 'boolean'}}, 'required': ['question', 'options']}}},
            'required': ['questions']}}},
    {'type': 'function', 'function': {
        'name': CHECKLIST,
        'description': f'''공고 하나를 신청하려고 준비할 것을 사용자 화면의 "준비할 것" 패널에 체크리스트로 정리한다(문서 파일이 아니다). checklist_id 를 주면 그 체크리스트를 고친다.
신청할 수 있다고 판정한 공고의 서류 준비를 돕기로 했을 때, 공고문의 제출 서류·신청 절차·일정을 읽고 쓴다.

- title: 공고 이름(짧게). url: 공고 원문이나 접수 페이지 주소. due: 접수 마감 "YYYY-MM-DD" 또는 "YYYY-MM-DDTHH:MM".
- items: 준비할 것 {MAX_ITEMS}개까지. text 는 서류·할 일 이름, note 는 짧은 도움말(발급처, 양식 번호, 주의할 점).
  action 은 그 항목을 누르면 할 일: kind "file"(이미 만든 파일 열기, file_id), "link"(주소 열기, url), "draft"(prompt 를 사용자 대신 보내 초안 쓰기 시작, 예: "사업계획서 초안 써줘"). label 은 버튼 글(짧게).
- schedule: 설명회·접수·발표 같은 날짜 {MAX_SCHEDULE}개까지 {{date: "YYYY-MM-DD", text}}.
- 고칠 때 items 를 주면 목록 전체가 바뀐다. 그대로 둘 항목도 id 와 함께 다시 넣는다(완료 표시는 id 가 같으면 남는다).
- 패널은 화면에 따로 보이므로 답에서는 몇 가지를 준비해야 하는지와 가장 급한 것만 짧게 말한다. checklist_id·file_id 는 답에 쓰지 않는다.''',
        'parameters': {'type': 'object', 'properties': {
            'checklist_id': {'type': 'string', 'description': '고칠 체크리스트의 id(새로 만들 때는 생략)'},
            'title': {'type': 'string'}, 'url': {'type': 'string'}, 'due': {'type': 'string'},
            'items': {'type': 'array', 'maxItems': MAX_ITEMS, 'items': {'type': 'object', 'properties': {
                'id': {'type': 'string'}, 'text': {'type': 'string'}, 'note': {'type': 'string'}, 'done': {'type': 'boolean'},
                'action': {'type': 'object', 'properties': {
                    'kind': {'type': 'string', 'enum': list(ACTIONS)}, 'label': {'type': 'string'},
                    'file_id': {'type': 'string'}, 'url': {'type': 'string'}, 'prompt': {'type': 'string'}}, 'required': ['kind', 'label']}},
                'required': ['text']}},
            'schedule': {'type': 'array', 'maxItems': MAX_SCHEDULE, 'items': {'type': 'object', 'properties': {
                'date': {'type': 'string'}, 'text': {'type': 'string'}}, 'required': ['date', 'text']}}}}}},
]


class CardError(ValueError):
    pass


@dataclass
class CardResult(ToolResult):
    """도구 결과에 화면으로 보낼 이벤트와, 이 결과로 차례를 끝낼지를 더한 것(agent.py 가 읽는다)."""
    event: dict[str, Any] | None = None          # 결과를 낸 뒤 화면에 보낼 이벤트({type:'ask'} 또는 {type:'checklist'})
    end_turn: bool = False                       # 이 도구를 부른 차례에서 멈추고 사용자를 기다린다
    lead: str = ''                               # 모델이 카드 앞에 아무 글도 쓰지 않았을 때 답으로 쓸 글


def _text(value: Any, limit: int) -> str:
    return ' '.join(str(value or '').split())[:limit] if isinstance(value, (str, int, float)) else ''


def _listed(value: Any, name: str) -> list[Any]:
    """모델이 목록을 JSON 글로 감싸 보내는 일이 있다: 풀어서 받는다."""
    if isinstance(value, str) and value.strip():
        try:
            value = json.loads(value)
        except ValueError:
            raise CardError(f'{name} 는 JSON 글이 아니라 목록(배열) 그대로 보내야 합니다') from None
    if value in (None, ''):
        return []
    if not isinstance(value, list):
        raise CardError(f'{name} 는 목록(배열)이어야 합니다')
    return value


def _web_url(value: Any) -> str:
    url = str(value or '').strip()
    if not url:
        return ''
    if not re.fullmatch(r'https?://[^\s<>"]{3,1000}', url, re.I):
        raise CardError(f'주소는 http:// 나 https:// 로 시작해야 합니다: {url[:80]}')
    return url


def _when(value: Any, name: str) -> str:
    """'YYYY-MM-DD' 또는 'YYYY-MM-DDTHH:MM'(공백으로 이어도 받는다). 비었으면 ''."""
    text = str(value or '').strip().replace(' ', 'T')
    if not text:
        return ''
    for shape in ('%Y-%m-%d', '%Y-%m-%dT%H:%M'):
        try:
            return datetime.strptime(text, shape).strftime(shape)
        except ValueError:
            continue
    raise CardError(f'{name} 는 "YYYY-MM-DD" 또는 "YYYY-MM-DDTHH:MM" 이어야 합니다: {text[:40]}')


# ── 질문 카드 ──────────────────────────────────────────────

def clean_ask(arguments: dict[str, Any]) -> dict[str, Any]:
    """모델이 보낸 질문들 → 카드 {id, questions: [{id, question, why, options, multi}], answered: False}."""
    raw = _listed(arguments.get('questions'), 'questions')
    if not 1 <= len(raw) <= MAX_QUESTIONS:
        raise CardError(f'질문은 1~{MAX_QUESTIONS}개여야 합니다')
    questions, used = [], set()
    for number, entry in enumerate(raw, 1):
        if not isinstance(entry, dict):
            raise CardError('questions 의 각 항목은 {question, options, …} 객체여야 합니다')
        question = _text(entry.get('question'), 200)
        if not question:
            raise CardError(f'{number}번째 질문에 question 이 비어 있습니다')
        options = list(dict.fromkeys(option for option in (_text(item, 60) for item in _listed(entry.get('options'), 'options')) if option))
        if not MIN_OPTIONS <= len(options) <= MAX_OPTIONS:
            raise CardError(f'"{question[:30]}" 의 options 는 서로 다른 짧은 답 {MIN_OPTIONS}~{MAX_OPTIONS}개여야 합니다')
        wanted = str(entry.get('id') or '').strip()
        question_id = wanted if _ID.fullmatch(wanted) and wanted not in used else f'q{number}'
        while question_id in used:
            question_id += '_'
        used.add(question_id)
        questions.append({'id': question_id, 'question': question, 'why': _text(entry.get('why'), 160), 'options': options,
                          'multi': entry.get('multi') is True})
    return {'id': secrets.token_urlsafe(6), 'questions': questions, 'answered': False}


def ask_result(arguments: dict[str, Any]) -> ToolResult:
    try:
        ask = clean_ask(arguments)
    except CardError as exc:
        return ToolResult(f'{exc}. 고쳐서 다시 호출하세요.', is_error=True)
    count = len(ask['questions'])
    note = {'shown': count, 'note': '질문 카드를 화면에 띄웠습니다. 이번 차례는 여기서 끝나고, 사용자의 답이 다음 메시지로 옵니다.'}
    return CardResult(json.dumps(note, ensure_ascii=False), summary={'questions': count}, event={'type': 'ask', 'ask': ask}, end_turn=True,
                      lead='확인할 것이 하나 있습니다.' if count == 1 else f'확인할 것이 {count}가지 있습니다.')


def find_ask(messages: list[dict[str, Any]], ask_id: Any) -> dict[str, Any] | None:
    """대화에서 그 id 의 질문 카드가 실린 답 메시지."""
    return next((message for message in messages if message.get('role') == 'assistant' and isinstance(message.get('ask'), dict)
                 and message['ask'].get('id') == ask_id), None) if isinstance(ask_id, str) and ask_id else None


def read_answers(ask: dict[str, Any], answers: Any, message: str = '') -> tuple[str, list[dict[str, str]]]:
    """카드에 대한 답 [{id, answer}] → (모델에 보낼 글, 대화에 둘 [{question, answer}]). 답하지 않은 질문은 건너뛴 것으로 본다.
    answer 는 고른 답 문구, 직접 쓴 글, '' (건너뜀). 여럿을 고르는 질문은 목록으로 와도 받는다."""
    if not isinstance(answers, list) or len(answers) > MAX_QUESTIONS:
        raise CardError('answers 는 [{id, answer}] 목록이어야 합니다.')
    known = {question['id']: question for question in ask['questions']}
    given: dict[str, str] = {}
    for entry in answers:
        if not isinstance(entry, dict) or entry.get('id') not in known or entry['id'] in given:
            raise CardError('카드에 없는 질문에 대한 답입니다.')
        value = entry.get('answer')
        if isinstance(value, list):
            value = ', '.join(str(item) for item in value if isinstance(item, (str, int, float)))
        if value is not None and not isinstance(value, (str, int, float)):
            raise CardError('답은 글이어야 합니다.')
        value = ' '.join(str(value if value is not None else '').split())
        if len(value) > MAX_ANSWER_CHARS:
            raise CardError(f'답은 {MAX_ANSWER_CHARS}자까지입니다.')
        given[entry['id']] = value
    pairs = [{'question': question['question'], 'answer': given.get(question['id'], '')} for question in ask['questions']]
    lines = [f'- {pair["question"]} → {pair["answer"] or SKIPPED}' for pair in pairs]
    text = '[질문 카드에 대한 답]\n' + '\n'.join(lines)
    if message.strip():
        text += '\n\n' + message.strip()
    return text, pairs


# ── 체크리스트 ─────────────────────────────────────────────

_TABLE = '''CREATE TABLE IF NOT EXISTS checklists (     -- 준비할 것 체크리스트(하나가 행 하나, 내용은 JSON)
    user TEXT NOT NULL,
    id TEXT NOT NULL,
    updated REAL NOT NULL,
    data TEXT NOT NULL,
    PRIMARY KEY (user, id)
)'''


def summary(entry: dict[str, Any]) -> dict[str, Any]:
    """목록·이벤트에 싣는 한 줄: {id, title, due, done(끝낸 항목 수), total, updated}."""
    return {'id': entry['id'], 'title': entry['title'], 'due': entry.get('due', ''), 'done': sum(1 for item in entry['items'] if item['done']),
            'total': len(entry['items']), 'updated': entry['updated']}


def finished(entry: dict[str, Any]) -> bool:
    return bool(entry['items']) and all(item['done'] for item in entry['items'])


class Checklists:
    """계정마다의 체크리스트. connection: chat.sqlite3 의 연결(storage.Database._connection). 없으면 메모리에 둔다."""

    def __init__(self, connection: sqlite3.Connection | None = None, limit: int = MAX_CHECKLISTS):
        self._connection = connection or sqlite3.connect(':memory:', check_same_thread=False)
        self._connection.execute(_TABLE)
        self._connection.commit()
        self.limit = limit

    def list(self, user: str) -> list[dict[str, Any]]:
        """그 계정의 체크리스트(최근에 고친 것부터)."""
        found = []
        for (data,) in self._connection.execute('SELECT data FROM checklists WHERE user = ? ORDER BY updated DESC, id', (user,)):
            try:
                entry = json.loads(data)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get('id'):
                found.append(entry)
        return found

    def summaries(self, user: str) -> list[dict[str, Any]]:
        return [summary(entry) for entry in self.list(user)]

    def get(self, user: str, checklist_id: Any) -> dict[str, Any] | None:
        return next((entry for entry in self.list(user) if entry['id'] == checklist_id), None) if isinstance(checklist_id, str) else None

    def save(self, user: str, entry: dict[str, Any]) -> dict[str, Any]:
        """저장하고, 상한을 넘으면 다 끝낸 것 가운데 오래된 것부터(없으면 가장 오래 손대지 않은 것부터) 지운다."""
        self._connection.execute('INSERT OR REPLACE INTO checklists (user, id, updated, data) VALUES (?, ?, ?, ?)',
                                 (user, entry['id'], float(entry['updated']), json.dumps(entry, ensure_ascii=False, separators=(',', ':'))))
        mine = self.list(user)
        others = sorted((kept for kept in mine if kept['id'] != entry['id']), key=lambda kept: (not finished(kept), kept['updated']))
        for dropped in others[:max(0, len(mine) - self.limit)]:
            self._connection.execute('DELETE FROM checklists WHERE user = ? AND id = ?', (user, dropped['id']))
        self._connection.commit()
        return entry

    def toggle(self, user: str, checklist_id: str, item_id: Any, done: bool) -> dict[str, Any] | None:
        """항목 하나의 완료 표시를 바꾼다. 체크리스트나 항목이 없으면 None."""
        entry = self.get(user, checklist_id)
        item = next((item for item in (entry or {}).get('items', []) if item['id'] == item_id), None)
        if item is None:
            return None
        item['done'] = bool(done)
        entry['updated'] = time.time()
        return self.save(user, entry)

    def attach(self, user: str, checklist_id: str, conversation_id: str) -> None:
        """새 대화에서 만든 체크리스트에, 답이 저장된 뒤에야 정해지는 대화 id 를 붙인다."""
        entry = self.get(user, checklist_id)
        if entry is not None and not entry.get('conversation_id'):
            entry['conversation_id'] = conversation_id
            self.save(user, entry)

    def delete(self, user: str, checklist_id: str) -> bool:
        done = self._connection.execute('DELETE FROM checklists WHERE user = ? AND id = ?', (user, checklist_id)).rowcount
        self._connection.commit()
        return bool(done)

    def forget(self, user: str) -> None:
        """그 계정의 체크리스트를 모두 지운다(처음부터 다시, 계정 삭제)."""
        self._connection.execute('DELETE FROM checklists WHERE user = ?', (user,))
        self._connection.commit()

    def note(self, user: str, today: date | None = None, limit: int = 10) -> str:
        """모델에 덧붙이는 안내: 아직 끝나지 않은 체크리스트와 남은 항목·마감·다가오는 일정."""
        today_text = (today or date.today()).isoformat()
        lines = []
        for entry in [entry for entry in self.list(user) if not finished(entry)][:limit]:
            left = [item['text'] for item in entry['items'] if not item['done']]
            shown = ', '.join(left[:6]) + (f' 외 {len(left) - 6}개' if len(left) > 6 else '')
            coming = [f'{step["date"]} {step["text"]}' for step in entry.get('schedule') or [] if step['date'][:10] >= today_text][:3]
            due = entry.get('due') or ''
            lines.append(f'- checklist_id {entry["id"]}: "{entry["title"]}"' + (f' · 마감 {due}' + (' (지남)' if due[:10] < today_text else '') if due else '')
                         + f' · {len(entry["items"]) - len(left)}/{len(entry["items"])} 완료' + (f'\n  남은 것: {shown}' if left else '')
                         + (f'\n  다가오는 일정: {"; ".join(coming)}' if coming else ''))
        if not lines:
            return ''
        return ('\n\n사용자가 준비 중인 체크리스트(화면의 "준비할 것" 패널, 오늘은 ' + today_text + '):\n' + '\n'.join(lines) +
                '\n사용자가 준비 상황을 묻거나 마감·일정이 7일 안으로 다가왔으면 남은 것과 날짜를 짚어 줍니다. '
                '고칠 때는 save_checklist 에 checklist_id 를 넣습니다. checklist_id 는 답에 쓰지 않습니다.')


def clean_checklist(arguments: dict[str, Any], known: dict[str, Any] | None, has_file: Callable[[Any], bool]) -> dict[str, Any]:
    """모델이 보낸 값 → 저장할 체크리스트. known: 고칠 체크리스트(주지 않은 값은 그대로 남긴다)."""
    known = known or {}
    title = _text(arguments.get('title'), 80) or known.get('title', '')
    if not title:
        raise CardError('title(공고 이름)이 비어 있습니다')
    url = _web_url(arguments['url']) if 'url' in arguments else known.get('url', '')
    due = _when(arguments['due'], 'due') if 'due' in arguments else known.get('due', '')
    if 'items' in arguments or not known:
        raw = _listed(arguments.get('items'), 'items')
        if not raw:
            raise CardError('items 에 준비할 것을 하나 이상 넣으세요')
        if len(raw) > MAX_ITEMS:
            raise CardError(f'items 는 {MAX_ITEMS}개까지입니다')
        before = {item['id']: item for item in known.get('items') or []}
        items, used = [], set()
        for number, entry in enumerate(raw, 1):
            if not isinstance(entry, dict):
                raise CardError('items 의 각 항목은 {text, note, done, action} 객체여야 합니다')
            text = _text(entry.get('text'), 200)
            if not text:
                raise CardError(f'{number}번째 항목의 text 가 비어 있습니다')
            wanted = str(entry.get('id') or '').strip()
            item_id = wanted if _ID.fullmatch(wanted) and wanted not in used else secrets.token_urlsafe(4)
            used.add(item_id)
            done = entry['done'] is True if isinstance(entry.get('done'), bool) else bool(before.get(item_id, {}).get('done'))
            items.append({'id': item_id, 'text': text, 'note': _text(entry.get('note'), 300), 'done': done,
                          'action': _action(entry.get('action'), text, has_file)})
    else:
        items = known['items']
    if 'schedule' in arguments or not known:
        raw = _listed(arguments.get('schedule'), 'schedule')
        if len(raw) > MAX_SCHEDULE:
            raise CardError(f'schedule 은 {MAX_SCHEDULE}개까지입니다')
        schedule = []
        for entry in raw:
            if not isinstance(entry, dict) or not _text(entry.get('text'), 120):
                raise CardError('schedule 의 각 항목은 {date, text} 객체여야 합니다')
            schedule.append({'date': _when(entry.get('date'), 'schedule 의 date') or '', 'text': _text(entry.get('text'), 120)})
        if any(not step['date'] for step in schedule):
            raise CardError('schedule 의 date 가 비어 있습니다')
        schedule.sort(key=lambda step: step['date'])
    else:
        schedule = known.get('schedule') or []
    now = time.time()
    return {'id': known.get('id') or secrets.token_urlsafe(6), 'title': title, 'url': url, 'due': due, 'items': items, 'schedule': schedule,
            'conversation_id': known.get('conversation_id', ''), 'created': known.get('created') or now, 'updated': now}


def _action(value: Any, text: str, has_file: Callable[[Any], bool]) -> dict[str, Any] | None:
    if value in (None, '', {}):
        return None
    if not isinstance(value, dict) or value.get('kind') not in ACTIONS:
        raise CardError(f'"{text[:30]}" 의 action.kind 는 file, link, draft 가운데 하나여야 합니다')
    kind = value['kind']
    action: dict[str, Any] = {'kind': kind, 'label': _text(value.get('label'), 40) or {'file': '파일 열기', 'link': '열기', 'draft': '초안 쓰기'}[kind]}
    if kind == 'file':
        if not has_file(value.get('file_id')):
            raise CardError(f'"{text[:30]}" 의 file_id 가 이 사용자의 파일이 아닙니다. 앞선 도구 결과에 적힌 file_id 를 그대로 쓰세요')
        action['file_id'] = str(value['file_id'])
    elif kind == 'link':
        action['url'] = _web_url(value.get('url'))
        if not action['url']:
            raise CardError(f'"{text[:30]}" 의 link 에 url 이 없습니다')
    else:
        action['prompt'] = ' '.join(str(value.get('prompt') or '').split())[:500]
        if not action['prompt']:
            raise CardError(f'"{text[:30]}" 의 draft 에 prompt 가 없습니다')
    return action


class Tools:
    """질문 카드·체크리스트 도구. LocalTools 의 extra 자리에 들어가고, 그 대화에만 더 주는 도구(inner: 에이전트 대화의 맡긴 일 도구)를 감싼다."""

    def __init__(self, user: str, checklists: Checklists, has_file: Callable[[str, Any], bool], inner: Any = None, conversation_id: str = '',
                 profile: tuple[Callable[[], dict[str, Any]], Callable[[dict[str, Any]], None]] | None = None):
        self.user, self.checklists, self.has_file, self.inner, self.conversation_id = user, checklists, has_file, inner, conversation_id
        self.profile = profile                           # (내 정보의 기업 정보를 읽는 함수, 저장하는 함수). 있으면 update_profile 을 준다

    def specs(self) -> list[dict[str, Any]]:
        return SPECS + ([interests.SPEC] if self.profile else []) + (self.inner.specs() if self.inner else [])

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult | None:
        if name == ASK:
            return ask_result(arguments)
        if name == CHECKLIST:
            return self._checklist(arguments)
        if name == interests.NAME and self.profile:
            return interests.update(arguments if isinstance(arguments, dict) else {}, *self.profile)
        return await self.inner.call(name, arguments) if self.inner else None

    def _checklist(self, arguments: dict[str, Any]) -> ToolResult:
        mine = self.checklists.list(self.user)
        listing = ', '.join(f'{entry["id"]}("{entry["title"]}")' for entry in mine) or '없음'
        wanted = str(arguments.get('checklist_id') or '').strip()
        known = next((entry for entry in mine if entry['id'] == wanted), None)
        if wanted and known is None:
            return ToolResult(f'그 checklist_id 의 체크리스트가 없습니다. 지금 있는 것: {listing}', is_error=True)
        try:
            entry = clean_checklist(arguments, known, lambda file_id: self.has_file(self.user, file_id))
        except CardError as exc:
            return ToolResult(f'{exc}. 고쳐서 다시 호출하세요.', is_error=True)
        if known is None:
            entry['conversation_id'] = self.conversation_id
        self.checklists.save(self.user, entry)
        shown = summary(entry)
        result = {'saved': entry['title'], 'checklist_id': entry['id'], 'items': shown['total'], 'done': shown['done'],
                  'note': '사용자 화면의 "준비할 것" 패널에 보입니다. 답에서는 몇 가지를 준비해야 하는지와 가장 급한 것만 짧게 말하세요.'}
        return CardResult(json.dumps(result, ensure_ascii=False), summary={'checklist': entry['title'], 'items': shown['total']},
                          event={'type': 'checklist', 'checklist': shown})


__all__ = ['ASK', 'CHECKLIST', 'NAMES', 'SPECS', 'CardError', 'CardResult', 'Checklists', 'Tools', 'ask_result', 'clean_ask', 'clean_checklist',
           'find_ask', 'read_answers', 'summary', 'finished']
