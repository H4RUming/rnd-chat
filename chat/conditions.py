"""검색 조건: 사용자가 입력창 아래에서 고르는 지역·분야·기간.

질문에 일일이 적지 않아도 되게 계정에 저장해 두고, 지원사업 공고를 찾는 질문마다 모델에 함께 알려 준다. 무엇이 적용됐는지
실행 전에 화면에서 보이고, 답에도 적는다. 아무것도 고르지 않았으면 모델에 아무 말도 덧붙이지 않는다(전과 똑같이 동작한다).

- region: 고른 시도 목록, nationwide: 지역 제한이 없는 전국 공고도 함께 찾을지.
- fields: 관심 분야 태그(내 정보의 tags) 가운데 이번에 좁혀 찾을 것. 태그마다 정해 둔 검색어(interests.query_words)로 찾는다.
- period: 기간. open(접수 중, 기본) | 1m · 3m · 1y(최근 1개월·3개월·1년) | year(올해) | custom(from~to). open 말고는 공고 등록일로
  가리고 마감된 공고까지 포함한다(공고 이력 도구의 posted_from·posted_to).
신청 주체는 내 정보의 기업 형태(company.applicant)로 옮겼다(예전에 저장된 applicant 는 interests.company_of 가 옮겨 읽는다).
"""
from __future__ import annotations

from datetime import date
import re
from typing import Any

from . import interests
from .interests import APPLICANTS, REGIONS

PERIODS = (('open', '접수 중'), ('1m', '최근 1개월'), ('3m', '최근 3개월'), ('1y', '최근 1년'), ('year', '올해'), ('custom', '직접 지정'))
PERIOD_NAMES = dict(PERIODS)
CHOICES = {'regions': list(REGIONS), 'periods': [{'kind': kind, 'name': name} for kind, name in PERIODS]}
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
    """기간. 예전 모양(closed: true = 마감 포함)은 최근 1년으로 옮긴다."""
    if isinstance(value, dict) and value.get('kind') in PERIOD_NAMES:
        kind = value['kind']
        if kind != 'custom':
            return {'kind': kind, 'from': '', 'to': ''}
        start, end = _day(value.get('from')), _day(value.get('to'))
        if start and end and start > end:
            start, end = end, start
        return {'kind': 'custom', 'from': start, 'to': end} if start or end else {'kind': 'open', 'from': '', 'to': ''}
    return {'kind': '1y' if closed is True else 'open', 'from': '', 'to': ''}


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
            'period': _period(raw.get('period'), raw.get('closed'))}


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
    """등록일 범위(posted_from, posted_to). 접수 중이면 ('', '')."""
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
    if period.get('kind') == 'custom':
        start, end = period.get('from') or '', period.get('to') or ''
        return f'{start}~{end}' if start and end else f'{start}부터' if start else f'{end}까지'
    return PERIOD_NAMES.get(period.get('kind') or 'open', '접수 중')


def fields_label(fields: list[str]) -> str:
    return '·'.join(fields) if len(fields) <= 2 else f'{fields[0]} 외 {len(fields) - 1}'


def label(conditions: dict[str, Any]) -> str:
    """화면과 답에 적는 한 줄. 예: 강원 · 전국 포함 · 인공지능 · 최근 3개월"""
    return ' · '.join(part for part in (where(conditions), fields_label(conditions['fields']), period_label(conditions['period'])) if part)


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


def _period_line(period: dict[str, str], today: date) -> str:
    if period['kind'] == 'open':
        return '- 기간: 지금 접수 중인 공고만 찾습니다(search_notices). 마감된 공고는 싣지 않습니다.'
    start, end = period_range(period, today)
    span = f'{start or "처음"}~{end or "오늘"}'
    args = ', '.join(f'{name}="{value}"' for name, value in (('posted_from', start), ('posted_to', end)) if value)
    name = period_label(period)
    head = f'{name}({span})' if period['kind'] != 'custom' else span
    return (f'- 기간: {head} 사이에 등록된 공고(등록일 기준, 마감된 공고 포함). 공고 이력 search_history 에 {args} 로 넣어 찾습니다'
            '(접수 중인 공고도 함께 나오므로 search_notices 는 쓰지 않습니다). 표에 "상태"(접수 중 / 마감) 칸을 두고, 첫 문장에 기간을 밝힙니다.')


def note(raw: Any, tags: list[str] | None = None, today: date | None = None, daily: bool = False) -> str:
    """모델에 알려 주는 글. 고른 것이 없으면 빈 글. daily: 데일리 보고(기간과 분야는 데일리 보고가 따로 정하므로 지역만 알린다)."""
    conditions = clean(raw, tags)
    today = today or date.today()
    fields, period = ([], {'kind': 'open', 'from': '', 'to': ''}) if daily else (conditions['fields'], conditions['period'])
    if not (conditions['region'] or fields or period['kind'] != 'open'):
        return ''
    lines = [_region_line(conditions)]
    if fields:
        lines.append(_fields_line(fields))
    if not daily:
        lines.append(_period_line(period, today))
    shown = label({**conditions, 'fields': fields, 'period': period}) if not daily else where(conditions)
    return ('\n\n사용자가 화면에서 고른 검색 조건입니다. 지원사업 공고를 찾는 질문에 적용합니다. 질문에 다른 지역·분야·기간이 적혀 있으면 질문이 우선이고, '
            '국가R&D 과제·성과를 묻는 질문과 건수·추이만 묻는 질문에는 적용하지 않습니다.\n' + '\n'.join(lines)
            + ('' if daily else f'\n조건을 적용했으면 답의 첫 문장 끝에 "(조건: {shown})"를 적습니다.'))


__all__ = ['REGIONS', 'APPLICANTS', 'PERIODS', 'CHOICES', 'clean', 'period_range', 'where', 'label', 'period_label', 'fields_label', 'search_region', 'note']
