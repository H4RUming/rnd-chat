"""엑셀 내보내기(export_notices): 서버가 검색 결과를 끝까지 넘겨 행을 직접 채운다."""
import asyncio
import io
import json
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from openpyxl import load_workbook

from chat import docs, files, localtools, sweep, tools


def _notice(number, **extra):
    item = {'notice_id': f'PBLN_{number:015d}', 'title': f'공고 {number}', 'category': '기술', 'region': '강원', 'ministry': '중소벤처기업부',
            'agency': '강원테크노파크', 'application_start': '2026-11-01', 'application_end': '2026-11-10', 'posted_at': '2026-11-01', 'status': '마감'}
    item.update(extra)
    return item


class FakeHub:
    """search_history 를 쪽으로 나눠 주고, get_history_requirements 는 30건씩만 받는 가짜 자료 서버."""

    def __init__(self, notices, history=None, listed=None, projects=None, fail=None):
        self.notices = notices                       # 검색에 걸리는 공고(순서대로)
        self.history = {item['notice_id']: item for item in (history if history is not None else notices)}
        self.listed = {item['notice_id']: item for item in (listed or [])}      # 기업마당에만 있는 공고(get_notice)
        self.projects = projects or []
        self.fail = fail or {}                       # (도구, offset 또는 첫 번호) → 남은 실패 횟수
        self.calls = []
        self.running = self.most = 0
        self.results = {name: None for name in ('search_history', 'search_notices', 'get_history_requirements', 'get_notice', 'search_projects')}

    def _failing(self, key):
        if self.fail.get(key, 0) > 0:
            self.fail[key] -= 1
            return True
        return False

    async def call(self, name, arguments):
        self.calls.append((name, arguments))
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            await asyncio.sleep(0.001)
            return self._answer(name, arguments)
        finally:
            self.running -= 1

    def _page(self, items, arguments, key='results'):
        offset, limit = arguments.get('offset', 0), arguments.get('limit', 20)
        chunk = items[offset:offset + limit]
        following = offset + limit if offset + limit < len(items) else None
        return tools.ToolResult(json.dumps({'total': len(items), 'offset': offset, key: chunk, 'next_offset': following,
                                            'scope': {'data_as_of': '2026-12-01T09:02:25'}}, ensure_ascii=False))

    def _answer(self, name, arguments):
        if name in ('search_history', 'search_notices'):
            if self._failing((name, arguments.get('offset'))):
                return tools.ToolResult('서버 오류', is_error=True)
            return self._page(self.notices, arguments)
        if name == 'search_projects':
            return self._page(self.projects, arguments, 'items')
        if name == 'get_history_requirements':
            ids = arguments['notice_ids']
            assert len(ids) <= 30, len(ids)
            if self._failing((name, ids[0])):
                return tools.ToolResult('서버 오류', is_error=True)
            results = []
            for key in ids:
                item = self.history.get(key)
                if item is None:
                    results.append({'notice_id': key, 'error': '이력에 없는 공고입니다.'})
                elif item.get('_scan'):
                    results.append({**item, 'url': f'https://www.bizinfo.go.kr/x?pblancId={key}', 'note': '공고문을 글로 읽을 수 없습니다(스캔본·그림). 확인하세요.'})
                else:
                    results.append({**item, 'url': f'https://www.bizinfo.go.kr/x?pblancId={key}',
                                    'eligibility': [f'## 페이지 2 □ 신청자격 {key} 강원 소재 중소기업', '○ 제외 대상  휴폐업'], 'support': ['지원 1천만원']})
            return tools.ToolResult(json.dumps({'count': len(results), 'results': results}, ensure_ascii=False))
        if name == 'get_notice':
            item = self.listed.get(arguments['notice_id'])
            if item is None:
                return tools.ToolResult('없는 공고입니다', is_error=True)
            return tools.ToolResult(json.dumps(item, ensure_ascii=False))
        return tools.ToolResult(f'없는 도구입니다: {name}', is_error=True)


class ExportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.mkdtemp(prefix='rndchat-test-')
        self.addCleanup(shutil.rmtree, folder, True)
        self.store = files.FileStore(Path(folder) / 'files')

    def export(self, hub, **arguments):
        local = localtools.LocalTools(self.store, 'kim', hub=hub)
        local.today = date(2026, 11, 15)
        arguments.setdefault('filename', '내보내기 시험')
        result = asyncio.run(local.call('export_notices', arguments))
        note = json.loads(result.text) if not result.is_error else None
        return result, note

    def workbook(self, result):
        meta, data = self.store.get('kim', result.files[0]['id'])
        self.assertEqual('xlsx', meta['kind'])
        return load_workbook(io.BytesIO(data))

    def requirement_batches(self, hub):
        return [len(arguments['notice_ids']) for name, arguments in hub.calls if name == 'get_history_requirements']

    def test_pages_through_whole_search_and_fills_rows(self):
        notices = [_notice(100000 + n) for n in range(223)]
        notices[5]['application_end'] = '2026-11-30'          # 접수 중
        notices[6]['application_start'], notices[6]['application_end'] = '2026-12-01', '2026-12-20'   # 접수 예정
        hub = FakeHub(notices)
        search = {'query_text': 'AI|인공지능', 'region': '강원', 'posted_from': '2025-01-01', 'posted_to': '2026-11-30', 'match': 'full', 'limit': 5, 'offset': 40}
        result, note = self.export(hub, tool='search_history', arguments=search)
        self.assertFalse(result.is_error, result.text)
        self.assertEqual((223, 223, 223, True), (note['rows'], note['total'], note['with_excerpt'], note['complete']))
        pages = [arguments for name, arguments in hub.calls if name == 'search_history']
        self.assertEqual([0, 100, 200], sorted(page['offset'] for page in pages))
        self.assertTrue(all(page['limit'] == 100 and page['query_text'] == 'AI|인공지능' for page in pages))   # 모델이 준 limit·offset 은 버린다
        self.assertEqual([30] * 7 + [13], self.requirement_batches(hub))
        self.assertLessEqual(hub.most, localtools.EXPORT_CONCURRENCY)
        self.assertEqual(1, len(result.files))
        book = self.workbook(result)
        self.assertEqual(['공고', '조건'], book.sheetnames)
        sheet = book['공고']
        self.assertEqual(localtools.NOTICE_COLUMNS, [cell.value for cell in sheet[1]])
        self.assertEqual(224, sheet.max_row)
        self.assertEqual(f'A1:J224', sheet.auto_filter.ref)
        first = [cell.value for cell in sheet[2]]
        self.assertEqual(['공고 100000', '강원', '중소벤처기업부 / 강원테크노파크', '2026-11-01', '2026-11-10', '마감'], first[:6])
        self.assertTrue(first[6].startswith('□ 신청자격 PBLN_000000000100000'), first[6])
        self.assertNotIn('페이지', first[6])
        self.assertNotIn('', first[6])
        self.assertEqual('PBLN_000000000100000', first[9])
        link = sheet.cell(row=2, column=9)
        self.assertEqual(link.value, link.hyperlink.target)
        self.assertTrue(link.value.startswith('https://'))
        self.assertEqual(['접수 중', '접수 예정'], [sheet.cell(row=7, column=6).value, sheet.cell(row=8, column=6).value])
        self.assertEqual({'마감': 221, '접수 중': 1, '접수 예정': 1}, note['by_status'])
        self.assertEqual([f'PBLN_{100000 + n:015d}' for n in range(223)], [sheet.cell(row=r, column=10).value for r in range(2, 225)])
        conditions = {row[0]: row[1] for row in book['조건'].iter_rows(min_row=2, values_only=True)}
        self.assertEqual('AI|인공지능', conditions['검색어 (query_text)'])
        self.assertEqual('강원', conditions['지역 (region)'])
        self.assertNotIn('limit', ' '.join(conditions))
        self.assertEqual('223', str(conditions['표에 담은 건수']))
        self.assertIn('2026-12-01 09:02', conditions['자료 기준 시각'])
        self.assertIn('만든 시각', conditions)

    def test_notice_id_normalisation(self):
        for raw, expected in (('PBLN_000000000127876', 'PBLN_000000000127876'), ('127876', 'PBLN_000000000127876'), (127876, 'PBLN_000000000127876'),
                              ('pbln_127876', 'PBLN_000000000127876'), (' PBLN-000127876 ', 'PBLN_000000000127876'), ('abc', None), ('0', None), ('', None),
                              ('PBLN_1234567890123456', None)):
            self.assertEqual(expected, localtools.notice_id(raw), raw)

    def test_ids_judgements_and_missing_rows(self):
        known = [_notice(127876), _notice(127800, _scan=True, overview='개요.\n☞ 강원 소재 기업\n- 공장 등록\n☞ 1천만원 지원')]
        fresh = {'notice_id': 'PBLN_000000000128146', 'title': '막 올라온 공고', 'region': '전남광주', 'agency': '전남광주통합특별시',
                 'implementing_agency': '인공지능산업융합사업단', 'application_start': '2026-11-10', 'application_end': '2026-12-04',
                 'url': 'https://www.bizinfo.go.kr/x?pblancId=PBLN_000000000128146'}
        hub = FakeHub([], history=known, listed=[fresh])
        result, note = self.export(hub, notice_ids=['127876', 'PBLN_000000000127800', '128146', 'pbln_999999', 'abc', '127876'],
                                   judgements={'127876': '가능 — 강원 소재 중소기업', 'PBLN_000000000128146': '불가 — 지역 다름', '555': '확인 필요'})
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(3, note['rows'])
        self.assertEqual(['PBLN_000000000999999'], note['missing'])
        self.assertEqual(['abc'], note['unreadable_ids'])
        self.assertEqual(['PBLN_000000000000555'], note['judgements_unmatched'])
        self.assertEqual(2, note['judged'])
        self.assertFalse(note['complete'])
        self.assertEqual((1, 1), (note['with_excerpt'], note['with_overview_only']))
        self.assertEqual([4], self.requirement_batches(hub))
        sheet = self.workbook(result)['공고']
        rows = [[cell.value for cell in row] for row in sheet.iter_rows(min_row=2)]
        self.assertEqual(['PBLN_000000000127876', 'PBLN_000000000127800', 'PBLN_000000000128146'], [row[9] for row in rows])   # 준 순서, 겹친 번호는 한 번
        self.assertEqual(['가능 — 강원 소재 중소기업', None, '불가 — 지역 다름'], [row[7] for row in rows])
        self.assertEqual('[사업개요] 강원 소재 기업 - 공장 등록', rows[1][6])
        self.assertEqual('전남광주통합특별시 / 인공지능산업융합사업단', rows[2][2])
        self.assertEqual('접수 중', rows[2][5])
        conditions = {row[0]: row[1] for row in self.workbook(result)['조건'].iter_rows(min_row=2, values_only=True)}
        self.assertIn('PBLN_000000000999999', conditions['가져오지 못한 번호'])

    def test_judgements_on_unknown_profile_facts_are_downgraded(self):
        """엑셀의 "내 조건" 칸도 답의 표와 같다: 내 정보에 없는 사실(매출)로 "가능"이라 하지 않는다."""
        hub = FakeHub([_notice(1), _notice(2)])
        local = localtools.LocalTools(self.store, 'kim', hub=hub)
        local.today = date(2026, 11, 15)
        local.profile = lambda: {'region': '강원', 'applicant': '법인 중소기업'}
        result = asyncio.run(local.call('export_notices', {'filename': '판정 시험', 'notice_ids': ['1', '2'],
                                                          'judgements': {'1': '가능 — 매출 30억 이하 충족', '2': '가능 — 강원 소재 중소기업'}}))
        note = json.loads(result.text)
        rows = [[cell.value for cell in row] for row in self.workbook(result)['공고'].iter_rows(min_row=2)]
        self.assertTrue(rows[0][7].startswith('확인 필요') and '매출' in rows[0][7], rows[0][7])
        self.assertEqual('가능 — 강원 소재 중소기업', rows[1][7])
        self.assertEqual(1, note['judgements_fixed'])

    def test_search_with_selected_ids(self):
        hub = FakeHub([_notice(n) for n in range(1, 151)])
        result, note = self.export(hub, tool='search_history', arguments={'query_text': 'AI'}, notice_ids=['3', '120', '7'])
        self.assertEqual(3, note['rows'])
        self.assertEqual([3], self.requirement_batches(hub))
        sheet = self.workbook(result)['공고']
        self.assertEqual(['PBLN_000000000000003', 'PBLN_000000000000120', 'PBLN_000000000000007'], [sheet.cell(row=r, column=10).value for r in (2, 3, 4)])

    def test_requirement_failures_retry_then_leave_rows(self):
        notices = [_notice(n) for n in range(1, 71)]
        hub = FakeHub(notices, fail={('get_history_requirements', notices[0]['notice_id']): 1, ('get_history_requirements', notices[30]['notice_id']): 5})
        result, note = self.export(hub, tool='search_history', arguments={'query_text': 'AI'})
        self.assertEqual(70, note['rows'])
        self.assertEqual(40, note['with_excerpt'])                    # 첫 묶음은 다시 물어 받았고, 둘째 묶음은 끝내 받지 못했다
        self.assertEqual(30, note['excerpt_failed'])
        self.assertTrue(note['complete'])                             # 행은 모두 담았다(발췌만 빠졌다)

    def test_page_failure_is_reported(self):
        hub = FakeHub([_notice(n) for n in range(1, 251)], fail={('search_history', 100): 5})
        result, note = self.export(hub, tool='search_history', arguments={'query_text': 'AI'})
        self.assertEqual(150, note['rows'])
        self.assertEqual(250, note['total'])
        self.assertFalse(note['complete'])
        self.assertIn('150건만', note['caution'])

    def test_row_cap(self):
        hub = FakeHub([_notice(n) for n in range(1, 451)])
        with mock.patch.object(localtools, 'MAX_EXPORT_ROWS', 250):
            result, note = self.export(hub, tool='search_history', arguments={'query_text': 'AI'})
        self.assertEqual((250, 450, False), (note['rows'], note['total'], note['complete']))
        self.assertIn('상한 250건', note['caution'])
        self.assertEqual([0, 100, 200], sorted(arguments['offset'] for name, arguments in hub.calls if name == 'search_history'))
        self.assertEqual(251, self.workbook(result)['공고'].max_row)
        with mock.patch.object(localtools, 'MAX_EXPORT_ROWS', 2):
            result, _ = self.export(hub, notice_ids=['1', '2', '3'])
        self.assertTrue(result.is_error)

    def test_projects_keep_numbers_as_text(self):
        projects = [{'project_number': f'27700009{n:02d}', 'title': f'양자 과제 {n}', 'year': 2026, 'ministry': '과학기술정보통신부', 'program': '양자사업',
                     'organization': '한국외국어대학교', 'manager': '홍길동', 'total_period': '2026-03-03 ~ 2026-12-31', 'government_funds': 150000000,
                     'keywords': '양자컴퓨팅', 'url': f'https://www.ntis.go.kr/project/pjtInfo.do?pjtId=27700009{n:02d}'} for n in range(30)]
        hub = FakeHub([], projects=projects)
        result, note = self.export(hub, tool='search_projects', arguments={'query_text': '양자컴퓨팅'}, columns=['키워드', '지원분야'],
                                   judgements={'2770000901': '관련 — 양자 인코딩'})
        self.assertEqual((30, 30, True, 1, ['지원분야']), (note['rows'], note['total'], note['complete'], note['judged'], note['columns_ignored']))
        self.assertNotIn('with_excerpt', note)
        self.assertEqual([], self.requirement_batches(hub))
        sheet = self.workbook(result)['과제']
        self.assertEqual(localtools.PROJECT_COLUMNS + ['키워드'], [cell.value for cell in sheet[1]])
        row = [cell.value for cell in sheet[3]]
        self.assertEqual('2770000901', row[10])
        self.assertIsInstance(row[10], str)
        self.assertEqual(150000000, row[7])
        self.assertEqual('관련 — 양자 인코딩', row[8])
        self.assertEqual('양자컴퓨팅', row[11])

    def test_offered_only_with_data_servers_and_bad_requests(self):
        names = lambda local: {spec['function']['name'] for spec in local.specs()}
        self.assertNotIn('export_notices', names(localtools.LocalTools(self.store, 'kim')))
        self.assertIn('export_notices', names(localtools.LocalTools(self.store, 'kim', hub=FakeHub([]))))
        self.assertIn('export_notices', localtools.NAMES)
        hub = FakeHub([])
        for arguments, expected in (({}, '무엇을 내보낼지'), ({'tool': 'search_web', 'arguments': {}}, 'tool 은'), ({'tool': 'search_history'}, 'tool 은'),
                                    ({'notice_ids': ['abc']}, '읽지 못했습니다')):
            result, _ = self.export(hub, **arguments)
            self.assertTrue(result.is_error, arguments)
            self.assertIn(expected, result.text)
        result = asyncio.run(localtools.LocalTools(self.store, 'kim').call('export_notices', {'filename': 'x', 'notice_ids': ['1']}))
        self.assertTrue(result.is_error)
        result, note = self.export(hub, tool='search_history', arguments='{"query_text": "없는말"}')      # JSON 글로 감싼 인자도 받는다
        self.assertFalse(result.is_error)
        self.assertEqual((None, 0, []), (note['created'], note['rows'], result.files))
        self.assertIn('파일을 만들지 않았습니다', note['note'])

    def test_create_spreadsheet_points_to_export(self):
        local = localtools.LocalTools(self.store, 'kim')
        result = asyncio.run(local.call('create_spreadsheet', {}))
        self.assertTrue(result.is_error)
        self.assertIn('export_notices', result.text)
        spec = next(spec for spec in localtools.SPECS if spec['function']['name'] == 'create_spreadsheet')
        self.assertIn('export_notices', spec['function']['description'])

    def test_collect_follows_next_offset_when_pages_are_uneven(self):
        class Uneven(FakeHub):
            def _page(self, items, arguments, key='results'):
                offset = arguments.get('offset', 0)
                chunk = items[offset:offset + 40]                   # 서버가 한 쪽에 40건만 준다
                following = offset + 40 if offset + 40 < len(items) else None
                return tools.ToolResult(json.dumps({'total': len(items), key: chunk, 'next_offset': following}))
        hub = Uneven([_notice(n) for n in range(1, 101)])
        collected = asyncio.run(sweep.collect(hub, 'search_history', {'query_text': 'x'}, 1000, float('inf')))
        self.assertEqual(100, len(collected['items']))
        self.assertEqual([0, 40, 80], [arguments['offset'] for _, arguments in hub.calls])

    def test_build_xlsx_text_columns_and_widths(self):
        data = docs.build_xlsx([{'columns': ['번호', '금액'], 'rows': [['0012345', '1,500'], ['2770000940', 2770000940]], 'text_columns': [0], 'widths': [20, None]}])
        sheet = load_workbook(io.BytesIO(data)).active
        self.assertEqual(['0012345', '2770000940'], [sheet['A2'].value, sheet['A3'].value])
        self.assertEqual([1500, 2770000940], [sheet['B2'].value, sheet['B3'].value])
        self.assertEqual(20, sheet.column_dimensions['A'].width)


if __name__ == '__main__':
    unittest.main()
