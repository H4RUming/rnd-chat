"""여러 MCP 서버의 도구를 한데 모아 모델에 내놓고, 모델이 부른 도구를 해당 서버에서 실행한다.

서버들은 stateless streamable HTTP 로 떠 있으므로 호출마다 연결을 새로 맺는다(같은 장비라 비용이 작고,
서버가 다시 떠도 따로 복구할 것이 없다). 도구 이름이 서버끼리 겹치면 `서버이름__도구이름` 으로 구분한다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .settings import McpServer


@dataclass
class ToolResult:
    text: str
    images: list[tuple[str, str]] = field(default_factory=list)     # (mime, base64)
    is_error: bool = False
    files: list[dict[str, Any]] = field(default_factory=list)       # 도구가 만든 파일(화면에 내려받기 카드로 나간다)
    summary: dict[str, Any] = field(default_factory=dict)           # 화면의 작업 단계에 보여 줄 요약(건수, 찾은 자료 이름 등)


@dataclass(frozen=True)
class Tool:
    name: str            # 모델에 보이는 이름
    server: McpServer
    remote_name: str     # 서버 안에서의 이름
    description: str
    schema: dict[str, Any]

    def spec(self) -> dict[str, Any]:
        """OpenAI 식 도구 정의."""
        return {'type': 'function', 'function': {'name': self.name, 'description': self.description,
                                                 'parameters': self.schema or {'type': 'object', 'properties': {}}}}


class Hub:
    def __init__(self, servers: tuple[McpServer, ...] | list[McpServer]):
        self.servers = list(servers)
        self.tools: dict[str, Tool] = {}
        self.instructions: dict[str, str] = {}      # 서버가 알려 준 사용 안내
        self.unavailable: dict[str, str] = {}       # 붙지 못한 서버와 이유

    async def refresh(self) -> None:
        """모든 서버의 도구 목록을 다시 받는다. 붙지 못한 서버는 빼고 계속한다."""
        tools, instructions, unavailable = {}, {}, {}
        listed: list[tuple[McpServer, Any]] = []
        for server in self.servers:
            try:
                async with _session(server) as (session, info):
                    instructions[server.name] = (info.instructions or '').strip()
                    listed += [(server, tool) for tool in (await session.list_tools()).tools]
            except Exception as exc:            # 서버 하나가 죽어 있어도 나머지로 답할 수 있어야 한다
                unavailable[server.name] = _reason(exc)
        names = [tool.name for _, tool in listed]
        for server, tool in listed:
            name = tool.name if names.count(tool.name) == 1 else f'{server.name}__{tool.name}'
            tools[name] = Tool(name, server, tool.name, (tool.description or '').strip(), tool.inputSchema or {})
        self.tools, self.instructions, self.unavailable = tools, instructions, unavailable

    def specs(self) -> list[dict[str, Any]]:
        return [tool.spec() for tool in self.tools.values()]

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        """도구를 부른다. IRIS 공고는 이력 서버에만 있으므로: 진행 중 공고 검색에 IRIS 진행 중 공고를 합치고(iris_merge),
        IRIS 공고 ID 를 기업마당 도구로 열면 이력 도구로 넘긴다."""
        notice_id = str((arguments or {}).get('notice_id') or '')
        if notice_id.startswith(IRIS_PREFIX) and name in IRIS_ROUTES and IRIS_ROUTES[name][0] in self.tools:
            target, rename = IRIS_ROUTES[name]
            return await self._call(target, {rename.get(key, key): value for key, value in arguments.items()})
        result = await self._call(name, arguments)
        if name == 'search_notices' and 'search_history' in self.tools and not result.is_error:
            result = await self._with_iris(arguments, result)
        return result

    async def _with_iris(self, arguments: dict[str, Any], result: ToolResult) -> ToolResult:
        status = str(arguments.get('status') or '').strip()
        if status not in ('', '진행중', '진행 중'):      # 수집 상태(ok·미수집 …)로 거른 검색에는 섞지 않는다
            return result
        try:
            found = json.loads(result.text)
        except ValueError:
            return result
        offset = int(arguments.get('offset') or 0)
        query = {key: arguments[key] for key in IRIS_SEARCH_KEYS if arguments.get(key) not in (None, '')}
        if arguments.get('query'):
            query['query_text'] = arguments['query']
        query.update(status='진행중', source='iris', match='full', limit=100, offset=0)
        replies = []
        for arguments_ in (query, {'status': '진행중', 'source': 'iris', 'match': 'title', 'limit': 100}):      # 같은 조건 / 짝 목록(진행 중 IRIS 공고 전부, 10건 안팎)
            reply = await self._call('search_history', arguments_)
            try:
                replies.append(json.loads(reply.text) if not reply.is_error else {})
            except ValueError:
                replies.append({})
        merged = iris_merge(found, replies[0], offset, replies[1], int(arguments.get('limit') or 20))
        return ToolResult(json.dumps(merged, ensure_ascii=False), result.images, result.is_error, result.files, result.summary)

    async def _call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        tool = self.tools.get(name)
        if tool is None:
            return ToolResult(f'없는 도구입니다: {name}. 쓸 수 있는 도구: {", ".join(self.tools)}', is_error=True)
        try:
            async with _session(tool.server) as (session, _):
                result = await session.call_tool(tool.remote_name, arguments)
        except Exception as exc:
            return ToolResult(f'{tool.server.name} 서버에 요청하지 못했습니다: {_reason(exc)}', is_error=True)
        texts, images = [], []
        for part in result.content:
            if part.type == 'text':
                texts.append(part.text)
            elif part.type == 'image':
                images.append((part.mimeType, part.data))
        return ToolResult('\n'.join(texts), images, bool(result.isError))


IRIS_PREFIX = 'IRIS_'
IRIS_ROUTES = {'get_notice': ('get_history_notice', {}),
               'read_document': ('read_history_document', {'attachment_id': 'document_id'})}
IRIS_SEARCH_KEYS = ('and_text', 'about', 'category', 'region', 'agency', 'posted_from', 'posted_to', 'deadline_from', 'deadline_to',
                    'start_from', 'start_to', 'relevance')
IRIS_NOTE = ('results 에는 기업마당 공고와 IRIS(범부처통합연구지원시스템) 공고가 함께 있습니다(source). 두 곳에 같은 공고가 올라온 것은 IRIS 쪽 '
             '한 건만 싣고 same_notice_on_bizinfo 에 기업마당 공고 ID 를 붙였습니다. IRIS 공고(IRIS_…)는 get_notice·read_document 로도 열 수 있습니다. '
             'iris_not_shown 이 있으면 그만큼의 IRIS 공고가 이 결과에 빠져 있으니 search_history 에 source="iris" 로 마저 봅니다.')


def _iris_hit(hit: dict[str, Any]) -> dict[str, Any]:
    hit = {key: value for key, value in hit.items() if key not in ('overview_available',)}
    hit['url'] = 'https://www.iris.go.kr/contents/retrieveBsnsAncmView.do?ancmId=' + hit['notice_id'][len(IRIS_PREFIX):]
    return hit


def iris_merge(found: dict[str, Any], iris: dict[str, Any], offset: int, everything: dict[str, Any] | None = None,
               limit: int = 100) -> dict[str, Any]:
    """기업마당 진행 중 공고 검색 결과에 IRIS 진행 중 공고를 합친다.
    iris: 같은 조건의 IRIS 검색 결과(첫 쪽 끝에 싣는다). everything: 조건 없이 받은 IRIS 진행 중 공고 전부(짝 목록).
    짝지은 기업마당 공고는 그 자리를 IRIS 공고로 바꾼다 — IRIS 쪽이 같은 검색어로 찾히지 않아도(첨부가 달라 낱말이 기업마당 쪽에만
    있을 때, 12-11 실측) 같은 공고가 기업마당 이름으로 나가지 않게. 그 IRIS 공고가 첫 쪽 끝에 이미 실리는 것이면 그냥 뺀다.
    기업마당 공고 하나를 IRIS 가 세부 공고 여럿으로 나눠 올렸으면 그 자리에 모두 싣는다. 첫 쪽 끝에 싣는 IRIS 공고는 limit 건까지
    (넘는 것은 iris_not_shown 건으로 알린다)."""
    hits = [hit for hit in iris.get('results') or [] if isinstance(hit, dict)]
    pool = [hit for hit in (everything or {}).get('results') or [] if isinstance(hit, dict)] + hits
    twin_of: dict[str, list[dict[str, Any]]] = {}
    for hit in pool:
        for bizinfo_id in hit.get('same_notice_on_bizinfo') or []:
            if all(other['notice_id'] != hit['notice_id'] for other in twin_of.get(bizinfo_id, [])):
                twin_of.setdefault(bizinfo_id, []).append(hit)
    if not hits and not twin_of:
        return found
    matched = {hit['notice_id'] for hit in hits}
    placed: set[str] = set()
    kept, dropped, swapped = [], 0, 0
    for hit in found.get('results') or []:
        group = twin_of.get(hit.get('notice_id')) if isinstance(hit, dict) else None
        if group:
            fresh = [twin for twin in group if twin['notice_id'] not in matched and twin['notice_id'] not in placed]
            if fresh:
                placed.update(twin['notice_id'] for twin in fresh)
                kept += [_iris_hit(twin) for twin in fresh]
                swapped += 1
            else:
                dropped += 1
            continue
        if isinstance(hit, dict):
            hit.setdefault('source', '기업마당')
        kept.append(hit)
    added = [_iris_hit(hit) for hit in hits if hit['notice_id'] not in placed] if offset == 0 else []
    hidden = max(0, len(added) - max(1, limit)) + max(0, int(iris.get('total') or 0) - len(hits)) if offset == 0 else 0
    added = added[:max(1, limit)]
    bizinfo_total = int(found.get('total') or 0) - dropped - swapped
    iris_total = int(iris.get('total') or len(hits)) + len(placed)
    merged = dict(found, results=kept + added)
    if hidden:
        merged['iris_not_shown'] = hidden      # 첫 쪽에 다 싣지 못한 IRIS 공고(search_history 에 source="iris" 로 더 볼 수 있다)
    merged['total'] = bizinfo_total + iris_total
    merged['sources'] = {'기업마당': bizinfo_total, 'IRIS': iris_total, 'same_notice_shown_once': dropped + swapped}
    merged['source_note'] = IRIS_NOTE
    return merged


class _session:
    """연결 → 초기화 → (세션, 초기화 응답). 호출마다 열고 닫는다."""

    def __init__(self, server: McpServer):
        self.server = server

    async def __aenter__(self):
        self._transport = streamable_http_client(self.server.url)
        read, write, _ = await self._transport.__aenter__()
        try:
            self._client = ClientSession(read, write)
            session = await self._client.__aenter__()
            return session, await session.initialize()
        except BaseException:
            await self._transport.__aexit__(None, None, None)
            raise

    async def __aexit__(self, *exc_info):
        try:
            await self._client.__aexit__(*exc_info)
        finally:
            await self._transport.__aexit__(*exc_info)


def _reason(exc: BaseException) -> str:
    inner = exc
    while isinstance(inner, BaseExceptionGroup) and inner.exceptions:      # anyio 가 묶어 올린 예외에서 원인을 꺼낸다
        inner = inner.exceptions[0]
    return f'{type(inner).__name__}: {inner}'[:300]


def parse_arguments(raw: Any) -> dict[str, Any]:
    """모델이 준 도구 인자(JSON 글 또는 dict). 형식이 틀리면 ValueError."""
    if isinstance(raw, dict):
        return raw
    if raw in (None, ''):
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        raise ValueError('도구 인자가 JSON 이 아닙니다') from None
    if not isinstance(value, dict):
        raise ValueError('도구 인자는 JSON 객체여야 합니다')
    return value
