"""맡긴 일을 한 번 한다: 모델이 찾아 쓰기 → (데일리 보고면) 원자료와 맞추기 → 에이전트 대화에 올리기 → 메일.

언제 하는지는 jobs.py 가 정한다. 모든 맡긴 일이 하는 것은 TaskRun 에, 데일리 보고만 다르게 하는 것은 DailyRun 에 있다.
보고의 내용(부분, 표의 칸, 금액)을 고치려면 여기가 아니라 데일리 보고 쪽(tasks)을 본다.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from .. import brief, conditions, daily_iris, daily_money, daily_report, mailer, rows, tables, tasks
from ..llm import LlmError
from ..localtools import LocalTools
from ..sources import Sources, cited_numbers
from . import daily_page
from .answers import StepLog
from .conversations import latest_files
from .site import Site

log = logging.getLogger('rnd-chat')

TIME_LIMIT = 1800                # 모델이 일 하나를 하는 데 쓰는 시간의 상한(초)


async def run_task(site: Site, user: str, task_id: str, day: str, force: bool = False, mail: bool = False) -> dict[str, Any] | None:
    """맡긴 일 하나를 한다. force: 화면에서 지금 하라고 한 것(새 것이 없어도 올린다).
    mail: 그 일의 메일 설정과 상관없이 메일로도 보낸다(run_task_now: "어떻게 오는지 메일로 보내줘"). 한 번만 하는 일은 하고 나면 지운다.
    지금 하라고 한 것(force)은 정해진 실행과 따로 센다: 그날의 정해진 실행을 대신하지 않고, "새 것만" 가리는 기억(seen)도 건드리지 않는다
    (기록은 last 가 아니라 last_now 에 둔다). 돌려주는 것: 하고 난 뒤의 일(없거나 이미 하는 중이거나 하는 동안 지웠으면 None)."""
    task = next((task for task in site.database.tasks(user) if task['id'] == task_id), None)
    if task is None or (user, task_id) in site.running:
        return None
    site.running.add((user, task_id))
    work = (DailyRun if task.get('kind') == tasks.DAILY else TaskRun)(site, user, task, day, force)
    work.mark('running')
    try:
        answer = await work.finish(await work.write())
        cited = work.cited(answer)
        if work.dropped():
            work.discard_files()
            log.info('task dropped while running user=%s task=%r', user, task['title'])
            return None
        if not force and work.nothing_new(answer, cited):
            work.discard_files()                             # 올리지 않는 결과가 만든 파일은 남기지 않는다
            site.conversations.tidy(user, work.thread['id'])
            work.mark('quiet', **work.learned(cited))
            log.info('task quiet user=%s task=%r', user, task['title'])
            return work.stored()
        message = work.post(answer)
        note = await work.send_mail(answer, message) if (task.get('mail') or mail) and site.profiles.mail_ok(user) else ''
        work.mark('done', note, **work.learned(cited))
        if task.get('date') and not force:                   # 한 번만 하는 일: 정한 날에 했으니 목록에서 뺀다(결과는 대화에 남는다)
            site.database.delete_task(user, task_id)
        log.info('task done user=%s task=%r steps=%d mailed=%s', user, task['title'], len(work.steps.steps), note == 'mailed')
    except Exception as exc:
        log.exception('task failed user=%s task=%s', user, task_id)
        work.discard_files()
        work.mark('error', '모델 서버가 답하지 않았습니다' if isinstance(exc, (LlmError, asyncio.TimeoutError)) else f'{type(exc).__name__}: {str(exc)[:200]}')
    finally:
        work.close()
        site.running.discard((user, task_id))
    return work.stored()


class TaskRun:
    """맡긴 일 한 번의 상태. run_task 가 만들어 차례대로 부른다: write → finish → (올릴 것이 있으면) post → send_mail."""

    def __init__(self, site: Site, user: str, task: dict[str, Any], day: str, force: bool):
        self.site, self.user, self.task, self.day, self.force = site, user, task, day, force
        self.record = 'last_now' if force else 'last'
        earlier = task.get(self.record) or {}
        self.attempts = int(earlier.get('attempts') or 0) + 1 if earlier.get('day') == day else 1
        self.steps = StepLog()
        self.files: list[dict[str, Any]] = []                # 모델이 이번에 만든 파일
        self.began = 0.0

    # ── 일의 기록 ──
    def stored(self) -> dict[str, Any] | None:
        return next((task for task in self.site.database.tasks(self.user) if task['id'] == self.task['id']), None)

    def mark(self, status: str, note: str = '', **more: Any) -> None:
        """일에 이번 실행의 상태를 적는다. more: 다음 실행이 볼 기억(learned). 지금 하라고 한 것은 기억을 남기지 않는다."""
        fresh = self.stored()                                # 하는 동안 사용자가 고치거나 지웠을 수 있다
        if fresh is not None:
            self.site.database.save_task(self.user, {**fresh, **({} if self.force else more), self.record: {
                'day': self.day, 'status': status, 'at': time.time(), 'note': note[:300], 'attempts': self.attempts}})

    def dropped(self) -> bool:
        """하는 동안 지웠는가(일을 지웠거나, 에이전트를 처음부터 다시 했다)."""
        return self.stored() is None or self.site.conversations.get(self.user, self.thread['id']) is not self.thread

    def discard_files(self) -> None:
        for meta in self.files:
            self.site.store.delete(self.user, meta['id'])

    def close(self) -> None:
        """성공하든 실패하든 끝에 부른다."""

    # ── 모델이 쓴다 ──
    async def write(self) -> str:
        site, user = self.site, self.user
        self.thread = site.conversations.assistant(user)
        self.sources = Sources(self.thread['sources'])
        self.local = LocalTools(site.store, user, site.previews, self.sources)
        self.order = self.instruction()
        async with site.gate:
            self.began = time.monotonic()
            outcome = await asyncio.wait_for(site.run([{'role': 'user', 'content': self.order}], self.listen, self.local), timeout=TIME_LIMIT)
        site.count_usage(user, outcome, runs=1)
        answer = outcome.answer.strip()
        if not answer:
            raise RuntimeError('결과 글이 비어 있습니다')
        return answer

    def instruction(self) -> str:
        return tasks.instruction(self.task, self.day, str(self.task.get('last_ok') or ''), self.site.profiles.notes_of(self.user))

    async def listen(self, event: dict[str, Any]) -> None:
        if event['type'] == 'file':
            self.files.append(event['file'])
        self.steps.on(event)

    async def finish(self, answer: str) -> str:
        """모델이 쓴 글을 올리기 전에 고친다."""
        return answer

    # ── 새 것이 있는가 ──
    def cited(self, answer: str) -> list[str]:
        """답이 가리키는 자료의 주소."""
        known = {source['n']: source['url'] for source in self.sources.items}
        return [known[number] for number in sorted(cited_numbers(answer)) if number in known]

    def nothing_new(self, answer: str, cited: list[str]) -> bool:
        return tasks.nothing_new(self.task, answer, cited)

    def learned(self, cited: list[str]) -> dict[str, Any]:
        """다음 실행이 "새 것"을 가리려고 일에 적어 둘 것."""
        return {'last_ok': self.day, 'seen': tasks.remember(self.task, cited)}

    # ── 알린다 ──
    def post(self, answer: str) -> dict[str, Any]:
        """에이전트 대화에 올린다. 돌려주는 것: 올린 메시지."""
        auto = {'task': self.task['id'], 'title': self.task['title'], 'day': self.day, 'at': time.time()}
        item = self.site.conversations.append(self.user, self.thread['id'], self.order, answer, None, latest_files(self.files), auto=auto,
                                              steps=self.steps.steps, seconds=round(time.monotonic() - self.began, 1))
        message = item['messages'][-1]
        self.site.conversations.tidy(self.user, self.thread['id'])
        return message

    async def send_mail(self, answer: str, message: dict[str, Any]) -> str:
        """메일로도 보낸다. 메일이 안 가도 결과는 대화에 남는다. 돌려주는 것: 일에 적어 둘 말(보냈으면 'mailed')."""
        site = self.site
        try:
            title = tasks.subject(self.task, self.day, answer)
            page, plain, attachments = self.letter(answer, title)
            await asyncio.to_thread(mailer.send, site.settings.mail, site.emails[self.user], title, page, plain, attachments=attachments)
            site.count_usage(self.user, mails=1)
            message['mailed'] = True                         # 화면에 "메일로 보냄"을 붙인다
            site.conversations.mark(self.user, self.thread['id'])
            return 'mailed'
        except Exception as exc:
            log.warning('task mail failed user=%s error=%s', self.user, type(exc).__name__)
            return f'메일을 보내지 못했습니다: {type(exc).__name__}'

    def letter(self, answer: str, title: str) -> tuple[str, str, list[tuple[str, bytes]]]:
        """메일의 (HTML 본문, 글 본문, 붙일 파일들)."""
        page, plain = mailer.render(answer, self.sources.items, title, self.site.briefing.app_url, day=self.day, kind=mailer.TASK)
        return page, plain, []


class DailyRun(TaskRun):
    """데일리 보고 한 번. 주제는 지금의 관심 분야 태그이고, 검색 조건·다른 맡긴 일·준비 중인 체크리스트·최근 대화까지 보고 쓴다."""

    prefetch: rows.Prefetch | None = None

    def close(self) -> None:
        if self.prefetch is not None:                        # 실패했거나 끝났으면 남은 미리 쓰기를 멈춘다
            self.prefetch.cancel()

    def instruction(self) -> str:
        site, user, profiles = self.site, self.user, self.site.profiles
        self.chosen = profiles.conditions_of(user)           # 기간·분야는 데일리 보고가 따로 정한다(지역만)
        self.task = {**self.task, 'topics': profiles.tags_of(user)}
        others = [entry for entry in site.database.tasks(user) if entry['id'] != self.task['id'] and not entry.get('paused')]
        preparing = [entry for entry in site.checklists.summaries(user) if entry['done'] < entry['total']]
        self.recent = recent_of(site, user, self.day, self.sources)
        self.local.system_note = conditions.note(self.chosen, daily=True) + profiles.note_for(user, self.local) + site.checklists.note(user)      # 내 정보, 체크리스트의 남은 항목·일정까지
        # 에이전트가 발췌를 받는 순간 그 공고들의 칸(사업 내용·준비할 것·내 조건·지원 금액)을 공고마다 동시에 쓰기 시작한다
        self.local.prefetch = self.prefetch = rows.Prefetch(site.model(), site.hub, lambda: profiles.company_of(user), profiles.tags_of(user), self.day)
        self.local.chores = bool(others or preparing)
        return tasks.instruction(self.task, self.day, str(self.task.get('last_ok') or ''), profiles.notes_of(user),
                                 conditions=conditions.where(self.chosen), others=others, checklists=preparing, recent=self.recent)

    async def finish(self, answer: str) -> str:
        """공고 표의 마감일·내 조건·요약의 숫자를 원자료(출처·공고문 발췌)와 맞추고, 코드가 직접 쓰는 부분(공모예고, 인터넷 공시)을 붙인다."""
        site, user, day, items = self.site, self.user, self.day, self.sources.items
        since = str(self.task.get('last_ok') or '')
        answer = await daily_report.settle_report(answer, items, self.local, day, site.model(), site.profiles.tags_of(user))
        answer = daily_report.check_reasons(answer, items, self.recent)
        tags = site.profiles.tags_of(user)
        answer = daily_iris.with_upcoming(answer, await daily_iris.upcoming_section(site.hub, tags, since, day))
        # 공시를 고르는 낱말: 관심 태그 + 주력 제품·기술의 낱말
        words = [*tags, *daily_iris.product_words(site.profiles.company_of(user).get('product'), tags)]
        self.fresh_rfp, self.rfp_ids = await daily_iris.pblntf_section(site.hub, words, since, day, self.task.get('pblntf_seen'))
        open_rfp = await daily_iris.pblntf_open_section(site.hub, words, day, self.rfp_ids)      # 관심 분야에 맞고 의견 접수 중인 공시(새 공시 바로 아래)
        answer = daily_iris.with_pblntf(answer, self.fresh_rfp + ('\n' if self.fresh_rfp and open_rfp else '') + open_rfp)
        return daily_iris.with_interest(answer)                   # 관심 분야: 공시 바로 뒤에 지금 신청할 수 있는 공고

    def nothing_new(self, answer: str, cited: list[str]) -> bool:
        return not self.fresh_rfp and super().nothing_new(answer, cited)      # 새 공시만 있어도 알린다

    def learned(self, cited: list[str]) -> dict[str, Any]:
        return {**super().learned(cited), 'pblntf_seen': list(dict.fromkeys([*(self.task.get('pblntf_seen') or []), *self.rfp_ids]))[-300:]}

    def letter(self, answer: str, title: str) -> tuple[str, str, list[tuple[str, bytes]]]:
        """본문에는 부분마다 7건씩만 싣고, 나머지는 전체 목록(링크, 붙인 엑셀)으로 보인다."""
        site, user, day, app_url = self.site, self.user, self.day, self.site.briefing.app_url
        company, tags = site.profiles.company_of(user), site.profiles.tags_of(user)
        sheet = daily_page.full_list(site, answer, self.sources.items, day, company, self.chosen, tags)[1]
        page, plain = mailer.render(daily_report.mail_text(answer), self.sources.items, title, app_url, day=day, kind=mailer.DAILY,
                                    full=f'{app_url}/daily/{day}' if app_url and daily_report.has_rest(answer) else '',
                                    **tasks.daily_mail(company, conditions.where(self.chosen), tags, app_url))
        return page, plain, [(f'데일리 보고 전체 목록 {day}.xlsx', sheet)]


def recent_of(site: Site, user: str, day: str, sources: Sources) -> dict[str, Any]:
    """데일리 보고의 "대화에서 찾던 공고"의 근거: 최근 대화에서 물은 것과, 그 대화들의 답에 실렸던 아직 마감 전인 공고.
    공고는 에이전트 대화의 출처로 올려 두고(번호를 준다) 그 번호를 함께 돌려준다. 모델이 싣지 않은 것은 실행 뒤 tidy 가 덜어 낸다."""
    now = time.time()
    talks = [item for item in site.conversations.items(user) if item.get('kind') != 'assistant' and now - float(item.get('updated') or 0) <= tasks.RECENT_DAYS * 86400]
    notices: list[dict[str, Any]] = []
    taken: set[str] = set()
    for item in sorted(talks, key=lambda item: -float(item.get('updated') or 0)):
        known = {source['n']: source for source in item.get('sources') or [] if isinstance(source, dict) and 'n' in source}
        when = time.strftime('%m-%d', time.localtime(float(item.get('updated') or 0)))
        answers = [message['content'] for message in reversed(item['messages']) if message['role'] == 'assistant']
        for number in (number for answer in answers for number in dict.fromkeys(cited_numbers(answer))):
            source = known.get(number)
            url = str((source or {}).get('url') or '')
            end = tables.source_window(source)[1]
            if not source or url in taken or not daily_money.NOTICE_IDS.search(url) or (end and end < day) or len(notices) >= tasks.RECENT_NOTICES:
                continue
            taken.add(url)
            mine = sources.adopt(source)
            if mine:
                notices.append({'n': mine, 'title': source.get('title') or '', 'end': end, 'day': when, 'talk': ' '.join(str(item.get('title') or '').split())[:30]})
    return {'questions': brief.asked(talks, now, tasks.RECENT_DAYS)[:tasks.RECENT_QUESTIONS], 'notices': notices}
