"""접근 통제: 세션, 같은 출처 확인, 로그인 한도, 보안 머리말, 접속 기록.

화면·API 함수는 `site.guard.current(request)`(화면) 또는 `site.guard.api_guard(request, write=…)`(API)를 가장 먼저 부른다.
로그인하지 않은 사람이 부르는 API(재설정, 패스키 로그인)는 `guest_api` 로 출처와 크기를 먼저 본다.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import ipaddress
import json
import time
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..auth import Session
if TYPE_CHECKING:
    from .site import Site


COOKIE = 'rnd_session'
API_HEADER, API_HEADER_VALUE = 'x-requested-with', 'rnd-chat'
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; "
       "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
GUEST_FORM = 4096                # 로그인 폼 본문의 상한(로그인하지 않은 사람이 보내므로 읽기 전에 크기를 본다)
HASHING, HASH_WAITING = 2, 20    # 비밀번호 해시를 동시에 계산하는 수, 그 차례를 기다리게 두는 요청 수(넘으면 바로 거절)
LOOPBACK = ('127.0.0.1', '::1', '::ffff:127.0.0.1')
KEEP_VISIT_DAYS = 90             # 접속 기록(IP·위치)을 두는 날 수
VISIT_EVERY = 600.0              # 같은 계정·같은 IP 의 접속을 기록에 고쳐 적는 간격(초)
JSON_LIMIT = 262144              # 로그인한 API 의 JSON 본문 상한(256KB)


def browser_name(text: str) -> str:
    """브라우저 정보를 "Mac · Chrome" 처럼 줄인다(관리 화면에 보이는 정도만)."""
    low = text.lower()
    system = next((name for key, name in (('iphone', 'iPhone'), ('ipad', 'iPad'), ('android', 'Android'), ('windows', 'Windows'),
                                          ('mac os', 'Mac'), ('cros', 'ChromeOS'), ('linux', 'Linux')) if key in low), '')
    browser = next((name for key, name in (('whale', 'Whale'), ('edg/', 'Edge'), ('samsungbrowser', 'Samsung'), ('firefox', 'Firefox'),
                                           ('chrome', 'Chrome'), ('safari', 'Safari')) if key in low), '')
    return ' · '.join(part for part in (system, browser) if part) or text[:40]


class SecurityHeaders:
    """모든 응답에 보안 헤더를 붙이는 ASGI 미들웨어(스트리밍 응답도 그대로 흘려보낸다)."""

    def __init__(self, app, trust_forwarded: bool = False):
        self.app, self.trust_forwarded = app, trust_forwarded

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        peer = (scope.get('client') or ('',))[0]
        # x-forwarded-proto 는 trust_forwarded 를 켜고 같은 장비의 터널(127.0.0.1)에서 온 연결에서만 믿는다
        forwarded = self.trust_forwarded and peer in LOOPBACK and dict(scope['headers']).get(b'x-forwarded-proto') == b'https'
        https = scope.get('scheme') == 'https' or forwarded

        async def wrapped(message):
            if message['type'] == 'http.response.start':
                headers = [(name, value) for name, value in message.get('headers', []) if name.lower() != b'server']
                present = {name.lower() for name, _ in headers}
                extra = {b'content-security-policy': CSP.encode(), b'x-content-type-options': b'nosniff', b'x-frame-options': b'DENY',
                         # no-referrer 로 두면 브라우저가 같은 사이트의 폼 전송에도 Origin: null 을 보내 로그인이 막힌다(실측)
                         b'referrer-policy': b'same-origin', b'permissions-policy': b'camera=(), microphone=(), geolocation=()',
                         b'cache-control': b'no-store, no-transform'}       # no-transform: 앞단(Cloudflare)이 화면에 스크립트를 끼워 넣지 못하게
                if https:                # https 에서만 뜻이 있다(http 에서는 브라우저가 무시하고 경고를 낸다)
                    extra[b'cross-origin-opener-policy'] = b'same-origin'
                if forwarded:
                    # HSTS 는 공개 도메인(터널 뒤)에만 붙인다. 내부망 이름에 붙이면 그 이름의 다른 포트(http 서비스)까지
                    # 브라우저가 https 로 바꿔 버린다.
                    extra[b'strict-transport-security'] = b'max-age=31536000'
                message = {**message, 'headers': headers + [(name, value) for name, value in extra.items() if name not in present]}
            await send(message)
        await self.app(scope, receive, wrapped)


class Guard:
    """누가 보낸 요청인지 가리고, 너무 잦은 요청을 막는다."""

    def __init__(self, site: Site):
        self.site, self.database, self.sessions = site, site.database, site.sessions
        self.hashing, self.hash_waiting = asyncio.Semaphore(HASHING), 0      # 비밀번호 해시 계산의 자리와, 자리를 기다리는 요청 수
        self.recorded: dict[tuple[str, str], float] = {}                     # (계정, IP) → 접속을 마지막으로 적은 때
        self.pruned_day = ''                                                 # 오래된 접속 기록을 마지막으로 지운 날

    def client_ip(self, request: Request) -> str:
        # CF-Connecting-IP 는 같은 장비의 터널(cloudflared)이 넘겨준 연결에서만 믿는다. 내부망에서 이 포트로 바로 온 요청이
        # 그 헤더를 지어내 잠금을 피하거나 접속 기록을 속이지 못하게 한다.
        peer = request.client.host if request.client else 'unknown'
        if self.site.settings.web.trust_forwarded and peer in LOOPBACK and request.headers.get('cf-connecting-ip'):
            return request.headers['cf-connecting-ip'][:64]
        return peer

    def limit_key(self, request: Request) -> str:
        """잠금·한도를 세는 열쇠. IPv6 는 앞 64비트로 묶는다(한 사람이 주소를 바꿔 가며 한도를 피하지 못하게)."""
        ip = self.client_ip(request)
        try:
            address = ipaddress.ip_address(ip)
        except ValueError:
            return ip
        if address.version == 4:
            return str(address)
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return f'{ipaddress.ip_network(f"{address}/64", strict=False).network_address}/64'

    async def hashed_check(self, check: Callable[[], Any]) -> Any:
        """비밀번호 해시 계산(한 번에 0.1초, 32MB)을 다른 요청을 막지 않게 따로 돌린다. 한꺼번에 몰리면 None(거절)을 돌려준다."""
        if self.hash_waiting >= HASH_WAITING:
            return None
        self.hash_waiting += 1
        try:
            async with self.hashing:
                return await asyncio.to_thread(check)
        finally:
            self.hash_waiting -= 1

    def current(self, request: Request) -> Session | None:
        session = self.sessions.get(request.cookies.get(COOKIE))
        if session is not None:
            self.record_visit(session.user, request)
        return session

    def record_visit(self, user: str, request: Request, force: bool = False) -> None:
        if self.database is None:
            return
        ip, now = self.client_ip(request), time.time()
        if not force and now - self.recorded.get((user, ip), 0.0) < VISIT_EVERY:
            return
        if len(self.recorded) > 20000:
            self.recorded.clear()
        self.recorded[(user, ip)] = now
        day = datetime.now().strftime('%Y-%m-%d')
        try:
            place = self.site.places(ip)
        except Exception:                            # 위치 DB 가 깨져도 접속은 막지 않는다
            place = ''
        self.database.visit(user, day, ip, place, browser_name(request.headers.get('user-agent', '')), now)
        if self.pruned_day != day:
            self.pruned_day = day
            self.database.forget_visits((datetime.now() - timedelta(days=KEEP_VISIT_DAYS)).strftime('%Y-%m-%d'))

    def api_guard(self, request: Request, write: bool) -> Session | Response:
        session = self.current(request)
        if session is None:
            return JSONResponse({'error': '로그인이 필요합니다.'}, status_code=401)
        if write and not (same_origin(request) and request.headers.get(API_HEADER) == API_HEADER_VALUE):
            return JSONResponse({'error': '요청을 확인하지 못했습니다.'}, status_code=403)
        return session

    def signed_in(self, response: Response, name: str, request: Request) -> Response:
        response.set_cookie(COOKIE, self.sessions.create(name, self.site.users.stamp(name)), max_age=int(self.sessions.lifetime), httponly=True, samesite='strict',
                            secure=is_https(request), path='/')
        return response


def _trusted_forwarded_https(request: Request) -> bool:
    site = getattr(getattr(request.app, 'state', None), 'site', None)
    trust = bool(site and site.settings.web.trust_forwarded)
    peer = request.client.host if request.client else ''
    return trust and peer in LOOPBACK and request.headers.get('x-forwarded-proto') == 'https'


def is_https(request: Request) -> bool:
    return request.url.scheme == 'https' or _trusted_forwarded_https(request)


def same_origin(request: Request) -> bool:
    origin = request.headers.get('origin')
    if not origin:
        return False
    parsed = urlsplit(origin)
    expected = 'https' if is_https(request) else 'http'
    return parsed.scheme.lower() == expected and parsed.netloc.lower() == (request.headers.get('host') or '').lower()


async def read_json(request: Request, limit: int = JSON_LIMIT, allow_empty: bool = False) -> tuple[Any, Response | None]:
    """요청 본문을 limit 바이트까지만 읽어 JSON 으로 푼다. 넘으면 (None, 413), JSON 이 아니면 (None, 400)."""
    declared = request.headers.get('content-length') or ''
    if declared.isdigit() and int(declared) > limit:
        return None, JSONResponse({'error': '요청이 너무 큽니다.'}, status_code=413)
    chunks, total = [], 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            return None, JSONResponse({'error': '요청이 너무 큽니다.'}, status_code=413)
        chunks.append(chunk)
    raw = b''.join(chunks)
    if not raw and allow_empty:
        return {}, None
    try:
        return json.loads(raw), None
    except ValueError:
        return None, JSONResponse({'error': '요청을 읽지 못했습니다.'}, status_code=400)


# ── 패스키: 기기(맥 키체인, 휴대폰)에 둔 열쇠로 비밀번호 없이 들어온다 ──
def relying_party(request: Request) -> tuple[str, str]:
    """(rp_id, origin). 브라우저가 지금 열고 있는 주소 그대로다(공개 도메인에서 등록한 패스키는 그 도메인에서만 쓰인다)."""
    host = (request.headers.get('host') or 'localhost').lower()
    return host.rsplit(':', 1)[0] if not host.startswith('[') else host, f'{"https" if is_https(request) else "http"}://{host}'


def guest_api(request: Request, limit: int = 8192) -> Response | None:
    if not (same_origin(request) and request.headers.get(API_HEADER) == API_HEADER_VALUE):
        return JSONResponse({'error': '요청을 확인하지 못했습니다.'}, status_code=403)
    declared = request.headers.get('content-length') or ''
    if not declared.isdigit() or int(declared) > limit:
        return JSONResponse({'error': '요청이 너무 큽니다.'}, status_code=413)
    return None
