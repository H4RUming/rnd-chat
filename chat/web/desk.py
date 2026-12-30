"""대화에서 모델에 주는 에이전트 도구: 맡긴 일·메모(tasks.Desk)와 메일 보내기(mailer.Mailbox)를 계정에 이어 준다."""
from __future__ import annotations

import asyncio
from datetime import datetime
import logging
from typing import Any

from .. import mailer, tasks
from ..sources import Sources
from . import jobs
from .site import Site

log = logging.getLogger('rnd-chat')

# 에이전트 대화가 아닌 대화에서도 맡긴 일·메모 도구를 쓴다. 다만 결과는 그 대화가 아니라 에이전트 대화에 올라오므로,
# 도구 설명·결과·안내에서 "이 대화"를 에이전트 대화로 바꿔 모델이 엉뚱한 곳을 알려 주지 않게 한다.
AWAY_HEAD = ('여기는 메뉴의 "에이전트" 대화가 아닌, 사용자의 다른 대화입니다. 여기서도 일을 맡고 메모를 적을 수 있지만, '
             '맡긴 일의 결과와 데일리 보고는 여기가 아니라 에이전트 대화에 올라옵니다.')


def away_text(text: str) -> str:
    """에이전트 대화에서 쓰는 안내를 다른 대화에서 쓰는 말로 바꾼다."""
    return (text.replace('이 대화에서 답할 때마다', '어느 대화에서 답하든').replace('이 대화', '에이전트 대화')
                .replace('여기는 사용자의 에이전트 대화입니다.', AWAY_HEAD))


class AwayDesk:
    """에이전트 대화 밖에서 주는 맡긴 일·메모 도구(tasks.Desk 를 감싸 "이 대화"를 에이전트 대화로 바꾼다)."""

    def __init__(self, desk: Any):
        self.desk = desk

    def specs(self) -> list[dict[str, Any]]:
        return [{**spec, 'function': {**spec['function'], 'description': away_text(spec['function'].get('description') or '')}} for spec in self.desk.specs()]

    async def call(self, name: str, arguments: dict[str, Any]) -> Any:
        result = await self.desk.call(name, arguments)
        if result is not None:
            result.text = away_text(result.text)
        return result


def save_task(site: Site, user: str, task: dict[str, Any]) -> None:
    """맡긴 일을 저장한다(save_task 도구). 데일리 보고의 주제를 고쳤으면 관심 분야도 같게 맞춘다."""
    site.database.save_task(user, task)
    if task.get('kind') == tasks.DAILY:
        site.profiles.keep_tags(user, task.get('topics') or [])


def desk_for(site: Site, user: str) -> tasks.Desk:
    return tasks.Desk(lambda: site.database.tasks(user), lambda task: save_task(site, user, task), lambda task_id: site.database.delete_task(user, task_id),
                      site.briefing.max_tasks, site.profiles.mail_ok(user), site.briefing.time, notes=lambda: site.profiles.notes_of(user), keep_notes=lambda notes: site.profiles.save(user, notes=notes),
                      earliest=site.briefing.refresh_time, run_now=lambda task_id: jobs.run_now(site, user, task_id))


def mails_today(site: Site, user: str) -> int:
    day = datetime.now().strftime('%Y-%m-%d')
    return sum(int(row['asked_mails']) for row in site.database.usage(day, user) if row['day'] == day) if site.database is not None else 0


def mailbox_for(site: Site, user: str, sources: Sources) -> mailer.Mailbox | None:
    """send_mail 도구(모든 대화). 받는 주소는 그 계정의 주소로 정해져 있고, 본문의 [번호] 는 이 대화의 출처로 메일 끝에 붙는다."""
    if site.database is None or not site.settings.mail.username:
        return None

    async def deliver(subject: str, body: str) -> None:
        page, plain = mailer.render(body, sources.items, subject, site.briefing.app_url)
        await asyncio.to_thread(mailer.send, site.settings.mail, site.emails[user], subject, page, plain)
        site.count_usage(user, mails=1, asked_mails=1)
        log.info('model mail sent user=%s subject=%r', user, subject)
    return mailer.Mailbox(deliver, lambda: site.profiles.mail_ok(user), lambda: mailer.MAX_PER_DAY - mails_today(site, user))
