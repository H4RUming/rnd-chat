"""관리자의 계정 화면(/api/accounts): 가입 신청 승인·거절, 계정별 접속과 사용량, 정지·지우기."""
from __future__ import annotations

from datetime import datetime, timedelta
import logging
import time
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .. import geo, mailer
from . import guard, members
from .site import Site, site_of

log = logging.getLogger('rnd-chat')


async def accounts_api(request: Request) -> Response:
    """관리자 화면: 가입 신청 검토(approve·reject), 등록된 계정의 정지(suspend)·해제(resume)·지우기(remove)·재설정 메일(reset),
    계정마다의 최근 접속·사용량. ?name= 을 주면 그 계정의 접속 기록과 날별 사용량."""
    site = site_of(request)
    session = site.guard.api_guard(request, write=request.method != 'GET')
    if isinstance(session, Response):
        return session
    if not site.signup_open or session.user != site.settings.signup.admin:
        return JSONResponse({'error': '없는 주소입니다.'}, status_code=404)
    if request.method == 'GET' and request.query_params.get('name'):
        name = request.query_params['name']
        since = (datetime.now() - timedelta(days=30)).strftime('%Y-%m-%d')
        return JSONResponse({'name': name, 'visits': site.database.visits(name, 100), 'usage': site.database.usage(since, name)})
    told = None
    if request.method == 'POST':
        body, refused = await guard.read_json(request)
        if refused:
            return refused
        if not isinstance(body, dict):
            body = {}
        name, action = str(body.get('name') or ''), str(body.get('action') or '')
        if action == 'reset':
            if not site.users.known(name) or not members.resettable(site, name):
                return JSONResponse({'error': '메일 주소가 없거나 패스키로만 들어오는 계정이라 보낼 수 없습니다.'}, status_code=400)
            told = members.reset_link(site, name, request)
        else:
            account = members.registered(site, name)
            allowed = {('approve', 'pending'), ('reject', 'pending'), ('remove', 'active'), ('remove', 'suspended'), ('suspend', 'active'), ('resume', 'suspended')}
            if account is None or (action, account['status']) not in allowed:
                return JSONResponse({'error': '그 신청이나 계정을 찾지 못했습니다.'}, status_code=404)
            if action == 'approve':
                if not site.users.add(name, account['password_hash']):
                    return JSONResponse({'error': '이미 쓰이고 있는 아이디라 등록할 수 없습니다. 거절한 뒤 다른 아이디로 신청받으세요.'}, status_code=409)
                site.database.activate_account(name, time.time())
                site.emails.setdefault(name, account['email'])
                page, plain = mailer.notice('가입이 승인되었습니다', [('아이디', name)], site.briefing.app_url, '로그인하러 가기')
                told = members.notice_task(site, account['email'], '가입이 승인되었습니다', page, plain)
            elif action == 'suspend':                        # 남긴 것은 두고 로그인만 막는다
                site.database.set_account(name, status='suspended')
                site.users.remove(name)
                site.sessions.drop_user(name)
            elif action == 'resume':
                if not site.users.add(name, account['password_hash']):
                    return JSONResponse({'error': '이미 쓰이고 있는 아이디라 되살릴 수 없습니다.'}, status_code=409)
                site.database.set_account(name, status='active')
                site.emails.setdefault(name, account['email'])      # 정지된 채 서버가 떴으면 주소를 모른다
            elif action == 'reject':
                site.database.delete_account(name)
            else:
                members.remove_account(site, name)
        log.info('account %s name=%r by=%s', action, name, session.user)
    return JSONResponse(admin_listing(site), background=told)


def admin_listing(site: Site) -> dict[str, Any]:
    accounts = site.database.accounts()
    listed = [{key: account[key] for key in ('name', 'email', 'status', 'created', 'decided')} for account in accounts]
    now = datetime.now()
    today, month = now.strftime('%Y-%m-%d'), now.strftime('%Y-%m-01')
    totals: dict[str, dict[str, dict[str, int]]] = {}
    for row in site.database.usage(month):
        for span in ('month', 'today') if row['day'] == today else ('month',):
            kept = totals.setdefault(row['user'], {}).setdefault(span, dict.fromkeys(site.database.USAGE, 0))
            for key in site.database.USAGE:
                kept[key] += row[key]
    last = site.database.last_visits()
    names = [str(entry.get('name')) for entry in site.settings.users] + [account['name'] for account in accounts if account['status'] in ('active', 'suspended')]
    people = []
    for name in dict.fromkeys(names):
        entry = next((account for account in accounts if account['name'] == name), None)
        empty = dict.fromkeys(site.database.USAGE, 0)
        people.append({'name': name, 'email': site.emails.get(name) or (entry or {}).get('email', ''), 'kind': 'config' if name in site.users.configured else 'signup',
                       'status': entry['status'] if entry else 'active', 'created': entry['created'] if entry else 0,
                       'verified': name in site.users.configured or bool(entry and entry['verified']), 'passkeys': len(site.database.passkeys(name)),
                       'passkey_only': name in site.users.passkey_only, 'last': last.get(name),
                       'today': totals.get(name, {}).get('today', empty), 'month': totals.get(name, {}).get('month', empty), 'files': site.store.size(name)})
    return {'pending': [entry for entry in listed if entry['status'] == 'pending'], 'active': [entry for entry in listed if entry['status'] == 'active'],
            'people': people, 'credit': geo.CREDIT, 'credit_url': geo.CREDIT_URL, 'located': site.places.path is not None and site.places.path.is_file()}


ROUTES = [Route('/api/accounts', accounts_api, methods=['GET', 'POST'])]
