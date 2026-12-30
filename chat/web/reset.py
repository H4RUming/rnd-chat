"""비밀번호 찾기(/reset): 등록된 메일로 재설정 링크를 보내고, 그 링크로 새 비밀번호를 받는다."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .. import configfile
from ..auth import hash_password
from . import guard, members
from .pages import STATIC
from .site import site_of

log = logging.getLogger('rnd-chat')

RESETS_PER_ACCOUNT, RESETS_PER_HOUR = 3, 30      # 재설정 메일: 한 계정에 한 시간에 보내는 수, 전체가 한 시간에 보내는 수


# ── 비밀번호 찾기: 등록된 메일로 재설정 링크를 보낸다 ──
async def reset_page(request: Request) -> Response:
    site = site_of(request)
    if not members.resettable(site):
        return Response('not found', status_code=404)
    return Response((STATIC / 'reset.html').read_bytes(), media_type='text/html; charset=utf-8')


async def reset_api(request: Request) -> Response:
    site = site_of(request)
    if not members.resettable(site):
        return JSONResponse({'error': '없는 주소입니다.'}, status_code=404)
    refused = guard.guest_api(request, limit=2048)
    if refused:
        return refused
    try:
        body = json.loads(await request.body())
        if not isinstance(body, dict):
            raise ValueError
    except ValueError:
        return JSONResponse({'error': '요청을 읽지 못했습니다.'}, status_code=400)
    now, ip, origin_key = time.time(), site.guard.client_ip(request), site.guard.limit_key(request)
    if body.get('token'):                                # 링크를 받아 새 비밀번호를 정한다
        entry = site.reset_tokens.get(hashlib.sha256(str(body['token']).encode()).hexdigest())
        if not entry or entry['until'] < now or not site.users.known(entry['user']) or not members.resettable(site, entry['user']):
            return JSONResponse({'error': '링크가 만료되었습니다. 비밀번호 찾기를 다시 해 주세요.'}, status_code=400)
        password = str(body.get('password') or '')
        problem = members.password_problem(entry['user'], password)
        if problem:
            return JSONResponse({'error': problem, 'field': 'password'}, status_code=400)
        try:
            members.save_password(site, entry['user'], await asyncio.to_thread(hash_password, password))
        except configfile.ConfigError as exc:
            return JSONResponse({'error': f'설정 파일을 고치지 못했습니다: {exc}'}, status_code=500)
        log.info('password reset user=%s ip=%s', entry['user'], ip)
        return JSONResponse({'ok': True})
    asked = [moment for moment in site.reset_requests.get(origin_key, []) if now - moment < 3600]
    if len(site.reset_requests) > 5000:
        site.reset_requests.clear()
    if len(asked) >= 5:
        return JSONResponse({'error': '요청이 많습니다. 잠시 뒤 다시 해 주세요.'}, status_code=429)
    site.reset_requests[origin_key] = asked + [now]
    wanted = str(body.get('name') or '').strip()[:120]
    user = next((name for name in site.users.names if wanted and (name == wanted or site.emails.get(name, '').casefold() == wanted.casefold())), None)
    told = None
    if user is not None and members.resettable(site, user):
        # 접속 주소를 바꿔 가며 한 사람에게 메일을 쏟아붓거나 보내는 계정의 하루 한도를 바닥내지 못하게, 계정별·전체로도 묶는다.
        # 넘어도 답은 같다(계정이 있는지 드러나지 않게).
        mine = [moment for moment in site.reset_mails.get(user, []) if now - moment < 3600]
        site.reset_mails_all[:] = [moment for moment in site.reset_mails_all if now - moment < 3600]
        if len(mine) >= RESETS_PER_ACCOUNT or len(site.reset_mails_all) >= RESETS_PER_HOUR:
            log.warning('password reset mail held back (limit) user=%s ip=%s', user, ip)
        else:
            site.reset_mails[user] = mine + [now]
            site.reset_mails_all.append(now)
            told = members.reset_link(site, user, request)
            log.info('password reset asked user=%s ip=%s', user, ip)
    return JSONResponse({'ok': True}, background=told)     # 계정이 있든 없든 같은 답(있는 아이디를 캐내지 못하게)


ROUTES = [Route('/reset', reset_page),
          Route('/api/reset', reset_api, methods=['POST'])]
