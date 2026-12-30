"""내 정보와 검색 조건의 API(/api/profile, /api/conditions). 저장은 profiles.Profiles 가 한다."""
from __future__ import annotations

from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .. import conditions, interests, matching, tasks
from . import guard, profiles
from .site import Site, site_of

# 설문에서 고를 수 있는 값(내 정보 GET 이 함께 준다)
PROFILE_CHOICES = {
    'regions': list(interests.REGIONS), 'cities': {region: list(names) for region, names in matching.CITIES.items()},
    'applicants': list(interests.APPLICANTS), 'certs': list(interests.CERTS), 'no_cert': interests.NO_CERT,
    'leaders': [{'value': key, 'name': name} for key, name in interests.LEADER_NAMES.items()], 'no_leader': interests.NO_LEADER,
    # 상시근로자·매출은 수를 적는다. 구간 목록은 예전에 구간을 골라 둔 계정의 값을 이름으로 보이는 데만 쓴다
    'employees': [{'value': key, 'name': name} for key, name, _ in interests.EMPLOYEE_BANDS],
    'revenue': [{'value': key, 'name': name} for key, name, _ in interests.REVENUE_BANDS],
    'industries': list(interests.INDUSTRIES), 'product_chars': interests.PRODUCT_CHARS, 'max_tags': interests.MAX_TAGS,
    'tag_groups': [{'name': name, 'tags': list(tags)} for name, tags in interests.TAG_GROUPS],
    'taxonomy': [{'name': name, 'words': list(words)} for name, words in interests.TAXONOMY]}      # 자동 완성(같은 말로도 찾는다)


async def conditions_api(request: Request) -> Response:
    """검색 조건을 바꾼다. 받은 값은 고를 수 있는 것만 남기고 계정에 저장한다."""
    site = site_of(request)
    session = site.guard.api_guard(request, write=True)
    if isinstance(session, Response):
        return session
    body, refused = await guard.read_json(request, allow_empty=True)
    if refused:
        return refused
    try:
        chosen = conditions.clean(body, site.profiles.tags_of(session.user))
    except ValueError:
        return JSONResponse({'error': '요청 형식이 잘못되었습니다.'}, status_code=400)
    site.profiles.keep_conditions(session.user, chosen)
    return JSONResponse({'conditions': chosen})


def profile_state(site: Site, user: str) -> dict[str, Any]:
    company = site.profiles.company_of(user)
    return {'company': company, 'tags': site.profiles.tags_of(user), 'age': interests.age_text(company['founded']), 'conditions': site.profiles.conditions_of(user),
            'onboarding': str(site.profiles.raw(user).get('onboarding') or ''), 'receive': site.profiles.receive_of(user),
            'choices': PROFILE_CHOICES}


async def profile_api(request: Request) -> Response:
    """GET: 내 정보(기업 정보, 관심 분야 태그, 셈한 업력, 첫 설문 상태, 받아 보기, 고를 수 있는 값). POST {company?, tags?, receive?, onboarding?}:
    준 것을 검사해 저장한다. company 는 통째로 바꾼다(비운 칸은 모름). tags 를 바꾸면 데일리 보고의 주제와 검색 조건의 분야도 같게 맞춘다.
    receive {time: "HH:MM" | ""(받지 않음), mail} 는 데일리 보고의 시각·멈춤·메일을, onboarding(done | later)은 첫 설문을 다시 띄울지를 정한다."""
    site = site_of(request)
    session = site.guard.api_guard(request, write=request.method != 'GET')
    if isinstance(session, Response):
        return session
    if request.method == 'POST':
        body, refused = await guard.read_json(request, allow_empty=True)
        if refused:
            return refused
        if not isinstance(body, dict):
            return JSONResponse({'error': '요청 형식이 잘못되었습니다.'}, status_code=400)
        try:
            company = interests.clean_company(body['company']) if 'company' in body else None
        except interests.ProfileError as exc:
            return JSONResponse({'error': str(exc), 'field': exc.field}, status_code=400)
        if 'tags' in body and not isinstance(body['tags'], list):
            return JSONResponse({'error': '관심 분야는 목록이어야 합니다.', 'field': 'tags'}, status_code=400)
        if 'onboarding' in body and body['onboarding'] not in interests.ONBOARDING:
            return JSONResponse({'error': '첫 설문 상태가 잘못되었습니다.', 'field': 'onboarding'}, status_code=400)
        try:
            receive = profiles.clean_receive(body.get('receive'))
        except tasks.TaskError as exc:
            return JSONResponse({'error': str(exc), 'field': 'receive'}, status_code=400)
        if company is not None:
            site.profiles.keep_company(session.user, company)
        if 'tags' in body:
            site.profiles.keep_tags(session.user, body['tags'])
        site.profiles.keep_receive(session.user, receive)
        if 'onboarding' in body:
            site.profiles.keep_onboarding(session.user, body['onboarding'])
    return JSONResponse(profile_state(site, session.user))


ROUTES = [Route('/api/conditions', conditions_api, methods=['POST']),
          Route('/api/profile', profile_api, methods=['GET', 'POST'])]
