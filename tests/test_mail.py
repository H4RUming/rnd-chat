"""데일리 보고 메일: 공고 카드(마감 배지·내 조건 배지·카드 전체 링크), 머리와 꼬리, 글 본문, 회사 정보 단추, 보고 프롬프트의 칸,
보고의 공고 표를 원자료와 맞추기(마감일·내 조건·요약의 숫자)."""
import asyncio
import json
import re
import unittest
from datetime import date
from types import SimpleNamespace

from chat import interests, mailer, tasks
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
                self.assertEqual(mailer.dday(mailer.due_date(written, TODAY), TODAY), expected)

    def test_dates_are_read_in_common_shapes_and_unreadable_ones_give_none(self):
        self.assertEqual(mailer.due_date('2026.12.05', TODAY), date(2026, 12, 5))
        self.assertEqual(mailer.due_date('2026-11-20 ~ 2026-12-05', TODAY), date(2026, 12, 5))      # 접수 기간이면 끝 날
        self.assertEqual(mailer.due_date('**2026년 12월 9일**', TODAY), date(2026, 12, 9))
        self.assertEqual(mailer.due_date('1월 5일', TODAY), date(2027, 1, 5))                       # 연도가 없으면 가까운 쪽 해
        self.assertEqual(mailer.due_date('12-03', TODAY), date(2026, 12, 3))
        for written in ('상시', '예산 소진 시', '', '공고문 확인 필요', '2026-13-40'):
            self.assertIsNone(mailer.due_date(written, TODAY), written)

    def test_verdict_cell_is_split_into_label_and_reason(self):
        self.assertEqual(mailer.verdict('가능 — 강원 소재·중소기업'), ('가능', '강원 소재·중소기업'))
        self.assertEqual(mailer.verdict('**확인  필요** - 업종 미입력'), ('확인 필요', '업종 미입력'))
        self.assertEqual(mailer.verdict('불가: 예비창업자 전용'), ('불가', '예비창업자 전용'))
        self.assertEqual(mailer.verdict('불가능하지 않음'), ('', '불가능하지 않음'))
        self.assertEqual(mailer.verdict('중소벤처기업부'), ('', '중소벤처기업부'))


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

    def test_prepare_column_is_found_and_unknown_items_are_dropped(self):
        columns = mailer.notice_columns(['공고명', '지역', '신청 마감', '내용 요약', '준비할 것', '내 조건'])
        self.assertEqual({key: columns[key] for key in ('summary', 'prepare', 'verdict')}, {'summary': 3, 'prepare': 4, 'verdict': 5})
        self.assertEqual(columns['extra'], [])
        self.assertEqual(mailer.notice_columns(['공고명', '마감', '제출 서류'])['prepare'], 2)
        self.assertIsNone(mailer.notice_columns(['공고명', '지역', '신청 마감', '내용 요약', '내 조건'])['prepare'])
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
        self.assertIn('이번 주 마감 <b style="color:#18181b">1</b> · 새 공고 <b style="color:#18181b">1</b> · 지금 신청 가능 <b style="color:#18181b">0</b>', page)
        self.assertNotIn('이번 주 마감 1건', page)                                                # 첫 줄은 머리의 요점으로 옮긴다(본문에 두 번 싣지 않는다)
        self.assertIn('>강원 · 법인 중소기업</div>', page)
        self.assertIn('href="https://rnd.test/?profile=1"', page)
        self.assertIn('>회사 정보 고르기</a>', page)
        self.assertIn('>이번 주 마감</h2>', page)
        self.assertIn('>에이전트에서 이어서 보기</a>', page)
        self.assertEqual(page.count('받는 시각·조건은 에이전트의 내 조건에서 바꿀 수 있습니다.'), 1)
        self.assertEqual(len(cards_of(page)), 2)
        self.assertTrue(plain.startswith('R&D 검색 · 데일리 보고\n12월 1일 (화)\n이번 주 마감 1 · 새 공고 1 · 지금 신청 가능 0\n강원 · 법인 중소기업\n'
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
    def test_daily_prompt_asks_for_the_six_notice_columns(self):
        order = tasks.instruction({'kind': tasks.DAILY, 'topics': ['인공지능'], 'title': '데일리 보고', 'what': 'x'}, DAY)
        self.assertEqual(tasks.NOTICE_HEADER, '| 공고명 | 지역 | 신청 마감 | 사업 내용 | 준비할 것 | 내 조건 |')
        self.assertIn(tasks.NOTICE_HEADER, order)
        for expected in ('YYYY-MM-DD', 'get_history_requirements', '발췌에 없는 목적·금액·대상·조건은 쓰지 않습니다', '가능 / 확인 필요 / 불가',
                         '"가능"이라 쓰지 않고', '맨 첫 줄에는 오늘 보고의 요점', '**이번 주 마감**', '**새 공고**', '**지금 신청할 수 있는 공고**'):
            self.assertIn(expected, order)
        self.assertNotIn('소관', order)
        self.assertEqual(mailer.notice_columns(tasks.NOTICE_HEADER.strip('|').split('|'))['extra'], [])      # 메일이 칸마다 자리를 안다

    def test_tally_counts_only_notice_tables(self):
        answer = ('요점\n\n**이번 주 마감**\n\n' + HEADER + '| a | 전국 | 2026-12-02 | s | 가능 — x |\n\n| 참고 | 값 |\n|---|---|\n| x | y |\n| z | w |\n\n'
                  '**새 공고**\n\n없음\n')
        self.assertEqual(tasks.tally(answer), {'마감': 1, '새 공고': 0})


class PreambleTests(unittest.TestCase):
    def test_working_notes_before_the_report_are_cut(self):
        # 실측: 모델이 고르던 메모(공고 번호 목록, "분류:")를 요점 줄 앞에 그대로 적었다
        notes = '**분야·주제 직접 맞는 공고:**\n\n- PBLN_000000000128022: AI데이터센터 — AI\n\n**분류:**\n\n- 이번 주 마감: 128022\n\n'
        report = '**이번 주 마감 1건 · 새 공고 0건**\n\n**이번 주 마감**\n\n' + HEADER + '| 가[1] | 전국 | 2026-12-03 | 요약 | 가능 — x |\n'
        self.assertEqual(tasks.trim_preamble(notes + report), report.strip())
        self.assertEqual(tasks.trim_preamble('메모\n\n**이번 주 마감**\n\n없음'), '**이번 주 마감**\n\n없음')      # 요점 줄이 없으면 첫 부분 앞에서
        self.assertEqual(tasks.trim_preamble(report), report)
        self.assertEqual(tasks.trim_preamble('새 소식 없음'), '새 소식 없음')
        page, _ = mailer.render(report, [source(1, URL, '가')], 't', day=DAY, kind=mailer.DAILY)
        self.assertNotIn('1건 · 새 공고 0건', page)                                                  # 굵게 쓴 요점 줄도 머리로 옮긴다
        self.assertIn('>이번 주 마감</h2>', page)

    def test_unbacked_amounts_inside_brackets_go_with_their_bracket(self):
        self.assertEqual(tasks._unbacked('인허가 컨설팅 지원(1개사 최대 2억 원)', '지원금액 10,000천원 이내'), '인허가 컨설팅 지원')
        self.assertEqual(tasks._unbacked('컨설팅 지원(1개사 최대 1천만 원)', '지원금액 10,000천원 이내'), '컨설팅 지원(1개사 최대 1천만 원)')
        self.assertEqual(tasks._unbacked('설비비 최대 15억 원(국비 70%) 지원', '국비 70%'), '설비비 (국비 70%) 지원')      # 근거 있는 비율은 남는다
        self.assertEqual(tasks._unbacked('최대 9억 원', ''), '지원 내용 공고문 확인 필요')
        # 실측: 공고문의 천원 단위를 만 원으로 바꾸며 10배 틀렸다("10,000천원" → "1억 원", "19,200천원" → "19,200만 원", "400천 원" → "400만원")
        backing = '지원금액 : 10,000천원 이내 정부지원금 16,000천원 총사업비 19,200천원 기업부담 10% 민간부담 20% (기업당 400천 원 내외 지원)'
        self.assertEqual(tasks._unbacked('인허가 컨설팅·임상시험지원, 1개 기업 1억 원 이내(기업부담 10% 이상)', backing),
                         '인허가 컨설팅·임상시험지원 (기업부담 10% 이상)')
        self.assertEqual(tasks._unbacked('임상실증 지원, 정부지원금 최대 1,600만 원(총사업비 19,200만 원, 민간부담 20%)', backing),
                         '임상실증 지원, 정부지원금 최대 1,600만 원(민간부담 20%)')
        self.assertEqual(tasks._unbacked('샘플 구입·홍보 지원(기업당 400만원 내외)', backing), '샘플 구입·홍보 지원')
        self.assertEqual(tasks._unbacked('샘플 구입·홍보 지원(기업당 40만 원 내외)', backing), '샘플 구입·홍보 지원(기업당 40만 원 내외)')


class DescriptionTests(unittest.TestCase):
    """8라운드: "사업 내용"은 어떤 사업인지 + 받는 것, 두 문장. 코드는 문장마다 덜어 낼 뿐 지어 넣지 않는다."""
    def test_sentences_are_kept_whole(self):
        two = '제조 중소기업이 공장 설비에 AI를 붙이도록 전문기관이 진단부터 실증까지 함께하는 사업. 기업당 최대 5천만 원, 사업비의 70% 지원.'
        self.assertEqual(tasks.short_description(two), two)
        three = '클라우드 보안 서비스를 써 보게 돕는 사업입니다.서비스 이용료의 90%, 기업당 최대 405만원 지원. 셋째 문장.'
        self.assertEqual(tasks.short_description(three), '클라우드 보안 서비스를 써 보게 돕는 사업입니다. 서비스 이용료의 90%, 기업당 최대 405만원 지원.')
        # 문장 안에서는 자르지 않는다(실측: 쉼표 대목으로 덜어 내니 목록 가운데서 끊겼다). 너무 길면 둘째 문장을 통째로 뺀다
        listed = 'AI 데이터센터의 컴퓨팅자원을 쓸 이용자를 뽑는 사업. 선정 기업은 가속기·스토리지(기본 50TB), AI 개발도구, 보안서비스를 1년간 이용한다.'
        self.assertEqual(tasks.short_description(listed), listed)
        first = '가' * 120 + ' 사업.'
        self.assertEqual(tasks.short_description(first + ' ' + '나' * 90 + ', 다 지원.'), first)
        self.assertEqual(tasks.short_description('스마트공장 구축 지원, 회당 최대 2억원(50~70%)'), '스마트공장 구축 지원, 회당 최대 2억원(50~70%)')

    def test_fix_report_trims_the_description_and_drops_unbacked_money(self):
        header = tasks.NOTICE_HEADER + '\n|' + '---|' * len(tasks.NOTICE_COLUMNS) + '\n'
        answer = header + '| 공고[1] | 전국 | 2026-12-05 | 의료기기 기업의 해외 인허가를 돕는 사업. 기업당 최대 9억 원 지원. | 공고문 확인 | 확인 필요 — x |\n'
        excerpt = {'PBLN_000000000000001': {'support': ['해외 인허가 컨설팅 비용 지원'], 'eligibility': [], 'documents': [], 'overview': []}}
        fixed, _ = tasks.fix_report(answer, [source(1, URL, '공고')], DAY, None, None, excerpt)
        row = next(line for line in fixed.split('\n') if line.startswith('| 공고[1]'))
        self.assertIn('의료기기 기업의 해외 인허가를 돕는 사업.', row)
        self.assertNotIn('9억', row)                                                   # 발췌에 없는 금액은 뺀다


class SummaryLengthTests(unittest.TestCase):
    def test_long_summaries_keep_only_leading_clauses(self):
        long = ('AI 기반 디지털헬스 제품 개발기업에 제품 고도화·인허가·실증·해외인증 지원, 펫 영양제·간식·사료(AI 기반 예측 돌봄, IoT 연동) 대상, '
                '상호출자제한기업집단 제외')
        self.assertEqual(tasks.short_summary(long), 'AI 기반 디지털헬스 제품 개발기업에 제품 고도화·인허가·실증·해외인증 지원')
        self.assertEqual(tasks.short_summary('스마트공장 구축 지원, 회당 최대 2억원(50~70%)'), '스마트공장 구축 지원, 회당 최대 2억원(50~70%)')
        priced = '임상실증·성능평가·실증 통합지원 사업의 의료기기 제조 중소기업 지원, 정부지원금 최대 16,000천원(민간부담 20%), 대기업 제외'
        self.assertEqual(tasks.short_summary(priced, 70, 110), '임상실증·성능평가·실증 통합지원 사업의 의료기기 제조 중소기업 지원, 정부지원금 최대 16,000천원(민간부담 20%)')
        self.assertEqual(tasks.short_summary('가' * 90), '가' * 90)                                    # 쉼표가 없으면 그대로(자르지 않는다)
        answer = HEADER + f'| 공고[1] | 전국 | 2026-12-05 | {long} | 확인 필요 — x |\n'
        fixed, _ = tasks.fix_report(answer, [source(1, URL, '공고')], DAY, None, None, {})
        self.assertIn('| AI 기반 디지털헬스 제품 개발기업에 제품 고도화·인허가·실증·해외인증 지원, 펫 영양제·간식·사료(AI 기반 예측 돌봄, IoT 연동) 대상 |', fixed)   # 8라운드: 85자까지
        # 내 조건의 이유는 REASON_CHARS(110자)까지 그대로 두고(7라운드: 공고의 조건과 내 정보를 함께 적는다), 넘으면 앞 대목만
        reason = '확인 필요 — 강원 소재 중소기업, 제조업·정보통신업·침해사고 피해기업, 24~25년 선정기업 재신청 불가(피해기업 제외), 대표자 동일 다수 기업 1개만'
        fixed, _ = tasks.fix_report(HERE_ROW.format(reason), [source(1, URL, '공고')], DAY, None, None, {})
        self.assertIn(f'| {reason} |', fixed)
        longer = reason + ', 휴·폐업 기업과 국세·지방세 체납 기업은 신청 제외, 최근 3년 내 부정수급 이력 기업 제외'
        fixed, _ = tasks.fix_report(HERE_ROW.format(longer), [source(1, URL, '공고')], DAY, None, None, {})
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
        fixed, count = tasks.fix_report(answer, sources, DAY, interests.gaps(self.COMPANY), self.COMPANY, excerpts)
        rows = [line for line in fixed.split('\n') if line.startswith('| ') and '[' in line]
        first, second = (tasks._cells(row) for row in rows)
        self.assertEqual(first[2], '2026-12-05')                         # 출처의 접수 마감일
        self.assertEqual(first[3], '제조기업에 시제품 제작비 지원')        # 발췌에 없는 금액(1억 원)은 뺀다
        self.assertEqual(first[4], '확인 필요 — 업종 미입력')             # 제조업만 받는데 업종을 모른다
        self.assertEqual(second[2], '2026-12-31')
        self.assertEqual(second[3], '기업당 5,000만 원 이내 바우처 지원')  # 같은 금액(5천만원)은 그대로
        self.assertEqual(count, 4)
        self.assertTrue(fixed.startswith('요점\n\n| 공고명 |'))

    def test_without_profile_or_excerpts_only_the_deadline_is_checked(self):
        answer = HEADER + '| 공고[1] | 강원 | 2026-12-09 | 최대 9억 원 지원 | 가능 — 강원 소재 |\n'
        fixed, _ = tasks.fix_report(answer, [source(1, URL, '공고', '2026-11-01 ~ 2026-12-05')], DAY, None, None, {})
        self.assertEqual(tasks._cells(fixed.split('\n')[2]), ['공고[1]', '강원', '2026-12-05', '최대 9억 원 지원', '가능 — 강원 소재'])
        same, count = tasks.fix_report('표 없음', [], DAY, [], {}, {})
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
        settled = asyncio.run(tasks.settle_report(answer, [source(1, URL, '제조 공고')], local, DAY))
        self.assertEqual(asked, [('get_history_requirements', {'notice_ids': ['PBLN_000000000000001']})])
        self.assertIn('| 확인 필요 — 업종 미입력 |', settled)
        quiet = SimpleNamespace(hub=None, profile=lambda: self.COMPANY)                           # 자료 서버가 없어도 보고는 나간다(요약만 근거로)
        self.assertEqual(asyncio.run(tasks.settle_report(answer, [source(1, URL, '제조 공고')], quiet, DAY)), answer)


if __name__ == '__main__':
    unittest.main()
