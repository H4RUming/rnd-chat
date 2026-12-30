"""모델이 쓰는 이 서버 안의 도구: 첨부한 문서 고치기·들여다보기, 문서(DOCX)와 엑셀(XLSX) 새로 만들기.

MCP 서버의 도구와 함께 모델에 보이지만 실행은 여기서 한다. 만든 파일은 그 사용자의 보관함에 들어가고,
화면에는 파일 카드로 나타난다. 자료 서버가 돌려준 결과에서 출처를 모으는 일(observe)도 여기서 맡는다.
"""
from __future__ import annotations

import asyncio
import base64
from collections import Counter
from datetime import date, datetime
import json
import re
import time
from typing import Any
from zoneinfo import ZoneInfo

from . import docs, editing, hwp, interests, judgements as verdicts, sweep
from .files import FileError, FileStore, Previews, locate, pages_with, pdf_pages, render_page
from .sources import Sources
from .tools import ToolResult

MAX_CHANGES_KEPT = 300           # 파일 카드의 '바뀐 내용'에 싣는 건수
EDIT_PAGES_SHOWN = 3             # 고친 뒤 모델에 확인용으로 보여 주는 쪽 수
_CELL = {'anyOf': [{'type': 'string'}, {'type': 'number'}, {'type': 'object', 'properties': {
    'text': {'type': 'string'}, 'colspan': {'type': 'integer'}, 'rowspan': {'type': 'integer'}, 'bold': {'type': 'boolean'},
    'align': {'type': 'string', 'enum': ['left', 'center', 'right']}, 'shade': {'type': 'boolean'}}}]}
SPECS = [
    {'type': 'function', 'function': {
        'name': 'edit_document',
        'description': '''사용자가 첨부한 문서(HWP·HWPX·DOCX)의 원본을 그대로 두고 내용만 고쳐, 같은 형식의 파일로 돌려준다. 양식을 채우거나
문구를 바꿔 달라는 요청에 쓴다. 문서를 새로 그리지 않으므로 양식의 모양(글꼴·표·여백)이 그대로 남는다.

edits 는 고칠 내용의 목록이고, 좌표는 첨부 설명의 "개요"에 적힌 것을 쓴다(모두 0 부터 센다):
- {"op": "set_cell", "table": 3, "row": 1, "col": 2, "text": "…"}   표의 칸 내용을 바꾼다. 합쳐진 칸은 개요에 나온 좌표(왼쪽 위)에 쓴다.
  다른 표의 칸 안에 든 표("+표" 표시 뒤에 "[표 N] …, 표 M의 rXcY 칸 안"으로 나오는 것)도 그 표 번호로 쓴다.
- {"op": "replace_text", "find": "…", "replace": "…"}               문서 전체에서 글을 바꾼다. find 는 문서에 있는 그대로 적는다.
- {"op": "set_paragraph", "paragraph": 12, "text": "…"}             문단(p번호)의 글을 통째로 바꾼다. 빈 문단을 채울 때도 쓴다.
- {"op": "add_paragraphs", "after": 12, "lines": ["…", "…"]}       문단 뒤에 새 문단들을 넣는다(서술형 항목을 길게 쓸 때).
- {"op": "add_row", "table": 3, "row": 4}                          표의 그 행 아래에 같은 모양의 빈 행을 넣는다.
- {"op": "fill_field", "name": "성명", "value": "…"}                누름틀(개요 끝에 이름이 나열된 입력 칸)에 값을 넣는다.

쓰는 법:
- 항목 이름이 적힌 칸(예: "성명")은 건드리지 않고, 그 옆이나 아래의 값 칸에 쓴다. 예시·안내 문구("ㅇㅇ", "yyyy.mm.dd" 등)가 든 칸은 실제 값으로 바꾼다.
- 값은 사용자가 알려 준 정보와 도구로 찾은 자료만 쓴다. 모르는 칸은 그대로 둔다(지어내지 않는다).
- 한 번에 여러 건을 보낸다. 결과에는 건별 성공·실패와, 고친 쪽의 그림이 함께 온다. 그림을 보고 잘못 들어간 곳·칸을 넘친 곳이 있으면
  돌려받은 새 file_id 로 다시 고친다.''',
        'parameters': {'type': 'object', 'properties': {
            'file_id': {'type': 'string', 'description': '고칠 문서의 file_id(첨부 설명이나 앞선 결과에 적혀 있다)'},
            'edits': {'type': 'array', 'items': {'type': 'object', 'properties': {
                'op': {'type': 'string', 'enum': list(editing.OPS)}, 'table': {'type': 'integer'}, 'row': {'type': 'integer'}, 'col': {'type': 'integer'},
                'text': {'type': 'string'}, 'find': {'type': 'string'}, 'replace': {'type': 'string'}, 'paragraph': {'type': 'integer'},
                'after': {'type': 'integer'}, 'lines': {'type': 'array', 'items': {'type': 'string'}}, 'name': {'type': 'string'},
                'value': {'type': 'string'}, 'section': {'type': 'integer'}}, 'required': ['op']}},
            'filename': {'type': 'string', 'description': '돌려줄 파일 이름(확장자 없이). 생략하면 원래 이름에 "(작성본)"을 붙인다'}},
            'required': ['file_id', 'edits']}}},
    {'type': 'function', 'function': {
        'name': 'inspect_document',
        'description': '''첨부한 문서(또는 고친 문서)를 더 자세히 본다. 개요가 길어 잘렸을 때 이어서 보거나, 표 하나의 칸 내용을 전부 보거나,
특정 쪽의 모양을 그림으로 확인할 때 쓴다. table 을 주면 그 표의 모든 칸을, from_paragraph 를 주면 그 문단부터의 개요를,
pages(쪽 번호 목록, 1 부터)를 주면 그 쪽들의 그림을 돌려준다.''',
        'parameters': {'type': 'object', 'properties': {
            'file_id': {'type': 'string'}, 'table': {'type': 'integer'}, 'from_paragraph': {'type': 'integer'},
            'pages': {'type': 'array', 'items': {'type': 'integer'}}}, 'required': ['file_id']}}},
    {'type': 'function', 'function': {
        'name': 'create_document',
        'description': '''문서를 새로 만들어 사용자에게 파일로 준다(기본은 워드 DOCX, format 을 "hwpx" 로 주면 한글 문서). 찾은 내용을 문서·보고서로
정리해 달라고 할 때, 그리고 양식이 PDF 로만 있어 원본을 고칠 수 없을 때(그 양식의 모양을 따라 새로 만든다) 쓴다. HWP·HWPX·DOCX 양식을
채울 때는 이 도구가 아니라 edit_document 를 쓴다. 사용자가 "한글 파일", "hwp" 로 달라고 하면 format 을 "hwpx" 로 준다(한글 문서에는 글과 표의
구조만 담기고 굵게·음영·열 너비는 빠진다).

내용은 blocks(차례대로 놓이는 블록 목록)로 준다:
- {"type": "heading", "text": "…", "level": 1~3}
- {"type": "paragraph", "text": "…", "align": "left|center|right", "bold": false}
- {"type": "bullets" | "numbered", "items": ["…"]}
- {"type": "table", "rows": [[칸, …], …], "header_rows": 0, "widths": [열 너비 비율…]}
    칸은 글이거나 {"text": "…", "colspan": 2, "rowspan": 1, "bold": true, "align": "center", "shade": true}.
    합쳐진 칸은 왼쪽 위 칸 하나만 적고 colspan/rowspan 으로 범위를 준다(가려지는 칸은 적지 않는다).
- {"type": "page_break"}
글 안의 **굵게** 는 굵은 글씨가 된다.

PDF 양식을 따라 만들 때: 양식의 제목, 항목 순서, 표의 행·열과 합쳐진 칸, 항목 이름을 그대로 옮긴다. 항목 이름 칸은 shade 로
구분한다. 채울 내용은 사용자가 준 정보와 도구로 찾은 자료만 쓰고, 모르는 칸은 비워 두거나 "(작성 필요)"로 둔다.
간단한 정리 문서는 blocks 대신 markdown(마크다운 글)으로 줘도 된다.''',
        'parameters': {'type': 'object', 'properties': {
            'filename': {'type': 'string', 'description': '파일 이름(확장자 없이). 예: "AI 반도체 과제 현황"'},
            'title': {'type': 'string', 'description': '문서 맨 위 가운데에 놓일 제목(없으면 생략)'},
            'format': {'type': 'string', 'enum': ['docx', 'hwpx'], 'description': '파일 형식. 기본 docx, 한글 문서는 hwpx'},
            'blocks': {'type': 'array', 'items': {'type': 'object', 'properties': {
                'type': {'type': 'string', 'enum': ['heading', 'paragraph', 'bullets', 'numbered', 'table', 'page_break']},
                'text': {'type': 'string'}, 'level': {'type': 'integer'}, 'align': {'type': 'string'}, 'bold': {'type': 'boolean'},
                'items': {'type': 'array', 'items': {'type': 'string'}},
                'rows': {'type': 'array', 'items': {'type': 'array', 'items': _CELL}},
                'header_rows': {'type': 'integer'}, 'widths': {'type': 'array', 'items': {'type': 'number'}}}, 'required': ['type']}},
            'markdown': {'type': 'string', 'description': 'blocks 대신 쓸 수 있는 마크다운 글'}},
            'required': ['filename']}}},
    {'type': 'function', 'function': {
        'name': 'create_spreadsheet',
        'description': '''엑셀 파일(XLSX)을 만들어 사용자에게 파일로 준다. 손으로 짠 작은 표(대략 30행까지: 집계·비교표·요약 목록)를 엑셀로
달라고 할 때 쓴다. 검색 결과의 공고·과제 목록을 엑셀로 줄 때는 이 도구가 아니라 export_notices 를 쓴다(행을 서버가 자료 서버에서
직접 채우므로 빠지거나 잘리지 않는다). 시트마다 columns(열 이름)와 rows(행들, 각 행은 columns 와 같은 순서의 값 목록)를 준다. 숫자는 따옴표 없이 숫자로 주면
엑셀에서 계산할 수 있다. 주소(url)는 링크가 된다. 도구로 찾은 자료를 빠짐없이 옮기고 지어낸 값을 넣지 않는다.''',
        'parameters': {'type': 'object', 'properties': {
            'filename': {'type': 'string', 'description': '파일 이름(확장자 없이)'},
            'sheets': {'type': 'array', 'items': {'type': 'object', 'properties': {
                'name': {'type': 'string'}, 'columns': {'type': 'array', 'items': {'type': 'string'}},
                'rows': {'type': 'array', 'items': {'type': 'array', 'items': {'anyOf': [{'type': 'string'}, {'type': 'number'}, {'type': 'null'}]}}}},
                'required': ['columns', 'rows']}}},
            'required': ['filename', 'sheets']}}},
]

# ── 내보내기(export_notices) ───────────────────────────────────────────────
# 실측: 강원 AI·SW 공고 223건을 엑셀로 달라고 하자 모델이 create_spreadsheet 의 인자로 152행을 직접 쓰다가 출력 상한(16,000 토큰)에
# 걸려 인자가 잘렸고({} 로 도착), 파일 없이 "엑셀에 담았다"고 답했다. 그래서 행은 서버가 자료 서버에서 직접 가져와 채우고,
# 모델은 무엇을 내보낼지와 공고별 짧은 판단만 준다.
EXPORT_NAME = 'export_notices'
EXPORT_TOOLS = ('search_history', 'search_notices', 'search_projects')
REQUIREMENTS = 'get_history_requirements'
MAX_EXPORT_ROWS = 2000           # 한 파일에 담는 행의 상한
EXPORT_SECONDS = 300.0           # 자료를 모으는 시간의 상한
EXPORT_CONCURRENCY = 3           # 자료 서버에 함께 보내는 요청 수
REQUIREMENTS_BATCH = 30          # get_history_requirements 한 번에 묻는 공고 수(서버의 상한)
ELIGIBILITY_CHARS = 300          # '신청 주체' 칸에 싣는 발췌의 길이
JUDGEMENT_CHARS = 200            # '내 조건' 칸 한 줄의 길이
BIZINFO_URL = 'https://www.bizinfo.go.kr/sii/siia/selectSIIA200Detail.do?pblancId={}'
NOTICE_COLUMNS = ['공고명', '지역', '소관/수행기관', '접수 시작', '접수 마감', '상태', '신청 주체(공고문 발췌)', '내 조건', '출처 URL', '공고 번호']
NOTICE_WIDTHS = [48, 10, 30, 12, 12, 10, 60, 30, 40, 24]
NOTICE_EXTRAS = {'지원분야': 'category', '등록일': 'posted_at', '지원 내용': 'support', '접수 기간(발췌)': 'period', '사업개요': 'overview', '관련도': 'relevance'}
PROJECT_COLUMNS = ['과제명', '기준년도', '부처', '사업명', '수행기관', '연구책임자', '총 연구기간', '정부연구비(원)', '내 조건', '출처 URL', '과제 번호']
PROJECT_WIDTHS = [48, 10, 20, 30, 24, 12, 24, 16, 30, 40, 14]
PROJECT_EXTRAS = {'키워드': 'keywords', '요약': 'summary', '총연구비': 'total_funds', '연차 기간': 'year_period'}
_ARGUMENT_LABELS = {'query_text': '검색어', 'query': '검색어', 'and_text': '함께 들어갈 말', 'about': '찾는 내용', 'category': '지원분야', 'region': '지역',
                    'agency': '기관', 'status': '상태', 'posted_from': '등록일부터', 'posted_to': '등록일까지', 'deadline_from': '마감일부터',
                    'deadline_to': '마감일까지', 'match': '대조 범위', 'sort': '정렬', 'relevance': '관련도', 'search_in': '검색 범위',
                    'year_from': '기준년도부터', 'year_to': '기준년도까지', 'ministry': '부처', 'organization': '수행기관', 'program': '사업명', 'manager': '연구책임자'}
_TOOL_LABELS = {'search_history': '공고 이력 검색(마감 포함)', 'search_notices': '진행 중 공고 검색', 'search_projects': '국가R&D 과제 검색(NTIS)'}
EXPORT_SPEC = {'type': 'function', 'function': {
    'name': EXPORT_NAME,
    'description': '''검색 결과나 공고 번호 목록을 엑셀 파일(XLSX)로 내보낸다. 행의 값(공고명·지역·기관·접수 기간·상태·출처 주소·공고 번호와
공고문의 신청 자격 발췌)은 서버가 자료 서버에서 직접 모두 가져와 채우므로 표의 값을 인자로 옮겨 적지 않는다. 검색 결과에서 나온 공고·과제
목록을 엑셀로 줄 때는(대략 20건이 넘으면 반드시) create_spreadsheet 대신 이 도구를 쓴다.

무엇을 내보낼지는 둘 중 하나(또는 둘 다)로 준다:
- tool + arguments: 검색 도구(search_history | search_notices | search_projects)와 그 인자. review_all 에 준 것과 같은 모양이고 limit·offset 은
  넣지 않는다. 모든 쪽을 끝까지 넘겨 걸린 자료를 전부 담는다(최대 2000건).
- notice_ids: 담을 공고 번호 목록("PBLN_000000000127876", 숫자만 적어도 된다). tool 과 함께 주면 그 검색 결과 가운데 이 공고들만 담는다.

judgements: 사용자의 조건에 비춘 판단을 공고 번호(과제는 과제 번호)별로 한 줄씩 준다. "내 조건" 열에 들어간다. "가능 / 불가 / 확인 필요 — 짧은 이유"
꼴로 짧게 쓰고, 판단하지 않은 공고는 넣지 않는다(빈칸으로 남는다). 예) {"PBLN_000000000127876": "가능 — 강원 소재 중소기업", "127800": "확인 필요 — 공장 등록 여부"}
기본 열: 공고명, 지역, 소관/수행기관, 접수 시작, 접수 마감, 상태(접수 중·마감), 신청 주체(공고문 발췌), 내 조건, 출처 URL, 공고 번호
(과제: 과제명, 기준년도, 부처, 사업명, 수행기관, 연구책임자, 총 연구기간, 정부연구비, 내 조건, 출처 URL, 과제 번호). 두 번째 시트 "조건"에
검색 조건과 만든 시각이 적힌다. columns 로 열을 더 넣을 수 있다.

돌려주는 것: file_id, rows(담은 건수), total(검색에 걸린 전체), with_excerpt(공고문 발췌가 있는 건수), missing(가져오지 못한 공고 번호),
complete(빠짐없이 담았는지). 답에는 rows 를 그대로 밝히고, complete 가 거짓이거나 missing 이 있으면 그 사실도 밝힌다.''',
    'parameters': {'type': 'object', 'properties': {
        'filename': {'type': 'string', 'description': '파일 이름(확장자 없이). 예: "강원 AI·SW 지원사업 공고 2025-2026"'},
        'tool': {'type': 'string', 'enum': list(EXPORT_TOOLS), 'description': '내보낼 검색 도구'},
        'arguments': {'type': 'object', 'description': '그 검색 도구에 줄 인자(limit·offset 제외)'},
        'notice_ids': {'type': 'array', 'items': {'type': 'string'}, 'description': '담을 공고 번호 목록'},
        'judgements': {'type': 'object', 'additionalProperties': {'type': 'string'},
                       'description': '공고 번호(과제 번호) → "가능 / 불가 / 확인 필요 — 짧은 이유"'},
        'columns': {'type': 'array', 'items': {'type': 'string', 'enum': [*NOTICE_EXTRAS, *PROJECT_EXTRAS]}, 'description': '더 넣을 열'}},
        'required': ['filename']}}}
NAMES = tuple(spec['function']['name'] for spec in SPECS) + (EXPORT_NAME,)
EXPORTED_NOTE = ('엑셀 파일이 사용자 화면에 카드로 표시되었습니다. 답에는 담은 건수(rows)를 그대로 밝히고, complete 가 거짓이거나 missing 이 있으면 '
                 '빠진 것이 있다는 사실과 그 건수도 밝히세요. rows·complete·missing 같은 항목 이름이나 파일을 만든 방식은 답에 쓰지 말고, 사용자에게는 '
                 '"엑셀에 N건을 담았습니다"처럼 결과만 말합니다. 같은 표를 create_spreadsheet 로 다시 만들지 말고, 내려받기 주소를 지어내지 마세요.')
CREATED_NOTE ='파일이 사용자 화면에 카드로 표시되었습니다(미리보기·내려받기 가능). 답에서는 무엇을 담았는지 짧게 설명하고, 내려받기 주소를 지어내지 마세요.'


def notice_id(value: Any) -> str | None:
    """공고 번호를 PBLN_000000000127876 꼴로. 숫자만 적거나 0 을 줄여 적은 것도 받는다. 공고 번호가 아니면 None."""
    iris = re.fullmatch(r'IRIS[_-]?(\d{4,10})', str(value or '').strip().upper())
    if iris:
        return 'IRIS_' + iris.group(1)
    found = re.fullmatch(r'(?:PBLN[_-]?)?0*(\d{1,15})', str(value or '').strip().upper())
    return f'PBLN_{int(found.group(1)):015d}' if found and int(found.group(1)) else None


def _loads(value: Any) -> Any:
    """모델이 목록·객체를 JSON 글로 감싸 보내는 일이 있다: 풀어서 받는다(풀지 못하면 그대로)."""
    if isinstance(value, str) and value.strip()[:1] in ('[', '{'):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _clean(value: Any, limit: int = 4000) -> str:
    return ' '.join(str(value or '').split())[:limit]


_PRIVATE = re.compile('[\ue000-\uf8ff]')        # 글머리 기호 글꼴의 사용자 정의 글자(엑셀에서 네모로 보인다)
_PAGE_MARK = re.compile(r'#+\s*페이지\s*\d+|(?<!\S)-\s*\d{1,3}\s*-(?!\S)')     # 공고문을 글로 바꿀 때 들어간 쪽 표시("## 페이지 2", "- 2 -")


def _excerpt(parts: Any, limit: int) -> str:
    """발췌 대목들을 한 칸에 이어 싣는다(쪽 표시는 빼고, 길면 줄이고 … 를 붙인다)."""
    pieces = [_clean(_PRIVATE.sub(' ', _PAGE_MARK.sub(' ', str(part or '')))) for part in (parts if isinstance(parts, list) else [parts])]
    pieces = [piece for piece in pieces if piece]
    text = ' … '.join(dict.fromkeys(pieces))
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def _status(item: dict[str, Any], today: date) -> str:
    """만든 날 기준의 접수 상태. 날짜로 가리고, 마감일이 없으면 자료 서버가 준 상태를 쓴다."""
    def day(key: str) -> date | None:
        try:
            return date.fromisoformat(str(item.get(key) or '')[:10])
        except ValueError:
            return None
    start, end = day('application_start'), day('application_end')
    if end and end < today:
        return '마감'
    if start and start > today:
        return '접수 예정'
    if end:
        return '접수 중'
    raw = _clean(item.get('status'))
    return {'진행중': '접수 중', '진행 중': '접수 중'}.get(raw, raw)


def _organizations(item: dict[str, Any]) -> str:
    """소관/수행기관. 기업마당(search_notices)은 agency 가 소관·implementing_agency 가 수행기관이고, 이력은 ministry 가 소관·agency 가 수행기관이다."""
    if 'implementing_agency' in item:
        names = [item.get('agency'), item.get('implementing_agency')]
    else:
        names = [item.get('ministry'), item.get('agency')]
    names = [_clean(name, 200) for name in names if _clean(name)]
    return ' / '.join(dict.fromkeys(names))


def _overview_target(overview: Any) -> str:
    """사업개요에서 지원 대상(☞ 로 시작하는 첫 대목)."""
    text = str(overview or '')
    if '☞' not in text:
        return ''
    return _clean(text.split('☞')[1])


def _change(entry: dict[str, Any]) -> dict[str, Any]:
    """화면의 '바뀐 내용'에 싣는 한 줄(긴 글은 줄인다)."""
    kept = {key: entry[key] for key in ('op', 'ok', 'table', 'row', 'col', 'label', 'inside', 'paragraph', 'after', 'name', 'find', 'replaced', 'added', 'error') if key in entry}
    for key in ('old', 'new', 'replace'):
        if key in entry:
            kept[key] = str(entry[key])[:240]
    return kept


class LocalTools:
    """한 사용자의 한 요청에 묶인 도구 모음."""

    def __init__(self, store: FileStore, user: str, previews: Previews | None = None, sources: Sources | None = None, extra: Any = None,
                 hub: Any = None):
        self.store, self.user = store, user
        self.hub = hub                                   # 자료 서버 묶음(내보내기가 직접 자료를 가져온다). 없으면 내보내기를 내놓지 않는다
        self.previews = previews or Previews(store)
        self.sources = sources or Sources()
        # 이 요청에서만 더 주는 도구 묶음(에이전트 대화의 맡긴 일 도구, 메일 도구 등). 하나 또는 목록이고, 저마다 specs() 와 call() 이 있다.
        # call() 은 제 도구가 아니면 None 을 돌려준다(그러면 다음 묶음에 묻는다)
        self.extras = [entry for entry in (extra if isinstance(extra, (list, tuple)) else [extra]) if entry is not None]

    @property
    def extra(self) -> Any:
        """예전 이름(묶음이 하나뿐일 때 그것)."""
        return self.extras[0] if self.extras else None

    def specs(self) -> list[dict[str, Any]]:
        export = [EXPORT_SPEC] if self.hub is not None and sweep.available(self.hub, EXPORT_TOOLS) else []
        return SPECS + export + [spec for entry in self.extras for spec in entry.specs()]

    def observe(self, name: str, arguments: dict[str, Any], text: str, is_error: bool) -> tuple[str, dict[str, Any]]:
        """자료 서버의 결과에서 출처를 등록한다. (번호를 넣은 결과 글, 화면용 요약)
        데일리 보고를 쓰는 중이면(prefetch) 발췌를 받은 공고들의 칸 쓰기를 바로 시작한다(rows.Prefetch)."""
        prefetch = getattr(self, 'prefetch', None)
        if prefetch is not None and name == REQUIREMENTS and not is_error:
            prefetch.seen(text)
        return self.sources.observe(name, arguments, text, is_error)

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult | None:
        """우리 도구가 아니면 None(그러면 MCP 쪽에서 찾는다)."""
        if name not in NAMES:
            for entry in self.extras:
                result = await entry.call(name, arguments)
                if result is not None:
                    return result
            return None
        arguments = dict(arguments)
        if name == EXPORT_NAME:
            return await self._export(arguments)
        if name == 'create_spreadsheet' and not arguments.get('sheets'):
            # 실측: 152행을 인자로 쓰다 출력 상한에 걸려 인자가 잘린 채 {} 로 도착했다
            return ToolResult('sheets 가 비어 있습니다. 행이 많아 인자가 중간에 잘렸을 수 있습니다. 검색 결과의 공고·과제 목록이면 행을 옮겨 적지 말고 '
                              f'{EXPORT_NAME} 로 내보내세요(검색 조건이나 공고 번호만 주면 서버가 행을 채웁니다).', is_error=True)
        for key in ('blocks', 'edits', 'sheets', 'pages'):   # 모델이 목록을 JSON 글로 감싸 보내는 일이 있다: 풀어서 받는다
            if isinstance(arguments.get(key), str):
                try:
                    arguments[key] = json.loads(arguments[key])
                except ValueError:
                    return ToolResult(f'{key} 는 JSON 글이 아니라 목록(배열) 그대로 보내야 합니다. 고쳐서 다시 호출하세요.', is_error=True)
        try:
            if name == 'edit_document':
                return await self._edit(arguments)
            if name == 'inspect_document':
                return await self._inspect(arguments)
            if name == 'create_document':
                blocks = arguments.get('blocks')
                if not blocks and isinstance(arguments.get('markdown'), str) and arguments['markdown'].strip():
                    blocks = docs.markdown_blocks(arguments['markdown'])
                if arguments.get('format') == 'hwpx' and hwp.available():
                    data, kind = await asyncio.to_thread(hwp.build, blocks, str(arguments.get('title') or '')), 'hwpx'
                else:
                    data, kind = docs.build_docx(blocks, str(arguments.get('title') or '')), 'docx'
            else:
                data, kind = docs.build_xlsx(arguments.get('sheets')), 'xlsx'
        except (docs.DocumentError, editing.EditError) as exc:
            return ToolResult(f'{exc}. 고쳐서 다시 호출하세요.', is_error=True)
        except FileError as exc:
            return ToolResult(str(exc), is_error=True)
        meta = self.store.save(self.user, docs.safe_filename(arguments.get('filename'), kind), data, kind, origin='generated')
        note = {'created': meta['name'], 'file_id': meta['id'], 'size_bytes': meta['size'], 'note': CREATED_NOTE}
        return ToolResult(json.dumps(note, ensure_ascii=False), files=[meta], summary={'created': meta['name']})

    def _document(self, arguments: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
        found = self.store.get(self.user, str(arguments.get('file_id') or ''))
        if found is None:
            raise editing.EditError('그 file_id 의 문서가 없습니다. 첨부 설명이나 앞선 도구 결과에 적힌 file_id 를 그대로 쓰세요')
        return found

    async def _edit(self, arguments: dict[str, Any]) -> ToolResult:
        meta, data = self._document(arguments)
        if meta['kind'] not in editing.EDITABLE:
            raise editing.EditError(f'{meta["kind"].upper()} 파일은 원본을 고칠 수 없습니다. PDF 양식이면 create_document 로 같은 모양의 문서를 새로 만드세요')
        result, report = await asyncio.to_thread(editing.apply, data, meta['kind'], arguments.get('edits'))
        failed = [entry for entry in report if not entry.get('ok')]
        stem = arguments.get('filename') or (meta['name'].rsplit('.', 1)[0] + ('' if meta.get('origin') == 'edited' else ' (작성본)'))
        saved = self.store.save(self.user, docs.safe_filename(stem, meta['kind']), result, meta['kind'], origin='edited',
                                parent=meta.get('root') or meta['id'], root=meta.get('root') or meta['id'], previous=meta['id'],
                                changes=[_change(entry) for entry in report[:MAX_CHANGES_KEPT]], applied=len(report) - len(failed), failed=len(failed))
        note: dict[str, Any] = {'saved': saved['name'], 'file_id': saved['id'], 'applied': len(report) - len(failed), 'failed': failed[:40]}
        overflow = [entry for entry in report if entry.get('overflow')]
        if overflow:
            note['overflow'] = [{key: entry.get(key) for key in ('table', 'row', 'col', 'new', 'overflow')} for entry in overflow[:20]]
        changes = [_change(entry) for entry in report[:MAX_CHANGES_KEPT]]
        images: list[tuple[str, str]] = []
        try:                                             # 고친 쪽을 그림으로 돌려줘 모델이 직접 확인하게 한다
            pdf = await self.previews.pdf(self.user, saved, result)
            pages = await asyncio.to_thread(pdf_pages, pdf)
            texts = [str(entry.get('new') or entry.get('replace') or '') for entry in report if entry.get('ok')]
            # 바뀐 내용마다 몇 쪽에 있는지 적어 둔다(미리보기에서 눌러 바로 찾아가게)
            where = await asyncio.to_thread(locate, pdf, [str(change.get('new') or change.get('replace') or '').split('\n')[0] if change.get('ok') else '' for change in changes])
            for change, page in zip(changes, where):
                if page:
                    change['page'] = page
            saved = self.store.update(self.user, saved['id'], pages=pages, changes=changes) or saved
            shown = await asyncio.to_thread(pages_with, pdf, texts, EDIT_PAGES_SHOWN)
            for page in shown:
                images.append(('image/jpeg', base64.b64encode(await asyncio.to_thread(render_page, pdf, page, 1200)).decode()))
            note['pages_shown'] = shown
            note['total_pages'] = pages
        except FileError as exc:
            note['preview'] = f'쪽 그림을 만들지 못했습니다({exc}). 내용은 저장되었습니다.'
        # 칸마다 실제로 들어간 자리(표·칸 이름표·쪽). 모델이 의도가 아니라 이 기록으로 "어디에 무엇을 채웠는지" 말하게 한다
        note['filled'] = [{key: change[key] for key in ('table', 'row', 'col', 'label', 'inside', 'page', 'new') if key in change}
                          for change in changes if change.get('ok') and change.get('op') == 'set_cell'][:80]
        note['note'] = ('고친 문서가 사용자 화면에 카드로 표시되었습니다. 함께 온 쪽 그림으로 값이 제자리에 들어갔는지, 칸을 넘치지 않는지 확인하세요. '
                        'filled 는 칸마다 실제로 쓴 자리(label = 그 칸의 이름표, inside = 다른 표의 칸 안에 든 표, page = 쪽)입니다. '
                        '고칠 곳이 남았으면 위 file_id 로 edit_document 를 다시 부르고, 끝났으면 filled 와 쪽 그림에서 확인한 것만으로 '
                        '무엇을 어디에 채웠고 무엇을 비워 두었는지 답하세요. 쓰지 않은 칸을 채웠다고 하지 마세요.')
        return ToolResult(json.dumps(note, ensure_ascii=False), images=images, files=[saved],
                          summary={'saved': saved['name'], 'applied': len(report) - len(failed), 'failed': len(failed)})

    async def _inspect(self, arguments: dict[str, Any]) -> ToolResult:
        meta, data = self._document(arguments)
        images: list[tuple[str, str]] = []
        parts: list[str] = []
        pages = arguments.get('pages')
        if isinstance(pages, list) and pages:
            pdf = await self.previews.pdf(self.user, meta, data)
            total = await asyncio.to_thread(pdf_pages, pdf)
            wanted = [page for page in dict.fromkeys(pages) if isinstance(page, int) and not isinstance(page, bool) and 1 <= page <= total][:4]
            if not wanted:
                raise editing.EditError(f'pages 는 1~{total} 사이의 쪽 번호 목록이어야 합니다')
            for page in wanted:
                images.append(('image/jpeg', base64.b64encode(await asyncio.to_thread(render_page, pdf, page, 1200)).decode()))
            parts.append(f'{meta["name"]} 의 {", ".join(map(str, wanted))}쪽 그림을 첨부했습니다(전체 {total}쪽).')
        if meta['kind'] in editing.EDITABLE and (not parts or 'table' in arguments or 'from_paragraph' in arguments):
            outline = await asyncio.to_thread(editing.outline, data, meta['kind'])
            table = arguments.get('table') if isinstance(arguments.get('table'), int) else None
            start = arguments.get('from_paragraph') if isinstance(arguments.get('from_paragraph'), int) else 0
            parts.append(editing.outline_text(outline, table=table, start=max(0, start)))
        elif not parts:
            parsed = await self.previews.parsed(self.user, meta, data)
            parts.append(f'{meta["name"]} (전체 {parsed["pages"]}쪽)에서 추출한 글:\n{parsed["text"]}')
        return ToolResult('\n\n'.join(parts), images=images, summary={'inspected': meta['name'], 'pages': len(images)})

    # ── 내보내기 ─────────────────────────────────────────────────────────
    async def _gather(self, jobs: list[Any], deadline: float) -> list[Any]:
        """자료 서버 요청들을 몇 개씩 함께 보낸다. 시간 상한을 넘기면 남은 것은 보내지 않는다(None)."""
        gate = asyncio.Semaphore(EXPORT_CONCURRENCY)

        async def one(job: Any) -> Any:
            async with gate:
                if time.monotonic() > deadline:
                    return None
                return await job()
        return await asyncio.gather(*(one(job) for job in jobs))

    async def _requirements(self, ids: list[str], deadline: float) -> tuple[dict[str, dict[str, Any]], set[str]]:
        """공고문 발췌를 30건씩 받는다. (공고 번호 → 발췌 결과, 받지 못한 공고 번호). 이력에 없는 공고는 결과에 error 가 들어 있다."""
        found: dict[str, dict[str, Any]] = {}
        if not ids or not sweep.available(self.hub, (REQUIREMENTS,)):
            return found, set(ids)
        batches = [ids[start:start + REQUIREMENTS_BATCH] for start in range(0, len(ids), REQUIREMENTS_BATCH)]

        def job(batch: list[str]) -> Any:
            async def run() -> None:
                for _ in range(2):                       # 한 번 실패하면 한 번 더 묻는다
                    result = await self.hub.call(REQUIREMENTS, {'notice_ids': batch, 'each': 800})
                    if result.is_error:
                        continue
                    try:
                        data = json.loads(result.text)
                    except ValueError:
                        continue
                    for entry in data.get('results') or [] if isinstance(data, dict) else []:
                        if isinstance(entry, dict) and notice_id(entry.get('notice_id')):
                            found[notice_id(entry.get('notice_id'))] = entry
                    return
            return run
        await self._gather([job(batch) for batch in batches], deadline)
        return found, {key for key in ids if key not in found}

    async def _notice_pages(self, ids: list[str], deadline: float) -> dict[str, dict[str, Any]]:
        """이력에 없는 공고를 기업마당(get_notice)에서 한 건씩 찾는다(막 올라온 진행 중 공고)."""
        if not ids or not sweep.available(self.hub, ('get_notice',)):
            return {}
        found: dict[str, dict[str, Any]] = {}

        def job(key: str) -> Any:
            async def run() -> None:
                result = await self.hub.call('get_notice', {'notice_id': key})
                if not result.is_error:
                    try:
                        data = json.loads(result.text)
                    except ValueError:
                        return
                    if isinstance(data, dict) and data.get('title'):
                        found[key] = data
            return run
        await self._gather([job(key) for key in ids], deadline)
        return found

    async def _export(self, arguments: dict[str, Any]) -> ToolResult:
        if self.hub is None or not sweep.available(self.hub, EXPORT_TOOLS):
            return ToolResult('자료 서버에 붙어 있지 않아 내보낼 수 없습니다.', is_error=True)
        tool, search = arguments.get('tool') or None, _loads(arguments.get('arguments'))
        raw_ids = _loads(arguments.get('notice_ids'))
        if isinstance(raw_ids, str):
            raw_ids = re.split(r'[\s,]+', raw_ids)
        raw_ids = [entry for entry in raw_ids if str(entry).strip()] if isinstance(raw_ids, list) else []
        judgements = _loads(arguments.get('judgements'))
        if isinstance(judgements, list):                 # [{"notice_id": …, "text": …}] 꼴로 보내도 받는다
            judgements = {str(entry.get('notice_id') or entry.get('project_number') or entry.get('id') or ''):
                          entry.get('text') or entry.get('judgement') or entry.get('value') for entry in judgements if isinstance(entry, dict)}
        judgements = judgements if isinstance(judgements, dict) else {}
        extras = _loads(arguments.get('columns'))
        extras = [str(entry) for entry in extras] if isinstance(extras, list) else []
        if tool is not None and (tool not in EXPORT_TOOLS or not isinstance(search, dict)):
            return ToolResult(f'tool 은 {", ".join(EXPORT_TOOLS)} 중 하나, arguments 는 그 도구의 인자(객체)여야 합니다.', is_error=True)
        if tool is None and not raw_ids:
            return ToolResult('무엇을 내보낼지 없습니다. tool + arguments(검색 조건) 또는 notice_ids(공고 번호 목록)를 주세요.', is_error=True)
        if tool is not None and tool not in getattr(self.hub, 'tools', getattr(self.hub, 'results', {})):
            return ToolResult(f'{tool} 도구가 지금 쓸 수 없습니다(자료 서버가 꺼져 있습니다).', is_error=True)
        projects = tool == 'search_projects'
        wanted: list[str] = []
        bad_ids: list[str] = []
        if raw_ids:
            if projects:
                wanted = list(dict.fromkeys(_clean(entry, 40) for entry in raw_ids))
            else:
                for entry in raw_ids:
                    key = notice_id(entry)
                    if key:
                        wanted.append(key)
                    else:
                        bad_ids.append(_clean(entry, 40))
                wanted = list(dict.fromkeys(wanted))
                if not wanted and tool is None:
                    return ToolResult(f'공고 번호를 읽지 못했습니다: {", ".join(bad_ids[:10])}. "PBLN_000000000127876" 이나 숫자로 주세요.', is_error=True)
        if len(wanted) > MAX_EXPORT_ROWS:
            return ToolResult(f'공고 번호는 {MAX_EXPORT_ROWS}건까지 줄 수 있습니다.', is_error=True)
        now = datetime.now(ZoneInfo('Asia/Seoul'))
        today = getattr(self, 'today', None) or now.date()
        deadline = time.monotonic() + EXPORT_SECONDS
        total: int | None = None
        first: dict[str, Any] = {}
        stopped, failed_pages = '', []
        rows: list[dict[str, Any]] = []                  # 검색 결과(또는 공고 번호) 순서의 자료
        if tool is not None:
            search = {key: value for key, value in search.items() if key not in ('limit', 'offset') and value not in (None, '', 0)}
            collected = await sweep.collect(self.hub, tool, search, MAX_EXPORT_ROWS, deadline, EXPORT_CONCURRENCY)
            if 'error' in collected:
                return ToolResult(collected['error'], is_error=True)
            total, first, stopped, failed_pages = collected['total'], collected['first'], collected['stopped'], collected['failed']
            seen: set[Any] = set()
            for item in collected['items']:
                key = (str(item.get('project_number') or ''), item.get('year')) if projects else notice_id(item.get('notice_id'))
                if key and key not in seen:
                    seen.add(key)
                    rows.append(item)
            if wanted:                                   # 검색 결과 가운데 고른 것만(검색에 없는 번호는 아래에서 따로 찾는다)
                keep = set(wanted)
                rows = [item for item in rows if (str(item.get('project_number') or '') if projects else notice_id(item.get('notice_id'))) in keep]
        missing: list[str] = []
        excerpts: dict[str, dict[str, Any]] = {}
        unread: set[str] = set()
        if not projects:
            present = [notice_id(item.get('notice_id')) for item in rows]
            shown = set(present)
            asked = [key for key in wanted if key not in shown]            # 검색 결과에 없어 따로 찾을 공고
            excerpts, unread = await self._requirements([key for key in [*present, *asked] if key], deadline)
            gone = [key for key in asked if key not in excerpts or excerpts[key].get('error')]
            fallback = await self._notice_pages(gone, deadline)
            by_id = {notice_id(item.get('notice_id')): item for item in rows}
            for key in asked:
                entry = excerpts.get(key)
                if entry and not entry.get('error'):
                    by_id[key] = {key_: value for key_, value in entry.items() if key_ not in ('eligibility', 'support', 'period')}
                elif key in fallback:
                    by_id[key] = {**fallback[key], 'notice_id': key}
                else:
                    missing.append(key)
            order = wanted if wanted else [notice_id(item.get('notice_id')) for item in rows]
            rows = [by_id[key] for key in order if key in by_id]
        elif wanted:
            found = {str(item.get('project_number') or '') for item in rows}
            missing = [key for key in wanted if key not in found]
        # 표 만들기
        judged: dict[str, str] = {}
        for key, text in judgements.items():
            normal = _clean(key, 40) if projects else notice_id(key)
            if normal and _clean(text):
                judged[normal] = _clean(text, JUDGEMENT_CHARS)
        used_judgements: set[str] = set()
        profile_missing, profile_company = interests.profile_state(self)
        fixed_judgements = 0
        chosen = [name for name in dict.fromkeys(extras) if name in (PROJECT_EXTRAS if projects else NOTICE_EXTRAS)]
        ignored = [name for name in dict.fromkeys(extras) if name not in chosen]
        table: list[list[Any]] = []
        with_excerpt = with_overview = 0
        statuses: Counter = Counter()
        for item in rows:
            if projects:
                key = _clean(item.get('project_number'), 40)
                judgement = judged.get(key, '')
                funds = item.get('government_funds')
                line = [_clean(item.get('title'), 500), item.get('year') if isinstance(item.get('year'), int) else _clean(item.get('year')),
                        _clean(item.get('ministry'), 200), _clean(item.get('program'), 300), _clean(item.get('organization'), 200),
                        _clean(item.get('manager'), 100), _clean(item.get('total_period'), 60),
                        funds if isinstance(funds, (int, float)) and not isinstance(funds, bool) else _clean(item.get('government_funds_text')),
                        judgement, _clean(item.get('url') or item.get('project_url'), 500), key]
                for name in chosen:
                    value = item.get(PROJECT_EXTRAS[name])
                    line.append(value if isinstance(value, (int, float)) and not isinstance(value, bool) else _clean(value, 2000))
            else:
                key = notice_id(item.get('notice_id')) or ''
                extra = excerpts.get(key) if key in excerpts and not excerpts[key].get('error') else {}
                merged = {**{name: value for name, value in extra.items() if value not in (None, '', [])}, **{name: value for name, value in item.items() if value not in (None, '', [])}}
                eligibility = _excerpt(extra.get('eligibility'), ELIGIBILITY_CHARS)
                if eligibility:
                    with_excerpt += 1
                else:
                    target = _overview_target(merged.get('overview'))
                    if target:
                        with_overview += 1
                        eligibility = '[사업개요] ' + _excerpt(target, ELIGIBILITY_CHARS - 7)
                    elif extra.get('note'):
                        eligibility = '(' + _clean(extra['note'], 120).split('.')[0].rstrip('.') + ')'
                status = _status(merged, today)
                statuses[status or '모름'] += 1
                judgement = judged.get(key, '')
                if judgement and profile_missing is not None:     # 답의 표와 같은 장치: 모르는 사실로 "가능"이라 하지 않는다
                    mini = f'| 신청 자격 | 내 조건 |\n|---|---|\n| {eligibility.replace("|", "/")} | {judgement.replace("|", "/")} |'
                    fixed, changed = verdicts.fix_judgements(mini, profile_missing, profile_company)
                    if changed:
                        judgement = fixed.split('\n')[2].strip().strip('|').split('|')[-1].strip()
                        fixed_judgements += 1
                line = [_clean(merged.get('title'), 500), _clean(merged.get('region'), 100), _organizations(item) or _organizations(extra),
                        _clean(merged.get('application_start'), 20), _clean(merged.get('application_end'), 20), status, eligibility, judgement,
                        _clean(merged.get('url'), 500) or (BIZINFO_URL.format(key) if key else ''), key]
                for name in chosen:
                    field_name = NOTICE_EXTRAS[name]
                    if field_name in ('support', 'period'):
                        line.append(_excerpt(extra.get(field_name), 1000))
                    elif field_name == 'overview':
                        line.append(_clean(merged.get('overview') or merged.get('snippet'), 2000))
                    else:
                        line.append(_clean(merged.get(field_name), 200))
            if judgement:
                used_judgements.add(key)
            table.append(line)
        if not table:
            why = f'가져오지 못한 번호: {", ".join(missing[:50])}' if missing else '검색에 걸린 자료가 0건입니다'
            return ToolResult(json.dumps({'created': None, 'rows': 0, 'total': total if total is not None else 0, 'missing': missing[:200],
                                          'note': f'담을 자료가 없어 파일을 만들지 않았습니다({why}). 엑셀을 만들었다고 답하지 마세요.'}, ensure_ascii=False),
                              summary={'rows': 0})
        columns = (PROJECT_COLUMNS if projects else NOTICE_COLUMNS) + chosen
        widths = (PROJECT_WIDTHS if projects else NOTICE_WIDTHS) + [40] * len(chosen)
        text_columns = [columns.index('과제 번호'), columns.index('기준년도')] if projects else [columns.index('공고 번호'), columns.index('접수 시작'), columns.index('접수 마감')]
        unmatched = [key for key in judged if key not in used_judgements]
        incomplete = bool(stopped or failed_pages or missing or bad_ids) or (total is not None and not wanted and len(rows) < total)
        # 두 번째 시트: 무엇을 어떻게 내보냈는지
        scope = first.get('scope') if isinstance(first.get('scope'), dict) else {}
        info: list[list[Any]] = [['만든 시각', now.strftime('%Y-%m-%d %H:%M') + ' (한국 시각)']]
        if scope.get('data_as_of'):
            info.append(['자료 기준 시각', _clean(scope['data_as_of']).replace('T', ' ')[:16]])
        if tool is not None:
            info.append(['검색', f'{_TOOL_LABELS.get(tool, tool)} ({tool})'])
            for key, value in search.items():
                info.append([f'{_ARGUMENT_LABELS.get(key, key)} ({key})', _clean(json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value, 1000)])
            info.append(['검색에 걸린 전체', total if total is not None else len(rows)])
        if wanted:
            info.append(['지정한 번호', f'{len(wanted)}건'])
        info.append(['표에 담은 건수', len(table)])
        if not projects:
            info.append(['신청 주체 발췌', f'공고문 발췌 {with_excerpt}건, 사업개요에서 옮김 {with_overview}건(공고문의 신청 자격 대목을 글자 그대로 {ELIGIBILITY_CHARS}자까지)'])
            info.append(['상태', f'{today.isoformat()} 기준 접수 마감일로 가림'])
        if judged:
            info.append(['내 조건', f'대화에서 사용자의 조건에 비추어 본 판단 {len(used_judgements)}건(공고문 전문으로 다시 확인할 것)'])
        if missing:
            info.append(['가져오지 못한 번호', ', '.join(missing[:200])])
        if stopped == 'cap':
            info.append(['담지 못한 자료', f'상한 {MAX_EXPORT_ROWS}건을 넘어 검색 순서로 앞의 {MAX_EXPORT_ROWS}건만 담음'])
        elif stopped == 'time' or failed_pages:
            info.append(['담지 못한 자료', '자료 서버가 늦거나 오류를 내 일부 쪽을 받지 못함'])
        sheets = [{'name': '과제' if projects else '공고', 'columns': columns, 'rows': table, 'text_columns': text_columns, 'widths': widths},
                  {'name': '조건', 'columns': ['항목', '값'], 'rows': info, 'text_columns': [1], 'widths': [22, 90]}]
        try:
            data = await asyncio.to_thread(docs.build_xlsx, sheets)
        except docs.DocumentError as exc:
            return ToolResult(f'엑셀을 만들지 못했습니다: {exc}', is_error=True)
        meta = self.store.save(self.user, docs.safe_filename(arguments.get('filename'), 'xlsx', '내보내기'), data, 'xlsx', origin='generated')
        note: dict[str, Any] = {'created': meta['name'], 'file_id': meta['id'], 'rows': len(table)}
        if total is not None:
            note['total'] = total
        if not projects:
            note['with_excerpt'] = with_excerpt
            if with_overview:
                note['with_overview_only'] = with_overview
            note['by_status'] = dict(statuses)
        if judged:
            note['judged'] = len(used_judgements)
        if unmatched:
            note['judgements_unmatched'] = unmatched[:50]
        if missing:
            note['missing'] = missing[:200]
        if bad_ids:
            note['unreadable_ids'] = bad_ids[:50]
        if ignored:
            note['columns_ignored'] = ignored
        if unread and not projects:
            note['excerpt_failed'] = len(unread)          # 발췌를 묻지 못한 공고 수(자료 서버 오류·시간 상한)
        note['complete'] = not incomplete
        if fixed_judgements:
            note['judgements_fixed'] = fixed_judgements
        if stopped == 'cap':
            note['caution'] = f'검색에 걸린 {total}건이 상한 {MAX_EXPORT_ROWS}건을 넘어 앞의 {MAX_EXPORT_ROWS}건만 담았습니다. 조건을 좁혀 나눠 내보내세요.'
        elif stopped == 'time' or failed_pages:
            note['caution'] = f'자료 서버가 늦거나 오류를 내 {total}건 가운데 {len(table)}건만 담았습니다.'
        note['note'] = EXPORTED_NOTE
        summary = {'created': meta['name'], 'rows': len(table)}
        if total is not None:
            summary['total'] = total
        return ToolResult(json.dumps(note, ensure_ascii=False), files=[meta], summary=summary)
