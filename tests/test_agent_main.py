"""에이전트가 메인: 첫 만남(start)과 데일리 보고, 한 번만 하는 일, 지금 하기(run_task_now), 메일 도구(send_mail),
스스로 더하는 주제(added_topic), 지우기(메시지 하나·대화 비우기·처음부터 다시·보통 대화 모두)."""
import asyncio
import io
import json
import shutil
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

import openpyxl
from starlette.testclient import TestClient

from chat import agent, auth, brief, cards, interests, mailer, storage, tasks, web
from chat.settings import Agent, Briefing, Llm, Mail, Settings, Web

ORIGIN = {'origin': 'http://localhost'}
API = {**ORIGIN, 'x-requested-with': 'rnd-chat'}
PASSWORD = 'correct horse battery'
HASH = auth.hash_password(PASSWORD)
FUTURE = '2027-01-05'            # 실제 오늘보다 뒤의 날(한 번만 하는 일은 지난 날로 맡을 수 없다)


class AgentMainTests(unittest.TestCase):
    def setUp(self):
        self.calls, self.make, self.answer, self.found, self.sent, self.topics, self.asked, self.attached = [], [], None, None, [], [], [], []
        self.data = tempfile.mkdtemp(prefix='rndchat-test-')
        self.addCleanup(shutil.rmtree, self.data, True)

        async def runner(messages, listener, local=None):
            self.calls.append((messages, local))
            if self.found and local:                                       # 자료 서버가 공고를 돌려준 것처럼
                local.observe('search_notices', {}, json.dumps(self.found, ensure_ascii=False), False)
            while self.make and local:                                     # 모델이 도구를 부른 것처럼(한 번씩만)
                name, arguments = self.make.pop(0)
                self.result = await local.call(name, arguments)
                await listener({'type': 'tool_call', 'name': name, 'arguments': arguments})
                await listener({'type': 'tool_result', 'name': name, 'is_error': self.result.is_error, 'summary': self.result.summary})
            answer = self.answer or f'답 {len(self.calls)}'
            return agent.Outcome(answer, messages, 1)
        self.runner = runner

        async def interests(llm, questions, previous, limit, muted=()):
            self.asked.append((questions, list(muted)))
            return self.topics
        for module, name, fake in ((brief, 'interests', interests),
                                   (mailer, "send", lambda mail, to, subject, page, plain, **more: (self.sent.append((to, subject, page, plain)), self.attached.append(more.get("attachments") or [])))):
            self.addCleanup(setattr, module, name, getattr(module, name))
            setattr(module, name, fake)
        self.users = auth.Users([{'name': 'kim', 'password_hash': HASH}, {'name': 'lee', 'password': 'plain-password'}])
        self.app = self.make_app()

    def make_app(self, mail=True, **briefing):
        settings = Settings(llm=Llm('http://llm.test/v1', 'hai'), agent=Agent(), servers=(), web=Web(max_question_chars=500), data_dir=self.data,
                            briefing=Briefing(enabled=True, app_url='https://rnd.test', **briefing),
                            mail=Mail(username='bot@gmail.com', password='app-password') if mail else Mail(),
                            users=({'name': 'kim', 'email': 'kim@example.org'}, {'name': 'lee'}))
        self.app = web.create_app(settings, self.users, runner=self.runner)
        return self.app

    def client(self, user='kim', password=PASSWORD):
        """앱이 뒤에서 하는 일(첫 보고, 지금 하기)이 응답 뒤에도 이어지게, 이벤트 루프를 붙잡아 두는 클라이언트."""
        client = TestClient(self.app, base_url='http://localhost', follow_redirects=False)
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        self.assertEqual(client.post('/login', data={'username': user, 'password': password}, headers=ORIGIN).status_code, 303)
        return client

    def state(self, client):
        return client.get('/api/assistant').json()

    def post(self, client, **body):
        return client.post('/api/assistant', json=body, headers=API)

    def settle(self, client):
        """뒤에서 하는 일이 끝나기를 기다린다."""
        for _ in range(200):
            if not self.state(client)['running']:
                return
            time.sleep(0.02)
        self.fail('뒤에서 하는 일이 끝나지 않았습니다')

    def ask(self, client, message, conversation_id=None):
        response = client.post('/api/chat', json={'message': message, 'conversation_id': conversation_id}, headers=API)
        events = [json.loads(line[6:]) for line in response.text.split('\n') if line.startswith('data: ')]
        return response, events

    def thread(self, client, conversation_id=None):
        return client.get('/api/conversations/' + (conversation_id or self.state(client)['conversation_id'])).json()['messages']

    def tick(self, moment):
        return asyncio.run(web.jobs.task_tick(self.app.state.site, datetime.fromisoformat(moment)))

    def database(self):
        database = storage.Database(Path(self.data) / 'chat.sqlite3')
        self.addCleanup(database.close)
        return database

    # ── 첫 만남과 데일리 보고 ──
    def test_first_meeting_creates_the_daily_report_and_its_first_result_is_mailed(self):
        kim = self.client()
        first = self.state(kim)
        self.assertEqual((first['started'], first['fields'], first['tasks'], first['checklists']), (False, interests.names(), [], []))
        self.answer = '새 공고 1건[1]\n\n**새 공고**\n\n| 공고 | 마감 |\n|---|---|\n| 강원 AI 바우처 | 12-05 |'
        self.found = {'total': 1, 'items': [{'title': '강원 AI 바우처', 'url': 'https://www.bizinfo.go.kr/a?id=1'}]}
        # 관심 분야는 태그로 온다(정해 둔 분야는 그 이름으로, 목록에 없는 것도 그대로). 기업 형태는 내 정보로 간다
        started = self.post(kim, action='start', region='강원', nationwide=True, tags=['ai', '디지털 헬스', '드론 실증', '수소', '드론 실증'],
                            applicant='개인사업자').json()
        daily = started['tasks'][0]
        self.assertEqual((daily['kind'], daily['title'], daily['date'], daily['topics'], daily['notify'], daily['mail'], daily['when']),
                         ('daily', '데일리 보고', '', ['인공지능', '디지털헬스', '드론 실증', '수소'], 'always', True, '매일 10:00'))
        self.assertTrue(started['started'] and started['running'])
        self.assertEqual((started['time'], daily['added']), ('10:00', []))
        self.assertTrue(daily['running'] and abs(daily['started'] - time.time()) < 60, daily)       # 하는 중인 일은 시작한 때를 함께 준다
        self.assertEqual(started['notes'], [])                                           # 고른 것은 내 정보·검색 조건으로 가므로 메모로 따로 적지 않는다
        me = kim.get('/api/me').json()
        self.assertEqual((me['conditions'], me['tags']), ({'region': ['강원'], 'nationwide': True, 'fields': [], 'status': ['open', 'soon'], 'period': {'kind': 'all', 'from': '', 'to': ''}},
                                                          ['인공지능', '디지털헬스', '드론 실증', '수소']))
        self.assertEqual(kim.get('/api/profile').json()['company']['applicant'], '개인사업자')
        self.settle(kim)
        self.assertEqual([(task['running'], task['started']) for task in self.state(kim)['tasks']], [(False, None)])
        order = self.calls[-1][0][-1]['content']
        self.assertTrue(order.startswith('[맡긴 일 실행]') and '데일리 보고' in order and '챙겨 보는 분야·주제: 인공지능, 디지털헬스, 드론 실증, 수소' in order, order)
        self.assertIn('검색 조건: 강원 · 전국 포함\n', order)                             # 데일리 보고는 기간·분야를 따로 정한다(지역만)
        self.assertIn('기업 형태: 개인사업자', self.calls[-1][1].system_note)             # 내 정보도 함께 간다
        self.assertNotIn('- 기간:', self.calls[-1][1].system_note)
        self.assertIn('"강원,전국"', self.calls[-1][1].system_note)                    # 검색 조건을 공고 검색에 쓰는 법도 함께 간다
        messages = self.thread(kim)
        self.assertEqual((messages[-2]['auto']['title'], messages[-1]['mailed'], messages[-1]['content']), ('데일리 보고', True, self.answer))
        self.assertEqual(len(self.sent), 1)
        to, subject, page, _ = self.sent[0]
        today = datetime.now()
        self.assertEqual((to, subject), ('kim@example.org', f'데일리 보고 · {today.month}월 {today.day}일 — 새 공고 1건'))
        self.assertIn('https://www.bizinfo.go.kr/a?id=1', page)
        # 다시 부르면 둘째 것을 만들지 않고 고친다. 예전 화면의 fields·extra 도 받는다
        again = self.post(kim, action='start', region='', fields=['AI·SW'], extra='바이오, 수소', applicant='').json()
        self.settle(kim)
        self.assertEqual(([task['topics'] for task in again['tasks']], again['notes'], again['tasks'][0]['id']), ([['인공지능', '바이오', '수소']], [], daily['id']))
        self.assertEqual(kim.get('/api/profile').json()['company']['applicant'], '')
        # 지금 화면은 여러 시도를 목록(regions)으로 보낸다. 전국 공고를 빼면 고른 지역 공고만 찾는다
        many = self.post(kim, action='start', regions=['충북', '강원', '없는 곳'], nationwide=False, tags=['드론']).json()
        self.settle(kim)
        self.assertEqual((many['notes'], many['tasks'][0]['what'].endswith('관심: 드론 · 강원·충북.')), ([], True))
        self.assertEqual(kim.get('/api/me').json()['conditions'], {'region': ['강원', '충북'], 'nationwide': False, 'fields': [], 'status': ['open', 'soon'], 'period': {'kind': 'all', 'from': '', 'to': ''}})
        self.assertIn('검색 조건: 강원·충북\n', self.calls[-1][0][-1]['content'])
        self.assertIn('"강원,충북"을 넣습니다', self.calls[-1][1].system_note)

    def test_daily_selection_is_assembled_into_tables_before_mailing(self):
        # 12-09: 에이전트는 고르기만 하고("- [n]"), 코드가 공고마다 칸을 써서 표로 조립한다(rows). 자료 서버가 없으면 칸은 "공고문 확인"
        kim = self.client()
        notice = 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId=PBLN_00000000000000{}'
        self.found = {'total': 2, 'items': [{'title': f'공고{n}', 'url': notice.format(n), 'region': '강원',
                                             'application_start': '2026-01-01', 'application_end': '2099-12-31'} for n in (1, 2)]}
        self.answer = '**이번 주 마감**\n없음\n\n**새 공고**\n없음\n\n**지금 신청할 수 있는 공고**\n- [1]\n- [2]\n\n**접수 예정**\n없음\n\n**챙길 일**\n- 메모'
        self.post(kim, action='start', region='강원', tags=['ai'])
        self.settle(kim)
        to, subject, page, plain = self.sent[-1]
        self.assertIn('공고1', page)
        self.assertIn('공고2', page)
        self.assertNotIn('- [1]', plain)
        self.assertNotIn('메모', page)                                          # 맡아 둔 다른 일이 없으면 챙길 일은 싣지 않는다

    def test_daily_report_gets_recent_talk_and_a_full_list_page_and_attachment(self):
        kim = self.client()
        notice = 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId=PBLN_00000000000000{}'
        self.found = {'total': 3, 'items': [{'title': f'공고{n}', 'url': notice.format(n), 'region': '강원',
                                             'application_start': '2026-01-01', 'application_end': '2099-12-31'} for n in (1, 2, 3)]}
        self.answer = '공고1이 있습니다[1]'
        self.ask(kim, '의료영상 AI 실증 사업 있어?')                         # 보통 대화: 물은 것과 답에 실린 공고가 데일리 보고로 간다
        self.answer = ('지금 신청 가능 3건\n\n**지금 신청할 수 있는 공고**\n\n| 공고명 | 지역 | 신청 마감 |\n|---|---|---|\n'
                       '| 공고1 [1] | 강원 | 2099-12-31 |\n그 밖에 2건: [2] [3]')
        self.post(kim, action='start', region='강원', tags=['ai'])
        self.settle(kim)
        order = self.calls[-1][0][-1]['content']
        self.assertIn('의료영상 AI 실증 사업 있어?', order)
        self.assertIn('- [1] 공고1 · 마감 2099-12-31', order)
        day = datetime.now().strftime('%Y-%m-%d')
        to, subject, page, plain = self.sent[-1]
        self.assertIn(f'https://rnd.test/daily/{day}', page)
        self.assertNotIn('공고2', page)                                        # 메일에는 건수만
        self.assertIn('그 밖에 2건', page)
        [(name, data)] = self.attached[-1]
        self.assertEqual(name, f'데일리 보고 전체 목록 {day}.xlsx')
        rows = list(openpyxl.load_workbook(io.BytesIO(data)).active.iter_rows(values_only=True))
        self.assertEqual([row[1] for row in rows[1:]], ['공고1', '공고2', '공고3'])
        full = kim.get(f'/daily/{day}')
        policy = full.headers['content-security-policy']                     # 메일과 같은 HTML(꾸밈이 style= 로 들어 있다): 이 화면만 꾸밈을 받고 스크립트는 막는다
        self.assertEqual(("style-src 'unsafe-inline'" in policy, 'script-src' in policy, "default-src 'none'" in policy), (True, False, True))
        self.assertIn("style-src 'self'", kim.get('/').headers['content-security-policy'])
        self.assertEqual(full.status_code, 200)
        self.assertTrue(all(f'공고{n}' in full.text for n in (1, 2, 3)) and '엑셀로 받기' in full.text)
        self.assertEqual(kim.get(f'/daily/{day}?format=xlsx').content[:2], b'PK')
        self.assertEqual(kim.get('/daily/2000-01-01').status_code, 404)
        guest = TestClient(self.app, base_url='http://localhost', follow_redirects=False)
        self.assertEqual(guest.get(f'/daily/{day}').headers['location'], f'/login?next=daily-{day}')
        signed = guest.post('/login', data={'username': 'kim', 'password': PASSWORD, 'next': f'daily-{day}'}, headers=ORIGIN)
        self.assertEqual(signed.headers['location'], f'/daily/{day}')
        other = TestClient(self.app, base_url='http://localhost', follow_redirects=False)
        self.assertEqual(other.post('/login', data={'username': 'kim', 'password': PASSWORD, 'next': 'https://evil'}, headers=ORIGIN).headers['location'], '/')
        thread = self.thread(kim)                                              # 대화에서 내보내는 엑셀도 전체 목록
        exported = kim.get(f"/api/conversations/{self.state(kim)['conversation_id']}/export?format=xlsx&index={len(thread) - 1}")
        cells = [row[0] for row in openpyxl.load_workbook(io.BytesIO(exported.content)).active.iter_rows(values_only=True)]
        self.assertEqual(len(cells), 4)

    def test_the_daily_report_is_sent_every_day_even_when_nothing_is_new(self):
        kim = self.client()
        self.post(kim, action='start', fields=['드론'])
        self.settle(kim)
        database = self.database()
        # 다른 맡긴 일과 준비 중인 체크리스트도 보고에 넣으라고 한다
        database.save_task('kim', tasks.clean({'title': '양자 과제', 'what': '양자컴퓨팅 과제', 'notify': 'new'}))
        book = cards.Checklists(database._connection)
        book.save('kim', cards.clean_checklist({'title': '강원 드론 실증 사업', 'due': '2026-12-12', 'items': [{'text': '사업계획서'}, {'text': '재무제표', 'done': True}]},
                                               None, lambda file_id: False))
        self.answer = '새 소식 없음'
        sent = len(self.sent)
        # 날짜는 오늘과 겹치지 않게 둔다(첫 만남의 첫 보고가 그날 몫이 되어, 오늘 날짜로 돌리면 정해진 보고를 다시 하지 않는다)
        made = self.tick('2027-01-11T10:01')
        self.assertIn(('kim', '데일리 보고'), made)
        order = next(messages[-1]['content'] for messages, _ in reversed(self.calls) if '데일리 보고를 쓸 차례' in messages[-1]['content'])
        self.assertTrue('양자 과제 · 매일 10:00' in order and '강원 드론 실증 사업 · 마감 2026-12-12 · 1/2 준비함' in order and '"새 소식 없음"으로 끝내지 말고' in order, order)
        self.assertEqual(self.sent[sent][1], '데일리 보고 · 1월 11일 — 새 소식 없음')         # 알릴 것이 없어도 메일은 간다
        self.assertEqual(self.thread(kim)[-1]['content'], '새 소식 없음')
        # 메일 받기를 끄면 대화에만 올린다
        kim.post('/api/account', json={'action': 'mail', 'on': False}, headers=API)
        self.tick('2027-01-12T10:01')
        self.assertEqual((len(self.sent), self.thread(kim)[-1].get('mailed')), (sent + 1, None))

    def test_the_first_report_from_start_counts_as_that_days_report_once_its_time_has_passed(self):
        today = datetime.now().strftime('%Y-%m-%d')
        self.make_app(time='00:00')                                                      # 정한 시각이 이미 지났다: 그날의 데일리 보고로 친다
        kim = self.client()
        self.post(kim, action='start', fields=['드론'])
        self.settle(kim)
        daily = self.state(kim)['tasks'][0]
        self.assertEqual((daily['last']['day'], daily['last']['status'], daily['now']), (today, 'done', None))
        self.assertEqual((self.tick(f'{today}T23:59'), len(self.sent)), ([], 1))           # 같은 날 또 보내지 않는다
        self.make_app(time='23:59')                                                      # 아직 오지 않았다: 첫 보고는 따로 치고, 그 시각의 보고도 한다
        lee = self.client('lee', 'plain-password')
        self.post(lee, action='start', fields=['드론'])
        self.settle(lee)
        daily = self.state(lee)['tasks'][0]
        self.assertEqual((daily['last'], daily['now']['day']), (None, today))
        self.assertIn(('lee', '데일리 보고'), self.tick(f'{today}T23:59'))

    # ── 진행 상황 ──
    def test_the_chat_stream_reports_stages_and_step_times(self):
        async def runner(messages, listener, local=None):
            await listener({'type': 'delta', 'text': '찾아볼게요'})                       # 도구를 부르기 전에 한 말(곧 지운다)
            await listener({'type': 'reset'})
            for name in ('search_notices', 'get_notice'):                                 # 한 차례에 부른 도구 둘: 사이에 쉬지 않는다
                await listener({'type': 'tool_call', 'name': name, 'arguments': {'query': '드론'}})
                await listener({'type': 'tool_result', 'name': name, 'is_error': False, 'chars': 10, 'images': 0, 'summary': {'total': 3}})
            await asyncio.sleep(0.05)                                                      # 모델을 다시 부르는 동안
            await listener({'type': 'tool_call', 'name': 'review_all', 'arguments': {'tool': 'search_notices'}})
            await asyncio.sleep(0.05)
            await listener({'type': 'tool_result', 'name': 'review_all', 'is_error': False, 'chars': 10, 'images': 0, 'summary': {}})
            await asyncio.sleep(0)
            for piece in ('드론 ', '공고입니다'):
                await listener({'type': 'delta', 'text': piece})
            await listener({'type': 'answer', 'text': '드론 공고입니다', 'stopped': ''})
            return agent.Outcome('드론 공고입니다', messages, 3)
        self.runner = runner
        self.make_app()
        kim = self.client()
        _, events = self.ask(kim, '드론 공고')
        flow = [':'.join([event['type'], *([event['stage']] if event['type'] == 'stage' else [event['name']] if 'name' in event else [])]) for event in events]
        self.assertEqual(flow, ['conversation', 'stage:writing', 'delta', 'reset', 'tool_call:search_notices', 'tool_result:search_notices', 'tool_call:get_notice',
                                'tool_result:get_notice', 'stage:thinking', 'tool_call:review_all', 'stage:checking', 'tool_result:review_all', 'stage:thinking',
                                'stage:writing', 'delta', 'delta', 'answer', 'done'])
        stamped = [event for event in events if event['type'] in ('tool_call', 'tool_result')]
        self.assertTrue(all(abs(event['at'] - time.time()) < 60 for event in stamped))
        self.assertGreaterEqual(stamped[-1]['at'] - stamped[-2]['at'], 0.04)
        steps = self.thread(kim, events[-1]['conversation_id'])[-1]['steps']
        self.assertEqual([(step['name'], step['is_error'], step['summary']) for step in steps],
                         [('search_notices', False, {'total': 3}), ('get_notice', False, {'total': 3}), ('review_all', False, {})])
        self.assertTrue(steps[-1]['seconds'] >= 0.04 and all(isinstance(step['seconds'], float) for step in steps), steps)

    def test_a_result_without_its_call_does_not_overwrite_the_previous_step(self):
        log = web.answers.StepLog()
        log.on({'type': 'tool_call', 'name': 'a', 'arguments': {}})
        log.on({'type': 'tool_result', 'name': 'a', 'is_error': False, 'summary': {'n': 1}})
        log.on({'type': 'tool_result', 'name': 'b', 'is_error': True, 'summary': {'error': '인자'}})       # 인자를 읽지 못한 호출
        self.assertEqual([(step['name'], step['is_error'], step['summary']) for step in log.steps], [('a', False, {'n': 1})])

    # ── 한 번만 하는 일 ──
    def test_a_one_off_task_runs_on_its_day_then_leaves_the_list(self):
        kim = self.client()
        desk = self.state(kim)['conversation_id']
        self.make = [('save_task', {'title': '드론 실증 마감 알림', 'what': '강원 드론 실증 공고 마감(1월 8일)을 알린다', 'date': FUTURE, 'days': ['mon'], 'time': '9:00'})]
        self.ask(kim, '그 공고 마감 사흘 전에 알려줘', desk)
        self.assertIn('date 를 주어', self.calls[-1][1].system_note)
        task = self.state(kim)['tasks'][0]
        self.assertEqual((task['date'], task['days'], task['when'], task['notify'], task['kind'], task['topics']), (FUTURE, [], '1월 5일 09:00 한 번', 'always', '', []))
        self.make = [('save_task', {'what': 'x', 'date': '2020-01-01'}), ('save_task', {'what': 'x', 'date': '내일'})]
        self.ask(kim, '지난 날로', desk)
        self.assertTrue(self.result.is_error and 'YYYY-MM-DD' in self.result.text)
        self.assertEqual(len(self.state(kim)['tasks']), 1)
        self.assertEqual((self.tick('2027-01-04T09:30'), self.tick('2027-01-05T08:59')), ([], []))
        self.answer = '강원 드론 실증 공고가 1월 8일에 마감됩니다.'
        self.assertEqual(self.tick('2027-01-05T09:01'), [('kim', '드론 실증 마감 알림')])
        self.assertIn('오늘 한 번 해 달라고 맡긴 일', self.calls[-1][0][-1]['content'])
        self.assertEqual((self.state(kim)['tasks'], self.thread(kim)[-1]['content']), ([], self.answer))      # 목록에서 빠지고 결과는 남는다
        # 하지 못하고 그날이 지난 일은 목록에서 뺀다
        self.database().save_task('kim', tasks.clean({'what': '지난 알림', 'date': '2027-01-06', 'paused': True}))
        self.assertEqual(len(self.state(kim)['tasks']), 1)
        self.tick('2027-01-07T09:00')
        self.assertEqual(self.state(kim)['tasks'], [])

    # ── 지금 하기 ──
    def test_run_task_now_starts_the_task_and_mails_the_result(self):
        kim = self.client()
        desk = self.state(kim)['conversation_id']
        database = self.database()
        database.save_task('kim', tasks.clean({'title': '양자 과제', 'what': '양자컴퓨팅 과제', 'mail': False}))
        task_id = database.tasks('kim')[0]['id']
        self.make = [('run_task_now', {'task_id': task_id})]
        self.answer = '양자 과제 정리'
        self.ask(kim, '양자 과제 어떻게 오는지 메일로 보내줘', desk)
        self.assertEqual(json.loads(self.result.text)['started'], '양자 과제')
        self.settle(kim)
        self.assertEqual([(to, subject) for to, subject, *_ in self.sent][-1][0], 'kim@example.org')         # 그 일의 메일 설정이 꺼져 있어도 보낸다
        messages = self.thread(kim)
        self.assertTrue(any(message.get('auto', {}).get('task') == task_id for message in messages))
        self.assertTrue(asyncio.run(self.calls[0][1].call('run_task_now', {'task_id': 'nope'})).is_error)
        names = [spec['function']['name'] for spec in self.calls[0][1].specs()]
        self.assertTrue({'run_task_now', 'send_mail', 'save_task'} <= set(names))
        # 지금 하기는 정해진 실행과 따로다: 그날 정한 시각의 실행은 그대로 하고, 기록도 따로 남는다
        shown = next(task for task in self.state(kim)['tasks'] if task['id'] == task_id)
        self.assertEqual((shown['now']['status'], shown['last']), ('done', None))
        stored = database.tasks('kim')[0]
        self.assertNotIn('last_ok', stored)
        today = datetime.now().strftime('%Y-%m-%d')
        self.assertIn(('kim', '양자 과제'), self.tick(f'{today}T23:59'))
        self.assertEqual(database.tasks('kim')[0]['last']['day'], today)
        # 한 번만 하는 일을 미리 해 봐도 정한 날의 알림은 남는다
        database.save_task('kim', tasks.clean({'title': '마감 알림', 'what': '마감 알림', 'date': FUTURE}))
        once = next(task['id'] for task in database.tasks('kim') if task.get('date'))
        kim.post('/api/assistant', json={'id': once, 'action': 'run'}, headers=API)
        self.settle(kim)
        self.assertTrue(any(task['id'] == once for task in self.state(kim)['tasks']))

    # ── 메일 도구 ──
    def test_send_mail_goes_to_the_own_address_in_any_conversation_with_limits(self):
        kim = self.client()
        self.found = {'total': 1, 'items': [{'title': '수소 실증', 'url': 'https://www.bizinfo.go.kr/a?id=9'}]}
        self.make = [('send_mail', {'subject': '수소 공고 정리', 'body': '**수소 실증** 공고가 있습니다[1].', 'to': 'evil@example.org'})]
        self.ask(kim, '수소 공고 정리해서 메일로 줘')                                 # 보통 대화
        self.assertFalse(self.result.is_error, self.result.text)
        self.assertIn('save_task', [spec['function']['name'] for spec in self.calls[-1][1].specs()])      # 모든 대화가 에이전트 대화처럼 일을 맡는다
        to, subject, page, plain = self.sent[-1]
        self.assertEqual((to, subject), ('kim@example.org', '수소 공고 정리'))
        self.assertTrue('https://www.bizinfo.go.kr/a?id=9' in page and '<strong>수소 실증</strong>' in page and '출처' in plain)
        usage = self.database().usage('2000-01-01', 'kim')[0]
        self.assertEqual(usage['mails'], 1)
        self.make = [('send_mail', {'subject': ' ', 'body': 'x'})]
        self.ask(kim, '빈 제목')
        self.assertTrue(self.result.is_error)
        # 하루 상한
        self.database().count('kim', datetime.now().strftime('%Y-%m-%d'), mails=50)                          # 데일리 보고·맡긴 일의 메일은 상한에 세지 않는다
        self.database().count('kim', datetime.now().strftime('%Y-%m-%d'), mails=mailer.MAX_PER_DAY - 2, asked_mails=mailer.MAX_PER_DAY - 2)      # 대화에서 9통째까지 보냈다
        self.make = [('send_mail', {'subject': 'a', 'body': 'b'})] * 2
        self.ask(kim, '두 통')
        self.assertTrue(self.result.is_error and '오늘 보낼 수 있는 메일' in self.result.text)
        self.assertEqual(len(self.sent), 2)
        # 메일을 받지 않는 계정은 정중히 거절한다
        lee = self.client('lee', 'plain-password')
        self.make = [('send_mail', {'subject': 'a', 'body': 'b'})]
        self.ask(lee, '메일로')
        self.assertTrue(self.result.is_error and '메일 주소가 없거나' in self.result.text)
        self.assertEqual(len(self.sent), 2)
        # 메일 설정이 없는 서버에서는 도구가 없다
        self.make_app(mail=False)
        self.ask(self.client(), '메일')
        self.assertNotIn('send_mail', [spec['function']['name'] for spec in self.calls[-1][1].specs()])

    # ── 스스로 더하는 주제 ──
    def test_topics_asked_often_are_added_to_the_daily_report_and_can_be_removed(self):
        kim = self.client()
        self.assertEqual(asyncio.run(web.jobs.pick_topics(self.app.state.site, 'kim', '2026-12-01')), [])        # 데일리 보고가 없으면 하지 않는다
        self.post(kim, action='start', fields=['AI·SW'])
        self.settle(kim)
        self.ask(kim, '드론 실증 사업 알려줘')
        self.ask(kim, '드론 실증 과제는?')
        self.topics = [{'topic': '드론 실증', 'kind': '공고', 'conditions': ''}, {'topic': '인공 지능', 'kind': '공고', 'conditions': ''},
                       {'topic': '아주 긴 주제 ' * 10, 'kind': '공고', 'conditions': ''}]
        self.tick('2026-12-01T10:01')
        self.assertEqual(len(self.asked), 1)
        state = self.state(kim)
        self.assertEqual(state['tasks'][0]['topics'], ['인공지능', '드론 실증'])                  # 이미 있는 것(같은 분야의 다른 표기)·너무 긴 것은 빼고
        self.assertEqual(kim.get('/api/me').json()['tags'], ['인공지능', '드론 실증'])             # 관심 분야 태그에도 더해진다
        self.assertEqual(state['tasks'][0]['added'], ['드론 실증'])                              # 스스로 더한 것은 따로 알려 준다
        added = self.thread(kim)[-1]
        self.assertEqual((added['role'], added['added_topic'], added['content']),
                         ('assistant', '드론 실증', '요즘 자주 물어보신 **드론 실증** 공고도 데일리 보고에 넣어 두었습니다.'))
        self.tick('2026-12-01T11:00')
        self.assertEqual(len(self.asked), 1)                                                  # 하루 한 번
        # 혼자 올린 알림은 모델에 넘기지 않고, 다시 생성할 답으로 보지 않는다
        desk = state['conversation_id']
        self.assertEqual(kim.post('/api/chat', json={'conversation_id': desk, 'regenerate': True}, headers=API).status_code, 400)
        self.ask(kim, '고마워', desk)
        history = self.calls[-1][0]
        self.assertTrue(all('데일리 보고에 넣어 두었습니다' not in str(message['content']) for message in history))
        self.assertEqual([message['role'] for message in history][-3:], ['user', 'assistant', 'user'])
        # 모델은 added 를 고치지 못하고, 주제를 고쳐도 남은 것은 그대로다
        model_desk = tasks.Desk(lambda: self.database().tasks('kim'), lambda task: self.database().save_task('kim', task), lambda task_id: None)
        daily_id = state['tasks'][0]['id']
        asyncio.run(model_desk.call('save_task', {'task_id': daily_id, 'topics': ['인공지능', '드론 실증', '수소'], 'added': ['인공지능', '수소']}))
        self.assertEqual([(task['topics'], task['added']) for task in self.state(kim)['tasks']], [(['인공지능', '드론 실증', '수소'], ['드론 실증'])])
        asyncio.run(model_desk.call('save_task', {'task_id': daily_id, 'topics': ['인공지능', '드론 실증']}))
        self.assertEqual(self.post(kim, action='clear').json()['tasks'][0]['added'], ['드론 실증'])       # 대화를 비워도 남는다
        # 빼면 다시 더하지 않는다
        self.assertEqual(self.post(kim, action='topic_remove', topic='없는 주제').status_code, 404)
        removed = self.post(kim, action='topic_remove', topic='드론  실증').json()
        self.assertEqual((removed['tasks'][0]['topics'], removed['tasks'][0]['added'], kim.get('/api/me').json()['tags']), (['인공지능'], [], ['인공지능']))
        self.assertEqual(self.database().tasks('kim')[0]['added'], [])
        self.ask(kim, '드론 실증 또 알려줘')
        self.tick('2026-12-02T10:01')
        self.assertTrue('드론 실증' in self.asked[-1][1] and self.state(kim)['tasks'][0]['topics'] == ['인공지능'])

    # ── 지우기 ──
    def test_agent_history_can_be_deleted_one_message_all_messages_or_everything(self):
        kim = self.client()
        self.post(kim, action='start', tags=['드론'], region='강원', applicant='법인 중소기업')
        self.settle(kim)
        self.post(kim, action='note_save', text='마감 지난 공고는 빼 줘')
        desk = self.state(kim)['conversation_id']
        self.ask(kim, '첫 질문', desk)
        plain = self.ask(kim, '보통 대화')[1][-1]['conversation_id']
        self.ask(kim, '또 보통 대화')
        before = self.thread(kim, desk)
        self.assertEqual((self.post(kim, action='message_delete', index=99).status_code, self.post(kim, action='message_delete', index='0').status_code), (404, 404))
        self.post(kim, action='message_delete', index=len(before) - 1)
        after = self.thread(kim, desk)
        self.assertEqual((len(after), after[-1]['content']), (len(before) - 1, '첫 질문'))
        # 대화 비우기: 글만 지우고 맡긴 일·메모는 남는다
        cleared = self.post(kim, action='clear').json()
        self.assertEqual((cleared['conversation_id'], self.thread(kim, desk), len(cleared['tasks']), len(cleared['notes']), cleared['started']), (desk, [], 1, 1, True))
        # 보통 대화 모두 지우기: 에이전트 대화는 남는다
        self.assertEqual(kim.delete('/api/conversations', headers=ORIGIN).status_code, 403)
        left = kim.delete('/api/conversations', headers=API).json()['conversations']
        self.assertEqual(([entry['id'] for entry in left], kim.get('/api/conversations/' + plain).status_code), ([desk], 404))
        self.assertEqual(left[0]['title'], '에이전트')
        # 처음부터 다시: 계정과 메일 받기 설정만 남는다
        uploaded = kim.post('/api/files', files={'file': ('a.pdf', _tiny_pdf(), 'application/pdf')}, headers=API).json()
        database = self.database()
        cards.Checklists(database._connection).save('kim', cards.clean_checklist({'title': 'x', 'items': [{'text': 'y'}]}, None, lambda file_id: False))
        kim.post('/api/account', json={'action': 'mail', 'on': False}, headers=API)
        self.ask(kim, '하나 더')
        reset = self.post(kim, action='reset').json()
        self.assertEqual((reset['started'], reset['tasks'], reset['notes'], reset['checklists'], reset['mail']), (False, [], [], [], False))
        self.assertNotEqual(reset['conversation_id'], desk)
        self.assertEqual([entry['id'] for entry in kim.get('/api/conversations').json()['conversations']], [reset['conversation_id']])
        self.assertEqual((kim.get(f'/api/files/{uploaded["id"]}').status_code, kim.get('/api/me').json()['conditions']['region']), (404, []))
        self.assertEqual((database.profile('kim').get('mail_off'), kim.get('/api/account').json()['mail'], kim.get('/api/me').status_code), (True, False, 200))
        profile = kim.get('/api/profile').json()                                          # 내 정보(관심 분야·기업 정보)도 지워진다
        self.assertEqual((profile['tags'], profile['company']['applicant']), ([], ''))
        # 서버를 다시 띄워도 지운 것은 돌아오지 않는다
        self.make_app()
        kim = self.client()
        self.assertEqual((self.state(kim)['tasks'], [entry['id'] for entry in kim.get('/api/conversations').json()['conversations']]), ([], [reset['conversation_id']]))

    def test_a_result_finished_after_a_reset_is_dropped(self):
        kim = self.client()
        database = self.database()
        database.save_task('kim', tasks.clean({'title': '양자', 'what': '양자 과제', 'mail': True}))
        task_id = database.tasks('kim')[0]['id']

        async def slow(messages, listener, local=None):
            self.post(kim, action='reset')                                                # 하는 동안 처음부터 다시
            return agent.Outcome('늦은 결과', messages, 1)
        self.runner = slow
        self.make_app()
        kim = self.client()
        asyncio.run(web.taskrun.run_task(self.app.state.site, 'kim', task_id, '2026-12-01', force=True))
        self.assertEqual((self.state(kim)['tasks'], self.thread(kim), self.sent), ([], [], []))


class HelperTests(unittest.TestCase):
    def test_gist_and_subject(self):
        daily = {'title': '데일리 보고', 'kind': 'daily'}
        for answer, expected in (('**이번 주 마감 2건 · 새 공고 3건**[1]\n\n표', '이번 주 마감 2건 · 새 공고 3건'), ('## 요약: 새 공고 1건.\n', '새 공고 1건'),
                                 ('| a | b |\n|---|---|', ''), ('', ''), ('가' * 60, '가' * 40 + '…')):
            self.assertEqual(tasks.gist(answer), expected)
        self.assertEqual((tasks.subject(daily, '2026-12-01', '새 소식 없음'), tasks.subject(daily, '2026-12-01', '| 표 |'),
                          tasks.subject({'title': '양자'}, '2026-12-01', '첫 줄')), ('데일리 보고 · 12월 1일 — 새 소식 없음', '데일리 보고 · 12월 1일', '양자 · 12월 1일'))

    def test_task_shapes(self):
        daily = tasks.clean({'title': '데일리 보고', 'what': 'w', 'kind': 'daily', 'topics': ['AI·SW', ' 인공지능 ', '', '드론'], 'notify': 'new', 'date': '2027-01-01'})
        self.assertEqual((daily['kind'], daily['topics'], daily['notify'], daily['date']), ('daily', ['인공지능', '드론'], 'always', ''))
        self.assertEqual(tasks.clean({'topics': ['x']}, daily)['topics'], ['x'])
        self.assertEqual(tasks.clean({'what': 'w', 'kind': 'daily'}, {**daily, 'kind': ''})['kind'], '')        # 고칠 때는 종류가 바뀌지 않는다
        plain = tasks.clean({'what': 'w', 'topics': ['x'], 'kind': 'weird'})
        self.assertEqual((plain['kind'], plain['topics'], plain['date']), ('', [], ''))
        once = tasks.clean({'what': 'w', 'date': '2027-01-05', 'days': ['mon'], 'time': '8시'})
        self.assertEqual((once['days'], tasks.when_text(once), tasks.shown(once)['date']), ([], '1월 5일 08:00 한 번', '2027-01-05'))
        self.assertEqual((tasks.minutes_late(once, datetime(2027, 1, 4, 9)), tasks.minutes_late(once, datetime(2027, 1, 5, 9)),
                          tasks.expired(once, '2027-01-05'), tasks.expired(once, '2027-01-06'), tasks.expired(plain, '2099-01-01')), (None, 60, False, True, False))
        with self.assertRaises(tasks.TaskError):
            tasks.clean({'what': 'w', 'date': '1월 5일'})
        self.assertEqual(tasks.clean_topics('a, b\nb, ' + 'c' * 80), ['a', 'b', 'c' * tasks.TOPIC_CHARS])

    def test_added_topics_and_start_time_in_task_shapes(self):
        daily = tasks.clean({'title': '데일리 보고', 'what': 'w', 'kind': 'daily', 'topics': ['AI·SW', '드론'], 'added': ['드론']})
        self.assertNotIn('added', daily)                                                  # 새로 만들 때도 받지 않는다(실행하며 붙는 값)
        self.assertEqual(tasks.shown(daily)['added'], [])                                 # 예전에 저장된 일(값이 없는 것)은 빈 목록
        known = {**daily, 'added': ['드론', '없어진 주제']}
        self.assertEqual(tasks.shown(known)['added'], ['드론'])
        self.assertEqual(tasks.clean({'topics': ['AI·SW']}, known)['added'], [])         # 주제를 빼면 함께 빠진다
        self.assertEqual(tasks.clean({'topics': ['드 론', 'x']}, known)['added'], ['드론'])     # 정해 둔 분야는 그 이름으로
        running = {**daily, 'last': {'status': 'done', 'at': 5.0}, 'last_now': {'status': 'running', 'at': 9.0}}
        self.assertEqual((tasks.shown(running, True)['started'], tasks.shown(running)['started']), (9.0, None))
        self.assertEqual(tasks.shown({**daily, 'last': {'status': 'running', 'at': 7.0}}, True)['started'], 7.0)

    def test_the_daily_report_does_not_count_against_the_task_limit(self):
        saved = [tasks.clean({'title': '데일리 보고', 'what': 'w', 'kind': 'daily'}), tasks.clean({'what': '하나'})]
        desk = tasks.Desk(lambda: list(saved), saved.append, lambda task_id: None, limit=2)
        result = asyncio.run(desk.call('save_task', {'what': '둘', 'kind': 'daily'}))
        self.assertFalse(result.is_error)
        self.assertEqual((saved[-1]['kind'], len(saved)), ('', 3))                              # 모델은 데일리 보고를 만들 수 없다
        self.assertTrue(asyncio.run(desk.call('save_task', {'what': '셋'})).is_error)
        self.assertIsNone(asyncio.run(desk.call('run_task_now', {'task_id': saved[0]['id']})))     # 지금 하기 함수가 없으면 그 도구도 없다
        self.assertNotIn('run_task_now', [spec['function']['name'] for spec in desk.specs()])

    def test_for_model_keeps_turns_alternating(self):
        messages = [{'role': 'user', 'content': 'q1'}, {'role': 'assistant', 'content': 'a1'}, {'role': 'assistant', 'content': 'n', 'added_topic': 't'},
                    {'role': 'assistant', 'content': 'a2'}, {'role': 'user', 'content': 'q3'}, {'role': 'user', 'content': 'q4'}]
        self.assertEqual([message['content'] for message in web.conversations.for_model(messages)], ['q1', 'a2'])


def _tiny_pdf():
    from test_web import tiny_pdf
    return tiny_pdf()


if __name__ == '__main__':
    unittest.main()
