"""데일리 보고에 붙이는 IRIS 공모예고·인터넷 공시 부분.

모델이 아니라 코드가 자료 서버의 칸 그대로 써서 보고의 정해진 자리에 끼워 넣는다.
다른 내부 모듈은 tables 만 읽는다.
"""
from __future__ import annotations

from datetime import date, timedelta
import json
import re
from typing import Any

from . import tables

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
        start = since or (date.fromisoformat(tables.day_of(day)) - timedelta(days=UPCOMING_FIRST_DAYS)).isoformat()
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
        start = since or (date.fromisoformat(tables.day_of(day)) - timedelta(days=UPCOMING_FIRST_DAYS)).isoformat()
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
    today, skipped = tables.day_of(day), set(skip or [])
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
    start = next((index for index in heads if tables.section_key(lines[index]) == '접수 중'), None)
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

