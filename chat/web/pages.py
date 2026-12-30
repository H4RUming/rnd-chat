"""화면 파일과 로그인: 첫 화면, 정적 파일, 로그인·로그아웃, 도구 상태."""
from __future__ import annotations

import html
import json
import logging
from pathlib import Path
import re
import time
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from .. import conditions, sweep
from ..localtools import NAMES as LOCAL_TOOLS
from . import guard, members
from .guard import COOKIE, GUEST_FORM
from .site import site_of

log = logging.getLogger('rnd-chat')

STATIC = Path(__file__).resolve().parent.parent / 'static'
_JS, _CSS, _FONT = 'text/javascript; charset=utf-8', 'text/css; charset=utf-8', 'font/woff2'
STATIC_FILES = {'app.js': _JS, 'theme.js': _JS, 'login.js': _JS, 'backdrop.js': _JS, 'signup.js': _JS, 'reset.js': _JS, 'base.css': _CSS, 'login.css': _CSS, 'app.css': _CSS, 'rfp.css': _CSS,
                'profile.js': _JS, 'profile.css': _CSS, 'conditions.js': _JS,
                'd2coding-400.woff2': _FONT, 'd2coding-700.woff2': _FONT, 'd2coding-400-all.woff2': _FONT, 'd2coding-700-all.woff2': _FONT}
LOGIN_ERRORS = {'1': '아이디 또는 비밀번호가 맞지 않습니다.', 'locked': '로그인 시도가 많아 잠시 잠겼습니다. 잠시 뒤 다시 해 보세요.',
                'origin': '요청을 확인하지 못했습니다. 이 페이지에서 다시 로그인해 주세요.'}
LOGIN_ERROR_MARK = '<!--error-->'
SIGNUP_MARK = '<!--signup-->'
SIGNUP_LINK = '<a class="alt" href="/signup">회원가입</a>'
FORGOT_MARK = '<!--forgot-->'
FORGOT_LINK = '<a class="alt" href="/reset">비밀번호 찾기</a>'
ONWARD = {'accounts': '/?view=accounts', 'profile': '/?profile=1'}      # 로그인한 뒤 갈 곳(메일의 링크). 정해 둔 값만 받는다
_DAILY_NEXT = re.compile(r'daily-(20\d{2}-\d{2}-\d{2})')                # 그 밖에: 메일의 "전체 목록 보기"(그날의 데일리 보고 전체 목록)
_RFP_NEXT = re.compile(r'rfp(?:-([0-9]{1,12}))?')                          # IRIS 인터넷 공시 화면(목록, 공시 하나)


def onward_of(value: Any) -> str:
    """로그인한 뒤 갈 곳의 이름(정해 둔 값과 daily-날짜, rfp·rfp-공시번호만). 모르는 값이면 빈 글."""
    value = str(value or '')
    return value if value in ONWARD or _DAILY_NEXT.fullmatch(value) or _RFP_NEXT.fullmatch(value) else ''


def onward_url(value: str) -> str:
    found = _DAILY_NEXT.fullmatch(value or '')
    if found:
        return f'/daily/{found[1]}'
    found = _RFP_NEXT.fullmatch(value or '')
    if found:
        return f'/rfp/{found[1]}' if found[1] else '/rfp'
    return ONWARD.get(value, '/')


def refresh_report(path: str) -> dict[str, Any] | None:
    """아침 자료 갱신의 결과 파일을 화면에 보일 만큼만 간추린다(기록의 원문에는 경로가 섞여 있어 그대로 내보내지 않는다)."""
    try:
        status = json.loads(Path(path).read_text(encoding='utf-8')) if path else None
    except (OSError, ValueError):
        status = None
    if not isinstance(status, dict):
        return None
    steps = []
    for step in status.get('steps') or []:
        if not isinstance(step, dict):
            continue
        last, note = str(step.get('last') or ''), ''
        counted = re.search(r'활성 (\d+)건, 신규 (\d+)건, 목록 제외 (\d+)건', last)
        indexed = re.search(r'"notices": (\d+)', last)
        if counted:
            note = f'{int(counted[1]):,}건 · 새로 {int(counted[2]):,} · 내림 {int(counted[3]):,}'
        elif indexed:
            note = f'{int(indexed[1]):,}건'
        elif '이미 수집이 실행 중' in last:
            note = '다른 수집이 돌고 있어 건너뜀'
        steps.append({'name': str(step.get('name') or '')[:40], 'ok': step.get('ok') is True, 'note': note})
    return {'started': str(status.get('started') or '')[:19], 'finished': str(status.get('finished') or '')[:19], 'steps': steps}


async def index(request: Request) -> Response:
    site = site_of(request)
    if site.guard.current(request) is None:
        # 메일의 링크처럼 다른 사이트에서 넘어온 첫 요청에는 브라우저가 세션 쿠키를 싣지 않는다(SameSite=Strict). 그래서 로그인돼 있어도
        # 여기로 온다: 로그인 화면이 떠서 스스로 확인해 보고(login.js) 로그인돼 있으면 가려던 곳으로 돌아온다.
        onward = 'accounts' if request.query_params.get('view') == 'accounts' else 'profile' if request.query_params.get('profile') == '1' else ''
        return RedirectResponse('/login' + (f'?next={onward}' if onward else ''), status_code=303)
    return Response((STATIC / 'index.html').read_bytes(), media_type='text/html; charset=utf-8')


async def static(request: Request) -> Response:
    name = request.path_params['name']
    if name not in STATIC_FILES:                 # 정해 둔 파일만 내준다(경로 조작 여지를 없앤다)
        return Response('not found', status_code=404)
    path = STATIC / name
    stat = path.stat()
    # 글꼴은 바뀌지 않으니 오래 두고, 나머지는 매번 바뀌었는지만 묻게 한다(바뀌지 않았으면 본문 없이 304)
    headers = {'etag': f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"',
               'cache-control': 'public, max-age=2592000' if STATIC_FILES[name] == _FONT else 'no-cache'}
    if request.headers.get('if-none-match') == headers['etag']:
        return Response(status_code=304, headers=headers)
    return Response(path.read_bytes(), media_type=STATIC_FILES[name], headers=headers)


async def login_page(request: Request) -> Response:
    site = site_of(request)
    if site.guard.current(request) is not None:
        return RedirectResponse('/', status_code=303)
    message = LOGIN_ERRORS.get(request.query_params.get('error', ''), '')
    error = f'<p class="alert" role="alert">{html.escape(message)}</p>' if message else ''
    page = ((STATIC / 'login.html').read_text(encoding='utf-8').replace(LOGIN_ERROR_MARK, error).replace(SIGNUP_MARK, SIGNUP_LINK if site.signup_open else '')
            .replace(FORGOT_MARK, FORGOT_LINK if members.resettable(site) else ''))
    return Response(page, media_type='text/html; charset=utf-8')


async def login(request: Request) -> Response:
    site = site_of(request)
    if not guard.same_origin(request):
        return RedirectResponse('/login?error=origin', status_code=303)
    declared = request.headers.get('content-length') or ''
    if not declared.isdigit() or int(declared) > GUEST_FORM or 'multipart' in request.headers.get('content-type', '').lower():
        return Response('요청이 너무 큽니다.', status_code=413)      # 본문을 읽기 전에 거른다(파일을 붙인 폼도 받지 않는다)
    form = await request.form(max_files=0, max_fields=8)
    name, password = str(form.get('username') or '').strip()[:64], str(form.get('password') or '')
    onward = onward_of(form.get('next'))             # 로그인한 뒤 갈 곳(메일의 "검토하러 가기"·"회사 정보 고르기"·"전체 목록 보기")
    ip, key = site.guard.client_ip(request), site.guard.limit_key(request)
    locked = RedirectResponse('/login?error=locked' + (f'&next={onward}' if onward else ''), status_code=303)
    if site.throttle.locked_for(name) or site.ip_throttle.locked_for(key):
        log.warning('login blocked (locked) name=%r ip=%s', name, ip)
        return locked
    members.adopt(site, name)

    def check() -> bool | None:      # 차례를 기다리는 동안 잠겼으면(같은 이름으로 한꺼번에 여러 번) 대조하지 않는다
        return None if site.throttle.locked_for(name) or site.ip_throttle.locked_for(key) else site.users.verify(name, password)
    matched = await site.guard.hashed_check(check)
    if matched is None:
        log.warning('login blocked (busy or locked) name=%r ip=%s', name, ip)
        return locked
    if not matched:
        site.throttle.failure(name)
        site.ip_throttle.failure(key)
        log.warning('login failed name=%r ip=%s', name, ip)
        return RedirectResponse('/login?error=1' + (f'&next={onward}' if onward else ''), status_code=303)
    site.throttle.success(name)
    log.info('login ok user=%s ip=%s', name, ip)
    site.guard.record_visit(name, request, force=True)
    return site.guard.signed_in(RedirectResponse(onward_url(onward), status_code=303), name, request)


async def logout(request: Request) -> Response:
    site = site_of(request)
    if not guard.same_origin(request):
        return RedirectResponse('/', status_code=303)
    site.sessions.delete(request.cookies.get(COOKIE))
    response = RedirectResponse('/login', status_code=303)
    response.delete_cookie(COOKIE, path='/')
    return response


async def me(request: Request) -> Response:
    site = site_of(request)
    session = site.guard.api_guard(request, write=False)
    if isinstance(session, Response):
        return session
    return JSONResponse({'name': session.user, 'servers': [{'name': server.name, 'ok': server.name not in site.hub.unavailable}
                                                          for server in site.hub.servers] if site.refreshed else [],
                         'model': site.settings.llm.model, 'max_question_chars': site.settings.web.max_question_chars,
                         'conditions': site.profiles.conditions_of(session.user), 'choices': conditions.CHOICES, 'tags': site.profiles.tags_of(session.user),
                         **({'admin': True, 'signups': len(site.database.accounts('pending'))} if site.signup_open and session.user == site.settings.signup.admin else {})})


async def status_api(request: Request) -> Response:
    """도구 상태: 모델, 자료 서버마다 붙어 있는지와 쓸 수 있는 도구, 아침 자료 갱신의 결과."""
    site = site_of(request)
    session = site.guard.api_guard(request, write=False)
    if isinstance(session, Response):
        return session
    if site.runner is None and site.hub.servers and time.monotonic() - site.refreshed > 15 and not site.checking.locked():
        async with site.checking:                    # 화면을 열 때 다시 붙어 본다(연달아 열어도 15초에 한 번)
            try:
                await site.hub.refresh()
                site.refreshed = time.monotonic()
            except Exception:
                log.exception('MCP 서버 목록을 받지 못했습니다')
    offered: dict[str, list[str]] = {}
    for tool in site.hub.tools.values():
        offered.setdefault(tool.server.name, []).append(tool.name)
    return JSONResponse({'model': {'name': site.settings.llm.model, 'ok': site.model_ok},
                         'servers': [{'name': server.name, 'ok': server.name not in site.hub.unavailable, 'tools': offered.get(server.name, [])}
                                     for server in site.hub.servers],
                         'local': [*LOCAL_TOOLS, *([sweep.NAME] if sweep.available(site.hub) else [])],
                         'refresh': refresh_report(site.briefing.refresh_status)})


ROUTES = [Route('/api/status', status_api),
          Route('/', index),
          Route('/static/{name}', static),
          Route('/login', login_page),
          Route('/login', login, methods=['POST']),
          Route('/logout', logout, methods=['POST']),
          Route('/api/me', me)]
