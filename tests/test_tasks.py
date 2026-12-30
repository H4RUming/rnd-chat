"""데일리 보고의 공고 표(7라운드): 여섯 칸(준비할 것 추가, 내 조건은 맨 끝), 준비할 것을 발췌로 맞추기, 코드가 짧게 바꾼 내 조건에 공고의 조건 되살리기."""
import unittest

from chat import daily_money, daily_report, interests, tables, tasks

DAY = '2026-12-01'
URL = 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId=PBLN_000000000000001'
URL2 = 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId=PBLN_000000000000002'
HEADER = '| 공고명 | 지역 | 신청 마감 | 내용 요약 | 준비할 것 | 내 조건 |\n|---|---|---|---|---|---|\n'
DOCUMENTS = ('▢ 제출서류 구 분 제출서류 비고 필수 수혜기업 지원 신청서 서식1 성실 이행 동의서 서식2 사업자등록증, 법인등기부등본 '
             '-최근 3년 재무제표 국세 및 지방세 납세증명서')
EXCERPT = {'notice_id': 'PBLN_000000000000001', 'documents': [DOCUMENTS], 'eligibility': ['강원 소재 중소기업으로 사전진단을 완료한 기업'],
           'support': ['컨설팅 비용 지원']}


def source(number, url, title, window=''):
    return {'n': number, 'url': url, 'title': title, 'facts': [['접수', window]] if window else [], 'snippet': ''}


class ColumnTests(unittest.TestCase):
    def test_seven_columns_with_prepare_before_my_conditions(self):
        # 8라운드: 내용 요약 → 사업 내용. 9라운드: 지원 금액
        self.assertEqual(tasks.NOTICE_COLUMNS, ('공고명', '지역', '신청 마감', '사업 내용', '지원 금액', '준비할 것', '내 조건'))
        self.assertEqual(tasks.NOTICE_HEADER, '| 공고명 | 지역 | 신청 마감 | 사업 내용 | 지원 금액 | 준비할 것 | 내 조건 |')
        # 12-09: 칸은 공고마다 따로 쓴다(rows). 칸 규칙은 CELL_RULES, 금액 규칙은 MONEY_PROMPT 에 있다
        for expected in ('두 문장으로 풀어 씁니다', '제목을 되풀이하지 않습니다', 'documents', '"공고문 확인"이라고만', '110자 이내', '빈 항목 이름만 적지 않고',
                         '판정은 위 내 정보 안내대로'):
            self.assertIn(expected, tasks.CELL_RULES)
        for expected in ('단계(기간) 하는 일: 금액', '총액은 공고문에 적혀 있을 때만'):
            self.assertIn(expected, daily_money.MONEY_PROMPT)
        header = tasks.NOTICE_HEADER.strip('|').split('|')
        columns = tables.notice_columns(header)
        self.assertEqual(daily_report.prepare_at(columns, [cell.strip() for cell in header]), 5)
        self.assertEqual((columns['region'], columns['summary'], columns['money'], columns['verdict']), (1, 3, 4, 6))

    def test_prepare_column_is_found_even_without_the_mailer_key(self):
        header = ['공고명', '지역', '신청 마감', '내용 요약', '준비할 것', '내 조건']
        columns = {key: value for key, value in tables.notice_columns(header).items() if key != 'prepare'}
        self.assertEqual(daily_report.prepare_at(columns, header), 4)
        self.assertIsNone(daily_report.prepare_at({'title': 0, 'due': 2, 'summary': 3, 'verdict': 4}, ['공고명', '지역', '신청 마감', '내용 요약', '내 조건']))


class PrepareGuardTests(unittest.TestCase):
    def test_items_backed_by_the_excerpt_are_kept(self):
        cell = '지원 신청서 · 성실 이행 동의서 · 사업자등록증 · 국세·지방세 납세증명서 · 사전 진단 완료'
        self.assertEqual(daily_money.checked_prepare(cell, EXCERPT), cell)          # "국세 및 지방세", "사전진단을 완료한"도 같은 말로 본다
        self.assertEqual(daily_money.checked_prepare('최근 3년 재무제표(감사보고서 원본)', EXCERPT), '최근 3년 재무제표')   # 발췌에 없는 비고는 뗀다
        self.assertEqual(daily_money.checked_prepare('사업자등록증, 법인등기부등본', EXCERPT), '사업자등록증 · 법인등기부등본')

    def test_unbacked_items_are_dropped(self):
        self.assertEqual(daily_money.checked_prepare('사업계획서 · 중소기업확인서 · 사업자등록증', EXCERPT), '사업자등록증')
        self.assertEqual(daily_money.checked_prepare('사업계획서 · 4대보험 가입자 명부', EXCERPT), '공고문 확인')

    def test_without_an_excerpt_the_cell_says_check_the_notice(self):
        self.assertEqual(daily_money.checked_prepare('사업자등록증 · 재무제표', None), '공고문 확인')
        self.assertEqual(daily_money.checked_prepare('사업자등록증', {'documents': [], 'eligibility': [], 'error': ''}), '공고문 확인')
        self.assertEqual(daily_money.checked_prepare('', EXCERPT), '공고문 확인')

    def test_at_most_five_items(self):
        many = {'documents': ['신청서 동의서 계획서 확인서 증명서 등본 명부']}
        self.assertEqual(daily_money.checked_prepare('신청서 · 동의서 · 계획서 · 확인서 · 증명서 · 등본 · 명부', many), '신청서 · 동의서 · 계획서 · 확인서 · 증명서')

    def test_fix_report_checks_the_prepare_column_per_row(self):
        answer = (HEADER + '| 컨설팅[1] | 강원 | 2026-12-05 | 컨설팅 비용 지원 | 사업계획서 · 사업자등록증 · 국세·지방세 납세증명서 | 확인 필요 — x |\n'
                  '| 바우처[2] | 전국 | 2026-12-31 | 바우처 지원 | 사업자등록증 · 재무제표 | 확인 필요 — y |\n')
        fixed, _ = daily_report.fix_report(answer, [source(1, URL, '컨설팅'), source(2, URL2, '바우처')], DAY, None, None,
                                    {'PBLN_000000000000001': EXCERPT})
        rows = [tables.cells(line) for line in fixed.split('\n') if line.startswith('| ') and '[' in line]
        self.assertEqual(rows[0][4], '사업자등록증 · 국세·지방세 납세증명서')
        self.assertEqual(rows[1][4], '공고문 확인')                           # 이 공고의 발췌는 받지 못했다
        self.assertEqual([row[5] for row in rows], ['확인 필요 — x', '확인 필요 — y'])


class ReasonTests(unittest.TestCase):
    COMPANY = interests.company_of({'company': {'region': '강원', 'city': '춘천', 'applicant': '법인 중소기업', 'founded': '2022-03'}})

    def test_notice_conditions_stay_in_front_of_the_code_reason(self):
        self.assertEqual(daily_report.enrich_reason('가능 — 의료기기 제조기업 대상, AI 진단 SW로 충족', '확인 필요 — 주력 제품·기술 미입력'),
                         '확인 필요 — 의료기기 제조기업 대상, 주력 제품·기술 미입력')
        self.assertEqual(daily_report.enrich_reason('가능 — 제조업·정보통신업 중소기업만 신청 가능, 강원 소재로 충족', '확인 필요 — 업종 미입력'),
                         '확인 필요 — 제조업·정보통신업 중소기업만 신청 가능, 업종 미입력')
        self.assertEqual(daily_report.enrich_reason('가능 — 강원 소재 중소기업 대상, 매출 미입력(매출 10억 원 이상)', '확인 필요 — 매출 미입력'),
                         '확인 필요 — 강원 소재 중소기업 대상, 매출 10억 원 이상, 매출 미입력')

    def test_affirmations_and_plain_facts_are_not_kept(self):
        self.assertEqual(daily_report.enrich_reason('가능 — 강원 소재', '확인 필요 — 업종 미입력'), '확인 필요 — 업종 미입력')
        self.assertEqual(daily_report.enrich_reason('가능 — 춘천 소재 법인으로 해당', '확인 필요 — 업종 미입력'), '확인 필요 — 업종 미입력')
        self.assertEqual(daily_report.enrich_reason('가능 — 업력 7년 이내 기업, 4년으로 충족', '확인 필요 — 업력 조건 확인(4년)'),
                         '확인 필요 — 업력 7년 이내 기업, 업력 조건 확인(4년)')                # 코드가 쓴 다른 짧은 이유에도 공고의 조건을 되살린다

    def test_detailed_reason_survives_relax(self):
        # 실측(7라운드): 코드가 이유를 가운뎃점에서 잘라 "제조업·업종 미입력 · 기업 형태 충족(중소기업)"으로 망가뜨렸다
        company = {'region': '강원', 'city': '춘천', 'applicant': '법인 중소기업', 'founded': '2022-03', 'certs': ['벤처기업']}
        missing = interests.gaps(company)
        for written, coded in (('확인 필요 — 제조업·정보통신업 중소기업만 신청 가능, 업종 미입력', '확인 필요 — 제조업·업종 미입력 · 기업 형태 충족(중소기업)'),
                               ('확인 필요 — AI 융합 의료기기 제조·R&D 중소기업 대상, 주력 제품·기술 미입력',
                                '확인 필요 — AI 융합 의료기기 제조·주력 제품·기술 미입력 · 기업 형태 충족(중소기업)')):
            with self.subTest(written=written):
                self.assertTrue(daily_report.keeps_reason(written, coded, missing, company))
        self.assertFalse(daily_report.keeps_reason('확인 필요 — 강원 소재 기업 대상, 소재지 미입력', '확인 필요 — 소재지(강원 춘천) 대조', missing, company))   # 지난 정보
        self.assertFalse(daily_report.keeps_reason('가능 — 제조업 대상', '확인 필요 — 업종 미입력', missing, company))          # 판정이 바뀐 줄
        self.assertFalse(daily_report.keeps_reason('확인 필요 — 주력 제품·기술 미입력', '확인 필요 — 소재지 충족', missing, {**company, 'product': 'AI 진단 SW'}))

    def test_fix_report_keeps_the_detailed_reason(self):
        answer = HEADER + '| 정보보호[1] | 강원 | 2026-12-31 | 보안 컨설팅 지원 | 공고문 확인 | 확인 필요 — 제조업·정보통신업 중소기업만 신청 가능, 업종 미입력 |\n'
        excerpts = {'PBLN_000000000000001': {'notice_id': 'PBLN_000000000000001', 'eligibility': ['강원 소재 제조업·정보통신업 중소기업'],
                                             'support': ['보안 컨설팅 지원']}}
        fixed, _ = daily_report.fix_report(answer, [source(1, URL, '정보보호')], DAY, interests.gaps(self.COMPANY), self.COMPANY, excerpts)
        self.assertIn('| 확인 필요 — 제조업·정보통신업 중소기업만 신청 가능, 업종 미입력 |', fixed)

    def test_long_reasons_keep_the_code_reason(self):
        original = '가능 — ' + ', '.join(f'조건{index} 기업 대상 {"가" * 20}' for index in range(6))
        enriched = daily_report.enrich_reason(original, '확인 필요 — 업종 미입력')
        self.assertTrue(enriched.endswith(', 업종 미입력'))
        self.assertLessEqual(len(enriched.partition('—')[2].strip()), daily_report.REASON_CHARS)

    def test_fix_report_enriches_a_code_downgrade(self):
        answer = HEADER + '| 의료기기[1] | 전국 | 2026-12-31 | 임상실증 지원 | 공고문 확인 | 가능 — 의료기기 제조기업 대상, AI 진단 SW로 충족 |\n'
        excerpts = {'PBLN_000000000000001': {'notice_id': 'PBLN_000000000000001', 'eligibility': ['AI 융합 의료기기 제조기업'],
                                             'support': ['임상실증 지원']}}
        fixed, _ = daily_report.fix_report(answer, [source(1, URL, '의료기기')], DAY, interests.gaps(self.COMPANY), self.COMPANY, excerpts)
        self.assertIn('| 확인 필요 — 의료기기 제조기업 대상, 업종 미입력 |', fixed)      # 제조기업 대상인데 업종이 비어 있다
        self.assertIn('| 공고문 확인 |', fixed)

    def test_reasons_up_to_the_limit_are_kept_whole(self):
        reason = '확인 필요 — 강원 소재 중소기업, 제조업·정보통신업·침해사고 피해기업, 24~25년 선정기업 재신청 불가(피해기업 제외), 대표자 동일 다수 기업 1개만'
        answer = HEADER + f'| 공고[1] | 전국 | 2026-12-05 | 요약 | 공고문 확인 | {reason} |\n'
        self.assertIn(f'| {reason} |', daily_report.fix_report(answer, [source(1, URL, '공고')], DAY, None, None, {})[0])
        longer = reason + ', 휴·폐업 기업 및 국세·지방세 체납 기업 제외, 금융기관 채무불이행 기업 제외'
        fixed = daily_report.fix_report(answer.replace(reason, longer), [source(1, URL, '공고')], DAY, None, None, {})[0]
        self.assertIn(f'| {reason}, 휴·폐업 기업 및 국세·지방세 체납 기업 제외 |', fixed)


if __name__ == '__main__':
    unittest.main()


class ReferenceTests(unittest.TestCase):
    def test_trailing_reference_list_is_removed(self):
        body = '이번 주 마감 1건\n\n**챙길 일**\n\n없음'
        tail = '\n\n[1] https://www.bizinfo.go.kr/a?pblancId=PBLN_000000000000001\n[10] https://www.bizinfo.go.kr/a?pblancId=PBLN_000000000000002\n'
        self.assertEqual(daily_report.trim_references(body + tail), body)
        self.assertEqual(daily_report.trim_references(body), body)
        middle = '[1] https://example.com/a\n\n**새 공고**\n\n없음'          # 끝이 아닌 곳의 주소 줄은 둔다
        self.assertEqual(daily_report.trim_references(middle), middle)
