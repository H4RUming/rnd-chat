"""OpenAI 호환 채팅 API(…/v1/chat/completions) 호출. 모델 서버에는 추론 요청만 보낸다."""
from __future__ import annotations

import asyncio
import json
from typing import Any, Awaitable, Callable

import httpx

from .settings import Llm


def background_gate(llm: Any) -> asyncio.Semaphore:
    """데일리 보고의 공고마다 칸 쓰기처럼 뒤에서 도는 일이 함께 쓰는 문(lanes 개). 같은 모델을 쓰는 모든 데일리가 나눠 쓴다:
    12-09 실측에서 데일리 둘이 8개씩 따로 보내자 서버(10개)가 넘쳐 호출마다 30초 → 100초로 늘었다. 이벤트 루프마다 하나."""
    loop = asyncio.get_running_loop()
    gates = getattr(llm, '_background_gates', None)
    if gates is None:
        gates = {}
        try:
            setattr(llm, '_background_gates', gates)
        except AttributeError:
            return asyncio.Semaphore(lanes(llm))
    if loop not in gates:
        gates.clear()                                    # 지난 루프(테스트)의 문은 버린다
        gates[loop] = asyncio.Semaphore(lanes(llm))
    return gates[loop]


def careful(llm: Any) -> dict[str, str]:
    """틀리면 안 되는 호출에 붙이는 인자(설정 [llm] careful_effort, 기본 high). 기본 깊이(effort, 기본 low)보다 깊게 따져 보게 한다.
    설정을 모르는 가짜 모델(시험)에는 아무것도 붙이지 않는다."""
    effort = getattr(getattr(llm, 'settings', None), 'careful_effort', '')
    return {'effort': effort} if effort else {}


def lanes(llm: Any, default: int = 8) -> int:
    """한 작업이 이 모델에 한꺼번에 보낼 호출 수(설정 [llm] parallel). 설정을 모르는 가짜 모델이면 default."""
    return max(1, int(getattr(getattr(llm, 'settings', None), 'parallel', default) or default))


class LlmError(Exception):
    pass


class Client:
    def __init__(self, settings: Llm, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        headers = {'Authorization': f'Bearer {settings.api_key}'} if settings.api_key else {}
        self._http = httpx.AsyncClient(base_url=settings.base_url, headers=headers, transport=transport,
                                       timeout=httpx.Timeout(settings.timeout, connect=10.0))

    async def close(self) -> None:
        await self._http.aclose()

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None,
                       on_text: Callable[[str], Awaitable[None] | None] | None = None, thinking: bool | None = None,
                       max_tokens: int | None = None, effort: str | None = None) -> dict[str, Any]:
        """답 하나를 받는다. 돌려주는 것: {'content': 글, 'tool_calls': [{'id', 'name', 'arguments'}], 'finish_reason', 'usage'}.

        on_text 를 주면 스트리밍으로 받아, 글이 조각조각 올 때마다 on_text(조각)을 부른다. 돌려주는 값은 같다.
        thinking: 답하기 전에 속으로 따져 보게 할지(생각하는 모델에서만 뜻이 있다). None 이면 설정을, 설정도 없으면 모델 기본을 따른다.
        effort: 이번 호출의 생각 깊이(low | high | xhigh). 주지 않으면 설정 effort. 중요한 호출은 careful(llm) 로 넘긴다.
        max_tokens: 이번 답(속생각 뺀 글)의 길이 상한. 주지 않으면 설정값. 생각을 켜면 속생각 상한(thinking_budget)만큼 더 받는다.
        """
        answer = min(max_tokens or self.settings.max_tokens, self.settings.max_tokens)
        body: dict[str, Any] = {'model': self.settings.model, 'messages': messages, 'temperature': self.settings.temperature,
                                'max_tokens': answer}
        if thinking is None and self.settings.thinking:
            thinking = self.settings.thinking == 'on'
        if thinking:
            # 생각의 깊이(reasoning_effort)와 속생각 길이 상한(vLLM thinking_token_budget). 속생각도 max_tokens 에 들어가므로 그만큼 더한다
            body.update(reasoning_effort=effort or self.settings.effort, thinking_token_budget=self.settings.thinking_budget,
                        max_tokens=answer + self.settings.thinking_budget)
        elif thinking is False:                          # vLLM 이 대화 틀(chat template)에 넘겨 주는 값. 모르는 모델은 무시한다
            body['chat_template_kwargs'] = {'enable_thinking': False}
        if tools:
            body['tools'] = tools
        if on_text is not None:
            return await self._stream(body, on_text)
        try:
            response = await self._http.post('/chat/completions', json=body)
        except httpx.TimeoutException:
            raise LlmError(f'모델 서버가 {self.settings.timeout:.0f}초 안에 답하지 않았습니다') from None
        except httpx.HTTPError as exc:
            raise LlmError(f'모델 서버에 연결하지 못했습니다: {type(exc).__name__}') from None
        if response.status_code != 200:
            raise LlmError(f'모델 서버 오류 HTTP {response.status_code}: {response.text[:300]}')
        try:
            data = response.json()
            choice = data['choices'][0]
            message = choice['message']
        except (ValueError, KeyError, IndexError, TypeError):
            raise LlmError('모델 서버의 답을 해석하지 못했습니다: ' + response.text[:200]) from None
        calls = [{'id': call.get('id') or f'call_{index}', 'name': (call.get('function') or {}).get('name', ''),
                  'arguments': (call.get('function') or {}).get('arguments', '')}
                 for index, call in enumerate(message.get('tool_calls') or [])]
        return {'content': (message.get('content') or '').strip(), 'tool_calls': calls, 'finish_reason': choice.get('finish_reason'),
                'usage': data.get('usage') or {}}

    async def _stream(self, body: dict[str, Any], on_text: Callable[[str], Awaitable[None] | None]) -> dict[str, Any]:
        body = {**body, 'stream': True, 'stream_options': {'include_usage': True}}
        content, calls, finish, usage = [], {}, None, {}
        try:
            async with self._http.stream('POST', '/chat/completions', json=body) as response:
                if response.status_code != 200:
                    raise LlmError(f'모델 서버 오류 HTTP {response.status_code}: {(await response.aread())[:300].decode("utf-8", "replace")}')
                async for line in response.aiter_lines():
                    if not line.startswith('data:'):
                        continue
                    data = line[5:].strip()
                    if data == '[DONE]':
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    usage = chunk.get('usage') or usage
                    for choice in chunk.get('choices') or []:
                        delta = choice.get('delta') or {}
                        if delta.get('content'):
                            content.append(delta['content'])
                            result = on_text(delta['content'])
                            if result is not None:
                                await result
                        for call in delta.get('tool_calls') or []:      # 도구 호출은 이름 한 번, 인자는 조각으로 온다
                            slot = calls.setdefault(call.get('index', 0), {'id': '', 'name': '', 'arguments': ''})
                            function = call.get('function') or {}
                            slot['id'] = call.get('id') or slot['id']
                            slot['name'] += function.get('name') or ''
                            slot['arguments'] += function.get('arguments') or ''
                        finish = choice.get('finish_reason') or finish
        except httpx.TimeoutException:
            raise LlmError(f'모델 서버가 {self.settings.timeout:.0f}초 안에 답하지 않았습니다') from None
        except httpx.HTTPError as exc:
            raise LlmError(f'모델 서버에 연결하지 못했습니다: {type(exc).__name__}') from None
        ordered = [calls[index] for index in sorted(calls)]
        for index, call in enumerate(ordered):
            call['id'] = call['id'] or f'call_{index}'
        return {'content': ''.join(content).strip(), 'tool_calls': ordered, 'finish_reason': finish, 'usage': usage}      # 생각하는 모델은 답 앞에 빈 줄을 둔다
