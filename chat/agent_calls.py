"""에이전트가 부르는 도구 호출을 다듬고 거른다: 공고 번호 꼴 맞추기, 발췌 크기, 고른 접수 상태, 웹·반복·죽은 링크 막기, 결과 길이."""
from __future__ import annotations

from datetime import date
import json
import re
from typing import Any
from urllib.parse import urlsplit

from . import sweep

ONE_BY_ONE = {'get_history_notice': 'get_history_requirements'}      # 한 건씩 여는 도구 → 여러 건을 한 번에 받는 도구
MAX_WEB_SEARCHES = 16            # 한 질문에서 웹 검색(search_web)을 하는 횟수의 상한(여러 기관을 한꺼번에 물어도 모자라지 않게)
SIMILAR_WEB_SEARCHES = 3         # 같은 내용을 낱말·날짜만 바꿔 찾는 웹 검색은 이만큼까지
BARREN_LIMIT = 3                 # 같은 조건에서 검색어만 바꾼 검색이 새 자료 없이 끝난 횟수가 이만큼이면 더 실행하지 않는다
SEARCH_SHARE = 0.65              # 질문 하나에 넘기는 도구 결과 가운데 검색 결과가 쓸 수 있는 몫(나머지는 공고문·첨부를 읽는 데 남긴다)
REQUIREMENTS = 'get_history_requirements'
REQUIREMENT_EACH = 2000          # 그 도구가 공고 하나에서 발췌하는 기본 크기. 모델이 줄여 부르면 이만큼으로 되돌린다(자리가 있는 한)
REQUIREMENT_BATCH = 30           # 그 도구가 한 번에 발췌하는 공고 수
REQUIREMENT_OVERHEAD = 1000      # 발췌 말고 공고마다 붙는 것(이름·기간·사업개요 600자 등)의 대략적인 크기
FILE_TOOLS = ('create_document', 'create_spreadsheet', 'edit_document')      # 파일을 만드는 도구(이름이 export_ 로 시작하는 내보내기 도구도)
EXPORT_TOOL = 'export_notices'   # 검색 조건만 받아 서버에서 엑셀을 만드는 도구(행을 인자로 직접 쓰지 않는다)
LINK_TOOLS = ('open_link', 'view_link')
DEAD_LINK = 2                    # 같은 주소를 이만큼 열지 못하면 이번 질문에서는 더 열지 않는다(인자만 바꿔 다시 열어도 같다)
HISTORY_TOOLS = {'search_history', 'count_history', 'get_history_notice', 'get_history_requirements', 'read_history_document', 'view_history_document'}
WEB_TOOLS = {'open_link', 'view_link', 'search_web'}
COLLECTED_SITES = ('bizinfo.go.kr', 'ntis.go.kr')
IMAGE_CHARS = 2000               # 그림 한 장을 글자 수로 치면(문맥 크기를 어림할 때)

_RAW_CALL = re.compile(r'<tool_call>\s*\{?\s*"?name"?\s*[:=]\s*"?([A-Za-z_][\w]*)|"name"\s*:\s*"([A-Za-z_][\w]*)"\s*,\s*"arguments"')
_CLOSED = re.compile(r'마감\s*(?:된|한|됐|되었|포함)|지난\s*(?:해|공고|것)|작년|전년|지난해|종료된|끝난\s*공고|과거|이력')
_YEAR = re.compile(r'(?<!\d)(20\d\d)\s*년')
_NOTICE_WORDS = re.compile(r'공고|모집|지원\s*사업|사업')
_STATUS_TOOLS = ('search_notices', 'search_history', 'count_history')
_STATUS_ASKED = re.compile(r'접수|진행\s*중|신청\s*(?:가능|할\s*수)|마감|예정|지난|작년|이전|과거|\d{1,4}\s*년'
                           # 건수·추이·이력을 묻는 질문(고른 상태는 적용하지 않는다고 알린다. 코드 검토 12-09: "최근 3년간 … 건수 추이"에 진행중을 넣었다)
                           r'|이력|예전|그동안|올해|금년|연도별|월별|분기별|추이|건수|몇\s*건|통계|집계|분포'
                           # 특정 공고를 가리키는 질문(주소·공고 번호를 주거나 "이 공고", "두 번째 것"): 마감된 공고라도 그 공고를 다룬다
                           r'|https?://|PBLN_|pblancId|(?:이|그|해당|위|첨부한?|올린|보낸|말한)\s*(?:공고|사업|과제)|그\s*중|(?:첫|두|세|네|다섯)\s*번째|「|『')
_WORD_FIELDS = ('query', 'query_text', 'and_text', 'words')
# 같은 것을 다르게 찾아보는 인자들. 이것만 다른 검색은 한 묶음(같은 지역·기간·분야에서 찾는 것)으로 본다
_VARIANT_FIELDS = _WORD_FIELDS + ('about', 'match', 'search_in', 'relevance', 'sort', 'limit', 'offset')
_UNREACHABLE = re.compile(r'시간이\s*초과|timed?\s*out|timeout|연결할\s*수\s*없|연결이\s*끊|connect', re.I)
_SHORT_NOTICE = re.compile(r'(?:PBLN_?)?0*(\d{4,15})', re.I)


def size(messages: list[dict[str, Any]]) -> int:
    """대화의 대략적인 글자 수(문맥 크기를 어림하는 데 쓴다). 그림은 장마다 IMAGE_CHARS 로 친다."""
    total = 0
    for message in messages:
        content = message.get('content')
        if isinstance(content, str):
            total += len(content)
        elif isinstance(content, list):
            total += sum(len(str(part.get('text') or '')) if part.get('type') == 'text' else IMAGE_CHARS for part in content if isinstance(part, dict))
        for call in message.get('tool_calls') or []:
            total += len(str((call.get('function') or {}).get('arguments') or '')) + 20
    return total


def bare(name: str) -> str:
    """도구 이름에서 서버 머리말('서버__')을 뗀 것."""
    return name.rsplit('__', 1)[-1]


def makes_file(name: str) -> bool:
    """파일을 만드는 도구인가(문서·엑셀 만들기, 원본 고치기, 서버에서 내보내기)."""
    short = bare(name)
    return short in FILE_TOOLS or short.startswith('export_')


def raw_call(content: str) -> str:
    """도구 호출이 해석되지 못하고 글로 남았으면(길이 상한에서 잘린 호출) 그 도구 이름, 아니면 빈 글."""
    found = _RAW_CALL.search(content or '')
    return (found.group(1) or found.group(2)) if found else ''


def cut_note(cut: list[str], names: set[str]) -> str:
    """출력 길이 상한에서 인자가 잘린 호출에 돌려주는 글."""
    note = (f'이 호출({", ".join(dict.fromkeys(cut))})은 출력 길이 상한(한 번에 쓸 수 있는 글의 양)에 걸려 인자가 중간에 잘렸습니다. '
            '실행하지 않았습니다. 수십 건이 넘는 목록이나 긴 글을 도구 인자에 직접 써 넣지 마세요.')
    if EXPORT_TOOL in names:
        note += f' 공고 목록을 엑셀로 줄 때는 {EXPORT_TOOL} 에 검색 조건만 넘기면 서버가 전체 목록으로 파일을 만듭니다.'
    return note + ' 그 밖의 문서는 행 수·내용을 줄이거나 여러 번에 나눠 부르세요.'


def json_value(text: str, key: str) -> Any:
    """JSON 결과 글의 맨 위 값 하나(읽지 못하면 None)."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    return data.get(key) if isinstance(data, dict) else None


def coverage(summary: dict[str, Any]) -> tuple[int, int]:
    """검색 결과의 (전체 건수, 이번에 가져온 건수)."""
    total = summary.get('total')
    return (total if isinstance(total, int) else 0), len(summary.get('items') or []) + int(summary.get('more') or 0)


def last_question(messages: list[dict[str, Any]]) -> str:
    """이번 차례 사용자의 질문 글(그림이 붙은 질문이면 글 부분만)."""
    for message in reversed(messages):
        if message.get('role') == 'user':
            content = message.get('content')
            if isinstance(content, list):
                return ' '.join(str(part.get('text') or '') for part in content if isinstance(part, dict))
            return str(content or '')
    return ''


def wants_closed(question: str, this_year: int | None = None) -> bool:
    """질문이 마감된 공고까지 묻는가: "마감된", "지난해", "이력", 올해보다 앞선 연도 등. 과제(NTIS)만 묻는 질문은 빼고 공고·사업을 물을 때만."""
    if not _NOTICE_WORDS.search(question or ''):
        return False
    this_year = this_year or date.today().year
    return bool(_CLOSED.search(question)) or any(int(year) < this_year for year in _YEAR.findall(question))


def status_arguments(tool: str, status: list[str], today: date) -> dict[str, str]:
    """고른 접수 상태를 검색 인자로: 접수 예정만 → start_from=내일, 접수 시작한 것만(예정 빼기) → start_to=오늘, 공고 이력에서 마감 빼기 →
    status=진행중, 마감만 → status=마감. 예정·마감처럼 한 범위로 쓸 수 없는 것은 비운다(답을 낸 뒤 off_rows 가 따진다)."""
    kinds = set(status)
    history = tool != 'search_notices'
    if not kinds or kinds == {'open', 'soon', 'closed'} or kinds == {'soon', 'closed'}:
        return {}
    if kinds == {'closed'}:
        return {'status': '마감'} if history else {}
    extra: dict[str, str] = {}
    if kinds == {'soon'}:
        extra['start_from'] = date.fromordinal(today.toordinal() + 1).isoformat()
    elif 'soon' not in kinds:
        extra['start_to'] = today.isoformat()
    if history and 'closed' not in kinds:
        extra['status'] = '진행중'
    return extra


def with_status(name: str, arguments: dict[str, Any], status: list[str] | None, question: str, today: date) -> dict[str, Any]:
    """사용자가 고른 접수 상태를 공고 검색 인자에 넣는다(전체 확인 review_all 이 다시 부르는 검색 인자도). 질문이 상태·때를 따로 말했으면 두고,
    아니면 모델이 다른 값을 적었어도 고른 상태가 우선이다. 실측(15라운드): "접수 예정"만 골랐는데 이미 접수 중인 공고를 싣고, 돌려보내도 표시만 빼고 그대로 냈다.
    모델이 결과를 보고 가리게 두지 않고 검색에서 거른다."""
    if not status or _STATUS_ASKED.search(question or ''):
        return arguments
    if bare(name) == sweep.NAME and isinstance(arguments.get('arguments'), dict) and arguments.get('tool') in _STATUS_TOOLS:
        return {**arguments, 'arguments': with_status(str(arguments['tool']), arguments['arguments'], status, question, today)}
    if bare(name) not in _STATUS_TOOLS or bare(name) == 'count_history':      # 건수는 고른 상태와 상관없이 센다(conditions.note 와 같게)
        return arguments
    extra = status_arguments(bare(name), status, today)
    return {**arguments, **extra} if extra else arguments


def query_words(arguments: dict[str, Any]) -> set[str]:
    """웹 검색어의 뜻 낱말(숫자·날짜·따옴표·site:·filetype: 같은 것은 뺀다): 같은 것을 낱말만 바꿔 찾는지 가리는 데 쓴다."""
    query = re.sub(r'\b(?:site|filetype|inurl|intitle):\S+', ' ', str(arguments.get('query') or ''), flags=re.I)
    return {word.lower() for word in re.findall(r'[가-힣A-Za-z]{2,}', query)}


def similar(words: set[str], earlier: set[str]) -> bool:
    """두 검색어가 같은 것을 찾는가: 짧은 쪽 낱말의 70% 이상이 겹친다."""
    if not words or not earlier:
        return False
    return len(words & earlier) / min(len(words), len(earlier)) >= 0.7


def tool_text(messages: list[dict[str, Any]]) -> str:
    return ' '.join(str(message.get('content') or '') for message in messages if message.get('role') == 'tool')


def family(name: str, arguments: dict[str, Any]) -> tuple[str, str]:
    """검색어와 찾는 방식을 뺀 나머지 조건(도구·지역·기간·분야 등)."""
    return name, json.dumps({key: value for key, value in arguments.items() if key not in _VARIANT_FIELDS and value not in ('', None)},
                            ensure_ascii=False, sort_keys=True)


def words(arguments: dict[str, Any]) -> set[str]:
    """검색에 쓴 낱말들(`|` 로 이은 것은 하나하나)."""
    return {' '.join(part.split()).casefold() for key in _WORD_FIELDS if isinstance(arguments.get(key), str)
            for part in arguments[key].split('|') if part.strip()}


def reworded(barren: dict, name: str, arguments: dict[str, Any]) -> bool:
    """이 검색이, 새 자료 없이 끝나기를 거듭한 검색의 낱말만 바꾼 것인가. 낱말이 하나도 겹치지 않으면 다른 주제이니 막지 않는다."""
    count, used = barren.get(family(name, arguments), (0, set()))
    return name in sweep.SEARCH_TOOLS and count >= BARREN_LIMIT and bool(words(arguments) & used)


def brought(result: Any, local: Any) -> bool:
    """검색이 이번 질문에서 처음 보는 자료를 가져왔는가. 알 수 없으면 가져온 것으로 본다(막는 쪽으로 틀리지 않게)."""
    new = getattr(getattr(local, 'sources', None), 'last_new', None)
    if new is not None:
        return new > 0
    total = (result.summary or {}).get('total')
    if not isinstance(total, int):
        try:
            total = json.loads(result.text).get('total')
        except (ValueError, AttributeError):
            total = None
    return total != 0


def link(name: str, arguments: dict[str, Any]) -> str:
    """링크를 여는 호출이면 그 주소, 아니면 빈 글."""
    url = arguments.get('url') if bare(name) in LINK_TOOLS else None
    return url.strip() if isinstance(url, str) else ''


def dead_keys(name: str, arguments: dict[str, Any], error: str) -> list[str]:
    """열지 못한 링크 호출을 셀 열쇠: 그 주소, 그리고 응답이 없었으면(시간 초과·연결 실패) 그 사이트 전체."""
    url = link(name, arguments)
    if not url:
        return []
    host = (urlsplit(url).hostname or '').lower()
    return [url] + ([f'site:{host}'] if host and _UNREACHABLE.search(error or '') else [])


def gone(dead: dict[str, tuple[str, int]], name: str, arguments: dict[str, Any]) -> tuple[str, tuple[str, int]] | None:
    """이번 질문에서 거듭 열지 못한 주소·사이트를 다시 열려는 호출이면 (가리킬 말, (이유, 횟수))."""
    url = link(name, arguments)
    if not url:
        return None
    host = (urlsplit(url).hostname or '').lower()
    for key, label in ((url, '이 주소'), (f'site:{host}', f'{host} 사이트')):
        if dead.get(key, ('', 0))[1] >= DEAD_LINK:
            return label, dead[key]
    return None


def notice_id(value: Any) -> Any:
    """사용자가 줄여 쓴 공고 번호(111253, PBLN_111253)를 자료의 꼴(PBLN_000000000111253)로 바꾼다. 그 꼴이 아니면 그대로."""
    if not isinstance(value, str):
        return value
    found = _SHORT_NOTICE.fullmatch(value.strip())
    return f'PBLN_{int(found.group(1)):015d}' if found else value


def notice_ids(arguments: dict[str, Any]) -> dict[str, Any]:
    """공고 번호 인자(notice_id·notice_ids)를 자료의 꼴로 맞춘다.

    실측: "111253, 112660 … 7개 공고 정리해줘"에 모델이 숫자만 넣어 불러 모두 "이력에 없는 공고"가 나왔고, 꼴을 바꿔 가며
    get_notice·get_history_notice 를 서른 번 넘게 부른 뒤에야 맞는 꼴을 찾았다."""
    fixed = dict(arguments)
    if 'notice_id' in fixed:
        fixed['notice_id'] = notice_id(fixed['notice_id'])
    ids = fixed.get('notice_ids')
    if isinstance(ids, list):
        fixed['notice_ids'] = [notice_id(value) for value in ids]
    elif isinstance(ids, str):
        fixed['notice_ids'] = [notice_id(value) for value in re.split(r'[\s,]+', ids.strip()) if value]
    return fixed


def requirement_arguments(arguments: dict[str, Any], room: int) -> dict[str, Any]:
    """공고문 발췌(get_history_requirements)의 크기를 기본값 아래로 줄여 부른 것을 되돌린다.

    실측: 강원 2025년 마감 AI 공고 39건을 정리하며 두 번째 묶음을 each=1200 으로 불러, IP나래 공고의 관할 시·군(발췌의 둘째
    대목)이 잘려 표에서 빠졌다. 자격 대목은 앞에서부터 채워지므로 크기를 줄이면 소재지·선행 선정 같은 뒤쪽 조건이 먼저 사라진다.
    room(이번 결과에 쓸 수 있는 글자 수)이 모자라면 들어갈 만큼까지만 키운다. 더 크게 부른 것은 그대로 둔다.
    """
    each = arguments.get('each')
    if each is None:
        return arguments
    try:
        each = int(each)
    except (TypeError, ValueError):
        return {key: value for key, value in arguments.items() if key != 'each'}
    if each >= REQUIREMENT_EACH:
        return arguments
    ids = arguments.get('notice_ids')
    count = len(re.split(r'[\s,]+', ids.strip())) if isinstance(ids, str) else len(ids) if isinstance(ids, list) else 1
    count = max(1, min(count, REQUIREMENT_BATCH))
    fits = room // count - REQUIREMENT_OVERHEAD
    widened = max(each, min(REQUIREMENT_EACH, fits))
    if widened >= REQUIREMENT_EACH:
        return {key: value for key, value in arguments.items() if key != 'each'}      # 기본값으로 부른다
    return {**arguments, 'each': max(300, widened)}


def same_call(name: str, arguments: dict[str, Any]) -> tuple[str, str]:
    """같은 조회인지 가리는 열쇠. 검색어는 `|` 로 이은 말의 차례나 되풀이가 달라도 같은 것으로 본다
    (실측: 모델이 '양자 알고리즘|양자 알고리즘|…'처럼 같은 말을 거듭 넣거나 차례만 바꿔 같은 검색을 다시 불렀다)."""
    plain = dict(arguments)
    if bare(name) == 'open_link':
        plain.pop('limit', None)       # 같은 주소를 limit 만 바꿔 다시 여는 것은 같은 조회다(더 읽을 것은 offset 으로 잇는다)
    for key in _WORD_FIELDS:
        if isinstance(plain.get(key), str) and '|' in plain[key]:
            plain[key] = '|'.join(sorted({' '.join(part.split()).casefold() for part in plain[key].split('|') if part.strip()}))
    return name, json.dumps(plain, ensure_ascii=False, sort_keys=True)


def clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f'\n… (결과가 길어 {limit}자에서 잘랐습니다. 전체 {len(text)}자. 범위를 좁히거나 offset 으로 이어서 보세요.)'
