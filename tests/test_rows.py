"""데일리 보고: 에이전트는 고르기만 하고, 공고마다 칸을 동시에 써서 코드가 표로 조립한다(rows)."""
import asyncio
import json
import re
import unittest
from types import SimpleNamespace

from chat import daily_report, interests, rows, tasks
from chat.tools import ToolResult

DAY = '2026-12-09'


def source(n, title, start='2026-12-01', end='2026-12-31', web=False):
    url = f'https://example.com/{n}' if web else f'https://www.bizinfo.go.kr/x?pblancId=PBLN_{n:015d}'
    return {'n': n, 'url': url, 'title': title, 'facts': [['지역', '지역 지정 없음'], ['접수', f'{start} ~ {end}']], 'snippet': f'{title} 소개'}


class Hub:
    tools = {'get_history_requirements': object()}

    END = {'PBLN_000000000000001': '2026-12-12'}          # [1]은 이번 주 마감

    def __init__(self):
        self.calls = []

    async def call(self, name, arguments):
        self.calls.append(arguments['notice_ids'])
        return ToolResult(json.dumps({'results': [{'notice_id': key, 'title': f'공고 {int(key[5:])}', 'region': '전국', 'application_end': self.END.get(key, '2026-12-31'),
                                                   'overview': f'공고 {int(key[5:])} 개요', 'eligibility': ['중소기업'], 'support': ['컨설팅']}
                                                  for key in arguments['notice_ids']]}, ensure_ascii=False))


class CellLlm:
    """칸 쓰기 프롬프트에는 발췌의 제목으로 JSON 을 답하는 가짜 모델. 받은 프롬프트를 기록한다."""
    settings = SimpleNamespace(parallel=3)

    def __init__(self, verdicts=None):
        self.prompts, self.verdicts, self.running, self.peak = [], verdicts or {}, 0, 0

    async def complete(self, messages, tools=None, on_text=None, thinking=None, max_tokens=None):
        self.running += 1
        self.peak = max(self.peak, self.running)
        await asyncio.sleep(0.01)
        self.running -= 1
        prompt = messages[0]['content']
        self.prompts.append(prompt)
        title = re.search(r'"title": "([^"]+)"', prompt)[1]
        verdict = self.verdicts.get(title, '가능 — 중소기업 대상, 법인 중소기업으로 충족')
        return {'content': json.dumps({'지역': '전국', '사업 내용': f'{title} 내용. 컨설팅을 받는다.', '준비할 것': '사업계획서', '내 조건': verdict},
                                      ensure_ascii=False), 'tool_calls': [], 'finish_reason': 'stop', 'usage': {}}


SELECTION = '\n'.join(['고른 메모(버림)', '**대화에서 찾던 공고**', "- [3] 12-05 '의료 AI' 질문", '', '**이번 주 마감**', '- [1]', '- [3]', '',
                       '**새 공고**', *[f'- [{n}]' for n in range(10, 20)], '', '**지금 신청할 수 있는 공고**', '없음', '', '**접수 예정**', '- [5]', '- [99]', '',
                       '**챙길 일**', '- 체크리스트 2건 남음'])
SOURCES = [source(n, f'공고 {n}', *(('2027-01-05', '2027-01-30') if n == 5 else ())) for n in (1, 3, 5, *range(10, 20))]   # [5]는 접수 예정


class SelectionTests(unittest.TestCase):
    def test_selection_is_recognised_and_parsed(self):
        self.assertTrue(rows.is_selection(SELECTION))
        self.assertFalse(rows.is_selection('- [1] 공고'))                       # 부분 제목이 없다
        table = '**새 공고**\n\n' + tasks.NOTICE_HEADER + '\n|' + '---|' * 7 + '\n| 가 [1] | 전국 | 2026-12-31 | a | b | c | 가능 |'
        self.assertFalse(rows.is_selection(table + '\n- [2]'))
        parts = rows.parse(SELECTION)
        self.assertEqual([part['key'] for part in parts], ['대화', '마감', '새 공고', '접수 중', '예정', ''])
        self.assertEqual(parts[0]['picks'], [(3, "12-05 '의료 AI' 질문")])
        self.assertEqual(parts[-1]['text'], ['- 체크리스트 2건 남음'])


class BuildTests(unittest.TestCase):
    def build(self, llm, local=None):
        local = local or SimpleNamespace(hub=Hub(), profile=lambda: None)
        return asyncio.run(rows.build(SELECTION, SOURCES, local, DAY, llm, ['인공지능']))

    def test_rows_are_written_per_notice_in_parallel_and_assembled(self):
        llm = CellLlm()
        report, excerpts, money = self.build(llm)
        lines = report.split('\n')
        self.assertEqual(lines[0], '새 공고 10건 · 이번 주 마감 1건 · 대화에서 찾던 공고 1건 · 접수 예정 1건')
        self.assertIn("| 공고 3 [3] | 전국 | 2026-12-31 | 공고 3 내용. 컨설팅을 받는다. | 공고문 확인 | 사업계획서 | 가능 — 중소기업 대상, 법인 중소기업으로 충족 | 12-05 '의료 AI' 질문 |", lines)
        self.assertIn(tasks.NOTICE_HEADER + ' 찾던 이유 |', lines)
        self.assertEqual(sum(line.startswith('| 공고 3 [3]') for line in lines), 1)           # 한 공고는 한 부분에만
        self.assertIn('그 밖에 3건: [17] [18] [19]', lines)                                 # 7건 넘는 것은 번호로
        self.assertNotIn('[99]', report)                                                  # 출처에 없는 번호는 버린다
        self.assertIn('**지금 신청할 수 있는 공고**\n\n없음', report)
        self.assertIn('**챙길 일**\n\n- 체크리스트 2건 남음', report)
        self.assertNotIn('고른 메모', report)
        heads = [line for line in lines if line.startswith('**')]                     # 모델이 옛 차례로 골라도 새 공고가 맨 위
        self.assertEqual(heads[:3], ['**새 공고**', '**이번 주 마감**', '**대화에서 찾던 공고**'])
        self.assertEqual(len(llm.prompts), 10)                                            # 표에 싣는 10건만 쓴다(그 밖에 3건은 쓰지 않는다)
        self.assertLessEqual(llm.peak, 3)                                                 # 설정한 수만큼만 동시에
        self.assertGreater(llm.peak, 1)
        self.assertEqual(set(excerpts), {f'PBLN_{n:015d}' for n in (1, 3, 5, *range(10, 17))})
        self.assertEqual(money, {})

    def test_profile_and_rules_go_into_each_prompt(self):
        company = interests.clean_company({'places': [{'region': '대구', 'city': '북구'}], 'applicant': '법인 중소기업'}, strict=False)
        llm = CellLlm()
        self.build(llm, SimpleNamespace(hub=Hub(), profile=lambda: company))
        self.assertIn('대구', llm.prompts[0])
        self.assertIn('준비할 것: 신청할 때 내거나', llm.prompts[0])
        llm = CellLlm()
        self.build(llm)
        self.assertIn(rows.NO_PROFILE, llm.prompts[0])

    def test_prefetch_starts_when_the_agent_reads_excerpts_and_drops_unchosen(self):
        async def go():
            llm, hub = CellLlm(), Hub()
            prefetch = rows.Prefetch(llm, hub, lambda: None, [], DAY)
            prefetch.seen(json.dumps({'results': [{'notice_id': f'PBLN_{n:015d}'} for n in (1, 3, 77)]}))
            await asyncio.sleep(0.2)
            started = len(llm.prompts)
            local = SimpleNamespace(hub=hub, profile=lambda: None, prefetch=prefetch)
            report, _, _ = await rows.build(SELECTION, SOURCES, local, DAY, llm, [])
            return started, llm, report
        started, llm, report = asyncio.run(go())
        self.assertEqual(started, 3)                                                       # 고르기 전에 이미 썼다
        self.assertEqual(sum('"title": "공고 1"' in prompt for prompt in llm.prompts), 1)   # 다시 쓰지 않는다
        self.assertIn('| 공고 1 [1] |', report)

    def test_chores_section_is_dropped_when_nothing_is_tracked(self):
        report, _, _ = self.build(CellLlm(), SimpleNamespace(hub=Hub(), profile=lambda: None, chores=False))
        self.assertNotIn('챙길 일', report)
        self.assertTrue(report.rstrip().endswith('없음') or report.rstrip().endswith('|'))
        order = tasks.daily_instruction({'title': 'x', 'what': 'x'}, DAY)
        self.assertIn('이 부분은 쓰지 않습니다', order)
        order = tasks.daily_instruction({'title': 'x', 'what': 'x'}, DAY, checklists=[{'title': '서류', 'done': 1, 'total': 3}])
        self.assertIn('오늘 짚을 것', order)

    def test_unparsable_cells_fall_back_to_unknown(self):
        class Broken(CellLlm):
            async def complete(self, messages, **kwargs):
                return {'content': '모르겠습니다', 'tool_calls': [], 'finish_reason': 'stop', 'usage': {}}
        report, _, _ = self.build(Broken())
        self.assertIn('| 공고 1 [1] | 전국 | 2026-12-12 | 공고문 확인 | 공고문 확인 | 공고문 확인 | 확인 필요 — 신청 자격 공고문 확인 |', report)

    def test_settle_report_assembles_and_then_checks_as_before(self):
        llm = CellLlm({'공고 11': '불가 — 창원 소재 기업만'})
        local = SimpleNamespace(hub=Hub(), profile=lambda: interests.clean_company({'places': [{'region': '대구', 'city': '북구'}], 'applicant': '법인 중소기업'}, strict=False))
        report = asyncio.run(daily_report.settle_report(SELECTION, SOURCES, local, DAY, llm, ['인공지능']))
        self.assertNotIn('공고 11 [11]', report)                                           # 불가는 뺀다
        self.assertTrue(report.startswith('새 공고 9건 · 이번 주 마감 1건 · 대화에서 찾던 공고 1건 · 접수 예정 1건'))

    def test_rest_drops_ineligible_notices_when_profile_is_set(self):
        class RegionHub(Hub):
            async def call(self, name, arguments):
                self.calls.append(arguments['notice_ids'])
                rows_out = []
                for key in arguments['notice_ids']:
                    num = int(key[5:])
                    if num == 18:
                        rows_out.append({'notice_id': key, 'title': f'공고 {num}', 'region': '부산', 'application_end': '2026-12-31',
                                         'overview': '부산 전용', 'eligibility': ['부산 소재 중소기업'], 'support': ['컨설팅']})
                    elif num == 19:
                        rows_out.append({'notice_id': key, 'title': f'공고 {num}', 'region': '전국', 'application_end': '2026-12-31',
                                         'overview': '예비창업자 전용', 'eligibility': ['예비창업자 전용'], 'support': ['컨설팅']})
                    else:
                        rows_out.append({'notice_id': key, 'title': f'공고 {num}', 'region': '전국', 'application_end': self.END.get(key, '2026-12-31'),
                                         'overview': f'공고 {num} 개요', 'eligibility': ['중소기업'], 'support': ['컨설팅']})
                return ToolResult(json.dumps({'results': rows_out}, ensure_ascii=False))

        company = interests.clean_company({'places': [{'region': '대구', 'city': '북구'}], 'applicant': '법인 중소기업'}, strict=False)
        local = SimpleNamespace(hub=RegionHub(), profile=lambda: company)
        report = asyncio.run(daily_report.settle_report(SELECTION, SOURCES, local, DAY, CellLlm(), ['인공지능']))
        self.assertIn('그 밖에 1건: [17]', report)
        self.assertNotIn('[18]', report)
        self.assertNotIn('[19]', report)
        self.assertTrue(report.startswith('새 공고 8건 · 이번 주 마감 1건 · 대화에서 찾던 공고 1건 · 접수 예정 1건'))


if __name__ == '__main__':
    unittest.main()


class SharedGateTests(unittest.TestCase):
    def test_two_dailies_share_one_pool(self):
        async def go():
            llm = CellLlm()                                  # parallel=3
            local = lambda: SimpleNamespace(hub=Hub(), profile=lambda: None)
            await asyncio.gather(rows.build(SELECTION, SOURCES, local(), DAY, llm, []), rows.build(SELECTION, SOURCES, local(), DAY, llm, []))
            return llm
        llm = asyncio.run(go())
        self.assertEqual(len(llm.prompts), 20)
        self.assertLessEqual(llm.peak, 3)


class CellLanguageTests(unittest.TestCase):
    def test_cells_with_foreign_words_are_asked_again(self):
        class Twice:
            def __init__(self):
                self.calls = []

            async def complete(self, messages, max_tokens=None, **_):
                self.calls.append(messages)
                mixed = len(self.calls) == 1
                body = {'지역': '대구', '사업 내용': '시제품 제작 지원' + (' omit합니다' if mixed else ''), '준비할 것': '사업계획서', '내 조건': '가능 — 대구 소재'}
                return {'content': json.dumps(body, ensure_ascii=False), 'usage': {}}
        llm = Twice()
        cells = asyncio.run(rows.write_cells(llm, {'title': '가'}, '', [], '2026-12-09'))
        self.assertEqual(cells['사업 내용'], '시제품 제작 지원')
        self.assertIn('omit합니다', llm.calls[1][-1]['content'])


class ReviewFixTests(unittest.TestCase):
    def test_separator_line_or_checklist_table_does_not_hide_a_selection(self):
        selection = '\n'.join(['**이번 주 마감**', '- [3] 이유', '', '---', '', '**새 공고**', '없음', '', '**지금 신청할 수 있는 공고**', '- [5]', '',
                               '**접수 예정**', '없음', '', '**챙길 일**', '| 할 일 | 기한 |', '|---|---|', '| 서류 | 12-20 |'])
        self.assertTrue(rows.is_selection(selection))
        self.assertFalse(rows.is_selection('**이번 주 마감**\n- [3]\n\n| 공고명 | 마감 |\n|---|---|\n| 가 [3] | 12-20 |'))

    def test_cancel_stops_unfinished_prefetch_work(self):
        async def go():
            prefetch = rows.Prefetch(object(), None, lambda: None, [], DAY)
            slow = asyncio.ensure_future(asyncio.sleep(60))
            prefetch.cells['PBLN_1'] = slow
            prefetch.cancel()
            await asyncio.sleep(0)
            return slow.cancelled()
        self.assertTrue(asyncio.run(go()))


class ResectionTests(unittest.TestCase):
    def test_sections_follow_the_start_date_from_the_notice_excerpt(self):
        url = 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId=PBLN_00000000000000'
        sections = [{'key': '접수 중', 'title': '지금 신청할 수 있는 공고', 'picks': [(1, '')], 'text': []},
                    {'key': '예정', 'title': '접수 예정', 'picks': [(2, ''), (3, '')], 'text': []}]
        items = {1: {'n': 1, 'url': url + '1', 'facts': [['접수', '2027-01-05 ~ 2027-01-30']]},
                 2: {'n': 2, 'url': url + '2', 'facts': [['접수', '2027-02-28']]},           # 출처에는 마감일만(상시 접수)
                 3: {'n': 3, 'url': url + '3', 'facts': [['접수', '2027-01-10 ~ 2027-02-10']]}}
        excerpts = {'PBLN_000000000000002': {'application_start': '2026-06-25', 'application_end': '2027-02-28'}}
        rows._resection(sections, items, excerpts, '2026-12-09')
        self.assertEqual([sections[0]['picks'], sections[1]['picks']], [[(2, '')], [(3, ''), (1, '')]])

    def test_started_notice_leaves_upcoming_even_without_an_open_section(self):
        url = 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId=PBLN_00000000000000'
        sections = [{'key': '마감', 'title': '이번 주 마감', 'picks': [], 'text': []},
                    {'key': '예정', 'title': '접수 예정', 'picks': [(1, ''), (2, '')], 'text': []}]
        items = {1: {'n': 1, 'url': url + '1', 'facts': [['접수', '2026-12-01 ~ 2027-01-30']]},
                 2: {'n': 2, 'url': url + '2', 'facts': [['접수', '2027-01-05 ~ 2027-01-30']]}}
        rows._resection(sections, items, {}, '2026-12-11')
        self.assertEqual([(section['key'], section['picks']) for section in sections], [('마감', []), ('접수 중', [(1, '')]), ('예정', [(2, '')])])

    def test_this_week_keeps_only_deadlines_within_six_days(self):
        url = 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId=PBLN_00000000000000'
        sections = [{'key': '마감', 'title': '이번 주 마감', 'picks': [(1, ''), (2, ''), (3, ''), (4, '')], 'text': []},
                    {'key': '새 공고', 'title': '새 공고', 'picks': [], 'text': []},
                    {'key': '', 'title': '챙길 일', 'picks': [], 'text': ['- 없음']}]
        items = {1: {'n': 1, 'url': url + '1', 'facts': [['접수', '2026-11-20 ~ 2026-12-17']]},     # 6일 뒤: 남는다
                 2: {'n': 2, 'url': url + '2', 'facts': [['접수', '2026-12-12 ~ 2026-12-18']]},     # 7일 뒤·내일 시작: 접수 예정으로
                 3: {'n': 3, 'url': url + '3', 'facts': [['접수', '2026-11-20 ~ 2026-12-15']]},     # 발췌의 마감일이 앞선다
                 4: {'n': 4, 'url': url + '4', 'facts': [['접수', '2026-12-01 ~ 2026-12-11']]}}      # 오늘 마감: 남는다
        excerpts = {'PBLN_000000000000003': {'application_end': '2027-01-09'}}
        rows._resection(sections, items, excerpts, '2026-12-11')
        self.assertEqual([section['key'] for section in sections], ['마감', '새 공고', '접수 중', '예정', ''])
        self.assertEqual(sections[0]['picks'], [(1, ''), (4, '')])
        self.assertEqual([sections[2]['picks'], sections[3]['picks']], [[(3, '')], [(2, '')]])

    def test_urgent_chat_pick_is_promoted_to_this_week(self):
        url = 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId=PBLN_00000000000000'
        sections = [{'key': '대화', 'title': '대화에서 찾던 공고', 'picks': [(1, "12-20 'AI' 질문"), (2, "12-20 '의료' 질문")], 'text': []}]
        items = {1: {'n': 1, 'url': url + '1', 'facts': [['접수', '2026-12-01 ~ 2026-12-31']]},
                 2: {'n': 2, 'url': url + '2', 'facts': [['접수', '2026-12-01 ~ 2027-01-20']]}}
        rows._resection(sections, items, {}, '2026-12-30')
        self.assertEqual([(section['key'], section['picks']) for section in sections],
                         [('마감', [(1, "12-20 'AI' 질문")]), ('대화', [(2, "12-20 '의료' 질문")])])

    def test_far_deadline_in_both_closing_and_chat_stays_in_chat_with_reason(self):
        url = 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId=PBLN_00000000000000'
        selection = '\n'.join(['**이번 주 마감**', '- [3]', '', '**대화에서 찾던 공고**', "- [3] 12-05 '의료 AI' 질문", '',
                               '**새 공고**', '없음', '', '**지금 신청할 수 있는 공고**', '없음', '', '**접수 예정**', '없음'])
        items = [source(3, '공고 3', '2026-12-01', '2026-12-31')]
        local = SimpleNamespace(hub=Hub(), profile=lambda: None)
        report, _, _ = asyncio.run(rows.build(selection, items, local, DAY, CellLlm(), []))
        self.assertIn("**대화에서 찾던 공고**\n\n| 공고명 |", report)
        self.assertIn("12-05 '의료 AI' 질문", report)
        self.assertIn('**이번 주 마감**\n\n없음', report)
