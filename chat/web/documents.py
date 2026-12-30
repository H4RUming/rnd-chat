"""문서 API: 올리기, 내려받기, 쪽 그림 미리보기, 목록, 답을 문서로 저장하기."""
from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .. import daily_report, docs, editing, files as filestore
from ..sources import renumber
from .site import site_of

log = logging.getLogger('rnd-chat')

FILE_FIELDS = ('id', 'name', 'kind', 'size', 'created', 'origin', 'pages', 'applied', 'failed')     # 문서 목록에 싣는 것
PAGE_WIDTHS = {'thumb': 420, 'full': 1500}


def download(name: str, kind: str, data: bytes) -> Response:
    # 항상 내려받기로만 준다(브라우저가 열어서 실행하지 않게). 이름은 한글이 깨지지 않게 RFC 5987 로 적는다.
    return Response(data, media_type=filestore.MIME[kind],
                    headers={'content-disposition': f"attachment; filename*=UTF-8''{quote(name)}"})


async def upload(request: Request) -> Response:
    site = site_of(request)
    session = site.guard.api_guard(request, write=True)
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
    meta = site.store.save(session.user, docs.safe_filename(item.filename, kind, '첨부'), data, kind, origin='upload')
    extra: dict[str, Any] = {'editable': False}
    try:
        parsed = await site.previews.parsed(session.user, meta, data)
        extra.update(pages=parsed['pages'], shown=parsed['shown'])
    except filestore.FileError as exc:
        if kind == 'pdf':                            # PDF 는 쪽을 못 그리면 쓸 수 없다
            site.store.delete(session.user, meta['id'])
            return JSONResponse({'error': str(exc)}, status_code=400)
        extra['preview_error'] = str(exc)
    if kind in editing.EDITABLE:
        try:
            outline = await asyncio.to_thread(editing.outline, data, kind)
            extra.update(editable=True, tables=len(outline['tables']), fields=len(outline.get('fields') or []))
        except editing.EditError as exc:
            extra['edit_error'] = str(exc)
            if 'preview_error' in extra:             # 볼 수도 고칠 수도 없는 파일
                site.store.delete(session.user, meta['id'])
                return JSONResponse({'error': str(exc)}, status_code=400)
    meta = site.store.update(session.user, meta['id'], **extra) or meta
    log.info('upload user=%s name=%r kind=%s bytes=%d pages=%s editable=%s', session.user, meta['name'], kind, meta['size'],
             meta.get('pages'), meta.get('editable'))
    return JSONResponse(meta)


async def file(request: Request) -> Response:
    site = site_of(request)
    session = site.guard.api_guard(request, write=request.method != 'GET')
    if isinstance(session, Response):
        return session
    found = site.store.get(session.user, request.path_params['file_id'])     # 남의 파일은 id 를 알아도 못 받는다
    if found is None:
        return JSONResponse({'error': '없는 파일입니다.'}, status_code=404)
    if request.method == 'DELETE':
        site.store.delete(session.user, found[0]['id'])
        site.conversations.drop_file(session.user, found[0]['id'])
        log.info('file deleted user=%s name=%r', session.user, found[0]['name'])
        return JSONResponse({'deleted': True})
    return download(found[0]['name'], found[0]['kind'], found[1])


async def file_list(request: Request) -> Response:
    """이 계정에 보관된 문서(올린 것, 만든 것, 고친 것)를 대화와 상관없이 최근 것부터."""
    site = site_of(request)
    session = site.guard.api_guard(request, write=False)
    if isinstance(session, Response):
        return session
    where, held = site.conversations.files(session.user), site.store.list(session.user)
    replaced = {meta.get('previous') for meta in held if meta.get('previous')}
    listed = []
    for meta in held:
        if meta.get('origin') != 'upload' and meta['id'] in replaced and meta['id'] not in where:
            continue                                 # 한 답 안에서 거쳐 간 중간본(카드로도 보여 주지 않는다)
        entry = {key: meta[key] for key in FILE_FIELDS if key in meta}
        if meta['id'] in where:
            entry['conversation'] = where[meta['id']]
        entry['editable'] = meta['kind'] in editing.EDITABLE
        root = site.store.get(session.user, meta['root']) if meta.get('root') else None
        if root is not None:                         # 고친 문서: 원본도 받을 수 있게 그 이름을 함께 준다
            entry.update(root=meta['root'], root_name=root[0]['name'])
        listed.append(entry)
    return JSONResponse({'files': listed, 'bytes': sum(int(entry.get('size') or 0) for entry in listed)})


async def file_info(request: Request) -> Response:
    """파일 정보(쪽 수 포함). 미리보기 창이 연다. 쪽 수를 아직 모르면 여기서 미리보기를 만든다."""
    site = site_of(request)
    session = site.guard.api_guard(request, write=False)
    if isinstance(session, Response):
        return session
    found = site.store.get(session.user, request.path_params['file_id'])
    if found is None:
        return JSONResponse({'error': '없는 파일입니다.'}, status_code=404)
    meta = found[0]
    problem: dict[str, Any] = {}
    if not meta.get('pages'):
        try:
            pages = await asyncio.to_thread(filestore.pdf_pages, await site.previews.pdf(session.user, meta, found[1]))
            meta = site.store.update(session.user, meta['id'], pages=pages) or meta
        except filestore.FileError as exc:
            problem = {'preview_error': str(exc)}
    if meta.get('root') and not site.store.has(session.user, meta['root']):      # 원본을 지웠으면 견주어 볼 것이 없다
        meta = {key: value for key, value in meta.items() if key != 'root'}
    if meta.get('root'):                             # 미리보기에서 원본을 보는 중에는 원본을 그 이름으로 내려받는다
        problem['root_name'] = site.store.get(session.user, meta['root'])[0]['name']
    return JSONResponse({**meta, **problem})


async def file_page(request: Request) -> Response:
    """파일의 한 쪽을 그림으로(미리보기)."""
    site = site_of(request)
    session = site.guard.api_guard(request, write=False)
    if isinstance(session, Response):
        return session
    found = site.store.get(session.user, request.path_params['file_id'])
    width = PAGE_WIDTHS.get(request.query_params.get('size', 'full'))
    try:
        page = int(request.path_params['page'])
    except ValueError:
        page = 0
    if found is None or width is None or not 1 <= page <= filestore.MAX_PREVIEW_PAGES:
        return JSONResponse({'error': '없는 쪽입니다.'}, status_code=404)
    try:
        image = await site.previews.page(session.user, found[0], page, width)
    except filestore.FileError as exc:
        return JSONResponse({'error': str(exc)}, status_code=404)
    return Response(image, media_type='image/jpeg', headers={'cache-control': 'private, max-age=3600'})


async def export(request: Request) -> Response:
    """대화에 있는 답 하나를 문서(docx)나 엑셀(xlsx, 답 안의 표들)로 내려받는다."""
    site = site_of(request)
    session = site.guard.api_guard(request, write=False)
    if isinstance(session, Response):
        return session
    item = site.conversations.get(session.user, request.path_params['conversation_id'])
    kind = request.query_params.get('format', '')
    try:
        message = item['messages'][int(request.query_params.get('index', ''))]
    except (TypeError, ValueError, IndexError):
        message = None
    if item is None or message is None or message['role'] != 'assistant' or kind not in ('docx', 'xlsx'):
        return JSONResponse({'error': '내보낼 답을 찾지 못했습니다.'}, status_code=404)
    asked = item['messages'][int(request.query_params['index']) - 1] if int(request.query_params['index']) > 0 else {}
    daily = site.profiles.daily_of(session.user) if item.get('kind') == 'assistant' else None
    if daily and (asked.get('auto') or {}).get('task') == daily['id']:      # 데일리 보고는 "그 밖에 N건"의 공고까지 모두 싣는다
        message = {**message, 'content': daily_report.expand(message['content'], item.get('sources') or [])}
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


ROUTES = [Route('/api/files', upload, methods=['POST']),
          Route('/api/files', file_list),
          Route('/api/files/{file_id}', file, methods=['GET', 'DELETE']),
          Route('/api/files/{file_id}/info', file_info),
          Route('/api/files/{file_id}/pages/{page}', file_page),
          Route('/api/conversations/{conversation_id}/export', export)]
