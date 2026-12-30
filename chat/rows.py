"""데일리 보고의 공고 표를 공고마다 따로(동시에) 쓰고 코드가 조립한다.

에이전트는 어느 공고를 어느 부분에 실을지만 고른다(고른 글: 부분 제목 + "- [n]" 줄). 공고 한 줄의 칸은 공고문 발췌를 근거로 공고마다
따로 쓴다: 지역·사업 내용·준비할 것·내 조건을 한 번(write_cells), 지원 금액은 공고문 전체로 한 번(daily_money.money_one).
에이전트가 발췌(get_history_requirements)를 받는 순간 그 공고들의 칸 쓰기를 미리 시작해(Prefetch), 에이전트가 고르는 동안 함께 돈다.
12-09 실측: 표 전체를 한 번에 쓰는 데 61초, 금액 칸을 2개씩 쓰는 데 174초가 걸렸다(데일리 한 번 309초).
조립한 표는 예전과 같은 검사(daily_report.fix_report 등)를 그대로 거친다."""
from __future__ import annotations

import asyncio
import json
import re
from datetime import date, timedelta
from typing import Any, Callable

from . import daily_money, interests, tables, tasks
from .agent_checks import foreign_words
from .llm import LlmError, background_gate, careful

ROWS_PER_SECTION = 7             # 부분마다 메일 표에 싣는 공고 수(나머지는 "그 밖에 N건"으로 전체 목록에)
BUILD_TIMEOUT = 600.0            # 칸 쓰기를 기다리는 시간 전체(넘으면 다 쓴 것까지만 쓰고 나머지 칸은 "공고문 확인")
CELL_TOKENS = 1500               # 칸 하나의 답 길이(생각은 따로 센다)
UNKNOWN = '공고문 확인'
UNKNOWN_VERDICT = '확인 필요 — 신청 자격 공고문 확인'
_PICK = re.compile(r'^\s*[-*•]\s*\[(\d{1,3})\]\s*[—–:\-]?\s*(.*)$')
_FIELDS = ('지역', '사업 내용', '준비할 것', '내 조건')

CELL_PROMPT = '''오늘은 {day}입니다. 데일리 보고 표의 한 줄(공고 하나)을 씁니다. 아래 공고 발췌만 근거로 씁니다.
챙겨 보는 분야·주제: {topics}
{profile}

공고 발췌(JSON):
{excerpt}

칸마다 쓰는 법:
{rules}

다른 말 없이 JSON 하나만 답합니다: {{"지역": "…", "사업 내용": "…", "준비할 것": "…", "내 조건": "…"}}'''
NO_PROFILE = '내 정보: 비어 있음. 내 조건은 "가능"이라 쓰지 않고 "확인 필요 — " 뒤에 공고문의 핵심 신청 자격을 적습니다.'


def _heading(line: str) -> str | None:
    """부분 제목 줄이면 제목 글, 아니면 None."""
    stripped = line.strip()
    if not (stripped.startswith('#') or (len(stripped) > 4 and stripped.startswith('**') and stripped.endswith('**'))):
        return None
    found = tasks._SECTION.match(stripped)
    return found.group(1).strip('* ') if found else None


def is_selection(answer: str) -> bool:
    """에이전트가 고른 글인가: 공고 표가 없고, 부분 제목 아래 "- [n]" 줄이 있다. 부분 사이의 "---" 가름줄이나 공고가 아닌 표(챙길 일의 표 등)는
    공고 표로 치지 않는다(코드 검토 12-09: "---" 하나로 옛 길로 빠져 메일에 표 없이 "- [12]" 줄만 갔다)."""
    lines = (answer or '').split('\n')
    if not (tasks.tally(answer) and any(_PICK.match(line) for line in lines)):
        return False
    return not any('|' in line and tables.RULE.match(line) and index and '공고' in lines[index - 1]
                   for index, line in enumerate(lines))


def parse(answer: str) -> list[dict[str, Any]]:
    """고른 글 → 부분들 [{title, key, picks: [(번호, 찾던 이유)], text: [그 밖의 줄]}]. 첫 제목 앞의 글은 버린다."""
    sections: list[dict[str, Any]] = []
    for line in (answer or '').split('\n'):
        title = _heading(line)
        if title is not None:
            sections.append({'title': title, 'key': tables.section_key(title), 'picks': [], 'text': []})
            continue
        if not sections:
            continue
        pick = _PICK.match(line)
        if pick and sections[-1]['key']:
            sections[-1]['picks'].append((int(pick[1]), pick[2].strip()))
        elif line.strip():
            sections[-1]['text'].append(line.rstrip())
    return sections


def _notice_key(item: dict[str, Any] | None) -> str:
    found = daily_money.NOTICE_IDS.search(str((item or {}).get('url') or ''))
    return found[0] if found else ''


def _excerpt_text(excerpt: dict[str, Any]) -> str:
    shown = {key: value for key, value in excerpt.items() if key not in ('url', 'document_id') and value not in (None, '', [])}
    return json.dumps(shown, ensure_ascii=False, indent=1)


def _from_source(item: dict[str, Any]) -> dict[str, Any]:
    """발췌가 없는 공고(웹에서 찾은 것 등)는 출처의 제목·사실·소개글로 대신한다."""
    return {'title': item.get('title'), 'facts': dict((label, text) for label, text in item.get('facts') or [] if isinstance(label, str)),
            'snippet': item.get('snippet'), 'site': item.get('site')}


def _parse_cells(text: str) -> dict[str, str] | None:
    found = re.search(r'\{.*\}', text or '', re.S)
    if not found:
        return None
    try:
        data = json.loads(found[0])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    cells = {field: ' '.join(str(data.get(field) or '').replace('|', '/').split()) for field in _FIELDS}
    return cells if any(cells.values()) else None


async def write_cells(llm: Any, excerpt: dict[str, Any], profile: str, topics: list[str], day: str) -> dict[str, str] | None:
    """공고 하나의 지역·사업 내용·준비할 것·내 조건. JSON 이 아니면 한 번 다시 묻는다. 끝내 못 쓰면 None."""
    messages = [{'role': 'user', 'content': CELL_PROMPT.format(day=day, topics=', '.join(topics) or '(정하지 않음)', profile=profile or NO_PROFILE,
                                                              excerpt=_excerpt_text(excerpt), rules=tasks.CELL_RULES)}]
    known, written = _excerpt_text(excerpt), None
    for _ in range(2):
        try:
            reply = await llm.complete(messages, max_tokens=CELL_TOKENS, **careful(llm))
        except LlmError:
            return written
        cells = _parse_cells(reply.get('content') or '')
        mixed = [word for value in (cells or {}).values() for word in foreign_words(str(value), known)]
        if cells and not mixed:
            return cells
        written = cells or written
        ask = (f'칸에 한국어가 아닌 낱말({", ".join(mixed[:3])})이 섞였습니다. 그 낱말만 한국어로 바꿔 ' if mixed else '다른 말 없이 ')
        messages += [{'role': 'assistant', 'content': reply.get('content') or ''},
                     {'role': 'user', 'content': ask + 'JSON 하나만 다시 답하세요: {"지역": "…", "사업 내용": "…", "준비할 것": "…", "내 조건": "…"}'}]
    return written


class Prefetch:
    """공고마다 칸 쓰기(write_cells)와 금액 쓰기(money_one)를 미리, 한꺼번에 lanes(llm)개씩 돌린다.
    에이전트가 발췌를 받으면(LocalTools.observe → seen) 그 공고들을 바로 시작하고, 보고를 조립할 때(need) 남은 것을 시작해 기다린다."""

    def __init__(self, llm: Any, hub: Any, company: Callable[[], dict[str, Any] | None], topics: list[str], day: str):
        self.llm, self.hub, self.company, self.topics, self.day = llm, hub, company, list(topics or []), day
        self.excerpts: dict[str, dict[str, Any]] = {}
        self.cells: dict[str, asyncio.Task] = {}
        self.money: dict[str, asyncio.Task] = {}
        self.fetching: list[asyncio.Task] = []

    def cancel(self) -> None:
        """아직 도는 미리 쓰기를 모두 멈춘다(보고를 못 만들었거나 다 만든 뒤). 남겨 두면 다음 사람의 데일리와 같은 문을 붙잡는다."""
        for task in [*self.fetching, *self.cells.values(), *self.money.values()]:
            if not task.done():
                task.cancel()

    def profile(self) -> tuple[str, str]:
        """(모델에 줄 내 정보 글, 기업 형태)."""
        company = self.company() if callable(self.company) else None
        return (interests.note(company, self.topics) if company else ''), str((company or {}).get('applicant') or '')

    def seen(self, text: str) -> None:
        """get_history_requirements 결과 글에서 공고 번호를 읽어 그 공고들의 칸 쓰기를 시작한다(발췌는 줄이지 않은 것을 따로 받는다)."""
        keys = list(dict.fromkeys(daily_money.NOTICE_IDS.findall(text or '')))
        if keys and self.llm is not None:
            self.fetching.append(asyncio.ensure_future(self._fetch(keys)))

    async def _fetch(self, keys: list[str]) -> None:
        wanted = [key for key in keys if key not in self.excerpts]
        if wanted:
            self.excerpts.update(await daily_money.notice_excerpts(self.hub, wanted))
        found = [key for key in keys if key in self.excerpts]
        # 금액 쓰기(공고문 전체를 읽어 오래 걸린다. 실측 85초)를 먼저 줄 세운다: 칸 쓰기 뒤에 서면 그만큼 끝이 늦어진다(12-09 실측)
        for key in found:
            if key not in self.money and daily_money.money_ready(self.excerpts[key]):
                self.money[key] = asyncio.ensure_future(self._money(key, self.excerpts[key]))
        for key in found:
            if key not in self.cells:
                self.cells[key] = asyncio.ensure_future(self._cells(self.excerpts[key]))

    async def _cells(self, excerpt: dict[str, Any]) -> dict[str, str] | None:
        async with background_gate(self.llm):
            return await write_cells(self.llm, excerpt, self.profile()[0], self.topics, self.day)

    async def _money(self, key: str, excerpt: dict[str, Any]) -> dict[str, str] | None:
        async with background_gate(self.llm):
            return await daily_money.money_one(self.llm, self.hub, key, excerpt, self.profile()[1])

    async def need(self, keys: list[str], extra: dict[str, dict[str, Any]], timeout: float = BUILD_TIMEOUT) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
        """keys(기업마당 공고)와 extra(번호 → 발췌 대신 쓸 출처 글)의 칸을 기다린다. 고르지 않은 공고의 미리 쓰기는 멈춘다.
        (공고 → 칸, 공고 → 금액)."""
        if self.fetching:
            await asyncio.gather(*self.fetching, return_exceptions=True)
        if self.llm is not None:
            await self._fetch(keys)
        for key, task in [*self.cells.items(), *self.money.items()]:
            if key not in keys:
                task.cancel()
        for name, excerpt in extra.items():
            if name not in self.cells and self.llm is not None:
                self.cells[name] = asyncio.ensure_future(self._cells(excerpt))
        waiting = [task for name, task in [*self.cells.items(), *self.money.items()] if name in keys or name in extra]
        if waiting:
            await asyncio.wait(waiting, timeout=timeout)

        def done(table: dict[str, asyncio.Task]) -> dict[str, dict[str, str]]:
            return {name: task.result() for name, task in table.items()
                    if task.done() and not task.cancelled() and task.exception() is None and task.result()}
        for task in waiting:
            if not task.done():
                task.cancel()
        return done(self.cells), done(self.money)


def _start_of(item: dict[str, Any], excerpt: dict[str, Any] | None) -> str:
    """신청 시작일: 출처의 접수 기간, 없으면 공고문 발췌의 application_start."""
    start = tables.source_window(item)[0]
    if not start:
        found = re.fullmatch(r'\s*(20\d{2}-\d{2}-\d{2})', str((excerpt or {}).get('application_start') or ''))
        start = found[1] if found else ''
    return start


def _end_of(item: dict[str, Any], excerpt: dict[str, Any] | None) -> str:
    """신청 마감일: 표의 마감 칸(_row)과 같은 차례로 — 공고문 발췌의 application_end, 없으면 출처의 접수 기간."""
    found = re.match(r'\s*(20\d{2}-\d{2}-\d{2})', str((excerpt or {}).get('application_end') or ''))
    return found[1] if found else tables.source_window(item)[1]


def _section(sections: list[dict[str, Any]], key: str) -> dict[str, Any]:
    """그 부분(없으면 SECTIONS 차례에 맞는 자리에 빈 부분을 만들어 넣는다)."""
    found = next((section for section in sections if section['key'] == key), None)
    if found:
        return found
    order = [name for name, _ in tasks.SECTIONS]
    title = dict(tasks.SECTIONS)[key]
    made = {'title': title, 'key': key, 'picks': [], 'text': []}
    at = next((index for index, section in enumerate(sections)
               if not section['key'] or (section['key'] in order and order.index(section['key']) > order.index(key))), len(sections))
    sections.insert(at, made)
    return made


def _resection(sections: list[dict[str, Any]], items: dict[int, dict[str, Any]], excerpts: dict[str, dict[str, Any]], day: str) -> None:
    """부분을 날짜로 바로잡는다.
    - 이번 주 마감에 고른 공고 가운데 마감일이 오늘~6일 뒤 밖인 것은 "지금 신청할 수 있는 공고"로 옮긴다
      (12-11 실측: 12-11 보고의 이번 주 마감에 12-18 마감 공고. 지시에 기간을 적어도 모델이 하루 이틀 넘긴다).
    - 접수 예정에 고른 공고 가운데 이미 신청이 시작된 것은 "지금 신청할 수 있는 공고"로, 그 반대는 접수 예정으로 옮긴다.
      12-09 실측: 출처에는 마감일(2027-02-28)만 있고 발췌에 시작일(2026-06-25, 상시 접수)이 있는 공고를 접수 예정에 실었다."""
    try:
        soon = (date.fromisoformat(day[:10]) + timedelta(days=6)).isoformat()
    except ValueError:
        soon = ''
    week = next((section for section in sections if section['key'] == '마감'), None)
    if week and soon:
        kept, moved = [], []
        for number, reason in week['picks']:
            end = _end_of(items[number], excerpts.get(_notice_key(items[number]) or ''))
            (moved if end and end > soon else kept).append((number, reason))
        if moved:
            week['picks'] = kept
            _section(sections, '접수 중')['picks'] += moved
    talk = next((section for section in sections if section['key'] == '대화'), None)
    if talk and soon:                                    # 곧 마감(오늘~6일 뒤)되는 공고는 대화에서 찾던 공고에 묻히지 않게 이번 주 마감으로
        today = day[:10]
        kept, urgent = [], []
        for number, reason in talk['picks']:
            end = _end_of(items[number], excerpts.get(_notice_key(items[number]) or ''))
            (urgent if end and today <= end <= soon else kept).append((number, reason))
        if urgent:
            talk['picks'] = kept
            _section(sections, '마감')['picks'] += urgent
    for source, target, wrong in (('예정', '접수 중', lambda start: start <= day), ('접수 중', '예정', lambda start: start > day)):
        here = next((section for section in sections if section['key'] == source), None)
        if here is None:
            continue
        kept, moved = [], []
        for number, reason in here['picks']:
            item = items[number]
            start = _start_of(item, excerpts.get(_notice_key(item) or ''))
            (moved if start and wrong(start) else kept).append((number, reason))
        if moved:                                        # 옮길 부분이 없으면 만든다(코드 검토 12-11: 접수 예정만 있으면 시작된 공고가 남았다)
            here['picks'] = kept
            _section(sections, target)['picks'] += moved


def _row(item: dict[str, Any], number: int, excerpt: dict[str, Any] | None, cells: dict[str, str] | None, reason: str | None) -> str:
    cells = cells or {}
    facts = {label: text for label, text in item.get('facts') or [] if isinstance(label, str)}
    place = cells.get('지역') or str((excerpt or {}).get('region') or facts.get('지역') or '')
    place = '전국' if not place or '지정 없음' in place else place
    due = str((excerpt or {}).get('application_end') or tables.source_window(item)[1] or '상시')
    title = ' '.join(str(item.get('title') or '').replace('|', '/').split())
    row = [f'{title} [{number}]', place, due, cells.get('사업 내용') or UNKNOWN, UNKNOWN, cells.get('준비할 것') or UNKNOWN,
           cells.get('내 조건') or UNKNOWN_VERDICT]
    if reason is not None:
        row.append(' '.join(reason.replace('|', '/').split()) or '-')
    return '| ' + ' | '.join(row) + ' |'


def summary(text: str) -> str:
    """요점 줄: 부분마다 실은 공고 수(표의 줄 + 그 밖에 N건)."""
    counts = tasks.tally(text)
    parts = [f'{title} {counts[key]}건' for key, title in tasks.SECTIONS if counts.get(key)]
    return ' · '.join(parts) if parts else '오늘 실을 공고 없음'


async def build(answer: str, sources: list[dict[str, Any]], local: Any, day: str, llm: Any,
                topics: list[str] | None = None) -> tuple[str, dict[str, dict[str, Any]], dict[str, dict[str, str]]]:
    """고른 글 → 데일리 보고(요점 줄 + 부분마다 공고 표). (보고, 공고 → 발췌, 공고 → 금액)을 돌려준다(daily_report.fix_report 가 이어서 검사한다).
    local.chores 가 False 면(맡아 둔 다른 일도, 준비 중인 것도 없다) 공고가 아닌 부분(챙길 일)은 싣지 않는다
    (12-09 실측: 챙길 것이 없는데 뺀 공고에 대한 설명을 챙길 일에 적었다)."""
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    prefetch = getattr(local, 'prefetch', None)
    if not isinstance(prefetch, Prefetch):
        company = getattr(local, 'profile', None)
        prefetch = Prefetch(llm, getattr(local, 'hub', None), company if callable(company) else (lambda: None), topics or [], day)
    sections = parse(answer)
    order = [key for key, _ in tasks.SECTIONS]       # 모델이 옛 차례로 써도 정한 차례(새 공고가 맨 위)로, 챙길 일 등은 뒤에
    sections.sort(key=lambda section: order.index(section['key']) if section['key'] in order else len(order))
    for section in sections:                             # 먼저 출처에 없는 번호만 버린다(중복 제거는 날짜 재배치 뒤)
        section['picks'] = [(number, reason) for number, reason in section['picks'] if items.get(number) is not None]
    if prefetch.fetching:                                # 에이전트가 읽은 공고의 발췌(신청 시작일이 든다)를 먼저 받아 둔다
        await asyncio.gather(*prefetch.fetching, return_exceptions=True)
    unread = [key for section in sections if section['key'] in ('마감', '대화', '접수 중', '예정') for number, _ in section['picks']
              if (key := _notice_key(items[number])) and key not in prefetch.excerpts]
    if unread:                                           # 읽지 않고 고른 공고도 발췌만 받는다(칸 쓰기는 need 가 보이는 공고만)
        prefetch.excerpts.update(await daily_money.notice_excerpts(prefetch.hub, unread))
    _resection(sections, items, prefetch.excerpts, day)
    used: set[str] = set()
    for section in sections:                             # 한 공고는 한 부분에만(먼저 나온 곳)
        kept = []
        for number, reason in section['picks']:
            name = _notice_key(items[number]) or f'n{number}'
            if name in used:
                continue
            used.add(name)
            kept.append((number, reason))
        section['picks'] = kept
    company = prefetch.company() if callable(prefetch.company) else None
    if company and any(company.get(key) not in ('', None, []) for key in interests.FACTS):
        rest_unread = list(dict.fromkeys(
            key for section in sections for number, _ in section['picks'][ROWS_PER_SECTION:]
            if (key := _notice_key(items[number])) and key not in prefetch.excerpts))
        if rest_unread:
            prefetch.excerpts.update(await daily_money.notice_excerpts(prefetch.hub, rest_unread))
    shown = [number for section in sections for number, _ in section['picks'][:ROWS_PER_SECTION]]
    keys = [key for key in (_notice_key(items[number]) for number in shown) if key]
    extra = {f'n{number}': _from_source(items[number]) for number in shown if not _notice_key(items[number])}
    cells, money = await prefetch.need(keys, extra)
    out: list[str] = []
    for section in sections:
        out += ['', f'**{section["title"]}**', '']
        if not section['key']:                           # 챙길 일 등: 모델이 쓴 글 그대로
            if getattr(local, 'chores', None) is False:
                out[-3:] = []
                continue
            out += section['text'] or ['없음']
            continue
        if not section['picks']:
            out.append('없음')
            continue
        talk = section['key'] == '대화'
        header = tasks.NOTICE_HEADER + (' 찾던 이유 |' if talk else '')
        out += [header, '|' + '---|' * (len(tasks.NOTICE_COLUMNS) + (1 if talk else 0))]
        for number, reason in section['picks'][:ROWS_PER_SECTION]:
            item = items[number]
            key = _notice_key(item)
            out.append(_row(item, number, prefetch.excerpts.get(key), cells.get(key or f'n{number}'), reason if talk else None))
        rest = [number for number, _ in section['picks'][ROWS_PER_SECTION:]]
        if rest:
            out.append(f'그 밖에 {len(rest)}건: ' + ' '.join(f'[{number}]' for number in rest))
    body = '\n'.join(out).strip()
    return f'{summary(body)}\n\n{body}', dict(prefetch.excerpts), money


__all__ = ['ROWS_PER_SECTION', 'Prefetch', 'build', 'is_selection', 'parse', 'summary', 'write_cells']
