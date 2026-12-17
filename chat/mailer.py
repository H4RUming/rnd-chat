"""메일 보내기: 맡긴 일의 결과(마크다운)를 메일 본문(HTML + 글)으로 바꿔 SMTP 로 보낸다. 모델이 쓰는 메일 도구(send_mail)도 여기 둔다.

본문에 들어가는 글은 모두 도구가 찾아온 자료에서 온 것이라 믿을 수 없다. 그래서 전부 이스케이프하고, 링크는 출처 목록에 있는
http(s) 주소로만 만든다. 메일 프로그램은 스타일 시트를 잘 버리므로 꾸밈은 태그마다 직접 적는다.
공고 표는 공고마다 카드로 바꾸고(render), 마감까지 남은 날은 모델이 아니라 코드가 보고 날짜로 셈한다.
"""
from __future__ import annotations

from datetime import date, timedelta
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
import html
import json
import re
from urllib.parse import urlsplit
import smtplib
import ssl
from typing import Any, Awaitable, Callable

from . import docs
from .settings import Mail
from .sources import renumber
from .tools import ToolResult

_CITE = re.compile(r'\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]')
_BOLD = re.compile(r'\*\*(.+?)\*\*')
_BREAK = re.compile(r'<br\s*/?>', re.I)                  # 모델이 표 칸 안에서 줄을 바꾸려고 적는 태그(글자 그대로 두지 않고 줄바꿈으로)
_INK, _SOFT, _MUTED, _LINE, _ACCENT = '#18181b', '#55555d', '#8e8e97', '#e9e9ec', '#5a3df0'
_PAGE, _CARD_LINE, _CARD_RULE, _LINK = '#f4f4f6', '#e4e4e8', '#efeff2', '#4a33d4'
_FONT = "font-family:-apple-system,BlinkMacSystemFont,'Apple SD Gothic Neo','Malgun Gothic','Noto Sans KR',sans-serif"
# 배지 색(배경, 글자): 마감까지 남은 날(코드가 셈한다)과 내 조건
_SOON, _LATER, _PAST = ('#fde8ea', '#c22a35'), ('#f1f1f4', '#55555d'), ('#efeff2', '#8e8e97')
VERDICTS = {'가능': ('#e3f3e9', '#2c7a4b'), '확인 필요': ('#fff3df', '#a86400'), '불가': ('#efeff2', '#55555d')}
WEEKDAYS = '월화수목금토일'
DAILY, TASK = 'daily', 'task'                            # render 의 kind: 데일리 보고, 그 밖에 맡긴 일(빈 글이면 대화에서 보낸 메일)
SPARSE = 3                                               # 아는 회사 정보가 이보다 적으면 데일리 보고 메일 위에 "회사 정보 고르기"를 둔다
_FULL_DATE = re.compile(r'(20\d{2})\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})')
_SHORT_DATE = re.compile(r'(?<![\d-])(\d{1,2})\s*(?:월\s*|[-./])\s*(\d{1,2})(?!\d)')
_VERDICT = re.compile(r'^[\s*_]*(가능|확인\s*필요|불가)(?![가-힣])[\s*_]*(?:[—–:\-]+)?\s*(.*)$', re.S)


def due_date(text: str, today: date) -> date | None:
    """칸에 적힌 마감일. 날짜가 여럿이면(접수 기간) 가장 늦은 것. 연도가 없으면 오늘에 가까운 쪽 해로 본다. 못 읽으면 None."""
    text = _CITE.sub(' ', _BOLD.sub(r'\1', str(text or '')))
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


def dday(end: date, today: date) -> tuple[str, tuple[str, str]]:
    """마감 배지의 (글, 색): 지났으면 "마감", 오늘이면 "오늘 마감", 사흘 안이면 붉은 "D-n", 그 뒤는 회색 "D-n"."""
    left = (end - today).days
    if left < 0:
        return '마감', _PAST
    if left == 0:
        return '오늘 마감', _SOON
    return f'D-{left}', _SOON if left <= 3 else _LATER


def verdict(text: str) -> tuple[str, str]:
    """내 조건 칸을 (판정, 이유)로. 판정은 가능 · 확인 필요 · 불가 가운데 하나, 그 밖의 글이면 ('', 글)."""
    found = _VERDICT.match(_BREAK.sub(' ', str(text or '')))
    if not found:
        return '', str(text or '').strip()
    return re.sub(r'\s+', ' ', found[1]), found[2].strip().strip('*_').strip()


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


def cited_numbers(text: str) -> list[int]:
    return [int(part) for group in _CITE.findall(text or '') for part in group.split(',')]


def sparse(company: dict[str, Any]) -> bool:
    """아는 회사 정보가 SPARSE 개보다 적은가(interests.gaps 가 비어 있다고 하지 않는, 값이 있는 항목의 수로 센다)."""
    from . import interests
    empty = set(interests.gaps(company))
    return sum(1 for key in interests.FACTS if key not in empty and company.get(key) not in ('', None, [])) < SPARSE


def _inline(text: str, links: dict[int, str], cite: bool = True) -> str:
    """한 줄 안의 글: 이스케이프하고, 굵은 글과 출처 번호만 살린다. cite=False 면 출처 번호를 지운다(카드 전체가 그 공고로 가는 링크라
    안에 링크를 또 둘 수 없다)."""
    text = _BREAK.sub('\n', str(text or ''))
    if not cite:
        text = re.sub(r'[ \t]{2,}', ' ', _CITE.sub('', text)).strip()
    safe = _BOLD.sub(r'<strong>\1</strong>', html.escape(text, quote=False))

    def mark(match: re.Match) -> str:
        marks = []
        for part in match.group(1).split(','):
            number = int(part)
            url = links.get(number)
            marks.append(f'<a href="{html.escape(url)}" style="color:{_ACCENT};text-decoration:none">{number}</a>' if url else str(number))
        return f'<sup style="color:{_SOFT};font-size:12px">[{", ".join(marks)}]</sup>'
    return (_CITE.sub(mark, safe) if cite else safe).replace('\n', '<br>')


def _plain(text: str, cite: bool = True) -> str:
    text = _BOLD.sub(r'\1', _BREAK.sub('\n', str(text or '')))
    return re.sub(r'[ \t]{2,}', ' ', text if cite else _CITE.sub('', text)).strip()


def _badge(label: str, colors: tuple[str, str], size: str = '13.5px', pad: str = '1px 8px') -> str:
    return (f'<span style="display:inline-block;padding:{pad};border-radius:10px;background:{colors[0]};color:{colors[1]};font-weight:700;'
            f'font-size:{size};line-height:1.5;white-space:nowrap">{html.escape(label)}</span>')


def prepare_items(text: str) -> list[str]:
    """준비할 것 칸 → 낱낱의 목록(" · " 로 이어 쓴다. "국세·지방세" 처럼 빈칸 없는 가운뎃점은 한 낱말로 둔다).
    모르면 보고에 "공고문 확인"이라 적히는데, 카드 전체가 공고문 링크라 따로 싣지 않는다(빈 목록)."""
    text = _CITE.sub(' ', _BREAK.sub('\n', str(text or '')))
    items = [re.sub(r'\s+', ' ', part).strip(' ,') for part in re.split(r'\s+[·•ㆍ]\s+|\n|\s*;\s*', text)]
    items = [item for item in items if _plain(item) and _plain(item).strip('*_ ')]
    if not items or re.fullmatch(r'공고문\s*확인(?:\s*필요)?', _plain(' '.join(items)).strip('*_ .')):
        return []
    return items


def money_items(text: str) -> list[str]:
    """지원 금액 칸 → 낱낱의 줄(" · " 로 이어 쓴다). "공고문 확인"이면 빈 목록(카드 전체가 공고문 링크라 따로 싣지 않는다)."""
    return prepare_items(text)


# 금액만 굵게(줄마다 "1단계 진단: 최대 5천만 원"처럼 말과 금액이 섞여 있어, 금액이 먼저 눈에 들어오게)
_AMOUNT = re.compile(r'(?:(?:최대|최고|총|월|연)\s*)?\d+(?:,\d{3})*(?:\.\d+)?\s*(?:조|억|천만|백만|만|천)?(?:\s*\d+(?:,\d{3})*\s*(?:천만|백만|만|천))*\s*원')


def _amounts(text: str) -> str:
    safe = html.escape(_plain(text, cite=False), quote=False)
    return _AMOUNT.sub(lambda found: f'<strong>{found.group(0)}</strong>', safe)


def _card(row: list[str], header: list[str], columns: dict[str, Any], links: dict[int, str], today: date,
          starts: dict[int, date] | None = None) -> tuple[str, str, int | None]:
    """공고 표의 한 줄 → (카드 HTML, 글, 링크로 쓴 출처 번호). 카드는 칸마다 그 공고로 가는 링크로 감싸 어디를 눌러도 공고가 열린다
    (메일 프로그램마다 블록 링크를 다루는 법이 달라, 블록 하나하나를 링크로 감싼다). 출처에 http(s) 주소가 없으면 링크 없이.
    starts: 출처 번호 → 신청 시작일. 시작일이 오늘 뒤면 마감 앞에 "M월 D일 접수 시작"을 적는다."""
    def cell(key: str) -> str:
        at = columns.get(key)
        return str(row[at]) if at is not None and at < len(row) else ''
    order = [*cited_numbers(cell('title')), *(number for value in row for number in cited_numbers(str(value)))]
    used = next((number for number in order if number in links), None)
    url = links.get(used, '') if used is not None else ''
    end = due_date(cell('due'), today)
    if end:
        when = f'{end.month}월 {end.day}일 마감' if end.year == today.year else f'{end.year}년 {end.month}월 {end.day}일 마감'
    else:
        written = _plain(cell('due'), cite=False)
        when = written if not written or re.search(r'마감|상시|소진|수시', written) else f'마감 {written}'
    begin = (starts or {}).get(used) if used is not None else None
    opens = (f'{begin.month}월 {begin.day}일 접수 시작' if begin.year == today.year else f'{begin.year}년 {begin.month}월 {begin.day}일 접수 시작') if begin and begin > today else ''
    meta = ' · '.join(part for part in (_plain(cell('region'), cite=False), opens, when) if part)
    badge = dday(end, today) if end else None
    label, reason = verdict(cell('verdict'))
    # 링크라는 표시: 메일 앱 대부분은 마우스를 올린 효과(hover)를 지원하지 않으므로 늘 보이게 한다 — 공고명은 링크 색, 카드 끝에 "공고문 보기 ›"
    blocks = [(_inline(cell('title'), links, cite=False), f'font-size:18px;font-weight:700;line-height:1.45;color:{_LINK if url else _INK}', 18)]
    if meta or badge:
        blocks.append((html.escape(meta) + (' ' + _badge(*badge) if badge else ''), f'font-size:15px;line-height:1.6;color:{_SOFT}', 6))
    if _plain(cell('summary'), cite=False):
        blocks.append((_inline(cell('summary'), links, cite=False), f'font-size:16px;line-height:1.6;color:{_INK}', 10))
    money = money_items(cell('money'))
    if money:
        # 단계·연차마다 한 줄. 이름표는 준비할 것과 같은 모양
        blocks.append((f'<span style="display:block;margin:0 0 3px;font-size:13px;font-weight:700;line-height:1.4;color:{_MUTED}">지원 금액</span>'
                       + '<br>'.join(_amounts(item) for item in money), f'font-size:15.5px;line-height:1.65;color:{_INK}', 12))
    extras = [(_plain(header[at], cite=False), row[at]) for at in columns['extra'] if at < len(row) and at < len(header) and _plain(row[at], cite=False)]
    for name, value in extras:
        blocks.append((f'{html.escape(name)} · {_inline(value, links, cite=False)}', f'font-size:15px;line-height:1.6;color:{_SOFT}', 6))
    judged = bool(label or reason)
    items = prepare_items(cell('prepare'))

    def block(inner: str, style: str) -> str:
        style += ';word-break:keep-all;overflow-wrap:break-word'     # 한글 낱말이 줄 끝에서 쪼개지지 않게("예\n비창업자")
        if url:
            return f'<a href="{html.escape(url)}" target="_blank" style="display:block;text-decoration:none;{style}">{inner}</a>'
        return f'<div style="{style}">{inner}</div>'
    lower = judged or bool(items)                          # 나뉨 선 아래: 내 조건, 준비할 것
    rows = [f'<tr><td>{block(inner, f"{style};padding:{top}px 18px {(12 if lower else 16) if at == len(blocks) - 1 else 0}px")}</td></tr>'
            for at, (inner, style, top) in enumerate(blocks)]
    if lower:
        rows.append(f'<tr><td style="padding:0 18px"><div style="height:1px;line-height:1px;font-size:1px;background:{_CARD_RULE}">&nbsp;</div></td></tr>')
        below = []
        if judged:
            # 이유는 공고의 조건과 내 정보를 견준 긴 글(110자 안팎)이라 회색으로 줄이지 않고 본문 글자로 읽히게 둔다
            shown = (_badge(label, VERDICTS[label], '14px', '2px 10px') + '&nbsp; ' if label else '') + _inline(reason, links, cite=False)
            below.append((shown, f'font-size:15.5px;line-height:1.65;color:{_INK}', 0))
        if items:
            # 낱낱을 작은 칩으로: 메일 프로그램이 flex·grid 를 버리므로 inline-block 칸을 빈칸으로 이어 줄이 알아서 넘어가게 한다
            chips = ' '.join(f'<span style="display:inline-block;margin:0 2px 6px 0;padding:3px 10px;border-radius:8px;background:{_PAGE};'
                             f'border:1px solid {_CARD_LINE};color:{_INK};font-size:14px;line-height:1.45">{_inline(item, links, cite=False)}</span>'
                             for item in items)
            below.append((f'<span style="display:block;margin:0 0 7px;font-size:13px;font-weight:700;line-height:1.4;color:{_MUTED}">준비할 것</span>{chips}',
                          'font-size:14px;line-height:1.45', 6))                # 칩 아래 여백(6px)만큼 칸의 아래 여백을 줄인다
        for at, (inner, style, trim) in enumerate(below):
            bottom = max((4 if url else 16) - trim, 0) if at == len(below) - 1 else 0
            rows.append(f'<tr><td>{block(inner, f"{style};padding:{12 if at == 0 else 14}px 18px {bottom}px")}</td></tr>')
    if url:
        rows.append(f'<tr><td>{block("공고문 보기 &rsaquo;", f"font-size:14px;font-weight:700;line-height:1.5;color:{_LINK};text-align:right;padding:{6 if lower else 0}px 18px 14px")}</td></tr>')
    page = (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#ffffff" style="border-collapse:separate;'
            f'background:#ffffff;border:1px solid {_CARD_LINE};border-radius:14px;margin:0 0 12px">{"".join(rows)}</table>')
    lines = [_plain(cell('title'), cite=False), meta + (f' ({badge[0]})' if badge else ''), _plain(cell('summary'), cite=False),
             ('지원 금액: ' + ' · '.join(_plain(item, cite=False) for item in money)) if money else '',
             *(f'{name}: {_plain(value, cite=False)}' for name, value in extras),
             ('내 조건: ' + ' — '.join(part for part in (label, _plain(reason, cite=False)) if part)) if judged else '',
             ('준비할 것: ' + ' · '.join(_plain(item, cite=False) for item in items)) if items else '', url]
    return page, '\n'.join(line for line in lines if line), used


_PBLNTF_TOPIC = ' · 관심 분야 과제: '
# 카드의 종류 색(왼쪽 띠와 이름표). 공시 = 공모 전에 RFP 를 미리 공개하고 의견을 받는 것, 공고 = 지금 신청을 받는 사업
TONES = {'pblntf': ('인터넷 공시', '#5a3df0', '공모 전에 과제제안요구서(RFP)를 미리 공개하고 의견을 받는 중'),
         'open': ('R&D 공고', '#0f8a5f', '지금 신청할 수 있는 사업')}
INTEREST_TITLE = '관심 분야'


def _toned(page: str, tone: str) -> str:
    """카드에 종류 색을 입힌다: 왼쪽 띠 + 맨 위 이름표."""
    if tone not in TONES:
        return page
    label, color, _ = TONES[tone]
    head, found, rest = page.partition('<tr>')
    if not found:
        return page
    head = head.replace(f'border:1px solid {_CARD_LINE};', f'border:1px solid {_CARD_LINE};border-left:4px solid {color};', 1)
    tag = f'<tr><td style="padding:14px 18px 0;font-size:12.5px;font-weight:700;line-height:1.4;color:{color}">{label}</td></tr>'
    return head + tag + '<tr>' + rest.replace('padding:18px 18px', 'padding:4px 18px', 1)


def _legend() -> tuple[str, str]:
    """색이 뜻하는 것(관심 분야 칸의 제목 아래)."""
    page = ''.join(f'<div style="margin:0 0 4px;font-size:13.5px;line-height:1.5;color:{_SOFT}"><span style="display:inline-block;width:10px;height:10px;'
                   f'border-radius:3px;background:{color};margin-right:7px"></span><b style="color:{color}">{label}</b> {note}</div>'
                   for label, color, note in TONES.values())
    return f'<div style="margin:0 0 12px">{page}</div>', '\n'.join(f'[{label}] {note}' for label, _, note in TONES.values())


_PBLNTF_LINK = re.compile(r'^\s*\[(.+?)\]\((/rfp/[0-9]{1,12})\)')      # 공시명에 건 우리 화면 주소(tasks.pblntf_lines)
_SITE_LINK = re.compile(r'\[([^\]\n]+)\]\((/rfp(?:/[0-9]{1,12})?)\)')


def _pblntf_card(item: str, today: date, site: str = '') -> tuple[str, str] | None:
    """데일리 보고의 IRIS 인터넷 공시 한 줄(tasks.pblntf_lines 가 쓴 것) → (카드 HTML, 글). 그 모양이 아니면 None(글머리 줄로 둔다).
    공시명 · 전문기관 · 과제 n개(정부지원금 합 …) · 의견 접수 … · 담당 … · 관심 분야 과제: …"""
    linked = _PBLNTF_LINK.match(item)
    url = site + linked[2] if linked and site else ''      # site: 앱 주소. 없으면 링크 없는 카드
    if linked:
        item = linked[1] + item[linked.end():]
    line, _, topic = _plain(item, cite=False).partition(_PBLNTF_TOPIC)
    parts = [part.strip() for part in line.split(' · ')]
    labeled = [at for at, part in enumerate(parts) if re.match(r'^(?:과제 \d+개|의견 접수 |담당 )', part)]
    if not labeled or labeled[0] < 1:
        return None
    head, rest = parts[:labeled[0]], parts[labeled[0]:]
    agency = head.pop() if len(head) > 1 else ''
    title = ' · '.join(head)
    find = lambda prefix: next((part for part in rest if part.startswith(prefix)), '')
    tasks_text, period, manager = find('과제 '), find('의견 접수 '), find('담당 ')
    closes = re.search(r'~\s*(\d{1,2})-(\d{1,2})(?:\s+(\d{2}:\d{2}))?', period)
    opens = re.search(r'의견 접수\s+(\d{1,2})-(\d{1,2})', period)
    when, badge = period, None
    if closes:
        end = due_date(f'{int(closes[1])}월 {int(closes[2])}일', today)
        clock = f' {closes[3]}' if closes[3] else ''
        start = f'{int(opens[1])}월 {int(opens[2])}일 ~ ' if opens else '~ '
        when = f'의견 접수 {start}{int(closes[1])}월 {int(closes[2])}일{clock}'
        badge = dday(end, today) if end else None
    meta = ' · '.join(part for part in (agency, when) if part)
    amount = re.sub(r'^과제 (\d+개)\((.*)\)$', r'과제 \1 · \2', tasks_text)
    facts = ' · '.join(part for part in (amount, manager) if part)
    names = [name.strip() for name in re.sub(r'\s*외 \d+개$', '', topic).split('; ') if name.strip()]
    more = re.search(r'외 (\d+개)$', topic)
    wrap = ';word-break:keep-all;overflow-wrap:break-word'
    link = lambda inner, style: (f'<a href="{html.escape(url)}" target="_blank" style="display:block;text-decoration:none;{style}">{inner}</a>'
                                 if url else f'<div style="{style}">{inner}</div>')
    rows = [f'<tr><td>{link(html.escape(title), f"padding:18px 18px 0;font-size:18px;font-weight:700;line-height:1.45;color:{_LINK if url else _INK}{wrap}")}</td></tr>',
            f'<tr><td style="padding:6px 18px 0;font-size:15px;line-height:1.6;color:{_SOFT}{wrap}">{html.escape(meta)}{" " + _badge(*badge) if badge else ""}</td></tr>']
    if facts:
        rows.append(f'<tr><td style="padding:10px 18px 0;font-size:16px;line-height:1.6;color:{_INK}{wrap}">{html.escape(facts)}</td></tr>')
    if names:
        rows.append(f'<tr><td style="padding:12px 18px 0"><div style="height:1px;line-height:1px;font-size:1px;background:{_CARD_RULE}">&nbsp;</div></td></tr>')
        chips = ''.join(f'<div style="margin:0 0 6px;padding:5px 10px;border-radius:8px;background:{_PAGE};border:1px solid {_CARD_LINE};color:{_INK};'
                        f'font-size:14px;line-height:1.5{wrap}">{html.escape(name)}</div>' for name in names)
        tail = f'<div style="font-size:13.5px;line-height:1.5;color:{_MUTED}">외 {more[1]}</div>' if more else ''
        rows.append(f'<tr><td style="padding:12px 18px 0"><span style="display:block;margin:0 0 7px;font-size:13px;font-weight:700;line-height:1.4;'
                    f'color:{_MUTED}">관심 분야 과제</span>{chips}{tail}</td></tr>')
    if url:
        rows.append(f'<tr><td>{link("공시 보기 &rsaquo;", f"font-size:14px;font-weight:700;line-height:1.5;color:{_LINK};text-align:right;padding:8px 18px 14px")}</td></tr>')
    else:
        rows.append('<tr><td style="height:16px;line-height:16px;font-size:1px">&nbsp;</td></tr>')
    page = (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#ffffff" style="border-collapse:separate;'
            f'background:#ffffff;border:1px solid {_CARD_LINE};border-radius:14px;margin:0 0 12px">{"".join(rows)}</table>')
    lines = [title, meta + (f' ({badge[0]})' if badge else ''), facts, ('관심 분야 과제: ' + topic) if topic else '', url]
    return _toned(page, 'pblntf'), '\n'.join(line for line in lines if line)


def _heading(text: str) -> str | None:
    """굵은 글 한 줄만 있는 문단(데일리 보고의 부분 제목 "**이번 주 마감**")이면 그 글."""
    found = re.fullmatch(r'\s*\*\*([^*\n]{1,40})\*\*\s*[:：]?\s*', text or '')
    return found[1].strip() if found else None


def render(markdown: str, sources: list[dict[str, Any]], title: str, link: str = '', day: str = '', kind: str = '',
           scope: str = '', setup: str = '', full: str = '', full_label: str = '전체 목록 보기') -> tuple[str, str]:
    """(HTML 본문, 글 본문). 답의 [번호] 는 처음 나온 순서로 다시 매긴다.
    - 공고 표(머리글에 공고명과 마감)는 공고마다 카드로 싣는다: 공고명, "지역 · M월 D일 마감" 과 남은 날 배지(day 기준으로 코드가 셈한다),
      사업 내용, 내 조건 배지와 이유, 준비할 것(낱낱을 칩으로). 카드 전체가 그 줄의 출처 주소로 가는 링크다. 다른 표·문단은 그대로 싣는다.
    - kind: DAILY 면 머리에 "R&D 검색 · 데일리 보고", 날짜, 요점(부분별 공고 수, 없으면 첫 줄)과 scope(검색 조건 한 줄)를 둔다.
    - setup: "회사 정보 고르기" 단추의 주소(비우면 단추가 없다). link: 끝의 "이어서 보기" 단추 주소. full: 끝의 "전체 목록 보기" 단추 주소.
    출처 목록은 카드의 링크로 쓰이지 않은 번호만 끝에 붙인다."""
    try:
        today = date.fromisoformat(day[:10]) if day else date.today()
    except ValueError:
        today = date.today()
    content, cited = renumber(markdown, sources)
    links = {number: source['url'] for number, source in cited if str(source.get('url', '')).startswith(('http://', 'https://'))}
    from .tasks import source_window                     # tasks 가 이 모듈을 읽으므로 여기서 읽는다
    starts = {number: date.fromisoformat(begin) for number, source in cited if (begin := source_window(source)[0])}
    blocks = docs.markdown_blocks(content)
    lead = ''
    first = _heading(blocks[0]['text']) if blocks and blocks[0]['type'] == 'paragraph' else None
    if kind == DAILY and blocks and blocks[0]['type'] == 'paragraph' and (first is None or re.search(r'\d', first)):      # 굵게 쓴 요점 줄도
        lead, _, rest = blocks[0]['text'].partition('\n')       # 맨 첫 줄은 요점 한 줄: 머리에 싣는다
        if rest.strip():
            blocks[0] = {**blocks[0], 'text': rest}
        else:
            blocks.pop(0)
    parts, plain, carded = [], [], set()
    section = ''
    from .tasks import PBLNTF_OPEN_TITLE, section_key
    shared = False                 # 관심 분야 칸에 공시를 실었는가(그러면 공고 쪽의 "없음" 한 줄은 뺀다)
    grouped, tone = False, ''      # 관심 분야 칸(공시 + 지금 신청할 수 있는 공고)을 이미 열었는가, 지금 부분의 카드 색
    origin = urlsplit(link) if link else None
    site = f'{origin.scheme}://{origin.netloc}' if origin and origin.scheme in ('http', 'https') and origin.netloc else ''      # 우리 화면(/rfp/…)으로 가는 링크의 앞부분
    for block in blocks:
        kind_of = block['type']
        heading = block['text'] if kind_of == 'heading' else _heading(block['text']) if kind_of == 'paragraph' else None
        if heading is not None:
            section = _plain(heading)
            waiting, applying = PBLNTF_OPEN_TITLE in section, kind == DAILY and section_key(section) == '접수 중'
            tone = 'open' if applying else ''
            if waiting or applying:      # 둘을 "관심 분야" 한 칸으로: 제목은 한 번, 그 아래 색 설명
                if not grouped:
                    legend = _legend()
                    parts.append(f'<h2 style="margin:30px 0 8px;font-size:19px;line-height:1.4;color:{_INK}">{INTEREST_TITLE}</h2>{legend[0]}')
                    plain.append(f'■ {INTEREST_TITLE}\n{legend[1]}')
                grouped, shared = True, shared or waiting
                continue
            parts.append(f'<h2 style="margin:30px 0 12px;font-size:19px;line-height:1.4;color:{_INK}">{_inline(heading, links)}</h2>')
            plain.append(f'■ {_plain(heading)}')
        elif kind_of == 'table':
            header, body = block['rows'][0], block['rows'][block.get('header_rows', 1):]
            columns = notice_columns(header)
            if columns is not None and body:
                for row in body:
                    page, text, used = _card(row, header, columns, links, today, starts)
                    parts.append(_toned(page, tone))
                    plain.append(f'[{TONES[tone][0]}] {text}' if tone else text)
                    if used is not None:
                        carded.add(used)
                continue
            rows = []
            for number, row in enumerate(block['rows']):
                tag, weight = ('th', '700') if number < block.get('header_rows', 1) else ('td', '400')
                rows.append('<tr>' + ''.join(
                    f'<{tag} style="border:1px solid {_CARD_LINE};padding:9px 10px;text-align:left;vertical-align:top;font-weight:{weight};font-size:15px;line-height:1.5">'
                    f'{_inline(str(cell), links)}</{tag}>' for cell in row) + '</tr>')
            parts.append(f'<div style="overflow-x:auto;margin:8px 0 16px"><table cellspacing="0" cellpadding="0" bgcolor="#ffffff" '
                         f'style="border-collapse:collapse;width:100%;background:#ffffff">{"".join(rows)}</table></div>')
            plain.append('\n'.join(' | '.join(_plain(str(cell)) for cell in row) for row in block['rows']))
        elif kind_of == 'bullets' and '인터넷 공시' in section and all(cards := [_pblntf_card(item, today, site) for item in block['items']]):
            parts.extend(page for page, _ in cards)      # 공시도 공고처럼 카드로(12-16)
            plain.extend(f'[{TONES["pblntf"][0]}] {text}' for _, text in cards)
        elif kind_of in ('bullets', 'numbered'):
            tag = 'ol' if kind_of == 'numbered' else 'ul'
            parts.append(f'<{tag} style="margin:8px 0 14px;padding-left:22px">' + ''.join(
                f'<li style="margin:4px 0;line-height:1.6">{_inline(item, links)}</li>' for item in block['items']) + f'</{tag}>')
            plain.append('\n'.join(f'{f"{at}." if tag == "ol" else "-"} {_plain(item)}' for at, item in enumerate(block['items'], 1)))
        elif tone == 'open' and shared and re.fullmatch(r'\s*없음[.。]?\s*', _plain(block.get('text', ''))):
            continue
        else:
            shown = _SITE_LINK.sub(lambda m: f'<a href="{html.escape(site + m[2])}" target="_blank" style="color:{_LINK}">{m[1]}</a>' if site else m[1],
                                   _inline(block['text'], links))      # 우리 화면으로 가는 링크(그 밖에 n건은 [인터넷 공시 목록](/rfp))
            parts.append(f'<p style="margin:10px 0;line-height:1.65">{shown}</p>')
            plain.append(_SITE_LINK.sub(lambda m: f'{m[1]}({site + m[2]})' if site else m[1], _plain(block['text'])))
    rest = [(number, source) for number, source in cited if number not in carded]
    if rest:
        parts.append(f'<div style="margin:30px 0 6px;font-size:13px;color:{_MUTED}">출처</div>' + ''.join(
            f'<div style="margin:2px 0;font-size:13px;line-height:1.5;color:{_SOFT}">{number}. '
            + (f'<a href="{html.escape(links[number])}" style="color:{_SOFT}">{html.escape(source["title"])}</a>' if number in links else html.escape(source['title']))
            + '</div>' for number, source in rest))
        plain.append('출처\n' + '\n'.join(f'[{number}] {source["title"]}' + (f' — {links[number]}' if number in links else '') for number, source in rest))
    # 머리
    if kind == DAILY:
        kicker, heading = 'R&D 검색 · 데일리 보고', f'{today.month}월 {today.day}일 ({WEEKDAYS[today.weekday()]})'
        from .tasks import tally                            # tasks 가 이 모듈을 읽으므로 여기서 읽는다
        counts = tally(markdown)
        named = [(name, counts[key]) for key, name in (('새 공고', '새 공고'), ('대화', '대화 관련'), ('마감', '이번 주 마감'), ('접수 중', '지금 신청 가능'),
                                                       ('예정', '접수 예정')) if key in counts]
        from .tasks import pblntf_count
        if notices := pblntf_count(markdown):
            named.insert(0, ('새 인터넷 공시', notices))
        from .tasks import PBLNTF_OPEN_TITLE
        if waiting := pblntf_count(markdown, PBLNTF_OPEN_TITLE):
            named.insert(1 if notices else 0, ('관심 공시 접수 중', waiting))
        point_page = ' · '.join(f'{name} <b style="color:{_INK}">{count}</b>' for name, count in named) if named else _inline(lead, links, cite=False)
        point_plain = ' · '.join(f'{name} {count}' for name, count in named) if named else _plain(lead, cite=False)
    else:
        kicker, heading = 'R&D 검색' + (' · 맡긴 일' if kind == TASK else ''), title
        point_page = point_plain = ''
    head = (f'<div style="font-size:14px;color:{_MUTED}">{html.escape(kicker)}</div>'
            f'<h1 style="margin:4px 0 6px;font-size:26px;line-height:1.3;color:{_INK}">{html.escape(heading)}</h1>'
            + (f'<div style="font-size:16px;color:{_SOFT}">{point_page}</div>' if point_page else '')
            + (f'<div style="margin-top:4px;font-size:14px;color:{_MUTED}">{html.escape(scope)}</div>' if scope else '')
            + (f'<div style="margin-top:16px"><a href="{html.escape(setup)}" target="_blank" style="display:inline-block;padding:10px 18px;border-radius:22px;'
               f'border:1px solid {_ACCENT};background:#ffffff;color:{_ACCENT};text-decoration:none;font-size:15px;font-weight:700">회사 정보 고르기</a></div>' if setup else ''))
    foot = ''
    if full:
        foot += (f'<div style="margin-top:28px;text-align:center"><a href="{html.escape(full)}" target="_blank" style="display:inline-block;padding:12px 24px;'
                 f'border-radius:24px;border:1px solid {_ACCENT};background:#ffffff;color:{_ACCENT};text-decoration:none;font-size:16px;font-weight:700">{html.escape(full_label)}</a></div>')
    if link:
        label = '에이전트에서 이어서 보기' if kind in (DAILY, TASK) else '이어서 묻기'
        foot += (f'<div style="margin-top:28px;text-align:center"><a href="{html.escape(link)}" target="_blank" style="display:inline-block;padding:13px 26px;'
                 f'border-radius:24px;background:{_ACCENT};color:#ffffff;text-decoration:none;font-size:16px;font-weight:700">{label}</a></div>')
    if kind == DAILY:
        foot += f'<div style="margin-top:24px;font-size:13px;color:{_MUTED};text-align:center">받는 시각·조건은 에이전트의 내 조건에서 바꿀 수 있습니다.</div>'
    page = (f'<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta name="color-scheme" content="light"><title>{html.escape(title)}</title></head>'
            f'<body style="margin:0;padding:0;background:{_PAGE}">'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{_PAGE}" style="background:{_PAGE}"><tr>'
            f'<td align="center" style="padding:28px 16px 40px">'
            f'<div style="{_FONT};color:{_INK};font-size:16px;line-height:1.6;max-width:600px;margin:0 auto;text-align:left">'
            f'{head}{"".join(parts)}{foot}</div></td></tr></table></body></html>')
    top = [kicker, heading, point_plain, scope, f'회사 정보 고르기: {setup}' if setup else '']
    text = '\n\n'.join(['\n'.join(line for line in top if line), *(part.strip() for part in plain if part.strip())])
    return page, text.rstrip() + (f'\n\n{full_label}: {full}' if full else '') + (f'\n\n{link}' if link else '')


def notice(title: str, rows: list[tuple[str, str]], link: str = '', link_label: str = '',
           guide: list[tuple[str, list[str], list[str]]] | None = None) -> tuple[str, str]:
    """짧은 알림 메일(가입 신청, 승인). rows: (이름표, 값). 값은 사람이 넣은 글이라 모두 이스케이프한다.
    guide: 그 아래에 붙이는 안내 — (제목, 차례대로 할 일들, 그대로 쓸 명령들)의 목록. 명령은 고정폭 글로 한 줄씩 싣는다."""
    lines = ''.join(f'<tr><td style="padding:5px 18px 5px 0;color:{_SOFT};white-space:nowrap">{html.escape(label)}</td>'
                    f'<td style="padding:5px 0">{html.escape(value)}</td></tr>' for label, value in rows)
    button = (f'<p style="margin:24px 0 0"><a href="{html.escape(link)}" style="display:inline-block;padding:10px 18px;border-radius:20px;'
              f'background:{_ACCENT};color:#ffffff;text-decoration:none;font-size:14px">{html.escape(link_label or link)}</a></p>') if link else ''
    help_page, help_plain = '', ''
    for heading, steps, commands in guide or []:
        help_page += f'<h3 style="margin:26px 0 6px;font-size:14px;color:{_INK}">{html.escape(heading)}</h3>'
        if steps:
            help_page += '<ol style="margin:0;padding-left:20px;line-height:1.7">' + ''.join(f'<li>{html.escape(step)}</li>' for step in steps) + '</ol>'
        for command in commands:
            help_page += (f'<pre style="margin:8px 0 0;padding:10px 12px;border:1px solid {_LINE};border-radius:8px;background:#f6f6f8;'
                          f'font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12.5px;white-space:pre-wrap;word-break:break-all">{html.escape(command)}</pre>')
        help_plain += f'\n\n{heading}\n' + '\n'.join([*(f'{number}. {step}' for number, step in enumerate(steps, 1)), *(f'  {command}' for command in commands)])
    page = (f'<div style="{_FONT};color:{_INK};font-size:14px;max-width:560px;margin:0 auto;padding:8px 4px">'
            f'<h2 style="margin:0 0 14px;font-size:20px">{html.escape(title)}</h2>'
            f'<table cellspacing="0" cellpadding="0" style="border-collapse:collapse">{lines}</table>{button}{help_page}</div>')
    plain = title + '\n\n' + '\n'.join(f'{label}: {value}' for label, value in rows) + (f'\n\n{link}' if link else '') + help_plain
    return page, plain


XLSX = ('application', 'vnd.openxmlformats-officedocument.spreadsheetml.sheet')


def message(mail: Mail, to: str, subject: str, page: str, plain: str, attachments: list[tuple[str, bytes]] | None = None) -> EmailMessage:
    """attachments: (파일 이름, 엑셀 파일) 들."""
    letter = EmailMessage()
    letter['From'] = formataddr((mail.sender_name, mail.username)) if mail.sender_name else mail.username
    letter['To'] = to
    letter['Subject'] = ' '.join(subject.split())[:200]
    letter['Date'] = formatdate(localtime=True)          # 날짜가 없는 메일은 스팸으로 의심받는다
    letter['Message-ID'] = make_msgid(domain=mail.username.rpartition('@')[2] or None)
    letter.set_content(plain)
    letter.add_alternative(page, subtype='html')
    for name, data in attachments or []:
        letter.add_attachment(data, maintype=XLSX[0], subtype=XLSX[1], filename=name)
    return letter


def send(mail: Mail, to: str, subject: str, page: str, plain: str, timeout: float = 30.0, attachments: list[tuple[str, bytes]] | None = None) -> None:
    """한 통 보낸다. 실패하면 smtplib 의 예외가 그대로 나온다(부르는 쪽이 기록한다)."""
    if not (mail.username and mail.password):
        raise ValueError('보내는 계정이 설정되지 않았습니다([mail] username·password)')
    if not re.fullmatch(r'[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+', to or ''):
        raise ValueError('받는 주소가 메일 주소가 아닙니다')
    with smtplib.SMTP(mail.host, mail.port, timeout=timeout) as server:
        server.starttls(context=ssl.create_default_context())      # 메일 서버의 인증서를 확인한다(기본값은 확인하지 않는다)
        server.login(mail.username, mail.password)
        server.send_message(message(mail, to, subject, page, plain, attachments))


# ── 모델이 쓰는 메일 도구: 받는 사람은 언제나 그 계정 자신이다 ──
MAX_PER_DAY = 10                 # 모델이 대화에서 보내는 메일(send_mail)의 하루 상한. 데일리 보고·맡긴 일·지금 하기의 메일은 따로 세고 막지 않는다
SUBJECT_CHARS, BODY_CHARS = 120, 20000
SPEC = {'type': 'function', 'function': {
    'name': 'send_mail',
    'description': '''사용자 자신의 메일 주소로 메일을 한 통 보낸다(받는 사람은 정할 수 없고 늘 이 계정의 주소다).
"메일로 보내줘", "정리해서 메일로 줘" 처럼 사용자가 메일로 받겠다고 했을 때 쓴다. 에이전트 대화에서는 마감이 하루 이틀 남은 공고처럼
사용자가 놓치면 안 되는 일을 알릴 때도 쓸 수 있다. 같은 내용을 거듭 보내지 않는다(하루에 보낼 수 있는 수에 상한이 있다).

- subject: 메일 제목. 무엇에 대한 메일인지 한눈에 보이게 짧게(예: "강원 드론 공고 3건 정리").
- body: 메일 본문(마크다운). 굵은 글, 목록, 표를 쓸 수 있고, 앞선 도구 결과의 출처 번호([1])를 그대로 쓰면 메일 끝에 출처가 붙는다.
  본문은 사용자가 메일만 읽어도 알 수 있게 그 자체로 완결되게 쓴다. 인사와 맺음말은 쓰지 않는다.
보냈으면 답에서 보냈다고 한 문장으로 알린다. 보내지 못했다는 결과가 오면 그 까닭을 사용자에게 그대로 알린다.''',
    'parameters': {'type': 'object', 'properties': {'subject': {'type': 'string'}, 'body': {'type': 'string'}}, 'required': ['subject', 'body']}}}


class Mailbox:
    """한 요청에 묶인 메일 도구. ok: 지금 이 계정에 메일을 보낼 수 있는지, left: 오늘 더 보낼 수 있는 수,
    deliver: (제목, 마크다운 본문)을 받아 실제로 보내는 함수(받는 주소·출처·사용량 기록은 부르는 쪽이 맡는다)."""

    def __init__(self, deliver: Callable[[str, str], Awaitable[None]], ok: Callable[[], bool], left: Callable[[], int]):
        self.deliver, self.ok, self.left = deliver, ok, left

    def specs(self) -> list[dict[str, Any]]:
        return [SPEC]

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult | None:
        if name != 'send_mail':
            return None
        title = ' '.join(str(arguments.get('subject') or '').split())[:SUBJECT_CHARS]
        body = str(arguments.get('body') or '').strip()[:BODY_CHARS]
        if not title or not body:
            return ToolResult('subject 와 body 를 모두 채워 다시 호출하세요.', is_error=True)
        if not self.ok():
            return ToolResult('보내지 못했습니다: 이 계정은 메일 주소가 없거나 메일 받기를 꺼 두었습니다. 사용자에게 계정 설정에서 메일 주소를 '
                              '등록하거나 메일 받기를 켜면 받을 수 있다고 알리고, 내용은 이 대화에서 답하세요.', is_error=True, summary={'mail': title, 'sent': False})
        if self.left() <= 0:
            return ToolResult(f'보내지 못했습니다: 오늘 보낼 수 있는 메일({MAX_PER_DAY}통)을 모두 보냈습니다. 사용자에게 내일 다시 보낼 수 있다고 알리고, '
                              '내용은 이 대화에서 답하세요.', is_error=True, summary={'mail': title, 'sent': False})
        try:
            await self.deliver(title, body)
        except Exception as exc:                         # 메일 서버가 받지 않았다
            return ToolResult(f'보내지 못했습니다: 메일 서버 오류({type(exc).__name__}). 사용자에게 그렇게 알리고, 내용은 이 대화에서 답하세요.',
                              is_error=True, summary={'mail': title, 'sent': False})
        return ToolResult(json.dumps({'sent': title, 'note': '사용자의 메일 주소로 보냈습니다. 보냈다고 한 문장으로 알리세요.'}, ensure_ascii=False),
                          summary={'mail': title, 'sent': True})
