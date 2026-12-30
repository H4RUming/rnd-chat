"""여러 대화를 함께: 대화마다 답 하나, 계정마다 셋까지, 연결이 끊겨도 답은 이어지고 다시 붙으면 처음부터 이어 받는다.
모든 대화에서 맡긴 일·메모 도구를 쓰지만, 맡긴 일의 결과는 에이전트 대화(홈)에 올라온다."""
import asyncio
import collections
import json
import shutil
import tempfile
import unittest
from datetime import datetime

from starlette.testclient import TestClient

from chat import agent, auth, mailer, web
from chat.settings import Agent, Briefing, Llm, Mail, Settings, Web

ORIGIN = {'origin': 'http://localhost'}
PASSWORD = 'correct horse battery'
HASH = auth.hash_password(PASSWORD)


class Wire:
    """ASGI 앱에 요청 하나를 보내고, 답(SSE)의 이벤트를 오는 대로 받는다. drop() 은 브라우저가 떠난 것처럼 연결을 끊는다."""

    def __init__(self, app, cookie, method, path, body=None):
        self.app, self.cookie, self.method, self.path, self.body = app, cookie, method, path, body
        self.status, self.raw, self.gone = None, b'', False
        self.events: asyncio.Queue = asyncio.Queue()
        self.started, self.closed = asyncio.Event(), asyncio.Event()

    async def open(self):
        payload = json.dumps(self.body).encode() if self.body is not None else b''
        path, _, query = self.path.partition('?')
        headers = [(b'host', b'localhost'), (b'cookie', f'{web.guard.COOKIE}={self.cookie}'.encode()), (b'origin', b'http://localhost'),
                   (b'x-requested-with', b'rnd-chat'), (b'content-type', b'application/json'), (b'content-length', str(len(payload)).encode())]
        scope = {'type': 'http', 'asgi': {'version': '3.0', 'spec_version': '2.4'}, 'http_version': '1.1', 'method': self.method, 'scheme': 'http',
                 'path': path, 'raw_path': path.encode(), 'query_string': query.encode(), 'root_path': '', 'headers': headers,
                 'client': ('127.0.0.1', 50000), 'server': ('localhost', 80)}
        parts = [{'type': 'http.request', 'body': payload, 'more_body': False}]

        async def receive():
            if parts:
                return parts.pop()
            await self.closed.wait()
            return {'type': 'http.disconnect'}

        async def send(message):
            if self.gone:
                raise OSError('연결이 끊겼습니다')
            if message['type'] == 'http.response.start':
                self.status = message['status']
                self.started.set()
            elif message['type'] == 'http.response.body':
                self.raw += message.get('body', b'')
                while b'\n\n' in self.raw and self.status == 200:
                    chunk, self.raw = self.raw.split(b'\n\n', 1)
                    if chunk.startswith(b'data: '):
                        self.events.put_nowait(json.loads(chunk[6:]))
                if not message.get('more_body'):
                    self.events.put_nowait(None)
        self.task = asyncio.create_task(self.app(scope, receive, send))
        await asyncio.wait_for(self.started.wait(), 5)
        return self

    async def event(self, timeout=5):
        return await asyncio.wait_for(self.events.get(), timeout)

    async def until(self, kind, timeout=5):
        """그 종류의 이벤트까지 받는다(받은 것 모두를 돌려준다)."""
        seen = []
        while not seen or seen[-1] is None or seen[-1]['type'] != kind:
            seen.append(await self.event(timeout))
            if seen[-1] is None:
                raise AssertionError(f'{kind} 전에 끝났습니다: {seen}')
        return seen

    async def rest(self, timeout=5):
        seen = []
        while (event := await self.event(timeout)) is not None:
            seen.append(event)
        return seen

    async def json(self):
        await asyncio.wait_for(self.task, 10)
        return json.loads(self.raw or b'{}')

    def drop(self):
        self.gone = True
        self.closed.set()
        self.task.cancel()


class MultiChatTests(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp(prefix='rndchat-test-')
        self.addCleanup(shutil.rmtree, self.data, True)
        self.release = collections.defaultdict(asyncio.Event)      # 질문 → 이것이 켜져야 답을 마친다
        self.locals, self.make = [], None

        async def runner(messages, listener, local=None):
            question = messages[-1]['content']
            if question.startswith('[맡긴 일 실행]'):               # 맡긴 일은 바로 끝낸다
                return agent.Outcome('맡긴 일의 결과입니다.', messages, 1)
            self.locals.append(local)
            if self.make and local:
                self.result = await local.call(*self.make)
            await listener({'type': 'context', 'tokens': 12000, 'limit': 262144})
            await listener({'type': 'tool_call', 'name': 'search_notices', 'arguments': {'query': question}})
            await listener({'type': 'tool_result', 'name': 'search_notices', 'is_error': False, 'summary': {'total': 3}})
            for piece in ('첫', ' 조각'):
                await listener({'type': 'delta', 'text': piece})
            await self.release[question].wait()
            await listener({'type': 'delta', 'text': ' 끝'})
            await listener({'type': 'answer', 'text': f'{question}의 답', 'stopped': ''})
            return agent.Outcome(f'{question}의 답', messages, 1)
        self.runner = runner
        self.users = auth.Users([{'name': 'kim', 'password_hash': HASH}, {'name': 'lee', 'password': 'plain-password'}])

    def make_app(self, desk=False):
        settings = Settings(llm=Llm('http://llm.test/v1', 'hai'), agent=Agent(), servers=(), web=Web(max_question_chars=500), data_dir=self.data,
                            **({'briefing': Briefing(enabled=True, app_url='https://rnd.test'), 'mail': Mail(username='bot@gmail.com', password='x'),
                                'users': ({'name': 'kim', 'email': 'kim@example.org'}, {'name': 'lee'})} if desk else {}))
        if desk:
            self.addCleanup(setattr, mailer, 'send', mailer.send)
            mailer.send = lambda *args: None
        self.app = web.create_app(settings, self.users, runner=self.runner)
        return self.app

    def login(self, user='kim', password=PASSWORD):
        client = TestClient(self.app, base_url='http://localhost', follow_redirects=False)
        self.assertEqual(client.post('/login', data={'username': user, 'password': password}, headers=ORIGIN).status_code, 303)
        return client.cookies.get(web.guard.COOKIE)

    def ask(self, cookie, message, conversation_id=None, **extra):
        return Wire(self.app, cookie, 'POST', '/api/chat', {'message': message, 'conversation_id': conversation_id, **extra}).open()

    async def get(self, cookie, path):
        return await Wire(self.app, cookie, 'GET', path).open()

    async def listing(self, cookie):
        return {item['id']: item for item in (await (await self.get(cookie, '/api/conversations')).json())['conversations']}

    async def settle(self):
        for _ in range(50):
            await asyncio.sleep(0)

    def test_two_conversations_answer_at_once_and_each_answer_lands_in_its_own(self):
        self.make_app()
        kim = self.login()

        async def scenario():
            first = await self.ask(kim, '드론 공고')
            a = (await first.event())
            self.assertEqual((first.status, a['type'], a['fresh'], a['title'], a['question']), (200, 'conversation', True, '드론 공고', '드론 공고'))
            second = await self.ask(kim, '수소 공고')
            b = (await second.event())['id']
            await first.until('delta')
            await second.until('delta')
            listed = await self.listing(kim)
            self.assertEqual((listed[a['id']].get('running'), listed[b].get('running')), (True, True))      # 둘 다 답하는 중(목록에 표시)
            self.assertEqual((await (await self.get(kim, '/api/conversations/' + b)).json())['running'], True)
            self.release['수소 공고'].set()                         # 나중에 물은 것이 먼저 끝나도 된다
            done = (await second.rest())[-1]
            self.assertEqual((done['type'], done['conversation_id']), ('done', b))
            listed = await self.listing(kim)
            self.assertEqual((listed[a['id']].get('running'), 'running' in listed[b]), (True, False))
            self.release['드론 공고'].set()
            self.assertEqual((await first.rest())[-1]['conversation_id'], a['id'])
            for conversation_id, question in ((a['id'], '드론 공고'), (b, '수소 공고')):
                stored = await (await self.get(kim, '/api/conversations/' + conversation_id)).json()
                self.assertEqual([(m['role'], m['content']) for m in stored['messages']], [('user', question), ('assistant', f'{question}의 답')])
                self.assertEqual(stored['messages'][-1]['context'], {'tokens': 12000, 'limit': 262144})      # 다시 열어도 문맥이 보인다
                self.assertNotIn('running', stored)
        asyncio.run(scenario())

    def test_one_answer_per_conversation_and_three_per_account(self):
        self.make_app()
        kim, lee = self.login(), self.login('lee', 'plain-password')

        async def scenario():
            self.release['처음'].set()
            done = (await (await self.ask(kim, '처음')).rest())[-1]
            known = done['conversation_id']
            busy = await self.ask(kim, '이어서', known)
            await busy.until('delta')
            again = await self.ask(kim, '또', known)
            self.assertEqual((again.status, (await again.json())['error']), (409, '이 대화는 앞선 질문에 답하는 중입니다.'))
            others = [await self.ask(kim, f'질문 {n}') for n in (1, 2)]
            for wire in others:
                await wire.until('delta')
            fourth = await self.ask(kim, '넷째')
            self.assertEqual(fourth.status, 409)
            self.assertIn('3개까지', (await fourth.json())['error'])
            theirs = await self.ask(lee, '다른 계정')                   # 다른 계정은 따로 센다
            self.assertEqual(theirs.status, 200)
            self.release['다른 계정'].set()
            await theirs.rest()
            self.release['이어서'].set()
            await busy.rest()
            fifth = await self.ask(kim, '이제 됨')                      # 하나가 끝나면 다시 받는다
            self.assertEqual(fifth.status, 200)
            for name in ('질문 1', '질문 2', '이제 됨'):
                self.release[name].set()
            for wire in (*others, fifth):
                self.assertEqual((await wire.rest())[-1]['type'], 'done')
            self.assertEqual(len(await self.listing(kim)), 4)          # 거절한 질문은 대화를 남기지 않는다
        asyncio.run(scenario())

    def test_resume_replays_what_was_sent_then_follows_live(self):
        self.make_app()
        kim = self.login()

        async def scenario():
            wire = await self.ask(kim, '공고 찾아줘')
            seen = await wire.until('delta')
            conversation_id = seen[0]['id']
            await wire.event()                                     # 둘째 조각
            wire.drop()                                            # 다른 대화로 옮김(연결을 닫음)
            await self.settle()
            back = await self.get(kim, '/api/chat/stream?conversation_id=' + conversation_id)
            replay = [await back.event() for _ in range(6)]
            self.assertEqual([event['type'] for event in replay], ['conversation', 'context', 'tool_call', 'tool_result', 'stage', 'delta'])
            self.assertEqual((replay[0]['id'], replay[0]['question'], replay[-1]['text']), (conversation_id, '공고 찾아줘', '첫 조각'))     # 조각은 하나로 합쳐 둔다
            self.assertGreaterEqual(replay[0]['elapsed'], 0)
            self.release['공고 찾아줘'].set()
            live = await back.rest()
            self.assertEqual([event['type'] for event in live], ['delta', 'answer', 'done'])
            self.assertEqual(live[0]['text'], ' 끝')
            late = await (await self.get(kim, '/api/chat/stream?conversation_id=' + conversation_id)).rest()      # 끝난 직후에 붙어도 마지막까지 받는다
            self.assertEqual((late[0]['type'], late[-2]['type'], late[-1]['type'], late[-3]['text']), ('conversation', 'answer', 'done', '첫 조각 끝'))
            missing = await self.get(kim, '/api/chat/stream?conversation_id=nope')
            self.assertEqual(missing.status, 404)
            lee = self.login('lee', 'plain-password')
            self.assertEqual((await self.get(lee, '/api/chat/stream?conversation_id=' + conversation_id)).status, 404)      # 남의 답에는 붙지 못한다
        asyncio.run(scenario())

    def test_closing_the_connection_does_not_cancel_the_answer(self):
        self.make_app()
        kim = self.login()

        async def scenario():
            wire = await self.ask(kim, '긴 질문')
            conversation_id = (await wire.event())['id']
            wire.drop()                                            # 첫 이벤트만 받고 창을 닫았다
            await self.settle()
            self.assertTrue((await self.listing(kim))[conversation_id]['running'])
            self.release['긴 질문'].set()
            for _ in range(100):
                await asyncio.sleep(0.01)
                if 'running' not in (await self.listing(kim))[conversation_id]:
                    break
            stored = await (await self.get(kim, '/api/conversations/' + conversation_id)).json()
            self.assertEqual(stored['messages'][-1]['content'], '긴 질문의 답')
        asyncio.run(scenario())

    def test_stop_cancels_only_that_conversation_and_deleting_a_running_one_stops_it(self):
        self.make_app()
        kim = self.login()

        async def scenario():
            self.release['먼저'].set()
            kept = (await (await self.ask(kim, '먼저')).rest())[-1]['conversation_id']
            older = await self.ask(kim, '이어 묻기', kept)
            fresh = await self.ask(kim, '새로 묻기')
            other = await self.ask(kim, '다른 것')
            fresh_id = (await fresh.until('delta'))[0]['id']
            await older.until('delta')
            await other.until('delta')
            stopped = await Wire(self.app, kim, 'POST', '/api/chat/stop', {'conversation_id': fresh_id}).open()
            self.assertEqual((await stopped.json()), {'stopped': fresh_id})
            self.assertEqual((await fresh.rest())[-1], {'type': 'stopped', 'dropped': True})      # 새 대화의 자리는 거둔다
            stopped = await Wire(self.app, kim, 'POST', '/api/chat/stop', {'conversation_id': kept}).open()
            self.assertEqual((await stopped.json())['stopped'], kept)
            self.assertEqual((await older.rest())[-1], {'type': 'stopped'})                       # 있던 대화는 남고 이 질문만 저장하지 않는다
            listed = await self.listing(kim)
            self.assertEqual((fresh_id in listed, len((await (await self.get(kim, '/api/conversations/' + kept)).json())['messages'])), (False, 2))
            other_id = [key for key, item in listed.items() if item.get('running')]
            self.assertEqual(len(other_id), 1)                     # 다른 대화의 답은 그대로
            again = await Wire(self.app, kim, 'POST', '/api/chat/stop', {'conversation_id': kept}).open()
            self.assertEqual(again.status, 404)
            gone = await Wire(self.app, kim, 'DELETE', '/api/conversations/' + other_id[0]).open()
            self.assertEqual((await gone.json())['deleted'], True)
            self.assertEqual((await other.rest())[-1]['type'], 'stopped')
            await self.settle()
            self.assertNotIn(other_id[0], await self.listing(kim))     # 지운 대화가 다 만든 답으로 되살아나지 않는다
        asyncio.run(scenario())

    def test_desk_tools_in_every_conversation_results_go_home_and_reset_waits(self):
        app = self.make_app(desk=True)
        kim = self.login()
        client = TestClient(app, base_url='http://localhost', follow_redirects=False, cookies={web.guard.COOKIE: kim})
        home = client.get('/api/assistant').json()['conversation_id']

        async def scenario():
            self.make = ('save_task', {'title': '수소 공고', 'what': '수소 실증 공고가 새로 뜨면 알린다', 'notify': 'new'})
            self.release['수소 공고 새로 뜨면 알려줘'].set()
            events = await (await self.ask(kim, '수소 공고 새로 뜨면 알려줘')).rest()
            fresh = events[-1]['conversation_id']
            local = self.locals[-1]
            specs = {spec['function']['name']: spec['function']['description'] for spec in local.specs()}
            self.assertTrue({'save_task', 'delete_task', 'run_task_now', 'save_note', 'delete_note'} <= set(specs))      # 새 대화에서도
            self.assertFalse([name for name, text in specs.items() if '이 대화' in text])        # 결과가 올라오는 곳을 "이 대화"라고 하지 않는다
            self.assertNotIn('이 대화', self.result.text)
            self.assertIn('에이전트 대화', specs['save_task'])
            self.assertIn(web.desk.AWAY_HEAD, local.system_note)
            self.assertNotIn('여기는 사용자의 에이전트 대화', local.system_note)
            self.make = ('save_note', {'text': '강원 춘천의 제조 중소기업'})
            self.release['우리 회사는 춘천의 제조 중소기업이야'].set()
            await (await self.ask(kim, '우리 회사는 춘천의 제조 중소기업이야', fresh)).rest()
            self.make = None
            self.release['홈에서'].set()
            await (await self.ask(kim, '홈에서', home)).rest()
            self.assertIn('여기는 사용자의 에이전트 대화', self.locals[-1].system_note)        # 홈은 그대로
            self.assertNotIn(web.desk.AWAY_HEAD, self.locals[-1].system_note)
            return fresh
        fresh = asyncio.run(scenario())
        state = client.get('/api/assistant').json()
        self.assertEqual(([task['title'] for task in state['tasks']], [note['text'] for note in state['notes']]), (['수소 공고'], ['강원 춘천의 제조 중소기업']))
        task_id = state['tasks'][0]['id']
        before = len(client.get('/api/conversations/' + fresh).json()['messages'])
        asyncio.run(web.taskrun.run_task(app.state.site, 'kim', task_id, datetime.now().strftime('%Y-%m-%d'), force=True))
        thread = client.get('/api/conversations/' + home).json()
        self.assertEqual((thread['messages'][-2]['auto']['task'], thread['messages'][-1]['content']), (task_id, '맡긴 일의 결과입니다.'))      # 결과는 홈에
        self.assertEqual(len(client.get('/api/conversations/' + fresh).json()['messages']), before)               # 맡긴 대화에는 올리지 않는다

        async def reset():
            wire = await self.ask(kim, '답하는 중')
            await wire.until('delta')
            refused = await Wire(self.app, kim, 'POST', '/api/assistant', {'action': 'reset'}).open()
            self.assertEqual((refused.status, (await refused.json())['error']), (409, '답하는 중에는 지울 수 없습니다. 답이 끝난 뒤 다시 해 주세요.'))
            wiped = await Wire(self.app, kim, 'DELETE', '/api/conversations').open()      # 모두 지우기: 홈은 남기고, 지울 대화의 답은 멈춘다
            self.assertEqual([item['id'] for item in (await wiped.json())['conversations']], [home])
            self.assertEqual((await wire.rest())[-1]['type'], 'stopped')
            done = await Wire(self.app, kim, 'POST', '/api/assistant', {'action': 'reset'}).open()
            self.assertEqual(done.status, 200)
        asyncio.run(reset())

    def test_runs_registry_merges_events_and_keeps_finished_answers_briefly(self):
        answer = web.answers.Answer('kim', 'c1', {'type': 'conversation', 'id': 'c1'})
        for event in ({'type': 'delta', 'text': '가'}, {'type': 'delta', 'text': '나'}, {'type': 'context', 'tokens': 1}, {'type': 'context', 'tokens': 2},
                      {'type': 'tool_progress', 'checked': 1, 'total': 9}, {'type': 'tool_progress', 'checked': 5, 'total': 9}):
            answer.publish(event)
        self.assertEqual(answer.events[1:], [{'type': 'delta', 'text': '가나'}, {'type': 'context', 'tokens': 2}, {'type': 'tool_progress', 'checked': 5, 'total': 9}])
        for number in range(web.answers.Answer.LIMIT + 10):
            answer.publish({'type': 'tool_call', 'name': str(number)})
        self.assertEqual((len(answer.events), answer.events[0]['type']), (web.answers.Answer.LIMIT, 'conversation'))      # 첫 이벤트는 늘 남는다
        runs = web.answers.Runs()
        runs.add(answer)
        self.assertEqual((runs.busy('kim', 'c1'), len(runs.running('kim')), runs.running('lee')), (True, 1, []))
        answer.close()
        self.assertEqual((runs.busy('kim', 'c1'), runs.get('kim', 'c1') is answer), (False, True))
        answer.finished -= web.answers.Runs.KEEP + 1
        self.assertIsNone(runs.get('kim', 'c1'))


if __name__ == '__main__':
    unittest.main()
