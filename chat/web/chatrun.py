"""질문 하나에 답한다: 모델에 줄 것(앞선 차례, 도구, 안내) 모으기 → 답 만들기 → 대화에 저장하기.

답을 만드는 일은 연결과 떼어 둔다. 다른 대화로 옮기거나 창을 닫아도 끝까지 만들어 저장하고, 화면이 다시 붙으면(/api/chat/stream) 이어 받는다.
모델에게 알려 줄 것을 더하려면 _notes 에, 모델이 쓸 도구를 더하려면 _tools 에 더한다. 찾고 답을 쓰는 일 자체는 agent.run 이 한다.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from .. import agent, cards, conditions, editing, files as filestore, tasks
from ..llm import LlmError
from ..localtools import LocalTools
from ..sources import TIDY_OVER, Sources, cited_numbers
from . import desk, jobs
from .answers import Answer, Stages, StepLog
from .asking import Question, model_message
from .conversations import CONTEXT_MESSAGES, for_model, history_note, latest_files, new_message
from .documents import FILE_FIELDS
from .site import Site

log = logging.getLogger('rnd-chat')

# 카드로 받은 답 가운데 사용자의 사정은 메모로 남긴다(다음 공고에서 다시 묻지 않게. 실측: 남기지 않았다)
CARD_NOTE = ('\n\n[이번 차례는 질문 카드에 대한 답입니다] 판단을 이어 가기 전에, 답 가운데 내 정보 항목(소재지, 기업 형태, 설립일, '
             '상시근로자 수, 매출, 업종, 인증·보유, 대표자)은 update_profile 로 저장하고, 그 밖에 다른 공고에서도 쓰일 사정'
             '(보유 지식재산, 먼저 선정된 사업 등)은 save_note 로 짧게 적어 두세요. '
             '이미 메모에 있는 것은 고쳐 쓰고(note_id), "아직 정해지지 않음"·"건너뜀" 같은 답과 그 공고에만 해당하는 답은 적지 않습니다.')


def start(site: Site, user: str, question: Question) -> Answer:
    """답을 만들기 시작한다. 돌려주는 것: 화면에 흘려보낼 답(answers.relay)."""
    run = ChatRun(site, user, question)
    site.runs.add(run.answer)
    run.answer.task = jobs.start_job(site, run.work())       # 서버가 내려갈 때 거둔다
    run.answer.task.add_done_callback(run.settled)
    return run.answer


class ChatRun:
    """질문 하나에 답하는 동안의 상태."""

    def __init__(self, site: Site, user: str, question: Question):
        self.site, self.user, self.question = site, user, question
        if question.card is not None:
            question.card['ask']['answered'] = True          # 다른 창에서 같은 카드에 또 답하지 못하게 바로 막는다(답을 못 만들면 되돌린다)
        self.fresh = question.conversation is None           # 새 대화: 자리를 먼저 만들어 첫 이벤트로 id 를 알린다(화면이 다른 대화로 옮겨도 다시 찾아온다)
        self.thread = site.conversations.start(user, question.text) if self.fresh else question.conversation
        self.home = self.thread.get('kind') == 'assistant'   # 에이전트 대화(데일리 보고·맡긴 일의 결과가 올라오는 곳)
        self.answer = Answer(user, self.thread['id'], self._opening())
        self.stages = Stages(self.answer)
        self.kept = False                                    # 답을 대화에 저장했는가
        # 답과 함께 남길 기록(대화를 다시 열어도 볼 수 있게)
        self.steps = StepLog()                               # 도구 사용 내역
        self.files: list[dict[str, Any]] = []                # 만든 문서
        self.made: dict[str, Any] = {'ask': None, 'checklist': None}      # 띄운 질문 카드, 만들거나 고친 체크리스트의 id
        self.context: dict[str, int] = {}                    # 마지막 모델 호출이 읽은 문맥(머리 줄에 보인다)

    def _opening(self) -> dict[str, Any]:
        """화면이 받는 첫 이벤트."""
        question, again = self.question, self.question.regenerate
        return {'type': 'conversation', 'id': self.thread['id'], 'title': self.thread['title'], 'kind': self.thread.get('kind') or '', 'fresh': self.fresh,
                'started': round(time.time(), 3), 'regenerate': again, 'question': '' if again else question.text,
                'files': [] if again else [{key: meta[key] for key in FILE_FIELDS if key in meta} for meta in question.files],
                **({'answers': question.pairs} if question.card is not None else {})}

    # ── 답 만들기 ──
    async def work(self) -> None:
        try:
            history = await self._history()
            if self.site.gate.locked():
                self.answer.publish({'type': 'queued'})
            local = self._tools()
            async with self.site.gate:
                began = time.monotonic()
                outcome = await self.site.run(history, self.listen, local)
            self._save(outcome, round(time.monotonic() - began, 1))
        except asyncio.CancelledError:                       # 멈추기(stop), 대화 지우기: 이 질문은 저장하지 않는다
            self._failed({'type': 'stopped'})
        except (LlmError, filestore.FileError, editing.EditError) as exc:
            self._failed({'type': 'error', 'message': str(exc)})
        except Exception:
            log.exception('chat failed user=%s', self.user)
            self._failed({'type': 'error', 'message': '답을 만드는 중 오류가 났습니다.'})
        finally:
            self._close()

    async def listen(self, event: dict[str, Any]) -> None:
        """agent.run 이 알리는 일(도구 호출과 결과, 글 조각, 만든 파일 …)을 기록하고 화면에 흘려보낸다."""
        kind = event['type']
        self.steps.on(event)
        if kind == 'context' and event.get('tokens'):
            self.context.update(tokens=int(event['tokens']), limit=int(event.get('limit') or 0))
        elif kind == 'file':
            self.files.append(event['file'])
        elif kind == 'ask':
            self.made['ask'] = event['ask']
        elif kind == 'checklist':
            self.made['checklist'] = event['checklist']['id']
        elif kind in ('tool_call', 'tool_result'):
            event = {**event, 'at': round(time.time(), 3)}   # 화면이 단계마다 걸린 시간을 보인다
        self.stages.publish(event)

    def _failed(self, event: dict[str, Any]) -> None:
        if self.fresh and not self.kept:                     # 새 대화의 자리는 거둔다(화면은 새 대화로 남겨 다시 보낼 수 있게)
            self.site.conversations.discard(self.user, self.thread['id'])
            event['dropped'] = True
        self.answer.publish(event)

    def _close(self) -> None:
        if self.question.card is not None and not self.kept:      # 답을 만들지 못했다: 카드에 다시 답할 수 있게 둔다
            self.question.card['ask']['answered'] = False
        self.answer.close()

    def settled(self, _: asyncio.Task) -> None:
        """일이 끝났다. 시작하기도 전에 멈춘 일이면(work 의 마무리가 돌지 않았다) 여기서 마무리한다."""
        if self.answer.running:
            self._failed({'type': 'stopped'})
            self._close()

    # ── 모델에 줄 것 ──
    async def _history(self) -> list[dict[str, Any]]:
        """앞선 차례들과 이번 질문."""
        earlier = for_model(self.question.earlier[-CONTEXT_MESSAGES:])
        history = [await model_message(self.site, self.user, message, False) for message in earlier]
        return [*history, await model_message(self.site, self.user, new_message('user', self.question.text, self.question.files), True)]

    def _tools(self) -> LocalTools:
        """이번 답에서 쓸 도구: 문서, 질문 카드·체크리스트, 내 정보, 맡긴 일·메모, 메일. 모든 대화에 준다.
        맡긴 일의 결과는 어느 대화에서 맡겼든 에이전트 대화에 올라온다."""
        site, user = self.site, self.user
        self.sources = Sources(self.thread['sources'])
        inner = desk.desk_for(site, user) if site.desk_on else None
        if inner is not None and not self.home:
            inner = desk.AwayDesk(inner)
        extra = cards.Tools(user, site.checklists, site.store.has, inner, self.thread['id'], profile=site.profiles.tools_for(user))
        local = LocalTools(site.store, user, site.previews, self.sources, extra=[extra, desk.mailbox_for(site, user, self.sources)])
        local.status = site.profiles.conditions_of(user)['status']       # 고른 접수 상태: 어긴 줄을 돌려보내고 빼는 데 쓴다(agent._off_rows)
        local.system_note = ''.join(self._notes(local))
        return local

    def _notes(self, local: LocalTools) -> list[str]:
        """안내문 끝에 붙일 이 사람·이 대화의 사정."""
        site, user, profiles = self.site, self.user, self.site.profiles
        earlier = self.question.earlier
        recent = earlier[-CONTEXT_MESSAGES:]
        notes = [
            # 앞선 답에서 쓰인 출처 번호: 이어지는 질문에서도 같은 번호로 가리키게 한다
            self.sources.note(set().union(*(cited_numbers(message['content']) for message in earlier if message['role'] == 'assistant'))),
            # 앞선 차례에 무엇을 찾았고 그중 얼마나 봤는지(앞선 답의 목록에서만 골라 답하지 않게)
            agent.earlier_searches([message.get('steps') or [] for message in recent if message['role'] == 'assistant']),
            history_note(for_model(recent)),                 # 앞선 답에서 만든 파일(file_id)·띄운 질문 카드
            conditions.note(profiles.conditions_of(user), profiles.tags_of(user)),
            profiles.note_for(user, local),                  # 내 정보(기업 정보·관심 분야): 공고의 신청 자격과 대조한다
            site.checklists.note(user),
        ]
        if site.desk_on:
            told = tasks.note(site.database.tasks(user), site.briefing.max_tasks, profiles.mail_ok(user), site.briefing.time, notes=profiles.notes_of(user))
            notes.append(told if self.home else desk.away_text(told))
            if self.question.ask_id:
                notes.append(CARD_NOTE)
        return notes

    # ── 저장하기 ──
    def _save(self, outcome: agent.Outcome, seconds: float) -> None:
        site, user, question = self.site, self.user, self.question
        site.count_usage(user, outcome, questions=1)
        self._log(outcome, seconds)
        files = latest_files(self.files)
        record = {'steps': self.steps.steps, 'seconds': seconds, **self.made, 'context': dict(self.context)}
        if outcome.stopped:                                  # 상한에 걸려 마무리한 답은 나중에 찾아볼 수 있게 남긴다
            record['stopped'] = getattr(outcome, 'limit', '') or outcome.stopped
        if question.regenerate:
            for meta in self.thread['messages'][-1].get('files') or []:       # 바뀌어 사라지는 답의 파일은 더 열 길이 없다
                site.store.delete(user, meta['id'])
            item = site.conversations.replace_answer(user, self.thread['id'], outcome.answer, files, **record)
        else:
            item = site.conversations.append(user, self.thread['id'], question.text, outcome.answer, question.files, files, self.sources.items, **record)
        if question.card is not None:                        # 카드에 대한 답: 사용자 메시지에 [{question, answer}] 를 붙이고 카드를 답한 것으로 남긴다
            item['messages'][-2]['answers'] = question.pairs
            site.conversations.mark(user, item['id'])
        self.kept = True
        if self.made['checklist']:
            site.checklists.attach(user, self.made['checklist'], item['id'])
        if self.home or len(item['sources']) > TIDY_OVER:    # 보통 대화도 검색이 거듭되면 번호가 찬다(실측: 세 번째 질문에서 400개)
            site.conversations.tidy(user, item['id'])
        self.answer.publish({'type': 'done', 'conversation_id': item['id'], 'title': item['title'], 'index': len(item['messages']) - 1})

    def _log(self, outcome: agent.Outcome, seconds: float) -> None:
        usage = getattr(outcome, 'usage', None) or {}
        log.info('answer user=%s steps=%d seconds=%.1f prompt=%d completion=%d peak=%d compressed=%d stopped=%s',
                 self.user, outcome.steps, seconds, usage.get('prompt_tokens', 0), usage.get('completion_tokens', 0),
                 getattr(outcome, 'peak', 0), getattr(outcome, 'compressed', 0), getattr(outcome, 'limit', '') or outcome.stopped or '-')
