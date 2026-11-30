"""웹 채팅 서버:  python -m chat.web

로그인한 사람만 쓸 수 있다. 외부에 공개할 것을 전제로 다음을 지킨다.
- 기본은 127.0.0.1 에만 연다. 밖에서는 터널(Cloudflare 등)을 거쳐서만 들어온다. 내부망에 직접 열 때는
  설정의 tls_cert / tls_key 로 https 를 켠다.
- 로그인·정적 파일 말고는 모두 세션이 있어야 한다. 세션은 서버 메모리에 두고 쿠키에는 무작위 토큰만 싣는다
  (HttpOnly, SameSite=Strict, https 면 Secure).
- 상태를 바꾸는 요청은 Origin 이 같은 호스트여야 하고, API 는 전용 헤더까지 있어야 한다(CSRF 방지).
- 로그인 실패는 계정별로, 그리고 더 느슨한 한도로 접속 IP 별로 세어 잠근다. 실패 이유는 구분해 알려 주지 않는다.
- 모든 응답에 보안 헤더(CSP 는 인라인 스크립트 금지)를 붙인다. 모델의 답은 브라우저에서 DOM 으로만 그린다.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import OrderedDict
import contextlib
from datetime import datetime, timedelta
import hashlib
import hmac
import html
import json
import logging
from pathlib import Path
import re
import secrets
import shlex
import sqlite3
import sys
import tempfile
import time
from typing import Any, Awaitable, Callable
from urllib.parse import quote, urlsplit

from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Route

from . import agent, brief, conditions, configfile, docs, editing, files as filestore, geo, hwp, mailer, storage, sweep, tasks
from . import cards
from .auth import Session, Sessions, Throttle, Users, hash_password
from .llm import Client, LlmError
from .localtools import NAMES as LOCAL_TOOLS, LocalTools
from .settings import Settings
from .sources import TIDY_OVER, Sources, cited_numbers, renumber
from .tools import Hub

log = logging.getLogger('rnd-chat')
COOKIE = 'rnd_session'
API_HEADER, API_HEADER_VALUE = 'x-requested-with', 'rnd-chat'
STATIC = Path(__file__).resolve().parent / 'static'
_JS, _CSS, _FONT = 'text/javascript; charset=utf-8', 'text/css; charset=utf-8', 'font/woff2'
STATIC_FILES = {'app.js': _JS, 'theme.js': _JS, 'login.js': _JS, 'backdrop.js': _JS, 'signup.js': _JS, 'reset.js': _JS, 'base.css': _CSS, 'login.css': _CSS, 'app.css': _CSS,
                'd2coding-400.woff2': _FONT, 'd2coding-700.woff2': _FONT, 'd2coding-400-all.woff2': _FONT, 'd2coding-700-all.woff2': _FONT}
MAX_CONVERSATIONS, MAX_MESSAGES, CONTEXT_MESSAGES = 50, 200, 20
MAX_ATTACHMENTS, EARLIER_PDF_TEXT, EARLIER_OUTLINE = 3, 8000, 5000
AGENT_TITLE = '에이전트'          # 에이전트 대화의 제목(대화 목록에 보인다)
MAX_ADDED_TOPICS = 2             # 보통 대화에서 자주 물은 주제를 데일리 보고에 하루에 몇 개까지 더할지
UNOPENED_SECONDS = 20            # 응답을 받아 가기 시작하지 않은 질문을 이만큼 기다렸다가 거둔다
PAGE_WIDTHS = {'thumb': 420, 'full': 1500}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; "
       "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
LOGIN_ERRORS = {'1': '아이디 또는 비밀번호가 맞지 않습니다.', 'locked': '로그인 시도가 많아 잠시 잠겼습니다. 잠시 뒤 다시 해 보세요.',
                'origin': '요청을 확인하지 못했습니다. 이 페이지에서 다시 로그인해 주세요.'}
LOGIN_ERROR_MARK = '<!--error-->'
SIGNUP_MARK = '<!--signup-->'
SIGNUP_LINK = '<a class="alt" href="/signup">회원가입</a>'
FORGOT_MARK = '<!--forgot-->'
FORGOT_LINK = '<a class="alt" href="/reset">비밀번호 찾기</a>'
SIGNUP_NAME = re.compile(r'[A-Za-z0-9가-힣][A-Za-z0-9가-힣._-]{1,31}')
SIGNUP_EMAIL = re.compile(r'[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+')
MIN_PASSWORD = 8
KEEP_VISIT_DAYS = 90             # 접속 기록(IP·위치)을 두는 날 수
VISIT_EVERY = 600.0              # 같은 계정·같은 IP 의 접속을 기록에 고쳐 적는 간격(초)
CODE_SECONDS, RESET_SECONDS, PASSKEY_SECONDS = 600, 1800, 300      # 메일 확인 코드, 비밀번호 재설정 링크, 패스키 확인의 유효 시간


def _agent(text: str) -> str:
    """브라우저 정보를 "Mac · Chrome" 처럼 줄인다(관리 화면에 보이는 정도만)."""
    low = text.lower()
    system = next((name for key, name in (('iphone', 'iPhone'), ('ipad', 'iPad'), ('android', 'Android'), ('windows', 'Windows'),
                                          ('mac os', 'Mac'), ('cros', 'ChromeOS'), ('linux', 'Linux')) if key in low), '')
    browser = next((name for key, name in (('whale', 'Whale'), ('edg/', 'Edge'), ('samsungbrowser', 'Samsung'), ('firefox', 'Firefox'),
                                           ('chrome', 'Chrome'), ('safari', 'Safari')) if key in low), '')
    return ' · '.join(part for part in (system, browser) if part) or text[:40]

Runner = Callable[[list[dict[str, Any]], agent.Listener, Any], Awaitable[agent.Outcome]]


class SecurityHeaders:
    """모든 응답에 보안 헤더를 붙이는 ASGI 미들웨어(스트리밍 응답도 그대로 흘려보낸다)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        forwarded = dict(scope['headers']).get(b'x-forwarded-proto') == b'https'       # 앞단(터널)이 https 를 받았다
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


class Conversations:
    """계정별 대화. database 를 주면 파일에도 남겨 서버를 다시 띄워도 그대로 있다(없으면 메모리에만 둔다).
    모델에는 사용자·조수의 글만 넘기고 도구 왕복은 남기지 않는다."""

    def __init__(self, database: Any = None):
        self._database = database
        self._data: dict[str, OrderedDict[str, dict[str, Any]]] = database.conversations() if database else {}

    def _keep(self, user: str, item: dict[str, Any]) -> None:
        if self._database:
            self._database.save(user, item)

    def list(self, user: str) -> list[dict[str, Any]]:
        return [{'id': item['id'], 'title': item['title'], 'updated': item['updated'], **({'kind': item['kind']} if item.get('kind') else {})}
                for item in reversed(self._data.get(user, {}).values())]

    def items(self, user: str) -> list[dict[str, Any]]:
        return list(self._data.get(user, {}).values())

    def search(self, user: str, query: str, limit: int = 30) -> list[dict[str, Any]]:
        """제목과 주고받은 글에서 낱말을 모두 가진 대화(최근 것부터). 낱말이 나온 곳 둘레의 글을 조금 붙여 준다."""
        words = query.lower().split()[:8]
        found: list[dict[str, Any]] = []
        for item in reversed(self._data.get(user, {}).values()) if words else ():
            texts = [' '.join(_MARKUP.sub(' ', str(message.get('content') or '')).split()) for index, message in enumerate(item['messages'])
                     if not (item.get('kind') == 'brief' and index == 0) and not message.get('auto')]      # 사용자가 쓰지 않은 글(실행 지시)은 찾지 않는다
            if not all(word in '\n'.join([item['title'], *texts]).lower() for word in words):
                continue
            entry = {'id': item['id'], 'title': item['title'], 'updated': item['updated'], **({'kind': item['kind']} if item.get('kind') else {})}
            for text in texts:
                places = [text.lower().find(word) for word in words if word in text.lower()]
                if places and not item['title'].startswith(text[:40]):          # 제목이 된 첫 질문은 되풀이해 보이지 않는다
                    start = max(0, min(places) - 40)
                    entry['snippet'] = ('…' if start else '') + text[start:start + 150] + ('…' if start + 150 < len(text) else '')
                    break
            found.append(entry)
            if len(found) >= limit:
                break
        return found

    def assistant(self, user: str) -> dict[str, Any]:
        """그 계정의 에이전트 대화(하나뿐이다). 없으면 만든다."""
        mine = self._data.setdefault(user, OrderedDict())
        found = next((item for item in mine.values() if item.get('kind') == 'assistant'), None)
        if found is None:
            found = {'id': secrets.token_urlsafe(9), 'title': AGENT_TITLE, 'messages': [], 'updated': time.time(), 'sources': [], 'kind': 'assistant'}
            mine[found['id']] = found
            self._keep(user, found)
        elif found.get('title') == '\ube44\uc11c':       # 예전 이름(비·서)으로 만들어 둔 대화
            found['title'] = AGENT_TITLE
            self._keep(user, found)
        return found

    def post(self, user: str, conversation_id: str, answer: str, **extra: Any) -> dict[str, Any] | None:
        """질문 없이 조수의 글 하나만 잇는다(에이전트가 스스로 알리는 것, 예: 데일리 보고에 주제를 더했다)."""
        item = self.get(user, conversation_id)
        if item is None:
            return None
        item['messages'].append(_message('assistant', answer, None, **extra))
        del item['messages'][:-MAX_MESSAGES]
        item['updated'] = time.time()
        self._data[user].move_to_end(conversation_id)
        self._keep(user, item)
        return item

    def remove_message(self, user: str, conversation_id: str, index: Any) -> bool:
        """메시지 하나를 지운다. 남은 답이 가리키지 않게 된 출처도 덜어 낸다."""
        item = self.get(user, conversation_id)
        if item is None or not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(item['messages']):
            return False
        del item['messages'][index]
        self.tidy(user, conversation_id)
        return True

    def clear(self, user: str, conversation_id: str) -> None:
        """대화의 메시지와 출처를 모두 지운다(대화 자체와 id 는 남는다)."""
        self.mark(user, conversation_id, messages=[], sources=[], updated=time.time())

    def drop_plain(self, user: str) -> None:
        """에이전트 대화 말고 모든 대화를 지운다."""
        for conversation_id in [key for key, item in self._data.get(user, {}).items() if item.get('kind') != 'assistant']:
            self.delete(user, conversation_id)

    def tidy(self, user: str, conversation_id: str) -> None:
        """오래 이어지는 대화에서, 남아 있는 답이 가리키지 않는 출처를 덜어 낸다."""
        item = self.get(user, conversation_id)
        if item is not None:
            cited = set().union(*(cited_numbers(message['content']) for message in item['messages'] if message['role'] == 'assistant'))
            Sources(item['sources']).prune(cited)
            self._keep(user, item)

    def users(self) -> list[str]:
        return list(self._data)

    def purge(self, user: str) -> None:
        """그 계정의 대화를 메모리에서 지운다(파일 쪽은 Database.forget 이 지운다)."""
        self._data.pop(user, None)

    def files(self, user: str) -> dict[str, dict[str, str]]:
        """대화에 실린 파일이 어느 대화에 있는지(파일 id → 그 대화의 id 와 제목)."""
        where: dict[str, dict[str, str]] = {}
        for item in self._data.get(user, {}).values():
            for message in item['messages']:
                for meta in message.get('files') or []:
                    where[meta['id']] = {'id': item['id'], 'title': item['title']}
        return where

    def drop_file(self, user: str, file_id: str) -> None:
        """지운 파일을 대화에서도 뺀다(열리지 않는 카드가 남지 않게, 모델에도 없는 file_id 를 알려 주지 않게)."""
        for item in self._data.get(user, {}).values():
            changed = False
            for message in item['messages']:
                kept = [meta for meta in message.get('files') or [] if meta.get('id') != file_id]
                if len(kept) != len(message.get('files') or []):
                    changed = True
                    if kept:
                        message['files'] = kept
                    else:
                        del message['files']
            if changed:
                self._keep(user, item)

    def mark(self, user: str, conversation_id: str, **fields: Any) -> None:
        """대화에 딸린 값(종류, 제목)을 바꾼다."""
        item = self.get(user, conversation_id)
        if item is not None:
            item.update(fields)
            self._keep(user, item)

    def get(self, user: str, conversation_id: str) -> dict[str, Any] | None:
        return self._data.get(user, {}).get(conversation_id)

    def delete(self, user: str, conversation_id: str) -> bool:
        found = self._data.get(user, {}).pop(conversation_id, None) is not None
        if found and self._database:
            self._database.delete(user, conversation_id)
        return found

    def rename(self, user: str, conversation_id: str, title: str) -> bool:
        item = self.get(user, conversation_id)
        if item is not None:
            item['title'] = title
            self._keep(user, item)
        return item is not None

    def replace_answer(self, user: str, conversation_id: str, answer: str, files: list | None = None, **extra: Any) -> dict[str, Any]:
        """마지막 답을 새 답으로 바꾼다(다시 생성)."""
        item = self._data[user][conversation_id]
        item['messages'][-1] = _message('assistant', answer, files, **extra)
        item['updated'] = time.time()
        self._data[user].move_to_end(conversation_id)
        self._keep(user, item)
        return item

    def append(self, user: str, conversation_id: str | None, question: str, answer: str, attached: list | None = None,
               files: list | None = None, sources: list | None = None, auto: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
        """질문과 답 한 쌍을 잇는다. auto: 사용자가 쓴 질문이 아니라 맡긴 일의 실행 지시일 때 그 일의 정보(화면은 말풍선 대신 이름표로 보인다)."""
        mine = self._data.setdefault(user, OrderedDict())
        item = mine.get(conversation_id or '')
        if item is None:
            # sources: 이 대화에서 도구가 찾은 자료들(번호는 대화 안에서 이어진다). 답의 [번호] 가 이것을 가리킨다.
            item = {'id': secrets.token_urlsafe(9), 'title': ' '.join(question.split())[:40], 'messages': [], 'updated': 0.0,
                    'sources': sources if sources is not None else []}
            mine[item['id']] = item
            while len(mine) > MAX_CONVERSATIONS:
                dropped = next(key for key, kept in mine.items() if kept.get('kind') != 'assistant')      # 에이전트 대화는 밀려나지 않는다
                del mine[dropped]
                if self._database:
                    self._database.delete(user, dropped)
        item['messages'] += [_message('user', question, attached, auto=auto), _message('assistant', answer, files, **extra)]
        del item['messages'][:-MAX_MESSAGES]
        item['updated'] = time.time()
        mine.move_to_end(item['id'])
        self._keep(user, item)
        return item


FILE_FIELDS = ('id', 'name', 'kind', 'size', 'created', 'origin', 'pages', 'applied', 'failed')     # 문서 목록에 싣는 것
ATTACHABLE = ('pdf', 'hwp', 'hwpx', 'docx')      # 질문에 붙일 수 있는 문서
_MARKUP = re.compile(r'[*#|`>\[\]]+|-{3,}')           # 검색 결과에 붙이는 글에서는 마크다운 기호를 뺀다


def _refresh_report(path: str) -> dict[str, Any] | None:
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


def _masked(address: str) -> str:
    name, _, domain = address.partition('@')
    return f'{name[:2]}***@{domain}' if domain else ''


def _latest_files(created: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """한 답에서 같은 문서를 여러 번 고쳤으면 마지막 것만 남긴다(중간본은 카드로 보여 주지 않는다)."""
    replaced = {meta.get('previous') for meta in created if meta.get('previous')}
    return [meta for meta in created if meta['id'] not in replaced]


def _message(role: str, content: str, files: list | None, **extra: Any) -> dict[str, Any]:
    """대화에 두는 메시지 하나. extra: 답에 딸린 기록(steps = 도구 사용 내역, seconds = 걸린 시간)."""
    message = {'role': role, 'content': content, **{key: value for key, value in extra.items() if value not in (None, [], {})}}
    if files:
        message['files'] = files
    return message


def _for_model(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """모델에 넘길 앞선 차례들. 에이전트가 혼자 올린 알림(added_topic)은 빼고, 메시지를 지워 같은 쪽 차례가 이어지면
    앞의 것을 빼 사용자·조수가 번갈아 오게 한다(번갈지 않으면 받지 않는 모델이 있다)."""
    kept: list[dict[str, Any]] = []
    for message in messages:
        if message.get('added_topic'):
            continue
        if kept and kept[-1]['role'] == message['role']:
            kept.pop()
        kept.append(message)
    if kept and kept[-1]['role'] == 'user':          # 뒤이어 이번 질문이 붙는다
        kept.pop()
    return kept


def _brief_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    """도구 인자를 화면의 작업 기록에 남길 만큼만 줄인다(문서 내용처럼 긴 값은 건수만)."""
    brief: dict[str, Any] = {}
    for key, value in list(arguments.items())[:20]:
        if isinstance(value, str):
            brief[str(key)[:40]] = value[:160]
        elif isinstance(value, (int, float, bool)) or value is None:
            brief[str(key)[:40]] = value
        elif isinstance(value, list):
            brief[str(key)[:40]] = f'{len(value)}건'
        elif isinstance(value, dict):               # 검색 조건처럼 한 겹 안에 든 값은 풀어서 남긴다
            brief[str(key)[:40]] = ', '.join(f'{name}={inner}' for name, inner in value.items() if isinstance(inner, (str, int, float, bool)))[:160]
        else:
            brief[str(key)[:40]] = '{…}'
    return brief


class StepLog:
    """답에 딸려 두는 도구 사용 내역(steps). 하나마다 이름·줄인 인자·결과 요약·걸린 초(seconds)를 둔다(대화를 다시 열어도 보인다)."""

    def __init__(self, limit: int = 60):
        self.steps: list[dict[str, Any]] = []
        self.limit = limit
        self._open: tuple[int, float] | None = None     # 결과를 기다리는 단계 (번호, 시작한 때)

    def on(self, event: dict[str, Any]) -> None:
        if event['type'] == 'tool_call':
            self._open = None
            if len(self.steps) < self.limit:
                self.steps.append({'name': event['name'], 'args': _brief_arguments(event['arguments'])})
                self._open = (len(self.steps) - 1, time.monotonic())
        elif event['type'] == 'tool_result' and self._open is not None:      # 인자를 읽지 못한 호출은 tool_call 없이 결과만 온다
            index, began = self._open
            self.steps[index].update(is_error=event['is_error'], summary=event.get('summary') or {}, seconds=round(time.monotonic() - began, 1))
            self._open = None


def create_app(settings: Settings, users: Users, runner: Runner | None = None, hub: Hub | None = None,
               sessions: Sessions | None = None, throttle: Throttle | None = None, ip_throttle: Throttle | None = None) -> Starlette:
    web = settings.web
    throttle = throttle or Throttle()                        # 계정별
    # 접속 IP 별 한도는 훨씬 느슨하게 둔다: 한 사무실이 같은 IP 를 쓰고, 터널 뒤에서는 모두가 한 IP 로 보일 수 있다
    ip_throttle = ip_throttle or Throttle(limit=throttle.limit * 4, lock=throttle.lock, max_lock=throttle.max_lock)
    # 자료 폴더가 정해져 있으면 대화를 파일에 남기고, 대화가 가리키는 파일(올린 것·만든 것)도 다시 띄울 때 지우지 않는다
    database = storage.Database(Path(settings.data_dir) / 'chat.sqlite3') if settings.data_dir else None
    signup = settings.signup
    signup_open = signup.enabled and database is not None       # 신청을 남길 곳이 있어야 받는다
    for account in (database.accounts('active') if database is not None else []):       # 가입 신청이 승인된 계정들
        if not users.add(account['name'], account['password_hash']):
            log.warning('가입으로 등록된 계정 %r 은 설정의 계정과 이름이 겹쳐 쓰지 않습니다', account['name'])
    # 세션도 거기에 남겨, 서버를 다시 띄워도 로그인이 풀리지 않게 한다(비밀번호가 바뀌었거나 없어진 계정의 세션은 버린다)
    sessions = sessions or Sessions(idle=web.session_hours * 3600.0, store=database,
                                    valid=lambda user, stamp: bool(stamp) and hmac.compare_digest(stamp, users.stamp(user)))
    conversations = Conversations(database)
    checklists = cards.Checklists(database._connection if database is not None else None)      # 준비할 것 체크리스트(같은 파일의 checklists 표)
    store = filestore.FileStore(Path(settings.data_dir or tempfile.mkdtemp(prefix='rndchat-')) / 'files', clean=database is None)
    previews = filestore.Previews(store)
    hwp.configure(settings.rhwp)
    if not hwp.available():
        log.warning('한글 문서 엔진(rhwp)을 찾지 못했습니다. HWP·HWPX 는 읽기만 되고 고칠 수 없습니다([documents] rhwp 에 경로를 적으세요).')
    hub = hub or Hub(settings.servers)
    state: dict[str, Any] = {'llm': None, 'refreshed': 0.0}
    gate = asyncio.Semaphore(web.max_concurrent)

    async def default_runner(messages: list[dict[str, Any]], listener: agent.Listener, local: Any = None) -> agent.Outcome:
        if state['llm'] is None:
            state['llm'] = Client(settings.llm)
        if not state['refreshed'] or (hub.unavailable and time.monotonic() - state['refreshed'] > 60):
            await hub.refresh()                      # 처음 한 번, 그리고 죽어 있던 서버가 있으면 1분마다 다시 붙어 본다
            state['refreshed'] = time.monotonic()
        system = agent.system_prompt(hub) + (getattr(local, 'system_note', '') or '')
        try:
            outcome = await agent.run(state['llm'], hub, [{'role': 'system', 'content': system}] + messages, settings.agent, listener, local)
        except LlmError:
            state['model_ok'] = False                # 도구 상태 화면에 보인다
            raise
        state['model_ok'] = True
        return outcome
    run = runner or default_runner

    # ── 에이전트: 맡긴 일을 정해진 때에 해서 에이전트 대화에 올린다 ─────────────────────
    briefing = settings.briefing
    desk_on = briefing.enabled and database is not None          # 맡긴 일을 남길 곳이 있어야 한다
    emails = {str(entry.get('name')): str(entry.get('email') or '').strip() for entry in settings.users if str(entry.get('email') or '').strip()}
    for account in (database.accounts('active') if database is not None else []):
        emails.setdefault(account['name'], account['email'])
    running: set[tuple[str, str]] = set()                        # 지금 하고 있는 일 (계정, 일 id)

    def mail_ok(user: str) -> bool:
        """그 계정에 메일을 보낼 수 있는지(주소가 있고, 메일 설정이 있고, 사용자가 메일 받기를 끄지 않았다)."""
        return bool(emails.get(user) and settings.mail.username and not (database is not None and profile_of(user).get('mail_off')))

    def count_usage(user: str, outcome: Any = None, **amounts: int) -> None:
        if database is None:
            return
        usage = getattr(outcome, 'usage', None) or {}
        database.count(user, datetime.now().strftime('%Y-%m-%d'), prompt_tokens=usage.get('prompt_tokens', 0),
                       completion_tokens=usage.get('completion_tokens', 0), **amounts)

    def profile_of(user: str) -> dict[str, Any]:
        """계정에 딸린 것: notes(에이전트의 메모), conditions(검색 조건), muted(데일리 보고에서 뺀 주제, 다시 더하지 않는다),
        topics_day·topics_at(자주 물은 주제를 마지막으로 살핀 날·때), start_note(첫 만남에서 적은 메모의 id), mail_off(메일 받기를 끔)."""
        data = database.profile(user) if database is not None else {}
        data.pop('updated', None)
        return data

    def keep_profile(user: str, **changes: Any) -> dict[str, Any]:
        data = {**profile_of(user), **changes}
        database.save_profile(user, data, time.time())
        return data

    loose: dict[str, dict[str, Any]] = {}                # 저장소 없이 띄운 서버(시험)에서 계정의 조건을 들고 있는 곳

    def conditions_of(user: str) -> dict[str, Any]:
        """입력창 아래에서 고른 검색 조건(지역·신청 주체·접수 상태)."""
        return conditions.clean(profile_of(user).get('conditions') if database is not None else loose.get(user))

    def notes_of(user: str) -> list[dict[str, Any]]:
        return [entry for entry in profile_of(user).get('notes') or [] if isinstance(entry, dict) and entry.get('id') and entry.get('text')]

    def desk_for(user: str) -> tasks.Desk:
        return tasks.Desk(lambda: database.tasks(user), lambda task: database.save_task(user, task), lambda task_id: database.delete_task(user, task_id),
                          briefing.max_tasks, mail_ok(user), briefing.time, notes=lambda: notes_of(user), keep_notes=lambda notes: keep_profile(user, notes=notes),
                          earliest=briefing.refresh_time, run_now=lambda task_id: run_now(user, task_id))

    def start_job(work: Awaitable[Any]) -> asyncio.Task:
        """응답과 상관없이 뒤에서 돌리는 일(맡긴 일을 지금 하기). 서버가 내려갈 때 거둔다."""
        job = asyncio.ensure_future(work)
        background.add(job)
        job.add_done_callback(background.discard)
        return job

    async def run_now(user: str, task_id: str) -> str:
        """run_task_now 도구: 일을 지금 하기 시작한다(결과는 에이전트 대화에, 메일을 받을 수 있으면 메일로도). 대화의 차례가 끝나기를
        기다리지 않으므로, 모델 호출 수의 상한(gate)을 그 차례와 나눠 쓰다가 막히는 일이 없다."""
        if (user, task_id) in running:
            return '이미 하고 있습니다. 끝나면 이 대화에 결과가 올라옵니다.'
        start_job(run_task(user, task_id, datetime.now().strftime('%Y-%m-%d'), force=True, mail=True))
        return ('시작했습니다. 몇 분 뒤 이 대화에 결과가 올라오고 메일로도 갑니다.' if mail_ok(user) else
                '시작했습니다. 몇 분 뒤 이 대화에 결과가 올라옵니다. 이 계정은 메일을 받을 수 없어(주소가 없거나 메일 받기를 꺼 둠) 메일로는 가지 않습니다.')

    def mails_today(user: str) -> int:
        day = datetime.now().strftime('%Y-%m-%d')
        return sum(int(row['asked_mails']) for row in database.usage(day, user) if row['day'] == day) if database is not None else 0

    def mailbox_for(user: str, sources: Sources) -> mailer.Mailbox | None:
        """send_mail 도구(모든 대화). 받는 주소는 그 계정의 주소로 정해져 있고, 본문의 [번호] 는 이 대화의 출처로 메일 끝에 붙는다."""
        if database is None or not settings.mail.username:
            return None

        async def deliver(subject: str, body: str) -> None:
            page, plain = mailer.render(body, sources.items, subject, briefing.app_url)
            await asyncio.to_thread(mailer.send, settings.mail, emails[user], subject, page, plain)
            count_usage(user, mails=1, asked_mails=1)
            log.info('model mail sent user=%s subject=%r', user, subject)
        return mailer.Mailbox(deliver, lambda: mail_ok(user), lambda: mailer.MAX_PER_DAY - mails_today(user))

    if database is not None:                                     # 예전 아침 브리핑의 주제를 맡긴 일 하나로 옮긴다(한 번만)
        for owner, profile in database.profiles().items():
            if profile.get('moved'):
                continue
            moved = tasks.from_interests(profile.get('interests') or [], briefing.time, bool(emails.get(owner)), bool(profile.get('paused')))
            if moved and not database.tasks(owner):
                moved['last_ok'] = database.last_done(owner, '9999-12-31')
                database.save_task(owner, moved)
                log.info('brief topics moved to a task user=%s', owner)
            database.save_profile(owner, {**profile, 'moved': True}, time.time())

    async def run_task(user: str, task_id: str, day: str, force: bool = False, mail: bool = False) -> dict[str, Any] | None:
        """맡긴 일 하나를 한다: 찾아서 쓰기 → (알릴 것이 있으면) 에이전트 대화에 올리기 → 메일. force: 화면에서 지금 하라고 한 것(새 것이 없어도 올린다).
        mail: 그 일의 메일 설정과 상관없이 메일로도 보낸다(run_task_now: "어떻게 오는지 메일로 보내줘"). 한 번만 하는 일은 하고 나면 지운다.
        지금 하라고 한 것(force)은 정해진 실행과 따로 센다: 그날의 정해진 실행을 대신하지 않고, "새 것만" 가리는 기억(seen)도 건드리지 않는다
        (기록은 last 가 아니라 last_now 에 둔다)."""
        def stored() -> dict[str, Any] | None:
            return next((task for task in database.tasks(user) if task['id'] == task_id), None)
        task = stored()
        if task is None or (user, task_id) in running:
            return None
        running.add((user, task_id))
        record = 'last_now' if force else 'last'
        earlier = task.get(record) or {}
        attempts = int(earlier.get('attempts') or 0) + 1 if earlier.get('day') == day else 1
        database.save_task(user, {**task, record: {'day': day, 'status': 'running', 'at': time.time(), 'note': '', 'attempts': attempts}})

        def finish(status: str, note: str = '', **more: Any) -> None:
            fresh = stored()                                     # 하는 동안 사용자가 고치거나 지웠을 수 있다
            if fresh is not None:
                database.save_task(user, {**fresh, **({} if force else more),
                                          record: {'day': day, 'status': status, 'at': time.time(), 'note': note[:300], 'attempts': attempts}})
        created: list[dict[str, Any]] = []
        try:
            item = conversations.assistant(user)
            log_steps = StepLog()
            steps = log_steps.steps

            async def listen(event: dict[str, Any]) -> None:
                if event['type'] == 'file':
                    created.append(event['file'])
                log_steps.on(event)
            sources = Sources(item['sources'])
            local = LocalTools(store, user, previews, sources)
            daily = task.get('kind') == tasks.DAILY
            if daily:                                            # 데일리 보고: 검색 조건, 다른 맡긴 일, 준비 중인 체크리스트까지 보고 쓴다
                chosen = conditions_of(user)
                order = tasks.instruction(task, day, str(task.get('last_ok') or ''), notes_of(user), conditions=conditions.label(chosen),
                                          others=[entry for entry in database.tasks(user) if entry['id'] != task_id and not entry.get('paused')],
                                          checklists=[entry for entry in checklists.summaries(user) if entry['done'] < entry['total']])
                local.system_note = conditions.note(chosen) + checklists.note(user)      # 체크리스트의 남은 항목·일정까지
            else:
                order = tasks.instruction(task, day, str(task.get('last_ok') or ''), notes_of(user))
            async with gate:
                started = time.monotonic()
                outcome = await asyncio.wait_for(run([{'role': 'user', 'content': order}], listen, local), timeout=1800)
            count_usage(user, outcome, runs=1)
            answer = outcome.answer.strip()
            if not answer:
                raise RuntimeError('결과 글이 비어 있습니다')
            known = {source['n']: source['url'] for source in sources.items}
            cited = [known[number] for number in sorted(cited_numbers(answer)) if number in known]
            kept = {'last_ok': day, 'seen': tasks.remember(task, cited)}
            gone = stored() is None or conversations.get(user, item['id']) is not item      # 하는 동안 지웠다(일을 지우거나 처음부터 다시)
            if gone or (not force and tasks.nothing_new(task, answer, cited)):
                for meta in created:                             # 올리지 않는 결과가 만든 파일은 남기지 않는다
                    store.delete(user, meta['id'])
                if gone:
                    log.info('task dropped while running user=%s task=%r', user, task['title'])
                    return None
                conversations.tidy(user, item['id'])
                finish('quiet', **kept)
                log.info('task quiet user=%s task=%r', user, task['title'])
                return stored()
            posted = conversations.append(user, item['id'], order, answer, None, _latest_files(created), auto={'task': task_id, 'title': task['title'], 'day': day, 'at': time.time()},
                                          steps=steps, seconds=round(time.monotonic() - started, 1))['messages'][-1]
            conversations.tidy(user, item['id'])
            note = ''
            if (task.get('mail') or mail) and mail_ok(user):
                try:
                    label = tasks.subject(task, day, answer)
                    page, plain = mailer.render(answer, sources.items, label, briefing.app_url)
                    await asyncio.to_thread(mailer.send, settings.mail, emails[user], label, page, plain)
                    note = 'mailed'
                    count_usage(user, mails=1)
                    posted['mailed'] = True                      # 화면에 "메일로 보냄"을 붙인다
                    conversations.mark(user, item['id'])
                except Exception as exc:                         # 메일이 안 가도 결과는 대화에 남는다
                    note = f'메일을 보내지 못했습니다: {type(exc).__name__}'
                    log.warning('task mail failed user=%s error=%s', user, type(exc).__name__)
            finish('done', note, **kept)
            if task.get('date') and not force:                   # 한 번만 하는 일: 정한 날에 했으니 목록에서 뺀다(결과는 대화에 남는다)
                database.delete_task(user, task_id)
            log.info('task done user=%s task=%r steps=%d mailed=%s', user, task['title'], len(steps), note == 'mailed')
        except Exception as exc:
            log.exception('task failed user=%s task=%s', user, task_id)
            for meta in created:
                store.delete(user, meta['id'])
            finish('error', '모델 서버가 답하지 않았습니다' if isinstance(exc, (LlmError, asyncio.TimeoutError)) else f'{type(exc).__name__}: {str(exc)[:200]}')
        finally:
            running.discard((user, task_id))
        return stored()

    def refresh_pending(now: datetime) -> bool:
        """오늘 자료 갱신이 시작됐는데 아직 안 끝났는가(끝나기를 조금 기다렸다가 일을 한다)."""
        if not briefing.refresh_status:
            return False
        try:
            status = json.loads(Path(briefing.refresh_status).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return False
        return str(status.get('started', '')).startswith(now.strftime('%Y-%m-%d')) and not status.get('finished')

    async def task_tick(now: datetime | None = None) -> list[tuple[str, str]]:
        """할 때가 된 일을 한다. 돌려주는 것: 이번에 한 (계정, 일 이름)들. 서버가 꺼져 있던 시각의 일은 그날 안에 켜지면 그때 한다."""
        now = now or datetime.now()
        day, made = now.strftime('%Y-%m-%d'), []
        if not desk_on:
            return made
        waiting = refresh_pending(now)
        for user, mine in database.tasks().items():
            if not users.taken(user):                            # 없어진 계정의 일은 하지 않는다
                continue
            for task in mine:
                if tasks.expired(task, day) and (user, task['id']) not in running:      # 한 번만 하는 일인데 하지 못하고 그날이 지났다
                    database.delete_task(user, task['id'])
                    log.info('one-off task expired user=%s task=%r', user, task['title'])
                    continue
                late = tasks.minutes_late(task, now, briefing.refresh_time)
                if task.get('paused') or late is None or late < 0 or (user, task['id']) in running or (waiting and late < briefing.wait_minutes):
                    continue
                last = task.get('last') or {}
                stale = last.get('status') == 'running' and time.time() - float(last.get('at') or 0) > 3600      # 하다가 서버가 꺼진 것
                again = last.get('status') == 'error' and int(last.get('attempts') or 0) < 3 and time.time() - float(last.get('at') or 0) > 1200
                if last.get('day') != day or stale or again:
                    await run_task(user, task['id'], day)
                    made.append((user, task['title']))
        if now.strftime('%H:%M') >= max(briefing.time, briefing.refresh_time):
            for user in conversations.users():
                if users.taken(user):
                    try:
                        await pick_topics(user, day)
                    except Exception:
                        log.exception('topic pick failed user=%s', user)
        return made

    def daily_of(user: str) -> dict[str, Any] | None:
        return next((task for task in database.tasks(user) if task.get('kind') == tasks.DAILY), None)

    async def pick_topics(user: str, day: str) -> list[str]:
        """보통 대화에서 거듭 물은 주제 가운데 데일리 보고가 아직 챙기지 않는 것을 데일리 보고의 topics 에 스스로 더하고,
        에이전트 대화에 한 줄로 알린다(added_topic: 화면에 "빼기"가 붙는다). 사용자가 뺀 주제(muted)는 다시 더하지 않는다.
        하루 한 번, 데일리 보고가 있고 지난번에 살핀 뒤로 새 대화가 있었던 계정만 모델에 묻는다. 돌려주는 것: 더한 주제들."""
        daily = daily_of(user)
        profile = profile_of(user)
        if daily is None or profile.get('topics_day') == day:
            return []
        talks = [item for item in conversations.items(user) if item.get('kind') != 'assistant']
        newest = max((float(item.get('updated') or 0) for item in talks), default=0.0)
        changes: dict[str, Any] = {'topics_day': day}
        fresh: list[dict[str, str]] = []
        if newest > float(profile.get('topics_at') or 0) and len(daily.get('topics') or []) < tasks.MAX_TOPICS:
            questions = brief.asked(talks, time.time(), briefing.history_days)
            if len(questions) >= 2:
                if state['llm'] is None:
                    state['llm'] = Client(settings.llm)
                taken = [*(profile.get('muted') or []), *(daily.get('topics') or []), *(task['title'] for task in database.tasks(user) if task['id'] != daily['id'])]
                found = await brief.interests(state['llm'], questions, [], MAX_ADDED_TOPICS + 2, taken)
                known = {tasks.same_topic(topic) for topic in taken}
                fresh = [entry for entry in found if tasks.same_topic(entry['topic']) not in known and len(entry['topic']) <= tasks.TOPIC_CHARS][:MAX_ADDED_TOPICS]
                changes['topics_at'] = time.time()
        keep_profile(user, **changes)
        daily = daily_of(user)                                   # 모델에 묻는 동안 사용자가 고쳤을 수 있다
        if not fresh or daily is None:
            return []
        added = [entry for entry in fresh if entry['topic'] in tasks.clean_topics([*(daily.get('topics') or []), *(item['topic'] for item in fresh)])]
        topics = tasks.clean_topics([*(daily.get('topics') or []), *(entry['topic'] for entry in added)])
        database.save_task(user, {**daily, 'topics': topics,          # added: 스스로 더한 주제(화면에 표시, 주제를 빼면 함께 빠진다)
                                  'added': tasks.added_topics({'topics': topics, 'added': [*(daily.get('added') or []), *(entry['topic'] for entry in added)]})})
        thread = conversations.assistant(user)
        for entry in added:
            looking = {'과제': '과제', '둘 다': '공고·과제'}.get(entry.get('kind', ''), '공고')
            conversations.post(user, thread['id'], f'요즘 자주 물어보신 **{entry["topic"]}** {looking}도 데일리 보고에 넣어 두었습니다.', added_topic=entry['topic'])
        log.info('topics added user=%s new=%d', user, len(added))
        return [entry['topic'] for entry in added]

    def today_of(user: str, now: datetime | None = None) -> dict[str, Any]:
        """오늘 화면에 보일 것: 올라온 결과의 카드(오늘 것이 없으면 최근 7일 안의 마지막 날 것), 하는 중·소식 없음·실패·예정."""
        now = now or datetime.now()
        day, mine, item = now.strftime('%Y-%m-%d'), database.tasks(user), conversations.assistant(user)
        feedback = {task['id']: {entry['day']: entry['value'] for entry in task.get('feedback') or []} for task in mine}
        by_day: dict[str, list[dict[str, Any]]] = {}
        for index, message in enumerate(item['messages'][:-1]):
            auto = message.get('auto')
            if isinstance(auto, dict) and auto.get('day'):
                by_day.setdefault(auto['day'], []).append({
                    'index': index, 'task': auto.get('task'), 'title': auto.get('title') or '맡긴 일', 'day': auto['day'],
                    'summary': tasks.headline(item['messages'][index + 1]['content']), 'kept': auto.get('task') in feedback,
                    'feedback': feedback.get(auto.get('task'), {}).get(auto['day'], '')})
        floor = (now - timedelta(days=7)).strftime('%Y-%m-%d')
        shown = day if day in by_day else max((known for known in by_day if known >= floor), default=day)
        last = {task['id']: task.get('last') or {} for task in mine}
        upcoming = sorted(({'title': task['title'], 'time': max(task['time'], briefing.refresh_time)} for task in mine
                           if not task.get('paused') and (tasks.minutes_late(task, now, briefing.refresh_time) or 0) < 0 and last[task['id']].get('day') != day),
                          key=lambda entry: entry['time'])
        return {'today': day, 'day': shown, 'cards': list(reversed(by_day.get(shown, []))),
                'running': [task['title'] for task in mine if (user, task['id']) in running],
                'quiet': [task['title'] for task in mine if last[task['id']].get('day') == day and last[task['id']].get('status') == 'quiet'],
                'errors': [{'task': task['id'], 'title': task['title'], 'note': last[task['id']].get('note') or ''} for task in mine
                           if last[task['id']].get('day') == day and last[task['id']].get('status') == 'error' and (user, task['id']) not in running],
                'upcoming': upcoming}

    async def attachment_text(user: str, meta: dict[str, Any], current: bool) -> tuple[str, list[str]]:
        """첨부 하나를 모델에 설명하는 글과 쪽 그림(지금 질문일 때만). 고칠 수 있는 문서는 좌표가 적힌 개요를 준다."""
        found = store.get(user, meta['id'])
        if found is None:
            return f'[첨부했던 문서는 더 이상 보관되어 있지 않습니다: "{meta["name"]}"]', []
        kind, images, pages = found[0]['kind'], [], ''
        parsed = None
        try:
            parsed = await previews.parsed(user, found[0], found[1])
            pages = f' · 전체 {parsed["pages"]}쪽' + (f', 앞 {parsed["shown"]}쪽을 그림으로 첨부' if current else '')
            images = parsed['images'] if current else []
        except filestore.FileError:
            pages = ' · 쪽 그림은 만들지 못함'
        head = f'[첨부한 문서: {meta["name"]} · {kind.upper()} · file_id: {meta["id"]}{pages}]'
        if kind in editing.EDITABLE:
            try:
                outline = await asyncio.to_thread(editing.outline, found[1], kind)
                body = editing.outline_text(outline, limit=editing.OUTLINE_CHARS if current else EARLIER_OUTLINE)
                return (f'{head}\n이 문서는 edit_document 로 원본을 직접 고칠 수 있습니다. 개요(p = 문단 번호, 표의 r·c = 행·열, 모두 0 부터):\n{body}'), images
            except editing.EditError as exc:
                head += f'\n(이 문서는 지금 직접 고칠 수 없습니다: {exc})'
        elif kind == 'pdf':
            head += '\n(PDF 는 원본을 고칠 수 없습니다. 이 모양을 따라 만들려면 create_document 를 씁니다.)'
        text = (parsed or {}).get('text', '')
        body = text if current else text[:EARLIER_PDF_TEXT]
        return f'{head}\n추출한 글(배치는 그림을 기준으로 볼 것):\n{body or "(글자를 추출하지 못함 — 그림을 볼 것)"}', images

    async def model_message(user: str, message: dict[str, Any], current: bool) -> dict[str, Any]:
        """대화에 둔 메시지를 모델에 보낼 모양으로. 첨부는 지금 질문이면 쪽 그림까지, 지난 질문이면 글만 붙인다."""
        attached = message.get('files')
        if isinstance(message.get('ask'), dict):         # 질문 카드를 띄운 답: 무엇을 물었는지도 알려 준다(사용자가 카드 대신 글로 답할 수 있다)
            asked = '; '.join(question['question'] for question in message['ask'].get('questions') or [])
            message = {**message, 'content': f'{message["content"]}\n\n[띄운 질문 카드{"" if message["ask"].get("answered") else "(아직 답 없음)"}: {asked}]'}
        if not attached:
            return {'role': message['role'], 'content': message['content']}
        if message['role'] != 'user':                    # 앞선 답에서 만든 파일: 이어서 고칠 수 있게 file_id 를 알려 준다
            made = ', '.join(f'{meta["name"]} (file_id: {meta["id"]})' for meta in attached)
            return {'role': message['role'], 'content': f'{message["content"]}\n\n[이 답에서 만든 파일: {made}]'}
        text, images = message['content'], []
        for meta in attached:
            described, pictures = await attachment_text(user, meta, current)
            text += '\n\n' + described
            images += [{'type': 'image_url', 'image_url': {'url': f'data:image/jpeg;base64,{image}'}} for image in pictures]
        return {'role': 'user', 'content': [{'type': 'text', 'text': text}] + images if images else text}

    def client_ip(request: Request) -> str:
        if web.trust_forwarded and request.headers.get('cf-connecting-ip'):
            return request.headers['cf-connecting-ip'][:64]
        return request.client.host if request.client else 'unknown'

    def is_https(request: Request) -> bool:
        return request.url.scheme == 'https' or request.headers.get('x-forwarded-proto') == 'https'

    def same_origin(request: Request) -> bool:
        origin = request.headers.get('origin')
        return bool(origin) and urlsplit(origin).netloc.lower() == (request.headers.get('host') or '').lower()

    def current(request: Request) -> Session | None:
        session = sessions.get(request.cookies.get(COOKIE))
        if session is not None:
            record_visit(session.user, request)
        return session

    # ── 접속 기록과 사용량(관리 화면에서 본다) ──
    places = geo.Places(Path(settings.data_dir) / geo.FILE if settings.data_dir else None)
    recorded: dict[tuple[str, str], float] = {}
    pruned = {'day': ''}

    def record_visit(user: str, request: Request, force: bool = False) -> None:
        if database is None:
            return
        ip, now = client_ip(request), time.time()
        if not force and now - recorded.get((user, ip), 0.0) < VISIT_EVERY:
            return
        if len(recorded) > 20000:
            recorded.clear()
        recorded[(user, ip)] = now
        day = datetime.now().strftime('%Y-%m-%d')
        try:
            place = places(ip)
        except Exception:                            # 위치 DB 가 깨져도 접속은 막지 않는다
            place = ''
        database.visit(user, day, ip, place, _agent(request.headers.get('user-agent', '')), now)
        if pruned['day'] != day:
            pruned['day'] = day
            database.forget_visits((datetime.now() - timedelta(days=KEEP_VISIT_DAYS)).strftime('%Y-%m-%d'))

    def api_guard(request: Request, write: bool) -> Session | Response:
        session = current(request)
        if session is None:
            return JSONResponse({'error': '로그인이 필요합니다.'}, status_code=401)
        if write and not (same_origin(request) and request.headers.get(API_HEADER) == API_HEADER_VALUE):
            return JSONResponse({'error': '요청을 확인하지 못했습니다.'}, status_code=403)
        return session

    async def index(request: Request) -> Response:
        if current(request) is None:
            # 메일의 링크처럼 다른 사이트에서 넘어온 첫 요청에는 브라우저가 세션 쿠키를 싣지 않는다(SameSite=Strict). 그래서 로그인돼 있어도
            # 여기로 온다: 로그인 화면이 떠서 스스로 확인해 보고(login.js) 로그인돼 있으면 가려던 곳으로 돌아온다.
            return RedirectResponse('/login' + ('?next=accounts' if request.query_params.get('view') == 'accounts' else ''), status_code=303)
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
        if current(request) is not None:
            return RedirectResponse('/', status_code=303)
        message = LOGIN_ERRORS.get(request.query_params.get('error', ''), '')
        error = f'<p class="alert" role="alert">{html.escape(message)}</p>' if message else ''
        page = ((STATIC / 'login.html').read_text(encoding='utf-8').replace(LOGIN_ERROR_MARK, error).replace(SIGNUP_MARK, SIGNUP_LINK if signup_open else '')
                .replace(FORGOT_MARK, FORGOT_LINK if resettable() else ''))
        return Response(page, media_type='text/html; charset=utf-8')

    # ── 회원가입 신청: 받아만 두고, 관리자가 검토해 등록한다 ─────────────────────
    asked_at: list[float] = []                               # 최근 한 시간에 받은 신청의 시각(전체)
    asked_by: dict[str, list[float]] = {}                    # 접속 주소별

    def account_commands(name: str) -> list[str]:
        """이 서버에서 그 신청을 터미널로 승인·거절하는 명령(관리자에게 보내는 메일에 싣는다). 아이디는 가입할 때 글자를 가려 받아 그대로 써도 된다."""
        root = Path(__file__).resolve().parent.parent
        python = Path(sys.executable)
        program = shlex.quote(str(python.relative_to(root)) if python.is_relative_to(root) else str(python))
        elsewhere = f' --config {shlex.quote(settings.config)}' if settings.config and Path(settings.config) != root / 'config.toml' else ''
        return [f'cd {shlex.quote(str(root))} && {program} -m chat.accounts{elsewhere} {action} {name}' for action in ('approve', 'reject')]

    def adopt(name: str) -> None:
        """터미널에서 승인한 계정(python -m chat.accounts approve)을, 그 사람이 로그인할 때 서버가 알아보게 한다."""
        if database is None or users.taken(name):
            return
        account = next((entry for entry in database.accounts('active') if entry['name'] == name), None)
        if account is not None and users.add(account['name'], account['password_hash']):
            emails.setdefault(account['name'], account['email'])

    def notice_task(to: str, subject: str, page: str, plain: str) -> BackgroundTask | None:
        """알림 메일을 응답을 보낸 뒤에 보낸다. 못 보내도 신청·승인은 그대로다(화면에서 볼 수 있다)."""
        if not (to and settings.mail.username):
            return None

        async def deliver() -> None:
            try:
                await asyncio.to_thread(mailer.send, settings.mail, to, subject, page, plain)
            except Exception as exc:
                log.warning('notice mail failed subject=%r: %s', subject, type(exc).__name__)
        return BackgroundTask(deliver)

    async def signup_page(request: Request) -> Response:
        if not signup_open:
            return Response('not found', status_code=404)
        # 로그인돼 있어도 이 화면은 그대로 보인다(본 화면으로 보내면 "회원가입을 눌렀더니 로그인됐다"로 보인다)
        return Response((STATIC / 'signup.html').read_bytes(), media_type='text/html; charset=utf-8')

    async def signup_api(request: Request) -> Response:
        if not signup_open:
            return JSONResponse({'error': '없는 주소입니다.'}, status_code=404)
        if not (same_origin(request) and request.headers.get(API_HEADER) == API_HEADER_VALUE):
            return JSONResponse({'error': '요청을 확인하지 못했습니다.'}, status_code=403)
        declared = request.headers.get('content-length') or ''
        if not declared.isdigit() or int(declared) > 4096:   # 로그인하지 않은 사람이 보내는 요청이라 본문을 읽기 전에 크기를 본다
            return JSONResponse({'error': '요청이 너무 큽니다.'}, status_code=413)
        try:
            body = json.loads(await request.body())
            name, email, password = (str(body.get(key) or '') for key in ('username', 'email', 'password'))
        except (ValueError, AttributeError):
            return JSONResponse({'error': '요청을 읽지 못했습니다.'}, status_code=400)
        name, email = name.strip(), email.strip()
        if not SIGNUP_NAME.fullmatch(name):
            return JSONResponse({'error': '아이디는 한글·영문·숫자로 2~32자입니다( . _ - 도 쓸 수 있습니다).', 'field': 'username'}, status_code=400)
        if len(email) > 120 or not SIGNUP_EMAIL.fullmatch(email):
            return JSONResponse({'error': '메일 주소를 확인해 주세요.', 'field': 'email'}, status_code=400)
        if not MIN_PASSWORD <= len(password) <= 256 or password.casefold() == name.casefold():
            return JSONResponse({'error': f'비밀번호는 {MIN_PASSWORD}자 이상이고 아이디와 달라야 합니다.', 'field': 'password'}, status_code=400)
        known = database.accounts()
        if users.taken(name) or name.casefold() in {account['name'].casefold() for account in known}:
            return JSONResponse({'error': '이미 쓰이고 있는 아이디입니다.', 'field': 'username'}, status_code=409)
        # 여기부터는 비밀번호 해시 계산(무겁다)과 메일이 따르므로 받는 수를 묶는다
        now, ip = time.time(), client_ip(request)
        asked_at[:] = [moment for moment in asked_at if now - moment < 3600]
        mine = [moment for moment in asked_by.get(ip, []) if now - moment < 3600]
        if len(asked_by) > 5000:
            asked_by.clear()
        waiting = sum(account['status'] == 'pending' for account in known)
        if len(asked_at) >= signup.per_hour or len(mine) >= max(1, signup.per_hour // 2) or waiting >= signup.max_pending:
            log.warning('signup refused (limit) ip=%s waiting=%d', ip, waiting)
            return JSONResponse({'error': '지금은 신청을 받을 수 없습니다. 잠시 뒤 다시 해 보거나 관리자에게 문의해 주세요.'}, status_code=429)
        asked_at.append(now)
        asked_by[ip] = mine + [now]
        hashed = await asyncio.to_thread(hash_password, password)
        try:
            database.add_account(name, email, hashed, now)
        except sqlite3.IntegrityError:                       # 그사이 같은 아이디로 신청이 들어왔다
            return JSONResponse({'error': '이미 쓰이고 있는 아이디입니다.', 'field': 'username'}, status_code=409)
        log.info('signup asked name=%r ip=%s', name, ip)
        approve, reject = account_commands(name)
        page, plain = mailer.notice(
            '가입 신청이 들어왔습니다', [('아이디', name), ('메일', email), ('신청한 때', time.strftime('%Y-%m-%d %H:%M', time.localtime(now)))],
            f'{briefing.app_url}/?view=accounts' if briefing.app_url else '', '검토하러 가기',
            guide=[('화면에서 등록하기', [f'{signup.admin} 계정으로 로그인합니다.', '왼쪽 메뉴의 "계정"을 엽니다.', f'"{name}" 줄에서 승인 또는 거절을 누릅니다.'], []),
                   ('서버 터미널에서 등록하기', ['서버에 접속해 아래 명령을 그대로 실행합니다. 서버를 다시 띄울 필요는 없습니다.'], [approve, reject]),
                   ('알아 둘 것', ['승인하면 그 아이디로 바로 로그인할 수 있고, 신청한 사람에게 승인 메일이 갑니다.',
                                 '거절하면 신청이 지워지고, 신청한 사람에게는 알리지 않습니다.',
                                 '이미 등록한 계정을 지우는 일은 화면의 "계정" 메뉴에서만 됩니다(그 계정의 대화와 문서도 함께 지워집니다).'], [])])
        return JSONResponse({'ok': True}, background=notice_task(signup.notify or emails.get(signup.admin, ''), f'가입 신청: {name}', page, plain))

    async def accounts_api(request: Request) -> Response:
        """관리자 화면: 가입 신청 검토(approve·reject), 등록된 계정의 정지(suspend)·해제(resume)·지우기(remove)·재설정 메일(reset),
        계정마다의 최근 접속·사용량. ?name= 을 주면 그 계정의 접속 기록과 날별 사용량."""
        session = api_guard(request, write=request.method != 'GET')
        if isinstance(session, Response):
            return session
        if not signup_open or session.user != signup.admin:
            return JSONResponse({'error': '없는 주소입니다.'}, status_code=404)
        if request.method == 'GET' and request.query_params.get('name'):
            name = request.query_params['name']
            since = (datetime.now() - timedelta(days=30)).strftime('%Y-%m-%d')
            return JSONResponse({'name': name, 'visits': database.visits(name, 100), 'usage': database.usage(since, name)})
        told = None
        if request.method == 'POST':
            try:
                body = json.loads(await request.body())
                name, action = str(body.get('name') or ''), str(body.get('action') or '')
            except (ValueError, AttributeError):
                name = action = ''
            if action == 'reset':
                if not users.known(name) or not resettable(name):
                    return JSONResponse({'error': '메일 주소가 없거나 패스키로만 들어오는 계정이라 보낼 수 없습니다.'}, status_code=400)
                told = reset_link(name, request)
            else:
                account = registered(name)
                allowed = {('approve', 'pending'), ('reject', 'pending'), ('remove', 'active'), ('remove', 'suspended'), ('suspend', 'active'), ('resume', 'suspended')}
                if account is None or (action, account['status']) not in allowed:
                    return JSONResponse({'error': '그 신청이나 계정을 찾지 못했습니다.'}, status_code=404)
                if action == 'approve':
                    if not users.add(name, account['password_hash']):
                        return JSONResponse({'error': '이미 쓰이고 있는 아이디라 등록할 수 없습니다. 거절한 뒤 다른 아이디로 신청받으세요.'}, status_code=409)
                    database.activate_account(name, time.time())
                    emails.setdefault(name, account['email'])
                    page, plain = mailer.notice('가입이 승인되었습니다', [('아이디', name)], briefing.app_url, '로그인하러 가기')
                    told = notice_task(account['email'], '가입이 승인되었습니다', page, plain)
                elif action == 'suspend':                        # 남긴 것은 두고 로그인만 막는다
                    database.set_account(name, status='suspended')
                    users.remove(name)
                    sessions.drop_user(name)
                elif action == 'resume':
                    if not users.add(name, account['password_hash']):
                        return JSONResponse({'error': '이미 쓰이고 있는 아이디라 되살릴 수 없습니다.'}, status_code=409)
                    database.set_account(name, status='active')
                    emails.setdefault(name, account['email'])        # 정지된 채 서버가 떴으면 주소를 모른다
                elif action == 'reject':
                    database.delete_account(name)
                else:
                    remove_account(name)
            log.info('account %s name=%r by=%s', action, name, session.user)
        return JSONResponse(admin_listing(), background=told)

    def admin_listing() -> dict[str, Any]:
        accounts = database.accounts()
        listed = [{key: account[key] for key in ('name', 'email', 'status', 'created', 'decided')} for account in accounts]
        now = datetime.now()
        today, month = now.strftime('%Y-%m-%d'), now.strftime('%Y-%m-01')
        totals: dict[str, dict[str, dict[str, int]]] = {}
        for row in database.usage(month):
            for span in ('month', 'today') if row['day'] == today else ('month',):
                kept = totals.setdefault(row['user'], {}).setdefault(span, dict.fromkeys(database.USAGE, 0))
                for key in database.USAGE:
                    kept[key] += row[key]
        last = database.last_visits()
        names = [str(entry.get('name')) for entry in settings.users] + [account['name'] for account in accounts if account['status'] in ('active', 'suspended')]
        people = []
        for name in dict.fromkeys(names):
            entry = next((account for account in accounts if account['name'] == name), None)
            empty = dict.fromkeys(database.USAGE, 0)
            people.append({'name': name, 'email': emails.get(name) or (entry or {}).get('email', ''), 'kind': 'config' if name in users.configured else 'signup',
                           'status': entry['status'] if entry else 'active', 'created': entry['created'] if entry else 0,
                           'verified': name in users.configured or bool(entry and entry['verified']), 'passkeys': len(database.passkeys(name)),
                           'passkey_only': name in users.passkey_only, 'last': last.get(name),
                           'today': totals.get(name, {}).get('today', empty), 'month': totals.get(name, {}).get('month', empty), 'files': store.size(name)})
        return {'pending': [entry for entry in listed if entry['status'] == 'pending'], 'active': [entry for entry in listed if entry['status'] == 'active'],
                'people': people, 'credit': geo.CREDIT, 'credit_url': geo.CREDIT_URL, 'located': places.path is not None and places.path.is_file()}

    # ── 계정 설정: 비밀번호·메일 주소·메일 받기·패스키·계정 지우기 ─────────────────
    # 설정 파일에 적힌 계정(관리자)은 설정 파일을 고쳐 쓰고, 가입으로 생긴 계정은 저장소를 고친다.
    codes: dict[str, dict[str, Any]] = {}                    # 계정 → 메일 주소 확인 코드
    resets: dict[str, dict[str, Any]] = {}                   # 재설정 링크 토큰의 해시 → 계정
    reset_asked: dict[str, list[float]] = {}                 # 접속 주소별 재설정 요청 시각
    passkey_logins: dict[str, tuple[bytes, float]] = {}      # 패스키 로그인 확인 → (challenge, 만료 시각)

    def resettable(user: str = '') -> bool:
        """비밀번호를 메일로 재설정할 수 있는지. 패스키로만 들어오는 계정은 메일만으로 비밀번호를 되살릴 수 없게 막는다."""
        if user and user in users.configured and not settings.config:      # 고쳐 쓸 설정 파일이 없다
            return False
        return bool(settings.mail.username and (database is not None or not user)) and (not user or (bool(emails.get(user)) and user not in users.passkey_only))

    def registered(user: str) -> dict[str, Any] | None:
        return next((entry for entry in database.accounts() if entry['name'] == user), None) if database is not None else None

    def write_config(user: str, values: dict[str, Any]) -> None:
        if not settings.config:
            raise configfile.ConfigError('설정 파일 없이 띄운 서버라 바꿀 수 없습니다')
        configfile.set_user(settings.config, user, values)
        for entry in settings.users:                         # 서버가 들고 있는 설정 값도 맞춘다(다시 띄우지 않아도 되게)
            if isinstance(entry, dict) and entry.get('name') == user:
                for key, value in values.items():
                    if value is None:
                        entry.pop(key, None)
                    else:
                        entry[key] = value

    def save_password(user: str, hashed: str) -> None:
        if user in users.configured:
            write_config(user, {'password_hash': hashed, 'password': None})
        else:
            database.set_account(user, password_hash=hashed)
        users.set_hash(user, hashed)
        sessions.drop_user(user)                             # 다른 곳의 로그인은 모두 끊는다(바꾼 사람에게는 새 로그인을 준다)
        for key in [key for key, entry in resets.items() if entry['user'] == user]:
            resets.pop(key, None)

    def save_email(user: str, address: str) -> None:
        if user in users.configured:
            write_config(user, {'email': address})
        else:
            database.set_account(user, email=address, verified=time.time())
        emails[user] = address

    def password_problem(user: str, password: str) -> str:
        if not MIN_PASSWORD <= len(password) <= 256 or password.casefold() == user.casefold():
            return f'비밀번호는 {MIN_PASSWORD}자 이상이고 아이디와 달라야 합니다.'
        return ''

    def account_info(user: str) -> dict[str, Any]:
        entry = registered(user)
        keys = database.passkeys(user) if database is not None else []
        return {'name': user, 'email': emails.get(user, ''), 'verified': user in users.configured or bool(entry and entry.get('verified')),
                'configured': user in users.configured, 'mail': not (database is not None and profile_of(user).get('mail_off')),
                'mail_ready': bool(settings.mail.username), 'passkey_only': user in users.passkey_only,
                'passkeys': [{'id': key['id'], 'name': key['name'], 'created': key['created'], 'used': key['used']} for key in keys],
                'deletable': user not in users.configured and entry is not None, 'pending_email': (codes.get(user) or {}).get('email', '')}

    async def account_api(request: Request) -> Response:
        session = api_guard(request, write=request.method != 'GET')
        if isinstance(session, Response):
            return session
        user = session.user
        if request.method == 'GET':
            return JSONResponse(account_info(user))
        try:
            body = json.loads(await request.body())
            action = str(body.get('action') or '')
        except (ValueError, AttributeError):
            return JSONResponse({'error': '요청을 읽지 못했습니다.'}, status_code=400)
        now = time.time()

        def confirm(password: str) -> Response | None:
            """비밀번호를 다시 묻는 일. 틀리는 수를 로그인과 같은 한도로 센다."""
            key = f'confirm:{user}'
            if throttle.locked_for(key):
                return JSONResponse({'error': '여러 번 틀려 잠시 잠겼습니다. 잠시 뒤 다시 해 보세요.'}, status_code=429)
            if not users.matches(user, password):
                throttle.failure(key)
                return JSONResponse({'error': '지금 비밀번호가 맞지 않습니다.', 'field': 'current'}, status_code=400)
            throttle.success(key)
            return None
        try:
            if action == 'password':
                current_password, password = str(body.get('current') or ''), str(body.get('password') or '')
                refused = confirm(current_password)
                if refused:
                    return refused
                problem = password_problem(user, password) or ('지금 비밀번호와 달라야 합니다.' if password == current_password else '')
                if problem:
                    return JSONResponse({'error': problem, 'field': 'password'}, status_code=400)
                save_password(user, await asyncio.to_thread(hash_password, password))
                log.info('password changed user=%s', user)
                return signed_in(JSONResponse(account_info(user)), user, request)
            if action == 'email_code':
                address = str(body.get('email') or '').strip()
                if len(address) > 120 or not SIGNUP_EMAIL.fullmatch(address):
                    return JSONResponse({'error': '메일 주소를 확인해 주세요.', 'field': 'email'}, status_code=400)
                if address.casefold() == emails.get(user, '').casefold():
                    return JSONResponse({'error': '지금 쓰는 주소와 같습니다.', 'field': 'email'}, status_code=400)
                if not settings.mail.username:
                    return JSONResponse({'error': '메일을 보낼 설정이 없어 주소를 확인할 수 없습니다.'}, status_code=400)
                sent = [moment for moment in (codes.get(user) or {}).get('sent', []) if now - moment < 3600]
                if sent and now - sent[-1] < 60 or len(sent) >= 5:
                    return JSONResponse({'error': '확인 코드를 방금 보냈습니다. 잠시 뒤 다시 보내 주세요.'}, status_code=429)
                code = f'{secrets.randbelow(10 ** 6):06d}'
                codes[user] = {'email': address, 'digest': hashlib.sha256(code.encode()).hexdigest(), 'until': now + CODE_SECONDS, 'tries': 0, 'sent': sent + [now]}
                page, plain = mailer.notice('메일 주소 확인', [('확인 코드', code), ('아이디', user)], '', '')
                return JSONResponse(account_info(user), background=notice_task(address, f'확인 코드 {code}', page, plain))
            if action == 'email_confirm':
                entry, code = codes.get(user) or {}, str(body.get('code') or '').strip()
                if not entry.get('digest') or now > entry['until'] or entry['tries'] >= 5:
                    if entry:                                    # 코드는 버리되 보낸 기록은 남긴다(다시 보내는 한도가 풀리지 않게)
                        codes[user] = {'sent': entry.get('sent', [])}
                    return JSONResponse({'error': '확인 코드가 만료되었습니다. 다시 보내 주세요.', 'field': 'code'}, status_code=400)
                if not hmac.compare_digest(hashlib.sha256(code.encode()).hexdigest(), entry['digest']):
                    entry['tries'] += 1
                    return JSONResponse({'error': '확인 코드가 맞지 않습니다.', 'field': 'code'}, status_code=400)
                codes[user] = {'sent': entry.get('sent', [])}
                save_email(user, entry['email'])
                log.info('email changed user=%s', user)
                return JSONResponse(account_info(user))
            if action == 'mail' and database is not None:
                keep_profile(user, mail_off=body.get('on') is False)
                return JSONResponse(account_info(user))
            if action == 'passkey_remove' and database is not None:
                if not database.delete_passkey(user, str(body.get('id') or '')):
                    return JSONResponse({'error': '그 패스키를 찾지 못했습니다.'}, status_code=404)
                if user in users.passkey_only and not database.passkeys(user):      # 마지막 패스키를 지우면 비밀번호 로그인을 되살린다(들어올 길이 없어지지 않게)
                    write_config(user, {'passkey_only': None})
                    users.passkey_only.discard(user)
                return JSONResponse(account_info(user))
            if action == 'passkey_rename' and database is not None:
                label = ' '.join(str(body.get('name') or '').split())
                if not 1 <= len(label) <= 40:
                    return JSONResponse({'error': '이름은 1~40자여야 합니다.', 'field': 'name'}, status_code=400)
                if not database.rename_passkey(user, str(body.get('id') or ''), label):
                    return JSONResponse({'error': '그 패스키를 찾지 못했습니다.'}, status_code=404)
                return JSONResponse(account_info(user))
            if action == 'passkey_only' and user in users.configured and database is not None:
                on = body.get('on') is True
                if on and not database.passkeys(user):
                    return JSONResponse({'error': '먼저 패스키를 등록해 주세요.'}, status_code=400)
                write_config(user, {'passkey_only': True if on else None})
                (users.passkey_only.add if on else users.passkey_only.discard)(user)
                log.info('passkey_only=%s user=%s', on, user)
                return JSONResponse(account_info(user))
            if action == 'delete' and user not in users.configured and registered(user) is not None:
                refused = confirm(str(body.get('password') or ''))
                if refused:
                    return refused
                remove_account(user)
                log.info('account deleted by owner user=%s', user)
                response = JSONResponse({'ok': True})
                response.delete_cookie(COOKIE, path='/')
                return response
        except configfile.ConfigError as exc:
            log.error('config write failed user=%s: %s', user, exc)
            return JSONResponse({'error': f'설정 파일을 고치지 못했습니다: {exc}'}, status_code=500)
        return JSONResponse({'error': '할 수 없는 요청입니다.'}, status_code=400)

    def remove_account(name: str) -> None:
        """가입으로 생긴 계정을 지운다: 로그인도, 남긴 것도 모두(같은 아이디로 다시 가입한 사람이 물려받지 않게)."""
        database.delete_account(name)
        users.remove(name)
        emails.pop(name, None)
        sessions.drop_user(name)
        conversations.purge(name)
        store.purge(name)
        database.forget(name)
        checklists.forget(name)
        codes.pop(name, None)                                # 보내 둔 확인 코드·재설정 링크도(같은 아이디로 다시 가입한 사람이 쓰지 못하게)
        for key in [key for key, entry in resets.items() if entry['user'] == name]:
            resets.pop(key, None)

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

    async def passkey_api(request: Request) -> Response:
        """등록(로그인한 사람): step=options → step=finish. 로그인(아무나): step=login_options → step=login."""
        import webauthn
        from webauthn.helpers import bytes_to_base64url
        from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor, ResidentKeyRequirement,
                                              UserVerificationRequirement)
        if database is None:
            return JSONResponse({'error': '패스키를 둘 곳이 없습니다.'}, status_code=404)
        refused = guest_api(request, limit=16384)
        if refused:
            return refused
        try:
            body = json.loads(await request.body())
            step = str(body.get('step') or '')
        except (ValueError, AttributeError):
            return JSONResponse({'error': '요청을 읽지 못했습니다.'}, status_code=400)
        rp_id, origin = relying_party(request)
        now, ip = time.time(), client_ip(request)
        if step in ('login_options', 'login'):
            if ip_throttle.locked_for(ip):
                return JSONResponse({'error': '로그인 시도가 많아 잠시 잠겼습니다.'}, status_code=429)
            if step == 'login_options':
                for key in [key for key, (_, until) in passkey_logins.items() if until < now] + (list(passkey_logins)[:500] if len(passkey_logins) > 2000 else []):
                    passkey_logins.pop(key, None)
                options = webauthn.generate_authentication_options(rp_id=rp_id, user_verification=UserVerificationRequirement.REQUIRED)
                token = secrets.token_urlsafe(18)
                passkey_logins[token] = (options.challenge, now + PASSKEY_SECONDS)
                return JSONResponse({'token': token, 'options': json.loads(webauthn.options_to_json(options))})
            challenge, until = passkey_logins.pop(str(body.get('token') or ''), (b'', 0.0))
            credential = body.get('credential') if isinstance(body.get('credential'), dict) else {}
            stored = database.passkey(str(credential.get('id') or ''))
            try:
                if not challenge or until < now or stored is None or not users.known(stored['user']):
                    raise ValueError('unknown')
                checked = webauthn.verify_authentication_response(credential=credential, expected_challenge=challenge, expected_rp_id=rp_id,
                                                                  expected_origin=origin, credential_public_key=stored['public_key'],
                                                                  credential_current_sign_count=stored['sign_count'], require_user_verification=True)
            except Exception as exc:
                ip_throttle.failure(ip)
                log.warning('passkey login failed ip=%s: %s', ip, type(exc).__name__)
                return JSONResponse({'error': '패스키를 확인하지 못했습니다.'}, status_code=400)
            database.used_passkey(stored['id'], checked.new_sign_count, now)
            log.info('login ok (passkey) user=%s ip=%s', stored['user'], ip)
            record_visit(stored['user'], request, force=True)
            return signed_in(JSONResponse({'ok': True}), stored['user'], request)
        session = current(request)
        if session is None:
            return JSONResponse({'error': '로그인이 필요합니다.'}, status_code=401)
        user = session.user
        if step == 'options':
            if len(database.passkeys(user)) >= 10:
                return JSONResponse({'error': '패스키는 10개까지 둘 수 있습니다.'}, status_code=400)
            options = webauthn.generate_registration_options(
                rp_id=rp_id, rp_name='R&D 검색', user_name=user, user_id=hashlib.sha256(f'rnd-chat user {user}'.encode()).digest()[:16],
                authenticator_selection=AuthenticatorSelectionCriteria(resident_key=ResidentKeyRequirement.REQUIRED,
                                                                       user_verification=UserVerificationRequirement.REQUIRED),
                exclude_credentials=[PublicKeyCredentialDescriptor(id=webauthn.base64url_to_bytes(key['id'])) for key in database.passkeys(user)])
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
            if database.passkey(bytes_to_base64url(checked.credential_id)) is not None:        # 이미 있는 패스키(남의 것을 덮어쓰지 못하게)
                return JSONResponse({'error': '이미 등록된 패스키입니다.'}, status_code=409)
            label = str(body.get('name') or '').strip()[:40] or _agent(request.headers.get('user-agent', ''))
            database.add_passkey(bytes_to_base64url(checked.credential_id), user, checked.credential_public_key, checked.sign_count, label, now)
            log.info('passkey added user=%s name=%r', user, label)
            return JSONResponse(account_info(user))
        return JSONResponse({'error': '할 수 없는 요청입니다.'}, status_code=400)

    # ── 비밀번호 찾기: 등록된 메일로 재설정 링크를 보낸다 ──
    async def reset_page(request: Request) -> Response:
        if not resettable():
            return Response('not found', status_code=404)
        return Response((STATIC / 'reset.html').read_bytes(), media_type='text/html; charset=utf-8')

    def reset_link(user: str, request: Request) -> BackgroundTask | None:
        token = secrets.token_urlsafe(32)
        for key in [key for key, entry in resets.items() if entry['until'] < time.time()]:
            resets.pop(key, None)
        resets[hashlib.sha256(token.encode()).hexdigest()] = {'user': user, 'until': time.time() + RESET_SECONDS}
        base = briefing.app_url or relying_party(request)[1]
        page, plain = mailer.notice('비밀번호 재설정', [('아이디', user), ('유효 시간', f'{RESET_SECONDS // 60}분')], f'{base}/reset?token={token}', '새 비밀번호 정하기')
        return notice_task(emails[user], '비밀번호 재설정', page, plain)

    async def reset_api(request: Request) -> Response:
        if not resettable():
            return JSONResponse({'error': '없는 주소입니다.'}, status_code=404)
        refused = guest_api(request, limit=2048)
        if refused:
            return refused
        try:
            body = json.loads(await request.body())
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return JSONResponse({'error': '요청을 읽지 못했습니다.'}, status_code=400)
        now, ip = time.time(), client_ip(request)
        if body.get('token'):                                # 링크를 받아 새 비밀번호를 정한다
            entry = resets.get(hashlib.sha256(str(body['token']).encode()).hexdigest())
            if not entry or entry['until'] < now or not users.known(entry['user']) or not resettable(entry['user']):
                return JSONResponse({'error': '링크가 만료되었습니다. 비밀번호 찾기를 다시 해 주세요.'}, status_code=400)
            password = str(body.get('password') or '')
            problem = password_problem(entry['user'], password)
            if problem:
                return JSONResponse({'error': problem, 'field': 'password'}, status_code=400)
            try:
                save_password(entry['user'], await asyncio.to_thread(hash_password, password))
            except configfile.ConfigError as exc:
                return JSONResponse({'error': f'설정 파일을 고치지 못했습니다: {exc}'}, status_code=500)
            log.info('password reset user=%s ip=%s', entry['user'], ip)
            return JSONResponse({'ok': True})
        asked = [moment for moment in reset_asked.get(ip, []) if now - moment < 3600]
        if len(reset_asked) > 5000:
            reset_asked.clear()
        if len(asked) >= 5:
            return JSONResponse({'error': '요청이 많습니다. 잠시 뒤 다시 해 주세요.'}, status_code=429)
        reset_asked[ip] = asked + [now]
        wanted = str(body.get('name') or '').strip()[:120]
        user = next((name for name in users.names if wanted and (name == wanted or emails.get(name, '').casefold() == wanted.casefold())), None)
        told = None
        if user is not None and resettable(user):
            told = reset_link(user, request)
            log.info('password reset asked user=%s ip=%s', user, ip)
        return JSONResponse({'ok': True}, background=told)     # 계정이 있든 없든 같은 답(있는 아이디를 캐내지 못하게)

    async def login(request: Request) -> Response:
        if not same_origin(request):
            return RedirectResponse('/login?error=origin', status_code=303)
        form = await request.form()
        name, password = str(form.get('username') or '').strip()[:64], str(form.get('password') or '')
        onward = 'accounts' if form.get('next') == 'accounts' else ''      # 로그인한 뒤 갈 곳(알림 메일의 "검토하러 가기"). 정해 둔 값만 받는다
        ip = client_ip(request)
        if throttle.locked_for(name) or ip_throttle.locked_for(ip):
            log.warning('login blocked (locked) name=%r ip=%s', name, ip)
            return RedirectResponse('/login?error=locked' + ('&next=accounts' if onward else ''), status_code=303)
        adopt(name)
        if not users.verify(name, password):
            throttle.failure(name)
            ip_throttle.failure(ip)
            log.warning('login failed name=%r ip=%s', name, ip)
            return RedirectResponse('/login?error=1' + ('&next=accounts' if onward else ''), status_code=303)
        throttle.success(name)
        log.info('login ok user=%s ip=%s', name, ip)
        record_visit(name, request, force=True)
        return signed_in(RedirectResponse('/?view=accounts' if onward else '/', status_code=303), name, request)

    def signed_in(response: Response, name: str, request: Request) -> Response:
        response.set_cookie(COOKIE, sessions.create(name, users.stamp(name)), max_age=int(sessions.lifetime), httponly=True, samesite='strict',
                            secure=is_https(request), path='/')
        return response

    async def logout(request: Request) -> Response:
        if not same_origin(request):
            return RedirectResponse('/', status_code=303)
        sessions.delete(request.cookies.get(COOKIE))
        response = RedirectResponse('/login', status_code=303)
        response.delete_cookie(COOKIE, path='/')
        return response

    async def me(request: Request) -> Response:
        session = api_guard(request, write=False)
        if isinstance(session, Response):
            return session
        return JSONResponse({'name': session.user, 'servers': [{'name': server.name, 'ok': server.name not in hub.unavailable}
                                                              for server in hub.servers] if state['refreshed'] else [],
                             'model': settings.llm.model, 'max_question_chars': web.max_question_chars,
                             'conditions': conditions_of(session.user), 'choices': conditions.CHOICES,
                             **({'admin': True, 'signups': len(database.accounts('pending'))} if signup_open and session.user == signup.admin else {})})

    async def conditions_api(request: Request) -> Response:
        """검색 조건을 바꾼다. 받은 값은 고를 수 있는 것만 남기고 계정에 저장한다."""
        session = api_guard(request, write=True)
        if isinstance(session, Response):
            return session
        try:
            chosen = conditions.clean(json.loads(await request.body() or b'{}'))
        except ValueError:
            return JSONResponse({'error': '요청 형식이 잘못되었습니다.'}, status_code=400)
        if database is not None:
            keep_profile(session.user, conditions=chosen)
        else:
            loose[session.user] = chosen
        return JSONResponse({'conditions': chosen})

    async def conversation_list(request: Request) -> Response:
        """GET: 대화 목록. DELETE: 에이전트 대화 말고 모든 대화를 지운다(올린·만든 파일은 문서 목록에 남는다)."""
        session = api_guard(request, write=request.method != 'GET')
        if isinstance(session, Response):
            return session
        if request.method == 'DELETE':
            conversations.drop_plain(session.user)
            log.info('plain conversations deleted user=%s', session.user)
        return JSONResponse({'conversations': conversations.list(session.user)})

    async def conversation(request: Request) -> Response:
        session = api_guard(request, write=request.method != 'GET')
        if isinstance(session, Response):
            return session
        conversation_id = request.path_params['conversation_id']
        if request.method == 'DELETE':
            return JSONResponse({'deleted': conversations.delete(session.user, conversation_id)})
        if request.method == 'PATCH':
            try:
                title = ' '.join(str(json.loads(await request.body()).get('title') or '').split())[:80]
            except (ValueError, AttributeError):
                title = ''
            if not title:
                return JSONResponse({'error': '제목은 1~80자여야 합니다.'}, status_code=400)
            if not conversations.rename(session.user, conversation_id, title):
                return JSONResponse({'error': '없는 대화입니다.'}, status_code=404)
            return JSONResponse({'id': conversation_id, 'title': title})
        item = conversations.get(session.user, conversation_id)     # 남의 대화는 id 를 알아도 볼 수 없다(계정별로 따로 둔다)
        return JSONResponse(item) if item else JSONResponse({'error': '없는 대화입니다.'}, status_code=404)

    async def chat(request: Request) -> Response:
        session = api_guard(request, write=True)
        if isinstance(session, Response):
            return session
        try:
            body = json.loads(await request.body() or b'{}')
            question = str(body.get('message') or '').strip()
            conversation_id = body.get('conversation_id')
            regenerate = body.get('regenerate') is True
            wanted = body.get('attachments') or []
            ask_id, answers = body.get('ask_id'), body.get('answers')          # 질문 카드에 대한 답(cards.read_answers)
        except (ValueError, AttributeError):
            return JSONResponse({'error': '요청 형식이 잘못되었습니다.'}, status_code=400)
        previous = conversations.get(session.user, conversation_id) if isinstance(conversation_id, str) else None
        if conversation_id and previous is None:
            return JSONResponse({'error': '없는 대화입니다.'}, status_code=404)
        earlier = previous['messages'] if previous else []
        answered, pairs = None, []                   # 질문 카드에 답한 것이면: 그 카드가 실린 답 메시지, 대화에 둘 [{question, answer}]
        if regenerate:                               # 마지막 질문을 다시 묻고, 그 답을 새 답으로 바꾼다
            if (len(earlier) < 2 or (previous.get('kind') == 'brief' and len(earlier) == 2) or earlier[-2].get('auto')       # 브리핑·맡긴 일의 결과는 질문에서 나온 답이 아니다
                    or earlier[-2].get('role') != 'user' or earlier[-1].get('role') != 'assistant'):      # 에이전트가 혼자 올린 글, 지워서 짝이 깨진 차례
                return JSONResponse({'error': '다시 만들 답이 없습니다.'}, status_code=400)
            asked, earlier = earlier[-2], earlier[:-2]
            question, attached = asked['content'], asked.get('files') or []
        else:
            if ask_id is not None:                       # 카드의 답으로 모델에 보낼 글을 만든다(message 는 비어도 되고, 있으면 덧붙인다)
                answered = cards.find_ask(earlier, ask_id)
                if answered is None:
                    return JSONResponse({'error': '없는 질문 카드입니다.'}, status_code=404)
                if answered['ask'].get('answered'):
                    return JSONResponse({'error': '이미 답한 질문 카드입니다.'}, status_code=409)
                if len(question) > web.max_question_chars:
                    return JSONResponse({'error': f'질문은 1~{web.max_question_chars}자여야 합니다.'}, status_code=400)
                try:
                    question, pairs = cards.read_answers(answered['ask'], answers, question)
                except cards.CardError as exc:
                    return JSONResponse({'error': str(exc)}, status_code=400)
            elif not question or len(question) > web.max_question_chars:
                return JSONResponse({'error': f'질문은 1~{web.max_question_chars}자여야 합니다.'}, status_code=400)
            if not isinstance(wanted, list) or len(wanted) > MAX_ATTACHMENTS or not all(isinstance(item, str) for item in wanted):
                return JSONResponse({'error': f'첨부는 {MAX_ATTACHMENTS}개까지입니다.'}, status_code=400)
            attached = []
            for file_id in wanted:
                found = store.get(session.user, file_id)
                # 올린 문서뿐 아니라 만들거나 고친 문서도 붙일 수 있다(문서 목록의 "이 문서 고치기"). 제 계정의 것만 찾아지므로 남의 파일은 붙지 않는다
                if found is None or found[0].get('kind') not in ATTACHABLE:
                    return JSONResponse({'error': '첨부한 파일을 찾을 수 없습니다. 다시 올려 주세요.'}, status_code=400)
                attached.append(found[0])
        if session.busy:
            return JSONResponse({'error': '앞선 질문에 답하는 중입니다.'}, status_code=409)
        if answered is not None:
            answered['ask']['answered'] = True       # 다른 창에서 같은 카드에 또 답하지 못하게 바로 막는다(답을 못 만들면 되돌린다)
        queue: asyncio.Queue = asyncio.Queue()
        created: list[dict[str, Any]] = []
        card: dict[str, Any] = {'ask': None, 'checklist': None}      # 이번 답이 띄운 질문 카드, 만들거나 고친 체크리스트의 id

        log_steps = StepLog()                             # 도구 사용 내역(대화를 다시 열어도 볼 수 있게 답과 함께 둔다)
        steps = log_steps.steps
        # 진행 단계(stage)를 화면에 알린다: thinking = 도구 결과를 받고 모델이 다음을 정하는 중, writing = 답을 쓰기 시작함,
        # checking = 전체 확인(review_all) 중. agent.run 은 한 차례의 도구들을 부르는 동안 이벤트 사이에 쉬지 않으므로(결과 → 다음 호출이
        # 같은 순간에 이어진다), 결과 뒤에 다음 호출 없이 실제로 기다리게 될 때(= 모델을 다시 부를 때)만 thinking 이 나간다.
        flow = {'pending': False, 'writing': False}
        loop = asyncio.get_running_loop()

        def after_tools() -> None:
            if flow['pending']:
                flow['pending'] = False
                queue.put_nowait({'type': 'stage', 'stage': 'thinking'})

        async def listen(event: dict[str, Any]) -> None:
            kind = event['type']
            log_steps.on(event)
            if kind in ('tool_call', 'tool_result'):
                event = {**event, 'at': round(time.time(), 3)}       # 화면이 단계마다 걸린 시간을 보인다
            if kind in ('tool_call', 'delta', 'answer', 'reset'):
                flow['pending'] = False
            if kind == 'file':
                created.append(event['file'])
            elif kind == 'ask':
                card['ask'] = event['ask']
            elif kind == 'checklist':
                card['checklist'] = event['checklist']['id']
            elif kind in ('tool_call', 'reset'):
                flow['writing'] = False
            elif kind == 'tool_result':
                flow['pending'] = True
                loop.call_soon(after_tools)
            elif kind == 'delta' and not flow['writing']:
                flow['writing'] = True
                await queue.put({'type': 'stage', 'stage': 'writing'})
            await queue.put(event)
            if kind == 'tool_call' and event['name'] == sweep.NAME:
                await queue.put({'type': 'stage', 'stage': 'checking'})

        async def work() -> None:
            kept = False
            try:
                history = [await model_message(session.user, message, False) for message in _for_model(earlier[-CONTEXT_MESSAGES:])]
                history.append(await model_message(session.user, _message('user', question, attached), True))
                if gate.locked():
                    await queue.put({'type': 'queued'})
                desk = desk_on and previous is not None and previous.get('kind') == 'assistant'      # 에이전트 대화에서만 일을 맡길 수 있다
                sources = Sources(previous['sources'] if previous else [])
                # 질문 카드·체크리스트·메일 도구는 모든 대화에 준다. 맡긴 일·메모 도구는 에이전트 대화에만
                extra = cards.Tools(session.user, checklists, store.has, desk_for(session.user) if desk else None, previous['id'] if previous else '')
                local = LocalTools(store, session.user, previews, sources, extra=[extra, mailbox_for(session.user, sources)])
                # 앞선 답에서 쓰인 출처 번호를 알려 줘, 이어지는 질문에서도 같은 번호로 가리키게 한다
                local.system_note = sources.note(set().union(*(cited_numbers(message['content']) for message in earlier if message['role'] == 'assistant')))
                # 앞선 차례에 무엇을 찾았고 그중 얼마나 봤는지도 알려 준다(앞선 답의 목록에서만 골라 답하지 않게)
                local.system_note += agent.earlier_searches([message.get('steps') or [] for message in earlier[-CONTEXT_MESSAGES:] if message['role'] == 'assistant'])
                local.system_note += conditions.note(conditions_of(session.user))
                local.system_note += checklists.note(session.user)
                if desk:
                    local.system_note += tasks.note(database.tasks(session.user), briefing.max_tasks, mail_ok(session.user), briefing.time, notes=notes_of(session.user))
                    if ask_id:                                   # 카드로 받은 답 가운데 사용자의 사정은 메모로 남긴다(다음 공고에서 다시 묻지 않게. 실측: 남기지 않았다)
                        local.system_note += ('\n\n[이번 차례는 질문 카드에 대한 답입니다] 판단을 이어 가기 전에, 답 가운데 다른 공고에서도 쓰일 사용자의 사정'
                                              '(본사·사업장 소재지, 업종, 업력, 신청 주체, 보유 인증·지식재산, 매출·인원 규모 등)을 save_note 로 짧게 적어 두세요. '
                                              '이미 메모에 있는 것은 고쳐 쓰고(note_id), "아직 정해지지 않음"·"건너뜀" 같은 답과 그 공고에만 해당하는 답은 적지 않습니다.')
                async with gate:
                    started = time.monotonic()
                    outcome = await run(history, listen, local)
                count_usage(session.user, outcome, questions=1)
                final, record = _latest_files(created), {'steps': steps, 'seconds': round(time.monotonic() - started, 1), **card}
                if regenerate:
                    for meta in previous['messages'][-1].get('files') or []:      # 바뀌어 사라지는 답의 파일은 더 열 길이 없다
                        store.delete(session.user, meta['id'])
                    item = conversations.replace_answer(session.user, previous['id'], outcome.answer, final, **record)
                else:
                    item = conversations.append(session.user, previous['id'] if previous else None, question, outcome.answer, attached, final,
                                                sources.items, **record)
                if answered is not None:                 # 카드에 대한 답: 사용자 메시지에 [{question, answer}] 를 붙이고 카드를 답한 것으로 남긴다
                    item['messages'][-2]['answers'] = pairs
                    conversations.mark(session.user, item['id'])
                kept = True
                if card['checklist']:
                    checklists.attach(session.user, card['checklist'], item['id'])
                if desk or len(item['sources']) > TIDY_OVER:        # 보통 대화도 검색이 거듭되면 번호가 찬다(실측: 세 번째 질문에서 400개)
                    conversations.tidy(session.user, item['id'])
                await queue.put({'type': 'done', 'conversation_id': item['id'], 'title': item['title'], 'index': len(item['messages']) - 1})
            except LlmError as exc:
                await queue.put({'type': 'error', 'message': str(exc)})
            except (filestore.FileError, editing.EditError) as exc:
                await queue.put({'type': 'error', 'message': str(exc)})
            except Exception:
                log.exception('chat failed user=%s', session.user)
                await queue.put({'type': 'error', 'message': '답을 만드는 중 오류가 났습니다.'})
            finally:
                if answered is not None and not kept:    # 답을 만들지 못했다: 카드에 다시 답할 수 있게 둔다
                    answered['ask']['answered'] = False
                await queue.put(None)

        # 답을 만드는 일은 여기서 바로 시작하고 세션에 걸어 둔다. 응답을 흘려보내기 시작해야만 시작하게 두면,
        # 그 전에 연결이 끊겼을 때 "처리 중"만 남고 풀어 줄 곳이 없다.
        task = session.task = asyncio.create_task(work())
        opened = False

        def abandoned() -> None:
            if not opened and not task.done():           # 아무도 받아 가지 않는 답: 모델 호출을 붙잡고 있지 않는다
                task.cancel()
        asyncio.get_running_loop().call_later(UNOPENED_SECONDS, abandoned)

        async def stream():
            nonlocal opened
            opened = True
            try:
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=15)
                    except asyncio.TimeoutError:
                        yield ': keep-alive\n\n'     # 터널·프록시가 조용한 연결을 끊지 않게
                        continue
                    if event is None:
                        break
                    yield f'data: {json.dumps(event, ensure_ascii=False)}\n\n'
            finally:
                if not task.done():                  # 브라우저가 떠나면 모델 호출도 멈춘다
                    task.cancel()
        return StreamingResponse(stream(), media_type='text/event-stream', headers={'x-accel-buffering': 'no'})

    def download(name: str, kind: str, data: bytes) -> Response:
        # 항상 내려받기로만 준다(브라우저가 열어서 실행하지 않게). 이름은 한글이 깨지지 않게 RFC 5987 로 적는다.
        return Response(data, media_type=filestore.MIME[kind],
                        headers={'content-disposition': f"attachment; filename*=UTF-8''{quote(name)}"})

    async def upload(request: Request) -> Response:
        session = api_guard(request, write=True)
        if isinstance(session, Response):
            return session
        try:
            declared = int(request.headers.get('content-length') or -1)
        except ValueError:
            declared = -1
        if declared < 0:
            return JSONResponse({'error': '파일 크기를 알 수 없는 요청입니다.'}, status_code=411)
        if declared > filestore.MAX_UPLOAD + 64 * 1024:              # 본문을 읽기 전에 거른다
            return JSONResponse({'error': f'파일이 너무 큽니다({filestore.MAX_UPLOAD // 1024 // 1024}MB 이하).'}, status_code=413)
        try:
            form = await request.form(max_files=1, max_fields=4)
            item = form.get('file')
            data = await item.read(filestore.MAX_UPLOAD + 1) if hasattr(item, 'read') else None
        except Exception:
            data = None
        if not data:
            return JSONResponse({'error': '올린 파일을 읽지 못했습니다.'}, status_code=400)
        try:
            kind = filestore.sniff(data)
        except filestore.FileError as exc:
            return JSONResponse({'error': str(exc)}, status_code=400)
        if kind is None:
            return JSONResponse({'error': f'{filestore.ACCEPTED} 파일만 첨부할 수 있습니다.'}, status_code=400)
        # 원본을 그대로 둔다(고칠 때 이 원본을 고친다). 쪽 그림은 여기서 한 번 만들어 둔다.
        meta = store.save(session.user, docs.safe_filename(item.filename, kind, '첨부'), data, kind, origin='upload')
        extra: dict[str, Any] = {'editable': False}
        try:
            parsed = await previews.parsed(session.user, meta, data)
            extra.update(pages=parsed['pages'], shown=parsed['shown'])
        except filestore.FileError as exc:
            if kind == 'pdf':                            # PDF 는 쪽을 못 그리면 쓸 수 없다
                store.delete(session.user, meta['id'])
                return JSONResponse({'error': str(exc)}, status_code=400)
            extra['preview_error'] = str(exc)
        if kind in editing.EDITABLE:
            try:
                outline = await asyncio.to_thread(editing.outline, data, kind)
                extra.update(editable=True, tables=len(outline['tables']), fields=len(outline.get('fields') or []))
            except editing.EditError as exc:
                extra['edit_error'] = str(exc)
                if 'preview_error' in extra:             # 볼 수도 고칠 수도 없는 파일
                    store.delete(session.user, meta['id'])
                    return JSONResponse({'error': str(exc)}, status_code=400)
        meta = store.update(session.user, meta['id'], **extra) or meta
        log.info('upload user=%s name=%r kind=%s bytes=%d pages=%s editable=%s', session.user, meta['name'], kind, meta['size'],
                 meta.get('pages'), meta.get('editable'))
        return JSONResponse(meta)

    async def file(request: Request) -> Response:
        session = api_guard(request, write=request.method != 'GET')
        if isinstance(session, Response):
            return session
        found = store.get(session.user, request.path_params['file_id'])     # 남의 파일은 id 를 알아도 못 받는다
        if found is None:
            return JSONResponse({'error': '없는 파일입니다.'}, status_code=404)
        if request.method == 'DELETE':
            store.delete(session.user, found[0]['id'])
            conversations.drop_file(session.user, found[0]['id'])
            log.info('file deleted user=%s name=%r', session.user, found[0]['name'])
            return JSONResponse({'deleted': True})
        return download(found[0]['name'], found[0]['kind'], found[1])

    async def file_list(request: Request) -> Response:
        """이 계정에 보관된 문서(올린 것, 만든 것, 고친 것)를 대화와 상관없이 최근 것부터."""
        session = api_guard(request, write=False)
        if isinstance(session, Response):
            return session
        where, held = conversations.files(session.user), store.list(session.user)
        replaced = {meta.get('previous') for meta in held if meta.get('previous')}
        listed = []
        for meta in held:
            if meta.get('origin') != 'upload' and meta['id'] in replaced and meta['id'] not in where:
                continue                                 # 한 답 안에서 거쳐 간 중간본(카드로도 보여 주지 않는다)
            entry = {key: meta[key] for key in FILE_FIELDS if key in meta}
            if meta['id'] in where:
                entry['conversation'] = where[meta['id']]
            entry['editable'] = meta['kind'] in editing.EDITABLE
            root = store.get(session.user, meta['root']) if meta.get('root') else None
            if root is not None:                         # 고친 문서: 원본도 받을 수 있게 그 이름을 함께 준다
                entry.update(root=meta['root'], root_name=root[0]['name'])
            listed.append(entry)
        return JSONResponse({'files': listed, 'bytes': sum(int(entry.get('size') or 0) for entry in listed)})

    async def file_info(request: Request) -> Response:
        """파일 정보(쪽 수 포함). 미리보기 창이 연다. 쪽 수를 아직 모르면 여기서 미리보기를 만든다."""
        session = api_guard(request, write=False)
        if isinstance(session, Response):
            return session
        found = store.get(session.user, request.path_params['file_id'])
        if found is None:
            return JSONResponse({'error': '없는 파일입니다.'}, status_code=404)
        meta = found[0]
        problem: dict[str, Any] = {}
        if not meta.get('pages'):
            try:
                pages = await asyncio.to_thread(filestore.pdf_pages, await previews.pdf(session.user, meta, found[1]))
                meta = store.update(session.user, meta['id'], pages=pages) or meta
            except filestore.FileError as exc:
                problem = {'preview_error': str(exc)}
        if meta.get('root') and not store.has(session.user, meta['root']):       # 원본을 지웠으면 견주어 볼 것이 없다
            meta = {key: value for key, value in meta.items() if key != 'root'}
        if meta.get('root'):                             # 미리보기에서 원본을 보는 중에는 원본을 그 이름으로 내려받는다
            problem['root_name'] = store.get(session.user, meta['root'])[0]['name']
        return JSONResponse({**meta, **problem})

    async def file_page(request: Request) -> Response:
        """파일의 한 쪽을 그림으로(미리보기)."""
        session = api_guard(request, write=False)
        if isinstance(session, Response):
            return session
        found = store.get(session.user, request.path_params['file_id'])
        width = PAGE_WIDTHS.get(request.query_params.get('size', 'full'))
        try:
            page = int(request.path_params['page'])
        except ValueError:
            page = 0
        if found is None or width is None or not 1 <= page <= filestore.MAX_PREVIEW_PAGES:
            return JSONResponse({'error': '없는 쪽입니다.'}, status_code=404)
        try:
            image = await previews.page(session.user, found[0], page, width)
        except filestore.FileError as exc:
            return JSONResponse({'error': str(exc)}, status_code=404)
        return Response(image, media_type='image/jpeg', headers={'cache-control': 'private, max-age=3600'})

    async def export(request: Request) -> Response:
        """대화에 있는 답 하나를 문서(docx)나 엑셀(xlsx, 답 안의 표들)로 내려받는다."""
        session = api_guard(request, write=False)
        if isinstance(session, Response):
            return session
        item = conversations.get(session.user, request.path_params['conversation_id'])
        kind = request.query_params.get('format', '')
        try:
            message = item['messages'][int(request.query_params.get('index', ''))]
        except (TypeError, ValueError, IndexError):
            message = None
        if item is None or message is None or message['role'] != 'assistant' or kind not in ('docx', 'xlsx'):
            return JSONResponse({'error': '내보낼 답을 찾지 못했습니다.'}, status_code=404)
        try:
            if kind == 'docx':
                content, cited = renumber(message['content'], item.get('sources') or [])     # 번호를 화면과 같게(처음 나온 순서)
                blocks = docs.markdown_blocks(content) or [{'type': 'paragraph', 'text': ''}]
                if cited:                                # 답의 [번호] 가 가리키는 자료를 문서 끝에 적는다
                    blocks += [{'type': 'heading', 'text': '출처', 'level': 2},
                               {'type': 'bullets', 'items': [f'[{number}] {source["title"]} — {source["url"]}' for number, source in cited]}]
                data = docs.build_docx(blocks, item['title'])
            else:
                tables = docs.markdown_tables(renumber(message['content'], item.get('sources') or [])[0])
                if not tables:
                    return JSONResponse({'error': '이 답에는 표가 없습니다.'}, status_code=400)
                data = docs.build_xlsx(tables)
        except docs.DocumentError as exc:
            return JSONResponse({'error': str(exc)}, status_code=400)
        return download(docs.safe_filename(item['title'], kind), kind, data)

    def desk_state(user: str) -> dict[str, Any]:
        mine = database.tasks(user) if desk_on else []
        item = conversations.assistant(user) if desk_on else None
        return {'available': desk_on, 'conversation_id': item['id'] if item else '', 'updated': item['updated'] if item else 0,
                'started': bool(mine or (item and item['messages'])), 'fields': list(conditions.FIELDS),      # started 가 거짓이면 화면이 첫 만남을 띄운다
                'tasks': [tasks.shown(task, (user, task['id']) in running) for task in mine], 'max_tasks': briefing.max_tasks, 'time': briefing.time,
                'notes': [{key: entry.get(key, '') for key in ('id', 'text', 'by', 'at')} for entry in notes_of(user)] if desk_on else [], 'max_notes': tasks.MAX_NOTES,
                'today': today_of(user) if desk_on else None, 'checklists': checklists.summaries(user),
                'mail': mail_ok(user), 'to': _masked(emails[user]) if mail_ok(user) else '', 'running': any(owner == user for owner, _ in running),
                'delivered': max((float((task.get(key) or {}).get('at') or 0) for task in mine for key in ('last', 'last_now')
                                  if (task.get(key) or {}).get('status') == 'done'), default=0)}

    async def start_agent(user: str, body: dict[str, Any]) -> None:
        """첫 만남: 검색 조건을 저장하고, 고른 것을 메모 한 줄로 적고, 데일리 보고를 만들어(다시 부르면 고쳐) 첫 보고를 바로 시작한다."""
        region = body.get('region') if body.get('region') in conditions.REGIONS else ''
        chosen = conditions.clean({**conditions_of(user), 'region': region, 'nationwide': body.get('nationwide') is not False,
                                   'applicant': body.get('applicant')})
        fields = [field for field in body.get('fields') or [] if field in conditions.FIELDS] if isinstance(body.get('fields'), list) else []
        topics = tasks.clean_topics([*fields, *tasks.clean_topics(str(body.get('extra') or '')[:300])])
        profile, notes = profile_of(user), notes_of(user)
        line = ' · '.join(part for part in ((f'관심 분야: {", ".join(topics)}' if topics else ''), chosen['region'], chosen['applicant']) if part)
        earlier = profile.get('start_note') if any(entry['id'] == profile.get('start_note') for entry in notes) else ''
        noted = earlier
        if line:
            notes, entry = tasks.put_note(notes, line, earlier, by='user')
            noted = entry['id']
        elif earlier:                                            # 이번에는 고른 것이 없다: 지난번에 적은 줄을 지운다
            notes, noted = [entry for entry in notes if entry['id'] != earlier], ''
        keep_profile(user, conditions=chosen, notes=notes, start_note=noted)
        daily = daily_of(user)
        task = tasks.clean({'title': tasks.DAILY_TITLE, 'what': tasks.daily_what(topics, chosen['region'], chosen['applicant']), 'topics': topics,
                            'kind': tasks.DAILY, 'mail': mail_ok(user), 'paused': False, **({} if daily else {'time': briefing.time})}, daily, briefing.time)
        database.save_task(user, task)
        log.info('agent started user=%s topics=%d again=%s', user, len(topics), daily is not None)
        if (user, task['id']) not in running:
            # 첫 보고는 그날의 데일리 보고로 친다(지금 해 보기가 아니다): 그날 정한 시각이 이미 지났으면 같은 날 또 보내지 않고,
            # 아직 오지 않았으면 그 시각의 보고도 그대로 한다
            first = datetime.now().strftime('%H:%M') >= task['time']
            start_job(run_task(user, task['id'], datetime.now().strftime('%Y-%m-%d'), force=not first))
            await asyncio.sleep(0)                               # 하기 시작한 것이 돌려주는 목록에 보이게

    def reset_account(user: str) -> None:
        """처음부터 다시: 그 계정의 대화(에이전트·보통)·파일·맡긴 일·메모·검색 조건·체크리스트를 모두 지운다.
        계정, 로그인, 패스키, 메일 받기 설정(mail_off)은 남는다. 에이전트 대화는 다음에 열 때 빈 것으로 새로 생긴다."""
        mail_off = bool(profile_of(user).get('mail_off'))
        conversations.purge(user)
        store.purge(user)
        checklists.forget(user)
        database.reset(user, {'moved': True, **({'mail_off': True} if mail_off else {})})
        log.info('agent reset user=%s', user)

    async def assistant_api(request: Request) -> Response:
        """GET: 에이전트 대화의 id, 맡긴 일, 메모, 오늘 화면에 보일 것. POST {id, action, …}: 화면에서 하나를 다룬다 —
        일: run | pause | resume | delete | mail_on | mail_off | up | down(day 와 함께, 그날 결과에 대한 반응)
        메모: note_save(text, id 가 있으면 고치기) | note_delete
        첫 만남: start(region, nationwide, fields, extra, applicant)      데일리 보고의 주제: topic_remove(topic)
        지우기: message_delete(index) | clear(에이전트 대화의 글 모두) | reset(처음부터 다시)"""
        session = api_guard(request, write=request.method != 'GET')
        if isinstance(session, Response):
            return session
        user = session.user
        if request.method == 'POST':
            if not desk_on:
                return JSONResponse({'error': '에이전트를 쓸 수 없게 설정되어 있습니다.'}, status_code=403)
            try:
                body = json.loads(await request.body() or b'{}')
                task_id, action = str(body.get('id') or ''), str(body.get('action') or '')
            except (ValueError, AttributeError):
                body, task_id, action = {}, '', ''
            if action == 'start':
                try:
                    await start_agent(user, body)
                except tasks.TaskError as exc:
                    return JSONResponse({'error': str(exc)}, status_code=400)
                return JSONResponse(desk_state(user))
            if action == 'message_delete':
                if not conversations.remove_message(user, conversations.assistant(user)['id'], body.get('index')):
                    return JSONResponse({'error': '그 메시지를 찾지 못했습니다.'}, status_code=404)
                return JSONResponse(desk_state(user))
            if action == 'clear':                                # 에이전트 대화의 글만 지운다(맡긴 일·메모·체크리스트는 남는다)
                conversations.clear(user, conversations.assistant(user)['id'])
                return JSONResponse(desk_state(user))
            if action == 'reset':
                if session.busy:
                    return JSONResponse({'error': '답하는 중에는 지울 수 없습니다. 답이 끝난 뒤 다시 해 주세요.'}, status_code=409)
                reset_account(user)
                return JSONResponse(desk_state(user))
            if action == 'topic_remove':                         # 데일리 보고에서 주제를 뺀다(에이전트가 다시 더하지 않는다)
                daily, topic = daily_of(user), ' '.join(str(body.get('topic') or '').split())
                kept = [entry for entry in (daily or {}).get('topics') or [] if tasks.same_topic(entry) != tasks.same_topic(topic)]
                if daily is None or not topic or len(kept) == len(daily.get('topics') or []):
                    return JSONResponse({'error': '그 주제를 찾지 못했습니다.'}, status_code=404)
                database.save_task(user, {**daily, 'topics': kept, 'added': tasks.added_topics({**daily, 'topics': kept})})
                muted = [entry for entry in profile_of(user).get('muted') or [] if tasks.same_topic(entry) != tasks.same_topic(topic)]
                keep_profile(user, muted=[*muted, topic][-30:])
                return JSONResponse(desk_state(user))
            if action in ('note_save', 'note_delete'):           # 메모를 화면에서 고친다
                notes = notes_of(user)
                try:
                    if action == 'note_delete':
                        if not any(entry['id'] == task_id for entry in notes):
                            raise tasks.TaskError('그 메모를 찾지 못했습니다')
                        notes = [entry for entry in notes if entry['id'] != task_id]
                    else:
                        notes, _ = tasks.put_note(notes, body.get('text'), task_id, by='user')
                except tasks.TaskError as exc:
                    return JSONResponse({'error': str(exc).replace('note_id 의 ', '')}, status_code=400)
                keep_profile(user, notes=notes)
                return JSONResponse(desk_state(user))
            task = next((entry for entry in database.tasks(user) if entry['id'] == task_id), None)
            if task is None or action not in ('run', 'pause', 'resume', 'delete', 'mail_on', 'mail_off', 'up', 'down'):
                return JSONResponse({'error': '그 일을 찾지 못했습니다.'}, status_code=404)
            if action == 'run':
                if (user, task_id) in running:
                    return JSONResponse({'error': '지금 하고 있습니다.'}, status_code=409)
                start_job(run_task(user, task_id, datetime.now().strftime('%Y-%m-%d'), force=True))
                await asyncio.sleep(0)                           # 하기 시작한 것이 아래 목록에 보이게
            elif action == 'delete':
                database.delete_task(user, task_id)
            elif action in ('up', 'down'):                       # 그날 결과에 대한 반응(다음에 할 때 반영한다)
                if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(body.get('day') or '')):
                    return JSONResponse({'error': '어느 날의 결과인지 알 수 없습니다.'}, status_code=400)
                database.save_task(user, tasks.react(task, body['day'], action))
            elif action == 'mail_on' and not mail_ok(user):
                return JSONResponse({'error': '이 계정은 메일을 받을 수 없습니다(메일 주소가 없거나 메일 받기를 꺼 둠).'}, status_code=400)
            else:
                change = {'pause': {'paused': True}, 'resume': {'paused': False}, 'mail_on': {'mail': True}, 'mail_off': {'mail': False}}[action]
                database.save_task(user, {**task, **change})
        return JSONResponse(desk_state(user))

    async def checklists_api(request: Request) -> Response:
        """GET /api/checklists: 그 계정의 체크리스트 전부. GET /api/checklists/{id}: 하나.
        POST /api/checklists/{id} {action: 'toggle', item, done} → 고친 체크리스트 | {action: 'delete'} → {ok: true}"""
        session = api_guard(request, write=request.method != 'GET')
        if isinstance(session, Response):
            return session
        checklist_id = request.path_params.get('checklist_id')
        if checklist_id is None:
            return JSONResponse({'checklists': checklists.list(session.user)})
        found = checklists.get(session.user, checklist_id)          # 남의 체크리스트는 id 를 알아도 찾아지지 않는다
        if found is None:
            return JSONResponse({'error': '없는 체크리스트입니다.'}, status_code=404)
        if request.method == 'GET':
            return JSONResponse(found)
        try:
            body = json.loads(await request.body() or b'{}')
            action = body.get('action')
        except (ValueError, AttributeError):
            return JSONResponse({'error': '요청 형식이 잘못되었습니다.'}, status_code=400)
        if action == 'delete':
            checklists.delete(session.user, checklist_id)
            return JSONResponse({'ok': True})
        if action == 'toggle' and isinstance(body.get('done'), bool):
            changed = checklists.toggle(session.user, checklist_id, body.get('item'), body['done'])
            return JSONResponse(changed) if changed else JSONResponse({'error': '없는 항목입니다.'}, status_code=404)
        return JSONResponse({'error': '요청 형식이 잘못되었습니다.'}, status_code=400)

    async def search_api(request: Request) -> Response:
        session = api_guard(request, write=False)
        if isinstance(session, Response):
            return session
        return JSONResponse({'results': conversations.search(session.user, request.query_params.get('q', '')[:200])})

    checking = asyncio.Lock()

    async def status_api(request: Request) -> Response:
        """도구 상태: 모델, 자료 서버마다 붙어 있는지와 쓸 수 있는 도구, 아침 자료 갱신의 결과."""
        session = api_guard(request, write=False)
        if isinstance(session, Response):
            return session
        if runner is None and hub.servers and time.monotonic() - state['refreshed'] > 15 and not checking.locked():
            async with checking:                         # 화면을 열 때 다시 붙어 본다(연달아 열어도 15초에 한 번)
                try:
                    await hub.refresh()
                    state['refreshed'] = time.monotonic()
                except Exception:
                    log.exception('MCP 서버 목록을 받지 못했습니다')
        offered: dict[str, list[str]] = {}
        for tool in hub.tools.values():
            offered.setdefault(tool.server.name, []).append(tool.name)
        return JSONResponse({'model': {'name': settings.llm.model, 'ok': state.get('model_ok')},
                             'servers': [{'name': server.name, 'ok': server.name not in hub.unavailable, 'tools': offered.get(server.name, [])}
                                         for server in hub.servers],
                             'local': [*LOCAL_TOOLS, *([sweep.NAME] if sweep.available(hub) else [])],
                             'refresh': _refresh_report(briefing.refresh_status)})

    background: set[asyncio.Task] = set()
    routes = [Route('/signup', signup_page), Route('/api/signup', signup_api, methods=['POST']), Route('/api/accounts', accounts_api, methods=['GET', 'POST']),
              Route('/api/account', account_api, methods=['GET', 'POST']), Route('/api/passkey', passkey_api, methods=['POST']),
              Route('/reset', reset_page), Route('/api/reset', reset_api, methods=['POST']),
              Route('/api/assistant', assistant_api, methods=['GET', 'POST']), Route('/api/search', search_api), Route('/api/status', status_api), Route('/api/files', upload, methods=['POST']), Route('/api/files', file_list),
              Route('/api/files/{file_id}', file, methods=['GET', 'DELETE']),
              Route('/api/files/{file_id}/info', file_info), Route('/api/files/{file_id}/pages/{page}', file_page),
              Route('/api/conversations/{conversation_id}/export', export), Route('/', index), Route('/static/{name}', static), Route('/login', login_page), Route('/login', login, methods=['POST']),
              Route('/logout', logout, methods=['POST']), Route('/api/me', me), Route('/api/conditions', conditions_api, methods=['POST']),
              Route('/api/conversations', conversation_list, methods=['GET', 'DELETE']),
              Route('/api/conversations/{conversation_id}', conversation, methods=['GET', 'DELETE', 'PATCH']),
              Route('/api/chat', chat, methods=['POST']),
              Route('/api/checklists', checklists_api), Route('/api/checklists/{checklist_id}', checklists_api, methods=['GET', 'POST'])]
    @contextlib.asynccontextmanager
    async def lifespan(app):
        async def warm() -> None:                    # 첫 질문 전에 자료 서버 상태를 알아 둔다(실패해도 서버는 뜬다)
            try:
                await hub.refresh()
                state['refreshed'] = time.monotonic()
            except Exception:
                log.exception('MCP 서버 목록을 받지 못했습니다')
        task = asyncio.create_task(warm()) if runner is None else None

        async def clockwork() -> None:               # 맡긴 일: 30초마다 할 때가 된 것이 있는지 본다
            while True:
                try:
                    await task_tick()
                except Exception:
                    log.exception('맡긴 일 확인 중 오류')
                await asyncio.sleep(30)
        timer = asyncio.create_task(clockwork()) if runner is None and desk_on else None
        yield
        for pending in (task, timer, *background):
            if pending and not pending.done():
                pending.cancel()
        if state['llm'] is not None:
            await state['llm'].close()

    app = Starlette(routes=routes, lifespan=lifespan, middleware=[Middleware(SecurityHeaders),
                                                                  Middleware(TrustedHostMiddleware, allowed_hosts=list(web.allowed_hosts))])
    app.state.task_tick, app.state.run_task, app.state.pick_topics, app.state.today_of = task_tick, run_task, pick_topics, today_of      # 시험과 수동 실행에서 직접 부를 수 있게
    return app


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


if __name__ == '__main__':
    main()
