"""IRIS 인터넷 공시(RFP 사전 공개)를 보여 주는 화면: 목록(/rfp)과 공시 하나(/rfp/{id}). 로그인한 사용자만 본다.

IRIS 원문은 IRIS 계정으로 로그인해야 하고 공시로 바로 가는 주소가 없어(실측 12-16), 수집해 둔 자료를 우리 화면으로 보인다.
자료는 이력 서버의 iris_rfp_notices 가 준 것 그대로 쓴다(여기서 지어내는 값은 없다). 꾸밈은 static/rfp.css(인라인 스타일은 CSP 가 막는다).
"""
from __future__ import annotations

from datetime import date
import html
from typing import Any
from urllib.parse import urlencode

PAGE_SIZE = 30
STATES = (('all', '전체'), ('open', '의견 접수 중'), ('closed', '마감'))

_HEAD = ('<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
         '<title>{title}</title><script src="/static/theme.js"></script><link rel="stylesheet" href="/static/base.css">'
         '<link rel="stylesheet" href="/static/rfp.css"></head><body class="rfp"><main>')
_TAIL = '</main></body></html>'


def _e(value: Any) -> str:
    return html.escape(str(value if value is not None else ''))


def eok(won: Any) -> str:
    value = int(won or 0)
    return f'{value / 10 ** 8:g}억 원' if value >= 10 ** 8 else (f'{value // 10 ** 4:,}만 원' if value else '')


def size(count: Any) -> str:
    count = int(count or 0)
    return f'{count / 1048576:.1f}MB' if count >= 1048576 else (f'{max(count // 1024, 1)}KB' if count else '')


def _period(item: dict[str, Any]) -> str:
    start, end = str(item.get('opinion_start') or ''), str(item.get('opinion_end') or '')
    return f'{start} ~ {end}' if start and end else (f'~ {end}' if end else start)


def _badge(item: dict[str, Any], today: date) -> str:
    """남은 날 배지. 내려간 공시는 그것부터 알린다."""
    if item.get('still_posted') is False:
        return '<span class="badge gone">IRIS에서 내려감</span>'
    try:
        left = (date.fromisoformat(str(item.get('opinion_end') or '')[:10]) - today).days
    except ValueError:
        return ''
    if left < 0:
        return '<span class="badge past">마감</span>'
    return f'<span class="badge soon">{"오늘 마감" if left == 0 else f"D-{left}"}</span>' if left <= 3 else f'<span class="badge">D-{left}</span>'


def _facts(item: dict[str, Any]) -> str:
    count, total = int(item.get('task_count') or 0), eok(item.get('total_amount_won'))
    parts = [f'과제 {count}개' if count else '', f'정부지원금 합 {total}' if total else '', f'담당 {item["manager"]}' if item.get('manager') else '']
    return ' · '.join(part for part in parts if part)


def list_page(found: dict[str, Any], query: str, state: str, offset: int, today: date) -> str:
    items = [item for item in found.get('results') or [] if isinstance(item, dict)]
    total = int(found.get('total') or 0)
    options = ''.join(f'<option value="{key}"{" selected" if key == state else ""}>{label}</option>' for key, label in STATES)
    out = [_HEAD.format(title='IRIS 인터넷 공시 · R&amp;D 검색'),
           '<header><a class="home" href="/">R&amp;D 검색</a><h1>IRIS 인터넷 공시</h1>',
           f'<p class="count">{total}건' + (f' · {_e(found["data_as_of"])} 기준' if found.get('data_as_of') else '') + '</p></header>',
           f'<form class="find" method="get" action="/rfp"><input name="q" value="{_e(query)}" placeholder="공시·과제·RFP 내용" aria-label="검색어">'
           f'<select name="state" aria-label="상태">{options}</select><button type="submit">찾기</button></form>']
    if not items:
        out.append('<p class="empty">맞는 공시가 없습니다.</p>')
    for item in items:
        matched = [task for task in item.get('tasks') or [] if isinstance(task, dict)] if query and item.get('tasks_matched') else []
        hits = ''.join(f'<li>{_e(task.get("name"))}' + (f'<span class="hit">{_e(task["matched_text"])}</span>' if task.get('matched_text') else '') + '</li>'
                       for task in matched[:5])
        more = f'<p class="more">외 {len(matched) - 5}개</p>' if len(matched) > 5 else ''
        out.append(f'<a class="card" href="/rfp/{_e(item.get("pblntf_id"))}"><h2>{_e(item.get("title"))}</h2>'
                   f'<p class="meta">{_e(item.get("agency"))} · 의견 접수 {_e(_period(item))} {_badge(item, today)}</p>'
                   f'<p class="facts">{_e(_facts(item))}</p>' + (f'<ul class="hits">{hits}</ul>{more}' if hits else '') + '</a>')
    link = lambda at: '/rfp?' + urlencode({key: value for key, value in (('q', query), ('state', state if state != 'all' else ''), ('offset', at or '')) if value})
    pager = [f'<a href="{_e(link(max(offset - PAGE_SIZE, 0)))}">이전</a>' if offset > 0 else '',
             f'<a href="{_e(link(offset + PAGE_SIZE))}">다음</a>' if offset + PAGE_SIZE < total else '']
    if any(pager):
        out.append('<nav class="pager">' + ''.join(pager) + '</nav>')
    return ''.join(out) + _TAIL


def _file(entry: dict[str, Any]) -> str:
    label = _e(entry.get('name'))
    kind = f'<span class="kind">{_e(entry.get("kind"))}</span>' if entry.get('kind') else ''
    if entry.get('removed_from_site'):
        kind += '<span class="badge gone">내려감</span>'
    if not entry.get('downloaded'):
        return f'<li>{kind}<span class="pending">{label}</span><span class="size">받는 중</span></li>'
    return f'<li>{kind}<a href="/rfp/file/{int(entry["document_id"])}">{label}</a><span class="size">{size(entry.get("bytes"))}</span></li>'


def detail_page(item: dict[str, Any], today: date) -> str:
    out = [_HEAD.format(title=_e(item.get('title')) + ' · IRIS 인터넷 공시'),
           '<header><a class="home" href="/rfp">IRIS 인터넷 공시</a>',
           f'<h1>{_e(item.get("title"))}</h1><p class="meta">{_e(item.get("agency"))} · 의견 접수 {_e(_period(item))} {_badge(item, today)}</p>',
           f'<p class="facts">{_e(_facts(item))}' + (f' · 공고일 {_e(item["posted_at"])}' if item.get('posted_at') else '') + '</p></header>']
    if item.get('guide'):
        out.append(f'<section><h2>안내</h2><p class="text">{_e(item["guide"])}</p></section>')
    if item.get('inquiry'):
        out.append(f'<section><h2>문의</h2><p class="text">{_e(item["inquiry"])}</p></section>')
    files = [entry for entry in item.get('notice_files') or [] if isinstance(entry, dict)]
    if files:
        out.append('<section><h2>공고 첨부</h2><ul class="files">' + ''.join(_file(entry) for entry in files) + '</ul></section>')
    tasks = [task for task in item.get('tasks') or [] if isinstance(task, dict)]
    if tasks:
        rows = []
        for number, task in enumerate(tasks, 1):
            attached = ''.join(_file(entry) for entry in task.get('files') or [] if isinstance(entry, dict))
            gone = '<span class="badge gone">내려감</span>' if task.get('removed_from_site') else ''
            rows.append(f'<tr><td class="no">{number}</td><td><div class="name">{_e(task.get("name"))}{gone}</div>'
                        + (f'<ul class="files">{attached}</ul>' if attached else '') + '</td>'
                        f'<td class="num">{_e(eok(task.get("amount_won")))}</td><td class="num">{_e(str(task["months"]) + "개월" if task.get("months") else "")}</td></tr>')
        out.append(f'<section><h2>과제 {len(tasks)}개</h2><div class="scroll"><table><thead><tr><th></th><th>과제명</th><th>정부지원금</th><th>연구 기간</th></tr></thead>'
                   f'<tbody>{"".join(rows)}</tbody></table></div></section>')
    return ''.join(out) + _TAIL


def missing_page() -> str:
    return _HEAD.format(title='IRIS 인터넷 공시') + '<header><a class="home" href="/rfp">IRIS 인터넷 공시</a></header><p class="empty">그런 공시가 없습니다.</p>' + _TAIL
