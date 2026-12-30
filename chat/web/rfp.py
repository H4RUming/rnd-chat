"""인터넷 공시 화면: 목록(/rfp), 공시 하나(/rfp/번호), 첨부 내려받기(/rfp/file/번호). 로그인한 사용자만 본다.

IRIS 원문은 IRIS 계정으로 로그인해야 하고 공시로 바로 가는 주소가 없어(실측 12-16), 수집해 둔 자료를 우리 화면으로 보인다.
자료는 이력 서버의 iris_rfp_notices 가 준 것 그대로 쓴다(여기서 지어내는 값은 없다). 꾸밈은 static/rfp.css(인라인 스타일은 CSP 가 막는다).
"""
from __future__ import annotations

from datetime import date, datetime
import html
import json
import re
from typing import Any
from urllib.parse import quote, unquote, urlencode, urlsplit

import httpx
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response, StreamingResponse
from starlette.routing import Route

from .site import Site, site_of

RFP_TOOL = 'iris_rfp_notices'      # 이력 서버의 도구(rnd-finder-mcp)
PAGE_SIZE = 30
STATES = (('all', '전체'), ('open', '의견 접수 중'), ('closed', '마감'))
MISSING, UNREACHABLE = '그런 공시가 없습니다.', '공시 자료를 불러오지 못했습니다. 잠시 뒤 다시 열어 보세요.'

_HEAD = ('<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
         '<title>{title}</title><script src="/static/theme.js"></script><link rel="stylesheet" href="/static/base.css">'
         '<link rel="stylesheet" href="/static/rfp.css"></head><body class="rfp"><main>')
_TAIL = '</main></body></html>'


# ── 화면 그리기 ──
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


def message_page(text: str) -> str:
    """알리는 말 한 줄만 있는 화면(없는 공시, 불러오지 못함)."""
    return _HEAD.format(title='IRIS 인터넷 공시') + f'<header><a class="home" href="/rfp">IRIS 인터넷 공시</a></header><p class="empty">{_e(text)}</p>' + _TAIL


# ── 요청 받기 ──
async def fetch(site: Site, arguments: dict[str, Any]) -> dict[str, Any] | None:
    """이력 서버에 묻는다. 서버가 죽어 있거나 답이 이상하면 None."""
    if RFP_TOOL not in getattr(site.hub, 'tools', {}):
        await site.hub.refresh()
    if RFP_TOOL not in site.hub.tools:
        return None
    result = await site.hub.call(RFP_TOOL, arguments)
    try:
        found = json.loads(result.text) if not result.is_error else None
    except ValueError:
        return None
    return found if isinstance(found, dict) else None


def respond(body: str, status: int = 200) -> Response:
    return Response(body, status_code=status, media_type='text/html; charset=utf-8', headers={'cache-control': 'no-store'})


async def rfp_list(request: Request) -> Response:
    site = site_of(request)
    if site.guard.current(request) is None:
        return RedirectResponse('/login?next=rfp', status_code=303)
    query = ' '.join(str(request.query_params.get('q') or '').split())[:100]
    state = request.query_params.get('state') or 'all'
    state = state if state in dict(STATES) else 'all'
    try:
        offset = max(int(request.query_params.get('offset') or 0), 0)
    except ValueError:
        offset = 0
    found = await fetch(site, {'query_text': query, 'state': state, 'limit': PAGE_SIZE, 'offset': offset, 'tasks': bool(query)})
    if found is None:                                # 못 불러온 것을 "0건"이라고 하지 않는다
        return respond(message_page(UNREACHABLE), 503)
    return respond(list_page(found, query, state, offset, datetime.now().date()))


async def rfp_detail(request: Request) -> Response:
    site = site_of(request)
    pid = request.path_params['pblntf_id']
    if not re.fullmatch(r'[0-9]{1,12}', pid):
        return respond(message_page(MISSING), 404)
    if site.guard.current(request) is None:
        return RedirectResponse(f'/login?next=rfp-{pid}', status_code=303)
    found = await fetch(site, {'pblntf_id': pid, 'limit': 1})
    if found is None:
        return respond(message_page(UNREACHABLE), 503)
    items = found.get('results') or []
    if not items:
        return respond(message_page(MISSING), 404)
    return respond(detail_page(items[0], datetime.now().date()))


async def rfp_file(request: Request) -> Response:
    """공시 첨부 원본을 내려 준다. 파일은 이력 서버(같은 장비, 127.0.0.1)가 갖고 있어 거기서 받아 넘긴다."""
    site = site_of(request)
    if site.guard.current(request) is None:
        return Response('not found', status_code=404)
    tool = getattr(site.hub, 'tools', {}).get(RFP_TOOL)
    document = request.path_params['document_id']
    if tool is None or not re.fullmatch(r'[0-9]{1,9}', document):
        return Response('not found', status_code=404)
    base = urlsplit(tool.server.url)
    client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=300.0))
    try:
        upstream = await client.send(client.build_request('GET', f'{base.scheme}://{base.netloc}/rfp-file/{document}'), stream=True)
    except httpx.HTTPError:
        await client.aclose()
        return Response('not found', status_code=404)

    async def close() -> None:
        await upstream.aclose()
        await client.aclose()
    if upstream.status_code != 200:
        await close()
        return Response('not found', status_code=404)
    name = re.sub(r'[\x00-\x1f\x7f]', '', unquote(upstream.headers.get('x-file-name') or '')).strip() or f'{document}.bin'
    headers = {'content-disposition': f"attachment; filename*=UTF-8''{quote(name)}"}      # 항상 내려받기로만(브라우저가 열어서 실행하지 않게)
    if upstream.headers.get('content-length'):
        headers['content-length'] = upstream.headers['content-length']
    return StreamingResponse(upstream.aiter_bytes(), media_type='application/octet-stream', headers=headers, background=BackgroundTask(close))


ROUTES = [Route('/rfp', rfp_list),
          Route('/rfp/file/{document_id}', rfp_file),
          Route('/rfp/{pblntf_id}', rfp_detail)]
