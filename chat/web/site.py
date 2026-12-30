"""웹 서버 하나가 함께 쓰는 것 한 벌(Site): 설정, 저장소, 자료 서버 연결, 모델, 지금 하고 있는 일."""
from __future__ import annotations

import asyncio
from datetime import datetime
import hmac
import logging
from pathlib import Path
import secrets
import tempfile
import time
from typing import Any, Awaitable, Callable

import httpx
from starlette.requests import Request

from .. import agent, cards, files as filestore, geo, hwp, storage
from ..auth import Sessions, Throttle, Users
from ..llm import Client, LlmError
from ..settings import Settings
from ..tools import Hub
from .answers import Runs
from .conversations import Conversations
from .guard import Guard
from .profiles import Profiles

log = logging.getLogger('rnd-chat')

Runner = Callable[[list[dict[str, Any]], agent.Listener, Any], Awaitable[agent.Outcome]]


class Site:
    """화면·API 함수는 `site_of(request)` 로, 그 밖의 함수는 첫 인자로 받는다."""

    def __init__(self, settings: Settings, users: Users, runner: Runner | None = None, hub: Hub | None = None,
                 sessions: Sessions | None = None, throttle: Throttle | None = None, ip_throttle: Throttle | None = None):
        self.settings, self.users, self.briefing = settings, users, settings.briefing

        # ── 저장소: 자료 폴더가 정해져 있으면 대화를 파일에 남기고, 대화가 가리키는 파일(올린 것·만든 것)도 다시 띄울 때 지우지 않는다 ──
        self.database = storage.Database(Path(settings.data_dir) / 'chat.sqlite3') if settings.data_dir else None
        self.conversations = Conversations(self.database)
        self.checklists = cards.Checklists(self.database._connection if self.database is not None else None)      # 준비할 것 체크리스트(같은 파일의 checklists 표)
        self.store = filestore.FileStore(Path(settings.data_dir or tempfile.mkdtemp(prefix='rndchat-')) / 'files', clean=self.database is None)
        self.previews = filestore.Previews(self.store)
        self.places = geo.Places(Path(settings.data_dir) / geo.FILE if settings.data_dir else None)      # 접속 IP → 대략적 위치

        # ── 계정: 설정 파일의 계정(users)에, 가입 신청이 승인된 계정을 더한다 ──
        self.emails = {str(entry.get('name')): str(entry.get('email') or '').strip() for entry in settings.users if str(entry.get('email') or '').strip()}
        for account in (self.database.accounts('active') if self.database is not None else []):
            if not users.add(account['name'], account['password_hash']):
                log.warning('가입으로 등록된 계정 %r 은 설정의 계정과 이름이 겹쳐 쓰지 않습니다', account['name'])
            self.emails.setdefault(account['name'], account['email'])
        self.signup_open = settings.signup.enabled and self.database is not None       # 신청을 남길 곳이 있어야 받는다
        # 세션도 저장소에 남겨, 서버를 다시 띄워도 로그인이 풀리지 않게 한다(비밀번호가 바뀌었거나 없어진 계정의 세션은 버린다)
        self.sessions = sessions or Sessions(idle=settings.web.session_hours * 3600.0, store=self.database,
                                             valid=lambda user, stamp: bool(stamp) and hmac.compare_digest(stamp, users.stamp(user)))
        self.throttle = throttle or Throttle()                        # 로그인 실패의 한도(계정별)
        # 접속 IP 별 한도는 훨씬 느슨하게 둔다: 한 사무실이 같은 IP 를 쓰고, 터널 뒤에서는 모두가 한 IP 로 보일 수 있다
        self.ip_throttle = ip_throttle or Throttle(limit=self.throttle.limit * 4, lock=self.throttle.lock, max_lock=self.throttle.max_lock)
        self.guard = Guard(self)
        self.desk_on = self.briefing.enabled and self.database is not None          # 에이전트를 쓰는가(맡긴 일을 남길 곳이 있어야 한다)
        self.profiles = Profiles(self)

        # ── 모델과 자료 서버 ──
        self.runner, self.hub = runner, hub or Hub(settings.servers)
        self.run: Runner = runner or self._run_agent                  # 질문 하나를 끝까지 돌리는 함수(시험은 가짜 runner 를 준다)
        self.llm: Client | None = None                                # model() 이 처음 부를 때 만든다
        self.rfp_client: httpx.AsyncClient | None = None              # rfp_http() 가 처음 부를 때 만든다
        self.model_ok: bool | None = None                             # 마지막 모델 호출이 됐는가(도구 상태 화면). 아직 부르지 않았으면 None
        self.refreshed = 0.0                                          # 자료 서버의 도구 목록을 마지막으로 받은 때
        self.checking = asyncio.Lock()                                # 도구 상태 화면이 자료 서버에 다시 붙어 보는 중
        hwp.configure(settings.rhwp)
        if not hwp.available():
            log.warning('한글 문서 엔진(rhwp)을 찾지 못했습니다. HWP·HWPX 는 읽기만 되고 고칠 수 없습니다([documents] rhwp 에 경로를 적으세요).')

        # ── 지금 하고 있는 일 ──
        self.gate = asyncio.Semaphore(settings.web.max_concurrent)    # 동시에 만드는 답의 상한
        self.runs = Runs()                                            # 지금 만들고 있는 답(계정·대화마다 하나)
        self.running: set[tuple[str, str]] = set()                    # 지금 하고 있는 맡긴 일 (계정, 일 id)
        self.background: set[asyncio.Task] = set()                    # 응답과 상관없이 뒤에서 도는 일(jobs.start_job)

        # ── 잠깐 들고 있는 것(서버를 다시 띄우면 사라진다) ──
        self.signup_waiting: dict[str, dict[str, Any]] = {}           # 메일 주소 확인을 기다리는 가입 신청(아이디 → 신청). 확인돼야 저장소에 남는다
        self.signup_times: list[float] = []                           # 최근 한 시간에 받은 신청의 시각(전체)
        self.signup_times_by: dict[str, list[float]] = {}             # 접속 주소별
        self.signup_tries: dict[str, list[float]] = {}                # 접속 주소별 가입 요청(받아들이지 않은 것까지 모두)
        self.email_codes: dict[str, dict[str, Any]] = {}              # 계정 → 새 메일 주소의 확인 코드
        self.reset_tokens: dict[str, dict[str, Any]] = {}             # 비밀번호 재설정 링크 토큰의 해시 → 계정
        self.reset_requests: dict[str, list[float]] = {}              # 접속 주소별 재설정 요청 시각
        self.reset_mails: dict[str, list[float]] = {}                 # 계정별 재설정 메일을 보낸 시각
        self.reset_mails_all: list[float] = []                        # 전체
        # 패스키 로그인의 확인 값(challenge)은 서버에 쌓아 두지 않고 서명해서 내준다. 쌓아 두면 로그인하지 않은 사람이 요청을 쏟아
        # 남의 확인 값을 밀어낼 수 있다. 서버를 다시 띄우면 열쇠가 바뀌어 내준 값은 못 쓴다(화면이 새로 받는다).
        self.passkey_secret = secrets.token_bytes(32)
        self.passkey_used: dict[str, float] = {}                      # 로그인에 쓴 확인 값 → 만료 시각(같은 서명을 다시 쓰지 못하게)

    def model(self) -> Client:
        """모델 클라이언트(처음 부를 때 만든다)."""
        if self.llm is None:
            self.llm = Client(self.settings.llm)
        return self.llm

    def rfp_http(self) -> httpx.AsyncClient:
        """공시 첨부 내려받기용 공유 HTTP 클라이언트(처음 부를 때 만든다)."""
        if self.rfp_client is None or self.rfp_client.is_closed:
            self.rfp_client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=300.0))
        return self.rfp_client

    async def refresh_tools(self) -> None:
        """자료 서버들의 도구 목록을 다시 받는다. 받지 못해도 서버는 그대로 돈다."""
        try:
            await self.hub.refresh()
            self.refreshed = time.monotonic()
        except Exception:
            log.exception('MCP 서버 목록을 받지 못했습니다')

    async def _run_agent(self, messages: list[dict[str, Any]], listener: agent.Listener, local: Any = None) -> agent.Outcome:
        llm = self.model()
        if not self.refreshed or (self.hub.unavailable and time.monotonic() - self.refreshed > 60):
            await self.hub.refresh()                 # 처음 한 번, 그리고 죽어 있던 서버가 있으면 1분마다 다시 붙어 본다
            self.refreshed = time.monotonic()
        system = agent.system_prompt(self.hub) + (getattr(local, 'system_note', '') or '')
        if local is not None and getattr(local, 'hub', False) is None:
            local.hub = self.hub                     # 엑셀 내보내기(export_notices)가 자료 서버에서 행을 직접 가져온다
        try:
            outcome = await agent.run(llm, self.hub, [{'role': 'system', 'content': system}] + messages, self.settings.agent, listener, local)
        except LlmError:
            self.model_ok = False
            raise
        self.model_ok = True
        return outcome

    def count_usage(self, user: str, outcome: Any = None, **amounts: int) -> None:
        """그 계정의 오늘 사용량을 더한다(관리 화면). outcome: 모델이 읽고 쓴 토큰을 가진 실행 결과. amounts: questions·runs·mails 등."""
        if self.database is None:
            return
        usage = getattr(outcome, 'usage', None) or {}
        self.database.count(user, datetime.now().strftime('%Y-%m-%d'), prompt_tokens=usage.get('prompt_tokens', 0),
                            completion_tokens=usage.get('completion_tokens', 0), **amounts)


def site_of(request: Request) -> Site:
    return request.app.state.site
