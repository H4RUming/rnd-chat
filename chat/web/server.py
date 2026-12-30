"""서버 조립과 실행: 화면마다 있는 ROUTES 를 모아 앱을 만들고(create_app), 뜰 때와 내려갈 때 할 일을 한다(lifespan)."""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
from pathlib import Path
import sys

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ..auth import Sessions, Throttle, Users
from ..settings import Settings
from ..tools import Hub
from . import account, admin, assistant, chatting, daily_page, documents, jobs, pages, passkeys, profile_api, reset, rfp, signup
from .guard import SecurityHeaders
from .site import Runner, Site

log = logging.getLogger('rnd-chat')

SCREENS = (pages, signup, reset, passkeys, account, admin, profile_api, assistant, chatting, documents, daily_page, rfp)      # 화면을 더하면 여기에도 적는다
TICK_SECONDS = 30                # 맡긴 일에 할 때가 된 것이 있는지 보는 간격


def create_app(settings: Settings, users: Users, runner: Runner | None = None, hub: Hub | None = None,
               sessions: Sessions | None = None, throttle: Throttle | None = None, ip_throttle: Throttle | None = None) -> Starlette:
    """웹 앱을 만든다. settings·users 말고는 시험에서 가짜로 바꿔 끼우는 것이다. 함께 쓰는 것은 app.state.site 에 있다."""
    site = Site(settings, users, runner, hub, sessions, throttle, ip_throttle)
    jobs.move_old_briefs(site)
    app = Starlette(routes=[route for screen in SCREENS for route in screen.ROUTES], lifespan=_lifespan,
                    middleware=[Middleware(SecurityHeaders, trust_forwarded=settings.web.trust_forwarded), Middleware(TrustedHostMiddleware, allowed_hosts=list(settings.web.allowed_hosts))])
    app.state.site = site
    return app


@contextlib.asynccontextmanager
async def _lifespan(app: Starlette):
    site: Site = app.state.site
    real = site.runner is None                       # 시험(가짜 runner)에서는 뒤에서 도는 일을 띄우지 않는다
    warm = asyncio.create_task(site.refresh_tools()) if real else None      # 첫 질문 전에 자료 서버 상태를 알아 둔다
    timer = asyncio.create_task(_clockwork(site)) if real and site.desk_on else None
    yield
    for pending in (warm, timer, *site.background):
        if pending and not pending.done():
            pending.cancel()
    if site.llm is not None:
        await site.llm.close()
    if site.rfp_client is not None and not site.rfp_client.is_closed:
        await site.rfp_client.aclose()


async def _clockwork(site: Site) -> None:
    """맡긴 일에 할 때가 된 것이 있는지 되풀이해 본다."""
    while True:
        try:
            await jobs.task_tick(site)
        except Exception:
            log.exception('맡긴 일 확인 중 오류')
        await asyncio.sleep(TICK_SECONDS)


def main() -> None:
    import uvicorn
    parser = argparse.ArgumentParser(description='R&D 검색 웹 채팅 서버')
    parser.add_argument('--config', type=Path, default=None)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    for noisy in ('httpx', 'mcp'):                   # 자료 서버 호출마다 한 줄씩 남기지 않는다
        logging.getLogger(noisy).setLevel(logging.WARNING)
    try:
        settings = Settings.load(args.config)
        users = Users(list(settings.users))
    except ValueError as exc:
        sys.exit(f'설정 오류: {exc}')
    if not len(users):
        sys.exit('로그인 계정이 없습니다. config.toml 에 [[users]] 를 하나 이상 넣으세요(비밀번호 해시는 python -m chat.passwd).')
    if users.plaintext:
        log.warning('비밀번호를 평문으로 적은 계정이 있습니다: %s — python -m chat.passwd 로 해시를 만들어 바꾸기를 권합니다', ', '.join(users.plaintext))
    tls = {'ssl_certfile': settings.web.tls_cert, 'ssl_keyfile': settings.web.tls_key} if settings.web.tls_cert else {}
    if settings.web.host not in ('127.0.0.1', 'localhost', '::1') and not tls:
        log.warning('[web] host 가 %s 인데 https 가 꺼져 있습니다. 같은 망의 다른 기기에서 암호화 없이(http) 접속하게 됩니다. '
                    'tls_cert / tls_key 를 설정하세요(python -m chat.tlscert).', settings.web.host)
    log.info('%s://%s:%s 에서 엽니다', 'https' if tls else 'http', settings.web.host, settings.web.port)
    uvicorn.run(create_app(settings, users), host=settings.web.host, port=settings.web.port, server_header=False,
                proxy_headers=False, log_level='info', **tls)
