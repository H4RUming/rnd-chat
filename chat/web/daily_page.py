"""데일리 보고의 전체 목록: 웹 화면(/daily/날짜)과 메일에 붙이는 엑셀. 메일에 다 싣지 못한 공고("그 밖에 N건")까지 싣는다."""
from __future__ import annotations

import re
from typing import Any

from starlette.requests import Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route

from .. import conditions, daily_report as report_tools, docs, mailer, tasks
from . import documents
from .site import Site, site_of


# 메일과 같은 HTML 이라 꾸밈이 요소마다 style= 로 들어 있고, 서버의 기본 보안 머리말(guard.CSP)은 그것을 막는다(맨 글로 보였다).
# 이 화면에서만 받는다. 스크립트는 아예 막는다.
PAGE_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; form-action 'none'; base-uri 'none'; frame-ancestors 'none'"


def full_list(site: Site, answer: str, items: list[dict[str, Any]], day: str, company: dict[str, Any], chosen: dict[str, Any], topics: list[str]) -> tuple[str, bytes]:
    """데일리 보고의 전체 목록: (웹 페이지 HTML, 엑셀). 메일에 7건씩만 실은 부분의 나머지("그 밖에 N건")까지 모두 싣는다."""
    page, _ = mailer.render(report_tools.expand(answer, items), items, f'데일리 보고 전체 목록 · {int(day[5:7])}월 {int(day[8:10])}일', site.briefing.app_url,
                            day=day, kind=mailer.DAILY, full=f'/daily/{day}?format=xlsx', full_label='엑셀로 받기',
                            **tasks.daily_mail(company, conditions.where(chosen), topics, ''))
    data = docs.build_xlsx([{'name': f'전체 목록 {day}', 'columns': list(report_tools.REST_COLUMNS), 'rows': report_tools.full_rows(answer, items)}])
    return page, data


def daily_report(site: Site, user: str, day: str) -> str | None:
    """그날 올린 데일리 보고의 글(지금 하기로 여러 번 올렸으면 마지막 것). 없거나 대화에서 밀려났으면 None."""
    daily = site.profiles.daily_of(user)
    item = site.conversations.assistant(user) if daily else None
    messages = item['messages'] if item else []
    for index in range(len(messages) - 2, -1, -1):
        auto = messages[index].get('auto') or {}
        if messages[index]['role'] == 'user' and auto.get('task') == daily['id'] and auto.get('day') == day and messages[index + 1]['role'] == 'assistant':
            return messages[index + 1]['content']
    return None


async def daily_page(request: Request) -> Response:
    """메일의 "전체 목록 보기": 그날 데일리 보고의 공고를 모두 싣는 페이지. ?format=xlsx 면 같은 목록의 엑셀."""
    site = site_of(request)
    day = request.path_params['day']
    if not re.fullmatch(r'20\d{2}-\d{2}-\d{2}', day):
        return Response('not found', status_code=404)
    session = site.guard.current(request)
    if session is None:                              # 메일에서 넘어온 첫 요청에는 쿠키가 실리지 않는다(index 와 같다)
        return RedirectResponse(f'/login?next=daily-{day}', status_code=303)
    answer = daily_report(site, session.user, day) if site.desk_on else None
    if answer is None:
        return Response('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                        '<title>데일리 보고</title><p style="font-family:sans-serif;padding:24px">그날의 데일리 보고가 남아 있지 않습니다.</p>',
                        status_code=404, media_type='text/html; charset=utf-8',
                        headers={'cache-control': 'no-store', 'content-security-policy': PAGE_CSP})
    user = session.user
    items = site.conversations.assistant(user).get('sources') or []
    page, data = full_list(site, answer, items, day, site.profiles.company_of(user), site.profiles.conditions_of(user), site.profiles.tags_of(user))
    if request.query_params.get('format') == 'xlsx':
        return documents.download(f'데일리 보고 전체 목록 {day}.xlsx', 'xlsx', data)
    return Response(page, media_type='text/html; charset=utf-8', headers={'cache-control': 'no-store', 'content-security-policy': PAGE_CSP})


ROUTES = [Route('/daily/{day}', daily_page)]
