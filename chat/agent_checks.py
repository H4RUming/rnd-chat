"""에이전트의 답을 내보내기 전에 살피고 바로잡는 검사들.

파일 생성 주장과 사실 대조, 내부 표기·HTML 줄바꿈·빈 표 줄·여는 말 제거, 접수 상태·출처 표시·깨진 메일 주소 점검,
영문 혼입 검출, 첫 문장 건수·이유 어긋남 검사, 표 점검 결과 교체.
"""
from __future__ import annotations

from datetime import date
import re
from typing import Any
from urllib.parse import urlsplit

from . import agent_calls, conditions, sources as sourcing, tables

_FILE_WORD = re.compile(r'엑셀|워드|스프레드\s*시트|xlsx|docx|hwpx|(?<![A-Za-z])hwp(?![A-Za-z])|한글\s*(?:파일|문서)|파일|문서(?=[로에를는은이가도]|\s|$)', re.I)
_MADE_WORD = re.compile(r'담았|담아\s*(?:두었|드렸|놓았|드립니다)|만들었|만들어\s*(?:두었|드렸|놓았|졌|드립니다)|생성(?:했|하였|되었|됐)|저장(?:했|하였|되었|됐)|'
                        r'첨부(?:했|하였|되었|됐)|작성(?:했|하였|되었|됐)|내보냈|옮겼|넣었|고쳤|수정(?:했|하였|되었|됐)|준비(?:했|하였|되었|됐)|'
                        r'정리(?:해\s*(?:두었|드렸|놓았|드립니다)|하였|했)|뽑았|추출(?:했|하였)|올렸|드렸|카드로\s*(?:표시|띄|보여|나)|파일\s*카드|카드에서\s*(?:내려|열|미리)')
_NOT_DONE = re.compile(r'못\s*했|못했|못\s*하|못하|못\s*만|못\s*담|않았|않습니다|않고|없었|없습니다|실패|만들지|저장하지|담지|생성하지|아닙니다|어렵|끊겼|잘렸')
_DENY_WORD = re.compile(r'만들|생성|저장|담|작성|첨부|내보내|옮기|넣')
_ASKING = re.compile(r'\?|까요|원하시면|필요하시면|드릴게요|드리겠습니다|하겠습니다|할게요|주시면|주세요')
_EARLIER = re.compile(r'앞서|이전|아까|앞선|지난번|먼저\s*만든|전에\s*만든|올려\s*주신|첨부하신|보내\s*주신')


def _sentences(text: str) -> list[tuple[int, str]]:
    """표가 아닌 줄의 문장들: (줄 번호, 문장)."""
    found = []
    for number, line in enumerate((text or '').split('\n')):
        if tables.ROW.match(line):
            continue
        for sentence in re.split(r'(?<=[.!。])\s+', line):
            if sentence.strip():
                found.append((number, sentence))
    return found


def _claims_file(sentence: str) -> bool:
    """이번 답에서 파일을 만들었다(담았다·첨부했다)고 말하는 문장인가."""
    return bool(_FILE_WORD.search(sentence) and _MADE_WORD.search(sentence)) and not _NOT_DONE.search(sentence) \
        and not _ASKING.search(sentence) and not _EARLIER.search(sentence)


def _denies_file(sentence: str) -> bool:
    """파일을 만들지 못했다고 말하는 문장인가."""
    return bool(_FILE_WORD.search(sentence) and _NOT_DONE.search(sentence) and _DENY_WORD.search(sentence)) and not _EARLIER.search(sentence)


def _miscounted(sentence: str, exported: list[int]) -> bool:
    """파일에 담았다는 문장의 건수가 내보내기 도구가 실제로 담은 건수(rows)와 하나도 맞지 않는가."""
    counts = stated_counts(sentence)
    return bool(exported and counts and _claims_file(sentence) and not counts & set(exported))


def file_gap(answer: str, made: list[dict[str, Any]], failures: list[tuple[str, str, str]], exported: list[int] | None = None) -> str | None:
    """답이 파일에 관해 이번 차례에 일어난 일과 다른 말을 하는가. 'claim' = 만들지 않은 파일을 만들었다고 함,
    'deny' = 만든 파일을 못 만들었다고 함(만들다 실패한 것이 함께 있으면 어느 파일 이야기인지 가릴 수 없어 보지 않는다),
    'count' = 엑셀에 담았다는 건수가 내보내기 도구의 rows 와 다름."""
    sentences = [sentence for _, sentence in _sentences(strip_markers(answer))]
    if not made and any(_claims_file(sentence) for sentence in sentences):
        return 'claim'
    if made and not failures and any(_denies_file(sentence) for sentence in sentences) and not any(_claims_file(sentence) for sentence in sentences):
        return 'deny'                                    # 만들었다는 문장도 있으면 "요약 시트는 만들지 않았습니다"처럼 다른 것을 두고 한 말이다
    if made and any(_miscounted(sentence, exported or []) for sentence in sentences):
        return 'count'
    return None


def failure_text(failures: list[tuple[str, str, str]]) -> str:
    """파일을 못 만든 사정을 사용자에게 보일 말로(도구 이름 없이)."""
    if not failures:
        return ''
    name, kind, detail = failures[-1]
    if kind == 'cut':
        return '파일에 넣을 내용이 한 번에 쓸 수 있는 길이를 넘어 만드는 요청이 중간에 끊겼습니다'
    if kind == 'empty':
        return '담을 자료가 없어 파일을 만들지 않았습니다'
    detail = ' '.join(str(detail).split())[:120]
    return '파일을 만드는 중 오류가 났습니다' + (f'({detail})' if detail else '')


def file_note(gap: str, made: list[dict[str, Any]], failures: list[tuple[str, str, str]], names: set[str], exported: list[int] | None = None) -> str:
    """파일에 관해 사실과 다른 답을 돌려보낼 때 붙이는 글."""
    if gap == 'count':
        rows = ', '.join(f'{count:,}건' for count in exported or [])
        return (f'[답을 내기 전 확인] 엑셀 파일에 실제로 담긴 것은 {rows}입니다(내보내기 도구의 rows). 그런데 방금 답은 파일에 담은 건수를 다르게 적었습니다. '
                '파일의 건수는 rows 그대로 적어 답을 다시 쓰세요(검색에 걸린 전체 건수와 다르면 둘을 나눠 밝힙니다). 표와 나머지 내용은 그대로 두고 '
                '답 전체를 다시 씁니다(바꾸는 것은 파일의 건수를 적은 문장뿐입니다).')
    if gap == 'deny':
        listed = ', '.join(str(meta.get('name') or '') for meta in made)
        return (f'[답을 내기 전 확인] 이번 차례에 파일({listed})이 실제로 만들어져 사용자 화면에 카드로 표시되었습니다. 그런데 방금 답은 '
                '파일을 만들지 못했다고 말합니다. 만든 파일과 거기에 담은 내용을 사실대로 적어 답을 다시 쓰세요.')
    what = []
    for name, kind, detail in failures[-3:]:
        detail = ' '.join(str(detail or '').split())[:150]
        what.append(f'{name} 호출은 출력 길이 상한에 걸려 인자가 잘려 실행되지 않았습니다' if kind == 'cut' else
                    f'{name} 호출은 파일을 만들지 않았습니다({detail})' if kind == 'empty' else f'{name} 호출은 오류로 끝났습니다({detail})')
    happened = '; '.join(what) if what else '파일을 만드는 도구를 부르지 않았습니다'
    note = (f'[답을 내기 전 확인] 이번 차례에는 파일이 하나도 만들어지지 않았습니다({happened}). 그런데 방금 답은 파일(엑셀·문서)을 만들었다·담았다·'
            '첨부했다고 말합니다. 사실과 다른 답은 내지 않습니다. ')
    if agent_calls.EXPORT_TOOL in names:
        note += f'공고 목록을 엑셀로 줄 때는 {agent_calls.EXPORT_TOOL} 에 검색 조건만 넘기면 됩니다. '
    if names:
        note += '지금 도구로 파일을 만들 수 있으면 만들고, 아니면 파일을 만들었다는 말 없이 실제로 일어난 일(파일을 만들지 못했고 왜 그런지)을 그대로 적어 답을 다시 쓰세요.'
    else:
        note += '도구는 더 부를 수 없습니다. 파일을 만들었다는 말 없이 실제로 일어난 일(파일을 만들지 못했고 왜 그런지)을 그대로 적어 답을 다시 쓰세요.'
    return note


def fix_file_claims(answer: str, made: list[dict[str, Any]], failures: list[tuple[str, str, str]], exported: list[int] | None = None) -> str:
    """돌려보낸 뒤에도 파일에 관해 사실과 다른 문장이 남았으면 그 문장을 지우고 사실을 적는다(마지막 안전장치)."""
    gap = file_gap(answer, made, failures, exported)
    if not gap:
        return answer
    wrong = {'claim': _claims_file, 'deny': _denies_file, 'count': lambda sentence: _miscounted(sentence, exported or [])}[gap]
    lines = (answer or '').split('\n')
    for number in sorted({number for number, sentence in _sentences(answer) if wrong(sentence)}):
        if tables.ROW.match(lines[number]):
            continue
        kept = [sentence for sentence in re.split(r'(?<=[.!。])\s+', lines[number]) if sentence.strip() and not wrong(sentence)]
        lines[number] = ' '.join(kept)
    text = re.sub(r'\n{3,}', '\n\n', '\n'.join(lines)).strip()
    if gap == 'claim':
        reason = failure_text(failures)
        fact = '요청하신 파일은 만들지 못했습니다' + (f'. {reason}.' if reason else '.')
        return (fact + '\n\n' + text).strip()
    listed = ', '.join(f'「{meta.get("name")}」' for meta in made if meta.get('name'))
    if gap == 'count':
        return (text + '\n\n' + f'{listed} 파일에 담은 것은 ' + ', '.join(f'{count:,}건' for count in exported or []) + '입니다.').strip()
    return (text + '\n\n' + f'{listed} 파일을 만들었습니다.').strip()


# 대화 기록에서 모델에 알려 주던 내부 표기(앞선 답에서 만든 파일, 띄운 질문 카드, 돌려보낸 사정 등). 답에 옮겨 쓰면 지운다.
_INTERNAL = re.compile(r'[ \t]*\[\s*(?:이 답에서 만든 파일|첨부했던 문서|첨부한 문서|띄운 질문 카드|답을 내기 전 확인|표 점검|질문 카드에 대한 답|이번 차례는|시스템 기록|대화 기록)[^\]\n]*\][ \t]*'
                       r'|[ \t]*\(\s*(?:시스템 기록|대화 기록)\s*:[^)\n]*\)[ \t]*')
_FILE_ID = re.compile(r'\s*[(\[]?\s*file_id\s*[:=]\s*[\w.-]+\s*[)\]]?')
_BREAK = re.compile(r'\s*<br\s*/?>\s*', re.I)
_BULLET_START = re.compile(r'^[•·\-*①-⑳❶-❿0-9]')


def no_html_breaks(text: str) -> str:
    """표 칸의 줄바꿈으로 쓴 <br> 을 지운다. 화면은 HTML 을 그리지 않아 "<br>"이 글자 그대로 보였다(실측 12-09, 비교표).
    표의 줄에서는 항목 사이를 띄우거나 " · "로 잇고, 표 밖에서는 줄을 바꾼다."""
    if '<' not in (text or ''):
        return text

    def row(line: str) -> str:
        parts = _BREAK.split(line)
        out = parts[0]
        for part in parts[1:]:
            out += (' ' if _BULLET_START.match(part) or out.rstrip().endswith('|') or part.startswith('|') else ' · ') + part
        return out
    return '\n'.join(row(line) if tables.ROW.match(line) else _BREAK.sub('\n', line) for line in text.split('\n'))


def strip_markers(text: str) -> str:
    """답에서 내부 표기를 지운다: 대화 기록용 꺾쇠 표기와 file_id(사용자에게는 뜻이 없는 내부 번호)."""
    if not text or ('[' not in text and 'file_id' not in text and '기록' not in text):
        return text
    cleaned = _FILE_ID.sub('', _INTERNAL.sub('', text))
    cleaned = re.sub(r'[ \t]+\n', '\n', cleaned)
    return re.sub(r'\n{3,}', '\n\n', cleaned).strip()


def lists_items(answer: str) -> bool:
    """여러 건을 골라 싣는 답인가(표가 있고 줄이 셋을 넘는다). 한 건을 묻거나 설명을 구하는 질문의 답은 건드리지 않는다."""
    return len(re.findall(r'^\s*\|.*\|\s*$', answer or '', re.M)) >= 5


_RULE = re.compile(r'^\s*\|[\s:|-]+\|\s*$')
_HOST = re.compile(r'(?<![\w.@-])((?:[a-z0-9-]+\.)+(?:ac|go|or|co|re|ne)\.kr|(?:[a-z0-9-]+\.)+(?:com|org|net|kr))(?![\w-])', re.I)
OPEN = re.compile(r'접수\s*중')
_DAY = re.compile(r'(20\d{2})\s*[-./년]?\s*(\d{1,2})\s*[-./월]?\s*(\d{1,2})')
_STATUS_SAID = {'open': '이미 접수 중인', 'soon': '접수 시작 전(접수 예정)인', 'closed': '마감된'}
_ENDED_ROW = re.compile(r'\(\s*(?:접수\s*|모집\s*)?(?:종료|마감)(?:됨)?\s*\)|(?:접수|모집)\s*(?:종료|마감)(?:됨|되었)|마감됨|이미\s*마감|접수가\s*끝난')
_ENDED_CELL = re.compile(r'\|\s*(?:접수\s*|모집\s*)?(?:마감|종료)(?:됨)?\s*(?:\[\d{1,3}\]\s*)*(?=\|)|지난\s*접수|\d+\s*일\s*전\s*마감')
_PERIOD_HEAD = re.compile(r'접수|신청\s*(?:기간|마감)|모집\s*기간|마감')
_PERIOD_DAY = re.compile(r'(?:(20\d\d)\s*[.\-/년]\s*)?(\d{1,2})\s*[.\-/월]\s*(\d{1,2})(?!\d)')
_ENDED_HEADING = re.compile(r'접수(?:가|는)?\s*(?:이미\s*)?(?:끝난|종료된|마감된)|(?:마감|종료)된\s*(?:공고|건)|지난\s*공고|이미\s*마감')
_SAID_OPEN = re.compile(r'(?:지금\s*)?접수\s*중')


def _closed_items(sources: Any, today: date) -> set[int]:
    """출처 가운데 접수 마감일이 오늘보다 앞선(또는 마감일 없이 상태가 마감인) 공고의 번호."""
    return _status_items(sources, today)[0]


def _status_items(sources: Any, today: date) -> tuple[set[int], set[int]]:
    """(마감된 공고의 번호, 접수 예정인 공고의 번호). 접수 예정은 접수 시작일과 마감일이 함께 적혀 있고("시작 ~ 마감") 시작일이 오늘 뒤인 것
    (날짜가 하나뿐이면 시작일인지 마감일인지 몰라 따지지 않는다)."""
    closed, soon = set(), set()
    for item in getattr(sources, 'items', None) or []:
        if not isinstance(item, dict) or 'n' not in item:
            continue
        facts = {label: text for label, text in item.get('facts') or [] if isinstance(label, str)}
        days = [date(int(y), int(m), int(d)) for y, m, d in _DAY.findall(str(facts.get('접수') or '')) if 1 <= int(m) <= 12 and 1 <= int(d) <= 31]
        if days:
            if max(days) < today:
                closed.add(item['n'])
            elif len(days) >= 2 and days[0] > today:
                soon.add(item['n'])
        elif '마감' in str(facts.get('상태') or ''):
            closed.add(item['n'])
    return closed, soon


def _status_kinds(sources: Any, today: date) -> dict[int, str]:
    """출처 번호 → 접수 상태(open · soon · closed). 접수 시작일과 마감일이 함께 적혀 있어야 접수 중으로 친다(하나뿐이면 모른다)."""
    closed, soon = _status_items(sources, today)
    kinds = {number: 'closed' for number in closed} | {number: 'soon' for number in soon}
    for item in getattr(sources, 'items', None) or []:
        if isinstance(item, dict) and 'n' in item and item['n'] not in kinds:
            facts = {label: text for label, text in item.get('facts') or [] if isinstance(label, str)}
            if len(_DAY.findall(str(facts.get('접수') or ''))) >= 2:
                kinds[item['n']] = 'open'
    return kinds


def off_rows(text: str, sources: Any, status: list[str] | None, today: date, question: str = '') -> tuple[list[int], dict[int, str]]:
    """답의 표·목록 줄 가운데 고른 상태가 아닌 공고만 가리키는 줄(줄 번호)과 그 공고들의 상태.
    질문이 상태·때를 따로 말했으면(접수 중·마감·작년 등, 그때는 질문이 우선) 따지지 않는다.
    실측(15라운드): 돌려보내는 기준을 "(조건:"을 적은 답으로만 두자, 그 표시를 빼고 접수 중 공고를 그대로 실었다."""
    if not status or len(status) == len(conditions.STATUSES) or agent_calls._STATUS_ASKED.search(question or ''):
        return [], {}
    kinds = _status_kinds(sources, today)
    rows, off = [], {}
    lines = text.split('\n')
    ended = {at for start, end in _ended_blocks(lines, status) for at in range(start, end)}
    period_at = None                                    # 지금 표에서 접수 기간·마감 칸의 자리
    for at, line in enumerate(lines):
        stripped = line.lstrip()
        if stripped.startswith('|') and at + 1 < len(lines) and tables.RULE.match(lines[at + 1]):
            period_at = next((index for index, cell in enumerate(line.strip().strip('|').split('|')) if _PERIOD_HEAD.search(cell)), None)
        elif not stripped.startswith('|'):
            period_at = None
        if not (stripped.startswith('|') or re.match(r'(?:[-*•]|\d+[.)])\s', stripped)):
            continue
        cited = {int(number) for group in re.findall(r'\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]', line) for number in re.split(r'\s*,\s*', group)}
        if cited and all(kinds.get(number) and kinds[number] not in status for number in cited):
            rows.append(at)
            off.update({number: kinds[number] for number in cited})
        elif ('closed' not in status and stripped.startswith('|') and not any(kinds.get(number) for number in cited)
              and not tables.RULE.match(line) and not (at + 1 < len(lines) and tables.RULE.match(lines[at + 1]))
              and (at in ended or _ENDED_ROW.search(line) or _ENDED_CELL.search(line) or _period_over(line, period_at, today))):
            # 출처의 날짜로 따질 수 없는 표 줄(웹 검색 소개글 등)이라도 줄 스스로 "종료"라 하거나 "접수가 끝난 건" 제목 아래에 있으면
            # 마감된 공고다. 마감을 고르지 않았으면 뺀다(실측 12-09: 접수 예정만 골랐는데 웹에서 찾은 종료 공고 4건을 참고로 실었다)
            rows.append(at)
    return rows, off


def _period_over(line: str, at: int | None, today: date) -> bool:
    """표 줄의 접수 기간·마감 칸에 적힌 마지막 날짜가 오늘 앞인가(웹에서 찾아 출처에 날짜가 없는 공고: "2026.7.6~8.12", "마감 2026.10.30").
    해가 없는 날짜는 앞 날짜의 해로 보고, 앞 날짜보다 이르면 다음 해로 본다. 해를 하나도 모르면 따지지 않는다."""
    cells = line.strip().strip('|').split('|')
    if at is None or at >= len(cells):
        return False
    year, last = None, None
    for found in _PERIOD_DAY.finditer(cells[at]):
        month, day = int(found[2]), int(found[3])
        if found[1]:
            year = int(found[1])
        if year is None or not (1 <= month <= 12 and 1 <= day <= 31):
            continue
        try:
            when = date(year, month, day)
        except ValueError:
            continue
        if last and when < last and not found[1]:
            when = date(year + 1, month, day) if (month, day) != (2, 29) else when
            year += 1
        last = when
    return bool(last) and last < today


def _ended_blocks(lines: list[str], status: list[str] | None) -> list[tuple[int, int]]:
    """마감을 고르지 않았을 때, "접수가 끝난 건" 같은 제목 줄부터 다음 제목 줄 앞까지의 자리들 [(제목 자리, 끝 다음 자리)]."""
    if not status or 'closed' in status:
        return []
    heads = [at for at, line in enumerate(lines) if _heading(line)]
    return [(at, next((later for later in heads if later > at), len(lines))) for at in heads if _ENDED_HEADING.search(lines[at])]


def _heading(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith('#') or (len(stripped) > 4 and stripped.startswith('**') and stripped.endswith('**'))


def off_status(text: str, sources: Any, status: list[str] | None, today: date, question: str = '') -> dict[int, str]:
    return off_rows(text, sources, status, today, question)[1]


def status_note(off: dict[int, str], status: list[str], today: date) -> str:
    names = '·'.join(conditions.STATUS_NAMES[kind] for kind in status)
    groups: dict[str, list[str]] = {}
    for number, kind in sorted(off.items()):
        groups.setdefault(kind, []).append(f'[{number}]')
    told = ', '.join(f'{" ".join(numbers)}은 {_STATUS_SAID[kind]} 공고' for kind, numbers in groups.items())
    return (f'[답을 내기 전 확인] 사용자가 고른 상태 조건은 "{names}"입니다. 그런데 답에 실은 {told}입니다(오늘 {today.isoformat()}, 접수 시작일·마감일 기준). '
            '이 공고들은 빼고 조건에 맞는 공고만으로 다시 답하세요. 맞는 공고가 없으면 없다고 답하고, 다른 상태로도 찾아볼 수 있다고 한 줄만 덧붙입니다.')


def drop_off_status(text: str, sources: Any, status: list[str] | None, today: date, question: str = '') -> tuple[str, int]:
    """돌려보낸 뒤에도 고른 상태가 아닌 공고만 가리키는 줄이 남았으면 뺀다. 표의 줄이 모두 빠지면 표 대신 "조건에 맞는 공고 없음"."""
    rows, _ = off_rows(text, sources, status, today, question)
    if not rows:
        return text, 0
    lines, drop = text.split('\n'), set(rows)
    for start, end in _ended_blocks(lines, status):
        # "접수가 끝난 건" 제목 아래 표의 줄이 모두 빠지면 제목과 표 머리까지 뗀다(그 아래 덧붙인 말은 둔다)
        block = [at for at in range(start + 1, end) if lines[at].lstrip().startswith('|')]
        body = [at for at in block if not tables.RULE.match(lines[at]) and not (at + 1 < len(lines) and tables.RULE.match(lines[at + 1]))]
        if body and all(at in drop for at in body):
            drop.update([start, *block])
    out: list[str] = []
    for at, line in enumerate(lines):
        if at in drop:
            continue
        out.append(line)
        nxt = at + 1
        if tables.RULE.match(line) and out[-2:-1] and out[-2].lstrip().startswith('|'):
            body = []
            while nxt < len(lines) and lines[nxt].lstrip().startswith('|'):
                body.append(nxt)
                nxt += 1
            if body and all(index in drop for index in body):
                out[-2:] = [f'고른 상태({"·".join(conditions.STATUS_NAMES[kind] for kind in status)})에 맞는 공고 없음']
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(out)), len(rows)


def _open_claims(lines: list[str]) -> list[tuple[int, set[int]]]:
    """"접수 중"이라 적은 자리와 그 말이 가리키는 공고 번호. 표·목록 줄은 그 줄의 번호, 제목 줄("**지금 접수 중인 공고**")은
    다음 제목 앞까지 표·목록 줄의 번호(실측 12-09: 접수 시작이 12-15·12-17 인 공고를 "지금 접수 중이며 … (참고)" 제목 아래 실었다)."""
    heads = [at for at, line in enumerate(lines) if _heading(line)]
    claims = []
    for at, line in enumerate(lines):
        if not OPEN.search(line):
            continue
        stripped = line.lstrip()
        if stripped.startswith('|') or re.match(r'(?:[-*•]|\d+[.)])\s', stripped):
            claims.append((at, sourcing.cited_numbers(line)))
        elif at in heads:
            end = next((later for later in heads if later > at), len(lines))
            rows = [lines[row] for row in range(at + 1, end) if lines[row].lstrip().startswith('|') or re.match(r'\s*(?:[-*•]|\d+[.)])\s', lines[row])]
            claims.append((at, set().union(*map(sourcing.cited_numbers, rows)) if rows else set()))
    return claims


def wrong_open(text: str, sources: Any, today: date) -> dict[int, str]:
    """"접수 중"이라 적었는데 가리키는 공고가 모두 마감됐거나 모두 접수 시작 전인 것: 번호 → 'closed' / 'soon'."""
    if not OPEN.search(text or ''):
        return {}
    closed, soon = _status_items(sources, today)
    wrong: dict[int, str] = {}
    for _, cited in _open_claims((text or '').split('\n')):
        if cited and cited <= closed:
            wrong.update(dict.fromkeys(cited, 'closed'))
        elif cited and cited <= soon:
            wrong.update(dict.fromkeys(cited, 'soon'))
    return wrong


def open_note(wrong: dict[int, str], today: date) -> str:
    groups: dict[str, list[str]] = {}
    for number, kind in sorted(wrong.items()):
        groups.setdefault(kind, []).append(f'[{number}]')
    told = ', '.join(f'{" ".join(numbers)}은 {_STATUS_SAID[kind]} 공고' for kind, numbers in groups.items())
    return (f'[답을 내기 전 확인] 답에서 "접수 중"이라 적은 {told}입니다(오늘 {today.isoformat()}, 출처의 접수 기간 기준). '
            '공고마다 상태를 출처의 접수 기간대로 바로 적고, 첫 문장의 상태별 건수와 표·제목도 그에 맞춰 다시 답하세요. '
            '사용자가 고른 상태 조건이 있으면 그 조건에 맞는 공고가 어느 것인지도 다시 가립니다.')


def upcoming_under_open(text: str, sources: Any, today: date) -> int:
    """첫 문장이 "접수 중"만 말하는데(예정이라는 말이 없다) 표에 접수 예정인 공고가 있으면 그 줄 수."""
    lines = (text or '').split('\n')
    head = re.sub(r'\(\s*조건\s*:[^)]*\)', '', next((line for line in lines if line.strip()), ''))      # 끝의 "(조건: … 접수 중·예정)"은 뺀다
    if not OPEN.search(head) or '예정' in head or tables.ROW.match(head):
        return 0
    kinds = _status_kinds(sources, today) if sources is not None else {}
    count = 0
    for line in lines:
        if tables.ROW.match(line) and not _RULE.match(line):
            cells = tables.cells(line)
            if any(kinds.get(number) == 'soon' for number in sourcing.cited_numbers(line)) or any(re.fullmatch(r'접수\s*예정(?:\(.*\))?', cell) for cell in cells):
                count += 1
    return count


def fix_status(text: str, sources: Any, today: date | None = None) -> tuple[str, int]:
    """표·목록의 줄이나 제목에 "접수 중"이라 적었는데 그 말이 가리키는 공고가 모두 마감일이 지났으면 "마감"으로, 모두 접수 시작일이 오늘 뒤면
    "접수 예정"으로 바로잡는다. 실측: 마감일이 2026-11-30 인 공고를 12월 1일에 "접수 중"으로 적고 첫 문장도 "접수 중 1건"이라 했다.
    지금 신청할 수 있는 것처럼 적는 것은 사실과 다른 말이라 받지 않는다. 고친 줄 수를 함께 돌려준다(첫 문장의 건수를 다시 맞추는 데 쓴다)."""
    if not OPEN.search(text or ''):
        return text, 0
    closed, soon = _status_items(sources, today or date.today())
    if not closed and not soon:
        return text, 0
    lines, fixed = text.split('\n'), 0
    for at, cited in _open_claims(lines):
        if cited and cited <= closed:
            lines[at] = _SAID_OPEN.sub('마감', lines[at])
        elif cited and cited <= soon:
            lines[at] = _SAID_OPEN.sub('접수 예정', lines[at])
        else:
            continue
        fixed += 1
    return '\n'.join(lines), fixed


def relabel(text: str, sources: Any) -> str:
    """출처 표시를 근거와 맞춘다.
    - 근거가 모두 웹에서 연 원문인 줄에 "확인됨"이라 적었으면 "웹에서 확인"으로 바로잡는다. "확인됨"은 수집한 자료에서 확인했다는 뜻이라,
      웹에서 본 것을 그렇게 적으면 근거를 속이는 것이 된다(실측: 대학 게시판에서 연 공고를 "확인됨"으로 적었다).
    - 표의 줄에 "웹에서 확인"이라 적었는데 그 줄이 가리키는 사이트의 원문을 이번에 연 적이 없으면(열다 실패해 검색 소개글만 봤으면)
      "원문 미확인(검색 결과 소개글만 확인)"으로 바로잡는다(실측: 인증서 문제로 열지 못한 대학 공고를 "웹에서 확인"으로 적었다).
      줄에 번호도 사이트도 없을 때도 같다. 연 원문을 번호 없이 적은 경우라면 낮춰 적는 셈이지만, 부풀려 적는 것보다 낫다."""
    if '확인됨' not in (text or '') and '웹에서 확인' not in (text or ''):
        return text
    items = {item['n']: item for item in (getattr(sources, 'items', None) or []) if isinstance(item, dict) and 'n' in item}
    opened = {str(item.get('site') or urlsplit(str(item.get('url') or '')).netloc).lower().removeprefix('www.')
              for item in items.values() if item.get('tool') in ('open_link', 'view_link')}
    lines = []
    for line in text.split('\n'):
        if line.lstrip().startswith('|') and '웹에서 확인' in line and items:
            cited = [int(number) for group in re.findall(r'\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]', line) for number in re.split(r'\s*,\s*', group)]
            hosts = {host.lower().removeprefix('www.') for host in _HOST.findall(line)}
            backed = any(items.get(number, {}).get('tool') in agent_calls.WEB_TOOLS - {'search_web'} for number in cited) or \
                     any(host == site or host.endswith('.' + site) or site.endswith('.' + host) for host in hosts for site in opened)
            if not backed:                               # 연 원문에는 늘 번호가 붙는다: 번호도 연 사이트도 없으면 원문을 열지 않은 것이다
                line = line.replace('웹에서 확인', '원문 미확인(검색 결과 소개글만 확인)')
        if re.search(r'(?<![가-힣])확인됨', line):
            cited = [int(number) for group in re.findall(r'\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]', line) for number in re.split(r'\s*,\s*', group)]
            links = re.findall(r'\]\((https?://[^)\s]+)\)', line)
            web = [items.get(number, {}).get('tool') in agent_calls.WEB_TOOLS for number in cited] + \
                  [not any(urlsplit(link).netloc.lower().endswith(site) for site in agent_calls.COLLECTED_SITES) for link in links]
            if web and all(web):
                line = re.sub(r'(?<![가-힣])확인됨', '웹에서 확인', line)
        lines.append(line)
    return '\n'.join(lines)


def undecided(text: str) -> bool:
    """신청 자격 판정을 질문 카드 없이 끝내려 하는가: 첫 줄이 "확인 필요"이거나, 첫 줄은 "신청 가능"인데 아래에 확인이 필요한 기준(!)이
    남아 있다(실측: "신청 가능"이라 써 놓고 "의료기기에 해당하면 가능"이라는 ! 를 남겼다. 결론과 근거가 어긋난다)."""
    head = next((line for line in (text or '').strip().split('\n') if line.strip()), '')
    if re.match(r'^[#*\s]*확인\s*필요', head):
        return '✓' in text or '!' in text
    open_items = re.search(r'^\s*(?:[-*]\s*|\|[^|\n]*\|\s*)?!\s', text or '', re.M)
    return bool(re.match(r'^[#*\s]*신청\s*가능', head)) and bool(open_items)


def table_rows(answer: str) -> list[int]:
    """답에 든 표마다 자료 줄 수(제목 줄과 구분선은 빼고)."""
    found, rows, inside = [], 0, False
    for line in (answer or '').split('\n') + ['']:
        if _RULE.match(line):
            inside, rows = True, 0
        elif tables.ROW.match(line):
            rows += 1 if inside else 0
        else:
            if inside and rows:
                found.append(rows)
            inside, rows = False, 0
    return found


_LISTING = re.compile(r'싣|실었|실은|정리|찾았|찾은|찾아|추렸|골랐|모았|보여\s*드|표로|확인한|확인했')


def stated_counts(sentence: str) -> set[int]:
    return {int(number.replace(',', '')) for number in re.findall(r'(\d[\d,]*)\s*건', sentence or '')}


_EMPTY_CELL = re.compile(r'^[\s—–\-·.]*$')
_NOTE_CELL = re.compile(r'^(?:(?:표\s*)?(?:아래|하단)|본문|비고)\s*[^|\[\]]{0,20}참고\s*$|^(?:생략|이하\s*생략|위와\s*동일|상동)\s*$')
_ROW_NOTE = re.compile(r'^[^|\n]*(?:표의?\s*)?\d+\s*번째\s*(?:행|줄)[^|\n]*(?:빈\s*(?:행|줄)|지울|지워|무시|중복\s*표기)[^|\n]*$', re.M)


PLAIN_LINE = '다음 줄은 한국어 답의 한 줄인데 영어로 쓰였습니다. 뜻 그대로 한국어로 옮긴 줄 하나만 쓰세요. 마크다운 모양(**, -)과 고유한 영문 이름은 그대로 둡니다.\n\n{line}'
PLAIN_WORDS = ('다음 줄은 한국어 글인데 외국어 낱말 {words}이(가) 섞여 있습니다. 뜻과 나머지 글자는 그대로 두고 그 낱말만 알맞은 한국어로 바꿔, '
               '고친 줄 하나만 쓰세요. 따옴표나 설명은 붙이지 않습니다.\n\n{line}')
# 한국어 글에 섞인 영어: 한국어 끝말이 붙은 소문자 낱말(omit습니다, check해), 한국어 사이에 홀로 낀 소문자 낱말("마지막 ones 2025년",
# "** periodically 챙겨 보기"), 그리고 한자·가나·키릴 문자. 대문자 약어(AI를, SW로), 영어 구절(공고 영문명), 주소·파일 이름은 뺀다.
_LOWER = re.compile(r'^([a-z]{3,})([가-힣][가-힣]*)?$')
_INSIDE = re.compile(r'[가-힣][A-Za-z][a-z]{2,}')
_CAPITAL = re.compile(r'^[A-Z][a-z]{3,}(?:[가-힣]+)?$')
_EDGE = '*_()[]{}"\'.,:;!?·~「」『』<>'
_COMMON_LOWER = {'pdf', 'hwp', 'hwpx', 'docx', 'xlsx', 'xls', 'csv', 'zip', 'jpg', 'png', 'url', 'www', 'http', 'https', 'com', 'api', 'app', 'web',
                 'email', 'etc', 'via', 'kwh', 'ton', 'ppm', 'ppb', 'mail', 'sns', 'faq', 'rpm', 'dpi', 'fps', 'bps', 'kbps', 'mbps', 'gbps',
                 'khz', 'mhz', 'ghz', 'mah', 'lux', 'kgf', 'kcal'}
_SCRIPT = re.compile(r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u0400-\u04ff]+')
_LATIN_RUN = re.compile(r"[A-Za-z][A-Za-z0-9&'’.,:/()\- ]*[A-Za-z0-9)]")


def foreign_words(line: str, known: str = '') -> list[str]:
    """한국어 줄에 섞인 외국 낱말들. 도구 결과(known)에 그대로 있는 것(공고 이름의 한자·영문 등)은 뺀다."""
    if not re.search('[가-힣]', line):
        return []
    found, tokens = [], []
    for token in line.split():                           # 괄호·빗금에 붙은 낱말도 따로 본다(실측: "various(지원한도"). 주소는 통째로
        tokens += [token] if ('://' in token or 'www.' in token or '@' in token) else [part for part in re.split(r'[()\[\]{}/]+', token) if part]
    for index, token in enumerate(tokens):
        if '://' in token or 'www.' in token or '@' in token:
            continue
        bare = token.strip(_EDGE)
        if _INSIDE.search(bare) and bare not in known:          # 한국어 낱말 한가운데에 낀 영어(실측: "알려adro입니다")
            found.append(bare)
            continue
        match = _LOWER.match(bare) or _LOWER.match(bare.lower() if _CAPITAL.match(bare) else '')      # 첫 글자만 큰 영어 낱말도(실측: "Supporting 하는")
        if not match or match[1] in _COMMON_LOWER:
            continue
        before = tokens[index - 1].strip(_EDGE) if index else ''
        after = tokens[index + 1].strip(_EDGE) if index + 1 < len(tokens) else ''
        if not match[2] and (re.search('[A-Za-z]', before) or re.search('[A-Za-z]', after)):
            continue                                     # 영어 구절의 일부(공고·과제의 영문 이름 등)
        if bare in known or (not match[2] and (f'{before} {bare}' in known or f'{bare} {after}' in known)):
            continue
        found.append(bare)
    found += [run for run in _SCRIPT.findall(line) if run not in known]
    return list(dict.fromkeys(found))


def english_line(line: str, known: str = '') -> bool:
    """한국어로 써야 할 줄이 영어로 쓰였는지(실측 12-09: 양식을 채운 뒤 "filling complete. Let me check what's still empty. **Filled:**"로 답했다).
    표의 줄, 주소, 도구 결과에 그대로 있는 영어(공고 영문명)는 빼고, 영어 낱말이 셋 이상이고 한글보다 영문 글자가 훨씬 많은 줄."""
    text = line.strip()
    if not text or text.startswith('|') or '://' in text:
        return False
    text = re.sub(r'"[^"]*"|“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』', ' ', text)        # 따옴표로 든 영문 이름은 세지 않는다
    latin, hangul = len(re.findall('[A-Za-z]', text)), len(re.findall('[가-힣]', text))
    if len(re.findall(r'[A-Za-z]{2,}', text)) < 3 or latin <= 3 * hangul:
        return False
    runs = [run.strip() for run in _LATIN_RUN.findall(text) if len(run.strip()) > 3]
    return not runs or not all(run in known for run in runs)


LANGUAGE_NOTE = ('[언어 점검] 방금 답의 일부가 한국어가 아니라 영어로 쓰였습니다(예: "{example}"). 사용자는 한국어로 읽습니다. '
                 '내용은 그대로 두고 답 전체를 한국어로 다시 쓰세요. 일하며 따져 본 과정("Let me check" 같은 말)은 쓰지 않습니다. 공고·과제의 영문 이름은 그대로 둡니다.')


def wants_english(question: str) -> bool:
    """영어로 물었거나 영어로 답해 달라고 했으면 영어 답을 고치지 않는다."""
    return bool(re.search(r'영어로|영문으로|in\s+english', question or '', re.I)) or english_line(question or '')


def english_lines(text: str, known: str = '') -> list[str]:
    return [line.strip() for line in (text or '').split('\n') if english_line(line, known)]


def placeholder_row(line: str) -> bool:
    """첫 칸 말고는 모두 빈 칸(또는 '표 아래 참고' 같은 메모 칸)인 표 줄 가운데 출처 번호가 없거나 자리만 남긴 줄("… (중복 행 아님)").
    출처가 있는 줄은 날짜를 몰라도 실제 공고다(코드 검토 12-09: 웹에서 찾아 날짜를 모르는 공고 줄까지 지웠다)."""
    if not (tables.ROW.match(line) and not _RULE.match(line)):
        return False
    cells = tables.cells(line)
    rest = cells[1:]
    if len(cells) <= 2 or not any(_EMPTY_CELL.match(cell) for cell in rest) or not all(_EMPTY_CELL.match(cell) or _NOTE_CELL.match(cell) for cell in rest):
        return False
    return not re.search(r'\[\d{1,3}\]', cells[0]) or bool(re.search(r'중복|빈\s*(?:행|줄)|(?:행|줄)\s*아님|삭제|지울|\(?\s*생략\s*\)?', cells[0]))


def drop_placeholders(text: str) -> str:
    """표에 남은 빈 줄(첫 칸 말고는 모두 "—"·빈칸)과 그 줄을 두고 한 말("표의 17번째 행은 지울 수 있는 빈 행")을 지운다.
    실측(12-09): 28건 표를 쓰다 중복을 알아채고 그 자리에 "… — (중복 행 아님) | — | — |"를 남긴 뒤 아래에 그 설명을 적었다."""
    lines = (text or '').split('\n')
    kept = [line for line in lines if not placeholder_row(line)]
    if len(kept) == len(lines):
        return text
    return re.sub(r'\n{3,}', '\n\n', _ROW_NOTE.sub('', '\n'.join(kept)))


_OPENER = re.compile(r'^[^\d|#\n.!?]{0,80}(?:(?:찾아|정리해|알려|안내해|살펴)\s*(?:보\s*)?(?:드리겠습니다|드릴게요|드립니다|보겠습니다|볼게요)'
                     r'|(?:정리|작성|비교|요약)\s*(?:해\s*드리|하)겠습니다)[.!]?$')


def drop_opener(answer: str) -> str:
    """"의료 AI 관련 지원사업을 찾아 정리해 드리겠습니다." 같은 여는 말 한 줄을 뗀다. 할 일을 예고할 뿐 내용이 없고, 건수를 적어야 하는
    첫 문장 자리를 차지해 첫 문장 검사(count_gap 등)를 비켜 간다(실측, 12-09 새 모델: 둘째 줄에 "12건", 표는 19줄)."""
    lines = (answer or '').split('\n')
    at = next((index for index, line in enumerate(lines) if line.strip()), None)
    if at is None or not _OPENER.match(lines[at].strip().strip('*').strip()) or not any(line.strip() for line in lines[at + 1:]):
        return answer
    rest = lines[at + 1:]
    while rest and not rest[0].strip():
        rest.pop(0)
    return '\n'.join(lines[:at] + rest)


def count_gap(answer: str) -> tuple[int, list[int]] | None:
    """여러 건을 싣는 답에서 첫 문장의 건수와 표의 줄 수가 어긋나면 (표의 줄 수, 표마다 줄 수). 맞거나 알 수 없으면 None."""
    found = table_rows(answer)
    rows = sum(found)
    first = next((line for line in (answer or '').split('\n') if line.strip()), '')
    stated = stated_counts(first)
    if not stated or tables.ROW.match(first) or rows in stated or rows < 2:
        return None
    if rows < 10 and (not _LISTING.search(first) or max(stated) == max(found) or 0 in stated):      # "해당 0건"이면 아래 표는 목록이 아니다
        # 줄이 적은 표는 목록이 아니라 판정표·비교표인 일이 많다: 첫 문장이 "N건을 정리/실었다"고 말할 때만, 그리고 어느 표와도 건수가 맞지 않을
        # 때만 어긋났다고 본다(실측: "6건을 정리합니다" 아래 표 두 개에 8줄). 첫 문장의 가장 큰 건수가 가장 큰 표의 줄 수와 같으면(예: "3건을 정리하고
        # 일정 2건을 붙입니다") 맞는 것으로 본다. 어느 표든 맞으면 넘기면 "4건(강원대 1건·…)" 아래 3·3·1줄이 1건과 맞아 빠져나갔다(실측).
        # 줄이 많은 표는 예전대로 모든 표의 합과 맞아야 한다(30건 아래 36줄).
        return None
    return rows, found


_NONE_FOUND = re.compile(r'(?<![\d,])0\s*건|찾지\s*못|검색\s*결과(?:가|는)?\s*없|없었습니다')
# 본문에서 "찾아서 없었던 것"이 아닌 이유를 가리키는 표기(줄마다 적는 판정)
_REASONS = (('수집 대상 아님', re.compile(r'수집\s*대상(?:이)?\s*아[니닙님닌]|수집\s*대상\s*밖')),
            ('웹에서 확인', re.compile(r'웹(?:에서|\s*검색으로)\s*(?:확인|찾)')),
            ('확인됨', re.compile(r'(?<![가-힣])확인됨')))


def reason_gap(answer: str) -> dict[str, int] | None:
    """첫 문장은 "찾아서 없었다(0건·찾지 못함)"인데 본문은 수집 대상이 아니라거나 웹에서 확인했다고 하면, 본문의 이유별 건수.

    표가 있으면 표의 줄마다 이유를 센다. 첫 문장이 이미 수집 대상·웹을 말하면 본문과 같은 말을 한 것으로 본다.
    """
    lines = [line for line in (answer or '').strip().split('\n')]
    first = next((line for line in lines if line.strip()), '')
    if not _NONE_FOUND.search(first) or tables.ROW.match(first) or re.search(r'수집\s*대상|웹', first):
        return None
    rest = lines[lines.index(first) + 1:]
    rows, inside = [], False                             # 표의 자료 줄(제목 줄과 구분선은 빼고)
    for line in rest:
        if _RULE.match(line):
            inside = True
        elif tables.ROW.match(line):
            if inside:
                rows.append(line)
        else:
            inside = False
    counts: dict[str, int] = {}
    for label, pattern in _REASONS:
        found = sum(1 for line in rows if pattern.search(line))
        if not found and any(pattern.search(line) for line in rest if not tables.ROW.match(line)):
            found = 1                                    # 표 밖의 글에서 그렇게 말한다
        if found:
            counts[label] = found
    if not counts:
        return None
    missing = sum(1 for line in rows if re.search(r'검색\s*결과\s*없음', line))
    if missing:
        counts['검색 결과 없음'] = missing
    return counts


_EMAIL = re.compile(r'[A-Za-z0-9._%+-]+(?:@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*){2,}')
_GOOD_EMAIL = re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+')


def fix_addresses(answer: str, messages: list[dict[str, Any]]) -> str:
    """답에 든 깨진 메일 주소(@ 가 둘 이상)를 고친다. 도구 결과에 같은 아이디·도메인의 바른 주소가 있으면 그것으로 바꾸고,
    없으면 그 주소에 형식이 잘못됐다고 덧붙인다(실측: 자료에는 rladufma@gwtp.or.kr 인데 답에 rladufma@gwtp@gwtp.or.kr).
    원문에 깨진 그대로 있는 주소도 바른 주소처럼 보이지 않게 덧붙인다."""
    broken = set(_EMAIL.findall(answer or ''))
    if not broken:
        return answer
    seen = '\n'.join(message['content'] for message in messages if message.get('role') == 'tool' and isinstance(message.get('content'), str))
    known = set(_GOOD_EMAIL.findall(seen))
    for address in sorted(broken, key=len, reverse=True):
        user, domain = address.split('@')[0], address.split('@')[-1].lower()
        matches = {email for email in known if email.split('@')[0] == user and email.split('@')[1].lower() == domain}
        if len(matches) == 1 and address not in seen:
            answer = answer.replace(address, matches.pop())
        else:
            answer = re.sub(re.escape(address) + r'(?!\s*\(주소)', address + ' (주소 형식이 잘못됨, 원문 확인 필요)', answer)
    return answer


RECHECK = ('[표 점검] 방금 답의 표에서 신청 자격·지원 내용 칸을 위 get_history_requirements 발췌(eligibility·support)와 줄마다 대조하세요. '
           '발췌에 있는데 칸에서 빠진 조건(관할·소재지 시·군 목록, 본사 기준, 지정 업종(KSIC 등), 먼저 선정돼 있어야 하는 사업, 성장·매출 요건, '
           '이전·입주 완료 기한, 금액의 구분(총사업비와 정부지원금), 그 공고에만 있는 제외 대상)이 있는 줄만, 그 조건을 더한 줄 전체를 표 모양 그대로 다시 쓰세요. '
           '한 줄은 | 로 시작해 | 로 끝나고, 첫 칸과 칸 수는 원래 줄과 같게, 원래 칸의 내용은 지우지 않습니다. 발췌에 없는 내용은 더하지 않습니다. '
           '고칠 줄만 쓰고 다른 말은 쓰지 않습니다. 고칠 줄이 없으면 "없음"이라고만 씁니다.')


def replace_rows(answer: str, fixes: str) -> str:
    """fixes 에 든 표의 줄로, 답의 표에서 첫 칸이 같은 줄을 바꾼다. 칸 수가 다르거나 내용이 줄어든 줄은 받지 않는다."""
    better: dict[str, str] = {}
    for line in (fixes or '').split('\n'):
        if tables.ROW.match(line) and not _RULE.match(line):
            better.setdefault(tables.cells(line)[0], line.strip())
    if not better:
        return answer
    out = []
    for line in answer.split('\n'):
        new = better.get(tables.cells(line)[0]) if tables.ROW.match(line) and not _RULE.match(line) else None
        old_cells = tables.cells(line)
        if new and len(tables.cells(new)) == len(old_cells) and len(new) >= len(line.strip()) and all(
                len(after) >= len(before) * 0.8 for before, after in zip(old_cells, tables.cells(new))):
            indent = line[:len(line) - len(line.lstrip())]
            line = indent + new
        out.append(line)
    return '\n'.join(out)
