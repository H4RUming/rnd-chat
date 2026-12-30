"""IRIS 공고: 진행 중 공고 검색에 합치기, 공고 번호 읽기, 출처 주소, 데일리 보고의 "곧 공고될 사업"."""
import asyncio
import json
import unittest

from chat import daily_iris, daily_money, localtools, sources, tables, tasks
from chat.tools import Hub, ToolResult, iris_merge


class FakeHub(Hub):
    def __init__(self, replies):
        super().__init__([])
        self.replies, self.calls = replies, []
        self.tools = {name: None for name in replies}

    async def _call(self, name, arguments):
        self.calls.append((name, arguments))
        return ToolResult(json.dumps(self.replies[name], ensure_ascii=False))


BIZINFO = {'total': 3, 'offset': 0, 'limit': 30, 'results': [{'notice_id': 'PBLN_000000000000001', 'title': 'AX 사업'},
                                                             {'notice_id': 'PBLN_000000000000002', 'title': '수출 사업'}]}
IRIS = {'total': 1, 'results': [{'notice_id': 'IRIS_025137', 'title': 'AX 사업(응용)', 'source': 'IRIS', 'overview_available': True,
                                 'same_notice_on_bizinfo': ['PBLN_000000000000001']}]}


class IrisTests(unittest.TestCase):
    def test_merge_keeps_iris_and_drops_its_bizinfo_twin(self):
        merged = iris_merge(json.loads(json.dumps(BIZINFO)), IRIS, 0)
        self.assertEqual([hit['notice_id'] for hit in merged['results']], ['PBLN_000000000000002', 'IRIS_025137'])
        self.assertEqual(merged['results'][0]['source'], '기업마당')
        self.assertIn('ancmId=025137', merged['results'][1]['url'])
        self.assertEqual(merged['total'], 3)                      # 3 - 짝 1 + IRIS 1
        self.assertEqual(merged['sources'], {'기업마당': 2, 'IRIS': 1, 'same_notice_shown_once': 1})
        later = iris_merge(json.loads(json.dumps(BIZINFO)), IRIS, 30)          # 다음 쪽에는 IRIS 를 다시 싣지 않는다
        self.assertEqual([hit['notice_id'] for hit in later['results']], ['PBLN_000000000000002'])
        self.assertEqual(iris_merge(BIZINFO, {}, 0), BIZINFO)
        swapped = iris_merge(json.loads(json.dumps(BIZINFO)), {'total': 0, 'results': []}, 0, IRIS)      # IRIS 쪽이 검색어로 안 찾혀도 짝이면 바꿔 싣는다
        self.assertEqual([hit['notice_id'] for hit in swapped['results']], ['IRIS_025137', 'PBLN_000000000000002'])
        self.assertEqual(swapped['total'], 3)
        # IRIS 가 기업마당 공고 하나를 세부 공고 둘로 나눴으면 그 자리에 둘 다 싣는다
        split = {'total': 0, 'results': [dict(IRIS['results'][0]), dict(IRIS['results'][0], notice_id='IRIS_025138', title='AX 사업(공정)')]}
        both = iris_merge(json.loads(json.dumps(BIZINFO)), {'total': 0, 'results': []}, 0, split)
        self.assertEqual([hit['notice_id'] for hit in both['results']], ['IRIS_025137', 'IRIS_025138', 'PBLN_000000000000002'])
        self.assertEqual(both['sources'], {'기업마당': 2, 'IRIS': 2, 'same_notice_shown_once': 1})
        # 첫 쪽 끝에 싣는 IRIS 공고는 limit 건까지, 나머지는 건수로 알린다
        many = {'total': 3, 'results': [{'notice_id': f'IRIS_00000{n}', 'title': f'공고 {n}'} for n in range(3)]}
        capped = iris_merge(json.loads(json.dumps(BIZINFO)), many, 0, None, limit=1)
        self.assertEqual([hit['notice_id'] for hit in capped['results']][-1:], ['IRIS_000000'])
        self.assertEqual((len(capped['results']), capped['iris_not_shown']), (3, 2))

    def test_hub_merges_and_routes(self):
        hub = FakeHub({'search_notices': BIZINFO, 'search_history': IRIS, 'get_history_notice': {'notice_id': 'IRIS_025137'},
                       'read_history_document': {}, 'get_notice': {}})
        found = json.loads(asyncio.run(hub.call('search_notices', {'query': 'AX|인공지능', 'region': '경남,전국'})).text)
        self.assertEqual(found['total'], 3)
        name, arguments = hub.calls[1]
        self.assertEqual(hub.calls[2][1]['source'], 'iris')                  # 짝 목록
        self.assertEqual(name, 'search_history')
        self.assertEqual(arguments['query_text'], 'AX|인공지능')
        self.assertEqual((arguments['source'], arguments['status'], arguments['region']), ('iris', '진행중', '경남,전국'))
        asyncio.run(hub.call('search_notices', {'status': '미수집'}))          # 수집 상태로 거른 검색에는 섞지 않는다
        self.assertEqual(hub.calls[-1][0], 'search_notices')
        asyncio.run(hub.call('get_notice', {'notice_id': 'IRIS_025137'}))
        self.assertEqual(hub.calls[-1], ('get_history_notice', {'notice_id': 'IRIS_025137'}))
        asyncio.run(hub.call('read_document', {'notice_id': 'IRIS_025137', 'attachment_id': 'F1'}))
        self.assertEqual(hub.calls[-1], ('read_history_document', {'notice_id': 'IRIS_025137', 'document_id': 'F1'}))

    def test_notice_ids(self):
        self.assertEqual(daily_money.NOTICE_IDS.search('https://www.iris.go.kr/contents/retrieveBsnsAncmView.do?ancmId=025137')[0], 'IRIS_025137')
        self.assertEqual(daily_money.NOTICE_IDS.findall('IRIS_025137, PBLN_000000000128296'), ['IRIS_025137', 'PBLN_000000000128296'])
        self.assertIsNone(daily_money.NOTICE_IDS.search('https://example.com/?ancmId=1234'))
        self.assertEqual(localtools.notice_id('iris_025137'), 'IRIS_025137')
        self.assertEqual(localtools.notice_id('127876'), 'PBLN_000000000127876')
        self.assertEqual(sources._address({'notice_id': 'IRIS_025137'}), sources.IRIS_NOTICE.format('025137'))
        self.assertEqual(sources._site(sources.IRIS_NOTICE.format('1')), 'IRIS')

    def test_upcoming_section(self):
        previews = [{'title': 'AI 반도체 사업', 'ministry': '과학기술정보통신부', 'agency': '정보통신기획평가원', 'expected_call': '전년도 12월',
                     'budget_per_project_min_won': 900000000, 'budget_per_project_max_won': 1200000000, 'period': '중기 33~45개월'}]
        self.assertEqual(daily_iris.upcoming_lines(previews), ['- AI 반도체 사업 · 과학기술정보통신부/정보통신기획평가원 · 공고 예정 전년도 12월 · '
                                                          '과제당 9억~12억 원 · 지원 기간 중기 33~45개월'])
        hub = FakeHub({'upcoming_rnd': {'previews': {'total': 1, 'results': previews}}})
        section = asyncio.run(daily_iris.upcoming_section(hub, ['AI', '반도체'], '', '2026-12-11'))
        self.assertIn('**곧 공고될 사업**', section)
        self.assertEqual(hub.calls[0][1]['query_text'], 'AI|반도체')
        self.assertEqual(hub.calls[0][1]['posted_from'], '2026-11-27')
        self.assertEqual(asyncio.run(daily_iris.upcoming_section(hub, [], '', '2026-12-11')), '')        # 관심 분야가 없으면 싣지 않는다
        report = '**새 공고**\n\n없음\n\n**챙길 일**\n\n- 서류'
        placed = daily_iris.with_upcoming(report, section)
        self.assertLess(placed.index('곧 공고될 사업'), placed.index('챙길 일'))
        self.assertEqual(tables.section_key('곧 공고될 사업'), '')            # 공고 표 부분으로 읽히지 않는다
        self.assertTrue(daily_iris.with_upcoming('**새 공고**\n\n없음', section).endswith('원 · 지원 기간 중기 33~45개월'))


    def test_daily_without_any_section_is_sent_back(self):
        loose = '- 이번 주 마감 2건은 확인이 필요합니다.\n- 양자 과제는 1건입니다.'
        self.assertEqual(tasks.missing_sections(loose), [])                    # 보통 답에는 묻지 않는다
        self.assertEqual(tasks.missing_sections(loose, report=True), ['새 공고', '이번 주 마감', '지금 신청할 수 있는 공고', '접수 예정'])
        self.assertEqual(tasks.missing_sections(tasks.QUIET, report=True), [])


if __name__ == '__main__':
    unittest.main()
