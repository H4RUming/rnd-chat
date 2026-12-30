"""계정 설정(/api/account): 메일 주소, 메일 받기, 비밀번호, 패스키 목록, 계정 지우기."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
import time
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .. import configfile, mailer
from ..auth import hash_password
from . import guard, members
from .guard import COOKIE
from .members import CODE_SECONDS, SIGNUP_EMAIL
from .site import Site, site_of

log = logging.getLogger('rnd-chat')


def account_info(site: Site, user: str) -> dict[str, Any]:
    entry = members.registered(site, user)
    keys = site.database.passkeys(user) if site.database is not None else []
    return {'name': user, 'email': site.emails.get(user, ''), 'verified': user in site.users.configured or bool(entry and entry.get('verified')),
            'configured': user in site.users.configured, 'mail': not (site.database is not None and site.profiles.read(user).get('mail_off')),
            'mail_ready': bool(site.settings.mail.username), 'passkey_only': user in site.users.passkey_only,
            'passkeys': [{'id': key['id'], 'name': key['name'], 'created': key['created'], 'used': key['used']} for key in keys],
            'deletable': user not in site.users.configured and entry is not None, 'pending_email': (site.email_codes.get(user) or {}).get('email', '')}


async def account_api(request: Request) -> Response:
    site = site_of(request)
    session = site.guard.api_guard(request, write=request.method != 'GET')
    if isinstance(session, Response):
        return session
    user = session.user
    if request.method == 'GET':
        return JSONResponse(account_info(site, user))
    body, refused = await guard.read_json(request)
    if refused:
        return refused
    if not isinstance(body, dict):
        return JSONResponse({'error': '요청을 읽지 못했습니다.'}, status_code=400)
    action = str(body.get('action') or '')
    now = time.time()

    async def confirm(password: str) -> Response | None:
        """비밀번호를 다시 묻는 일. 틀리는 수를 로그인과 같은 한도로 센다."""
        key = f'confirm:{user}'
        matched = None if site.throttle.locked_for(key) else await site.guard.hashed_check(lambda: site.users.matches(user, password))
        if matched is None:
            return JSONResponse({'error': '여러 번 틀려 잠시 잠겼습니다. 잠시 뒤 다시 해 보세요.'}, status_code=429)
        if not matched:
            site.throttle.failure(key)
            return JSONResponse({'error': '지금 비밀번호가 맞지 않습니다.', 'field': 'current'}, status_code=400)
        site.throttle.success(key)
        return None
    try:
        if action == 'password':
            current_password, password = str(body.get('current') or ''), str(body.get('password') or '')
            refused = await confirm(current_password)
            if refused:
                return refused
            problem = members.password_problem(user, password) or ('지금 비밀번호와 달라야 합니다.' if password == current_password else '')
            if problem:
                return JSONResponse({'error': problem, 'field': 'password'}, status_code=400)
            members.save_password(site, user, await asyncio.to_thread(hash_password, password))
            log.info('password changed user=%s', user)
            return site.guard.signed_in(JSONResponse(account_info(site, user)), user, request)
        if action == 'email_code':
            address = str(body.get('email') or '').strip()
            if len(address) > 120 or not SIGNUP_EMAIL.fullmatch(address):
                return JSONResponse({'error': '메일 주소를 확인해 주세요.', 'field': 'email'}, status_code=400)
            if address.casefold() == site.emails.get(user, '').casefold():
                return JSONResponse({'error': '지금 쓰는 주소와 같습니다.', 'field': 'email'}, status_code=400)
            if not site.settings.mail.username:
                return JSONResponse({'error': '메일을 보낼 설정이 없어 주소를 확인할 수 없습니다.'}, status_code=400)
            sent = [moment for moment in (site.email_codes.get(user) or {}).get('sent', []) if now - moment < 3600]
            if sent and now - sent[-1] < 60 or len(sent) >= 5:
                return JSONResponse({'error': '확인 코드를 방금 보냈습니다. 잠시 뒤 다시 보내 주세요.'}, status_code=429)
            code = f'{secrets.randbelow(10 ** 6):06d}'
            site.email_codes[user] = {'email': address, 'digest': hashlib.sha256(code.encode()).hexdigest(), 'until': now + CODE_SECONDS, 'tries': 0, 'sent': sent + [now]}
            page, plain = mailer.notice('메일 주소 확인', [('확인 코드', code), ('아이디', user)], '', '')
            return JSONResponse(account_info(site, user), background=members.notice_task(site, address, f'확인 코드 {code}', page, plain))
        if action == 'email_confirm':
            entry, code = site.email_codes.get(user) or {}, str(body.get('code') or '').strip()
            if not entry.get('digest') or now > entry['until'] or entry['tries'] >= 5:
                if entry:                                    # 코드는 버리되 보낸 기록은 남긴다(다시 보내는 한도가 풀리지 않게)
                    site.email_codes[user] = {'sent': entry.get('sent', [])}
                return JSONResponse({'error': '확인 코드가 만료되었습니다. 다시 보내 주세요.', 'field': 'code'}, status_code=400)
            if not hmac.compare_digest(hashlib.sha256(code.encode()).hexdigest(), entry['digest']):
                entry['tries'] += 1
                return JSONResponse({'error': '확인 코드가 맞지 않습니다.', 'field': 'code'}, status_code=400)
            site.email_codes[user] = {'sent': entry.get('sent', [])}
            members.save_email(site, user, entry['email'])
            log.info('email changed user=%s', user)
            return JSONResponse(account_info(site, user))
        if action == 'mail' and site.database is not None:
            site.profiles.save(user, mail_off=body.get('on') is False)
            return JSONResponse(account_info(site, user))
        if action == 'passkey_remove' and site.database is not None:
            if not site.database.delete_passkey(user, str(body.get('id') or '')):
                return JSONResponse({'error': '그 패스키를 찾지 못했습니다.'}, status_code=404)
            if user in site.users.passkey_only and not site.database.passkeys(user):      # 마지막 패스키를 지우면 비밀번호 로그인을 되살린다(들어올 길이 없어지지 않게)
                members.write_config(site, user, {'passkey_only': None})
                site.users.passkey_only.discard(user)
            return JSONResponse(account_info(site, user))
        if action == 'passkey_rename' and site.database is not None:
            label = ' '.join(str(body.get('name') or '').split())
            if not 1 <= len(label) <= 40:
                return JSONResponse({'error': '이름은 1~40자여야 합니다.', 'field': 'name'}, status_code=400)
            if not site.database.rename_passkey(user, str(body.get('id') or ''), label):
                return JSONResponse({'error': '그 패스키를 찾지 못했습니다.'}, status_code=404)
            return JSONResponse(account_info(site, user))
        if action == 'passkey_only' and user in site.users.configured and site.database is not None:
            on = body.get('on') is True
            if on and not site.database.passkeys(user):
                return JSONResponse({'error': '먼저 패스키를 등록해 주세요.'}, status_code=400)
            members.write_config(site, user, {'passkey_only': True if on else None})
            (site.users.passkey_only.add if on else site.users.passkey_only.discard)(user)
            log.info('passkey_only=%s user=%s', on, user)
            return JSONResponse(account_info(site, user))
        if action == 'delete' and user not in site.users.configured and members.registered(site, user) is not None:
            refused = await confirm(str(body.get('password') or ''))
            if refused:
                return refused
            members.remove_account(site, user)
            log.info('account deleted by owner user=%s', user)
            response = JSONResponse({'ok': True})
            response.delete_cookie(COOKIE, path='/')
            return response
    except configfile.ConfigError as exc:
        log.error('config write failed user=%s: %s', user, exc)
        return JSONResponse({'error': f'설정 파일을 고치지 못했습니다: {exc}'}, status_code=500)
    return JSONResponse({'error': '할 수 없는 요청입니다.'}, status_code=400)


ROUTES = [Route('/api/account', account_api, methods=['GET', 'POST'])]
