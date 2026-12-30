"""사용자의 질문을 읽는다: 받아들일 수 있는지 살피고(read_question), 붙인 문서를 모델에 보낼 모양으로 바꾼다(model_message)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from .. import agent_checks, cards, editing, files as filestore
from .site import Site

MAX_ATTACHMENTS = 3
ATTACHABLE = ('pdf', 'hwp', 'hwpx', 'docx')              # 질문에 붙일 수 있는 문서
EARLIER_PDF_TEXT, EARLIER_OUTLINE = 8000, 5000           # 지난 질문에 붙였던 문서를 다시 보낼 때의 글자 수(PDF 의 글, 고칠 수 있는 문서의 개요)


class Refused(Exception):
    """받아들일 수 없는 질문. message 는 화면에 그대로 보인다."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message, self.status = message, status


@dataclass
class Question:
    text: str
    conversation: dict[str, Any] | None                  # 이어서 묻는 대화. 새 대화면 None
    earlier: list[dict[str, Any]]                        # 이 질문 앞의 메시지들
    files: list[dict[str, Any]] = field(default_factory=list)        # 붙인 문서(보관된 파일의 정보)
    regenerate: bool = False                             # 마지막 질문을 다시 묻는 것: 새 답이 앞의 답을 대신한다
    ask_id: Any = None                                   # 질문 카드에 답한 것이면 그 카드의 id
    card: dict[str, Any] | None = None                   # 그 카드가 실린 답 메시지
    pairs: list[dict[str, Any]] = field(default_factory=list)        # 카드에 답한 것 [{question, answer}]


def read_question(site: Site, user: str, body: dict[str, Any]) -> Question:
    """요청 본문 {message, conversation_id?, attachments?, regenerate?, ask_id?, answers?} 을 읽는다. 받을 수 없으면 Refused."""
    conversation_id = body.get('conversation_id')
    conversation = site.conversations.get(user, conversation_id) if isinstance(conversation_id, str) else None
    if conversation_id and conversation is None:
        raise Refused('없는 대화입니다.', 404)
    if body.get('regenerate') is True:
        question = _again(conversation)
    else:
        question = Question(str(body.get('message') or '').strip(), conversation, conversation['messages'] if conversation else [])
        if body.get('ask_id') is not None:
            _read_card(site, question, body['ask_id'], body.get('answers'))
        else:
            _check_length(site, question.text, least=1)
        question.files = _attached(site, user, body.get('attachments') or [])
    question.ask_id = body.get('ask_id')
    # 한 대화에는 한 번에 하나, 한 계정은 여러 대화를 함께(창·탭을 합쳐 max_per_user 개까지)
    if conversation is not None and site.runs.busy(user, conversation['id']):
        raise Refused('이 대화는 앞선 질문에 답하는 중입니다.', 409)
    if len(site.runs.running(user)) >= site.settings.web.max_per_user:
        raise Refused(f'동시에 답을 받을 수 있는 대화는 {site.settings.web.max_per_user}개까지입니다. 하나가 끝난 뒤 다시 보내 주세요.', 409)
    return question


def _again(conversation: dict[str, Any] | None) -> Question:
    """마지막 질문을 다시 묻는다. 브리핑·맡긴 일의 결과, 에이전트가 혼자 올린 글, 지워서 짝이 깨진 차례는 질문에서 나온 답이 아니라 다시 만들 수 없다."""
    messages = conversation['messages'] if conversation else []
    if (len(messages) < 2 or (conversation.get('kind') == 'brief' and len(messages) == 2) or messages[-2].get('auto')
            or messages[-2].get('role') != 'user' or messages[-1].get('role') != 'assistant'):
        raise Refused('다시 만들 답이 없습니다.')
    asked = messages[-2]
    return Question(asked['content'], conversation, messages[:-2], asked.get('files') or [], regenerate=True)


def _read_card(site: Site, question: Question, ask_id: Any, answers: Any) -> None:
    """질문 카드의 답으로 모델에 보낼 글을 만든다(message 는 비어도 되고, 있으면 덧붙인다)."""
    card = cards.find_ask(question.earlier, ask_id)
    if card is None:
        raise Refused('없는 질문 카드입니다.', 404)
    if card['ask'].get('answered'):
        raise Refused('이미 답한 질문 카드입니다.', 409)
    _check_length(site, question.text)
    try:
        question.text, question.pairs = cards.read_answers(card['ask'], answers, question.text)
    except cards.CardError as exc:
        raise Refused(str(exc)) from exc
    question.card = card


def _check_length(site: Site, text: str, least: int = 0) -> None:
    if not least <= len(text) <= site.settings.web.max_question_chars:
        raise Refused(f'질문은 1~{site.settings.web.max_question_chars}자여야 합니다.')


def _attached(site: Site, user: str, wanted: Any) -> list[dict[str, Any]]:
    """붙인 파일 id 들 → 보관된 파일의 정보. 올린 문서뿐 아니라 만들거나 고친 문서도 붙일 수 있다(문서 목록의 "이 문서 고치기").
    제 계정의 것만 찾아지므로 남의 파일은 붙지 않는다."""
    if not isinstance(wanted, list) or len(wanted) > MAX_ATTACHMENTS or not all(isinstance(item, str) for item in wanted):
        raise Refused(f'첨부는 {MAX_ATTACHMENTS}개까지입니다.')
    attached = []
    for file_id in wanted:
        found = site.store.get(user, file_id)
        if found is None or found[0].get('kind') not in ATTACHABLE:
            raise Refused('첨부한 파일을 찾을 수 없습니다. 다시 올려 주세요.')
        attached.append(found[0])
    return attached


# ── 모델에 보낼 모양 ──
async def attachment_text(site: Site, user: str, meta: dict[str, Any], current: bool) -> tuple[str, list[str]]:
    """첨부 하나를 모델에 설명하는 글과 쪽 그림(지금 질문일 때만). 고칠 수 있는 문서는 좌표가 적힌 개요를 준다."""
    found = site.store.get(user, meta['id'])
    if found is None:
        return f'[첨부했던 문서는 더 이상 보관되어 있지 않습니다: "{meta["name"]}"]', []
    kind, images, pages = found[0]['kind'], [], ''
    parsed = None
    try:
        parsed = await site.previews.parsed(user, found[0], found[1])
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


async def model_message(site: Site, user: str, message: dict[str, Any], current: bool) -> dict[str, Any]:
    """대화에 둔 메시지를 모델에 보낼 모양으로. 첨부는 지금 질문이면 쪽 그림까지, 지난 질문이면 글만 붙인다."""
    attached = message.get('files')
    if message['role'] != 'user':
        # 앞선 답에서 만든 파일·띄운 질문 카드는 답의 글에 붙이지 않고 안내문 끝(history_note)으로 알린다. 답 끝에 [이 답에서 만든 파일: …] 로
        # 붙였더니 모델이 그 모양을 따라 만들지도 않은 파일을 그렇게 적었다(실측). 예전 답에 옮겨 적힌 표기도 지워서 보낸다.
        return {'role': message['role'], 'content': agent_checks.strip_markers(message['content'])}
    if not attached:
        return {'role': message['role'], 'content': message['content']}
    text, images = message['content'], []
    for meta in attached:
        described, pictures = await attachment_text(site, user, meta, current)
        text += '\n\n' + described
        images += [{'type': 'image_url', 'image_url': {'url': f'data:image/jpeg;base64,{image}'}} for image in pictures]
    return {'role': 'user', 'content': [{'type': 'text', 'text': text}] + images if images else text}
