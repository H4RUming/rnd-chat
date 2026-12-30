"""계정별 대화: 저장과 불러오기, 그리고 앞선 차례를 모델에 넘길 모양으로 바꾸기."""
from __future__ import annotations

from collections import OrderedDict
import re
import secrets
import time
from typing import Any

from ..sources import Sources, cited_numbers

MAX_CONVERSATIONS, MAX_MESSAGES, CONTEXT_MESSAGES = 50, 200, 20
AGENT_TITLE = '에이전트'          # 에이전트 대화의 제목(대화 목록에 보인다)
_MARKUP = re.compile(r'[*#|`>\[\]]+|-{3,}')           # 검색 결과에 붙이는 글에서는 마크다운 기호를 뺀다


def latest_files(created: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """한 답에서 같은 문서를 여러 번 고쳤으면 마지막 것만 남긴다(중간본은 카드로 보여 주지 않는다)."""
    replaced = {meta.get('previous') for meta in created if meta.get('previous')}
    return [meta for meta in created if meta['id'] not in replaced]


def new_message(role: str, content: str, files: list | None, **extra: Any) -> dict[str, Any]:
    """대화에 두는 메시지 하나. extra: 답에 딸린 기록(steps = 도구 사용 내역, seconds = 걸린 시간)."""
    message = {'role': role, 'content': content, **{key: value for key, value in extra.items() if value not in (None, [], {})}}
    if files:
        message['files'] = files
    return message


def history_note(messages: list[dict[str, Any]]) -> str:
    """앞선 답에 딸린 기록(만든 파일과 그 file_id, 띄운 질문 카드)을 모델에 알려 주는 글. 안내문 끝에 붙인다."""
    lines, question = [], ''
    for message in messages:
        if message.get('role') == 'user':
            question = ' '.join(str(message.get('content') or '').split())[:40]
            continue
        label = f'「{question}」에 대한 답' if question else '앞선 답'
        if message.get('files'):
            lines.append(f'- {label}에서 만든 파일: ' + ', '.join(f'{meta["name"]} (file_id: {meta["id"]})' for meta in message['files']))
        if isinstance(message.get('ask'), dict):         # 사용자가 카드 대신 글로 답할 수 있다
            asked = '; '.join(str(item.get('question') or '') for item in message['ask'].get('questions') or [])
            lines.append(f'- {label}에서 띄운 질문 카드{"" if message["ask"].get("answered") else "(아직 답 없음)"}: {asked}')
    if not lines:
        return ''
    return ('\n\n이 대화의 앞선 답에 딸린 기록입니다(사용자 화면에는 카드로 보입니다). 앞서 만든 파일을 고치거나 가리킬 때 file_id 를 쓰되, '
            '이 기록의 모양이나 file_id 는 답에 적지 않습니다. 이번 답에서 만든 파일은 이번에 도구가 돌려준 결과로만 말합니다:\n' + '\n'.join(lines[-20:]))


def for_model(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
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

    def start(self, user: str, question: str) -> dict[str, Any]:
        """새 대화의 자리를 먼저 만든다(답을 만들기 시작할 때). 답이 저장될 때(append) 처음 파일에 남는다:
        답을 못 만들면 discard 로 지우고, 서버가 그사이 내려가도 빈 대화가 남지 않는다."""
        mine = self._data.setdefault(user, OrderedDict())
        item = {'id': secrets.token_urlsafe(9), 'title': ' '.join(question.split())[:40] or '새 대화', 'messages': [], 'updated': time.time(), 'sources': []}
        mine[item['id']] = item
        return item

    def discard(self, user: str, conversation_id: str) -> None:
        """start 로 만든 자리에 아무것도 저장되지 않았으면 지운다."""
        item = self.get(user, conversation_id)
        if item is not None and not item['messages'] and item.get('kind') != 'assistant':
            self.delete(user, conversation_id)

    def post(self, user: str, conversation_id: str, answer: str, **extra: Any) -> dict[str, Any] | None:
        """질문 없이 조수의 글 하나만 잇는다(에이전트가 스스로 알리는 것, 예: 데일리 보고에 주제를 더했다)."""
        item = self.get(user, conversation_id)
        if item is None:
            return None
        item['messages'].append(new_message('assistant', answer, None, **extra))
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
        item['messages'][-1] = new_message('assistant', answer, files, **extra)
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
        item['messages'] += [new_message('user', question, attached, auto=auto), new_message('assistant', answer, files, **extra)]
        del item['messages'][:-MAX_MESSAGES]
        item['updated'] = time.time()
        mine.move_to_end(item['id'])
        self._keep(user, item)
        return item
