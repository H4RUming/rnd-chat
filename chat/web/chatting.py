"""대화 화면의 API: 질문 받기(chat), 만들고 있는 답에 다시 붙기(chat_stream), 멈추기(chat_stop), 대화 목록·찾기·이름 바꾸기·지우기.

질문을 읽는 일은 asking.py, 답을 만드는 일은 chatrun.py, 저장은 conversations.py 가 한다.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from . import chatrun
from .answers import Answer, relay
from .asking import Refused, read_question
from .site import Site, site_of

log = logging.getLogger('rnd-chat')


async def conversation_list(request: Request) -> Response:
    """GET: 대화 목록. DELETE: 에이전트 대화 말고 모든 대화를 지운다(올린·만든 파일은 문서 목록에 남는다)."""
    site = site_of(request)
    session = site.guard.api_guard(request, write=request.method != 'GET')
    if isinstance(session, Response):
        return session
    if request.method == 'DELETE':
        kept = {item['id'] for item in site.conversations.items(session.user) if item.get('kind') == 'assistant'}
        await site.runs.stop(session.user, {answer.conversation_id for answer in site.runs.running(session.user)} - kept)      # 지울 대화의 답은 멈춘다
        site.conversations.drop_plain(session.user)
        log.info('plain conversations deleted user=%s', session.user)
    return JSONResponse({'conversations': listed(site, session.user)})


def listed(site: Site, user: str) -> list[dict[str, Any]]:
    """대화 목록. 답을 만들고 있는 대화에는 running 을 붙인다(화면이 줄에 표시하고, 새로고침하면 다시 붙는다)."""
    going = {answer.conversation_id for answer in site.runs.running(user)}
    return [{**entry, 'running': True} if entry['id'] in going else entry for entry in site.conversations.list(user)]


async def conversation(request: Request) -> Response:
    site = site_of(request)
    session = site.guard.api_guard(request, write=request.method != 'GET')
    if isinstance(session, Response):
        return session
    conversation_id = request.path_params['conversation_id']
    if request.method == 'DELETE':
        found = site.conversations.get(session.user, conversation_id) is not None
        await site.runs.stop(session.user, {conversation_id})      # 답하는 중이면 멈춘 뒤 지운다(다 만든 답이 지운 대화를 되살리지 않게. 새 대화의 자리는 멈출 때 거둔다)
        return JSONResponse({'deleted': site.conversations.delete(session.user, conversation_id) or found})
    if request.method == 'PATCH':
        try:
            title = ' '.join(str(json.loads(await request.body()).get('title') or '').split())[:80]
        except (ValueError, AttributeError):
            title = ''
        if not title:
            return JSONResponse({'error': '제목은 1~80자여야 합니다.'}, status_code=400)
        if not site.conversations.rename(session.user, conversation_id, title):
            return JSONResponse({'error': '없는 대화입니다.'}, status_code=404)
        return JSONResponse({'id': conversation_id, 'title': title})
    item = site.conversations.get(session.user, conversation_id)     # 남의 대화는 id 를 알아도 볼 수 없다(계정별로 따로 둔다)
    if item is None:
        return JSONResponse({'error': '없는 대화입니다.'}, status_code=404)
    return JSONResponse({**item, 'running': True} if site.runs.busy(session.user, conversation_id) else item)


async def chat(request: Request) -> Response:
    """POST {message, conversation_id?, attachments?, regenerate?, ask_id?, answers?}: 묻고, 답의 이벤트를 SSE 로 받는다."""
    site = site_of(request)
    session = site.guard.api_guard(request, write=True)
    if isinstance(session, Response):
        return session
    try:
        body = json.loads(await request.body() or b'{}')
        if not isinstance(body, dict):
            raise ValueError
    except ValueError:
        return JSONResponse({'error': '요청 형식이 잘못되었습니다.'}, status_code=400)
    try:
        question = read_question(site, session.user, body)
    except Refused as exc:
        return JSONResponse({'error': exc.message}, status_code=exc.status)
    return event_stream(chatrun.start(site, session.user, question))


def event_stream(answer: Answer) -> Response:
    return StreamingResponse(relay(answer), media_type='text/event-stream', headers={'x-accel-buffering': 'no'})


async def chat_stream(request: Request) -> Response:
    """GET ?conversation_id=: 그 대화에서 만들고 있는(또는 방금 끝난) 답의 이벤트를 처음부터 다시 받고, 끝날 때까지 이어 받는다."""
    site = site_of(request)
    session = site.guard.api_guard(request, write=False)
    if isinstance(session, Response):
        return session
    answer = site.runs.get(session.user, request.query_params.get('conversation_id', ''))
    if answer is None:
        return JSONResponse({'error': '답하고 있는 질문이 없습니다.'}, status_code=404)
    return event_stream(answer)


async def chat_stop(request: Request) -> Response:
    """POST {conversation_id}: 그 대화의 답만 멈춘다(다른 대화의 답은 그대로)."""
    site = site_of(request)
    session = site.guard.api_guard(request, write=True)
    if isinstance(session, Response):
        return session
    try:
        conversation_id = str(json.loads(await request.body() or b'{}').get('conversation_id') or '')
    except (ValueError, AttributeError):
        return JSONResponse({'error': '요청 형식이 잘못되었습니다.'}, status_code=400)
    if not site.runs.busy(session.user, conversation_id):
        return JSONResponse({'error': '답하고 있는 질문이 없습니다.'}, status_code=404)
    await site.runs.stop(session.user, {conversation_id})
    return JSONResponse({'stopped': conversation_id})


async def search_api(request: Request) -> Response:
    site = site_of(request)
    session = site.guard.api_guard(request, write=False)
    if isinstance(session, Response):
        return session
    return JSONResponse({'results': site.conversations.search(session.user, request.query_params.get('q', '')[:200])})


ROUTES = [Route('/api/search', search_api),
          Route('/api/conversations', conversation_list, methods=['GET', 'DELETE']),
          Route('/api/conversations/{conversation_id}', conversation, methods=['GET', 'DELETE', 'PATCH']),
          Route('/api/chat', chat, methods=['POST']),
          Route('/api/chat/stream', chat_stream),
          Route('/api/chat/stop', chat_stop, methods=['POST'])]
