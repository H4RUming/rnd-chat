"""검색 조건: 사용자가 입력창 아래에서 고르는 지역·분야·기간.

질문에 일일이 적지 않아도 되게 계정에 저장해 두고, 지원사업 공고를 찾는 질문마다 모델에 함께 알려 준다. 무엇이 적용됐는지
실행 전에 화면에서 보이고, 답에도 적는다. 아무것도 고르지 않았으면 모델에 아무 말도 덧붙이지 않는다(전과 똑같이 동작한다).

- region: 고른 시도 목록, nationwide: 지역 제한이 없는 전국 공고도 함께 찾을지.
- fields: 관심 분야 태그(내 정보의 tags) 가운데 이번에 좁혀 찾을 것. 태그마다 정해 둔 검색어(interests.query_words)로 찾는다.
- status: 접수 상태 목록. open(접수 중) · soon(접수 예정: 접수 시작일이 오늘 뒤) · closed(마감) 가운데 하나 이상, 처음에는 접수 중·접수 예정.
  마감이 들면 공고 이력 도구로, 아니면 지금 게시 중인 공고 도구로 찾는다.
- period: 공고 등록일 기간. all(전체, 기본) | 1m · 3m · 1y(최근 1개월·3개월·1년) | year(올해) | custom(from~to).
  예전에는 기간 하나에 접수 중(open)이 들어 있었다: open 은 상태 접수 중·예정 + 기간 전체로, 다른 기간은 상태 셋 모두 + 그 기간으로 옮겨 읽는다.
신청 주체는 내 정보의 기업 형태(company.applicant)로 옮겼다(예전에 저장된 applicant 는 interests.company_of 가 옮겨 읽는다).
"""
from __future__ import annotations

from datetime import date
import re
from typing import Any

from . import interests
from .interests import APPLICANTS, REGIONS

STATUSES = (('open', '접수 중'), ('soon', '접수 예정'), ('closed', '마감'))
STATUS_NAMES = dict(STATUSES)
DEFAULT_STATUS = ['open', 'soon']
PERIODS = (('all', '전체'), ('1m', '최근 1개월'), ('3m', '최근 3개월'), ('1y', '최근 1년'), ('year', '올해'), ('custom', '직접 지정'))
PERIOD_NAMES = dict(PERIODS)
CHOICES = {'regions': list(REGIONS), 'statuses': [{'kind': kind, 'name': name} for kind, name in STATUSES],
           'periods': [{'kind': kind, 'name': name} for kind, name in PERIODS]}
ALL = {'kind': 'all', 'from': '', 'to': ''}
_MONTHS = {'1m': 1, '3m': 3, '1y': 12}


def _regions(value: Any) -> list[str]:
    """고른 시도 목록(REGIONS 순서, 겹치지 않게). 예전에 저장된 한 지역(글)도 받는다."""
    wanted = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    return [name for name in REGIONS if name in wanted]


def _day(value: Any) -> str:
    text = str(value or '').strip()[:10] if isinstance(value, str) else ''
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
        return ''
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return ''


def _period(value: Any, closed: Any = None) -> dict[str, str]:
    """기간. 예전 모양(closed: true = 마감 포함)은 최근 1년으로, 예전 기간의 접수 중(open)은 전체로 옮긴다."""
    if isinstance(value, dict) and value.get('kind') in PERIOD_NAMES:
        kind = value['kind']
        if kind != 'custom':
            return {'kind': kind, 'from': '', 'to': ''}
        start, end = _day(value.get('from')), _day(value.get('to'))
        if start and end and start > end:
            start, end = end, start
        return {'kind': 'custom', 'from': start, 'to': end} if start or end else dict(ALL)
    return {'kind': '1y', 'from': '', 'to': ''} if closed is True else dict(ALL)


def _status(raw: dict[str, Any]) -> list[str]:
    """접수 상태(STATUSES 순서). 하나도 없으면 처음 값(접수 중·예정). status 가 없는 예전 모양은 기간에서 옮긴다:
    접수 중(open)이었으면 처음 값, 다른 기간이나 closed: true(마감 포함)였으면 셋 모두."""
    value = raw.get('status')
    if isinstance(value, list):
        picked = [kind for kind, _ in STATUSES if kind in value]
        return picked or list(DEFAULT_STATUS)
    period = raw.get('period')
    old = period.get('kind') if isinstance(period, dict) else None
    if raw.get('closed') is True or old in ('1m', '3m', '1y', 'year', 'custom'):
        return [kind for kind, _ in STATUSES]
    return list(DEFAULT_STATUS)


def clean(raw: Any, tags: list[str] | None = None) -> dict[str, Any]:
    """받은 값을 고를 수 있는 것으로만 남긴다. tags 를 주면 분야는 그 태그 가운데 것만 남긴다(태그에서 빠진 분야는 조건에서도 빠진다).

    nationwide 는 지역 제한이 없는 전국 대상 공고도 함께 찾을지다. 처음부터 켜져 있고(어느 지역 기업이든 전국 공고에는 신청할 수
    있다), 지역을 고른 뒤에만 끌 수 있다: 지역도 없고 전국도 아니면 찾을 것이 없다(지역을 고르지 않으면 지역을 가리지 않는다).
    """
    raw = raw if isinstance(raw, dict) else {}
    region = _regions(raw.get('region'))
    fields = interests.clean_tags(raw.get('fields'))
    if tags is not None:
        known = {interests.same(tag): tag for tag in tags}
        fields = [known[interests.same(field)] for field in fields if interests.same(field) in known]
    return {'region': region, 'nationwide': raw.get('nationwide') is not False or not region, 'fields': fields,
            'status': _status(raw), 'period': _period(raw.get('period'), raw.get('closed'))}


def _months_back(today: date, months: int) -> date:
    month = today.month - months
    year = today.year + (month - 1) // 12
    month = (month - 1) % 12 + 1
    for day in (today.day, 30, 29, 28):                  # 그달에 없는 날(31일 등)이면 그달의 마지막 날
        try:
            return date(year, month, day)
        except ValueError:
            continue
    return date(year, month, 28)


def period_range(period: dict[str, str], today: date | None = None) -> tuple[str, str]:
    """등록일 범위(posted_from, posted_to). 전체면 ('', '')."""
    today = today or date.today()
    kind = period.get('kind')
    if kind in _MONTHS:
        return _months_back(today, _MONTHS[kind]).isoformat(), today.isoformat()
    if kind == 'year':
        return f'{today.year}-01-01', today.isoformat()
    if kind == 'custom':
        return period.get('from') or '', period.get('to') or ''
    return '', ''


def _josa(word: str, closed: str, open_: str) -> str:
    """앞 글자에 받침이 있으면 closed(과·을), 없으면 open_(와·를)."""
    last = ord(word[-1]) - 0xAC00 if word else -1
    return closed if 0 <= last < 11172 and last % 28 else open_


def where(conditions: dict[str, Any]) -> str:
    """지역 조건을 적는 말: 전국 | 강원·충북 · 전국 포함 | 강원·충북."""
    if not conditions['region']:
        return '전국'
    return '·'.join(conditions['region']) + (' · 전국 포함' if conditions['nationwide'] else '')


def period_label(period: dict[str, str]) -> str:
    """기간 이름. 전체(기본)면 빈 글."""
    if period.get('kind') == 'custom':
        start, end = period.get('from') or '', period.get('to') or ''
        return f'{start}~{end}' if start and end else f'{start}부터' if start else f'{end}까지'
    kind = period.get('kind') or 'all'
    return '' if kind in ('all', 'open') else PERIOD_NAMES.get(kind, '')


def status_label(status: list[str]) -> str:
    """접수 중·예정 | 접수 예정·마감 | 마감 …(접수 중 다음의 접수 예정은 "예정"으로 줄인다)."""
    names = [STATUS_NAMES[kind] for kind in status if kind in STATUS_NAMES]
    return '·'.join(name.replace('접수 ', '') if at and names[0] == '접수 중' and name == '접수 예정' else name for at, name in enumerate(names))


def when_label(conditions: dict[str, Any]) -> str:
    """상태와 기간을 함께: 접수 중·예정 | 접수 중·예정·마감 · 최근 3개월."""
    return ' · '.join(part for part in (status_label(conditions['status']), period_label(conditions['period'])) if part)


def fields_label(fields: list[str]) -> str:
    return '·'.join(fields) if len(fields) <= 2 else f'{fields[0]} 외 {len(fields) - 1}'


def label(conditions: dict[str, Any]) -> str:
    """화면과 답에 적는 한 줄. 예: 강원 · 전국 포함 · 인공지능 · 접수 중·예정·마감 · 최근 3개월"""
    return ' · '.join(part for part in (where(conditions), fields_label(conditions['fields']), when_label(conditions)) if part)


def search_region(conditions: dict[str, Any]) -> str:
    """공고 검색의 region 에 넣을 값. 예: 강원,충북,전국 | 강원 | 전국"""
    return ','.join(conditions['region'] + (['전국'] if conditions['nationwide'] else [])) or '전국'


def _region_line(conditions: dict[str, Any]) -> str:
    regions, names, many = conditions['region'], '·'.join(conditions['region']), len(conditions['region']) > 1
    if regions and conditions['nationwide']:
        both = names + _josa(names, '과', '와') + ' 전국'
        return (f'- 지역: {both}. {names} 소재 기업이 신청할 수 있는 공고를 찾습니다: 공고 검색의 region 에 '
                f'"{search_region(conditions)}"을 넣어 {"고른 지역 각각의" if many else names} 공고와 지역 제한이 없는 전국 대상 공고를 함께 찾습니다. '
                f'표에 "지역" 칸을 두어 어느 지역 공고인지(지역 제한이 없으면 전국) 구분하고 {"고른 지역" if many else names} 공고를 먼저 싣습니다. '
                f'첫 문장에는 {"고른 지역 각각과 전국이" if many else both + "이 각각"} 몇 건인지 밝힙니다.')
    if regions:
        hint = search_region(conditions)
        return (f'- 지역: {names}만. 공고 검색의 region 에 "{hint}"{_josa(hint, "을", "를")} 넣습니다(고른 지역 공고만, 전국 대상 공고는 빼고).'
                + (' 표에 "지역" 칸을 두어 어느 지역 공고인지 구분하고, 첫 문장에는 고른 지역 각각이 몇 건인지 밝힙니다.' if many else ''))
    return '- 지역: 전국(지역을 가리지 않고 찾습니다).'


def _fields_line(fields: list[str]) -> str:
    words = '\n'.join(f'  · {field}: "{interests.query_words(field)}"' for field in fields)
    return (f'- 분야: {"·".join(fields)}. 이 분야의 공고만 찾습니다. 분야마다 따로 검색하고, 검색어(search_notices 는 query, search_history 는 query_text)에는 '
            f'아래 말을 그대로 넣습니다.\n{words}\n'
            '  질문에 따로 찾는 주제가 있으면 그 주제를 검색어에 넣고 분야의 말을 and_text 에 넣습니다. 분야와 직접 관계없는 공고는 싣지 않습니다.')


def _when_line(status: list[str], period: dict[str, str], today: date) -> str:
    """상태·기간을 모델에 알리는 줄. 마감이 들면 공고 이력(search_history), 아니면 지금 게시 중인 공고(search_notices)로 찾는다.
    접수 예정은 게시 중인 공고 가운데 접수 시작일(application_start)이 오늘 뒤인 것이다(도구에 그 조건이 없어 결과를 보고 가린다)."""
    start, end = period_range(period, today)
    yesterday = date.fromordinal(today.toordinal() - 1).isoformat()
    names = '·'.join(STATUS_NAMES[kind] for kind in status)
    if 'closed' not in status:
        args = [('posted_from', start), ('posted_to', end)]
    else:
        args = [('posted_from', start), ('posted_to', end)] + ([('deadline_to', yesterday)] if status == ['closed'] else [])
    given = ', '.join(f'{name}="{value}"' for name, value in args if value)
    tool = 'search_notices' if 'closed' not in status else 'search_history'
    how = f'{tool} 에 {given} 로 넣어 찾습니다' if given else f'{tool} 로 찾습니다'
    if 'closed' not in status:
        said = [f'- 상태: {names}. 지금 게시 중인 공고 {how}.', '마감된 공고는 싣지 않습니다.']
    else:
        said = [f'- 상태: {names}. 마감된 공고{"만" if status == ["closed"] else "까지"} 찾으므로 공고 이력 {how}(search_notices 는 쓰지 않습니다).']
    future = '접수 시작일(application_start)이 오늘 뒤인 접수 예정 공고'
    if status == ['soon']:
        said.append(f'{future}만 싣습니다(이미 접수 중인 공고는 빼기).')
    elif 'soon' not in status and status != ['closed']:
        said.append(f'{future}는 싣지 않습니다.')
    elif 'soon' in status and 'open' not in status:
        said.append('이미 접수 중인 공고(접수 시작일이 오늘이나 그 전이고 마감 전)는 싣지 않습니다.')
    if len(status) > 1:
        said.append(f'표에 "상태"({" / ".join(STATUS_NAMES[kind] for kind in status)}, 접수 시작일·마감일을 오늘과 견줘 정함) 칸을 둡니다.')
    line = ' '.join(said)
    if start or end:
        span = f'{start or "처음"}~{end or "오늘"}'
        name = period_label(period)
        line += f'\n- 기간: {name + "(" + span + ")" if period["kind"] != "custom" else span} 사이에 등록된 공고(등록일 기준).'
    if status != DEFAULT_STATUS or start or end:
        line += ' 첫 문장에 상태·기간을 밝힙니다.'
    return line


def note(raw: Any, tags: list[str] | None = None, today: date | None = None, daily: bool = False) -> str:
    """모델에 알려 주는 글. 고른 것이 없으면 빈 글. daily: 데일리 보고(기간과 분야는 데일리 보고가 따로 정하므로 지역만 알린다)."""
    conditions = clean(raw, tags)
    today = today or date.today()
    fields = [] if daily else conditions['fields']
    status, period = (list(DEFAULT_STATUS), dict(ALL)) if daily else (conditions['status'], conditions['period'])
    if not (conditions['region'] or fields or status != DEFAULT_STATUS or period['kind'] != 'all'):
        return ''
    lines = [_region_line(conditions)]
    if fields:
        lines.append(_fields_line(fields))
    if not daily:
        lines.append(_when_line(status, period, today))
    shown = label({**conditions, 'fields': fields, 'status': status, 'period': period}) if not daily else where(conditions)
    return ('\n\n사용자가 화면에서 고른 검색 조건입니다. 지원사업 공고를 찾는 질문에 적용합니다. 질문에 다른 지역·분야·기간이 적혀 있으면 질문이 우선이고, '
            '국가R&D 과제·성과를 묻는 질문과 건수·추이만 묻는 질문에는 적용하지 않습니다.\n' + '\n'.join(lines)
            + ('' if daily else f'\n조건을 적용했으면 답의 첫 문장 끝에 "(조건: {shown})"를 적습니다.'))


_WEEKDAYS = '월화수목금토일'
_DATED_WEEKDAY = re.compile(r'(?:(?P<y>20\d\d)\s*[-./년]\s*)?(?P<m>\d{1,2})\s*(?:[-./]|월\s*)\s*(?P<d>\d{1,2})(?!\d)\s*(?:일)?\s*'
                            r'(?P<open>\()?\s*(?P<w>[월화수목금토일])(?P<suffix>요일)?\s*(?(open)\))')


def fix_weekdays(text: str, today: date) -> str:
    """"12-13(토)", "12월 13일 토요일" 같은 날짜 옆 요일을 달력대로 고친다(모델이 요일을 틀리게 적는다. 실측: 일요일인 12-13 을 "토"로).
    해가 적혀 있지 않으면 오늘에서 반년 안쪽의 해로 본다. 없는 날짜는 건드리지 않는다."""
    def repair(found: re.Match) -> str:
        if not found['open'] and not found['suffix']:
            return found[0]                              # "12-13 토" 처럼 괄호도 '요일'도 없으면 요일인지 알 수 없다
        month, day = int(found['m']), int(found['d'])
        years = [int(found['y'])] if found['y'] else [today.year - 1, today.year, today.year + 1]
        dates = []
        for year in years:
            try:
                dates.append(date(year, month, day))
            except ValueError:
                pass
        if not dates:
            return found[0]
        when = min(dates, key=lambda value: abs((value - today).days))
        if not found['y'] and abs((when - today).days) > 60 and any(_WEEKDAYS[value.weekday()] == found['w'] for value in dates):
            # 해가 없고 오늘과 먼 날짜(지난 3월 공고의 "3.2(월)")는 적힌 요일이 맞는 해가 있으면 그 해로 본다(코드 검토 12-09).
            # 가까운 날짜("12-13(토)", 실제로는 일요일)는 그대로 고친다
            return found[0]
        right = _WEEKDAYS[when.weekday()]
        start, end = found.span('w')
        return found[0][:start - found.start()] + right + found[0][end - found.start():]
    return _DATED_WEEKDAY.sub(repair, text or '')


_DATE = re.compile(r'(?:(?P<y>20\d\d)\s*[-./년]\s*)?(?P<m>\d{1,2})\s*(?:[-./]|월\s*)\s*(?P<d>\d{1,2})(?!\d)')
_STARTS = re.compile(r'\s*일?\s*(?:\([월화수목금토일]\)\s*)?(?:[~∼〜\-–]|부터|시작|개시)')
_ARRIVED = re.compile(r'(시작(?:일)?\s*(?:이|은|가)?\s*)(?:도래한|도래된|이미\s*지난|지난)')
_SENTENCE = re.compile(r'[^.\n]+(?:\.(?!\d)|\n|$)')


def _near(found: re.Match, today: date) -> date | None:
    month, day = int(found['m']), int(found['d'])
    dates = []
    for year in ([int(found['y'])] if found['y'] else [today.year - 1, today.year, today.year + 1]):
        try:
            dates.append(date(year, month, day))
        except ValueError:
            pass
    return min(dates, key=lambda value: abs((value - today).days)) if dates else None


def fix_start_words(text: str, today: date) -> str:
    """접수 시작 전인 공고를 "시작일이 도래한"처럼 이미 시작된 듯 쓴 말을 고친다(실측 12-09: "접수 시작일이 도래한 공고는 …(접수 12월 17일~)").
    그 문장에 적힌 첫 날짜가 오늘 뒤일 때만 "시작을 앞둔"으로 바꾼다. 날짜가 없거나 지났으면 그대로 둔다."""
    def repair(sentence: re.Match) -> str:
        part = sentence[0]
        claim = _ARRIVED.search(part)
        if not claim:
            return part
        found = next(_DATE.finditer(part, claim.end()), None)
        first = _near(found, today) if found else None
        # 그 날짜가 시작일일 때만(뒤에 "~"·"부터"·"시작"). "12월 31일까지 신청", "12월 20일 마감"처럼 마감일이면 두다(코드 검토 12-09)
        if first is None or first <= today or not _STARTS.match(part, found.end()):
            return part
        return part[:claim.start()] + '시작을 앞둔' + part[claim.end():]

    def already(found: re.Match) -> str:                 # "12월 17일 이미 시작된 뒤"인데 12월 17일이 오늘 뒤(실측 12-09)
        when = _near(found, today)
        if when is None or when <= today:
            return found[0]
        return found['when'] + found['gap'] + _ALREADY_FIX[re.sub(r'\s+', '', found['verb'])]
    return _ALREADY.sub(already, _SENTENCE.sub(repair, text or ''))


_ALREADY_FIX = {'시작된뒤': '시작해', '시작된후': '시작해', '시작되어': '시작해', '시작돼': '시작해', '시작된': '시작하는', '시작한': '시작하는',
                '시작했고': '시작하고', '시작했으며': '시작하며', '열린': '열리는', '열렸고': '열리고'}
_ALREADY = re.compile(r'(?P<when>' + _DATE.pattern + r'\s*일?)(?P<gap>\s*(?:에|부터)?\s*)이미\s*'
                      r'(?P<verb>시작된\s*뒤|시작된\s*후|시작되어|시작돼|시작했고|시작했으며|시작된|시작한|열렸고|열린)')


__all__ = ['REGIONS', 'APPLICANTS', 'STATUSES', 'DEFAULT_STATUS', 'PERIODS', 'CHOICES', 'clean', 'fix_start_words', 'fix_weekdays', 'period_range', 'where', 'label', 'period_label',
           'status_label', 'when_label', 'fields_label', 'search_region', 'note']
