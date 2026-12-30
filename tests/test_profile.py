"""내 정보(기업 정보·관심 분야 태그), 검색 조건의 분야·기간, 판정 칸 바로잡기, update_profile, 태그와 데일리 보고의 주제."""
import asyncio
import json
import unittest
from datetime import date
from types import SimpleNamespace

from chat import agent, cards, conditions, interests, judgements, matching, tasks, tools
from test_agent import FakeHub, ScriptedLlm, call
from test_agent_main import API, ORIGIN, PASSWORD, AgentMainTests

TODAY = date(2026, 12, 1)
OPEN = {'kind': 'all', 'from': '', 'to': ''}
STATUS = ['open', 'soon']
EVERY = ['open', 'soon', 'closed']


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
        self.assertEqual(company, {'region': '강원', 'city': '춘천시', 'places': [{'region': '강원', 'city': '춘천시'}], 'applicant': '법인 중소기업',
                                   'founded': '2022-03', 'employees': 12, 'revenue': 3.456, 'industry': ['소프트웨어 개발'], 'product': '',
                                   'certs': ['벤처기업', '특허 보유'], 'leader': ['여성']})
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
        self.assertEqual((loose['region'], loose['founded'], loose['employees'], loose['certs']), ('', '', '', ['이노비즈']))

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
                         '- 관심 분야: 인공지능, 디지털헬스', '- 비어 있음(모름): 상시근로자 수, 최근 매출, 업종, 대표자', '"내 조건"',
                         'my_info_check', '"확인 필요"는 판단에 필요한 항목이 비어 있거나', '신청 자격에 없는 조건을 이유로 만들기 금지', '따로 정한 것이 없으면 이유는 30자 안팎', 'update_profile', 'get_history_requirements'):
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
        fixed, count = judgements.fix_judgements(self.TABLE, gaps)
        rows = [line for line in fixed.split('\n') if line.startswith('| ') and '사업' in line]
        self.assertEqual(count, 1)
        self.assertTrue(rows[0].endswith('| 확인 필요 — 최근 매출 미입력 |'), rows[0])     # 매출 조건인데 매출을 모른다
        self.assertIn('**가능** — 업력 4년', rows[1])                                      # 업력은 안다
        self.assertIn('불가 — 대기업 전용', rows[2])                                       # 불가·확인 필요는 건드리지 않는다
        self.assertIn('확인 필요 — 인증', rows[3])
        self.assertEqual(judgements.fix_judgements(self.TABLE, None), (self.TABLE, 0))     # 내 정보를 모르는 실행은 그대로
        unknown = interests.gaps(interests.EMPTY)
        fixed, count = judgements.fix_judgements(self.TABLE, unknown)
        self.assertEqual(count, 2)
        self.assertIn('| 확인 필요 — 소재지·기업 형태·최근 매출 미입력 |', fixed)
        self.assertIn('| 확인 필요 — 설립일 미입력 |', fixed)
        plain = '| 공고명 | 마감 |\n|---|---|\n| 가능성 있는 사업 | 가능 |'                 # "내 정보" 칸이 없는 표는 건드리지 않는다
        self.assertEqual(judgements.fix_judgements(plain, unknown), (plain, 0))

    def test_age_conditions_are_checked_against_the_founding_date(self):
        self.assertTrue(interests.age_check('창업 7년 미만 기술창업기업', '2022-03', TODAY))
        self.assertTrue(interests.age_check('7년 이내 창업기업', '2022-03', TODAY))
        self.assertFalse(interests.age_check('창업 3년 이내', '2022-03', TODAY))
        self.assertTrue(interests.age_check('업력 3년 이상', '2022-03', TODAY))
        self.assertIsNone(interests.age_check('중소기업', '2022-03', TODAY))
        self.assertIsNone(interests.age_check('창업 3년 이내', '', TODAY))
        company = interests.clean_company({'region': '강원', 'applicant': '법인 중소기업', 'founded': '2022-03', 'industry': '제조업'}, today=TODAY)
        table = ('| 공고명 | 신청 자격 | 내 정보 기준 |\n|---|---|---|\n'
                 '| 세종 실증[21] | 창업 7년 미만 기술창업기업 | 불가 — 창업 7년 미만(업력 4년 9개월) |\n'
                 '| 초기 지원[22] | 창업 3년 이내 기업 | 가능 — 중소기업 |\n'
                 '| 대구 지원[23] | 대구 소재, 창업 7년 이내 | 불가 — 대구 소재 |')
        fixed, count = judgements.fix_judgements(table, interests.gaps(company), company, TODAY)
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
        self.assertEqual(judgements.common_gap(table, ['industry', 'revenue']), ('업종', 3))
        self.assertIsNone(judgements.common_gap(table, ['revenue']))                       # 내 정보에 있는 항목이면 세지 않는다
        self.assertIsNone(judgements.common_gap(table, None))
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
        for expected in ('공고명 · 기관 · 접수 기간 · 지원 내용 · 신청 자격', '마지막에 내 조건을', '20건까지', 'export_notices', '지어내지 않습니다', 'update_profile'):
            self.assertIn(expected, agent.SYSTEM)
        self.assertNotIn('내 정보 기준', agent.SYSTEM)          # 표·메일·패널이 모두 "내 조건"이라 부른다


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
        # 인증 이름이 나와도 조건이 아닌 말(소재지 설명·우대·제외)은 "없음"으로 알리지 않는다(실측: 맞게 쓴 가능을 확인 필요로 낮췄다)
        self.assertNotIn('없음', self.said('사업자등록증 주소지가 확인되어야 함(기업부설연구소 소재지만으로 인정되지 않음)'))
        self.assertNotIn('없음', self.said('국내 중소기업(이노비즈 인증 기업 우대)'))
        self.assertNotIn('없음', self.said('국내 중소기업, 사회적기업 제외'))
        self.assertEqual(self.said('수도권 제외 지방 소재 중소기업'), '소재지 충족(강원, 비수도권) · 기업 형태 충족(중소기업)')
        self.assertEqual(self.said('국내 중소·중견 제조기업'), '기업 형태 충족(중소기업) · 업종 미입력')

    def test_several_places_meet_a_place_rule_when_any_one_does(self):
        company = interests.clean_company({'places': [{'region': '대구', 'city': '북구'}, {'region': '경북', 'city': '구미시'}, {'region': '경북'}],
                                           'applicant': '법인 중소기업'}, today=TODAY)
        self.assertEqual(company['places'], [{'region': '대구', 'city': '북구'}, {'region': '경북', 'city': '구미시'}])      # 시군을 고른 시도의 시도만 적힌 곳은 겹친다
        self.assertEqual((company['region'], company['city']), ('대구', '북구'))                                         # 첫 곳
        self.assertEqual(self.said('구미 소재 기업', company), '소재지 충족(구미)')
        self.assertEqual(self.said('경북 소재 중소기업', company), '소재지 충족(경북) · 기업 형태 충족(중소기업)')
        self.assertEqual(self.said('대구 소재 기업', company), '소재지 충족(대구)')
        self.assertEqual(self.said('부산 소재 기업', company), '소재지 어긋남(부산)')
        self.assertEqual(self.said('경북 소재 본사 보유 기업', company), '소재지(대구 북구·경북 구미시) 대조 — 본사 기준')     # 어느 곳이 본사인지 모른다
        self.assertEqual(self.said('대구 소재 본사 보유 기업', company), '소재지 충족(대구)')                                  # 첫 곳이면 그대로
        self.assertIn('소재지: 대구 북구 · 경북 구미시 (2곳', interests.facts(company)[0])
        self.assertIn('한 곳이라도', interests.note(company))
        # 예전 모양(한 곳)과 도구의 예전 인자(region)도 받는다: 도구는 저장된 곳에 더한다
        self.assertEqual(interests.clean_company({'region': '강원', 'city': '춘천'})['places'], [{'region': '강원', 'city': '춘천'}])
        stored = {'company': company}
        interests.update({'region': '강원', 'city': '원주'}, lambda: stored['company'], lambda saved: stored.update(company=saved))
        self.assertEqual(len(stored['company']['places']), 3)
        interests.update({'places': [{'region': '강원'}]}, lambda: stored['company'], lambda saved: stored.update(company=saved))
        self.assertEqual(stored['company']['places'], [{'region': '강원', 'city': ''}])                                  # places 는 목록 전체
        with self.assertRaises(interests.ProfileError):
            interests.clean_company({'places': [{'region': '화성'}]})

    def test_other_places_and_cities_are_told_apart(self):
        self.assertEqual(self.said('대구 소재 로봇·AI·SW 기업'), '소재지 어긋남(대구)')
        self.assertEqual(self.said('사업단 입주공간 주소지 기업(전남광주)'), '소재지 어긋남(전남·광주)')
        self.assertIn('소재지 어긋남(창원)', self.said('창원시 관내 주사업장 보유 법인, 창업 후 1년 이상 경과'))
        wonju = {**self.COMPANY, 'city': '원주', 'places': [{'region': '강원', 'city': '원주'}]}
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

    def test_conditional_youth_wording_is_not_a_leader_condition(self):
        self.assertEqual(interests.unknown_needs('국내 중소기업 ※ 청년기업의 경우 증빙 추가 제출', ['leader']), [])
        self.assertEqual(interests.unknown_needs('2027년 청년 AI 첫 일자리 경력지원 사업(청년 AI인재 채용 중소기업)', ['leader']), [])
        self.assertEqual(interests.unknown_needs('청년 대표자(만 39세 이하)', ['leader']), ['대표자'])
        self.assertEqual(interests.unknown_needs('청년 창업자(만 39세 이하) 대상', ['leader']), ['대표자'])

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
        fixed, count = judgements.fix_judgements(table, missing, self.COMPANY, TODAY)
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
        self.assertEqual(conditions.clean({}), {'region': [], 'nationwide': True, 'fields': [], 'status': STATUS, 'period': OPEN})
        # 예전 기간의 접수 중(open)은 상태 접수 중·예정 + 기간 전체로, 다른 기간·마감 포함은 상태 셋 모두로 옮긴다
        self.assertEqual(conditions.clean({'period': {'kind': 'open'}}), conditions.clean({}))
        self.assertEqual(conditions.clean({'period': {'kind': '3m'}})['status'], EVERY)
        self.assertEqual(conditions.clean({'closed': True})['status'], EVERY)
        self.assertEqual(conditions.clean({'status': ['closed', 'x', 'open']})['status'], ['open', 'closed'])
        self.assertEqual(conditions.clean({'status': [], 'period': {'kind': '3m'}})['status'], STATUS)      # 하나도 없으면 처음 값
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
        self.assertEqual(conditions.label(chosen), '강원 · 전국 포함 · 인공지능 · 접수 중·예정·마감 · 최근 3개월')
        self.assertEqual(conditions.label(conditions.clean({'status': ['soon']})), '전국 · 접수 예정')
        self.assertEqual(conditions.label(conditions.clean({})), '전국 · 접수 중·예정')
        self.assertEqual(conditions.label(conditions.clean({'fields': ['a', 'b', 'c'], 'period': {'kind': 'custom', 'to': '2026-06-30'}})),
                         '전국 · a 외 2 · 접수 중·예정·마감 · 2026-06-30까지')

    def test_note_tells_the_tool_and_arguments_for_the_period_and_fields(self):
        self.assertEqual(conditions.note({}), '')
        note = conditions.note({'region': ['강원'], 'fields': ['인공지능'], 'period': {'kind': '3m'}}, ['인공지능'], TODAY)
        for expected in ('region 에 "강원,전국"', '인공지능: "AI|인공지능|머신러닝|딥러닝"', 'search_notices 는 query, search_history 는 query_text',
                         'search_history 에 posted_from="2026-09-01", posted_to="2026-12-01"', 'search_notices 는 쓰지 않습니다', '"상태"(접수 중 / 접수 예정 / 마감',
                         '(조건: 강원 · 전국 포함 · 인공지능 · 접수 중·예정·마감 · 최근 3개월)'):
            self.assertIn(expected, note)
        self.assertIn('- 상태: 접수 중·접수 예정. 지금 게시 중인 공고 search_notices 로 찾습니다. 마감된 공고는 싣지 않습니다. 표에 "상태"(접수 중 / 접수 예정',
                      conditions.note({'fields': ['드론']}, None, TODAY))
        self.assertIn('접수 예정 공고는 싣지 않습니다', conditions.note({'status': ['open']}, None, TODAY))
        self.assertIn('접수 예정 공고만 싣습니다', conditions.note({'status': ['soon']}, None, TODAY))
        closed = conditions.note({'status': ['closed'], 'period': {'kind': '1y'}}, None, TODAY)
        self.assertIn('마감된 공고만 찾으므로 공고 이력 search_history 에 posted_from="2025-12-01", posted_to="2026-12-01", deadline_to="2026-11-30" 로', closed)
        self.assertNotIn('표에 "상태"', closed)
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
                         ('강원', '2022-03', 3, ['벤처기업']))                            # 들은 금액(3억 원) 그대로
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
        fixed, count = judgements.fix_judgements(table, interests.gaps(company), company, TODAY)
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


class SizeTests(unittest.TestCase):
    """상시근로자·매출은 적은 수 그대로 둔다. 예전에 구간을 골라 둔 계정은 그 구간 키를 그대로 읽고 보이며, 수를 적기 전에는 정확한 수를 지어내지 않는다."""

    def test_numbers_units_and_commas(self):
        size = interests._size
        for value, stored in ((0, 0), (12, 12), (12.0, 12), ('12', 12), ('12명', 12), (' 12 명 ', 12), ('1,200', 1200), ('1,200명', 1200), ('7인', 7),
                              ('모름', ''), ('', ''), (None, '')):
            self.assertEqual(size(value, 'employees'), stored, value)
            self.assertIsInstance(size(value, 'employees'), type(stored))
        for value, stored in ((0, 0), (0.3, 0.3), (3.5, 3.5), (3.0, 3), ('3억', 3), ('3억 원', 3), ('3.5억', 3.5), ('3.5억원', 3.5), ('1,200억', 1200),
                              ('0.3', 0.3), (0.00001, 0.0001), (1.23456, 1.2346)):
            self.assertEqual(size(value, 'revenue'), stored, value)
        for value, field in ((-1, 'employees'), (1.5, 'employees'), ('1.5명', 'employees'), (True, 'employees'), ('많음', 'employees'), ('약 12명', 'employees'),
                             ('many', 'revenue'), (1e9, 'revenue'), ([3], 'revenue'), (-0.5, 'revenue'), (float('nan'), 'revenue'), ('3억5천', 'revenue'),
                             (interests.MAX_EMPLOYEES + 1, 'employees')):
            with self.assertRaises(interests.ProfileError) as caught:
                size(value, field)
            self.assertEqual(caught.exception.field, field)

    def test_old_bands_stay_bands(self):
        size = interests._size
        for value, key in (('1', '1'), ('10-49', '10-49'), ('10–49명', '10-49'), ('2~4명', '2-4'), ('300명 이상', '300+'), ('1인', '1')):
            self.assertEqual(size(value, 'employees'), key, value)
        for value, key in (('0', '0'), ('<1', '<1'), ('1-10', '1-10'), ('1–10억', '1-10'), ('매출 없음', '0'), ('120억 이상', '120+')):
            self.assertEqual(size(value, 'revenue'), key, value)
        self.assertEqual(size('1', 'employees', spoken=True), 1)                         # 모델이 들은 "1" 은 수
        company = interests.company_of({'company': {'region': '강원', 'employees': '10-49', 'revenue': '1-10', 'industry': '소프트웨어 개발'}})
        self.assertEqual((company['employees'], company['revenue']), ('10-49', '1-10'))      # 정확한 수로 바꾸지 않는다
        self.assertEqual(interests.facts(company)[1:3], ['상시근로자: 10~49명', '최근 매출: 1억 원 이상 10억 원 미만'])
        self.assertEqual((interests._value(company, 'employees'), interests._value(company, 'revenue')), ('10–49명', '1–10억 원'))
        self.assertEqual(interests._value({'revenue': '<1'}, 'revenue'), '1억 원 미만')
        self.assertEqual(interests._value({'revenue': '0'}, 'revenue'), '매출 없음')
        self.assertEqual(interests.size_range('employees', '1'), (0, 1))
        self.assertEqual(interests.size_range('employees', '300+'), (300, float('inf')))
        low, high = interests.size_range('revenue', '1-10')
        self.assertTrue(low == 1 and 9.99 < high < 10)
        self.assertEqual(interests.clean_company({'employees': '이상한 값', 'revenue': -4}, strict=False)['employees'], '')      # 읽을 때는 버린다
        self.assertEqual(interests.gaps({**interests.EMPTY, 'region': '강원', 'employees': '10-49'})[:3], ['applicant', 'founded', 'revenue'])

    def test_exact_numbers_are_told_and_shown(self):
        company = interests.company_of({'company': {'region': '강원', 'employees': 12, 'revenue': 3.5, 'industry': '소프트웨어 개발'}})
        self.assertEqual((company['employees'], company['revenue'], company['industry']), (12, 3.5, ['소프트웨어 개발']))      # 예전 자유 글 업종은 그대로
        self.assertEqual(interests.facts(company)[1:3], ['상시근로자: 12명', '최근 매출: 3.5억 원'])
        self.assertEqual((interests._value(company, 'employees'), interests._value(company, 'revenue')), ('12명', '3.5억 원'))
        self.assertEqual(interests.size_name('employees', 1200), '1,200명')
        self.assertEqual(interests.size_name('revenue', 0.3), '0.3억 원')
        none = {**company, 'revenue': 0}
        self.assertEqual(interests.facts(none)[2], '최근 매출: 매출 없음')
        self.assertNotIn('revenue', interests.gaps(none))                                 # 0 은 모름이 아니다
        self.assertEqual(interests.known(none), 4)
        self.assertEqual(interests.size_range('revenue', 3.5), (3.5, 3.5))

    def test_matching_uses_exact_numbers_and_whole_bands_only(self):
        exact = interests.clean_company({'region': '강원', 'applicant': '법인 중소기업', 'employees': 3, 'revenue': 3.5}, today=TODAY)
        band = {**exact, 'employees': '2-4', 'revenue': '1-10'}
        said = matching.describe(matching.check('소상공인, 강원 소재, 매출 10억 원 이하', exact, TODAY))
        self.assertIn('소상공인 기준과 대조(상시근로자 3명)', said)
        self.assertIn('최근 매출 충족(3.5억 원, 10억 원 이하)', said)
        self.assertIn('소상공인 기준과 대조(상시근로자 2–4명)', matching.describe(matching.check('소상공인', band, TODAY)))
        self.assertIn('소상공인 여부: 상시근로자 미입력', matching.describe(matching.check('소상공인', {**exact, 'employees': ''}, TODAY)))
        verdicts = lambda text, company: [(key, verdict) for key, verdict, _ in matching.check(text, company, TODAY) if key in ('employees', 'revenue')]
        for text, on_exact, on_band in (
                ('상시근로자 5인 이상', 'no', 'no'), ('상시근로자 수 10인 미만', 'ok', 'ok'), ('상시근로자 3인 이상', 'ok', 'value'),
                ('상시근로자 4인 미만', 'ok', 'value'), ('매출액 3억 원 이상', 'ok', 'value'), ('매출 1억원 이상', 'ok', 'ok'), ('연매출 10억 원 이상', 'no', 'no'),
                ('매출 5천만원 이상', 'ok', 'ok'), ('매출액 4억 원 미만', 'ok', 'value')):
            self.assertEqual([verdict for key, verdict in verdicts(text, exact)], [on_exact], text)
            self.assertEqual([verdict for key, verdict in verdicts(text, band)], [on_band], text)       # 구간이 기준에 걸치면 값만 알린다
        for text in ('상시근로자 300인 이상인 대기업 및 중견기업 등은 지원 대상에서 제외', '상시근로자 10인 이상 기업 우대', '상시근로자 10인 이상 또는 매출 10억 원 이상',
                     '최근 3년 평균 매출액 10억 원 이상', '월 매출 1천만 원 이상', '(상시근로자 10인 이상인 경우 대응자금 20%)'):
            self.assertTrue(all(verdict == 'value' for _, verdict in verdicts(text, exact)), text)      # 뒤집히거나 자격이 아닌 기준은 셈하지 않는다
        self.assertEqual(verdicts('신규 직원 2명 이상 채용', exact), [])
        self.assertEqual(verdicts('상시근로자 5인 이상', {**exact, 'employees': ''}), [('employees', 'missing')])
        self.assertIn('상시근로자 충족(3명, 2인 이상 5인 미만)', matching.describe(matching.check('상시근로자 2인 이상 5인 미만', exact, TODAY)))
        self.assertIn('최근 매출 어긋남(매출 없음, 1억 원 이상)', matching.describe(matching.check('매출 1억 원 이상', {**exact, 'revenue': 0}, TODAY)))

    def test_judgements_never_rise_on_size_checks(self):
        company = interests.clean_company({'region': '강원', 'applicant': '법인 중소기업', 'employees': 3, 'revenue': '1-10'}, today=TODAY)
        table = ('| 공고명 | 신청 자격 | 내 정보 기준 |\n|---|---|---|\n'
                 '| A[1] | 상시근로자 5인 이상 | 확인 필요 — 상시근로자 미입력 |\n'
                 '| B[2] | 상시근로자 5인 이상 | 가능 — 중소기업 |\n'
                 '| C[3] | 매출액 3억 원 이상 | 가능 — 중소기업 |\n'
                 '| D[4] | 상시근로자 10인 미만 | 확인 필요 — 상시근로자 수 확인 |')
        fixed, count = judgements.fix_judgements(table, interests.gaps(company), company, TODAY)
        rows = fixed.split('\n')[2:]
        self.assertTrue(rows[0].endswith('| 확인 필요 — 상시근로자 수(3명) 대조 |'), rows[0])
        self.assertTrue(rows[1].endswith('| 확인 필요 — 상시근로자 어긋남(3명, 5인 이상) |'), rows[1])        # 어긋나면 가능을 낮춘다
        self.assertTrue(rows[2].endswith('| 가능 — 중소기업 |'), rows[2])                                     # 구간(1–10억)이 걸치면 모델의 판정을 둔다
        self.assertTrue(rows[3].startswith('| D[4]') and '확인 필요' in rows[3] and '가능' not in rows[3], rows[3])     # 충족이어도 가능으로 올리지 않는다
        self.assertEqual(count, 3)

    def test_industry_chips_product_and_tag_groups(self):
        self.assertEqual(len(interests.INDUSTRIES), 12)
        self.assertEqual(interests.clean_company({'industry': '정보통신업 (SW)'})['industry'], ['정보통신업(SW)'])      # 정해 둔 이름으로
        self.assertEqual(interests.clean_company({'industry': '식품 제조'})['industry'], ['식품 제조'])
        # 업종은 여러 개: 정해 둔 차례로, 겹치지 않게
        self.assertEqual(interests.clean_company({'industry': ['교육', '제조업', '교육']})['industry'], ['제조업', '교육'])
        self.assertEqual(len(interests.clean_company({'product': '가' * 120})['product']), interests.PRODUCT_CHARS)
        grouped = [tag for _, tags in interests.TAG_GROUPS for tag in tags]
        self.assertEqual(len(interests.TAG_GROUPS), 7)
        self.assertEqual(sorted(grouped), sorted(interests.names()))                    # 정해 둔 분야가 빠짐없이 한 번씩
        self.assertEqual([len(interests.EMPLOYEE_BANDS), len(interests.REVENUE_BANDS)], [7, 6])

    def test_note_tells_the_product_and_how_to_judge_product_conditions(self):
        company = interests.clean_company({'region': '강원', 'applicant': '법인 중소기업', 'product': 'AI 기반 수면무호흡 진단 SW'}, today=TODAY)
        note = interests.note(company, [], TODAY)
        self.assertIn('- 주력 제품·기술: AI 기반 수면무호흡 진단 SW', note)
        self.assertIn('"슬립테크 기업"', note)
        self.assertIn('주력 제품·기술과 대조합니다', note)
        self.assertNotIn('주력 제품·기술 미입력"으로', note.split('주력 제품·기술과 대조합니다')[0])
        blank = interests.note({**company, 'product': ''}, [], TODAY)
        self.assertIn('비어 있음(모름): ', blank)
        self.assertIn('주력 제품·기술', blank.split('비어 있음(모름): ')[1].split('\n')[0])
        self.assertIn('"확인 필요 — 주력 제품·기술 미입력"', blank)
        self.assertNotIn('product', interests.gaps(company))                             # 신청 자격을 글자로 대조하는 항목은 그대로

    def test_possible_needs_the_product_when_the_notice_names_one(self):
        company = interests.clean_company({'region': '강원', 'applicant': '법인 중소기업', 'founded': '2022-03', 'industry': '제조업'}, today=TODAY)
        table = ('| 공고명 | 신청 자격 | 내 정보 기준 |\n|---|---|---|\n'
                 '| A[1] | 강원 소재 의료기기 제조기업 | 가능 — 강원 소재 |\n'
                 '| B[2] | 슬립테크 기업 | 가능 — 중소기업 |\n'
                 '| C[3] | 강원 소재 중소기업, AI 도입 수요기업 | 가능 — 강원 소재 |\n'
                 '| D[4] | 창업 7년 이내 창업기업 | 가능 — 중소기업 |')
        fixed, count = judgements.fix_judgements(table, interests.gaps(company), company, TODAY)
        rows = fixed.split('\n')[2:]
        self.assertEqual(count, 2)
        self.assertTrue(rows[0].endswith('| 확인 필요 — 주력 제품·기술 미입력 |') and rows[1].endswith('| 확인 필요 — 주력 제품·기술 미입력 |'), fixed)
        self.assertTrue(rows[2].endswith('| 가능 — 강원 소재 |') and rows[3].endswith('| 가능 — 중소기업 |'))      # 도입 수요·창업 단계는 제품 조건이 아니다
        known = {**company, 'product': '수면무호흡 진단 의료기기'}
        self.assertEqual(judgements.fix_judgements(table, interests.gaps(known), known, TODAY)[1], 0)      # 주력 제품·기술을 알면 모델의 판정을 둔다

    def test_questionnaire_shows_until_done_or_later_and_only_for_sparse_companies(self):
        self.assertTrue(interests.needs_questionnaire({}))                                # 새 계정
        old = {'company': {'employees': 12, 'industry': '소프트웨어 개발'}, 'conditions': {'region': ['강원']}}
        self.assertTrue(interests.needs_questionnaire(old))                               # 예전 계정: 아는 것이 둘
        self.assertFalse(interests.needs_questionnaire({**old, 'onboarding': 'later'}))
        self.assertFalse(interests.needs_questionnaire({**old, 'onboarding': 'done'}))
        self.assertFalse(interests.needs_questionnaire({'company': {'region': '강원', 'employees': 12, 'industry': '소프트웨어 개발'}}))      # 셋이면 묻지 않는다
        self.assertTrue(interests.needs_questionnaire({'conditions': {'applicant': '개인사업자'}}))     # 예전 첫 만남의 기업 형태 하나
        self.assertEqual(interests.known({**interests.EMPTY, 'product': 'x', 'city': '춘천'}), 0)      # 셈은 신청 자격 항목만

    def test_update_profile_takes_numbers_bands_industry_and_product(self):
        stored = {'company': interests.clean_company({'region': '강원'})}
        result = interests.update({'employees': 12, 'revenue': '3.5억', 'industry': '제조업', 'product': '식품용 포장재'}, lambda: stored['company'],
                                  lambda company: stored.update(company=company))
        self.assertFalse(result.is_error, result.text)
        self.assertEqual({key: stored['company'][key] for key in ('employees', 'revenue', 'industry', 'product')},
                         {'employees': 12, 'revenue': 3.5, 'industry': ['제조업'], 'product': '식품용 포장재'})
        self.assertEqual(json.loads(result.text)['saved'], ['상시근로자 수', '최근 매출', '업종', '주력 제품·기술'])
        self.assertTrue(interests.update({'employees': -3}, lambda: stored['company'], lambda company: None).is_error)
        properties = interests.SPEC['function']['parameters']['properties']
        self.assertEqual(properties['industry']['items']['enum'], list(interests.INDUSTRIES))
        self.assertEqual(properties['places']['items']['properties']['region']['enum'], list(interests.REGIONS))
        self.assertTrue(interests.update({'industry': ['우주 관광']}, lambda: stored['company'], lambda company: None).is_error)      # 도구는 정해 둔 업종만
        self.assertIn('product', properties)
        self.assertIn('10–49명', interests.SPEC['function']['description'])          # 구간으로만 들었으면 구간 이름을 준다
        self.assertIn('지어내지 않는다', interests.SPEC['function']['description'])
        for spoken, key, value in (('1', 'employees', 1), ('0', 'revenue', 0), ('10~49명', 'employees', '10-49'), ('1–10억', 'revenue', '1-10'), ('1인', 'employees', 1)):
            interests.update({key: spoken}, lambda: stored['company'], lambda company: stored.update(company=company))
            self.assertEqual(stored['company'][key], value, spoken)                    # 모델의 "1"·"0" 은 들은 수, 구간 이름은 구간


class QuestionnaireWebTests(unittest.TestCase):
    """설문: 고를 값과 상태, 에이전트 대화에 띄울지, 이대로 찾기(start) · 나중에 · 시트 저장, /?profile=1."""
    setUp = AgentMainTests.setUp
    make_app, client, state, post, settle, database = (AgentMainTests.make_app, AgentMainTests.client, AgentMainTests.state, AgentMainTests.post,
                                                       AgentMainTests.settle, AgentMainTests.database)

    def test_profile_serves_the_choices_and_state(self):
        kim = self.client()
        first = kim.get('/api/profile').json()
        choices = first['choices']
        self.assertEqual([entry['name'] for entry in choices['employees']], ['1인', '2–4명', '5–9명', '10–49명', '50–99명', '100–299명', '300명 이상'])
        self.assertEqual([entry['name'] for entry in choices['revenue']], ['매출 없음', '1억 미만', '1–10억', '10–50억', '50–120억', '120억 이상'])
        self.assertEqual(choices['industries'], list(interests.INDUSTRIES))
        self.assertEqual([group['name'] for group in choices['tag_groups']], ['디지털', '바이오·헬스', '모빌리티·제조', '에너지·환경', '농식품·생활', '문화·서비스', '사업 단계'])
        self.assertIn('춘천', choices['cities']['강원'])
        self.assertNotIn('서울', choices['cities'])                                       # 시·군 목록이 없는 곳은 칩도 없다
        self.assertEqual((first['onboarding'], first['company']['product']), ('', ''))
        self.assertEqual(first['receive'], {'available': True, 'times': ['08:00', '09:00', '10:00', '13:00', '18:00'], 'time': '10:00', 'off': False,
                                            'mail': True, 'mail_ok': True})
        self.assertTrue(self.state(kim)['questionnaire'])                                 # 새 계정은 에이전트 대화에 설문이 뜬다
        self.assertEqual(kim.post('/api/profile', json={'onboarding': 'maybe'}, headers=API).status_code, 400)
        self.assertEqual(kim.post('/api/profile', json={'receive': {'time': '25:00'}}, headers=API).json()['field'], 'receive')
        later = kim.post('/api/profile', json={'onboarding': 'later'}, headers=API).json()
        self.assertEqual(later['onboarding'], 'later')
        self.assertFalse(self.state(kim)['questionnaire'])                                # 나중에: 다시 띄우지 않는다
        self.assertEqual(self.state(kim)['tasks'], [])                                    # 아무것도 만들지 않는다

    def test_existing_accounts_with_old_values_see_it_once_prefilled(self):
        database = self.database()
        database.save_profile('kim', {'company': {'employees': 12, 'industry': '소프트웨어 개발'}, 'conditions': {'region': ['강원']}}, 1.0)
        database.save_task('kim', tasks.clean({'title': tasks.DAILY_TITLE, 'what': 'w', 'kind': tasks.DAILY, 'topics': ['AI·SW'], 'time': '09:00', 'mail': True}))
        kim = self.client()
        self.assertTrue(self.state(kim)['questionnaire'])
        profile = kim.get('/api/profile').json()
        self.assertEqual((profile['company']['employees'], profile['company']['industry'], profile['tags']), (12, ['소프트웨어 개발'], ['인공지능']))
        self.assertEqual((profile['receive']['time'], profile['receive']['mail']), ('09:00', True))
        lee = self.client('lee', 'plain-password')
        self.database().save_profile('lee', {'company': {'region': '강원', 'applicant': '법인 중소기업', 'employees': 7}}, 1.0)
        self.assertFalse(self.state(lee)['questionnaire'])                                # 셋 이상 알면 띄우지 않는다

    def test_start_saves_everything_marks_done_and_starts_the_first_report(self):
        kim = self.client()
        bad = self.post(kim, action='start', company={'founded': '2099-01'}, tags=['인공지능'])
        self.assertEqual((bad.status_code, bad.json()['field']), (400, 'founded'))
        self.assertEqual(self.state(kim)['tasks'], [])                                    # 틀린 값이면 아무것도 저장하지 않는다
        company = {'region': '강원', 'city': '춘천', 'applicant': '법인 중소기업', 'founded': '2022-03', 'employees': '10-49', 'revenue': '1-10',
                   'industry': ['정보통신업(SW)'], 'product': 'AI 기반 수면무호흡 진단 SW', 'certs': ['벤처기업'], 'leader': ['청년']}
        started = self.post(kim, action='start', company=company, tags=['인공지능', '슬립테크'], regions=['강원'], nationwide=True,
                            receive={'time': '13:00', 'mail': False}).json()
        self.assertFalse(started['questionnaire'])
        daily = started['tasks'][0]
        self.assertEqual((daily['time'], daily['mail'], daily['paused'], daily['topics']), ('13:00', False, False, ['인공지능', '슬립테크']))
        self.settle(kim)
        self.assertTrue(self.calls and self.calls[-1][0][-1]['content'].startswith('[맡긴 일 실행]'))      # 그 대화에서 바로 찾기 시작한다(첫 보고)
        profile = kim.get('/api/profile').json()
        self.assertEqual(profile['onboarding'], 'done')
        self.assertEqual({key: profile['company'][key] for key in company}, company)
        self.assertEqual(profile['conditions']['region'], ['강원'])
        self.assertIn('주력 제품·기술: AI 기반 수면무호흡 진단 SW', self.calls[-1][1].system_note)       # 첫 보고에 내 정보가 간다
        again = self.post(kim, action='start', company={**company, 'product': ''}, tags=['인공지능'], receive={'time': ''}).json()
        self.settle(kim)
        self.assertEqual((again['tasks'][0]['paused'], len(again['tasks'])), (True, 1))      # 받지 않음 = 데일리 보고를 멈춰 둔다(첫 찾기는 한다)

    def test_sheet_save_changes_the_daily_report_without_starting_it(self):
        kim = self.client()
        saved = kim.post('/api/profile', json={'company': {'region': '강원'}, 'receive': {'time': '08:00', 'mail': True}, 'onboarding': 'done'}, headers=API).json()
        self.assertEqual((saved['receive']['time'], saved['receive']['off'], saved['onboarding']), ('08:00', False, 'done'))
        state = self.state(kim)
        self.assertEqual((len(state['tasks']), state['tasks'][0]['time'], state['tasks'][0]['mail'], state['running']), (1, '08:00', True, False))
        kim.post('/api/profile', json={'receive': {'time': '', 'mail': True}}, headers=API)
        self.assertTrue(self.state(kim)['tasks'][0]['paused'])
        kim.post('/api/profile', json={'receive': {'time': '18:00', 'mail': False}}, headers=API)
        daily = self.state(kim)['tasks'][0]
        self.assertEqual((daily['time'], daily['paused'], daily['mail']), ('18:00', False, False))
        lee = self.client('lee', 'plain-password')                                       # 메일 주소가 없는 계정은 메일을 켜지 않는다
        lee.post('/api/profile', json={'receive': {'time': '09:00', 'mail': True}}, headers=API)
        self.assertEqual((self.state(lee)['tasks'][0]['mail'], lee.get('/api/profile').json()['receive']['mail_ok']), (False, False))
        mute = self.client('kim')
        self.assertEqual(len(self.state(mute)['tasks']), 1)

    def test_profile_link_survives_the_login_page(self):
        from starlette.testclient import TestClient
        guest = TestClient(self.app, base_url='http://localhost', follow_redirects=False)
        self.assertEqual(guest.get('/?profile=1').headers['location'], '/login?next=profile')
        self.assertEqual(guest.get('/?view=accounts').headers['location'], '/login?next=accounts')
        signed = guest.post('/login', data={'username': 'kim', 'password': PASSWORD, 'next': 'profile'}, headers=ORIGIN)
        self.assertEqual((signed.status_code, signed.headers['location']), (303, '/?profile=1'))
        self.assertEqual(guest.get('/?profile=1').status_code, 200)
        odd = TestClient(self.app, base_url='http://localhost', follow_redirects=False).post('/login', data={'username': 'kim', 'password': PASSWORD, 'next': 'https://evil.test'}, headers=ORIGIN)
        self.assertEqual(odd.headers['location'], '/')                                    # 정해 둔 곳만
        script = guest.get('/static/login.js').text
        self.assertIn("profile: '/?profile=1'", script)
        page = guest.get('/').text
        self.assertIn('/static/conditions.js', page)
        self.assertEqual(guest.get('/static/conditions.js').status_code, 200)
        self.assertIn("get('profile') === '1'", guest.get('/static/app.js').text)

    def test_conditions_are_one_store_for_both_layouts(self):
        kim = self.client()
        kim.post('/api/profile', json={'tags': ['인공지능', '드론']}, headers=API)
        chosen = kim.post('/api/conditions', json={'region': ['강원', '충북'], 'nationwide': False, 'fields': ['드론', '없는 분야'], 'period': {'kind': 'year'}},
                          headers=API).json()['conditions']
        self.assertEqual(chosen, {'region': ['강원', '충북'], 'nationwide': False, 'fields': ['드론'], 'status': EVERY, 'period': {'kind': 'year', 'from': '', 'to': ''}})
        self.assertEqual(kim.get('/api/profile').json()['conditions'], chosen)
        self.assertEqual(kim.get('/api/me').json()['conditions'], chosen)
        self.assertEqual(kim.post('/api/conditions', json={'region': []}, headers=API).json()['conditions']['nationwide'], True)     # 지역이 없으면 전국


class Anonymous:
    """로그인하지 않은 클라이언트."""

    def __init__(self, case):
        from starlette.testclient import TestClient
        self.client = TestClient(case.app, base_url='http://localhost', follow_redirects=False)

    def get(self, path):
        return self.client.get(path)


if __name__ == '__main__':
    unittest.main()


class RelaxKeepsSentenceTests(unittest.TestCase):
    """14라운드 실측: 이유를 괄호 안의 "/"·"·"까지 잘라 "AI 융합 의료기기(SaMD·주력 제품·기술(…)이 …"로 망가뜨렸다."""
    COMPANY = interests.clean_company({'region': '대구', 'city': '북구', 'applicant': '법인 중소기업', 'founded': '2021-05', 'employees': 12, 'revenue': 3.5,
                                       'industry': '정보통신업(SW)', 'product': 'AI 기반 의료영상 분석 SW', 'certs': ['벤처기업']}, today=TODAY)

    def fixed(self, requirement, cell):
        table = f'| 공고명 | 신청 자격 | 내 조건 |\n|---|---|---|\n| A[1] | {requirement} | {cell} |'
        return judgements.fix_judgements(table, interests.gaps(self.COMPANY), self.COMPANY, TODAY)[0].split('\n')[2]

    def test_a_reason_about_other_conditions_is_kept_whole(self):
        for requirement, cell in (
                ('AI 융합 의료기기(SaMD·SiMD) 제품 분야 제조 및 연구개발 중소기업',
                 '확인 필요 — AI 융합 의료기기(SaMD/SiMD) 제조 및 연구개발 중소기업 대상, 주력 제품·기술(AI 의료영상 분석 SW)이 SaMD/SiMD에 해당하는지 확인 필요'),
                ('대구 소재 중소·중견기업 중 5대 신산업(헬스케어, 로봇, 미래모빌리티, ABB, 반도체) 분야 법인기업',
                 '확인 필요 — 대구 5대 신산업(헬스케어, 로봇, 미래모빌리티, ABB, 반도체) 분야 법인기업 대상, 주력 제품·기술(AI 의료영상 분석 SW)이 헬스케어에 해당하는지 확인 필요')):
            with self.subTest(cell=cell):
                self.assertTrue(self.fixed(requirement, cell).endswith(f'| {cell} |'))

    def test_a_piece_only_about_a_met_item_is_still_dropped(self):
        row = self.fixed('대구 소재 중소기업, 의료기기 제조', '확인 필요 — 대구 소재, 의료기기 제조 해당 여부')
        self.assertTrue(row.endswith('| 확인 필요 — 의료기기 제조 해당 여부 · 소재지 충족(대구), 기업 형태 충족(중소기업) |') or
                        row.endswith('| 확인 필요 — 의료기기 제조 해당 여부 · 소재지 충족(대구) |'), row)

    def test_possible_with_something_left_to_check_becomes_check_needed(self):
        # 14라운드 실측: 판정은 가능인데 이유에 확인할 것이 남았다
        cell = '가능 — AI 융합 의료기기(SaMD/SiMD) 제조·R&D 중소기업 대상, 대구 소재 법인 중소기업으로 충족. 의료기기 품목허가(인증·신고) 보유 여부 확인 필요'
        row = self.fixed('AI 융합 의료기기(SaMD·SiMD) 제품 분야 제조 및 연구개발 중소기업', cell)
        self.assertTrue(row.endswith('| 확인 필요 — ' + cell.partition('— ')[2] + ' |'), row)
        for done in ('가능 — 대구 소재 법인 중소기업 대상, 충족', '가능 — 벤처기업 확인서 보유 기업 대상, 벤처기업으로 충족'):
            with self.subTest(done=done):
                self.assertTrue(self.fixed('대구 소재 중소기업', done).endswith(f'| {done} |'))      # 확인서 같은 낱말만으로는 낮추지 않는다

    def test_relaxed_cells_are_left_alone_the_second_time(self):
        cell = '확인 필요 — 소재지 충족(대구), 다른 자격 공고문 확인'
        self.assertTrue(self.fixed('대구 소재 기업', cell).endswith(f'| {cell} |'))
