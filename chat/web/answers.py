"""지금 만들고 있는 답: 화면에 보낼 이벤트를 모으고(Answer), 끊겼다 다시 붙은 화면에 처음부터 이어 보낸다(relay)."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from .. import sweep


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


# ── 여러 대화를 함께: 답 하나하나를 연결과 떼어 두고, 다시 붙으면 처음부터 이어 받는다 ─────────────
class Answer:
    """대화 하나에서 만들고 있는 답. 화면에 보낼 이벤트를 모아 두어(이어지는 글 조각은 하나로 합친다), 다른 대화로 옮겼다가
    돌아오거나 새로고침해도 처음부터 다시 받아 이어 볼 수 있다. 연결이 끊겨도 일은 멈추지 않는다(멈추기는 stop 으로만)."""
    LIMIT = 2000                                     # 모아 두는 이벤트 수의 상한(첫 이벤트는 늘 남긴다)
    MERGE = ('tool_progress', 'context', 'stage', 'queued')      # 잇달아 오면 마지막 것만 있으면 되는 것

    def __init__(self, user: str, conversation_id: str, first: dict[str, Any]):
        self.user, self.conversation_id = user, conversation_id
        self.events: list[dict[str, Any]] = [first]
        self.listeners: set[asyncio.Queue] = set()
        self.task: asyncio.Task | None = None
        self.started, self.finished = time.time(), 0.0

    @property
    def running(self) -> bool:
        return not self.finished

    def publish(self, event: dict[str, Any]) -> None:
        last = self.events[-1]
        if event['type'] == 'delta' and last['type'] == 'delta':
            self.events[-1] = {**last, 'text': last['text'] + event['text']}     # 새 dict 로 바꾼다(이미 내보낸 것은 건드리지 않는다)
        elif event['type'] in self.MERGE and last['type'] == event['type']:
            self.events[-1] = event
        else:
            self.events.append(event)
            if len(self.events) > self.LIMIT:
                del self.events[1]
        for queue in self.listeners:
            queue.put_nowait(event)

    def close(self) -> None:
        if not self.finished:
            self.finished = time.time()
            for queue in self.listeners:
                queue.put_nowait(None)

    def attach(self) -> tuple[list[dict[str, Any]], asyncio.Queue | None]:
        """지금까지 모인 이벤트와, 앞으로 올 이벤트를 받을 줄. 둘 사이에 await 가 없어 빠지거나 겹치는 이벤트가 없다."""
        backlog = list(self.events)
        backlog[0] = {**backlog[0], 'elapsed': round(time.time() - self.started, 1)}      # 화면이 시계를 맞춘다(서버와 시각이 달라도)
        if self.finished:
            return backlog, None
        queue: asyncio.Queue = asyncio.Queue()
        self.listeners.add(queue)
        return backlog, queue

    def detach(self, queue: asyncio.Queue | None) -> None:
        self.listeners.discard(queue)


class Stages:
    """답의 이벤트를 내보내면서, 지금 무엇을 하는지(stage)를 사이에 끼워 넣는다.
    thinking = 도구 결과를 받고 모델이 다음을 정하는 중, writing = 답을 쓰기 시작함, checking = 전체 확인(review_all) 중."""

    def __init__(self, answer: Answer):
        self.answer = answer
        self.writing = False
        self.waiting = False                         # 도구 결과를 받았고, 아직 그다음 일이 오지 않았다

    def publish(self, event: dict[str, Any]) -> None:
        kind = event['type']
        if kind in ('tool_call', 'delta', 'answer', 'reset'):
            self.waiting = False
        if kind in ('tool_call', 'reset'):
            self.writing = False
        elif kind == 'tool_result':
            # agent.run 은 한 차례의 도구들을 부르는 동안 이벤트 사이에 쉬지 않는다(결과 → 다음 호출이 같은 순간에 이어진다).
            # 그래서 결과 뒤에 다음 호출 없이 실제로 기다리게 될 때(= 모델을 다시 부를 때)만 thinking 이 나간다.
            self.waiting = True
            asyncio.get_running_loop().call_soon(self._after_tools)
        elif kind == 'delta' and not self.writing:
            self.writing = True
            self._tell('writing')
        self.answer.publish(event)
        if kind == 'tool_call' and event['name'] == sweep.NAME:
            self._tell('checking')

    def _after_tools(self) -> None:
        if self.waiting:
            self.waiting = False
            self._tell('thinking')

    def _tell(self, stage: str) -> None:
        self.answer.publish({'type': 'stage', 'stage': stage})


class Runs:
    """지금 만들고 있는 답들(계정, 대화 id → Answer). 끝난 것도 잠시(KEEP 초) 두어, 끝 무렵에 다시 붙은 화면이 마지막 이벤트를 받게 한다."""
    KEEP = 60.0

    def __init__(self):
        self._runs: dict[tuple[str, str], Answer] = {}

    def _prune(self) -> None:
        now = time.time()
        for key in [key for key, answer in self._runs.items() if answer.finished and now - answer.finished > self.KEEP]:
            del self._runs[key]

    def add(self, answer: Answer) -> None:
        self._prune()
        self._runs[(answer.user, answer.conversation_id)] = answer

    def get(self, user: str, conversation_id: str) -> Answer | None:
        self._prune()
        return self._runs.get((user, conversation_id))

    def running(self, user: str) -> list[Answer]:
        return [answer for (owner, _), answer in self._runs.items() if owner == user and answer.running]

    def busy(self, user: str, conversation_id: str) -> bool:
        answer = self._runs.get((user, conversation_id))
        return answer is not None and answer.running

    async def stop(self, user: str, conversation_ids: Any = None) -> int:
        """그 계정의 답을 멈춘다(conversation_ids 를 주면 그 대화들만). 멈춘 일이 마무리(중단 알림·빈 자리 지우기)를 마칠 때까지 기다린다."""
        wanted = [answer for answer in self.running(user) if conversation_ids is None or answer.conversation_id in conversation_ids]
        tasks_ = [answer.task for answer in wanted if answer.task is not None and not answer.task.done()]
        for task in tasks_:
            task.cancel()
        if tasks_:
            await asyncio.wait(tasks_, timeout=10)
        return len(wanted)


async def relay(answer: Answer):
    """답의 이벤트를 SSE 로 흘려보낸다: 모아 둔 것부터, 그다음은 오는 대로. 연결이 끊겨도 답을 만드는 일은 그대로 둔다."""
    backlog, queue = answer.attach()
    try:
        for event in backlog:
            yield f'data: {json.dumps(event, ensure_ascii=False)}\n\n'
        while queue is not None:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=15)
            except asyncio.TimeoutError:
                yield ': keep-alive\n\n'         # 터널·프록시가 조용한 연결을 끊지 않게
                continue
            if event is None:
                break
            yield f'data: {json.dumps(event, ensure_ascii=False)}\n\n'
    finally:
        answer.detach(queue)
