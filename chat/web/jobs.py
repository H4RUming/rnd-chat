"""맡긴 일을 언제 할지 정하고 시작한다: 30초마다 때가 된 것 보기(task_tick), 지금 해 보기(run_now), 자주 물은 주제 더하기(pick_topics).

일을 하는 과정은 taskrun.py 에 있다. task_tick 은 서버가 떠 있는 동안 server.py 가 되풀이해 부른다.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import time
from typing import Any, Awaitable

from .. import brief, interests, tasks
from .site import Site
from .taskrun import run_task

log = logging.getLogger('rnd-chat')

MAX_ADDED_TOPICS = 2             # 보통 대화에서 자주 물은 주제를 데일리 보고에 하루에 몇 개까지 더할지
RETRIES, RETRY_AFTER = 3, 1200   # 실패한 일을 같은 날 다시 해 보는 횟수와 간격(초)
STALE_AFTER = 3600               # "하는 중"으로 이만큼(초) 남아 있으면 하다가 서버가 꺼진 것으로 본다


def start_job(site: Site, work: Awaitable[Any]) -> asyncio.Task:
    """응답과 상관없이 뒤에서 돌리는 일(맡긴 일을 지금 하기). 서버가 내려갈 때 거둔다."""
    job = asyncio.ensure_future(work)
    site.background.add(job)
    job.add_done_callback(site.background.discard)
    return job


async def run_now(site: Site, user: str, task_id: str) -> str:
    """run_task_now 도구: 일을 지금 하기 시작한다(결과는 에이전트 대화에, 메일을 받을 수 있으면 메일로도). 대화의 차례가 끝나기를
    기다리지 않으므로, 모델 호출 수의 상한(gate)을 그 차례와 나눠 쓰다가 막히는 일이 없다."""
    if (user, task_id) in site.running:
        return '이미 하고 있습니다. 끝나면 이 대화에 결과가 올라옵니다.'
    start_job(site, run_task(site, user, task_id, datetime.now().strftime('%Y-%m-%d'), force=True, mail=True))
    return ('시작했습니다. 몇 분 뒤 이 대화에 결과가 올라오고 메일로도 갑니다.' if site.profiles.mail_ok(user) else
            '시작했습니다. 몇 분 뒤 이 대화에 결과가 올라옵니다. 이 계정은 메일을 받을 수 없어(주소가 없거나 메일 받기를 꺼 둠) 메일로는 가지 않습니다.')


# ── 정해진 때에 하기 ──
async def task_tick(site: Site, now: datetime | None = None) -> list[tuple[str, str]]:
    """할 때가 된 일을 한다. 돌려주는 것: 이번에 한 (계정, 일 이름)들. 서버가 꺼져 있던 시각의 일은 그날 안에 켜지면 그때 한다."""
    now = now or datetime.now()
    day, made = now.strftime('%Y-%m-%d'), []
    if not site.desk_on:
        return made
    refreshing = refresh_pending(site, now)
    for user, mine in site.database.tasks().items():
        if not site.users.taken(user):                       # 없어진 계정의 일은 하지 않는다
            continue
        for task in mine:
            if tasks.expired(task, day) and (user, task['id']) not in site.running:      # 한 번만 하는 일인데 하지 못하고 그날이 지났다
                site.database.delete_task(user, task['id'])
                log.info('one-off task expired user=%s task=%r', user, task['title'])
            elif is_due(site, user, task, now, refreshing):
                await run_task(site, user, task['id'], day)
                made.append((user, task['title']))
    if now.strftime('%H:%M') >= max(site.briefing.time, site.briefing.refresh_time):
        for user in site.conversations.users():
            if site.users.taken(user):
                try:
                    await pick_topics(site, user, day)
                except Exception:
                    log.exception('topic pick failed user=%s', user)
    return made


def is_due(site: Site, user: str, task: dict[str, Any], now: datetime, refreshing: bool) -> bool:
    """지금 할 때인가: 정한 시각이 지났고 오늘 아직 하지 않았다. 하다가 서버가 꺼졌거나 실패한 것은 조금 뒤에 다시 한다."""
    late = tasks.minutes_late(task, now, site.briefing.refresh_time)
    if task.get('paused') or late is None or late < 0 or (user, task['id']) in site.running:
        return False
    if refreshing and late < site.briefing.wait_minutes:     # 새벽 자료 갱신이 끝나기를 조금 기다린다
        return False
    last = task.get('last') or {}
    if last.get('day') != now.strftime('%Y-%m-%d'):
        return True
    since = time.time() - float(last.get('at') or 0)
    if last.get('status') == 'running':
        return since > STALE_AFTER
    return last.get('status') == 'error' and int(last.get('attempts') or 0) < RETRIES and since > RETRY_AFTER


def refresh_pending(site: Site, now: datetime) -> bool:
    """오늘 자료 갱신이 시작됐는데 아직 안 끝났는가(끝나기를 조금 기다렸다가 일을 한다)."""
    if not site.briefing.refresh_status:
        return False
    try:
        status = json.loads(Path(site.briefing.refresh_status).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return str(status.get('started', '')).startswith(now.strftime('%Y-%m-%d')) and not status.get('finished')


# ── 자주 물은 주제 ──
async def pick_topics(site: Site, user: str, day: str) -> list[str]:
    """보통 대화에서 거듭 물은 주제 가운데 데일리 보고가 아직 챙기지 않는 것을 데일리 보고의 topics 에 스스로 더하고,
    에이전트 대화에 한 줄로 알린다(added_topic: 화면에 "빼기"가 붙는다). 사용자가 뺀 주제(muted)는 다시 더하지 않는다.
    하루 한 번, 데일리 보고가 있고 지난번에 살핀 뒤로 새 대화가 있었던 계정만 모델에 묻는다. 돌려주는 것: 더한 주제들."""
    daily = site.profiles.daily_of(user)
    profile = site.profiles.read(user)
    if daily is None or profile.get('topics_day') == day:
        return []
    talks = [item for item in site.conversations.items(user) if item.get('kind') != 'assistant']
    newest = max((float(item.get('updated') or 0) for item in talks), default=0.0)
    changes: dict[str, Any] = {'topics_day': day}
    fresh: list[dict[str, str]] = []
    if newest > float(profile.get('topics_at') or 0) and len(site.profiles.tags_of(user)) < tasks.MAX_TOPICS:
        questions = brief.asked(talks, time.time(), site.briefing.history_days)
        if len(questions) >= 2:
            taken = [*(profile.get('muted') or []), *site.profiles.tags_of(user), *(task['title'] for task in site.database.tasks(user) if task['id'] != daily['id'])]
            found = await brief.interests(site.model(), questions, [], MAX_ADDED_TOPICS + 2, taken)
            known = {tasks.same_topic(topic) for topic in taken}
            fresh = [entry for entry in found if tasks.same_topic(entry['topic']) not in known and len(entry['topic']) <= tasks.TOPIC_CHARS][:MAX_ADDED_TOPICS]
            changes['topics_at'] = time.time()
    site.profiles.save(user, **changes)
    if not fresh or site.profiles.daily_of(user) is None:    # 모델에 묻는 동안 사용자가 데일리 보고를 지웠을 수 있다
        return []
    return _add_topics(site, user, fresh)


def _add_topics(site: Site, user: str, fresh: list[dict[str, str]]) -> list[str]:
    before = site.profiles.tags_of(user)
    kept = tasks.clean_topics([*before, *(item['topic'] for item in fresh)])
    added = [{**entry, 'topic': interests.canonical(entry['topic'])} for entry in fresh if interests.canonical(entry['topic']) in kept[len(before):]]
    # 관심 분야 태그에 더하면 데일리 보고의 주제도 같이 바뀐다. added: 스스로 더한 주제(화면에 표시, 주제를 빼면 함께 빠진다)
    site.profiles.keep_tags(user, [*before, *(entry['topic'] for entry in added)], added=[entry['topic'] for entry in added])
    thread = site.conversations.assistant(user)
    for entry in added:
        looking = {'과제': '과제', '둘 다': '공고·과제'}.get(entry.get('kind', ''), '공고')
        site.conversations.post(user, thread['id'], f'요즘 자주 물어보신 **{entry["topic"]}** {looking}도 데일리 보고에 넣어 두었습니다.', added_topic=entry['topic'])
    log.info('topics added user=%s new=%d', user, len(added))
    return [entry['topic'] for entry in added]


def today_of(site: Site, user: str, now: datetime | None = None) -> dict[str, Any]:
    """오늘 화면에 보일 것: 올라온 결과의 카드(오늘 것이 없으면 최근 7일 안의 마지막 날 것), 하는 중·소식 없음·실패·예정."""
    now = now or datetime.now()
    day, mine, item = now.strftime('%Y-%m-%d'), site.database.tasks(user), site.conversations.assistant(user)
    feedback = {task['id']: {entry['day']: entry['value'] for entry in task.get('feedback') or []} for task in mine}
    by_day: dict[str, list[dict[str, Any]]] = {}
    for index, message in enumerate(item['messages'][:-1]):
        auto = message.get('auto')
        if isinstance(auto, dict) and auto.get('day'):
            by_day.setdefault(auto['day'], []).append({
                'index': index, 'task': auto.get('task'), 'title': auto.get('title') or '맡긴 일', 'day': auto['day'],
                'summary': tasks.headline(item['messages'][index + 1]['content']), 'kept': auto.get('task') in feedback,
                'feedback': feedback.get(auto.get('task'), {}).get(auto['day'], '')})
    floor = (now - timedelta(days=7)).strftime('%Y-%m-%d')
    shown = day if day in by_day else max((known for known in by_day if known >= floor), default=day)
    last = {task['id']: task.get('last') or {} for task in mine}
    upcoming = sorted(({'title': task['title'], 'time': max(task['time'], site.briefing.refresh_time)} for task in mine
                       if not task.get('paused') and (tasks.minutes_late(task, now, site.briefing.refresh_time) or 0) < 0 and last[task['id']].get('day') != day),
                      key=lambda entry: entry['time'])
    return {'today': day, 'day': shown, 'cards': list(reversed(by_day.get(shown, []))),
            'running': [task['title'] for task in mine if (user, task['id']) in site.running],
            'quiet': [task['title'] for task in mine if last[task['id']].get('day') == day and last[task['id']].get('status') == 'quiet'],
            'errors': [{'task': task['id'], 'title': task['title'], 'note': last[task['id']].get('note') or ''} for task in mine
                       if last[task['id']].get('day') == day and last[task['id']].get('status') == 'error' and (user, task['id']) not in site.running],
            'upcoming': upcoming}


def move_old_briefs(site: Site) -> None:
    """예전 아침 브리핑의 주제를 데일리 보고(맡긴 일 하나)로 옮긴다. 계정마다 한 번만(profile 의 moved)."""
    if site.database is None:
        return
    for owner, profile in site.database.profiles().items():
        if profile.get('moved'):
            continue
        moved = tasks.from_interests(profile.get('interests') or [], site.briefing.time, bool(site.emails.get(owner)), bool(profile.get('paused')))
        if moved and not site.database.tasks(owner):
            moved['last_ok'] = site.database.last_done(owner, '9999-12-31')
            site.database.save_task(owner, moved)
            log.info('brief topics moved to a task user=%s', owner)
        site.database.save_profile(owner, {**profile, 'moved': True}, time.time())
