"""답의 마크다운 표와 보고 부분을 읽는 공통 도구: 표 줄인지, 칸 나누기, 공고 표의 칸 자리, 마감일·판정·출처 번호, 보고 부분 이름·접수 기간.

데일리 보고(tasks·rows·daily_iris·daily_report), 답 검사(agent·agent_checks), 메일(mailer), 내 정보 판정(judgements)이 함께 쓴다.
다른 모듈을 읽지 않는다. 여기 있던 것이 여러 모듈에 흩어져 있을 때는 모듈끼리 서로를 읽어야 했다.
"""
from __future__ import annotations

from datetime import date, timedelta
import re
from typing import Any

ROW = re.compile(r'^\s*\|.*\|\s*$')                                                         # 표의 한 줄
RULE = re.compile(r'^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$')                    # 머리글 아래의 가름줄(| --- | --- |)
CITE = re.compile(r'\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]')                                    # 출처 번호 [3], [3, 5]
BOLD = re.compile(r'\*\*(.+?)\*\*')
BREAK = re.compile(r'<br\s*/?>', re.I)                  # 모델이 표 칸 안에서 줄을 바꾸려고 적는 태그
REST_LINE = re.compile(r'^\s*(?:[-*]\s*)?(?:\*\*)?\(?\s*그\s*밖에\s*(\d+)\s*건')
_FULL_DATE = re.compile(r'(20\d{2})\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})')
_SHORT_DATE = re.compile(r'(?<![\d-])(\d{1,2})\s*(?:월\s*|[-./])\s*(\d{1,2})(?!\d)')
_DAY_TEXT = re.compile(r'(20\d{2})[-.](\d{1,2})[-.](\d{1,2})')
_VERDICT = re.compile(r'^[\s*_]*(가능|확인\s*필요|불가)(?![가-힣])[\s*_]*(?:[—–:\-]+)?\s*(.*)$', re.S)


def cells(row: str) -> list[str]:
    """표의 한 줄을 칸으로 나눈다."""
    return [cell.strip() for cell in row.strip().strip('|').split('|')]


def cited_in_order(text: str) -> list[int]:
    """글에 적힌 출처 번호, 나온 차례대로(겹치면 겹친 대로). 차례가 필요 없으면 sources.cited_numbers(집합)."""
    return [int(part) for group in CITE.findall(text or '') for part in group.split(',')]


def notice_columns(header: list[str]) -> dict[str, Any] | None:
    """공고 표(머리글에 공고명과 마감이 있다)면 칸의 자리, 아니면 None. prepare: 준비할 것(제출 서류·사전 요건, 없던 옛 보고는 None).
    money: 지원 금액(9라운드부터. "지원 내용"처럼 금액이라 하지 않은 옛 칸은 summary 로 읽는다).
    extra: 어느 자리에도 들지 않은 칸들."""
    names = [re.sub(r'[\s*_]', '', str(cell)) for cell in header]
    title = next((at for at, name in enumerate(names) if '공고' in name or '사업명' in name), None)
    due = next((at for at, name in enumerate(names) if '마감' in name and at != title), None)
    if title is None or due is None:
        return None
    used = {title, due}

    def find(pattern: str) -> int | None:
        at = next((at for at, name in enumerate(names) if at not in used and re.search(pattern, name)), None)
        if at is not None:
            used.add(at)
        return at
    columns = {'title': title, 'due': due, 'verdict': find(r'내(?:조건|정보)'), 'region': find(r'지역'), 'money': find(r'금액|규모'),
               'summary': find(r'요약|내용|지원'), 'prepare': find(r'준비|서류')}
    return {**columns, 'extra': [at for at in range(len(names)) if at not in used]}


def due_date(text: str, today: date) -> date | None:
    """칸에 적힌 마감일. 날짜가 여럿이면(접수 기간) 가장 늦은 것. 연도가 없으면 오늘에 가까운 쪽 해로 본다. 못 읽으면 None."""
    text = CITE.sub(' ', BOLD.sub(r'\1', str(text or '')))
    days = []
    for year, month, day in _FULL_DATE.findall(text):
        try:
            days.append(date(int(year), int(month), int(day)))
        except ValueError:
            pass
    if not days and not re.search(r'20\d{2}', text):
        for month, day in _SHORT_DATE.findall(text):
            try:
                found = date(today.year, int(month), int(day))
            except ValueError:
                continue
            if found < today - timedelta(days=180):          # 12월에 적은 "1월 5일"은 다음 해
                found = date(today.year + 1, found.month, found.day)
            days.append(found)
    return max(days) if days else None


def verdict(text: str) -> tuple[str, str]:
    """내 조건 칸을 (판정, 이유)로. 판정은 가능 · 확인 필요 · 불가 가운데 하나, 그 밖의 글이면 ('', 글)."""
    found = _VERDICT.match(BREAK.sub(' ', str(text or '')))
    if not found:
        return '', str(text or '').strip()
    return re.sub(r'\s+', ' ', found[1]), found[2].strip().strip('*_').strip()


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


def day_of(value: Any) -> str:
    """글에서 YYYY-MM-DD 날짜를 꺼낸다(없으면 빈 글)."""
    found = _DAY_TEXT.search(str(value or ''))
    return f'{found[1]}-{int(found[2]):02d}-{int(found[3]):02d}' if found else ''


def source_window(item: dict[str, Any] | None) -> tuple[str, str]:
    """출처가 알려 주는 (신청 시작일, 마감일). 출처 카드의 "접수"는 "시작 ~ 마감"이라 둘 다 적혀 있을 때만 읽는다."""
    facts = {label: text for label, text in (item or {}).get('facts') or [] if isinstance(label, str)}
    start, _, end = str(facts.get('접수') or '').partition('~')
    return (day_of(start), day_of(end)) if end else ('', '')


def source_fact(item: dict[str, Any] | None, label: str) -> str:
    """출처 카드의 facts 가운데 이름표가 label 인 값(없으면 빈 글)."""
    return next((str(text) for name, text in (item or {}).get('facts') or [] if name == label), '')
