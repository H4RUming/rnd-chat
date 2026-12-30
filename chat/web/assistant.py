"""에이전트 화면의 API(/api/assistant): 첫 만남, 맡긴 일과 메모 고치기, 보고에 대한 반응, 처음부터 다시, 체크리스트."""
from __future__ import annotations

import asyncio
from datetime import datetime
import logging
import re
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .. import conditions, interests, tasks
from . import guard, jobs, profiles, taskrun
from .members import masked
from .site import Site, site_of

log = logging.getLogger('rnd-chat')


def desk_state(site: Site, user: str) -> dict[str, Any]:
    mine = site.database.tasks(user) if site.desk_on else []
    item = site.conversations.assistant(user) if site.desk_on else None
    return {'available': site.desk_on, 'conversation_id': item['id'] if item else '', 'updated': item['updated'] if item else 0,
            'started': bool(mine or (item and item['messages'])), 'fields': interests.names(),      # fields: 관심 분야 자동 완성
            'questionnaire': site.desk_on and interests.needs_questionnaire(site.profiles.raw(user)),      # 참이면 에이전트 대화 끝에 첫 설문을 띄운다
            'tasks': [tasks.shown(task, (user, task['id']) in site.running) for task in mine], 'max_tasks': site.briefing.max_tasks, 'time': site.briefing.time,
            'notes': [{key: entry.get(key, '') for key in ('id', 'text', 'by', 'at')} for entry in site.profiles.notes_of(user)] if site.desk_on else [], 'max_notes': tasks.MAX_NOTES,
            'today': jobs.today_of(site, user) if site.desk_on else None, 'checklists': site.checklists.summaries(user),
            'mail': site.profiles.mail_ok(user), 'to': masked(site.emails[user]) if site.profiles.mail_ok(user) else '', 'running': any(owner == user for owner, _ in site.running),
            'delivered': max((float((task.get(key) or {}).get('at') or 0) for task in mine for key in ('last', 'last_now')
                              if (task.get(key) or {}).get('status') == 'done'), default=0)}


async def start_agent(site: Site, user: str, body: dict[str, Any]) -> None:
    """첫 설문의 "이대로 찾기": 기업 정보(company, 통째로)·관심 분야(태그)·찾을 지역(검색 조건)·받아 보기(receive)를 저장하고, 데일리 보고를
    만들어(다시 부르면 고쳐) 첫 보고를 바로 시작한다. company 를 받으면 첫 설문을 끝낸 것으로 둔다(onboarding = done).
    관심 분야는 tags 로 받는다(예전 화면의 fields·extra 도, 예전 첫 만남의 applicant 도 받는다). 고른 것은 검색 조건·내 정보로 모델에 가므로
    메모로 따로 적지 않고, 예전 첫 만남이 적어 둔 메모 줄은 지운다(내 정보를 고친 뒤 메모와 어긋나지 않게)."""
    company = interests.clean_company(body['company']) if isinstance(body.get('company'), dict) else None      # 틀린 값은 ProfileError(저장 전에)
    receive = profiles.clean_receive(body.get('receive'))
    if isinstance(body.get('tags'), list):
        topics = interests.clean_tags(body['tags'])
    else:
        fields = [field for field in body.get('fields') or [] if isinstance(field, str)] if isinstance(body.get('fields'), list) else []
        topics = interests.clean_tags([*fields, *interests.clean_tags(str(body.get('extra') or '')[:300])])
    # 지역은 여러 시도(regions)를 고를 수 있다. 예전 화면이 보내는 한 지역(region)도 받는다
    chosen = conditions.clean({**site.profiles.conditions_of(user), 'region': body.get('regions') if 'regions' in body else body.get('region'),
                               'nationwide': body.get('nationwide') is not False}, topics)
    places = '·'.join(chosen['region'])
    site.profiles.keep_conditions(user, chosen)
    if company is not None:
        site.profiles.keep_company(user, company)
        site.profiles.keep_onboarding(user, 'done')
    elif 'applicant' in body:                                # 예전 첫 만남: 기업 형태만(비우면 모름)
        site.profiles.keep_company(user, {**site.profiles.company_of(user), 'applicant': body['applicant'] if body['applicant'] in interests.APPLICANTS else ''})
    profile, notes = site.profiles.read(user), site.profiles.notes_of(user)
    if profile.get('start_note'):
        site.profiles.save(user, notes=[entry for entry in notes if entry['id'] != profile['start_note']], start_note='')
    topics = site.profiles.keep_tags(user, topics)
    daily = site.profiles.daily_of(user)
    task = tasks.clean({'title': tasks.DAILY_TITLE, 'what': tasks.daily_what(topics, places), 'topics': topics,
                        'kind': tasks.DAILY, 'mail': site.profiles.mail_ok(user), 'paused': False, **({} if daily else {'time': site.briefing.time}),
                        **site.profiles.receive_changes(user, receive)}, daily, site.briefing.time)
    site.database.save_task(user, task)
    log.info('agent started user=%s topics=%d again=%s', user, len(topics), daily is not None)
    if (user, task['id']) not in site.running:
        # 첫 보고는 그날의 데일리 보고로 친다(지금 해 보기가 아니다): 그날 정한 시각이 이미 지났으면 같은 날 또 보내지 않고,
        # 아직 오지 않았으면 그 시각의 보고도 그대로 한다
        first = datetime.now().strftime('%H:%M') >= task['time']
        jobs.start_job(site, taskrun.run_task(site, user, task['id'], datetime.now().strftime('%Y-%m-%d'), force=not first))
        await asyncio.sleep(0)                               # 하기 시작한 것이 돌려주는 목록에 보이게


def reset_account(site: Site, user: str) -> None:
    """처음부터 다시: 그 계정의 대화(에이전트·보통)·파일·맡긴 일·메모·검색 조건·체크리스트를 모두 지운다.
    계정, 로그인, 패스키, 메일 받기 설정(mail_off)은 남는다. 에이전트 대화는 다음에 열 때 빈 것으로 새로 생긴다."""
    mail_off = bool(site.profiles.read(user).get('mail_off'))
    site.conversations.purge(user)
    site.store.purge(user)
    site.checklists.forget(user)
    site.database.reset(user, {'moved': True, **({'mail_off': True} if mail_off else {})})
    log.info('agent reset user=%s', user)


async def assistant_api(request: Request) -> Response:
    """GET: 에이전트 대화의 id, 맡긴 일, 메모, 오늘 화면에 보일 것. POST {id, action, …}: 화면에서 하나를 다룬다 —
    일: run | pause | resume | delete | mail_on | mail_off | up | down(day 와 함께, 그날 결과에 대한 반응)
    메모: note_save(text, id 가 있으면 고치기) | note_delete
    첫 설문: start(company, tags, regions, nationwide, receive — 예전 화면의 fields, extra, applicant 도)      데일리 보고의 주제: topic_remove(topic)
    지우기: message_delete(index) | clear(에이전트 대화의 글 모두) | reset(처음부터 다시)"""
    site = site_of(request)
    session = site.guard.api_guard(request, write=request.method != 'GET')
    if isinstance(session, Response):
        return session
    user = session.user
    if request.method == 'POST':
        if not site.desk_on:
            return JSONResponse({'error': '에이전트를 쓸 수 없게 설정되어 있습니다.'}, status_code=403)
        body, refused = await guard.read_json(request, allow_empty=True)
        if refused:
            return refused
        if not isinstance(body, dict):
            body = {}
        task_id, action = str(body.get('id') or ''), str(body.get('action') or '')
        if action == 'start':
            try:
                await start_agent(site, user, body)
            except tasks.TaskError as exc:
                return JSONResponse({'error': str(exc)}, status_code=400)
            except interests.ProfileError as exc:
                return JSONResponse({'error': str(exc), 'field': exc.field}, status_code=400)
            return JSONResponse(desk_state(site, user))
        if action == 'message_delete':
            if not site.conversations.remove_message(user, site.conversations.assistant(user)['id'], body.get('index')):
                return JSONResponse({'error': '그 메시지를 찾지 못했습니다.'}, status_code=404)
            return JSONResponse(desk_state(site, user))
        if action == 'clear':                                # 에이전트 대화의 글만 지운다(맡긴 일·메모·체크리스트는 남는다)
            site.conversations.clear(user, site.conversations.assistant(user)['id'])
            return JSONResponse(desk_state(site, user))
        if action == 'reset':
            if site.runs.running(user):              # 어느 대화든(다른 창·탭 포함) 답하는 중이면 지우지 않는다
                return JSONResponse({'error': '답하는 중에는 지울 수 없습니다. 답이 끝난 뒤 다시 해 주세요.'}, status_code=409)
            reset_account(site, user)
            return JSONResponse(desk_state(site, user))
        if action == 'topic_remove':                         # 데일리 보고에서 주제를 뺀다(관심 분야 태그에서도 빠지고, 에이전트가 다시 더하지 않는다)
            daily, topic, before = site.profiles.daily_of(user), ' '.join(str(body.get('topic') or '').split()), site.profiles.tags_of(user)
            kept = [entry for entry in before if tasks.same_topic(entry) != tasks.same_topic(topic)]
            if daily is None or not topic or len(kept) == len(before):
                return JSONResponse({'error': '그 주제를 찾지 못했습니다.'}, status_code=404)
            site.profiles.keep_tags(user, kept)
            muted = [entry for entry in site.profiles.read(user).get('muted') or [] if tasks.same_topic(entry) != tasks.same_topic(topic)]
            site.profiles.save(user, muted=[*muted, topic][-30:])
            return JSONResponse(desk_state(site, user))
        if action in ('note_save', 'note_delete'):           # 메모를 화면에서 고친다
            notes = site.profiles.notes_of(user)
            try:
                if action == 'note_delete':
                    if not any(entry['id'] == task_id for entry in notes):
                        raise tasks.TaskError('그 메모를 찾지 못했습니다')
                    notes = [entry for entry in notes if entry['id'] != task_id]
                else:
                    notes, _ = tasks.put_note(notes, body.get('text'), task_id, by='user')
            except tasks.TaskError as exc:
                return JSONResponse({'error': str(exc).replace('note_id 의 ', '')}, status_code=400)
            site.profiles.save(user, notes=notes)
            return JSONResponse(desk_state(site, user))
        task = next((entry for entry in site.database.tasks(user) if entry['id'] == task_id), None)
        if task is None or action not in ('run', 'pause', 'resume', 'delete', 'mail_on', 'mail_off', 'up', 'down'):
            return JSONResponse({'error': '그 일을 찾지 못했습니다.'}, status_code=404)
        if action == 'run':
            if (user, task_id) in site.running:
                return JSONResponse({'error': '지금 하고 있습니다.'}, status_code=409)
            jobs.start_job(site, taskrun.run_task(site, user, task_id, datetime.now().strftime('%Y-%m-%d'), force=True))
            await asyncio.sleep(0)                           # 하기 시작한 것이 아래 목록에 보이게
        elif action == 'delete':
            site.database.delete_task(user, task_id)
        elif action in ('up', 'down'):                       # 그날 결과에 대한 반응(다음에 할 때 반영한다)
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', str(body.get('day') or '')):
                return JSONResponse({'error': '어느 날의 결과인지 알 수 없습니다.'}, status_code=400)
            site.database.save_task(user, tasks.react(task, body['day'], action))
        elif action == 'mail_on' and not site.profiles.mail_ok(user):
            return JSONResponse({'error': '이 계정은 메일을 받을 수 없습니다(메일 주소가 없거나 메일 받기를 꺼 둠).'}, status_code=400)
        else:
            change = {'pause': {'paused': True}, 'resume': {'paused': False}, 'mail_on': {'mail': True}, 'mail_off': {'mail': False}}[action]
            site.database.save_task(user, {**task, **change})
    return JSONResponse(desk_state(site, user))


async def checklists_api(request: Request) -> Response:
    """GET /api/checklists: 그 계정의 체크리스트 전부. GET /api/checklists/{id}: 하나.
    POST /api/checklists/{id} {action: 'toggle', item, done} → 고친 체크리스트 | {action: 'delete'} → {ok: true}"""
    site = site_of(request)
    session = site.guard.api_guard(request, write=request.method != 'GET')
    if isinstance(session, Response):
        return session
    checklist_id = request.path_params.get('checklist_id')
    if checklist_id is None:
        return JSONResponse({'checklists': site.checklists.list(session.user)})
    found = site.checklists.get(session.user, checklist_id)      # 남의 체크리스트는 id 를 알아도 찾아지지 않는다
    if found is None:
        return JSONResponse({'error': '없는 체크리스트입니다.'}, status_code=404)
    if request.method == 'GET':
        return JSONResponse(found)
    body, refused = await guard.read_json(request, allow_empty=True)
    if refused:
        return refused
    if not isinstance(body, dict):
        return JSONResponse({'error': '요청 형식이 잘못되었습니다.'}, status_code=400)
    action = body.get('action')
    if action == 'delete':
        site.checklists.delete(session.user, checklist_id)
        return JSONResponse({'ok': True})
    if action == 'toggle' and isinstance(body.get('done'), bool):
        changed = site.checklists.toggle(session.user, checklist_id, body.get('item'), body['done'])
        return JSONResponse(changed) if changed else JSONResponse({'error': '없는 항목입니다.'}, status_code=404)
    return JSONResponse({'error': '요청 형식이 잘못되었습니다.'}, status_code=400)


ROUTES = [Route('/api/assistant', assistant_api, methods=['GET', 'POST']),
          Route('/api/checklists', checklists_api),
          Route('/api/checklists/{checklist_id}', checklists_api, methods=['GET', 'POST'])]
