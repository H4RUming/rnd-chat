"""패스키(/api/passkey): 기기(맥 키체인, 휴대폰)에 둔 열쇠로 비밀번호 없이 들어온다."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import struct
import time

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import account, guard
from .guard import browser_name
from .members import PASSKEY_SECONDS
from .site import Site, site_of

log = logging.getLogger('rnd-chat')


def passkey_token(site: Site, challenge: bytes, until: float) -> str:
    body = challenge + struct.pack('>d', until)
    return base64.urlsafe_b64encode(body + hmac.new(site.passkey_secret, body, hashlib.sha256).digest()).rstrip(b'=').decode()


def passkey_challenge(site: Site, token: str, now: float) -> bytes:
    """내준 확인 값이 맞고, 아직 유효하고, 로그인에 쓰이지 않았으면 그 challenge. 아니면 빈 값."""
    try:
        raw = base64.urlsafe_b64decode(token + '=' * (-len(token) % 4)) if len(token) < 400 else b''
    except (ValueError, TypeError):
        return b''
    body, mark = raw[:-32], raw[-32:]
    if len(body) < 24 or not hmac.compare_digest(mark, hmac.new(site.passkey_secret, body, hashlib.sha256).digest()):
        return b''
    if struct.unpack('>d', body[-8:])[0] < now or token in site.passkey_used:
        return b''
    return body[:-8]


async def passkey_api(request: Request) -> Response:
    """등록(로그인한 사람): step=options → step=finish. 로그인(아무나): step=login_options → step=login."""
    site = site_of(request)
    import webauthn
    from webauthn.helpers import bytes_to_base64url
    from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor, ResidentKeyRequirement,
                                          UserVerificationRequirement)
    if site.database is None:
        return JSONResponse({'error': '패스키를 둘 곳이 없습니다.'}, status_code=404)
    refused = guard.guest_api(request, limit=16384)
    if refused:
        return refused
    try:
        body = json.loads(await request.body())
        step = str(body.get('step') or '')
    except (ValueError, AttributeError):
        return JSONResponse({'error': '요청을 읽지 못했습니다.'}, status_code=400)
    rp_id, origin = guard.relying_party(request)
    now, ip, origin_key = time.time(), site.guard.client_ip(request), site.guard.limit_key(request)
    if step in ('login_options', 'login'):
        if site.ip_throttle.locked_for(origin_key):
            return JSONResponse({'error': '로그인 시도가 많아 잠시 잠겼습니다.'}, status_code=429)
        if step == 'login_options':
            options = webauthn.generate_authentication_options(rp_id=rp_id, challenge=secrets.token_bytes(32),
                                                               user_verification=UserVerificationRequirement.REQUIRED)
            return JSONResponse({'token': passkey_token(site, options.challenge, now + PASSKEY_SECONDS), 'options': json.loads(webauthn.options_to_json(options))})
        token = str(body.get('token') or '')
        challenge = passkey_challenge(site, token, now)
        credential = body.get('credential') if isinstance(body.get('credential'), dict) else {}
        stored = site.database.passkey(str(credential.get('id') or ''))
        try:
            if not challenge or stored is None or not site.users.known(stored['user']):
                raise ValueError('unknown')
            checked = webauthn.verify_authentication_response(credential=credential, expected_challenge=challenge, expected_rp_id=rp_id,
                                                              expected_origin=origin, credential_public_key=stored['public_key'],
                                                              credential_current_sign_count=stored['sign_count'], require_user_verification=True)
        except Exception as exc:
            site.ip_throttle.failure(origin_key)
            log.warning('passkey login failed ip=%s: %s', ip, type(exc).__name__)
            return JSONResponse({'error': '패스키를 확인하지 못했습니다.'}, status_code=400)
        for spent in [spent for spent, until in site.passkey_used.items() if until < now]:
            site.passkey_used.pop(spent, None)
        site.passkey_used[token] = now + PASSKEY_SECONDS
        site.database.used_passkey(stored['id'], checked.new_sign_count, now)
        log.info('login ok (passkey) user=%s ip=%s', stored['user'], ip)
        site.guard.record_visit(stored['user'], request, force=True)
        return site.guard.signed_in(JSONResponse({'ok': True}), stored['user'], request)
    session = site.guard.current(request)
    if session is None:
        return JSONResponse({'error': '로그인이 필요합니다.'}, status_code=401)
    user = session.user
    if step == 'options':
        if len(site.database.passkeys(user)) >= 10:
            return JSONResponse({'error': '패스키는 10개까지 둘 수 있습니다.'}, status_code=400)
        options = webauthn.generate_registration_options(
            rp_id=rp_id, rp_name='R&D 검색', user_name=user, user_id=hashlib.sha256(f'rnd-chat user {user}'.encode()).digest()[:16],
            authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.REQUIRED,
                                                                   user_verification=UserVerificationRequirement.REQUIRED),
            exclude_credentials=[PublicKeyCredentialDescriptor(id=webauthn.base64url_to_bytes(key['id'])) for key in site.database.passkeys(user)])
        session.data['passkey'] = (options.challenge, now + PASSKEY_SECONDS)
        return JSONResponse({'options': json.loads(webauthn.options_to_json(options))})
    if step == 'finish':
        challenge, until = session.data.pop('passkey', (b'', 0.0))
        try:
            if not challenge or until < now:
                raise ValueError('expired')
            checked = webauthn.verify_registration_response(credential=body.get('credential'), expected_challenge=challenge, expected_rp_id=rp_id,
                                                            expected_origin=origin, require_user_verification=True)
        except Exception as exc:
            log.warning('passkey register failed user=%s: %s', user, type(exc).__name__)
            return JSONResponse({'error': '패스키를 등록하지 못했습니다. 다시 해 보세요.'}, status_code=400)
        if site.database.passkey(bytes_to_base64url(checked.credential_id)) is not None:      # 이미 있는 패스키(남의 것을 덮어쓰지 못하게)
            return JSONResponse({'error': '이미 등록된 패스키입니다.'}, status_code=409)
        label = str(body.get('name') or '').strip()[:40] or browser_name(request.headers.get('user-agent', ''))
        site.database.add_passkey(bytes_to_base64url(checked.credential_id), user, checked.credential_public_key, checked.sign_count, label, now)
        log.info('passkey added user=%s name=%r', user, label)
        return JSONResponse(account.account_info(site, user))
    return JSONResponse({'error': '할 수 없는 요청입니다.'}, status_code=400)


ROUTES = [Route('/api/passkey', passkey_api, methods=['POST'])]
