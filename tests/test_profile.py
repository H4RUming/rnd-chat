"""내 정보(기업 정보·관심 분야 태그), 검색 조건의 분야·기간, 판정 칸 바로잡기, update_profile, 태그와 데일리 보고의 주제."""
import asyncio
import json
import unittest
from datetime import date
from types import SimpleNamespace

from chat import agent, cards, conditions, interests, matching, tasks, tools
from test_agent import FakeHub, ScriptedLlm, call
from test_agent_main import API, ORIGIN, AgentMainTests

TODAY = date(2026, 12, 1)
OPEN = {'kind': 'open', 'from': '', 'to': ''}


class TagTests(unittest.TestCase):
    def test_tags_are_canonical_unique_and_capped(self):
        self.assertEqual(interests.clean_tags(['인공 지능', 'AI·SW', '생성형ai', '  드론  실증 ', '드론실증', '', 3, None, '제조·소부장']),
                         ['인공지능', '생성형 AI', '드론 실증', '3', '소재·부품·장비'])
        self.assertEqual(interests.clean_tags('바이오, 수소\n바이오'), ['바이오', '수소'])
        self.assertEqual(len(interests.clean_tags([f't{n}' for n in range(40)])), interests.MAX_TAGS)
        self.assertEqual(interests.clean_tags(['가' * 80]), ['가' * interests.TAG_CHARS])
        self.assertTrue(40 <= len(interests.TAXONOMY) <= 60)
        self.assertEqual(len(set(map(interests.same, interests.names()))), len(interests.TAXONOMY))      # 이름이 겹치지 않는다

    def test_query_words_come_from_the_taxonomy_or_the_tag_itself(self):
        self.assertEqual(interests.query_words('인공지능'), 'AI|인공지능|머신러닝|딥러닝')
        self.assertIn('UAM', interests.query_words('미래 모빌리티').split('|'))
        self.assertIn('자율주행', interests.query_words('미래모빌리티').split('|'))
        self.assertEqual(interests.query_words('양자 센서'), '양자 센서')                   # 목록에 없는 태그는 그대로


class CompanyTests(unittest.TestCase):
    def test_company_is_checked_against_allow_lists_and_ranges(self):
        company = interests.clean_company({'region': '강원', 'city': ' 춘천시 ', 'applicant': '법인 중소기업', 'founded': '2022년 3월', 'employees': '12',
                                           'revenue': '3.456', 'industry': '  소프트웨어   개발 ', 'certs': ['특허 보유', '벤처기업'], 'leader': ['여성'],
                                           'extra': 'x'}, today=TODAY)
        self.assertEqual(company, {'region': '강원', 'city': '춘천시', 'applicant': '법인 중소기업', 'founded': '2022-03', 'employees': 12, 'revenue': 3.46,
                                   'industry': '소프트웨어 개발', 'certs': ['벤처기업', '특허 보유'], 'leader': ['여성']})
        self.assertEqual(interests.clean_company({}, today=TODAY), interests.EMPTY)
        self.assertEqual(interests.clean_company({'certs': ['벤처기업', '없음']})['certs'], ['없음'])      # 없음은 다른 것과 함께 고를 수 없다
        self.assertEqual(interests.clean_company({'city': '춘천'})['city'], '')                           # 시도 없이 시군만은 두지 않는다
        for raw, field in (({'region': '화성'}, 'region'), ({'applicant': '대기업'}, 'applicant'), ({'founded': '2027-01-01'}, 'founded'),
                           ({'founded': '2022-13'}, 'founded'), ({'founded': '어제'}, 'founded'), ({'employees': -1}, 'employees'),
                           ({'employees': 1.5}, 'employees'), ({'employees': True}, 'employees'), ({'revenue': 'many'}, 'revenue'),
                           ({'revenue': 1e9}, 'revenue'), ({'certs': ['ISO']}, 'certs'), ({'leader': '노인'}, 'leader'), ({'certs': 3}, 'certs')):
            with self.assertRaises(interests.ProfileError) as caught:
                interests.clean_company(raw, today=TODAY)
            self.assertEqual(caught.exception.field, field, raw)
        loose = interests.clean_company({'region': '화성', 'founded': 'x', 'employees': -3, 'certs': ['ISO', '이노비즈']}, strict=False)
        self.assertEqual((loose['region'], loose['founded'], loose['employees'], loose['certs']), ('', '', None, ['이노비즈']))

    def test_old_applicant_condition_moves_into_the_company(self):
        self.assertEqual(interests.company_of({'conditions': {'applicant': '개인사업자'}})['applicant'], '개인사업자')
        self.assertEqual(interests.company_of({'conditions': {'applicant': '개인사업자'}, 'company': {'applicant': ''}})['applicant'], '')      # 한 번 옮긴 뒤에는 기업 정보가 우선
        self.assertEqual(interests.company_of({'conditions': {'applicant': '아무거나'}})['applicant'], '')

    def test_age_is_computed_from_the_founding_date(self):
        self.assertEqual(interests.age('2023-09', TODAY), (3, 3))
        self.assertEqual(interests.age('2023-09-15', date(2026, 12, 14)), (3, 2))
        self.assertEqual(interests.age('2023-09-15', date(2026, 9, 15)), (3, 0))
        self.assertEqual(interests.age_text('2023-10', TODAY), '업력 3년 2개월(2023-10 설립)')
        self.assertEqual(interests.age_text('2026-11-20', TODAY), '업력 0개월(2026-11 설립)')
        self.assertEqual(interests.age_text('2024-12', TODAY), '업력 2년(2024-12 설립)')
        self.assertEqual(interests.age_text(''), '')

    def test_note_is_compact_with_age_computed_and_gaps_listed(self):
        company = interests.clean_company({'region': '강원', 'city': '춘천', 'applicant': '법인 중소기업', 'founded': '2022-03', 'certs': ['벤처기업']}, today=TODAY)
        note = interests.note(company, ['인공지능', '디지털헬스'], TODAY)
        for expected in ('- 소재지: 강원 춘천', '- 기업 형태: 법인 중소기업', '- 업력 4년 9개월(2022-03 설립)', '벤처기업 (그 밖의 인증·보유는 없음)',
                         '- 관심 분야: 인공지능, 디지털헬스', '- 비어 있음(모름): 상시근로자 수, 최근 매출, 업종, 대표자', '"내 정보 기준"',
                         'my_info_check', '"확인 필요"는 판단에 필요한 항목이 비어 있거나', '신청 자격에 없는 조건을 이유로 만들지 않습니다', 'update_profile', 'get_history_requirements'):
            self.assertIn(expected, note)
        self.assertEqual(interests.note(interests.EMPTY, ['인공지능']), '')                # 적어 둔 것이 없으면 판정 칸도 쓰지 않는다
        self.assertEqual(interests.gaps({**interests.EMPTY, 'applicant': '예비창업자'}), ['region', 'industry', 'certs', 'leader'])
        none = interests.facts({**interests.EMPTY, 'certs': ['없음'], 'leader': ['해당 없음']})
        self.assertEqual(none, ['인증·보유: 없음(아래 목록의 것 모두 없음)', '대표자: 청년(만 39세 이하) 아님, 여성 아님'])
        self.assertEqual(interests.facts({**interests.EMPTY, 'leader': ['청년']}), ['대표자: 청년(만 39세 이하), 여성 아님'])


class JudgementTests(unittest.TestCase):
    TABLE = '''강원 공고 3건입니다.

| 공고명 | 기관 | 접수 기간 | 지원 내용 | 신청 자격 | 내 정보 기준 |
|---|---|---|---|---|---|
| A 사업[1] | 강원TP | ~12-20 | 최대 5천만 원 | 강원 소재 중소기업, 매출 10억 원 이하 | 가능 — 강원 소재 |
| B 사업[2] | 중기부 | ~12-30 | 바우처 | 창업 7년 이내 기업 | **가능** — 업력 4년 |
| C 사업[3] | 과기부 | ~12-10 | 과제 | 상시근로자 5인 이상 | 불가 — 대기업 전용 |
| D 사업[4] | 산업부 | ~12-11 | 장비 | 벤처기업 | 확인 필요 — 인증 |
'''

    def test_possible_is_not_kept_when_a_deciding_fact_is_missing(self):
        gaps = interests.gaps(interests.clean_company({'region': '강원', 'applicant': '법인 중소기업', 'founded': '2022-03'}, today=TODAY))
        fixed, count = interests.fix_judgements(self.TABLE, gaps)
        rows = [line for line in fixed.split('\n') if line.startswith('| ') and '사업' in line]
        self.assertEqual(count, 1)
        self.assertTrue(rows[0].endswith('| 확인 필요 — 최근 매출 미입력 |'), rows[0])     # 매출 조건인데 매출을 모른다
        self.assertIn('**가능** — 업력 4년', rows[1])                                      # 업력은 안다
        self.assertIn('불가 — 대기업 전용', rows[2])                                       # 불가·확인 필요는 건드리지 않는다
        self.assertIn('확인 필요 — 인증', rows[3])
        self.assertEqual(interests.fix_judgements(self.TABLE, None), (self.TABLE, 0))     # 내 정보를 모르는 실행은 그대로
        unknown = interests.gaps(interests.EMPTY)
        fixed, count = interests.fix_judgements(self.TABLE, unknown)
        self.assertEqual(count, 2)
        self.assertIn('| 확인 필요 — 소재지·기업 형태·최근 매출 미입력 |', fixed)
        self.assertIn('| 확인 필요 — 설립일 미입력 |', fixed)
        plain = '| 공고명 | 마감 |\n|---|---|\n| 가능성 있는 사업 | 가능 |'                 # "내 정보" 칸이 없는 표는 건드리지 않는다
        self.assertEqual(interests.fix_judgements(plain, unknown), (plain, 0))

    def test_age_conditions_are_checked_against_the_founding_date(self):
        self.assertTrue(interests.age_check('창업 7년 미만 기술창업기업', '2022-03', TODAY))
        self.assertTrue(interests.age_check('7년 이내 창업기업', '2022-03', TODAY))
        self.assertFalse(interests.age_check('창업 3년 이내', '2022-03', TODAY))
        self.assertTrue(interests.age_check('업력 3년 이상', '2022-03', TODAY))
        self.assertIsNone(interests.age_check('중소기업', '2022-03', TODAY))
        self.assertIsNone(interests.age_check('창업 3년 이내', '', TODAY))
        company = interests.clean_company({'region': '강원', 'applicant': '법인 중소기업', 'founded': '2022-03'}, today=TODAY)
        table = ('| 공고명 | 신청 자격 | 내 정보 기준 |\n|---|---|---|\n'
                 '| 세종 실증[21] | 창업 7년 미만 기술창업기업 | 불가 — 창업 7년 미만(업력 4년 9개월) |\n'
                 '| 초기 지원[22] | 창업 3년 이내 기업 | 가능 — 중소기업 |\n'
                 '| 대구 지원[23] | 대구 소재, 창업 7년 이내 | 불가 — 대구 소재 |')
        fixed, count = interests.fix_judgements(table, interests.gaps(company), company, TODAY)
        self.assertEqual(count, 2)
        self.assertIn('| 확인 필요 — 업력 조건은 충족(업력 4년 9개월), 다른 자격 확인 |', fixed)
        self.assertIn('| 확인 필요 — 업력 조건 확인(업력 4년 9개월) |', fixed)
        self.assertIn('| 불가 — 대구 소재 |', fixed)                                     # 다른 이유의 불가는 그대로

    def test_the_agent_fixes_the_answer_before_sending_it(self):
        llm = ScriptedLlm([{'content': self.TABLE}])
        local = SimpleNamespace(specs=lambda: [], profile_gaps=['revenue', 'industry'], system_note='')
        outcome = asyncio.run(agent.run(llm, FakeHub({}), [{'role': 'system', 'content': 'S'}, {'role': 'user', 'content': '공고 찾아줘'}], local=local))
        self.assertIn('| 확인 필요 — 최근 매출 미입력 |', outcome.answer)
        self.assertIn('**가능** — 업력 4년', outcome.answer)

    def test_a_rewrite_that_drops_the_table_is_not_taken(self):
        """실측: 엑셀 건수만 바로잡으라고 돌려보냈더니 표를 빼고 "엑셀에 470건을 담았습니다" 한 문장만 다시 썼다."""
        from chat import tools
        from test_agent import call
        made = tools.ToolResult(json.dumps({'created': 'AI.xlsx', 'file_id': 'f1', 'rows': 470, 'total': 470, 'complete': True}),
                                files=[{'id': 'f1', 'name': 'AI.xlsx'}])
        export = {'tool_calls': [call('export_notices', {'filename': 'AI', 'tool': 'search_history', 'arguments': {}})]}
        draft = '맞는 공고 가운데 2건을 싣고, 20건은 엑셀에 담았습니다.\n\n| 공고명 | 기관 |\n|---|---|\n| A[1] | x |\n| B[2] | y |'
        llm = ScriptedLlm([export, {'content': draft}, {'content': '엑셀에 470건을 담았습니다.'}])
        outcome = asyncio.run(agent.run(llm, FakeHub({'export_notices': made}), [{'role': 'system', 'content': 'S'}, {'role': 'user', 'content': 'q'}]))
        self.assertIn('| A[1] | x |', outcome.answer)
        self.assertIn('「AI.xlsx」 파일에 담은 것은 470건입니다.', outcome.answer)
        self.assertNotIn('20건은 엑셀에', outcome.answer)
        self.assertIn('답 전체를 다시 씁니다', llm.requests[2][0][-1]['content'])

    def test_many_rows_waiting_on_one_missing_fact_are_sent_back_to_ask(self):
        table = ('3건입니다.\n\n| 공고명 | 신청 자격 | 내 정보 기준 |\n|---|---|---|\n'
                 '| A[1] | 제조업 | 확인 필요 — 업종 미입력 |\n| B[2] | 정보통신업 | 확인 필요 — 업종·최근 매출 미입력 |\n'
                 '| C[3] | 제조기업 | 확인 필요 — 업종 미입력 |\n| D[4] | 강원 | 가능 — 강원 소재 |')
        self.assertEqual(interests.common_gap(table, ['industry', 'revenue']), ('업종', 3))
        self.assertIsNone(interests.common_gap(table, ['revenue']))                       # 내 정보에 있는 항목이면 세지 않는다
        self.assertIsNone(interests.common_gap(table, None))
        hub = FakeHub({'ask_user': None})

        def ask(question):
            llm = ScriptedLlm([{'content': table}, {'content': '업종을 여쭙니다.'}])
            local = SimpleNamespace(specs=lambda: [], profile_gaps=['industry'], system_note='')
            outcome = asyncio.run(agent.run(llm, hub, [{'role': 'system', 'content': 'S'}, {'role': 'user', 'content': question}], local=local))
            return llm, outcome
        llm, outcome = ask('공고 찾아줘')
        self.assertIn('"업종"만 물으세요', llm.requests[1][0][-1]['content'])
        self.assertEqual(outcome.answer, '업종을 여쭙니다.')
        llm, outcome = ask('[질문 카드에 대한 답]\n- 업종은? → 모름')                    # 카드에 답한 차례에는 다시 묻게 하지 않는다
        self.assertEqual(len(llm.requests), 1)

    def test_system_prompt_asks_for_the_requirement_columns(self):
        for expected in ('공고명 · 기관 · 접수 기간 · 지원 내용 · 신청 자격', '내 정보 기준', '20건까지', 'export_notices', '지어내지 않습니다', 'update_profile'):
            self.assertIn(expected, agent.SYSTEM)


class MatchingTests(unittest.TestCase):
    """자격 글을 내 정보와 코드로 맞춰 보기(실측: 춘천 벤처기업인데 "춘천·강릉 소재"·"벤처 확인서" 조건을 확인 필요로 미뤘다)."""
    COMPANY = interests.clean_company({'region': '강원', 'city': '춘천', 'applicant': '법인 중소기업', 'founded': '2022-03', 'certs': ['벤처기업']}, today=TODAY)

    def said(self, text, company=None):
        return matching.describe(matching.check(text, company or self.COMPANY, TODAY))

    def test_place_kind_age_and_certificates_are_matched(self):
        self.assertEqual(self.said('AI 헬스케어 중소·중견기업, 접수일 기준 춘천·강릉 내 본사·연구소 소재'), '소재지 충족(춘천) · 기업 형태 충족(중소기업)')
        self.assertEqual(self.said('강원 소재 중소기업, AI 도입 애로 보유'), '소재지 충족(강원) · 기업 형태 충족(중소기업)')
        self.assertEqual(self.said('국내 기업·공공기관·대학(대기업 제외)'), '기업 형태 충족(중소기업)')
        self.assertEqual(self.said('창업 7년 미만 기술창업기업'), '업력 충족(4년 9개월, 창업 7년 미만)')
        self.assertEqual(self.said('벤처기업 확인서 보유 기업'), '벤처기업 보유')
        self.assertEqual(self.said('이노비즈 인증 기업'), '이노비즈 없음')
        # 괄호 안의 "연구소는 …"은 연구소로 신청할 때만 붙는 조건이다(실측: "기업부설연구소 없음"으로 알려 확인 필요가 됐다)
        self.assertEqual(self.said('춘천·강릉 내 본사·연구소 소재(연구소는 기업부설연구소 인정서 필수)'), '소재지 충족(춘천)')                 # 인증을 적어 두었으면 적힌 것만 있다
        self.assertEqual(self.said('수도권 제외 지방 소재 중소기업'), '소재지 충족(강원, 비수도권) · 기업 형태 충족(중소기업)')
        self.assertEqual(self.said('국내 중소·중견 제조기업'), '기업 형태 충족(중소기업) · 업종 미입력')

    def test_other_places_and_cities_are_told_apart(self):
        self.assertEqual(self.said('대구 소재 로봇·AI·SW 기업'), '소재지 어긋남(대구)')
        self.assertEqual(self.said('사업단 입주공간 주소지 기업(전남광주)'), '소재지 어긋남(전남·광주)')
        self.assertIn('소재지 어긋남(창원)', self.said('창원시 관내 주사업장 보유 법인, 창업 후 1년 이상 경과'))
        wonju = {**self.COMPANY, 'city': '원주'}
        self.assertEqual(self.said('접수일 기준 춘천·강릉 내 본사 소재', wonju), '소재지 어긋남(춘천·강릉 한정, 원주 없음)')
        # 시·군 이름과 겹치는 흔한 낱말은 지명으로 보지 않는다
        self.assertEqual(self.said('AI 대전환 수요기업, 예산 내 지원, 음성 인식 양산 기업'), '내 정보로 따질 조건을 글에서 찾지 못함')
        self.assertEqual(self.said('경기 침체 대응 전국 중소기업'), '기업 형태 충족(중소기업)')
        self.assertEqual(matching.check('강원 소재', interests.EMPTY, TODAY), [])              # 내 정보가 비어 있으면 맞춰 보지 않는다

    def test_requirement_results_carry_the_check(self):
        raw = json.dumps({'results': [{'notice_id': 'PBLN_1', 'eligibility': ['□ 신청자격 강원 소재 중소기업'], 'support': ['1천만원']},
                                      {'notice_id': 'PBLN_2', 'error': '이력에 없음'}]}, ensure_ascii=False)
        data = json.loads(matching.annotate(raw, self.COMPANY, TODAY))
        self.assertEqual(data['results'][0]['my_info_check'], '소재지 충족(강원) · 기업 형태 충족(중소기업)')
        self.assertNotIn('my_info_check', data['results'][1])
        self.assertEqual(matching.annotate(raw, interests.EMPTY, TODAY), raw)
        self.assertEqual(matching.annotate('잘린 글 {', self.COMPANY, TODAY), '잘린 글 {')

    def test_the_agent_hands_the_check_to_the_model(self):
        raw = json.dumps({'results': [{'notice_id': 'PBLN_1', 'eligibility': '춘천·강릉 내 본사 소재 중소기업'}]}, ensure_ascii=False)
        hub = FakeHub({'get_history_requirements': tools.ToolResult(raw)})
        llm = ScriptedLlm([{'tool_calls': [call('get_history_requirements', {'notice_ids': ['PBLN_1']})]}, {'content': '정리했습니다.'}])
        local = SimpleNamespace(specs=lambda: [], system_note='', profile=lambda: self.COMPANY,
                                call=lambda name, arguments: asyncio.sleep(0, None))
        asyncio.run(agent.run(llm, hub, [{'role': 'system', 'content': 'S'}, {'role': 'user', 'content': '공고 찾아줘'}], local=local))
        told = [message['content'] for message in llm.requests[-1][0] if message['role'] == 'tool']
        self.assertIn('소재지 충족(춘천)', told[-1])

    def test_judgements_follow_the_check(self):
        missing = interests.gaps(self.COMPANY)
        table = """| 공고명 | 신청 자격 | 내 정보 기준 |
|---|---|---|
| A | AI 헬스케어 중소·중견기업, 춘천·강릉 내 본사 소재 | 확인 필요 — 소재지·업종 확인 |
| B | 벤처기업 확인서 보유 강원 기업 | 확인 필요 — 벤처 확인서 |
| C | 대구 소재 로봇 기업 | 가능 — 로봇 |
| D | 춘천 소재 기업 | 불가 — 소재지 |
| E | 국내 기업(대기업 제외) | 확인 필요 — 과제 확인 |
| F | 대구 소재 기업 | 불가 — 대구 소재 |
| G | 대구 소재 청년창업기업, 창업 7년 이내 | 불가 — 대구 소재(창업 7년 이내 충족) |
| H | 제조 중소기업, 충청권 소재 가점 | 불가 — 충청권 소재 우대(강원 소재) |
| I | 경북 소재 기업 | 불가 — 경북 소재 기업 대상 |"""
        fixed, count = interests.fix_judgements(table, missing, self.COMPANY, TODAY)
        rows = [line for line in fixed.split('\n')[2:]]
        self.assertEqual(count, 5)
        self.assertTrue(rows[0].endswith('| 확인 필요 — 업종 확인 · 소재지 충족(춘천) |'), rows[0])      # 아는 소재지는 미루지 않는다
        self.assertTrue(rows[1].endswith('| 확인 필요 — 벤처기업 보유, 다른 자격 공고문 확인 |'), rows[1])  # 코드는 가능으로 올리지 않는다
        self.assertTrue(rows[2].endswith('| 확인 필요 — 소재지 어긋남(대구) |'), rows[2])              # 어긋나는데 가능이라 하지 않는다
        self.assertTrue(rows[3].endswith('| 확인 필요 — 소재지 충족(춘천), 다른 자격 확인 |'), rows[3])
        self.assertTrue(rows[4].endswith('| 확인 필요 — 과제 확인 |'), rows[4])                        # 코드가 모르는 이유는 그대로
        self.assertTrue(rows[5].endswith('| 불가 — 대구 소재 |'), rows[5])
        self.assertTrue(rows[6].endswith('| 불가 — 대구 소재(창업 7년 이내 충족) |'), rows[6])     # 업력은 맞아도 소재지가 어긋나면 불가 그대로
        self.assertTrue(rows[7].endswith('| 확인 필요 — 지역·조건 우대(가점)는 신청 제한이 아님, 다른 자격 확인 |'), rows[7])
        self.assertTrue(rows[8].endswith('| 불가 — 경북 소재 기업 대상 |'), rows[8])


class ConditionTests(unittest.TestCase):
    def test_clean_migrates_and_keeps_fields_inside_tags(self):
        self.assertEqual(conditions.clean({}), {'region': [], 'nationwide': True, 'fields': [], 'period': OPEN})
        self.assertEqual(conditions.clean({'closed': True})['period'], {'kind': '1y', 'from': '', 'to': ''})
        self.assertEqual(conditions.clean({'closed': True, 'period': {'kind': '3m', 'from': 'x'}})['period'], {'kind': '3m', 'from': '', 'to': ''})
        self.assertEqual(conditions.clean({'period': {'kind': 'custom', 'from': '2026-05-01', 'to': '2026-02-30'}})['period'],
                         {'kind': 'custom', 'from': '2026-05-01', 'to': ''})
        self.assertEqual(conditions.clean({'period': {'kind': 'custom'}})['period'], OPEN)
        self.assertEqual(conditions.clean({'period': {'kind': 'week'}})['period'], OPEN)
        self.assertNotIn('applicant', conditions.clean({'applicant': '개인사업자'}))
        self.assertEqual(conditions.clean({'fields': ['AI·SW', '드론']}, ['인공지능'])['fields'], ['인공지능'])
        self.assertEqual(conditions.clean({'fields': ['AI·SW', '드론']})['fields'], ['인공지능', '드론'])

    def test_period_range_and_label(self):
        self.assertEqual(conditions.period_range({'kind': '1m'}, date(2026, 3, 31)), ('2026-02-28', '2026-03-31'))
        self.assertEqual(conditions.period_range({'kind': '3m'}, date(2026, 1, 15)), ('2025-10-15', '2026-01-15'))
        self.assertEqual(conditions.period_range({'kind': '1y'}, date(2028, 2, 29)), ('2027-02-28', '2028-02-29'))
        self.assertEqual(conditions.period_range({'kind': 'year'}, TODAY), ('2026-01-01', '2026-12-01'))
        self.assertEqual(conditions.period_range({'kind': 'open'}, TODAY), ('', ''))
        chosen = conditions.clean({'region': ['강원'], 'fields': ['인공지능'], 'period': {'kind': '3m'}})
        self.assertEqual(conditions.label(chosen), '강원 · 전국 포함 · 인공지능 · 최근 3개월')
        self.assertEqual(conditions.label(conditions.clean({'fields': ['a', 'b', 'c'], 'period': {'kind': 'custom', 'to': '2026-06-30'}})),
                         '전국 · a 외 2 · 2026-06-30까지')

    def test_note_tells_the_tool_and_arguments_for_the_period_and_fields(self):
        self.assertEqual(conditions.note({}), '')
        note = conditions.note({'region': ['강원'], 'fields': ['인공지능'], 'period': {'kind': '3m'}}, ['인공지능'], TODAY)
        for expected in ('region 에 "강원,전국"', '인공지능: "AI|인공지능|머신러닝|딥러닝"', 'search_notices 는 query, search_history 는 query_text',
                         'search_history 에 posted_from="2026-09-01", posted_to="2026-12-01"', 'search_notices 는 쓰지 않습니다', '"상태"(접수 중 / 마감)',
                         '(조건: 강원 · 전국 포함 · 인공지능 · 최근 3개월)'):
            self.assertIn(expected, note)
        self.assertIn('지금 접수 중인 공고만 찾습니다(search_notices)', conditions.note({'fields': ['드론']}, None, TODAY))
        self.assertIn('posted_from="2026-03-01" 로', conditions.note({'period': {'kind': 'custom', 'from': '2026-03-01'}}, None, TODAY))
        self.assertEqual(conditions.note({'fields': ['드론'], 'period': {'kind': '1y'}}, None, TODAY, daily=True), '')      # 데일리 보고에는 지역만
        daily = conditions.note({'region': ['강원'], 'period': {'kind': '1y'}}, None, TODAY, daily=True)
        self.assertTrue('강원' in daily and '- 기간' not in daily and '(조건:' not in daily)


class ProfileToolTests(unittest.TestCase):
    def test_update_profile_merges_validated_fields(self):
        stored = {'company': interests.clean_company({'region': '강원', 'applicant': '법인 중소기업'})}
        tools = cards.Tools('kim', cards.Checklists(), lambda user, file_id: False,
                            profile=(lambda: stored['company'], lambda company: stored.update(company=company)))
        self.assertIn(interests.NAME, [spec['function']['name'] for spec in tools.specs()])
        self.assertNotIn(interests.NAME, [spec['function']['name'] for spec in cards.Tools('kim', cards.Checklists(), lambda user, file_id: False).specs()])
        result = asyncio.run(tools.call('update_profile', {'founded': '2022-03', 'revenue': 3, 'certs': ['벤처기업'], 'note': 'x'}))
        self.assertFalse(result.is_error, result.text)
        self.assertEqual((stored['company']['region'], stored['company']['founded'], stored['company']['revenue'], stored['company']['certs']),
                         ('강원', '2022-03', 3, ['벤처기업']))
        saved = json.loads(result.text)
        self.assertEqual(saved['saved'], ['설립일', '최근 매출', '인증·보유'])
        self.assertIn('상시근로자 수', saved['missing'])
        for bad in ({}, {'founded': '2099-01'}, {'applicant': '대기업'}, {'employees': -2}, {'certs': ['ISO']}):
            failed = asyncio.run(tools.call('update_profile', bad))
            self.assertTrue(failed.is_error, bad)
        self.assertEqual(stored['company']['founded'], '2022-03')                         # 실패한 호출은 저장하지 않는다
        empty = {'company': interests.clean_company({})}
        lone = interests.update({'city': '춘천'}, lambda: empty['company'], lambda company: empty.update(company=company))
        self.assertTrue(lone.is_error)


class ProfileWebTests(unittest.TestCase):
    setUp = AgentMainTests.setUp
    make_app, client, state, post, settle, ask, thread, database = (AgentMainTests.make_app, AgentMainTests.client, AgentMainTests.state, AgentMainTests.post,
                                                                    AgentMainTests.settle, AgentMainTests.ask, AgentMainTests.thread, AgentMainTests.database)

    def test_profile_api_saves_checks_and_guards(self):
        kim, lee = self.client(), self.client('lee', 'plain-password')
        first = kim.get('/api/profile').json()
        self.assertEqual((first['company'], first['tags'], first['age']), (interests.EMPTY, [], ''))
        self.assertTrue({'name': '인공지능', 'words': ['AI', '인공지능', '머신러닝', '딥러닝']} in first['choices']['taxonomy'] and '벤처기업' in first['choices']['certs'] and first['choices']['max_tags'] == 20)
        saved = kim.post('/api/profile', json={'company': {'region': '강원', 'city': '춘천', 'applicant': '법인 중소기업', 'founded': '2022-03-02',
                                                            'certs': ['벤처기업']}, 'tags': ['ai', '디지털 헬스']}, headers=API).json()
        self.assertEqual((saved['company']['founded'], saved['tags'], saved['age'].startswith('업력 ')), ('2022-03-02', ['인공지능', '디지털헬스'], True))
        self.assertEqual(lee.get('/api/profile').json()['tags'], [])                    # 다른 계정의 것은 그대로
        bad = kim.post('/api/profile', json={'company': {'employees': -5}}, headers=API)
        self.assertEqual((bad.status_code, bad.json()['field']), (400, 'employees'))
        self.assertEqual(kim.post('/api/profile', json={'tags': '인공지능'}, headers=API).status_code, 400)
        self.assertEqual(kim.post('/api/profile', content=b'[', headers=API).status_code, 400)
        self.assertEqual(kim.post('/api/profile', json={'tags': []}, headers=ORIGIN).status_code, 403)       # 화면에서 온 요청만 받는다
        self.assertEqual(Anonymous(self).get('/api/profile').status_code, 401)
        self.assertEqual(kim.get('/api/profile').json()['company']['region'], '강원')    # 실패한 요청은 저장하지 않는다
        only_tags = kim.post('/api/profile', json={'tags': ['수소']}, headers=API).json()  # 준 것만 바꾼다
        self.assertEqual((only_tags['company']['region'], only_tags['tags']), ('강원', ['수소']))
        # 모델에 내 정보가 가고, 비어 있는 항목이 판정 바로잡기에 쓰인다
        self.ask(kim, '공고 찾아줘')
        local = self.calls[-1][1]
        self.assertIn('- 소재지: 강원 춘천', local.system_note)
        self.assertIn('업력 ', local.system_note)
        self.assertEqual(interests.profile_state(local)[0], ['employees', 'revenue', 'industry', 'leader'])
        self.assertIn('update_profile', [spec['function']['name'] for spec in local.specs()])

    def test_old_applicant_condition_is_kept_when_conditions_are_saved(self):
        kim = self.client()
        database = self.database()
        database.save_profile('kim', {'conditions': {'region': ['강원'], 'applicant': '개인사업자', 'closed': True}}, 1.0)
        self.assertEqual(kim.get('/api/profile').json()['company']['applicant'], '개인사업자')
        me = kim.get('/api/me').json()
        self.assertEqual(me['conditions']['period']['kind'], '1y')
        kim.post('/api/conditions', json={'region': ['강원']}, headers=API)            # 조건을 다시 저장해도 기업 형태는 남는다
        self.assertEqual(kim.get('/api/profile').json()['company']['applicant'], '개인사업자')
        self.assertNotIn('applicant', database.profile('kim')['conditions'])

    def test_a_fact_saved_in_the_same_turn_is_not_called_missing(self):
        company = interests.clean_company({'region': '강원', 'industry': '소프트웨어 개발', 'employees': 12}, today=TODAY)
        table = ('| 공고명 | 신청 자격 | 내 정보 기준 |\n|---|---|---|\n'
                 '| A[1] | 제조업·정보통신업 | 확인 필요 — 업종 미입력 |\n| B[2] | 20인 이상, 매출 | 확인 필요 — 상시근로자·매출 미입력 |')
        fixed, count = interests.fix_judgements(table, interests.gaps(company), company, TODAY)
        self.assertEqual(count, 2)
        self.assertIn('| 확인 필요 — 업종(소프트웨어 개발) 대조 |', fixed)
        self.assertIn('| 확인 필요 — 상시근로자 수(12명) 대조, 최근 매출 미입력 |', fixed)
        local = SimpleNamespace(profile=lambda: company)
        self.assertEqual(interests.profile_state(local), (interests.gaps(company), company))

    def test_update_profile_from_a_chat_shows_on_the_profile_page(self):
        kim = self.client()
        self.make = [('update_profile', {'region': '강원', 'founded': '2022-03', 'employees': 7})]
        self.ask(kim, '[질문 카드에 대한 답] 강원, 2022년 3월 설립, 7명')
        self.assertFalse(self.result.is_error, self.result.text)
        company = kim.get('/api/profile').json()['company']
        self.assertEqual((company['region'], company['founded'], company['employees']), ('강원', '2022-03', 7))

    def test_tags_are_the_daily_topics(self):
        kim = self.client()
        kim.post('/api/profile', json={'tags': ['드론']}, headers=API)                 # 데일리 보고가 생기기 전에 고른 태그
        self.post(kim, action='start', tags=['인공지능', '미래 모빌리티'])
        self.settle(kim)
        self.assertEqual(self.state(kim)['tasks'][0]['topics'], ['인공지능', '미래 모빌리티'])
        kim.post('/api/profile', json={'tags': ['인공지능', '수소', '스마트팜']}, headers=API)      # 태그를 바꾸면 데일리 보고의 주제도 바뀐다
        daily = self.state(kim)['tasks'][0]
        self.assertEqual(daily['topics'], ['인공지능', '수소', '스마트팜'])
        self.assertIn('관심: 인공지능, 수소, 스마트팜', daily['what'])
        # 실행할 때는 그때의 태그를 쓴다(데일리 보고에 저장된 주제가 어긋나 있어도)
        database = self.database()
        stored = database.tasks('kim')[0]
        database.save_task('kim', {**stored, 'topics': ['옛 주제']})
        kim.post('/api/assistant', json={'id': stored['id'], 'action': 'run'}, headers=API)
        self.settle(kim)
        self.assertIn('챙겨 보는 분야·주제: 인공지능, 수소, 스마트팜', self.calls[-1][0][-1]['content'])
        # 에이전트가 데일리 보고의 주제를 고치면(save_task) 태그도 바뀐다
        self.make = [('save_task', {'task_id': stored['id'], 'topics': ['인공지능', '양자']})]
        self.ask(kim, '양자도 챙겨줘', self.state(kim)['conversation_id'])
        self.assertFalse(self.result.is_error, self.result.text)
        self.assertEqual(kim.get('/api/profile').json()['tags'], ['인공지능', '양자'])
        # 데일리 보고에서 주제를 빼면 태그에서도 빠지고, 다시 더하지 않는다
        self.post(kim, action='topic_remove', topic='양자')
        self.assertEqual((kim.get('/api/profile').json()['tags'], self.state(kim)['tasks'][0]['topics']), (['인공지능'], ['인공지능']))
        self.assertIn('양자', self.database().profile('kim')['muted'])

    def test_old_accounts_read_their_daily_topics_as_tags(self):
        kim = self.client()
        database = self.database()
        database.save_task('kim', tasks.clean({'title': tasks.DAILY_TITLE, 'what': 'w', 'kind': tasks.DAILY, 'topics': ['AI·SW', '드론 실증']}))
        self.assertEqual(kim.get('/api/profile').json()['tags'], ['인공지능', '드론 실증'])
        self.assertEqual(kim.get('/api/me').json()['tags'], ['인공지능', '드론 실증'])


class Anonymous:
    """로그인하지 않은 클라이언트."""

    def __init__(self, case):
        from starlette.testclient import TestClient
        self.client = TestClient(case.app, base_url='http://localhost', follow_redirects=False)

    def get(self, path):
        return self.client.get(path)


if __name__ == '__main__':
    unittest.main()
