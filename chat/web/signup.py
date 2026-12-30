"""회원가입 신청(/signup): 메일 주소를 확인하고 신청을 받아 둔다. 등록은 관리자가 한다(admin.py)."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import time

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .. import mailer
from ..auth import hash_password
from . import guard, members
from .guard import API_HEADER, API_HEADER_VALUE
from .members import CODE_SECONDS, MIN_PASSWORD, SIGNUP_EMAIL, SIGNUP_NAME
from .pages import STATIC
from .site import site_of

log = logging.getLogger('rnd-chat')

SIGNUP_TRIES = 30                # 한 접속 주소가 한 시간에 가입 요청을 보낼 수 있는 수(있는 아이디를 캐내지 못하게)


async def signup_page(request: Request) -> Response:
    site = site_of(request)
    if not site.signup_open:
        return Response('not found', status_code=404)
    # 로그인돼 있어도 이 화면은 그대로 보인다(본 화면으로 보내면 "회원가입을 눌렀더니 로그인됐다"로 보인다)
    return Response((STATIC / 'signup.html').read_bytes(), media_type='text/html; charset=utf-8')


async def signup_api(request: Request) -> Response:
    site = site_of(request)
    if not site.signup_open:
        return JSONResponse({'error': '없는 주소입니다.'}, status_code=404)
    if not (guard.same_origin(request) and request.headers.get(API_HEADER) == API_HEADER_VALUE):
        return JSONResponse({'error': '요청을 확인하지 못했습니다.'}, status_code=403)
    declared = request.headers.get('content-length') or ''
    if not declared.isdigit() or int(declared) > 4096:   # 로그인하지 않은 사람이 보내는 요청이라 본문을 읽기 전에 크기를 본다
        return JSONResponse({'error': '요청이 너무 큽니다.'}, status_code=413)
    try:
        body = json.loads(await request.body())
        name, email, password, code = (str(body.get(key) or '') for key in ('username', 'email', 'password', 'code'))
    except (ValueError, AttributeError):
        return JSONResponse({'error': '요청을 읽지 못했습니다.'}, status_code=400)
    name, email, code = name.strip(), email.strip(), code.strip()
    now, ip, origin_key = time.time(), site.guard.client_ip(request), site.guard.limit_key(request)
    tried = [moment for moment in site.signup_tries.get(origin_key, []) if now - moment < 3600]
    if len(site.signup_tries) > 5000:
        site.signup_tries.clear()
    if len(tried) >= SIGNUP_TRIES:                       # 아이디를 바꿔 가며 있는 계정을 캐내거나 확인 코드를 맞혀 보지 못하게
        return JSONResponse({'error': '요청이 많습니다. 잠시 뒤 다시 해 주세요.'}, status_code=429)
    site.signup_tries[origin_key] = tried + [now]
    for key in [key for key, entry in site.signup_waiting.items() if entry['until'] < now]:
        site.signup_waiting.pop(key, None)
    if code:                                             # 둘째 걸음: 메일로 받은 확인 코드
        entry = site.signup_waiting.get(name.casefold())
        if entry is None or entry['tries'] >= 5:
            site.signup_waiting.pop(name.casefold(), None)
            return JSONResponse({'error': '확인 코드가 만료되었습니다. 처음부터 다시 신청해 주세요.', 'field': 'code', 'expired': True}, status_code=400)
        if not hmac.compare_digest(hashlib.sha256(code.encode()).hexdigest(), entry['digest']):
            entry['tries'] += 1
            return JSONResponse({'error': '확인 코드가 맞지 않습니다.', 'field': 'code'}, status_code=400)
        site.signup_waiting.pop(name.casefold(), None)
        return members.register(site, entry, now, ip)
    if not SIGNUP_NAME.fullmatch(name):
        return JSONResponse({'error': '아이디는 한글·영문·숫자로 2~32자입니다( . _ - 도 쓸 수 있습니다).', 'field': 'username'}, status_code=400)
    if len(email) > 120 or not SIGNUP_EMAIL.fullmatch(email):
        return JSONResponse({'error': '메일 주소를 확인해 주세요.', 'field': 'email'}, status_code=400)
    if not MIN_PASSWORD <= len(password) <= 256 or password.casefold() == name.casefold():
        return JSONResponse({'error': f'비밀번호는 {MIN_PASSWORD}자 이상이고 아이디와 달라야 합니다.', 'field': 'password'}, status_code=400)
    known = site.database.accounts()
    if site.users.taken(name) or name.casefold() in {account['name'].casefold() for account in known}:
        return JSONResponse({'error': '이미 쓰이고 있는 아이디입니다.', 'field': 'username'}, status_code=409)
    pending = site.signup_waiting.get(name.casefold())
    if pending is not None and pending['until'] > now and pending.get('ip') != origin_key and pending.get('email', '').casefold() != email.casefold():
        return JSONResponse({'error': '이미 확인을 기다리는 아이디입니다. 잠시 뒤 다시 시도해 주세요.', 'field': 'username'}, status_code=409)
    # 여기부터는 비밀번호 해시 계산(무겁다)과 메일이 따르므로 받는 수를 묶는다
    site.signup_times[:] = [moment for moment in site.signup_times if now - moment < 3600]
    mine = [moment for moment in site.signup_times_by.get(origin_key, []) if now - moment < 3600]
    if len(site.signup_times_by) > 5000:
        site.signup_times_by.clear()
    waiting = sum(account['status'] == 'pending' for account in known)
    if len(site.signup_times) >= site.settings.signup.per_hour or len(mine) >= max(1, site.settings.signup.per_hour // 2) or waiting >= site.settings.signup.max_pending:
        log.warning('signup refused (limit) ip=%s waiting=%d', ip, waiting)
        return JSONResponse({'error': '지금은 신청을 받을 수 없습니다. 잠시 뒤 다시 해 보거나 관리자에게 문의해 주세요.'}, status_code=429)
    site.signup_times.append(now)
    site.signup_times_by[origin_key] = mine + [now]
    hashed = await site.guard.hashed_check(lambda: hash_password(password))
    if hashed is None:
        return JSONResponse({'error': '지금은 신청을 받을 수 없습니다. 잠시 뒤 다시 해 보세요.'}, status_code=429)
    entry = {'name': name, 'email': email, 'hash': hashed, 'tries': 0, 'until': now + CODE_SECONDS, 'ip': origin_key}
    if not site.settings.mail.username:                  # 메일을 보낼 수 없는 서버: 주소를 확인하지 못한 채 신청을 받는다
        return members.register(site, entry, now, ip, verified=False)
    # 메일 주소가 신청한 사람의 것인지 먼저 확인한다. 확인되기 전에는 저장소에도 남기지 않고 관리자에게도 알리지 않는다.
    # 같은 아이디로 다시 신청하면 앞의 것을 덮어쓴다(주소를 잘못 적어 되돌아온 사람).
    sent = f'{secrets.randbelow(10 ** 6):06d}'
    site.signup_waiting[name.casefold()] = {**entry, 'digest': hashlib.sha256(sent.encode()).hexdigest()}
    log.info('signup code sent name=%r ip=%s', name, ip)
    page, plain = mailer.notice('메일 주소 확인', [('확인 코드', sent), ('아이디', name), ('유효 시간', f'{CODE_SECONDS // 60}분')], '', '')
    return JSONResponse({'ok': True, 'verify': True}, background=members.notice_task(site, email, f'가입 확인 코드 {sent}', page, plain))


ROUTES = [Route('/signup', signup_page),
          Route('/api/signup', signup_api, methods=['POST'])]
