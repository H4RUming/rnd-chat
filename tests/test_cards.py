"""질문 카드(ask_user: 띄우면 차례가 끝나고, 답은 다음 요청으로 온다)와 준비할 것 체크리스트(save_checklist, /api/checklists)."""
import asyncio
import dataclasses
import json
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from starlette.testclient import TestClient

from chat import agent, auth, cards, files, web
from chat.settings import Agent as Limits, Briefing, Llm, Settings, Web
from test_agent import FakeHub, ScriptedLlm, call

ORIGIN = {'origin': 'http://localhost'}
API = {**ORIGIN, 'x-requested-with': 'rnd-chat'}
PASSWORD = 'correct horse battery'
QUESTIONS = [{'id': 'place', 'question': '공고일 기준 사업장이 횡성군에 있나요?', 'why': '공고문 2쪽 · 공고일 기준 횡성군 소재',
              'options': ['예, 횡성군에 있음', '아니오', '모름']},
             {'question': '업력이 7년 이내인가요?', 'why': '공고문 3쪽 · 창업 7년 이내', 'options': ['예', '아니오'], 'multi': False}]


def local_tools(user='kim', book=None, has=lambda user, file_id: False):
    return cards.Tools(user, book or cards.Checklists(), has)


class AskLoopTests(unittest.TestCase):
    """에이전트 루프: ask_user 를 부르면 카드 이벤트를 내고 그 차례를 끝낸다."""

    def run_agent(self, replies, local=None, hub=None):
        llm, events = ScriptedLlm(replies), []
        messages = [{'role': 'system', 'content': 'S'}, {'role': 'user', 'content': '이 공고 신청할 수 있어?'}]
        listen = lambda event: None if event['type'] == 'context' else events.append(event)      # 문맥 크기 알림은 여기서 보지 않는다
        outcome = asyncio.run(agent.run(llm, hub or FakeHub({}), messages, Limits(), listen, local or local_tools()))
        return outcome, llm, events

    def test_the_turn_ends_after_the_card_and_the_text_so_far_is_the_answer(self):
        outcome, llm, events = self.run_agent([{'content': '공고문을 확인했습니다.', 'tool_calls': [call('ask_user', {'questions': QUESTIONS})]},
                                               {'content': '쓰이면 안 되는 답'}])
        self.assertEqual((outcome.answer, outcome.steps, outcome.stopped, len(llm.requests)), ('공고문을 확인했습니다.', 1, '', 1))
        self.assertEqual([event['type'] for event in events], ['delta', 'reset', 'tool_call', 'tool_result', 'ask', 'answer'])
        ask = events[4]['ask']
        self.assertEqual((ask['answered'], [question['id'] for question in ask['questions']], ask['questions'][1]['why'], ask['questions'][0]['multi']),
                         (False, ['place', 'q2'], '공고문 3쪽 · 창업 7년 이내', False))
        self.assertTrue(ask['id'] and len(ask['questions'][0]['options']) == 3)
        self.assertEqual([message['role'] for message in outcome.messages], ['system', 'user', 'assistant', 'tool', 'assistant'])
        self.assertEqual(events[-1], {'type': 'answer', 'text': '공고문을 확인했습니다.', 'stopped': ''})
        self.assertIn('질문 카드를 화면에 띄웠습니다', outcome.messages[3]['content'])

    def test_without_text_a_short_lead_in_is_used_and_other_calls_of_the_step_still_run(self):
        from chat import tools
        hub = FakeHub({'get_history_notice': tools.ToolResult('{"title": "공고"}')})
        outcome, llm, events = self.run_agent([{'tool_calls': [call('get_history_notice', {'id': 'a'}, 'c1'), call('ask_user', {'questions': QUESTIONS[:1]}, 'c2')]}],
                                              hub=hub)
        self.assertEqual((outcome.answer, hub.calls, len(llm.requests)), ('확인할 것이 하나 있습니다.', [('get_history_notice', {'id': 'a'})], 1))
        self.assertEqual([event['type'] for event in events], ['tool_call', 'tool_result', 'tool_call', 'tool_result', 'ask', 'answer'])
        outcome, _, _ = self.run_agent([{'tool_calls': [call('ask_user', {'questions': json.dumps(QUESTIONS, ensure_ascii=False)})]}])
        self.assertEqual(outcome.answer, '확인할 것이 2가지 있습니다.')        # 목록을 JSON 글로 감싸 보내도 받는다

    def test_a_malformed_card_goes_back_to_the_model_and_the_loop_goes_on(self):
        bad = [{'question': '하나뿐인 답', 'options': ['예']}]
        outcome, llm, events = self.run_agent([{'tool_calls': [call('ask_user', {'questions': bad})]}, {'content': '그냥 답합니다.'}])
        self.assertEqual((outcome.answer, len(llm.requests), 'ask' in [event['type'] for event in events]), ('그냥 답합니다.', 2, False))
        self.assertIn('options 는 서로 다른 짧은 답 2~5개', llm.requests[1][0][-1]['content'])
        for questions, expected in (([], '1~4개'), (QUESTIONS * 3, '1~4개'), ([{'options': ['a', 'b']}], 'question 이 비어'), ('[', 'JSON 글'),
                                    ([{'question': '같은 답', 'options': ['a', 'a']}], '2~5개')):
            result = cards.ask_result({'questions': questions})
            self.assertTrue(result.is_error and expected in result.text, (questions, result.text))

    def test_an_undecided_verdict_without_a_card_is_sent_back_once(self):
        verdict = '**확인 필요** — 업종\n\n- ✓ 강원 소재(답변)\n- ! 바이오·의료기기 업종인지[3]'
        outcome, llm, events = self.run_agent([{'content': verdict}, {'tool_calls': [call('ask_user', {'questions': QUESTIONS[:1]})]}])
        self.assertEqual((len(llm.requests), outcome.answer, events[-2]['type']), (2, '확인할 것이 하나 있습니다.', 'ask'))
        self.assertIn('ask_user 로 묻고', llm.requests[1][0][-1]['content'])
        # 사용자도 답할 수 없는 기준뿐이면 같은 판정이 그대로 답이 된다(한 번만 돌려보낸다)
        outcome, llm, _ = self.run_agent([{'content': verdict}, {'content': verdict}])
        self.assertEqual((len(llm.requests), outcome.answer), (2, verdict))
        # "신청 가능"이라 써 놓고 확인할 기준(!)을 남긴 판정도 한 번 돌려보낸다
        contradicting = '**신청 가능**\n\n- ✓ 강원 소재(메모)\n- ! **지원 대상 업종** — 의료기기에 해당하면 가능'
        outcome, llm, _ = self.run_agent([{'content': contradicting}, {'tool_calls': [call('ask_user', {'questions': QUESTIONS[:1]})]}])
        self.assertEqual((len(llm.requests), outcome.answer), (2, '확인할 것이 하나 있습니다.'))
        # 확인할 것이 남지 않은 신청 가능 판정, 그리고 카드 도구가 없는 곳에서는 돌려보내지 않는다
        outcome, llm, _ = self.run_agent([{'content': '**신청 가능**\n\n- ✓ 강원 소재'}])
        self.assertEqual(len(llm.requests), 1)
        llm, events = ScriptedLlm([{'content': verdict}]), []
        asyncio.run(agent.run(llm, FakeHub({}), [{'role': 'user', 'content': 'x'}], Limits(), events.append, None))
        self.assertEqual(len(llm.requests), 1)

    def test_answers_are_read_into_text_for_the_model(self):
        ask = cards.clean_ask({'questions': QUESTIONS + [{'id': 'kind', 'question': '해당하는 것을 모두 고르세요', 'options': ['제조', '서비스', '유통'], 'multi': True}]})
        text, pairs = cards.read_answers(ask, [{'id': 'place', 'answer': '예, 횡성군에 있음'}, {'id': 'kind', 'answer': ['제조', '유통']}], '  참고로 법인입니다 ')
        self.assertEqual(text, '[질문 카드에 대한 답]\n- 공고일 기준 사업장이 횡성군에 있나요? → 예, 횡성군에 있음\n- 업력이 7년 이내인가요? → 건너뜀\n'
                               '- 해당하는 것을 모두 고르세요 → 제조, 유통\n\n참고로 법인입니다')
        self.assertEqual(pairs, [{'question': '공고일 기준 사업장이 횡성군에 있나요?', 'answer': '예, 횡성군에 있음'},
                                 {'question': '업력이 7년 이내인가요?', 'answer': ''}, {'question': '해당하는 것을 모두 고르세요', 'answer': '제조, 유통'}])
        for answers in ([{'id': 'nope', 'answer': 'x'}], [{'id': 'place', 'answer': 'a'}, {'id': 'place', 'answer': 'b'}], 'x', [{'id': 'place', 'answer': {'a': 1}}],
                        [{'id': 'place', 'answer': 'x' * 1001}], [{'id': 'place'}] * 5):
            with self.assertRaises(cards.CardError, msg=answers):
                cards.read_answers(ask, answers)


class CardWebTests(unittest.TestCase):
    """웹: 질문 카드를 띄우고 답을 받는 흐름, 체크리스트 도구와 API. 모델은 정해 둔 답을 내는 가짜이고 에이전트 루프는 진짜다."""

    def setUp(self):
        self.data = tempfile.mkdtemp(prefix='rndchat-test-')
        self.addCleanup(shutil.rmtree, self.data, True)
        self.llm = ScriptedLlm([])
        self.locals = []

        async def runner(messages, listener, local=None):
            self.locals.append(local)
            system = [{'role': 'system', 'content': 'S' + (getattr(local, 'system_note', '') or '')}]
            return await agent.run(self.llm, FakeHub({}), system + messages, Limits(), listener, local)
        self.runner = runner
        self.settings = Settings(llm=Llm('http://llm.test/v1', 'hai'), agent=Limits(), servers=(), web=Web(max_question_chars=200), data_dir=self.data)
        self.users = auth.Users([{'name': 'kim', 'password_hash': auth.hash_password(PASSWORD)}, {'name': 'lee', 'password': 'plain-password'}])
        self.app = web.create_app(self.settings, self.users, runner=runner, throttle=auth.Throttle(limit=3))

    def client(self, user, password=PASSWORD):
        client = TestClient(self.app, base_url='http://localhost', follow_redirects=False)
        self.assertEqual(client.post('/login', data={'username': user, 'password': password}, headers=ORIGIN).status_code, 303)
        return client

    def post(self, client, replies, **body):
        self.llm.replies = list(replies)
        response = client.post('/api/chat', json=body, headers=API)
        events = [json.loads(line[6:]) for line in response.text.split('\n') if line.startswith('data: ')] if response.status_code == 200 else []
        return response, [event for event in events if event['type'] != 'context']      # 문맥 크기 알림은 여기서 보지 않는다

    def test_a_card_ends_the_turn_and_its_answers_come_back_as_the_next_message(self):
        kim, lee = self.client('kim'), self.client('lee', 'plain-password')
        response, events = self.post(kim, [{'content': '공고문 기준으로 두 가지를 확인할게요.', 'tool_calls': [call('ask_user', {'questions': QUESTIONS})]}],
                                     message='횡성 스타트업 공고 신청할 수 있어?')
        self.assertEqual([event['type'] for event in events], ['conversation', 'stage', 'delta', 'reset', 'tool_call', 'tool_result', 'ask', 'answer', 'done'])      # 첫 이벤트: 대화 id(다시 붙을 때 쓴다)
        ask, done = events[6]['ask'], events[-1]
        self.assertEqual((len(self.llm.requests), {'ask_user', 'save_checklist'} <= {spec['function']['name'] for spec in self.locals[-1].specs()}), (1, True))
        thread = kim.get('/api/conversations/' + done['conversation_id']).json()
        self.assertEqual((thread['messages'][-1]['content'], thread['messages'][-1]['ask']), ('공고문 기준으로 두 가지를 확인할게요.', ask))
        self.assertEqual(thread['messages'][-1]['steps'][0]['name'], 'ask_user')
        conversation = done['conversation_id']
        # 잘못된 답은 받지 않는다
        for body, status in (({'ask_id': 'nope', 'answers': []}, 404), ({'ask_id': ask['id'], 'answers': [{'id': 'zzz', 'answer': 'x'}]}, 400),
                             ({'ask_id': ask['id'], 'answers': 'x'}, 400), ({'ask_id': ask['id'], 'answers': [], 'message': 'x' * 201}, 400)):
            self.assertEqual(self.post(kim, [], conversation_id=conversation, **body)[0].status_code, status, body)
        self.assertEqual(self.post(lee, [], conversation_id=conversation, ask_id=ask['id'], answers=[])[0].status_code, 404)      # 남의 대화
        self.assertEqual(self.post(kim, [], ask_id=ask['id'], answers=[])[0].status_code, 404)                                     # 대화 없이
        # 답을 만들다 실패하면 카드에 다시 답할 수 있다
        response, events = self.post(kim, [], conversation_id=conversation, ask_id=ask['id'], answers=[{'id': 'place', 'answer': '예, 횡성군에 있음'}])
        self.assertEqual(events[-1]['type'], 'error')
        self.assertFalse(kim.get('/api/conversations/' + conversation).json()['messages'][-1]['ask']['answered'])
        # 답한다: 한 질문은 고르고, 하나는 건너뛴다
        requests = len(self.llm.requests)
        response, events = self.post(kim, [{'content': '신청 가능\n- ✓ 소재지: 답변'}], conversation_id=conversation, ask_id=ask['id'],
                                     answers=[{'id': 'place', 'answer': '예, 횡성군에 있음'}, {'id': 'q2', 'answer': ''}])
        self.assertEqual((response.status_code, events[-1]['type']), (200, 'done'))
        sent = self.llm.requests[requests][0]
        self.assertEqual(sent[-1], {'role': 'user', 'content': '[질문 카드에 대한 답]\n- 공고일 기준 사업장이 횡성군에 있나요? → 예, 횡성군에 있음\n- 업력이 7년 이내인가요? → 건너뜀'})
        self.assertEqual(sent[-2]['content'], '공고문 기준으로 두 가지를 확인할게요.')        # 카드는 답의 글에 붙이지 않고 안내문 끝의 기록으로 알린다
        self.assertIn('에 대한 답에서 띄운 질문 카드: 공고일 기준 사업장이 횡성군에 있나요?; 업력이 7년 이내인가요?', sent[0]['content'])
        thread = kim.get('/api/conversations/' + conversation).json()
        asked, answered, reply = thread['messages'][-3:]
        self.assertEqual((asked['ask']['answered'], answered['answers'], reply['content']),
                         (True, [{'question': '공고일 기준 사업장이 횡성군에 있나요?', 'answer': '예, 횡성군에 있음'}, {'question': '업력이 7년 이내인가요?', 'answer': ''}],
                          '신청 가능\n- ✓ 소재지: 답변'))
        self.assertTrue(answered['content'].startswith('[질문 카드에 대한 답]'))
        # 같은 카드에 또 답할 수 없다(서버를 다시 띄워도)
        self.assertEqual(self.post(kim, [], conversation_id=conversation, ask_id=ask['id'], answers=[])[0].status_code, 409)
        self.app = web.create_app(self.settings, self.users, runner=self.runner, throttle=auth.Throttle(limit=3))
        kim = self.client('kim')
        self.assertEqual(self.post(kim, [], conversation_id=conversation, ask_id=ask['id'], answers=[])[0].status_code, 409)
        # 다시 생성해도 카드에 대한 답은 그대로 남는다
        response, events = self.post(kim, [{'content': '신청 가능(다시)'}], conversation_id=conversation, regenerate=True)
        thread = kim.get('/api/conversations/' + conversation).json()
        self.assertEqual((thread['messages'][-1]['content'], thread['messages'][-2]['answers'][0]['answer']), ('신청 가능(다시)', '예, 횡성군에 있음'))

    def checklist_arguments(self, **changes):
        arguments = {'title': '횡성 스타트업 지원', 'url': 'https://www.bizinfo.go.kr/a?id=1', 'due': '2026-12-10 18:00',
                     'items': [{'id': 'plan', 'text': '사업계획서', 'note': '공고문 붙임 1 양식', 'action': {'kind': 'draft', 'label': '초안 쓰기', 'prompt': '사업계획서 초안 써줘'}},
                               {'id': 'reg', 'text': '사업자등록증명', 'note': '홈택스 발급', 'action': {'kind': 'link', 'label': '홈택스', 'url': 'https://www.hometax.go.kr'}},
                               {'text': '서약서', 'done': True}],
                     'schedule': [{'date': '2026-12-10', 'text': '접수 마감'}, {'date': '2026-12-03', 'text': '설명회'}]}
        return {**arguments, **changes}

    def test_a_checklist_is_saved_by_the_model_shown_and_ticked_off_through_the_api(self):
        kim, lee = self.client('kim'), self.client('lee', 'plain-password')
        response, events = self.post(kim, [{'tool_calls': [call('save_checklist', self.checklist_arguments())]}, {'content': '준비할 것 3가지를 정리했습니다.'}],
                                     message='서류 준비 도와줘')
        self.assertEqual([event['type'] for event in events], ['conversation', 'tool_call', 'tool_result', 'checklist', 'stage', 'delta', 'answer', 'done'])
        shown = events[3]['checklist']
        self.assertEqual({key: shown[key] for key in ('title', 'due', 'done', 'total')}, {'title': '횡성 스타트업 지원', 'due': '2026-12-10T18:00', 'done': 1, 'total': 3})
        conversation = events[-1]['conversation_id']
        thread = kim.get('/api/conversations/' + conversation).json()
        self.assertEqual(thread['messages'][-1]['checklist'], shown['id'])
        full = kim.get('/api/checklists/' + shown['id']).json()
        self.assertEqual((full['conversation_id'], full['url'], [step['text'] for step in full['schedule']], full['items'][0]['action'], full['items'][2]['action']),
                         (conversation, 'https://www.bizinfo.go.kr/a?id=1', ['설명회', '접수 마감'], {'kind': 'draft', 'label': '초안 쓰기', 'prompt': '사업계획서 초안 써줘'}, None))
        self.assertEqual(set(full), {'id', 'title', 'url', 'due', 'items', 'schedule', 'conversation_id', 'created', 'updated'})
        self.assertEqual(kim.get('/api/checklists').json()['checklists'], [full])
        self.assertEqual(kim.get('/api/assistant').json()['checklists'], [{**shown, 'updated': full['updated']}])
        # 다음 질문에서 모델이 남은 것을 안다
        self.post(kim, [{'content': '사업계획서와 사업자등록증명이 남았습니다.'}], message='뭐 남았지?', conversation_id=conversation)
        note = self.locals[-1].system_note
        self.assertIn(f'checklist_id {shown["id"]}: "횡성 스타트업 지원" · 마감 2026-12-10T18:00', note)
        self.assertIn('1/3 완료\n  남은 것: 사업계획서, 사업자등록증명', note)
        # 화면에서 끝낸 것을 표시하고, 지운다. 남의 것은 보지도 고치지도 못한다
        ticked = kim.post(f'/api/checklists/{shown["id"]}', json={'action': 'toggle', 'item': 'plan', 'done': True}, headers=API).json()
        self.assertEqual([item['done'] for item in ticked['items']], [True, False, True])
        self.assertEqual(kim.post(f'/api/checklists/{shown["id"]}', json={'action': 'toggle', 'item': 'nope', 'done': True}, headers=API).status_code, 404)
        self.assertEqual(kim.post(f'/api/checklists/{shown["id"]}', json={'action': 'toggle', 'item': 'plan'}, headers=API).status_code, 400)
        self.assertEqual(kim.post(f'/api/checklists/{shown["id"]}', json={'action': 'toggle', 'item': 'plan', 'done': True}, headers=ORIGIN).status_code, 403)
        self.assertEqual((lee.get('/api/checklists').json(), lee.get('/api/checklists/' + shown['id']).status_code), ({'checklists': []}, 404))
        self.assertEqual(lee.post(f'/api/checklists/{shown["id"]}', json={'action': 'delete'}, headers=API).status_code, 404)
        self.assertEqual(TestClient(self.app, base_url='http://localhost').get('/api/checklists').status_code, 401)
        self.app = web.create_app(self.settings, self.users, runner=self.runner, throttle=auth.Throttle(limit=3))       # 서버를 다시 띄워도 남는다
        kim = self.client('kim')
        self.assertEqual(kim.get('/api/checklists/' + shown['id']).json()['items'][0]['done'], True)
        self.assertEqual(kim.post(f'/api/checklists/{shown["id"]}', json={'action': 'delete'}, headers=API).json(), {'ok': True})
        self.assertEqual((kim.get('/api/checklists/' + shown['id']).status_code, kim.get('/api/checklists').json()['checklists']), (404, []))

    def test_the_agent_conversation_offers_cards_with_its_own_tools(self):
        settings = dataclasses.replace(self.settings, briefing=Briefing(enabled=True))
        self.app = web.create_app(settings, self.users, runner=self.runner, throttle=auth.Throttle(limit=3))
        kim = self.client('kim')
        desk = kim.get('/api/assistant').json()['conversation_id']
        self.post(kim, [{'content': '네'}], message='안녕', conversation_id=desk)
        self.assertTrue({'ask_user', 'save_checklist', 'save_task', 'save_note'} <= {spec['function']['name'] for spec in self.locals[-1].specs()})
        self.assertIsNone(asyncio.run(self.locals[-1].call('search_projects', {})))         # 우리 도구가 아니면 자료 서버 쪽으로 넘긴다


class ChecklistToolTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp(prefix='rndchat-test-')
        self.addCleanup(shutil.rmtree, folder, True)
        self.store = files.FileStore(Path(folder) / 'files')
        self.book = cards.Checklists()
        self.tools = local_tools(book=self.book, has=self.store.has)

    def save(self, user='kim', **arguments):
        tools = self.tools if user == 'kim' else local_tools(user, self.book, self.store.has)
        return asyncio.run(tools.call('save_checklist', arguments))

    def test_values_are_checked(self):
        mine = self.store.save('kim', '계획서.docx', b'PK', 'docx')
        theirs = self.store.save('lee', '남의 것.docx', b'PK', 'docx')
        item = lambda **action: [{'text': '사업계획서', 'action': action}]
        for arguments, expected in (({'items': [{'text': 'a'}]}, 'title'), ({'title': 't'}, '하나 이상'), ({'title': 't', 'items': [{'note': 'x'}]}, 'text 가 비어'),
                                    ({'title': 't', 'items': [{'text': 'a'}] * 31}, '30개까지'),
                                    ({'title': 't', 'items': [{'text': 'a'}], 'schedule': [{'date': '2026-12-01', 'text': 'x'}] * 11}, '10개까지'),
                                    ({'title': 't', 'items': [{'text': 'a'}], 'schedule': [{'date': '12월 1일', 'text': 'x'}]}, 'YYYY-MM-DD'),
                                    ({'title': 't', 'items': [{'text': 'a'}], 'url': 'javascript:alert(1)'}, 'http'),
                                    ({'title': 't', 'items': [{'text': 'a'}], 'due': '2026-13-01'}, 'due'),
                                    ({'title': 't', 'items': item(kind='file', label='열기', file_id=theirs['id'])}, '이 사용자의 파일이 아닙니다'),
                                    ({'title': 't', 'items': item(kind='file', label='열기', file_id='../../etc')}, '이 사용자의 파일이 아닙니다'),
                                    ({'title': 't', 'items': item(kind='link', label='열기', url='ftp://x.org/a')}, 'http'),
                                    ({'title': 't', 'items': item(kind='link', label='열기')}, 'url 이 없습니다'),
                                    ({'title': 't', 'items': item(kind='draft', label='쓰기')}, 'prompt 가 없습니다'),
                                    ({'title': 't', 'items': item(kind='run', label='x')}, 'file, link, draft'),
                                    ({'checklist_id': 'nope', 'title': 't', 'items': [{'text': 'a'}]}, '체크리스트가 없습니다')):
            result = self.save(**arguments)
            self.assertTrue(result.is_error and expected in result.text, (arguments, result.text))
        self.assertEqual(self.book.list('kim'), [])
        result = self.save(title='t', items=json.dumps(item(kind='file', label='', file_id=mine['id']), ensure_ascii=False))
        self.assertFalse(result.is_error, result.text)
        saved = self.book.list('kim')[0]
        self.assertEqual(saved['items'][0]['action'], {'kind': 'file', 'label': '파일 열기', 'file_id': mine['id']})
        self.assertEqual((json.loads(result.text)['checklist_id'], result.event['type'], result.end_turn), (saved['id'], 'checklist', False))

    def test_an_update_keeps_what_was_not_sent_and_ticks_by_item_id(self):
        first = json.loads(self.save(title='공고', due='2026-12-10', items=[{'id': 'a', 'text': '계획서'}, {'id': 'b', 'text': '등록증'}],
                                     schedule=[{'date': '2026-12-10', 'text': '마감'}]).text)['checklist_id']
        self.book.toggle('kim', first, 'a', True)
        self.save(checklist_id=first, items=[{'id': 'a', 'text': '사업계획서'}, {'id': 'b', 'text': '등록증', 'done': True}, {'text': '서약서'}])
        entry = self.book.get('kim', first)
        self.assertEqual((entry['title'], entry['due'], entry['schedule'], [(item['text'], item['done']) for item in entry['items']]),
                         ('공고', '2026-12-10', [{'date': '2026-12-10', 'text': '마감'}], [('사업계획서', True), ('등록증', True), ('서약서', False)]))
        self.save(checklist_id=first, due='')
        self.assertEqual((self.book.get('kim', first)['due'], len(self.book.get('kim', first)['items'])), ('', 3))
        self.assertIsNone(self.book.toggle('lee', first, 'a', False))                      # 남의 것은 고치지 못한다
        self.assertTrue(self.save('lee', checklist_id=first, title='x', items=[{'text': 'y'}]).is_error)

    def test_each_account_keeps_twenty_and_finished_ones_go_first(self):
        made = []
        for number in range(cards.MAX_CHECKLISTS):
            made.append(json.loads(self.save(title=f'공고 {number}', items=[{'text': '서류', 'done': number == 5}]).text)['checklist_id'])
        self.save('lee', title='남의 것', items=[{'text': '서류'}])
        self.save(title='공고 20', items=[{'text': '서류'}])
        kept = {entry['id'] for entry in self.book.list('kim')}
        self.assertEqual((len(kept), made[5] in kept, made[0] in kept), (20, False, True))          # 다 끝낸 것부터
        self.save(title='공고 21', items=[{'text': '서류'}])
        kept = {entry['id'] for entry in self.book.list('kim')}
        self.assertEqual((len(kept), made[0] in kept, made[1] in kept, len(self.book.list('lee'))), (20, False, True, 1))   # 없으면 가장 오래 손대지 않은 것

    def test_the_note_lists_open_ones_and_forget_clears_one_account(self):
        self.save(title='끝난 것', items=[{'text': 'a', 'done': True}])
        self.save(title='진행 중', due='2026-11-20', items=[{'text': f'서류 {number}'} for number in range(8)],
                  schedule=[{'date': '2026-11-01', 'text': '지난 일'}, {'date': '2026-12-03', 'text': '설명회'}])
        self.save('lee', title='남의 것', items=[{'text': 'a'}])
        note = self.book.note('kim', date(2026, 11, 30))
        self.assertNotIn('끝난 것', note)
        self.assertIn('"진행 중" · 마감 2026-11-20 (지남) · 0/8 완료\n  남은 것: 서류 0, 서류 1, 서류 2, 서류 3, 서류 4, 서류 5 외 2개\n  다가오는 일정: 2026-12-03 설명회', note)
        self.assertEqual(self.book.note('nobody'), '')
        self.book.forget('kim')
        self.assertEqual((self.book.list('kim'), len(self.book.list('lee'))), ([], 1))


if __name__ == '__main__':
    unittest.main()
