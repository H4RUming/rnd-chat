"""데일리 보고의 IRIS 인터넷 공시 칸: 코드가 자료 칸 그대로 쓰고, 새 공고 바로 뒤에 넣고, 메일 제목에 건수를 단다."""
import asyncio
import json
import unittest

from starlette.testclient import TestClient

from chat import auth, daily_iris, tasks, web
from chat.settings import Agent, Llm, Settings


class Result:
    def __init__(self, value):
        self.text, self.is_error = json.dumps(value, ensure_ascii=False), False


class Hub:
    tools = {'iris_rfp_notices': {}}

    def __init__(self, notices, hits):
        self.notices, self.hits, self.calls = notices, hits, []

    async def call(self, name, arguments):
        self.calls.append(arguments)
        return Result({'total': len(self.notices), 'results': self.hits if arguments.get('query_text') else self.notices})


NOTICE = {'pblntf_id': '0000377', 'title': '2027년도 농림축산식품 RFP 사전공시', 'agency': '농림식품기술기획평가원', 'task_count': 23,
          'total_amount_won': 25_000_000_000, 'opinion_start': '2026-12-08 11:00', 'opinion_end': '2026-12-18 23:59', 'manager': '홍길동'}
REPORT = '요약 한 줄\n\n**새 공고**\n\n| 공고 | 마감 |\n|---|---|\n| 가 | 12-20 |\n\n**이번 주 마감**\n\n| 공고 | 마감 |\n|---|---|\n| 나 | 12-18 |\n'


class PblntfSectionTests(unittest.TestCase):
    def test_section_lists_all_new_and_marks_topic_tasks(self):
        hub = Hub([NOTICE], [dict(NOTICE, tasks=[{'name': '무인 자율 노지농업'}])])
        section, ids = asyncio.run(daily_iris.pblntf_section(hub, ['자율주행'], '2026-12-15', '2026-12-16'))
        self.assertEqual(ids, ['0000377'])
        self.assertEqual(asyncio.run(daily_iris.pblntf_section(hub, [], '2026-12-15', '2026-12-17', seen=ids)), ('', []))
        self.assertIn('**새 IRIS 인터넷 공시**', section)
        self.assertIn('[2027년도 농림축산식품 RFP 사전공시](/rfp/0000377) · 농림식품기술기획평가원 · 과제 23개(정부지원금 합 250억 원) · '
                      '의견 접수 12-08 11:00~12-18 23:59 · 담당 홍길동 · 관심 분야 과제: 무인 자율 노지농업', section)
        self.assertEqual(hub.calls[0]['new_since'], '2026-12-15')
        self.assertEqual(asyncio.run(daily_iris.pblntf_section(Hub([], []), [], '', '2026-12-16')), ('', []))

    def test_open_section_matches_interests_and_sits_under_new(self):
        """관심 분야에 맞고 의견 접수 중인 공시: 새 공시 바로 아래, 새 공시에 실은 것·끝난 것·내려간 것은 빼고, 먼저 끝나는 것부터."""
        late = dict(NOTICE, pblntf_id='0000380', title='늦게 끝나는 공시', opinion_end='2026-12-30 18:00', tasks_matched=1, tasks=[{'name': '자율주행 농기계'}])
        soon = dict(NOTICE, pblntf_id='0000381', title='먼저 끝나는 공시', opinion_end='2026-12-17 18:00')
        over = dict(NOTICE, pblntf_id='0000382', title='끝난 공시', opinion_end='2026-12-10 18:00')
        down = dict(NOTICE, pblntf_id='0000383', title='내려간 공시', still_posted=False)
        hub = Hub([], [late, soon, over, down, NOTICE])
        section = asyncio.run(daily_iris.pblntf_open_section(hub, ['자율주행', '농업'], '2026-12-16', ['0000377']))
        self.assertEqual(hub.calls[0], {'state': 'open', 'query_text': '자율주행|농업', 'limit': 100})
        self.assertIn(f'**{daily_iris.PBLNTF_OPEN_TITLE}**', section)
        self.assertLess(section.index('먼저 끝나는 공시'), section.index('늦게 끝나는 공시'))
        self.assertIn('관심 분야 과제: 자율주행 농기계', section)
        for absent in ('끝난 공시', '내려간 공시', '0000377'):
            self.assertNotIn(absent, section)
        self.assertEqual(asyncio.run(daily_iris.pblntf_open_section(hub, [], '2026-12-16')), '')      # 관심 분야가 없으면 싣지 않는다
        fresh, _ = asyncio.run(daily_iris.pblntf_section(Hub([NOTICE], []), [], '', '2026-12-16'))
        report = daily_iris.with_pblntf(REPORT, fresh + '\n' + section)
        self.assertLess(report.index('**새 IRIS 인터넷 공시**'), report.index(daily_iris.PBLNTF_OPEN_TITLE))
        self.assertLess(report.index(daily_iris.PBLNTF_OPEN_TITLE), report.index('**새 공고**'))
        self.assertEqual((daily_iris.pblntf_count(report), daily_iris.pblntf_count(report, daily_iris.PBLNTF_OPEN_TITLE)), (1, 2))      # 제목의 "새 공시" 건수에 섞이지 않는다
        from chat import mailer
        page, plain = mailer.render(report, [], '데일리 보고', 'https://app.test', day='2026-12-16', kind=tasks.DAILY)
        self.assertIn('새 인터넷 공시 1 · 관심 공시 접수 중 2 · 새 공고 1', plain)
        self.assertIn('href="https://app.test/rfp/0000381"', page)
        self.assertNotIn('<li', page)

    def test_interest_group_colors_and_legend(self):
        """관심 분야 한 칸: 공시 바로 뒤에 지금 신청할 수 있는 공고, 메일은 색(왼쪽 띠·이름표)으로 나누고 색 설명을 단다."""
        from chat import mailer
        waiting = asyncio.run(daily_iris.pblntf_open_section(Hub([], [NOTICE]), ['농업'], '2026-12-16'))
        base = REPORT + '\n**지금 신청할 수 있는 공고**\n\n| 공고 | 마감 |\n|---|---|\n| 다 | 12-30 |\n\n**챙길 일**\n\n- 라\n'
        report = daily_iris.with_interest(daily_iris.with_pblntf(base, waiting))
        order = [report.index(mark) for mark in (daily_iris.PBLNTF_OPEN_TITLE, '**지금 신청할 수 있는 공고**', '**새 공고**', '**이번 주 마감**', '**챙길 일**')]
        self.assertEqual(order, sorted(order))
        self.assertEqual(report.count('**지금 신청할 수 있는 공고**'), 1)
        self.assertEqual(tasks.tally(report), tasks.tally(base))                    # 공시 부분이 공고 수에 섞이지 않는다
        self.assertEqual(daily_iris.with_interest('부분 없는 글'), '부분 없는 글')
        alone = daily_iris.with_interest(base)                                          # 공시가 없어도 맨 앞 부분 자리로
        self.assertLess(alone.index('**지금 신청할 수 있는 공고**'), alone.index('**새 공고**'))
        page, plain = mailer.render(report, [], '데일리 보고', 'https://app.test', day='2026-12-16', kind=tasks.DAILY)
        self.assertEqual(page.count('>관심 분야</h2>'), 1)
        self.assertNotIn('지금 신청할 수 있는 공고</h2>', page)
        for label, color, note in mailer.TONES.values():
            self.assertIn(f'border-left:4px solid {color}', page)
            self.assertIn(f'[{label}] {note}', plain)                                # 색이 뜻하는 것
        self.assertIn('[R&D 공고] 다', plain)
        self.assertEqual(page.count('border-left:4px solid'), 2)                    # 다른 부분의 카드는 색 없이
        empty = daily_iris.with_interest(daily_iris.with_pblntf(REPORT + '\n**지금 신청할 수 있는 공고**\n\n없음\n', waiting))
        self.assertNotIn('없음', mailer.render(empty, [], '데일리 보고', 'https://app.test', day='2026-12-16', kind=tasks.DAILY)[1])

    def test_product_words(self):
        """주력 제품·기술 글에서 공시를 고르는 낱말: 적힌 글자 그대로, 흔한 말·한 글자·이미 있는 태그는 빼고."""
        self.assertEqual(daily_iris.product_words('AI 기반 수면무호흡 진단 SW'), ['AI', '수면무호흡', '진단'])
        self.assertEqual(daily_iris.product_words('식품용 포장재 제조'), ['식품', '포장재'])
        self.assertEqual(daily_iris.product_words('라이다 센서, 자율주행 플랫폼(3세대)', ['자율주행']), ['라이다', '센서', '3세대'])
        self.assertEqual(daily_iris.product_words(''), [])
        self.assertEqual(daily_iris.product_words(None), [])
        self.assertLessEqual(len(daily_iris.product_words('가나 다라 마바 사아 자차 카타 파하 거너 더러')), daily_iris.PRODUCT_WORDS)

    def test_placed_on_top_and_counted_in_subject(self):
        section, _ = asyncio.run(daily_iris.pblntf_section(Hub([NOTICE], []), [], '', '2026-12-16'))
        report = daily_iris.with_pblntf(REPORT, section)
        self.assertLess(report.index('**새 IRIS 인터넷 공시**'), report.index('**새 공고**'))      # 새 공시 > 새 공고 > 나머지
        self.assertLess(report.index('**새 공고**'), report.index('**이번 주 마감**'))
        self.assertTrue(report.startswith('요약 한 줄'))
        self.assertEqual(daily_iris.pblntf_count(report), 1)
        subject = tasks.subject({'title': '데일리 보고', 'kind': tasks.DAILY}, '2026-12-16', report)
        self.assertIn('새 인터넷 공시 1건 · 새 공고 1건', subject)
        from chat import mailer
        page, plain = mailer.render(report, [], '데일리 보고', 'https://app.test', day='2026-12-16', kind=tasks.DAILY)
        self.assertIn('새 인터넷 공시 1 · 새 공고 1 · 이번 주 마감 1', plain)
        self.assertIn('농림식품기술기획평가원 · 의견 접수 12월 8일 ~ 12월 18일 23:59 (D-2)', plain)      # 공시도 카드로
        self.assertIn('과제 23개 · 정부지원금 합 250억 원 · 담당 홍길동', plain)
        self.assertNotIn('<li', page)
        self.assertIn('href="https://app.test/rfp/0000377"', page)
        self.assertNotIn('](/rfp', page)
        self.assertNotIn('href', mailer._pblntf_card('[공시](/rfp/1) · 기관 · 과제 2개', tasks.date(2026, 12, 16))[0])
        self.assertIsNone(mailer._pblntf_card('그냥 글머리 줄', tasks.date(2026, 12, 16)))
        self.assertEqual(daily_iris.with_pblntf(REPORT, ''), REPORT)
        self.assertTrue(daily_iris.with_pblntf('새 소식 없음', section).endswith(section))



class RfpPageTests(unittest.TestCase):
    """우리 화면의 공시 목록·상세: 로그인해야 보이고, 자료 칸 그대로 싣고, 글은 이스케이프한다."""

    def setUp(self):
        self.item = dict(NOTICE, title='공시 <b>제목</b>', still_posted=True, posted_at='2026-12-08', guide='안내 글', inquiry='',
                         notice_files=[{'document_id': 1, 'kind': '공고 안내문', 'name': '안내.hwpx', 'downloaded': True, 'bytes': 2048}],
                         tasks=[{'name': '과제 가', 'amount_won': 5_750_000_000, 'months': 45,
                                 'files': [{'document_id': 2, 'kind': '과제 제안요구서(RFP)', 'name': 'RFP.hwpx', 'downloaded': False, 'bytes': 0}]}])

    def test_pages(self):
        from chat.web import rfp
        today = tasks.date(2026, 12, 16)
        page = rfp.list_page({'total': 1, 'results': [self.item], 'data_as_of': '2026-12-16 04:10'}, 'AI', 'open', 0, today)
        self.assertIn('href="/rfp/0000377"', page)
        self.assertIn('공시 &lt;b&gt;제목&lt;/b&gt;', page)
        self.assertIn('과제 23개 · 정부지원금 합 250억 원 · 담당 홍길동', page)
        self.assertIn('D-2', page)
        self.assertNotIn('style=', page)                       # CSP: 인라인 스타일 없이
        detail = rfp.detail_page(self.item, today)
        self.assertIn('href="/rfp/file/1"', detail)
        self.assertIn('57.5억 원', detail)
        self.assertIn('45개월', detail)
        self.assertIn('받는 중', detail)                        # 아직 못 받은 파일은 링크 없이
        self.assertNotIn('/rfp/file/2', detail)
        self.assertIn('IRIS에서 내려감', rfp.detail_page(dict(self.item, still_posted=False), today))


class RfpAddressTests(unittest.TestCase):
    """/rfp 주소: 없는 공시와 불러오지 못한 것을 구별해 말한다(불러오지 못한 것을 0건·없음이라고 하지 않는다)."""

    def setUp(self):
        self.hub = Hub([NOTICE], [])
        app = web.create_app(Settings(llm=Llm('http://llm.test/v1', 'hai'), agent=Agent(), servers=()), auth.Users([{'name': 'kim', 'password': 'plain-password'}]),
                             runner=object(), hub=self.hub)
        self.kim = TestClient(app, base_url='http://localhost', follow_redirects=False)
        self.kim.post('/login', data={'username': 'kim', 'password': 'plain-password'}, headers={'origin': 'http://localhost'})

    def test_found_missing_and_unreachable_are_told_apart(self):
        found = self.kim.get('/rfp')
        self.assertEqual((found.status_code, '1건' in found.text, NOTICE['title'] in found.text), (200, True, True))
        self.assertEqual((self.kim.get('/rfp/0000377').status_code, NOTICE['title'] in self.kim.get('/rfp/0000377').text), (200, True))
        self.hub.notices = []
        nothing, missing = self.kim.get('/rfp'), self.kim.get('/rfp/0000001')
        self.assertEqual((nothing.status_code, '맞는 공시가 없습니다' in nothing.text), (200, True))
        self.assertEqual((missing.status_code, '그런 공시가 없습니다' in missing.text), (404, True))

        async def down(name, arguments):
            result = Result({})
            result.is_error = True
            return result
        self.hub.call = down                                   # 자료 서버가 답하지 않는다
        for path in ('/rfp', '/rfp?q=AI', '/rfp/0000377'):
            page = self.kim.get(path)
            self.assertEqual((page.status_code, '불러오지 못했습니다' in page.text, '없습니다' in page.text, '0건' in page.text), (503, True, False, False), path)

    def test_rfp_http_client_is_reused_and_closed_on_lifespan_exit(self):
        import asyncio
        app = web.create_app(Settings(llm=Llm('http://llm.test/v1', 'hai'), agent=Agent(), servers=()),
                             auth.Users([{'name': 'kim', 'password': 'plain-password'}]), runner=object(), hub=self.hub)
        site = app.state.site

        async def check():
            async with app.router.lifespan_context(app):
                first = site.rfp_http()
                second = site.rfp_http()
                self.assertIs(first, second)
                self.assertFalse(first.is_closed)
            self.assertTrue(first.is_closed)

        asyncio.run(check())


if __name__ == '__main__':
    unittest.main()
