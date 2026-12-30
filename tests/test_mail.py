"""데일리 보고 메일: 공고 카드(마감 배지·내 조건 배지·카드 전체 링크), 머리와 꼬리, 글 본문, 회사 정보 단추, 보고 프롬프트의 칸,
보고의 공고 표를 원자료와 맞추기(마감일·내 조건·요약의 숫자)."""
import asyncio
import json
import re
import unittest
from datetime import date
from types import SimpleNamespace

from chat import conditions, daily_money, daily_report, interests, judgements, mailer, matching, tables, tasks
from chat.tools import ToolResult

DAY = '2026-12-01'
TODAY = date(2026, 12, 1)
URL = 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId=PBLN_000000000000001'
URL2 = 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId=PBLN_000000000000002'
HERE_ROW = '| 공고명 | 지역 | 신청 마감 | 내용 요약 | 내 조건 |\n|---|---|---|---|---|\n| 공고[1] | 전국 | 2026-12-05 | 요약 | {} |\n'
HEADER = '| 공고명 | 지역 | 신청 마감 | 내용 요약 | 내 조건 |\n|---|---|---|---|---|\n'
SIX = '| 공고명 | 지역 | 신청 마감 | 내용 요약 | 준비할 것 | 내 조건 |\n|---|---|---|---|---|---|\n'          # 7라운드부터의 공고 표


def source(number, url, title, window=''):
    return {'n': number, 'url': url, 'title': title, 'facts': [['접수', window]] if window else [], 'snippet': ''}


def cards_of(page):
    """카드(흰 바탕 표)들의 HTML."""
    return re.findall(r'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#ffffff".*?</table>', page, re.S)


class DeadlineTests(unittest.TestCase):
    def test_days_left_are_counted_by_code_from_the_date(self):
        cases = {'2026-12-01': ('오늘 마감', mailer._SOON), '2026-12-02': ('D-1', mailer._SOON), '2026-12-04': ('D-3', mailer._SOON),
                 '2026-12-05': ('D-4', mailer._LATER), '2026-12-31': ('D-30', mailer._LATER), '2026-11-30': ('마감', mailer._PAST)}
        for written, expected in cases.items():
            with self.subTest(written=written):
                self.assertEqual(mailer.dday(tables.due_date(written, TODAY), TODAY), expected)

    def test_dates_are_read_in_common_shapes_and_unreadable_ones_give_none(self):
        self.assertEqual(tables.due_date('2026.12.05', TODAY), date(2026, 12, 5))
        self.assertEqual(tables.due_date('2026-11-20 ~ 2026-12-05', TODAY), date(2026, 12, 5))      # 접수 기간이면 끝 날
        self.assertEqual(tables.due_date('**2026년 12월 9일**', TODAY), date(2026, 12, 9))
        self.assertEqual(tables.due_date('1월 5일', TODAY), date(2027, 1, 5))                       # 연도가 없으면 가까운 쪽 해
        self.assertEqual(tables.due_date('12-03', TODAY), date(2026, 12, 3))
        for written in ('상시', '예산 소진 시', '', '공고문 확인 필요', '2026-13-40'):
            self.assertIsNone(tables.due_date(written, TODAY), written)

    def test_verdict_cell_is_split_into_label_and_reason(self):
        self.assertEqual(tables.verdict('가능 — 강원 소재·중소기업'), ('가능', '강원 소재·중소기업'))
        self.assertEqual(tables.verdict('**확인  필요** - 업종 미입력'), ('확인 필요', '업종 미입력'))
        self.assertEqual(tables.verdict('불가: 예비창업자 전용'), ('불가', '예비창업자 전용'))
        self.assertEqual(tables.verdict('불가능하지 않음'), ('', '불가능하지 않음'))
        self.assertEqual(tables.verdict('중소벤처기업부'), ('', '중소벤처기업부'))


class CardTests(unittest.TestCase):
    def render(self, body, sources, **more):
        return mailer.render(body, sources, '데일리 보고 · 12월 1일', 'https://rnd.test', day=DAY, **more)

    def test_notice_rows_become_cards_linked_as_a_whole(self):
        body = HEADER + ('| 강원 AI 바우처[1] | 강원 | 2026-12-05 | AI 솔루션 도입비를 기업당 최대 5천만 원 지원 | 확인 필요 — 업종 미입력 |\n'
                         '| 디지털헬스 실증[2] | 전국 | 2026-12-01 | 실증 비용 지원 | 가능 — 강원 소재·중소기업 |\n')
        page, plain = self.render(body, [source(1, URL, '강원 AI 바우처'), source(2, URL2, '디지털헬스 실증')])
        first, second = cards_of(page)
        # 칸마다(공고명·지역과 마감·요약·내 조건) 같은 공고로 가는 링크이고, 링크 안에 링크가 없다
        self.assertEqual(re.findall(r'<a href="([^"]+)"', first), [URL.replace('&', '&amp;')] * 5)     # 블록 넷 + "공고문 보기"(준비할 것 칸이 없던 옛 보고)
        self.assertEqual(re.findall(r'<a href="([^"]+)"', second), [URL2] * 5)
        self.assertIn(f'font-weight:700;line-height:1.45;color:{mailer._LINK}', first)              # 링크라는 표시: 공고명은 링크 색
        self.assertIn('공고문 보기 &rsaquo;</a>', first)
        self.assertNotIn('<a ', ''.join(re.findall(r'<a [^>]*>(.*?)</a>', first, re.S)))
        self.assertIn('display:block', first)
        self.assertIn('font-size:18px;font-weight:700', first)                                  # 공고명
        self.assertIn('강원 · 12월 5일 마감 <span', first)
        self.assertIn('>D-4</span>', first)
        self.assertIn('>오늘 마감</span>', second)
        self.assertNotIn('[1]', first)                                                           # 출처 번호는 카드에서 뺀다(카드가 링크다)
        self.assertIn(f'background:{mailer.VERDICTS["확인 필요"][0]};color:{mailer.VERDICTS["확인 필요"][1]}', first)
        self.assertIn('>확인 필요</span>&nbsp; 업종 미입력', first)
        self.assertIn(f'background:{mailer.VERDICTS["가능"][0]};color:{mailer.VERDICTS["가능"][1]}', second)
        self.assertNotIn('출처</div>', page)                                                      # 모두 카드의 링크로 쓰였다
        self.assertIn('max-width:600px', page)
        self.assertIn('font-size:16px', page)
        self.assertIn('강원 AI 바우처\n강원 · 12월 5일 마감 (D-4)\nAI 솔루션 도입비를 기업당 최대 5천만 원 지원\n내 조건: 확인 필요 — 업종 미입력\n' + URL, plain)
        self.assertIn('디지털헬스 실증\n전국 · 12월 1일 마감 (오늘 마감)', plain)

    def test_prepare_column_becomes_chips_under_my_conditions(self):
        body = SIX + ('| 강원 AI 바우처[1] | 강원 | 2026-12-05 | 도입비 지원 | 사업계획서 · 중소기업확인서 · 국세·지방세 납세증명서[1] | '
                      '확인 필요 — 제조업·정보통신업 중소기업만 신청 가능, 업종 미입력 |\n'
                      '| 디지털헬스 실증[2] | 전국 | 2026-12-20 | 실증 비용 지원 | 공고문 확인 | 가능 — 강원 소재 중소기업 대상, 춘천 소재 법인으로 충족 |\n')
        page, plain = self.render(body, [source(1, URL, 'a'), source(2, URL2, 'b')])
        first, second = cards_of(page)
        self.assertEqual(re.findall(r'<a href="([^"]+)"', first), [URL.replace('&', '&amp;')] * 6)     # 블록 넷 + 준비할 것 + "공고문 보기"
        self.assertEqual(re.findall(r'<a href="([^"]+)"', second), [URL2] * 5)                      # "공고문 확인"은 싣지 않는다
        chips = re.findall(r'<span style="display:inline-block;margin:0 2px 6px 0[^"]*">([^<]*)</span>', first)
        self.assertEqual(chips, ['사업계획서', '중소기업확인서', '국세·지방세 납세증명서'])          # 빈칸 없는 가운뎃점은 한 낱말
        self.assertIn('>준비할 것</span>', first)
        self.assertLess(first.index('업종 미입력'), first.index('>준비할 것</span>'))               # 내 조건 아래에
        self.assertNotIn('준비할 것', second)
        self.assertNotIn('공고문 확인', page)
        self.assertNotIn('준비할 것 · ', page)                                                      # 회색 덧붙임 줄(extra)이 아니다
        self.assertIn('font-size:15.5px;line-height:1.65;color:#18181b', first)                     # 긴 이유는 본문 글자로
        self.assertIn('내 조건: 확인 필요 — 제조업·정보통신업 중소기업만 신청 가능, 업종 미입력\n'
                      '준비할 것: 사업계획서 · 중소기업확인서 · 국세·지방세 납세증명서\n' + URL, plain)
        self.assertIn('내 조건: 가능 — 강원 소재 중소기업 대상, 춘천 소재 법인으로 충족\n' + URL2, plain)

    def test_money_column_is_a_labelled_block_one_line_per_stage(self):
        seven = tasks.NOTICE_HEADER + '\n|' + '---|' * len(tasks.NOTICE_COLUMNS) + '\n'
        body = seven + ('| AI 공정 실증[1] | 전국 | 2026-12-20 | 공정에 AI를 붙이는 사업. | 1단계(6개월) 진단·설계: 최대 5천만 원 · 2단계(1년) 구축·실증: 최대 2억 원 '
                        '| 사업계획서 | 가능 — 중소기업 대상, 충족 |\n'
                        '| 디지털헬스 실증[2] | 전국 | 2026-12-20 | 실증 사업. | 공고문 확인 | 공고문 확인 | 가능 — x |\n')
        page, plain = self.render(body, [source(1, URL, 'a'), source(2, URL2, 'b')])
        first, second = cards_of(page)
        self.assertIn('>지원 금액</span>1단계(6개월) 진단·설계: <strong>최대 5천만 원</strong><br>2단계(1년) 구축·실증: <strong>최대 2억 원</strong>', first)
        self.assertLess(first.index('공정에 AI를'), first.index('>지원 금액<'))                  # 사업 내용 아래, 나뉨 선 위
        self.assertLess(first.index('>지원 금액<'), first.index('height:1px'))
        self.assertNotIn('지원 금액', second)                                                   # "공고문 확인"은 싣지 않는다
        self.assertNotIn('지원 금액 · ', page)                                                  # 회색 덧붙임 줄(extra)이 아니다
        self.assertIn('공정에 AI를 붙이는 사업.\n지원 금액: 1단계(6개월) 진단·설계: 최대 5천만 원 · 2단계(1년) 구축·실증: 최대 2억 원\n', plain)
        columns = tables.notice_columns(['공고명', '신청 마감', '사업 내용', '지원 금액', '내 조건'])
        self.assertEqual((columns['summary'], columns['money'], columns['extra']), (2, 3, []))
        old = tables.notice_columns(['공고명', '신청 마감', '지원 내용', '내 조건'])               # 옛 보고의 "지원 내용"은 사업 내용으로 읽는다
        self.assertEqual((old['summary'], old['money']), (2, None))

    def test_prepare_column_is_found_and_unknown_items_are_dropped(self):
        columns = tables.notice_columns(['공고명', '지역', '신청 마감', '내용 요약', '준비할 것', '내 조건'])
        self.assertEqual({key: columns[key] for key in ('summary', 'prepare', 'verdict')}, {'summary': 3, 'prepare': 4, 'verdict': 5})
        self.assertEqual(columns['extra'], [])
        self.assertEqual(tables.notice_columns(['공고명', '마감', '제출 서류'])['prepare'], 2)
        self.assertIsNone(tables.notice_columns(['공고명', '지역', '신청 마감', '내용 요약', '내 조건'])['prepare'])
        for unknown in ('공고문 확인', '**공고문 확인**', '공고문 확인 필요', '', ' · '):
            self.assertEqual(mailer.prepare_items(unknown), [], unknown)
        self.assertEqual(mailer.prepare_items('사업계획서<br>사전 진단 완료 · 사업자등록증[3]'), ['사업계획서', '사전 진단 완료', '사업자등록증'])
        # 칸이 비어도 카드는 그대로, 링크 없는 줄의 칩은 링크 없이 이스케이프된다
        page, _ = self.render(SIX + '| 번호 없는 공고 | 전국 | 2026-12-10 | 요약 | <b>서식</b> · 확인서 | |\n', [])
        card, = cards_of(page)
        self.assertNotIn('<a ', card)
        self.assertNotIn('<b>', card)
        self.assertIn('&lt;b&gt;서식&lt;/b&gt;</span>', card)

    def test_verdict_badges_and_past_or_unreadable_deadlines(self):
        body = HEADER + ('| 마감된 공고[1] | 전국 | 2026-11-28 | 요약 | 불가 — 예비창업자 전용 |\n'
                         '| 상시 공고[2] | 전국 | 상시 | 요약 | 소관 부처 |\n')
        page, plain = self.render(body, [source(1, URL, 'a'), source(2, URL2, 'b')])
        closed, always = cards_of(page)
        self.assertIn('>마감</span>', closed)
        self.assertIn(f'background:{mailer.VERDICTS["불가"][0]}', closed)
        self.assertIn('전국 · 상시', always)
        self.assertNotIn('D-', always)
        self.assertNotIn('border-radius:10px', always.split('전국 · 상시')[1].split('</a>')[0])     # 마감 배지가 없다
        self.assertIn('소관 부처', always)                                                         # 판정 낱말이 없으면 배지 없이 글만
        self.assertIn('내 조건: 소관 부처', plain)

    def test_cards_are_escaped_and_only_source_urls_become_links(self):
        body = HEADER + ('| <script>alert(1)</script> 공고[1] | 전국 | 2026-12-10 | **핵심** <img src=x onerror=alert(1)> | 가능 — "따옴표" |\n'
                         '| 번호 없는 공고 | 전국 | 2026-12-10 | 요약 [원문](https://evil.example) | 확인 필요 — 이유 |\n'
                         '| 위험한 주소[2] | 전국 | 2026-12-10 | 요약 | 확인 필요 — 이유 |\n')
        page, plain = self.render(body, [source(1, URL, 't'), source(2, 'javascript:alert(1)', 'x')])
        first, bare, risky = cards_of(page)
        self.assertNotIn('<script>', page)
        self.assertNotIn('<img', page)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt; 공고', first)
        self.assertIn('<strong>핵심</strong>', first)
        self.assertNotIn('<a ', bare)                                                             # 출처가 없는 줄은 링크 없이
        self.assertNotIn("공고문 보기", bare)                                                      # 링크가 없으면 링크 표시도 없다
        self.assertNotIn('evil.example"', page)                                                   # 모델이 쓴 주소는 링크가 되지 않는다
        self.assertNotIn('<a ', risky)
        self.assertNotIn('javascript:', page)
        self.assertNotIn('javascript:', plain)

    def test_other_tables_and_paragraphs_keep_their_meaning(self):
        body = ('맨 위 문단[1].\n\n| 항목 | 값 |\n|---|---|\n| 예산 | 3억 원[1] |\n\n- 하나\n- 둘\n')
        page, plain = mailer.render(body, [source(1, URL, '자료')], '강원 정리', 'https://rnd.test')
        self.assertEqual(cards_of(page), [])
        self.assertIn('<th style=', page)
        self.assertIn('>예산</td>', page)
        self.assertIn('3억 원<sup', page)
        self.assertIn(f'href="{URL.replace("&", "&amp;")}"', page)                                # 출처 번호는 링크로 남는다
        self.assertIn('출처</div>', page)
        self.assertIn('<li style="margin:4px 0;line-height:1.6">하나</li>', page)
        self.assertIn('>강원 정리</h1>', page)
        self.assertIn('>이어서 묻기</a>', page)                                                   # 대화에서 보낸 메일
        self.assertNotIn('받는 시각', page)
        self.assertIn('항목 | 값\n예산 | 3억 원[1]', plain)
        self.assertIn('- 하나\n- 둘', plain)
        self.assertIn(f'[1] 자료 — {URL}', plain)

    def test_daily_header_footer_and_profile_button(self):
        body = ('이번 주 마감 1건 · 새 공고 1건\n\n**이번 주 마감**\n\n' + HEADER + '| 가[1] | 강원 | 2026-12-03 | 요약 | 가능 — 이유 |\n\n'
                '**새 공고**\n\n' + HEADER + '| 나[2] | 전국 | 2026-12-20 | 요약 | 확인 필요 — 이유 |\n\n| 참고 | 값 |\n|---|---|\n| x | y |\n\n'
                '**지금 신청할 수 있는 공고**\n\n없음\n')
        page, plain = self.render(body, [source(1, URL, '가'), source(2, URL2, '나')], kind=mailer.DAILY, scope='강원 · 법인 중소기업',
                                  setup='https://rnd.test/?profile=1')
        self.assertIn('>R&amp;D 검색 · 데일리 보고</div>', page)
        self.assertIn('>12월 1일 (화)</h1>', page)
        self.assertIn('새 공고 <b style="color:#18181b">1</b> · 이번 주 마감 <b style="color:#18181b">1</b> · 지금 신청 가능 <b style="color:#18181b">0</b>', page)
        self.assertNotIn('이번 주 마감 1건', page)                                                # 첫 줄은 머리의 요점으로 옮긴다(본문에 두 번 싣지 않는다)
        self.assertIn('>강원 · 법인 중소기업</div>', page)
        self.assertIn('href="https://rnd.test/?profile=1"', page)
        self.assertIn('>회사 정보 고르기</a>', page)
        self.assertIn('>이번 주 마감</h2>', page)
        self.assertIn('>에이전트에서 이어서 보기</a>', page)
        self.assertEqual(page.count('받는 시각·조건은 에이전트의 내 조건에서 바꿀 수 있습니다.'), 1)
        self.assertEqual(len(cards_of(page)), 2)
        self.assertTrue(plain.startswith('R&D 검색 · 데일리 보고\n12월 1일 (화)\n새 공고 1 · 이번 주 마감 1 · 지금 신청 가능 0\n강원 · 법인 중소기업\n'
                                         '회사 정보 고르기: https://rnd.test/?profile=1\n\n■ 이번 주 마감\n\n가\n강원 · 12월 3일 마감 (D-2)'), plain)
        self.assertTrue(plain.endswith('\n\nhttps://rnd.test'))
        bare, _ = self.render(body, [source(1, URL, '가')], kind=mailer.DAILY)
        self.assertNotIn('회사 정보 고르기', bare)

    def test_profile_button_goes_to_users_with_fewer_than_three_known_facts(self):
        def mail(company):
            return tasks.daily_mail(interests.company_of({'company': company}), '강원 · 전국 포함', ['인공지능', '디지털헬스', '바이오'], 'https://rnd.test')
        self.assertEqual(mail({}), {'scope': '강원 · 전국 포함 · 인공지능 외 2', 'setup': 'https://rnd.test/?profile=1'})
        self.assertEqual(mail({'region': '강원', 'applicant': '법인 중소기업'})['setup'], 'https://rnd.test/?profile=1')
        full = mail({'region': '강원', 'applicant': '법인 중소기업', 'founded': '2022-03'})
        self.assertEqual(full, {'scope': '강원 · 전국 포함 · 법인 중소기업 · 인공지능 외 2', 'setup': ''})
        self.assertEqual(tasks.daily_mail(interests.company_of({}), '전국', [], '')['setup'], '')      # 앱 주소가 없으면 단추도 없다


class ReportPromptTests(unittest.TestCase):
    def test_daily_prompt_asks_for_the_seven_notice_columns(self):
        order = tasks.instruction({'kind': tasks.DAILY, 'topics': ['인공지능'], 'title': '데일리 보고', 'what': 'x'}, DAY)
        self.assertEqual(tasks.NOTICE_HEADER, '| 공고명 | 지역 | 신청 마감 | 사업 내용 | 지원 금액 | 준비할 것 | 내 조건 |')
        # 12-09: 에이전트는 고르기만 한다("- [12]"). 표·칸은 코드가 공고마다 따로 쓴다
        for expected in ('get_history_requirements', '"- [12]"', '표는 쓰지 않습니다', '**이번 주 마감**', '**새 공고**', '**지금 신청할 수 있는 공고**'):
            self.assertIn(expected, order)
        self.assertNotIn(tasks.NOTICE_HEADER, order)
        for expected in ('발췌에 없는 목적·대상·조건은 쓰지 않습니다', '가능 / 확인 필요 / 불가', '"가능"이라 쓰지 않고'):
            self.assertIn(expected, tasks.CELL_RULES)
        self.assertIn('더하거나 월 금액에', daily_money.MONEY_PROMPT)
        self.assertNotIn('소관', order)
        self.assertEqual(tables.notice_columns(tasks.NOTICE_HEADER.strip('|').split('|'))['extra'], [])      # 메일이 칸마다 자리를 안다

    def test_tally_counts_only_notice_tables(self):
        answer = ('요점\n\n**이번 주 마감**\n\n' + HEADER + '| a | 전국 | 2026-12-02 | s | 가능 — x |\n\n| 참고 | 값 |\n|---|---|\n| x | y |\n| z | w |\n\n'
                  '**새 공고**\n\n없음\n')
        self.assertEqual(tasks.tally(answer), {'마감': 1, '새 공고': 0})


class PreambleTests(unittest.TestCase):
    def test_working_notes_before_the_report_are_cut(self):
        # 실측: 모델이 고르던 메모(공고 번호 목록, "분류:")를 요점 줄 앞에 그대로 적었다
        notes = '**분야·주제 직접 맞는 공고:**\n\n- PBLN_000000000128022: AI데이터센터 — AI\n\n**분류:**\n\n- 이번 주 마감: 128022\n\n'
        report = '**이번 주 마감 1건 · 새 공고 0건**\n\n**이번 주 마감**\n\n' + HEADER + '| 가[1] | 전국 | 2026-12-03 | 요약 | 가능 — x |\n'
        self.assertEqual(daily_report.trim_preamble(notes + report), report.strip())
        self.assertEqual(daily_report.trim_preamble('메모\n\n**이번 주 마감**\n\n없음'), '**이번 주 마감**\n\n없음')      # 요점 줄이 없으면 첫 부분 앞에서
        self.assertEqual(daily_report.trim_preamble(report), report)
        self.assertEqual(daily_report.trim_preamble('새 소식 없음'), '새 소식 없음')
        page, _ = mailer.render(report, [source(1, URL, '가')], 't', day=DAY, kind=mailer.DAILY)
        self.assertNotIn('1건 · 새 공고 0건', page)                                                  # 굵게 쓴 요점 줄도 머리로 옮긴다
        self.assertIn('>이번 주 마감</h2>', page)

    def test_unbacked_amounts_inside_brackets_go_with_their_bracket(self):
        self.assertEqual(daily_money.unbacked('인허가 컨설팅 지원(1개사 최대 2억 원)', '지원금액 10,000천원 이내'), '인허가 컨설팅 지원')
        self.assertEqual(daily_money.unbacked('컨설팅 지원(1개사 최대 1천만 원)', '지원금액 10,000천원 이내'), '컨설팅 지원(1개사 최대 1천만 원)')
        self.assertEqual(daily_money.unbacked('설비비 최대 15억 원(국비 70%) 지원', '국비 70%'), '설비비 (국비 70%) 지원')      # 근거 있는 비율은 남는다
        self.assertEqual(daily_money.unbacked('최대 9억 원', ''), '지원 내용 공고문 확인 필요')
        # 실측: 공고문의 천원 단위를 만 원으로 바꾸며 10배 틀렸다("10,000천원" → "1억 원", "19,200천원" → "19,200만 원", "400천 원" → "400만원")
        backing = '지원금액 : 10,000천원 이내 정부지원금 16,000천원 총사업비 19,200천원 기업부담 10% 민간부담 20% (기업당 400천 원 내외 지원)'
        self.assertEqual(daily_money.unbacked('인허가 컨설팅·임상시험지원, 1개 기업 1억 원 이내(기업부담 10% 이상)', backing),
                         '인허가 컨설팅·임상시험지원 (기업부담 10% 이상)')
        self.assertEqual(daily_money.unbacked('임상실증 지원, 정부지원금 최대 1,600만 원(총사업비 19,200만 원, 민간부담 20%)', backing),
                         '임상실증 지원, 정부지원금 최대 1,600만 원(민간부담 20%)')
        self.assertEqual(daily_money.unbacked('샘플 구입·홍보 지원(기업당 400만원 내외)', backing), '샘플 구입·홍보 지원')
        self.assertEqual(daily_money.unbacked('샘플 구입·홍보 지원(기업당 40만 원 내외)', backing), '샘플 구입·홍보 지원(기업당 40만 원 내외)')


class DescriptionTests(unittest.TestCase):
    """8라운드: "사업 내용"은 어떤 사업인지 + 받는 것, 두 문장. 코드는 문장마다 덜어 낼 뿐 지어 넣지 않는다."""
    def test_sentences_are_kept_whole(self):
        two = '제조 중소기업이 공장 설비에 AI를 붙이도록 전문기관이 진단부터 실증까지 함께하는 사업. 기업당 최대 5천만 원, 사업비의 70% 지원.'
        self.assertEqual(daily_money.short_description(two), two)
        three = '클라우드 보안 서비스를 써 보게 돕는 사업입니다.서비스 이용료의 90%, 기업당 최대 405만원 지원. 셋째 문장.'
        self.assertEqual(daily_money.short_description(three), '클라우드 보안 서비스를 써 보게 돕는 사업입니다. 서비스 이용료의 90%, 기업당 최대 405만원 지원.')
        # 문장 안에서는 자르지 않는다(실측: 쉼표 대목으로 덜어 내니 목록 가운데서 끊겼다). 너무 길면 둘째 문장을 통째로 뺀다
        listed = 'AI 데이터센터의 컴퓨팅자원을 쓸 이용자를 뽑는 사업. 선정 기업은 가속기·스토리지(기본 50TB), AI 개발도구, 보안서비스를 1년간 이용한다.'
        self.assertEqual(daily_money.short_description(listed), listed)
        first = '가' * 120 + ' 사업.'
        self.assertEqual(daily_money.short_description(first + ' ' + '나' * 90 + ', 다 지원.'), first)
        self.assertEqual(daily_money.short_description('스마트공장 구축 지원, 회당 최대 2억원(50~70%)'), '스마트공장 구축 지원, 회당 최대 2억원(50~70%)')

    def test_fix_report_trims_the_description_and_drops_unbacked_money(self):
        header = tasks.NOTICE_HEADER + '\n|' + '---|' * len(tasks.NOTICE_COLUMNS) + '\n'
        answer = header + '| 공고[1] | 전국 | 2026-12-05 | 의료기기 기업의 해외 인허가를 돕는 사업. 기업당 최대 9억 원 지원. | 최대 9억 원 | 공고문 확인 | 확인 필요 — x |\n'
        excerpt = {'PBLN_000000000000001': {'support': ['해외 인허가 컨설팅 비용 지원'], 'eligibility': [], 'documents': [], 'overview': []}}
        fixed, _ = daily_report.fix_report(answer, [source(1, URL, '공고')], DAY, None, None, excerpt)
        row = next(line for line in fixed.split('\n') if line.startswith('| 공고[1]'))
        self.assertIn('의료기기 기업의 해외 인허가를 돕는 사업.', row)
        self.assertNotIn('9억', row)                                                   # 발췌에 없는 금액은 뺀다(사업 내용에서도, 지원 금액에서도)
        self.assertEqual(tables.cells(row)[4], '공고문 확인')


class WholeDocumentMoneyTests(unittest.TestCase):
    """사용자 의견 12-03: 지원 금액 칸은 공고마다 공고문 전체를 읽혀 쓴다(notice_money). 그 결과도 공고문과 대조하고, 내 기업 형태가 아닌 비율은 뺀다."""
    DOCUMENT = ("□ 목차 10. 정부지원연구개발비 지원기준 ······ 14\n" + '안내 문장. ' * 5000
                + "\n[단위 : 억원] '26년연구비 (국비+지방비) 12.9(11.02+1.88) 총연구비 132.75(113.75+19) ~ 2030년 12월 31일\n"
                + '중소기업·초기중견기업은 25% 이상, 중견기업은 30% 이상 기관부담연구개발비(민간부담금) 매칭\n')
    CELL = "연구개발비(국비+지방비) '26년 12.9억 원 · 총 132.75억 원(2030년까지) · 중소기업은 25% 이상 기관부담(민간부담금 매칭)"

    def test_shares_for_other_company_types_are_dropped(self):
        self.assertEqual(daily_money.mine_only(self.CELL, '법인 중소기업'), self.CELL)
        self.assertEqual(daily_money.mine_only(self.CELL, '예비창업자'), "연구개발비(국비+지방비) '26년 12.9억 원 · 총 132.75억 원(2030년까지)")
        self.assertEqual(daily_money.mine_only('중견기업은 30% 이상 기관부담', '법인 중소기업'), '공고문 확인')
        self.assertEqual(daily_money.mine_only('중견기업은 30% 이상 기관부담', '중견기업'), '중견기업은 30% 이상 기관부담')
        self.assertEqual(daily_money.mine_only('기업당 최대 2억 원(사업비의 70%)', ''), '기업당 최대 2억 원(사업비의 70%)')      # 기업 형태 이름이 없는 비율은 둔다

    def test_notice_money_reads_the_whole_document_and_asks_per_notice(self):
        asked, prompts = [], []
        document = self.DOCUMENT

        class Hub:
            tools = {'read_history_document': object()}

            async def call(self, name, arguments):
                asked.append(arguments)
                start = arguments['offset']
                end = min(len(document), start + arguments['limit'])
                return ToolResult(json.dumps({'content': document[start:end], 'next_offset': end if end < len(document) else None},
                                             ensure_ascii=False))

        class Llm:
            async def complete(self, messages, thinking=None, max_tokens=None, **_):
                prompts.append(messages[0]['content'])
                return {'content': '"' + WholeDocumentMoneyTests.CELL + '"'}
        excerpts = {'PBLN_000000000000001': {'document_id': 'FILE_1', 'title': 'AX R&D'},
                    'PBLN_000000000000002': {'error': '이력에 없는 공고입니다.'}}
        found = asyncio.run(daily_money.notice_money(Llm(), Hub(), excerpts, '법인 중소기업'))
        self.assertEqual(list(found), ['PBLN_000000000000001'])
        self.assertEqual(found['PBLN_000000000000001']['cell'], self.CELL)                      # 따옴표는 뗀다
        self.assertEqual(found['PBLN_000000000000001']['backing'], document)
        self.assertEqual([call['offset'] for call in asked], [0, 30000])                    # 자료 서버가 한 번에 주는 만큼씩 이어 읽는다
        self.assertIn('우리 기업 형태: 법인 중소기업', prompts[0])
        self.assertIn('12.9(11.02+1.88)', prompts[0])
        self.assertEqual(asyncio.run(daily_money.notice_money(None, Hub(), excerpts, '')), {})

    def test_amounts_split_from_their_unit_in_pdf_tables_are_backed(self):
        # 실측 12-03: PDF 표에서 뽑은 글은 "최대 백만원 건50"처럼 섞이고, 단위는 머리에만 "지원금액(천원)"으로 적힌다
        layout = ('[표 2 시작]\n구분 프로그램명 지원내용 지원금액(천원) 지원건수\n' + '시험·평가 지원 문장. ' * 60
                  + '\n규제 맞춤형 적합성 평가 6,000 이내/건 (기업부담금 30%)\n[표 2 끝]\n- 최대 백만원 건50 /\n')
        self.assertEqual(daily_money.checked_money('규제 맞춤형 적합성 평가: 6,000천원 이내/건(기업부담금 30%)', layout),
                         '규제 맞춤형 적합성 평가: 6,000천원 이내/건(기업부담금 30%)')
        self.assertEqual(daily_money.checked_money('최대 5천만 원/건', layout), '최대 5천만 원/건')
        self.assertEqual(daily_money.checked_money('최대 7천만 원/건', layout), '공고문 확인')

    def test_notices_without_money_say_what_they_give_instead(self):
        # 사용자 의견 12-03: 금액이 없으면 "공고문 확인"이 아니라 금액 지원이 아닌 공고라고 알려야 한다
        service = '□ 지원내용 ○ 기술지도(1시간 수준) ○ 지원기간 : 협약체결일 ~ 2026. 11. 15. ○ 매출액 120억원 이하 기업'
        cell = '금액 지원 없음 — 기술지도(1시간 수준) · 협약체결일 ~ 2026. 11. 15'
        self.assertEqual(daily_money.checked_money(cell, service, whole=True), cell)
        self.assertEqual(daily_money.checked_money('금액지원 없음: 기술지도(1시간 수준)', service, whole=True), '금액 지원 없음 — 기술지도(1시간 수준)')
        self.assertEqual(daily_money.checked_money(cell, service), '공고문 확인')                   # 발췌만 보고는 없다고 하지 않는다
        self.assertEqual(daily_money.checked_money('금액 지원 없음 — 컨설팅', service, whole=True), '공고문 확인')      # 공고문에 없는 말
        paid = service + '\n○ 지원규모 : 기업당 최대 2천만원'
        self.assertEqual(daily_money.checked_money(cell, paid, whole=True), '공고문 확인')           # 지원 금액이 적힌 공고
        self.assertEqual(daily_money.checked_money(cell, '[단위 : 억원] 바이오 12.9 ' + service, whole=True), '공고문 확인')
        self.assertEqual(daily_money.money_problems(cell, paid)[0][1], '공고문에 지원 금액이 적혀 있습니다')
        self.assertEqual(daily_money.mine_only(cell, '예비창업자'), cell)

    def test_problems_name_the_reason(self):
        problems = dict(daily_money.money_problems('연구개발비 최대 16,000천원 · 민간부담금 20% · 최대 9억 원', '정부지원금 최대 16,000천원 민간부담금 20%'))
        self.assertEqual(problems, {'연구개발비 최대 16,000천원': '공고문에 없는 말: "연구개발비"', '최대 9억 원': '공고문에서 찾지 못한 금액: 9억 원'})

    def test_money_parts_prefer_the_amount_table(self):
        parts = [{'n': 1, 'kind': 'table', 'text': '제출 서류명 연구개발계획서 사업자등록증', 'before': ''},
                 {'n': 2, 'kind': 'table', 'text': "과제명 '26년연구비 (국비+지방비) 총연구비 12.9 132.75", 'before': '[단위 : 억원, 개]'},
                 {'n': 3, 'kind': 'table', 'text': '평가항목 배점 5 10', 'before': ''},
                 {'n': 4, 'kind': 'table', 'text': '중소기업 기관부담연구개발비의 10%이상 현금부담', 'before': '□ 기관부담연구개발비 현금부담 기준'}]
        self.assertEqual(daily_money.money_parts(parts), [2, 4])

    def test_pdf_notices_send_amount_tables_as_pictures_and_retry_unbacked_items(self):
        layout = "## 페이지 4\n[단위 : 억원]\n[표 2 시작]\n'26년연구비 (국비+지방비) 12.9 정부지원금\n[표 2 끝]\n중소기업은 25% 이상 기관부담"
        calls, seen = [], []

        class Hub:
            tools = {'read_history_document': object(), 'read_history_layout': object(), 'view_history_parts': object()}

            async def call(self, name, arguments):
                calls.append(name)
                if name == 'read_history_layout':
                    return ToolResult(json.dumps({'content': layout, 'next_offset': None, 'parts': [
                        {'n': 2, 'kind': 'table', 'text': "'26년연구비 (국비+지방비) 12.9", 'before': '[단위 : 억원]'}]}, ensure_ascii=False))
                if name == 'view_history_parts':
                    self.parts = arguments['parts']
                    return ToolResult('{}', images=[('image/jpeg', 'AAAA')])
                raise AssertionError(name)

        replies = iter(["연구개발비 '26년 12.9억 원 · 중소기업은 25% 이상 기관부담", "정부지원금 '26년 12.9억 원 · 중소기업은 25% 이상 기관부담"])

        class Llm:
            async def complete(self, messages, thinking=None, max_tokens=None, **_):
                seen.append(messages)
                return {'content': next(replies)}
        hub = Hub()
        excerpts = {'PBLN_000000000000001': {'document_id': 'FILE_1', 'document': '공고문.pdf', 'title': 'AX R&D'}}
        found = asyncio.run(daily_money.notice_money(Llm(), hub, excerpts, '법인 중소기업'))
        self.assertEqual(calls, ['read_history_layout', 'view_history_parts'])
        self.assertEqual(hub.parts, [2])
        first = seen[0][0]['content']
        self.assertEqual(first[-1], {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,AAAA'}})
        self.assertIn('표 2', first[0]['text'])
        repair = seen[1][-1]['content']                                                   # 공고문에 없는 이름을 짚어 다시 쓰게 했다
        self.assertIn('공고문에 없는 말: "연구개발비"', repair)
        self.assertEqual(found['PBLN_000000000000001']['cell'], "정부지원금 '26년 12.9억 원 · 중소기업은 25% 이상 기관부담")

    def test_fix_report_prefers_the_whole_document_cell_and_falls_back(self):
        header = tasks.NOTICE_HEADER + '\n|' + '---|' * len(tasks.NOTICE_COLUMNS) + '\n'
        answer = header + '| 공고[1] | 대구 | 2026-12-04 | 의료 AX 모델을 만드는 사업. 선정 기관은 연구개발비를 지원받는다. | 공고문 확인 | 공고문 확인 | 불가 — x |\n'
        excerpt = {'PBLN_000000000000001': {'support': ['연구개발기간 협약일부터'], 'eligibility': [], 'documents': [], 'overview': ''}}
        sources = [source(1, URL, '공고')]

        def money_cell(money, company):
            fixed, _ = daily_report.fix_report(answer, sources, DAY, [], company, excerpt, money)
            return tables.cells(next(line for line in fixed.split('\n') if line.startswith('| 공고[1]')))[4]
        whole = {'PBLN_000000000000001': {'cell': self.CELL, 'backing': self.DOCUMENT}}
        self.assertEqual(money_cell(whole, {'applicant': '법인 중소기업'}), self.CELL)
        self.assertEqual(money_cell(whole, {'applicant': '예비창업자'}), "연구개발비(국비+지방비) '26년 12.9억 원 · 총 132.75억 원(2030년까지)")
        made_up = {'PBLN_000000000000001': {'cell': '현금 지원 최대 20억 원', 'backing': self.DOCUMENT}}
        self.assertEqual(money_cell(made_up, {'applicant': '법인 중소기업'}), '공고문 확인')
        self.assertEqual(money_cell(None, {'applicant': '법인 중소기업'}), '공고문 확인')


class OrderTests(unittest.TestCase):
    """9라운드: 표 안의 공고는 등록일이 최근인 것부터(마감순이 아니다). 코드가 발췌의 posted_at 으로 맞춘다."""
    def test_rows_are_sorted_newest_first_within_each_table(self):
        header = tasks.NOTICE_HEADER + '\n|' + '---|' * len(tasks.NOTICE_COLUMNS) + '\n'
        row = '| {}[{}] | 전국 | 2026-12-05 | s | 공고문 확인 | 공고문 확인 | 확인 필요 — x |'
        answer = ('요점\n\n**이번 주 마감**\n\n' + header + '\n'.join(row.format(name, n) for name, n in (('가', 1), ('나', 2), ('다', 3), ('라', 4)))
                  + '\n\n그 밖에 2건\n\n**새 공고**\n\n' + header + row.format('마', 5) + '\n')
        url = 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId=PBLN_00000000000000{}'
        sources = [source(n, url.format(n), str(n)) for n in range(1, 6)]
        posted = {1: '2026-11-20', 2: '2026-11-28', 3: '', 4: '2026-11-28'}
        excerpts = {f'PBLN_00000000000000{n}': {'posted_at': day} for n, day in posted.items() if day}
        ordered = daily_report.newest_first(answer, sources, excerpts)
        names = [line.split('|')[1].strip() for line in ordered.split('\n') if line.startswith('| ') and '[' in line]
        self.assertEqual(names, ['나[2]', '라[4]', '가[1]', '다[3]', '마[5]'])        # 같은 날은 쓴 차례, 모르는 줄은 뒤로, 표끼리 섞지 않는다
        self.assertIn('\n\n그 밖에 2건\n\n**새 공고**', ordered)
        self.assertEqual(sorted(ordered.split('\n')), sorted(answer.split('\n')))      # 줄의 글은 그대로


class MoneyTests(unittest.TestCase):
    """9라운드: 지원 금액 칸. 발췌에 없는 금액·기간·낱말이 든 항목은 통째로 뺀다(총액을 더해 만들지 않는다)."""
    BACKING = ('□ 지원내용 ○ 1단계(6개월) 공정 진단 및 설계: 최대 50,000천원 ○ 2단계(1년) 구축·실증: 최대 2억원 '
               '* 1단계 수행기업 중 평가를 거쳐 2단계 선정 ○ 정부지원 70%, 기업부담 30%(현금 10%)')

    def test_items_backed_by_the_notice_are_kept(self):
        cell = '1단계(6개월) 진단·설계: 최대 5천만 원 · 2단계(1년) 구축·실증: 최대 2억 원 · 정부지원 70%, 기업부담 30%'
        self.assertEqual(daily_money.checked_money(cell, self.BACKING), cell)            # 50,000천원 = 5천만 원
        yearly = '1년차 월 110만 원 · 2년차 월 100만 원 · 3년차 월 90만 원'
        self.assertEqual(daily_money.checked_money(yearly, '지원기준 및 한도 : 1년차 월 110만원, 2년차 월 100만원, 3년차 월 90만원'), yearly)

    def test_made_up_totals_units_periods_and_words_are_dropped(self):
        cases = {
            '1단계(6개월) 진단·설계: 최대 5천만 원 · 총 2억 5천만 원': '1단계(6개월) 진단·설계: 최대 5천만 원',      # 더해 만든 총액
            '1단계: 최대 5억 원 · 2단계: 최대 2억 원': '2단계: 최대 2억 원',                                    # 단위를 잘못 옮긴 금액
            '1단계(8개월) 진단: 최대 5천만 원 · 2단계: 최대 2억 원': '2단계: 최대 2억 원',                        # 공고에 없는 기간
            '1단계 시제품 제작: 최대 5천만 원 · 2단계 구축: 최대 2억 원': '2단계 구축: 최대 2억 원',               # 공고에 없는 하는 일
            '정부지원 80% · 최대 2억 원': '최대 2억 원',                                                        # 공고에 없는 비율
        }
        for cell, expected in cases.items():
            with self.subTest(cell=cell):
                self.assertEqual(daily_money.checked_money(cell, self.BACKING), expected)

    def test_unknown_when_nothing_priced_is_backed(self):
        for cell, backing in (('최대 9억 원', self.BACKING), ('최대 2억 원', ''), ('공고문 확인', self.BACKING), ('', self.BACKING),
                              ('2단계(1년) 구축·실증', self.BACKING),               # 금액·비율이 없는 항목만 남으면 금액 칸으로 쓸모가 없다
                              ('10개사(강원 소재 50%, 그 외 50%)', '모집 10개사(강원 소재 50%, 그 외 50%)')):      # 지원·부담의 비율이 아니다
            with self.subTest(cell=cell):
                self.assertEqual(daily_money.checked_money(cell, backing), '공고문 확인')
        many = ' · '.join(f'{n}년차 월 {n}0만 원' for n in range(1, 7))
        kept = daily_money.checked_money(many, ' '.join(f'{n}년차 월 {n}0만원' for n in range(1, 7)))
        self.assertEqual(kept.count(' · '), daily_money.MONEY_ITEMS - 1)                  # 앞에서부터 MONEY_ITEMS 개까지

    def test_rnd_amounts_in_a_unit_table_and_our_share_are_kept(self):
        # 실측 12-03(대구 AX R&D): 금액은 "[단위 : 억원]" 표에 수만 있고, 우리가 낼 몫은 기업 형태별 비율로 적혀 있다
        backing = ("[단위 : 억원, 개(RFP 기준)] 과제명 과제수 '26년연구비 (국비+지방비) 총연구비 (국비+지방비) "
                   '바이오 제조 공정 1 12.9(11.02+1.88) 132.75(113.75+19) ~ 2030년 12월 31일 '
                   'ㅇ (지원조건) 지원금(국비+지방비) 대비 민간부담금 의무매칭 기관부담연구개발비(민간부담금 등) 매칭비율은 '
                   '중소기업·초기중견기업은 25% 이상, 중견기업은 30% 이상, 공기업·대기업은 50% 이상 매칭')
        cell = "연구개발비(국비+지방비) '26년 12.9억 원 · 총 132.75억 원(2030년까지) · 중소기업은 25% 이상 기관부담(민간부담금 매칭)"
        self.assertEqual(daily_money.checked_money(cell, backing), cell)
        self.assertEqual(daily_money.checked_money('총 150억 원 · 중소기업은 20% 이상 기관부담', backing), '공고문 확인')

    def test_free_services_keep_the_cell(self):
        backing = 'AI실증지원센터 고성능 컴퓨터(HPC) 무상 이용 지원 1회 최대 5일(연장 시 최대 20일)'
        cell = '고성능 컴퓨터(HPC) 무상 이용 지원 · 1회 최대 5일(연장 시 최대 20일)'
        self.assertEqual(daily_money.checked_money(cell, backing), cell)
        self.assertEqual(daily_money.checked_money('컨설팅 무료 · 1회 최대 5일', '컨설팅 1회 최대 5일'), '공고문 확인')      # 공고문에 없는 "무료"

    def test_money_called_cash_needs_the_notice_to_say_cash(self):
        backing = '정부지원연구개발비 최대 2억원 · 기관부담연구개발비의 10% 이상 현금 부담'
        self.assertEqual(daily_money.checked_money('현금 지원 최대 2억 원 · 기관부담연구개발비의 10% 이상 현금 부담', backing),
                         '기관부담연구개발비의 10% 이상 현금 부담')                        # 연구개발비를 현금으로 준다고 하지 않는다
        self.assertEqual(daily_money.checked_money('기업당 현금 2천만 원', '기업당 2천만원을 현금으로 지급'), '기업당 현금 2천만 원')

    def test_fix_report_checks_the_money_column_against_the_excerpt(self):
        header = tasks.NOTICE_HEADER + '\n|' + '---|' * len(tasks.NOTICE_COLUMNS) + '\n'
        answer = header + ('| 공고[1] | 전국 | 2026-12-05 | 공정에 AI를 붙이는 사업. 선정 기업은 진단과 구축을 지원받는다. | '
                           '1단계(6개월) 진단·설계: 최대 5천만 원 · 총 2억 5천만 원[1] | 공고문 확인 | 확인 필요 — x |\n')
        excerpt = {'PBLN_000000000000001': {'support': [self.BACKING], 'eligibility': [], 'documents': [], 'overview': ''}}
        fixed, _ = daily_report.fix_report(answer, [source(1, URL, '공고')], DAY, None, None, excerpt)
        row = next(line for line in fixed.split('\n') if line.startswith('| 공고[1]'))
        self.assertEqual(tables.cells(row)[4], '1단계(6개월) 진단·설계: 최대 5천만 원')
        fixed, _ = daily_report.fix_report(answer, [source(1, URL, '공고')], DAY, None, None, {})       # 발췌를 못 받으면 금액을 믿지 않는다
        self.assertEqual(tables.cells(next(line for line in fixed.split('\n') if line.startswith('| 공고[1]')))[4], '공고문 확인')


class SummaryLengthTests(unittest.TestCase):
    def test_long_summaries_keep_only_leading_clauses(self):
        long = ('AI 기반 디지털헬스 제품 개발기업에 제품 고도화·인허가·실증·해외인증 지원, 펫 영양제·간식·사료(AI 기반 예측 돌봄, IoT 연동) 대상, '
                '상호출자제한기업집단 제외')
        self.assertEqual(daily_money.short_summary(long), 'AI 기반 디지털헬스 제품 개발기업에 제품 고도화·인허가·실증·해외인증 지원')
        self.assertEqual(daily_money.short_summary('스마트공장 구축 지원, 회당 최대 2억원(50~70%)'), '스마트공장 구축 지원, 회당 최대 2억원(50~70%)')
        priced = '임상실증·성능평가·실증 통합지원 사업의 의료기기 제조 중소기업 지원, 정부지원금 최대 16,000천원(민간부담 20%), 대기업 제외'
        self.assertEqual(daily_money.short_summary(priced, 70, 110), '임상실증·성능평가·실증 통합지원 사업의 의료기기 제조 중소기업 지원, 정부지원금 최대 16,000천원(민간부담 20%)')
        self.assertEqual(daily_money.short_summary('가' * 90), '가' * 90)                                    # 쉼표가 없으면 그대로(자르지 않는다)
        answer = HEADER + f'| 공고[1] | 전국 | 2026-12-05 | {long} | 확인 필요 — x |\n'
        fixed, _ = daily_report.fix_report(answer, [source(1, URL, '공고')], DAY, None, None, {})
        self.assertIn('| AI 기반 디지털헬스 제품 개발기업에 제품 고도화·인허가·실증·해외인증 지원, 펫 영양제·간식·사료(AI 기반 예측 돌봄, IoT 연동) 대상 |', fixed)   # 8라운드: 85자까지
        # 내 조건의 이유는 REASON_CHARS(110자)까지 그대로 두고(7라운드: 공고의 조건과 내 정보를 함께 적는다), 넘으면 앞 대목만
        reason = '확인 필요 — 강원 소재 중소기업, 제조업·정보통신업·침해사고 피해기업, 24~25년 선정기업 재신청 불가(피해기업 제외), 대표자 동일 다수 기업 1개만'
        fixed, _ = daily_report.fix_report(HERE_ROW.format(reason), [source(1, URL, '공고')], DAY, None, None, {})
        self.assertIn(f'| {reason} |', fixed)
        longer = reason + ', 휴·폐업 기업과 국세·지방세 체납 기업은 신청 제외, 최근 3년 내 부정수급 이력 기업 제외'
        fixed, _ = daily_report.fix_report(HERE_ROW.format(longer), [source(1, URL, '공고')], DAY, None, None, {})
        self.assertIn(f'| {reason}, 휴·폐업 기업과 국세·지방세 체납 기업은 신청 제외 |', fixed)


class SettleReportTests(unittest.TestCase):
    COMPANY = interests.company_of({'company': {'region': '강원', 'city': '춘천', 'applicant': '법인 중소기업', 'founded': '2022-03', 'certs': ['벤처기업']}})

    def test_deadline_verdict_and_unbacked_numbers_are_fixed_from_the_sources(self):
        answer = ('요점\n\n' + HEADER +
                  '| 제조 공고[1] | 강원 | 2026-12-09 | 제조기업에 시제품 제작비 최대 1억 원 지원 | 가능 — 강원 소재 |\n'
                  '| 바우처[2] | 전국 | 상시 | 기업당 5,000만 원 이내 바우처 지원 | 확인 필요 — 매출 미입력 |\n')
        sources = [source(1, URL, '제조 공고', '2026-11-01 ~ 2026-12-05'), source(2, URL2, '바우처', '2026-11-10 ~ 2026-12-31')]
        excerpts = {'PBLN_000000000000001': {'notice_id': 'PBLN_000000000000001', 'eligibility': ['강원 소재 제조업 영위 중소기업'],
                                             'support': ['시제품 제작비 지원(기업당 3천만원 한도)']},
                    'PBLN_000000000000002': {'notice_id': 'PBLN_000000000000002', 'eligibility': ['중소기업'], 'support': ['기업당 5천만원 이내']}}
        fixed, count = daily_report.fix_report(answer, sources, DAY, interests.gaps(self.COMPANY), self.COMPANY, excerpts)
        rows = [line for line in fixed.split('\n') if line.startswith('| ') and '[' in line]
        first, second = (tables.cells(row) for row in rows)
        self.assertEqual(first[2], '2026-12-05')                         # 출처의 접수 마감일
        self.assertEqual(first[3], '제조기업에 시제품 제작비 지원')        # 발췌에 없는 금액(1억 원)은 뺀다
        self.assertEqual(first[4], '확인 필요 — 업종 미입력')             # 제조업만 받는데 업종을 모른다
        self.assertEqual(second[2], '2026-12-31')
        self.assertEqual(second[3], '기업당 5,000만 원 이내 바우처 지원')  # 같은 금액(5천만원)은 그대로
        self.assertEqual(count, 4)
        self.assertTrue(fixed.startswith('요점\n\n| 공고명 |'))

    def test_without_profile_or_excerpts_only_the_deadline_is_checked(self):
        answer = HEADER + '| 공고[1] | 강원 | 2026-12-09 | 최대 9억 원 지원 | 가능 — 강원 소재 |\n'
        fixed, _ = daily_report.fix_report(answer, [source(1, URL, '공고', '2026-11-01 ~ 2026-12-05')], DAY, None, None, {})
        self.assertEqual(tables.cells(fixed.split('\n')[2]), ['공고[1]', '강원', '2026-12-05', '최대 9억 원 지원', '가능 — 강원 소재'])
        same, count = daily_report.fix_report('표 없음', [], DAY, [], {}, {})
        self.assertEqual((same, count), ('표 없음', 0))

    def test_settle_report_fetches_excerpts_for_the_cited_notices(self):
        asked = []

        class Hub:
            tools = {'get_history_requirements': object()}

            async def call(self, name, arguments):
                asked.append((name, arguments))
                return ToolResult(json.dumps({'results': [{'notice_id': 'PBLN_000000000000001', 'eligibility': ['강원 소재 제조업 영위 중소기업'],
                                                           'support': ['시제품 제작비 지원']}]}, ensure_ascii=False))
        local = SimpleNamespace(hub=Hub(), profile=lambda: self.COMPANY)
        answer = HEADER + '| 제조 공고[1] | 강원 | 2026-12-05 | 시제품 제작비 지원 | 가능 — 강원 소재 |\n'
        settled = asyncio.run(daily_report.settle_report(answer, [source(1, URL, '제조 공고')], local, DAY))
        self.assertEqual(asked, [('get_history_requirements', {'notice_ids': ['PBLN_000000000000001']})])
        self.assertIn('| 확인 필요 — 업종 미입력 |', settled)
        quiet = SimpleNamespace(hub=None, profile=lambda: self.COMPANY)                           # 자료 서버가 없어도 보고는 나간다(요약만 근거로)
        self.assertEqual(asyncio.run(daily_report.settle_report(answer, [source(1, URL, '제조 공고')], quiet, DAY)), answer)
        told = answer + '\n**챙길 일**\n\n- 마감이 **12-13(토)**입니다.'                           # 요일은 달력대로(2026-12-13 은 일요일)
        self.assertTrue(asyncio.run(daily_report.settle_report(told, [source(1, URL, '제조 공고')], quiet, DAY)).endswith('- 마감이 **12-13(일)**입니다.'))


if __name__ == '__main__':
    unittest.main()


class OneSectionTests(unittest.TestCase):
    """프롬프트 정리 뒤 실측: 같은 공고를 "이번 주 마감"과 "새 공고"에 거듭 실었다. 코드가 뒤의 줄을 지운다."""
    HEAD = '| 공고명 | 지역 | 신청 마감 | 사업 내용 | 지원 금액 | 준비할 것 | 내 조건 |\n|---|---|---|---|---|---|---|\n'

    def test_a_notice_repeated_in_a_later_section_is_dropped(self):
        sources = [{'n': 1, 'url': 'https://www.bizinfo.go.kr/x?pblancId=PBLN_000000000000001'},
                   {'n': 2, 'url': 'https://www.bizinfo.go.kr/x?pblancId=PBLN_000000000000002'},
                   {'n': 7, 'url': 'https://www.bizinfo.go.kr/x?pblancId=PBLN_000000000000001'}]
        answer = ('**이번 주 마감 1건 · 새 공고 1건 · 지금 신청 가능 2건**\n\n**이번 주 마감**\n\n' + self.HEAD + '| 가[1] | 전국 | 2026-12-09 | a | b | c | 가능 — x |\n\n'
                  '**새 공고**\n\n' + self.HEAD + '| 가[7] | 전국 | 2026-12-09 | (위와 동일) | (동일) | (동일) | (동일) |\n\n'
                  '**지금 신청할 수 있는 공고**\n\n' + self.HEAD + '| 나[2] | 대구 | 2026-12-31 | a | b | c | 가능 — y |\n| 가 | 전국 | 2026-12-09 | a | b | c | 가능 — x |\n')
        fixed = daily_report.one_section_each(answer, sources)
        self.assertEqual(len([line for line in fixed.split('\n') if line.startswith('| 가')]), 1)                                       # 출처 번호가 달라도 같은 공고, 번호 없는 줄은 이름으로
        self.assertIn('**새 공고**\n\n없음\n', fixed)
        self.assertTrue(fixed.startswith('**이번 주 마감 1건 · 새 공고 0건 · 지금 신청 가능 1건**'))
        self.assertEqual(tasks.tally(fixed), {'마감': 1, '새 공고': 0, '접수 중': 1})
        other = answer.replace('| 가 | 전국', '| 가[2] | 전국').replace('| 나[2]', '| 나[9]')         # 이름이 같아도 번호가 다르면 남긴다
        self.assertEqual(len([line for line in daily_report.one_section_each(other, sources).split('\n') if line.startswith('| 가')]), 2)

    def test_nothing_changes_without_repeats(self):
        answer = '이번 주 마감 1건\n\n**이번 주 마감**\n\n' + self.HEAD + '| 가[1] | 전국 | 2026-12-09 | a | b | c | 가능 — x |\n'
        self.assertEqual(daily_report.one_section_each(answer, [{'n': 1, 'url': 'PBLN_000000000000001'}]), answer)


def url_of(number):
    return f'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId=PBLN_{number:015d}'


class HonestDatesAndReasonsTests(unittest.TestCase):
    def test_weekdays_next_to_dates_follow_the_calendar(self):
        from datetime import date
        from chat import conditions
        today = date(2026, 12, 9)
        cases = {'마감이 **12-13(토)**으로': '마감이 **12-13(일)**으로', '12월 13일(토요일)': '12월 13일(일요일)',
                 '2027-01-06(목) 마감': '2027-01-06(수) 마감', '1월 2일 (일)': '1월 2일 (토)', '12/31(목)': '12/31(목)',
                 '12-13 토': '12-13 토', '2-30(월)': '2-30(월)'}      # 괄호도 '요일'도 없으면, 없는 날짜면 그대로
        for text, expected in cases.items():
            self.assertEqual(conditions.fix_weekdays(text, today), expected)

    def test_reason_that_claims_an_earlier_answer_must_match_the_record(self):
        recent = {'questions': [{'day': '12-05', 'question': '의료영상 AI 분석 SW로 받을 수 있는 실증 지원사업 있어?'}],
                  'notices': [{'n': 2, 'title': 'A', 'end': '2026-12-31', 'day': '12-05', 'talk': '의료영상 AI'}]}
        sources = [{'n': n, 'title': t, 'url': f'u{n}'} for n, t in ((2, 'A'), (40, 'B'), (42, 'D'), (41, 'C'))]
        answer = ('**대화에서 찾던 공고**\n\n| 공고명 | 지역 | 신청 마감 | 사업 내용 | 지원 금액 | 준비할 것 | 내 조건 | 찾던 이유 |\n|---|---|---|---|---|---|---|---|\n'
                  '| A [2] | 전국 | 2026-12-31 | x | x | x | x | 12-05 대화 답에 실린 공고 |\n'
                  '| B [40] | 전국 | 2026-12-31 | x | x | x | x | 12-05 대화 답에 실린 공고 |\n'
                  '| D [42] | 전국 | 2026-12-31 | x | x | x | x | 12-05 대화에서 안내한 공고 |\n'
                  '| C [41] | 대구 | 2026-12-31 | x | x | x | x | 12-05 질문과 관련 |')
        rows = [line.split('|')[-2].strip() for line in daily_report.check_reasons(answer, sources, recent).split('\n')[4:]]
        self.assertEqual(rows, ['12-05 대화 답에 실린 공고',                            # 실제로 실렸다
                                '12-05 "의료영상 AI 분석 SW로 받을 수 있는 실증 지원사업…" 질문',   # 실리지 않았다: 그날의 질문으로
                                '12-05 "의료영상 AI 분석 SW로 받을 수 있는 실증 지원사업…" 질문',
                                '12-05 질문과 관련'])                                   # 답에 실렸다고 하지 않은 이유는 그대로


class SummaryLineTests(unittest.TestCase):
    def test_summary_line_with_another_opening_is_kept_and_its_label_dropped(self):
        self.assertEqual(daily_report.trim_preamble('메모\n오늘 보고 요점: 이번 주 마감 2건 · 새 공고 1건\n\n**이번 주 마감**\n\n없음'),
                         '이번 주 마감 2건 · 새 공고 1건\n\n**이번 주 마감**\n\n없음')
        self.assertEqual(daily_report.trim_preamble('오늘 접수 시작 1건 · 이번 주 마감 1건\n\n**이번 주 마감**\n\n없음'),
                         '오늘 접수 시작 1건 · 이번 주 마감 1건\n\n**이번 주 마감**\n\n없음')
        self.assertEqual(daily_report.trim_preamble('분류: [1] [2]\n**이번 주 마감**\n\n없음'), '**이번 주 마감**\n\n없음')     # 건수 없는 메모는 뗀다


class RestAndFullListTests(unittest.TestCase):
    """부분마다 7건까지만 메일에 싣고, 나머지는 "그 밖에 N건: [번호]"로 받아 전체 목록(웹 페이지·엑셀)에 싣는다."""
    ROW = '| {title} [{n}] | 전국 | 2026-12-20 | 사업 내용 | 공고문 확인 | 사업계획서 | 확인 필요 — 공고문 확인 |'
    TABLE = '| 공고명 | 지역 | 신청 마감 | 사업 내용 | 지원 금액 | 준비할 것 | 내 조건 |\n|---|---|---|---|---|---|---|'

    def sources(self):
        return [{'n': n, 'url': url_of(n), 'title': f'공고{n}', 'facts': [['지역', '강원'], ['접수', window]], 'snippet': ''}
                for n, window in ((1, '2026-11-20 ~ 2026-12-20'), (2, '2026-11-25 ~ 2026-12-24'), (3, '2026-11-01 ~ 2026-11-30'),
                                  (4, '2026-12-10 ~ 2026-12-31'), (5, '2026-11-28 ~ 2026-12-28'))]

    def report(self, rest):
        return '\n'.join(['지금 신청 가능 3건', '', '**지금 신청할 수 있는 공고**', self.TABLE, self.ROW.format(title='공고1', n=1), rest])

    def test_rest_line_keeps_only_cited_open_notices_not_already_shown_and_counts_them(self):
        fixed = daily_report.fix_rest(self.report('그 밖에 9건: [1] [2] [3] [5] [77] [2]'), self.sources(), DAY)
        self.assertIn('그 밖에 2건: [2] [5]', fixed)                 # 1은 표에 있음, 3은 마감, 77은 출처 아님, 2는 거듭
        self.assertTrue(fixed.startswith('지금 신청 가능 3건'))          # 표 1 + 나머지 2
        self.assertEqual(tasks.tally(fixed)['접수 중'], 3)

    def test_a_rest_count_without_numbers_is_dropped(self):
        fixed = daily_report.fix_rest(self.report('그 밖에 12건'), self.sources(), DAY)
        self.assertNotIn('그 밖에', fixed)
        self.assertTrue(fixed.startswith('지금 신청 가능 1건'))

    def test_expand_turns_the_rest_into_rows_of_the_table_above_from_source_facts(self):
        full = daily_report.expand(self.report('그 밖에 2건: [2] [5]'), self.sources())
        self.assertNotIn('그 밖에', full)
        rows = [line for line in full.split('\n') if line.startswith('| 공고')][1:]
        self.assertEqual(rows[1:], ['| 공고2 [2] | 강원 | 2026-12-24 |  |  |  |  |', '| 공고5 [5] | 강원 | 2026-12-28 |  |  |  |  |'])
        self.assertEqual(tasks.tally(full)['접수 중'], 3)

    def test_mail_text_shows_only_the_count(self):
        self.assertIn('\n그 밖에 2건', daily_report.mail_text(self.report('그 밖에 2건: [2] [5]')))
        self.assertNotIn('[5]', daily_report.mail_text(self.report('그 밖에 2건: [2] [5]')))

    def test_full_rows_carry_section_dates_and_address(self):
        rows = daily_report.full_rows(self.report('그 밖에 1건: [5]'), self.sources())
        self.assertEqual([row[:5] for row in rows], [['지금 신청할 수 있는 공고', '공고1', '전국', '2026-11-20', '2026-12-20'],
                                                     ['지금 신청할 수 있는 공고', '공고5', '강원', '2026-11-28', '2026-12-28']])
        self.assertEqual(rows[1][-1], url_of(5))
        self.assertEqual(len(rows[0]), len(daily_report.REST_COLUMNS))

    def test_rest_line_drops_ineligible_notices_against_company_profile(self):
        company = interests.clean_company({'places': [{'region': '대구', 'city': '북구'}], 'applicant': '법인 중소기업',
                                           'leader': ['해당 없음']}, strict=False)
        excerpts = {
            f'PBLN_{2:015d}': {'region': '강원', 'eligibility': ['강원 소재 중소기업']},
            f'PBLN_{4:015d}': {'region': '전국', 'eligibility': ['예비창업자 전용']},
            f'PBLN_{5:015d}': {'region': '전국', 'eligibility': ['청년 AI인재 채용 희망 중소기업']},
        }
        fixed = daily_report.fix_rest(self.report('그 밖에 3건: [2] [4] [5]'), self.sources(), DAY, company=company, excerpts=excerpts)
        self.assertIn('그 밖에 1건: [5]', fixed)
        self.assertNotIn('[2]', fixed)
        self.assertNotIn('[4]', fixed)
        self.assertTrue(fixed.startswith('지금 신청 가능 2건'))

    def test_notices_not_open_yet_move_from_open_now_to_upcoming(self):
        answer = '\n'.join(['지금 신청 가능 2건', '', '**지금 신청할 수 있는 공고**', self.TABLE, self.ROW.format(title='공고1', n=1),
                            self.ROW.format(title='공고4', n=4), '', '**챙길 일**', '없음'])
        moved = daily_report.move_upcoming(answer, self.sources(), DAY)
        self.assertTrue(moved.startswith('지금 신청 가능 1건'))
        before, _, after = moved.partition('**접수 예정**')
        self.assertIn('공고1 [1]', before)
        self.assertNotIn('공고4', before)
        self.assertIn('공고4 [4]', after.partition('**챙길 일**')[0])
        self.assertEqual(tasks.tally(moved), {'접수 중': 1, '예정': 1})
        only = answer.replace(self.ROW.format(title='공고1', n=1) + '\n', '')
        self.assertIn('**지금 신청할 수 있는 공고**\n없음', daily_report.move_upcoming(only, self.sources(), DAY))

    def test_sections_are_recognised(self):
        self.assertEqual([tables.section_key(title) for title, in [('대화에서 찾던 공고',), ('접수 예정',), ('이번 주 마감',), ('새 공고',),
                                                                    ('지금 신청할 수 있는 공고',), ('챙길 일',)]],
                         ['대화', '예정', '마감', '새 공고', '접수 중', ''])

    def test_mail_shows_start_date_for_upcoming_and_a_full_list_button(self):
        answer = '\n'.join(['접수 예정 1건', '', '**접수 예정**', self.TABLE, self.ROW.format(title='공고4', n=4), '그 밖에 2건'])
        page, plain = mailer.render(answer, self.sources(), '제목', 'https://app', day=DAY, kind=mailer.DAILY, full='https://app/daily/2026-12-01')
        self.assertIn('12월 10일 접수 시작', page)
        self.assertIn('접수 예정 <b', page)
        self.assertIn('href="https://app/daily/2026-12-01"', page)
        self.assertIn('전체 목록 보기: https://app/daily/2026-12-01', plain)

    def test_daily_prompt_lists_recent_questions_and_notices_and_the_new_sections(self):
        text = tasks.daily_instruction({'title': '데일리 보고', 'topics': ['AI']}, DAY, recent={
            'questions': [{'day': '11-28', 'question': '의료영상 AI 실증 사업 있어?'}],
            'notices': [{'n': 7, 'title': '의료 AI 실증', 'end': '2026-12-20', 'day': '11-28', 'talk': '의료영상 AI'}]})
        self.assertIn('- (11-28) 의료영상 AI 실증 사업 있어?', text)
        self.assertIn('- [7] 의료 AI 실증 · 마감 2026-12-20 · 11-28 대화 "의료영상 AI"', text)
        for name in ('**대화에서 찾던 공고**', '**접수 예정**', '찾던 이유', '앞의 7건은 메일 표에'):
            self.assertIn(name, text)

    def test_message_attaches_the_full_list(self):
        letter = mailer.message(mailer.Mail(username='bot@example.org', password='x'), 'kim@example.org', '제목', '<p>글</p>', '글',
                                [('전체 목록.xlsx', b'PK')])
        names = [part.get_filename() for part in letter.iter_attachments()]
        self.assertEqual(names, ['전체 목록.xlsx'])

    def test_reasons_naming_days_not_in_the_talk_record_are_cleared_and_known_notices_get_one(self):
        table = ('**대화에서 찾던 공고**\n| 공고명 | 지역 | 신청 마감 | 내 조건 | 찾던 이유 |\n|---|---|---|---|---|\n'
                 '| 공고1 [1] | 전국 | 2026-12-20 | 가능 — 충족 | 11-20 \'드론\' 질문 |\n| 공고2 [2] | 전국 | 2026-12-24 | 가능 — 충족 | 11-28 \'의료 AI\' 질문 |\n'
                 '| 공고5 [5] | 전국 | 2026-12-28 | 가능 — 충족 |  |')
        recent = {'questions': [{'day': '11-28', 'question': '의료 AI?'}], 'notices': [{'n': 1, 'title': '공고1', 'day': '11-27'}]}
        rows = [line for line in daily_report.check_reasons(table, self.sources(), recent).split('\n') if line.startswith('| 공고')][1:]
        self.assertEqual([tables.cells(row)[-1] for row in rows], ['11-27 대화 답에 실린 공고', "11-28 '의료 AI' 질문", ''])

    def test_money_items_with_chinese_characters_not_in_the_notice_are_dropped(self):
        backing = '제품고도화 10,000천원 이내/건(기업부담금 10%) 사업화연계 직접지원/건(기업부담금 없음)'
        cell = '제품고도화 10,000천원 이내/건(기업부담금 10%) · 사업화연계是直接지원/건(기업부담금 없음)'
        self.assertEqual(daily_money.checked_money(cell, backing, whole=True), '제품고도화 10,000천원 이내/건(기업부담금 10%)')


class RemainingErrorsTests(unittest.TestCase):
    """12-09 xhigh 실측에서 남은 오류: 빠진 부분, 남은 불가 줄, 내 정보에 없는 요건으로 불가, 시작 전인데 "도래한"."""
    RULE = '|' + '---|' * len(tasks.NOTICE_COLUMNS)

    def row(self, name, verdict):
        return f'| {name} | 전국 | 2026-12-31 | 내용. | 공고문 확인 | 공고문 확인 | {verdict} |'

    def test_missing_required_sections_are_found(self):
        report = '\n'.join(['이번 주 마감 1건', '', '**이번 주 마감**', '', tasks.NOTICE_HEADER, self.RULE, self.row('가[1]', '가능 — 전국'),
                            '', '**새 공고**', '', '없음', '', '**접수 예정**', '', '없음'])
        self.assertEqual(tasks.missing_sections(report), ['지금 신청할 수 있는 공고'])
        self.assertEqual(tasks.missing_sections(report.replace('**접수 예정**', '**지금 신청 가능한 공고**\n\n없음\n\n**접수 예정**')), [])
        self.assertEqual(tasks.missing_sections('공고 없음'), [])
        self.assertIn('"지금 신청할 수 있는 공고"', tasks.sections_note(['지금 신청할 수 있는 공고']))
        self.assertTrue(tasks.is_daily_order(tasks.daily_instruction({'title': 'x', 'what': 'x'}, '2026-12-09')))
        self.assertFalse(tasks.is_daily_order('의료 AI 공고 찾아줘'))

    def test_impossible_rows_are_dropped_and_counts_rewritten(self):
        report = '\n'.join(['새 공고 2건 · 접수 예정 1건', '', '**새 공고**', '', tasks.NOTICE_HEADER, self.RULE,
                            self.row('가[1]', '가능 — 전국'), self.row('나[2]', '**불가** — 창원 소재만'),
                            '', '**접수 예정**', '', tasks.NOTICE_HEADER, self.RULE, self.row('다[3]', '불가 — 로봇기업 대상')])
        fixed = daily_report.drop_impossible(report)
        self.assertNotIn('나[2]', fixed)
        self.assertNotIn('다[3]', fixed)
        self.assertIn('가[1]', fixed)
        self.assertTrue(fixed.startswith('새 공고 1건 · 접수 예정 0건'))
        self.assertIn('**접수 예정**\n\n없음', fixed)
        self.assertEqual(daily_report.drop_impossible(report.replace('불가', '확인 필요')), report.replace('불가', '확인 필요'))

    def test_impossible_on_facts_the_profile_cannot_hold_becomes_check_needed(self):
        company = interests.clean_company({'places': [{'region': '대구', 'city': '북구'}], 'applicant': '법인 중소기업', 'founded': '2021-05',
                                           'industry': '정보통신업(SW)', 'product': 'AI 기반 의료영상 분석 SW', 'certs': ['벤처기업']}, strict=False)
        table = '\n'.join(['| 신청 자격 | 내 조건 |', '|---|---|',
                           '| 의료기기 품목허가 보유 기업 | 불가 — 보유 인증이 벤처기업뿐이라 의료기기 허가 서류 미비 |',
                           '| 공공기관 납품 실적 보유 | 불가 — 공공기관 납품 실적이 없어 신청 불가 |',
                           '| 창원 소재 기업 | 불가 — 창원 관내 본사 없음, 소재지 대구 |',
                           '| 로봇기업 | 불가 — 로봇기업 대상, 주력 제품이 로봇 분야가 아님 |',
                           '| 제조업 | 불가 — 상시근로자 미입력 |'])
        fixed = judgements.fix_judgements(table, ['employees', 'revenue', 'leader'], company, date(2026, 12, 9))[0].split('\n')
        self.assertTrue(fixed[2].endswith('| 확인 필요 — 의료기기 허가 보유 여부 |'))
        self.assertTrue(fixed[3].endswith('| 확인 필요 — 공공기관 납품 실적 보유 여부 |'))
        self.assertIn('| 불가 — 창원', fixed[4])
        self.assertIn('| 불가 — 로봇기업', fixed[5])
        self.assertTrue(fixed[6].endswith('| 확인 필요 — 상시근로자 미입력 |'))

    def test_not_started_notice_is_not_called_arrived(self):
        from chat import conditions
        today = date(2026, 12, 9)
        text = '접수 시작일이 도래한 공고는 가 사업(접수 12월 17일~1월 6일)뿐이고[2], 나머지는 없습니다.'
        self.assertEqual(conditions.fix_start_words(text, today), '접수 시작을 앞둔 공고는 가 사업(접수 12월 17일~1월 6일)뿐이고[2], 나머지는 없습니다.')
        started = '접수 시작일이 도래한 공고는 가 사업(12월 1일~12월 20일)입니다.\n| 표 | 2.5 |'
        self.assertEqual(conditions.fix_start_words(started, today), started)


class StaleCertTests(unittest.TestCase):
    def test_missing_lab_claim_with_certs_filled_is_rewritten_keeping_the_condition(self):
        company = interests.clean_company({'places': [{'region': '대구', 'city': '북구'}], 'applicant': '법인 중소기업', 'founded': '2021-05',
                                           'industry': '정보통신업(SW)', 'product': 'AI 기반 의료영상 분석 SW', 'certs': ['벤처기업']}, strict=False)
        written = '확인 필요 — 주관기업은 기업부설연구소 보유 법인사업자, 보유 여부 미입력'
        table = f'| 신청 자격 | 내 조건 |\n|---|---|\n| 기업부설연구소 보유 법인 | {written} |'
        coded = judgements.fix_judgements(table, ['employees', 'revenue', 'leader'], company, date(2026, 12, 9))[0].split('\n')[2].split('|')[-2].strip()
        self.assertEqual(coded, '확인 필요 — 인증·보유(벤처기업) 대조')
        self.assertEqual(daily_report.enrich_reason(written, coded), '확인 필요 — 주관기업은 기업부설연구소 보유 법인사업자, 인증·보유(벤처기업) 대조')


class AgeAndPlaceTests(unittest.TestCase):
    def test_impossible_for_region_is_kept_even_when_age_is_met(self):
        company = interests.clean_company({'places': [{'region': '대구', 'city': '북구'}], 'applicant': '법인 중소기업', 'founded': '2021-05'}, strict=False)
        table = '| 공고명 | 내 조건 |\n|---|---|\n| 가 | 불가 — 창원 소재·창업 7년 이내 기업만, 대구 소재 |\n| 나 | 불가 — 창업 3년 이내 기업만 |'
        fixed = judgements.fix_judgements(table, ['leader'], company, date(2026, 12, 9))[0].split('\n')
        self.assertIn('| 불가 — 창원 소재', fixed[2])
        self.assertTrue(fixed[3].endswith('| 불가 — 창업 3년 이내 기업만 |'))          # 업력 5년 7개월: 불가가 맞다


class RecountTotalTests(unittest.TestCase):
    def test_table_total_in_summary_is_recounted(self):
        rule = '|' + '---|' * len(tasks.NOTICE_COLUMNS)
        row = lambda name, verdict: f'| {name} | 전국 | 2026-12-31 | 내용. | 공고문 확인 | 공고문 확인 | {verdict} |'
        report = '\n'.join(['새 공고 2건 · 접수 예정 1건, 표에 총 3건.', '', '**새 공고**', '', tasks.NOTICE_HEADER, rule, row('가[1]', '가능 — 전국'),
                            row('나[2]', '불가 — 창원 소재만'), '', '**접수 예정**', '', tasks.NOTICE_HEADER, rule, row('다[3]', '가능 — 전국')])
        self.assertTrue(daily_report.drop_impossible(report).startswith('새 공고 1건 · 접수 예정 1건, 표에 총 2건.'))


class UnfieldTests(unittest.TestCase):
    def test_missing_input_is_only_claimed_for_profile_fields(self):
        cell = '확인 필요 — 제조·연구개발 중소기업만 지원, 의료기기 품목허가 보유 여부 미입력'
        table = f'| 공고명 | 내 조건 |\n|---|---|\n| 가 | {cell} |\n| 나 | 확인 필요 — 제조업만, 업종 해당 여부 미입력 |'
        fixed = judgements.fix_judgements(table, ['industry'], {'applicant': '법인 중소기업'}, date(2026, 12, 9))[0].split('\n')
        self.assertTrue(fixed[2].endswith('의료기기 품목허가 보유 여부 미확인 |'))
        self.assertIn('업종', fixed[3])
        self.assertIn('미입력', fixed[3])


class PatentRuleTests(unittest.TestCase):
    def test_patent_is_a_requirement_only_when_holding_is_asked(self):
        company = interests.clean_company({'applicant': '법인 중소기업', 'certs': ['벤처기업']}, strict=False)
        certs = lambda text: [entry for entry in matching.check(text, company, date(2026, 12, 9)) if entry[0] == 'certs']
        self.assertEqual(certs('선정 기업은 특허 출원·S/W 등록비, 인증시험비를 지원받는다'), [])
        self.assertEqual(certs('특허를 보유한 중소기업'), [('certs', 'no', '특허 보유 없음')])


class AlreadyStartedTests(unittest.TestCase):
    def test_future_date_called_already_started_is_corrected(self):
        today = date(2026, 12, 9)
        self.assertEqual(conditions.fix_start_words('접수가 12월 17일 이미 시작된 뒤 1월 6일까지 이어집니다.', today), '접수가 12월 17일 시작해 1월 6일까지 이어집니다.')
        self.assertEqual(conditions.fix_start_words('접수는 12월 1일 이미 시작돼 진행 중', today), '접수는 12월 1일 이미 시작돼 진행 중')


class OrganizationNameTests(unittest.TestCase):
    def test_ministry_name_is_not_a_venture_requirement(self):
        company = interests.clean_company({'applicant': '법인 중소기업', 'certs': ['이노비즈']}, strict=False)
        certs = lambda text: [entry for entry in matching.check(text, company, date(2026, 12, 9)) if entry[0] == 'certs']
        self.assertEqual(certs('소관 중소벤처기업부, 수행 중소벤처기업진흥공단. 중소기업기본법상 중소기업'), [])
        self.assertEqual(certs('중소·벤처기업 대상'), [])
        self.assertEqual(certs('벤처기업만 신청 가능'), [('certs', 'no', '벤처기업 없음')])


class ReviewVerdictTests(unittest.TestCase):
    COMPANY = {'places': [{'region': '대구', 'city': '북구'}], 'applicant': '법인 중소기업', 'founded': '2021-05', 'employees': 12, 'revenue': 3.5,
               'industry': '정보통신업(SW)', 'product': 'AI 기반 의료영상 분석 SW', 'certs': ['벤처기업']}

    def verdict(self, cell):
        company = interests.clean_company(self.COMPANY, strict=False)
        table = f'| 신청 자격 | 내 조건 |\n|---|---|\n| 임상시험 실시기관 | {cell} |'
        return judgements.fix_judgements(table, [], company, date(2026, 12, 9))[0].split('\n')[2].split('|')[2].strip()

    def test_applicant_kind_mismatch_stays_impossible(self):
        self.assertEqual(self.verdict('불가 — 임상시험 실시기관(병원)만 신청 가능, 기업은 해당 없음'), '불가 — 임상시험 실시기관(병원)만 신청 가능, 기업은 해당 없음')
        self.assertEqual(self.verdict('불가 — 의료기기 품목허가 보유 기업만, 허가 없음'), '확인 필요 — 의료기기 품목허가 보유 여부')

    def test_missing_input_stays_for_profile_fields(self):
        for cell in ('확인 필요 — 중소기업 여부 미입력', '확인 필요 — 창업 7년 이내 여부 미입력', '확인 필요 — 청년 대표 여부 미입력',
                     '확인 필요 — 제조업 해당 여부 미입력', '확인 필요 — 강원 소재 여부 미입력'):
            self.assertEqual(judgements._unfield(cell), cell)

    def test_deadline_after_started_words_is_not_a_start_date(self):
        today = date(2026, 12, 9)
        for text in ('접수 시작일이 지난 공고 3건은 12월 31일까지 신청할 수 있습니다.', '접수 시작일이 도래한 공고는 12월 20일 마감입니다.'):
            self.assertEqual(conditions.fix_start_words(text, today), text)

    def test_far_dates_keep_a_weekday_that_fits_another_year(self):
        today = date(2026, 12, 9)
        self.assertEqual(conditions.fix_weekdays('3.2(월) ~ 3.20(금)', today), '3.2(월) ~ 3.20(금)')
        self.assertEqual(conditions.fix_weekdays('12-13(토)', today), '12-13(일)')

    def test_patent_holding_words_and_negation(self):
        company = interests.clean_company({'applicant': '법인 중소기업', 'certs': ['이노비즈']}, strict=False)
        certs = lambda text: [entry[2] for entry in matching.check(text, company, date(2026, 12, 9)) if entry[0] == 'certs']
        for text in ('특허가 있는 기업', '특허 1건 이상 보유', '등록된 특허가 있어야', '지식재산권(특허) 보유 기업'):
            self.assertEqual(certs(text), ['특허 보유 없음'], text)
        for text in ('특허를 보유하지 않은 기업도 신청 가능', '특허 보유 여부 무관', '벤처기업 인증이 없어도 신청 가능'):
            self.assertEqual(certs(text), [], text)


class ReviewReportTests(unittest.TestCase):
    def test_summary_line_counts_a_moved_upcoming_section(self):
        text = '\n'.join(['새 공고 1건 · 지금 신청할 수 있는 공고 2건', '', '**새 공고**', '', '| 공고명 | 마감 |', '|---|---|', '| 가 [1] | 12-20 |', '',
                          '**지금 신청할 수 있는 공고**', '', '| 공고명 | 마감 |', '|---|---|', '| 나 [2] | 12-30 |', '',
                          '**접수 예정**', '', '| 공고명 | 마감 |', '|---|---|', '| 다 [3] | 1-30 |'])
        self.assertEqual(daily_report.refresh_summary(text).split('\n')[0], '새 공고 1건 · 지금 신청할 수 있는 공고 1건 · 접수 예정 1건')

    def test_reason_dates_ignore_version_numbers_and_dash_is_empty(self):
        self.assertEqual(daily_report._MONTH_DAY.findall("12-03 'AI 바우처 3.0' 질문"), [('12', '03', '', '')])


class UnfieldClauseTests(unittest.TestCase):
    def test_earlier_clause_does_not_decide_the_field(self):
        cell = '확인 필요 — 제조·개발 중소기업만 대상, 국내 소재 법인은 충족하나 의료기기 품목허가 보유 여부 미입력'
        self.assertEqual(judgements._unfield(cell), cell[:-3] + '미확인')

    def test_growth_rates_are_not_profile_fields(self):
        self.assertEqual(judgements._unfield('확인 필요 — 성장성(매출·고용 증가율) 미입력'), '확인 필요 — 성장성(매출·고용 증가율) 미확인')
        company = interests.clean_company({'applicant': '법인 중소기업', 'revenue': 3.5}, strict=False)
        table = '| 신청 자격 | 내 조건 |\n|---|---|\n| 매출 연평균 증가율 5% 이상 | 확인 필요 — 최근 3년 매출 연평균 증가율 5% 이상 여부 미입력 |'
        cell = judgements.fix_judgements(table, [], company, date(2026, 12, 9))[0].split('\n')[2].split('|')[2].strip()
        self.assertEqual(cell, '확인 필요 — 최근 3년 매출 연평균 증가율 5% 이상 여부 미확인')


class PurposeRegionTests(unittest.TestCase):
    def test_region_named_in_the_purpose_is_not_a_location_requirement(self):
        company = interests.clean_company({'places': [{'region': '대구', 'city': '북구'}], 'applicant': '법인 중소기업'}, strict=False)
        region = lambda text: [entry[2] for entry in matching.check(text, company, date(2026, 12, 9)) if entry[0] == 'region']
        self.assertEqual(region('전남광주통합특별시의 실증거점을 활용하여 도시·생활 분야의 인공지능 기술을 개발'), [])
        self.assertEqual(region('울산 테크노파크에서 수행하는 실증 사업'), [])
        self.assertEqual(region('광주·전남 소재 중소기업'), ['소재지 어긋남(광주·전남)'])
        self.assertEqual(region('전라남도 내 사업장 보유 기업'), ['소재지 어긋남(전남)'])
