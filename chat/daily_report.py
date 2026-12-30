"""데일리 보고의 후처리와 전체 목록: 원자료 대조(fix_report), 작업 메모·주소 목록 정리, 중복·불가 줄 제거, 접수 예정 이동, 그 밖에 N건 확장.

settle_report 가 에이전트의 고른 글(rows.build) 또는 표를 받아 마지막 모양의 보고로 다듬는다.
"""
from __future__ import annotations

from datetime import date
import re
from typing import Any, Callable

from . import conditions, daily_money, interests, judgements, matching, rows, tables, tasks

def prepare_at(columns: dict[str, Any], header: list[str]) -> int | None:
    """준비할 것 칸의 자리. tables.notice_columns 의 prepare 를 먼저 보고, 없으면 머리글에서 찾는다(옛 보고는 None)."""
    if columns.get('prepare') is not None:
        return columns['prepare']
    taken = {value for key, value in columns.items() if key != 'extra' and isinstance(value, int)}
    return next((at for at, cell in enumerate(header) if at not in taken and re.search(r'준비|서류', re.sub(r'[\s*_]', '', cell))), None)


# ── 내 조건: 코드가 짧게 바꾼 이유에 공고의 조건을 되살리기 ────────────
# judgements.fix_judgements 는 모르는 사실로 "가능"이라 한 칸을 "확인 필요 — 업종 미입력"처럼 바꾼다. 판정은 맞지만 공고의 조건이 사라져
# 메일에서 쓸모가 줄었다(7라운드 소유자 지적). 모델이 쓴 이유 가운데 공고의 조건을 말한 대목만 앞에 되살린다. 채팅 답에는 손대지 않는다.
REASON_CHARS = 110                                       # 내 조건의 이유: 공고의 조건과 내 정보의 대조를 함께 적을 만큼(7라운드, 60자로는 "○○ 미입력"만 남았다)
_TERSE = re.compile(r'^(확인\s*필요)\s*—\s*([^,—]{1,40})$')       # 코드가 쓴 짧은 이유("업종 미입력", "기업부설연구소 없음" 등)
_AFFIRM = re.compile(r'충족|해당(?!\s*(?:없|안|않|아님))|맞음|맞다|부합|일치|만족|있음|(?:으로|로)\s*가능')
_RULE_POSSIBLE = re.compile(r'(?:신청|지원|미만|이상|이하|이내|초과|만)\s*가능$')      # "…만 신청 가능"은 공고의 조건이다(단정이 아니다)
_CONDITION = re.compile(r'대상|만\s*(?:신청|지원|가능|해당|$)|한정|전용|이상|이하|이내|미만|초과|제외|불가|우선|필요|요건|조건|자격|제한|소재\s*(?:기업|법인|업체)|보유\s*(?:법인\s*)?(?:기업|업체|사업자|법인)')


def _reason_parts(reason: str) -> list[str]:
    """이유를 괄호 밖 쉼표로 나눈 대목들. "업종 미입력(제조업 대상)"처럼 미입력 대목에 딸린 괄호 속 조건은 따로 대목으로 꺼낸다."""
    parts, depth, start = [], 0, 0
    for at, char in enumerate(reason):
        depth += 1 if char in '([' else -1 if char in ')]' and depth else 0
        if char in ',;' and depth == 0 and not (reason[at - 1:at].isdigit() and reason[at + 1:at + 2].isdigit()):
            parts.append(reason[start:at].strip())
            start = at + 1
    parts.append(reason[start:].strip())
    found = []
    for part in parts:
        if '미입력' in re.sub(r'\([^()]*\)', '', part):
            found.extend(inner.strip() for inner in re.findall(r'\(([^()]*)\)', part))
        else:
            found.append(part)
    return [part for part in found if part]


_UNFILLED = re.compile(r'([^,·(]{1,20}?)\s*미입력')


def keeps_reason(written: str, coded: str, missing: list[str], company: dict[str, Any] | None) -> bool:
    """판정이 "확인 필요" 그대로인데 코드가 이유만 고쳐 쓴 경우(interests 의 _relax), 모델이 쓴 자세한 이유를 그대로 둘 것인가.
    실측(7라운드): "제조업·정보통신업 중소기업만 신청 가능, 업종 미입력"이 "제조업·업종 미입력 · 기업 형태 충족(중소기업)"으로,
    "AI 융합 의료기기 제조·R&D 중소기업 대상, 주력 제품·기술 미입력"이 "AI 융합 의료기기 제조·주력 제품·기술 미입력 · …"으로
    가운뎃점에서 잘려 뜻이 망가졌다. 이유에 실제로 비어 있는 항목의 "미입력"이 들어 있으면 판정의 근거가 맞으므로 모델의 글을 둔다.
    "미입력"이라 한 항목이 내 정보에 있으면(지난 정보로 쓴 것) 코드의 글을 따른다."""
    if not (re.match(r'^[\s*_]*확인\s*필요', written or '') and re.match(r'^[\s*_]*확인\s*필요', coded or '')):
        return False
    named = [found.strip() for found in _UNFILLED.findall(written.partition('—')[2])]
    if not named:
        return False
    for name in named:
        if re.search(r'제품|기술', name):
            if (company or {}).get('product'):
                return False
            continue
        keys = [key for key, words in interests._FACT_WORDS.items() if re.search(words, name)]
        if not keys or any(key not in missing for key in keys):
            return False
    return True


def enrich_reason(original: str, changed: str, limit: int = REASON_CHARS) -> str:
    """코드가 "확인 필요 — ○○ 미입력"으로 바꾼 칸(changed)에, 모델이 처음 쓴 이유(original)에서 공고의 조건을 말한 대목을 앞에 붙인다.
    사실을 단정한 대목(충족·해당·맞음·부합·가능)과 다른 "미입력" 대목은 뺀다(코드가 그 단정을 믿지 않아 바꾼 것이다).
    조건을 말하지 않는 대목(예: "강원 소재" 처럼 내 정보를 되풀이한 말)도 붙이지 않는다. 붙일 것이 없으면 changed 그대로.
    예: "가능 — 의료기기 제조기업 대상, AI 진단 SW로 충족" → "확인 필요 — 의료기기 제조기업 대상, 주력 제품·기술 미입력"."""
    terse = _TERSE.match(' '.join(str(changed or '').split()))
    if not terse or '—' not in (original or '') or original.strip() == changed.strip():
        return changed
    tail = terse.group(2)
    kept: list[str] = []
    for part in _reason_parts(' '.join(original.partition('—')[2].split())):
        affirms = bool(_AFFIRM.search(part)) or (part.endswith('가능') and not _RULE_POSSIBLE.search(part))
        if '미입력' in part or affirms or not _CONDITION.search(part) or daily_money.bare(part) in {daily_money.bare(entry) for entry in kept}:
            continue
        if len(', '.join([*kept, part, tail])) > limit:
            break
        kept.append(part)
    return f'확인 필요 — {", ".join([*kept, tail])}' if kept else changed


def _source_end(item: dict[str, Any] | None, excerpt: dict[str, Any] | None) -> str:
    """출처가 알려 주는 접수 마감일(YYYY-MM-DD). 출처 카드의 "접수"는 시작 ~ 마감이라 둘 다 있을 때만 마감으로 읽는다."""
    found = re.fullmatch(r'\s*(20\d{2}-\d{2}-\d{2})', str((excerpt or {}).get('application_end') or ''))
    if found:
        return found[1]
    facts = {label: text for label, text in (item or {}).get('facts') or [] if isinstance(label, str)}
    window = str(facts.get('접수') or '')
    if '~' in window:
        found = re.search(r'(20\d{2}-\d{2}-\d{2})\s*$', window)
        if found:
            return found[1]
    return ''


def _row_source(cells: list[str], items: dict[int, dict[str, Any]]) -> dict[str, Any] | None:
    """줄이 가리키는 출처(공고명 칸의 번호를 먼저 본다)."""
    for number in tables.cited_in_order(' '.join(cells)):
        if number in items:
            return items[number]
    return None


def report_notices(answer: str, sources: list[dict[str, Any]]) -> list[str]:
    """보고의 공고 표 줄들이 가리키는 기업마당 공고 번호(나온 차례대로, 겹치지 않게)."""
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    found: list[str] = []
    columns = None
    lines = (answer or '').split('\n')
    for index, line in enumerate(lines):
        if tables.RULE.match(line) and index and tables.ROW.match(lines[index - 1]):
            columns = tables.notice_columns(tables.cells(lines[index - 1]))
            continue
        if not tables.ROW.match(line):
            columns = None
            continue
        if columns is None:
            continue
        item = _row_source(tables.cells(line), items)
        key = daily_money.NOTICE_IDS.search(str((item or {}).get('url') or ''))
        if key and key[0] not in found:
            found.append(key[0])
    return found


def fix_report(answer: str, sources: list[dict[str, Any]], day: str, missing: list[str] | None, company: dict[str, Any] | None,
               excerpts: dict[str, dict[str, Any]] | None = None, money: dict[str, dict[str, str]] | None = None) -> tuple[str, int]:
    """데일리 보고의 공고 표(머리글에 공고명과 마감)를 줄마다 원자료와 맞춘다. 바꾼 칸 수를 함께 돌려준다.
    - 신청 마감: 그 줄이 가리키는 출처의 접수 마감일과 다르면(또는 비었으면) 출처의 날짜로.
    - 내 조건: 공고문 발췌(excerpts: 공고 번호 → get_history_requirements 결과)의 신청 자격과 내용 요약을 근거로
      judgements.fix_judgements 를 다시 돌린다(모르는 사실로 "가능"이라 하지 않는다). missing 이 None 이면(내 정보를 모르는 실행) 건드리지 않는다.
    - 사업 내용(옛 보고는 내용 요약): 발췌가 있으면, 발췌에 없는 금액·비율을 뺀다. 문장마다 길이를 줄인다(short_description).
    - 지원 금액: 공고마다 공고문 전체로 쓴 칸(money: 공고 번호 → notice_money 결과)이 있으면 그것을 공고문과 대조해 쓰고, 없거나 남는 것이
      없으면 보고의 칸을 발췌와 대조한다. 발췌·공고문에 있는 금액·비율·기간·낱말로만 된 항목만 남긴다(checked_money). 내 기업 형태가 아닌
      형태의 비율 항목은 뺀다(mine_only, 내 정보를 아는 실행만). 근거가 없으면 "공고문 확인".
    - 준비할 것: 발췌에 글자로 있는 항목만 남긴다(checked_prepare). 발췌가 없으면 "공고문 확인".
    - 코드가 내 조건을 "확인 필요 — ○○ 미입력"으로 바꾸면 모델이 쓴 공고의 조건을 앞에 되살린다(enrich_reason)."""
    if '|' not in (answer or ''):
        return answer, 0
    today = date.fromisoformat(day)
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    lines, fixed, columns, prepare_col = (answer or '').split('\n'), 0, None, None
    for index, line in enumerate(lines):
        if tables.RULE.match(line) and index and tables.ROW.match(lines[index - 1]):
            columns = tables.notice_columns(tables.cells(lines[index - 1]))
            prepare_col = prepare_at(columns, tables.cells(lines[index - 1])) if columns is not None else None
            continue
        if not tables.ROW.match(line):
            columns = None
            continue
        if columns is None:
            continue
        cells = tables.cells(line)
        before = list(cells)
        item = _row_source(cells, items)
        key = daily_money.NOTICE_IDS.search(str((item or {}).get('url') or ''))
        excerpt = (excerpts or {}).get(key[0]) if key else None
        excerpt = excerpt if isinstance(excerpt, dict) and not excerpt.get('error') else None
        due = columns['due']
        end = _source_end(item, excerpt)
        if end and due < len(cells):
            written = tables.due_date(cells[due], today)
            if written is None or written.isoformat() != end:
                cells[due] = end
        summary_at, judge_at = columns.get('summary'), columns.get('verdict')
        summary = cells[summary_at] if summary_at is not None and summary_at < len(cells) else ''
        if excerpt and summary:
            backing = ' '.join(str(part) for value in excerpt.values() for part in (value if isinstance(value, list) else [value]) if isinstance(part, (str, int, float)))
            cells[summary_at] = summary = daily_money.unbacked(summary, backing + ' ' + str((item or {}).get('snippet') or ''))
        if summary:
            cells[summary_at] = daily_money.short_description(summary)          # 내 조건 판정(아래)에는 줄이기 전의 글을 쓴다
        money_at = columns.get('money')
        if money_at is not None and money_at < len(cells):
            backing = ' '.join(str(part) for value in (excerpt or {}).values() for part in (value if isinstance(value, list) else [value])
                               if isinstance(part, (str, int, float))) if excerpt else ''
            snippet = str((item or {}).get('snippet') or '')
            read = (money or {}).get(key[0]) if key else None
            whole = daily_money.checked_money(read['cell'], f"{read['backing']} {snippet}", whole=True) if read else daily_money.UNKNOWN_MONEY
            cells[money_at] = whole if whole != daily_money.UNKNOWN_MONEY else daily_money.checked_money(cells[money_at], f'{backing} {snippet}')
            if missing is not None:
                cells[money_at] = daily_money.mine_only(cells[money_at], (company or {}).get('applicant') or '')
        if judge_at is not None and judge_at < len(cells) and missing is not None:
            if not cells[judge_at].strip():
                cells[judge_at] = '확인 필요 — 신청 자격 공고문 확인'
            eligibility = ' '.join(str(part) for part in (excerpt or {}).get('eligibility') or [] if isinstance(part, str)) if excerpt else ''
            requirement = ' '.join(f'{eligibility} {summary}'.replace('|', '/').split())
            mini = f'| 신청 자격 | 내 조건 |\n|---|---|\n| {requirement} | {cells[judge_at].replace("|", "/")} |'
            changed, count = judgements.fix_judgements(mini, missing, company, today)
            if count:
                written = cells[judge_at]
                coded = tables.cells(changed.split('\n')[2])[-1]
                cells[judge_at] = written if keeps_reason(written, coded, missing, company) else enrich_reason(written, coded)
            cells[judge_at] = judgements.unfield(cells[judge_at])      # 내 정보 칸이 아닌 것의 "미입력"(품목허가 등) → 미확인(이유를 남겨도)
        if prepare_col is not None and prepare_col < len(cells):
            cells[prepare_col] = daily_money.checked_prepare(cells[prepare_col], excerpt)
        if judge_at is not None and judge_at < len(cells) and '—' in cells[judge_at]:
            head, _, reason = cells[judge_at].partition('—')        # 이유도 앞 대목만(실측: 조건을 줄줄이 적어 120자를 넘겼다)
            cells[judge_at] = f'{head.strip()} — {daily_money.short_summary(reason.strip(), REASON_CHARS)}'
        if cells != before:
            fixed += sum(1 for old, new in zip(before, cells) if old != new)
            indent = line[:len(line) - len(line.lstrip())]
            lines[index] = indent + '| ' + ' | '.join(cells) + ' |'
    return '\n'.join(lines), fixed


def _first_section(line: str) -> bool:
    """공고 부분의 제목 줄("**대화에서 찾던 공고**", "**이번 주 마감**" 등)인가."""
    stripped = line.strip()
    heading = tasks._SECTION.match(stripped) if (stripped.startswith('#') or (stripped.startswith('**') and stripped.endswith('**'))) else None
    return bool(heading) and bool(tables.section_key(heading.group(1))) and len(heading.group(1)) <= 20


def trim_preamble(answer: str) -> str:
    """보고 앞에 붙은 작업 메모를 뗀다. 보고는 요점 한 줄("이번 주 마감 N건 …")로 시작해야 하는데, 실측에서 모델이 고르던 메모
    (공고 번호 목록, "분류:", "제외합니다")를 그 앞에 그대로 적어 메일·대화에 실렸다. 요점 줄(어느 부분의 "N건"으로 시작)이 있으면 그 앞을,
    없으면 첫 공고 부분 제목("**대화에서 찾던 공고**", "**이번 주 마감**" 등) 앞을 뗀다. 둘 다 없으면 그대로 둔다."""
    lines = (answer or '').split('\n')
    summary = re.compile(r'^[\s*#>-]*(?:' + '|'.join(words for _, words in _COUNT_WORDS) + r')\s*\d+\s*건')      # 요점 줄: 어느 부분의 "N건"으로 시작
    start = next((at for at, line in enumerate(lines) if summary.match(line)), None)
    if start is None:
        section = next((at for at, line in enumerate(lines) if _first_section(line)), None)
        # 요점 줄이 "오늘 보고 요점: …이번 주 마감 2건…"처럼 다른 말로 시작해도(12-09 새 모델) 첫 공고 부분 앞에 부분별 "N건"이 든 줄이면 요점 줄로 둔다
        counted = re.compile(r'(?:' + '|'.join(words for _, words in _COUNT_WORDS) + r')\s*\d+\s*건')
        start = next((at for at, line in enumerate(lines[:section]) if counted.search(line) and not line.lstrip().startswith('|')), section)
        if start is not None:
            lines[start] = _SUMMARY_LABEL.sub('', lines[start])
    if not start or not any(line.strip() for line in lines[:start]):
        return '\n'.join(lines)
    return '\n'.join(lines[start:]).strip()


_SUMMARY_LABEL = re.compile(r'^(\s*)(?:오늘(?:의)?\s*)?(?:보고\s*)?요점\s*[:：]\s*')


_REFERENCE_LINE = re.compile(r'^\s*(?:[-*]\s*)?\[\d{1,3}\]\s*<?https?://\S+?>?\s*$')


def trim_references(answer: str) -> str:
    """보고 끝에 붙은 출처 주소 목록("[1] https://…" 줄들)을 뗀다. 출처는 앱의 출처 카드와 메일 카드의 링크가 따로 보여 준다
    (실측 7라운드: 모델이 보고 끝에 주소 9줄을 적어 메일 아래에 주소가 줄줄이 실렸다). 끝에 이어진 주소만 있는 줄만 뗀다."""
    lines = (answer or '').rstrip().split('\n')
    end = len(lines)
    while end and (not lines[end - 1].strip() or _REFERENCE_LINE.match(lines[end - 1])):
        end -= 1
    if not any(_REFERENCE_LINE.match(line) for line in lines[end:]):
        return answer
    return '\n'.join(lines[:end]).rstrip()


def newest_first(answer: str, sources: list[dict[str, Any]], excerpts: dict[str, dict[str, Any]] | None) -> str:
    """공고 표마다 줄을 등록일이 최근인 것부터 다시 늘어놓는다(9라운드 사용자 의견: 마감순보다 최신순). 모델이 차례를 지키지 않을 때가 있어
    코드가 맞춘다. 등록일은 발췌(get_history_requirements 의 posted_at)에서 읽고, 모르는 줄은 쓴 차례대로 맨 뒤에 둔다. 줄의 글은 바꾸지 않는다."""
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    lines = (answer or '').split('\n')

    def posted(line: str) -> str:
        key = daily_money.NOTICE_IDS.search(str((_row_source(tables.cells(line), items) or {}).get('url') or ''))
        found = re.match(r'\s*(20\d{2}-\d{2}-\d{2})', str(((excerpts or {}).get(key[0]) or {}).get('posted_at') or '')) if key else None
        return found[1] if found else ''
    index = 0
    while index < len(lines):
        if tables.RULE.match(lines[index]) and index and tables.ROW.match(lines[index - 1]) and tables.notice_columns(tables.cells(lines[index - 1])):
            end = index + 1
            while end < len(lines) and tables.ROW.match(lines[end]):
                end += 1
            rows = lines[index + 1:end]
            dated = sorted((row for row in rows if posted(row)), key=posted, reverse=True)      # sorted 는 같은 날짜끼리 쓴 차례를 지킨다
            lines[index + 1:end] = dated + [row for row in rows if not posted(row)]
            index = end
        index += 1
    return '\n'.join(lines)


_COUNT_WORDS = (('대화', r'대화에서\s*찾던(?:\s*공고)?'), ('마감', r'이번\s*주\s*마감'), ('새 공고', r'새\s*공고'),
                ('접수 중', r'지금\s*신청(?:할\s*수\s*있는(?:\s*공고)?|\s*가능)?'), ('예정', r'접수\s*예정'))


def _filter_rows(answer: str, keep: Callable[[list[str], dict[str, Any]], bool]) -> tuple[str, int]:
    """공고 표(머리글에 공고명과 마감이 있는 표)의 줄 가운데 keep(칸, 칸 자리)이 거짓인 줄을 지운다. 줄이 다 빠진 표는 "없음" 한 줄로.
    (고친 글, 지운 줄 수)를 돌려준다."""
    lines = (answer or '').split('\n')
    dropped = 0
    index = 0
    while index < len(lines):
        columns = (tables.notice_columns(tables.cells(lines[index - 1]))
                   if tables.RULE.match(lines[index]) and index and tables.ROW.match(lines[index - 1]) else None)
        if columns:
            end = index + 1
            while end < len(lines) and tables.ROW.match(lines[end]):
                end += 1
            kept = [row for row in lines[index + 1:end] if keep(tables.cells(row), columns)]
            dropped += end - index - 1 - len(kept)
            if kept:
                lines[index + 1:end] = kept
                index += 1 + len(kept)
            else:                                        # 표가 비었다: 머리글·구분 줄까지 "없음" 한 줄로
                lines[index - 1:end] = ['없음']             # 다음에 볼 줄은 그대로 index 자리
            continue
        index += 1
    return '\n'.join(lines), dropped


def one_section_each(answer: str, sources: list[dict[str, Any]]) -> str:
    """한 공고는 한 부분에만: 앞 부분(새 공고 > 이번 주 마감 > 지금 신청할 수 있는 공고)에 이미 실은 공고의 줄을 뒤 표에서 지운다.
    실측(프롬프트 정리 뒤): 같은 공고를 "이번 주 마감"과 "새 공고"에 거듭 싣고 둘째 줄을 "(위와 동일)"로 채웠다(3번에 1번).
    줄이 다 빠진 표는 "없음"으로 바꾸고, 지운 줄이 있으면 첫 줄 요점의 부분별 건수를 표의 줄 수로 다시 적는다."""
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    seen: set[str] = set()

    def keep(cells: list[str], columns: dict[str, Any]) -> bool:
        found = daily_money.NOTICE_IDS.search(str((_row_source(cells, items) or {}).get('url') or ''))
        name = 'name:' + re.sub(r'\[\d{1,3}\]|\s+', '', cells[0] if cells else '')
        # 공고 번호를 알면 번호로, 모르면 이름으로 가린다(이름이 같아도 번호가 다르면 다른 공고)
        if (found[0] if found else name) in seen:
            return False
        seen.update({name} | ({found[0]} if found else set()))
        return True
    text, dropped = _filter_rows(answer, keep)
    return recount(text) if dropped else answer


_REFUSED = re.compile(r'^[\s*_]*불가(?![가-힣])')


def drop_impossible(answer: str) -> str:
    """내 조건이 "불가"인 공고 줄을 데일리 보고에서 뺀다. 보고 지시는 불가인 공고를 빼라고 하는데, 실측(12-09, xhigh)에서
    다섯 번 가운데 네 번 불가 줄이 남았다(접수 예정·새 공고·대화에서 찾던 공고). 코드가 판정을 낮춘 줄(fix_report)은 이미 확인 필요다."""
    def keep(cells: list[str], columns: dict[str, Any]) -> bool:
        at = columns.get('verdict')
        return at is None or at >= len(cells) or not _REFUSED.match(cells[at])
    text, dropped = _filter_rows(answer, keep)
    return recount(text) if dropped else answer


def refresh_summary(text: str) -> str:
    """요점 줄을 마지막 모양의 보고에 맞춘다. 코드가 만든 요점("새 공고 2건 · 지금 신청할 수 있는 공고 5건")이면 새로 만들고(접수 예정으로 옮기며
    생긴 부분도 들어가게. 코드 검토 12-09: 표는 12줄인데 요점 합은 11건), 모델이 쓴 문장이면 건수만 고친다(recount)."""
    lines = text.split('\n')
    head = next((at for at, line in enumerate(lines) if line.strip()), None)
    if head is None or lines[head].lstrip().startswith(('|', '**', '#')):
        return text
    line = lines[head].strip()
    if line == '오늘 실을 공고 없음' or all(re.fullmatch(r'[가-힣 ]+ \d+건', part.strip()) for part in line.split('·')):
        lines[head] = rows.summary(text)
        return '\n'.join(lines)
    return recount(text)


def recount(text: str) -> str:
    """첫 줄 요점의 부분별 건수("새 공고 3건")를 지금 보고의 건수(tally: 표의 줄 + "그 밖에 N건")로 다시 적는다."""
    lines = text.split('\n')
    counts = tasks.tally(text)
    head = next((at for at, line in enumerate(lines) if line.strip()), None)
    if head is not None and not lines[head].lstrip().startswith('|'):
        line = lines[head]
        for key, words in _COUNT_WORDS:
            if key in counts:
                line = re.sub(rf'({words})\s*\d+\s*건', lambda match: f'{match[1]} {counts[key]}건', line)
        # 실측(12-09): 줄을 뺀 뒤에도 "표에 총 11건"이 남았다(실제 9건). 표 전체 건수를 말한 대목도 다시 센다
        line = re.sub(r'(표에\s*(?:실은\s*(?:공고\s*)?)?(?:총\s*)?)\d+\s*건', lambda match: f'{match[1]}{sum(counts.values())}건', line)
        lines[head] = line
    return '\n'.join(lines)


# ── 데일리 보고의 "그 밖에 N건"과 전체 목록 ──
# 메일은 부분마다 7건까지만 카드로 싣고, 나머지는 "그 밖에 N건: [12] [15]"처럼 번호로만 적게 한다. 그 번호들로 전체 목록(웹 페이지·엑셀)을 만든다.
REST_COLUMNS = ('부분', '공고명', '지역', '접수 시작', '신청 마감', '사업 내용', '지원 금액', '준비할 것', '내 조건', '찾던 이유', '공고 주소')


def _key_of(item: dict[str, Any] | None, cells: list[str] | None = None) -> str:
    """공고 하나를 가리는 열쇠: 공고 번호, 없으면 주소, 그것도 없으면 공고명."""
    url = str((item or {}).get('url') or '')
    found = daily_money.NOTICE_IDS.search(url)
    if found:
        return found[0]
    if url:
        return 'url:' + url
    return 'name:' + re.sub(r'\[\d{1,3}\]|\s+', '', (cells or [''])[0])


def _layout(lines: list[str]) -> list[dict[str, Any]]:
    """보고의 공고 표들: [{section, head: 머리글 줄 자리, start: 첫 줄 자리, end: 끝 다음 자리, header: 칸 이름}]."""
    found, section, index = [], '', 0
    while index < len(lines):
        stripped = lines[index].strip()
        heading = tasks._SECTION.match(stripped) if (stripped.startswith('#') or (stripped.startswith('**') and stripped.endswith('**'))) else None
        if heading:
            section = tables.section_key(heading.group(1))
        elif tables.RULE.match(lines[index]) and index and tables.ROW.match(lines[index - 1]) and tables.notice_columns(tables.cells(lines[index - 1])):
            end = index + 1
            while end < len(lines) and tables.ROW.match(lines[end]):
                end += 1
            found.append({'section': section, 'head': index - 1, 'start': index + 1, 'end': end, 'header': tables.cells(lines[index - 1])})
            index = end
            continue
        index += 1
    return found


_HARD_MISMATCH = frozenset({'region', 'applicant', 'founded', 'employees', 'revenue'})
_OPEN_PLACE = re.compile(r'전국|지역\s*(?:제한\s*)?없음|국내\s*(?:기업|중소)')


def _rest_impossible(item: dict[str, Any], excerpt: dict[str, Any] | None, company: dict[str, Any] | None, today: date) -> bool:
    """그 밖에 N건의 공고가 내 정보와 확실히 어긋나는지(LLM 없이 글자 대조만)."""
    if not company or not any(company.get(key) not in ('', None, []) for key in interests.FACTS):
        return False
    valid = excerpt if isinstance(excerpt, dict) and not excerpt.get('error') else None
    eligibility = ' '.join(str(part) for part in (valid or {}).get('eligibility') or [] if isinstance(part, str)) if valid else ''
    checks = matching.check(eligibility, company, today) if eligibility else []
    if any(key in _HARD_MISMATCH and status == 'no' for key, status, _ in checks):
        return True
    if any(key == 'region' for key, _, _ in checks) or _OPEN_PLACE.search(eligibility):
        return False
    place = str((valid or {}).get('region') or tables.source_fact(item, '지역') or '').strip()
    if not place or any(word in place for word in ('전국', '지정 없음', '기타')):
        return False
    return any(key == 'region' and status == 'no' for key, status, _ in matching.check(f'{place} 소재', company, today))


def fix_rest(answer: str, sources: list[dict[str, Any]], day: str,
             company: dict[str, Any] | None = None, excerpts: dict[str, dict[str, Any]] | None = None) -> str:
    """"그 밖에 N건" 줄을 그 줄에 적힌 출처 번호로 맞춘다: 표에 이미 실은 공고, 앞의 "그 밖에"에 있던 공고, 출처가 아닌 번호,
    마감이 지난 공고, 내 정보와 확실히 어긋나는(불가) 공고는 빼고 N 을 남은 번호 수로 고친다. 남은 번호가 없으면 줄을 지운다(근거 없는 건수를 메일에 싣지 않는다)."""
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    lines = (answer or '').split('\n')
    if not any(tables.REST_LINE.match(line) for line in lines):
        return answer
    try:
        today = date.fromisoformat(tables.day_of(day))
    except ValueError:
        today = date.today()
    shown = {_key_of(_row_source(tables.cells(row), items), tables.cells(row)) for table in _layout(lines) for row in lines[table['start']:table['end']]}
    used: set[str] = set()
    out = []
    for line in lines:
        if not tables.REST_LINE.match(line):
            out.append(line)
            continue
        keep = []
        for number in tables.cited_in_order(line):
            item = items.get(number)
            if not item or not item.get('url'):
                continue
            key = _key_of(item)
            end = tables.source_window(item)[1]
            if key in shown or key in used or (end and end < day) or _rest_impossible(item, (excerpts or {}).get(key), company, today):
                continue
            used.add(key)
            keep.append(number)
        if keep:
            out.append(f'그 밖에 {len(keep)}건: ' + ' '.join(f'[{number}]' for number in keep))
    return recount('\n'.join(out))


def move_upcoming(answer: str, sources: list[dict[str, Any]], day: str) -> str:
    """"지금 신청할 수 있는 공고" 표에 실린, 신청 시작일이 오늘 뒤인 공고를 "접수 예정" 표로 옮긴다(없으면 만든다).
    모델이 아직 시작하지 않은 공고를 접수 중으로 적는 일이 실측돼, 코드가 출처의 신청 시작일로 가린다."""
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    lines = (answer or '').split('\n')
    found = _layout(lines)
    moving: list[tuple[list[str], list[str]]] = []          # (머리글, 줄의 칸들)
    for table in reversed([table for table in found if table['section'] == '접수 중']):
        kept = []
        for row in lines[table['start']:table['end']]:
            cells = tables.cells(row)
            start = tables.source_window(_row_source(cells, items))[0]
            if start and start > day:
                moving.insert(0, (table['header'], cells))
            else:
                kept.append(row)
        if len(kept) != table['end'] - table['start']:
            lines[table['head']:table['end']] = ([lines[table['head']], lines[table['head'] + 1], *kept] if kept else ['없음'])
    if not moving:
        return answer
    target = next((table for table in _layout(lines) if table['section'] == '예정'), None)
    header = target['header'] if target else moving[0][0]

    def fitted(source_header: list[str], cells: list[str]) -> str:
        values = {re.sub(r'\s+', '', name): value for name, value in zip(source_header, cells)}
        return '| ' + ' | '.join(values.get(re.sub(r'\s+', '', name), '') for name in header) + ' |'
    rows = [fitted(source_header, cells) for source_header, cells in moving]
    if target:
        lines[target['end']:target['end']] = rows
        return recount('\n'.join(lines))
    table = ['| ' + ' | '.join(header) + ' |', '|' + '---|' * len(header), *rows]
    section, at = '', None
    for index, line in enumerate(lines):                    # 접수 예정 부분이 "없음"으로 있으면 그 자리에, 없으면 챙길 일 앞(없으면 끝)에
        stripped = line.strip()
        heading = tasks._SECTION.match(stripped) if (stripped.startswith('#') or (stripped.startswith('**') and stripped.endswith('**'))) else None
        if heading:
            section = tables.section_key(heading.group(1))
            if section == '' and at is None and '챙길' in heading.group(1):
                lines[index:index] = ['**접수 예정**', *table, '']
                return recount('\n'.join(lines))
        elif section == '예정' and stripped.strip('-* ') in ('없음', '없습니다'):
            lines[index:index + 1] = table
            return recount('\n'.join(lines))
    lines += ['', '**접수 예정**', *table]
    return recount('\n'.join(lines))


def _rest_row(item: dict[str, Any], number: int, header: list[str]) -> str:
    columns = tables.notice_columns(header) or {}
    cells = [''] * len(header)
    cells[columns['title']] = f'{" ".join(str(item.get("title") or "").split())} [{number}]'.replace('|', '/')
    if columns.get('region') is not None:
        cells[columns['region']] = tables.source_fact(item, '지역').replace('|', '/')
    cells[columns['due']] = tables.source_window(item)[1]
    return '| ' + ' | '.join(cells) + ' |'


def expand(answer: str, sources: list[dict[str, Any]]) -> str:
    """전체 목록: "그 밖에 N건: [번호]…" 줄을 그 번호의 공고 줄(공고명·지역·마감만, 출처에 있는 그대로)로 바꿔 바로 위 표에 잇는다.
    위에 같은 부분의 표가 없으면 표를 새로 만든다."""
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    lines = (answer or '').split('\n')
    if not any(tables.REST_LINE.match(line) for line in lines):
        return answer
    out: list[str] = []
    section, last = '', None                                # last: 지금 부분의 마지막 공고 표 {header, end(out 의 자리)}
    index = 0
    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        heading = tasks._SECTION.match(stripped) if (stripped.startswith('#') or (stripped.startswith('**') and stripped.endswith('**'))) else None
        if heading:
            section, last = tables.section_key(heading.group(1)), None
        elif tables.RULE.match(line) and index and tables.ROW.match(lines[index - 1]) and tables.notice_columns(tables.cells(lines[index - 1])):
            end = index + 1
            while end < len(lines) and tables.ROW.match(lines[end]):
                end += 1
            out += lines[index:end]
            last = {'header': tables.cells(lines[index - 1]), 'end': len(out)}
            index = end
            continue
        elif tables.REST_LINE.match(line):
            header = last['header'] if last else list(tasks.NOTICE_COLUMNS)
            rows = [_rest_row(items[number], number, header) for number in tables.cited_in_order(line) if number in items]
            if last:
                out[last['end']:last['end']] = rows
                last['end'] += len(rows)
            elif rows:
                if out and out[-1].strip().strip('-* ') in ('없음', '없습니다'):
                    out.pop()
                out += [tasks.NOTICE_HEADER, '|' + '---|' * len(tasks.NOTICE_COLUMNS), *rows]
                last = {'header': header, 'end': len(out)}
            index += 1
            continue
        out.append(line)
        index += 1
    return '\n'.join(out)


# 이유 칸의 날짜("12-05", "12월 5일"). "AI 바우처 3.0"처럼 점으로 쓴 판 번호는 날짜로 읽지 않는다(코드 검토 12-09)
_MONTH_DAY = re.compile(r'(?<![\d.])(\d{1,2})[-/](\d{1,2})(?![\d.])|(\d{1,2})\s*월\s*(\d{1,2})\s*일')


_SHOWN_CLAIM = re.compile(r'답(?:변)?\s*(?:에|에서)\s*(?:실린|실렸|나온|나왔|있던|소개|안내|추천)|대화\s*답|(?:안내|소개|추천)(?:한|했던|드린)\s*공고')


def check_reasons(answer: str, sources: list[dict[str, Any]], recent: dict[str, Any] | None) -> str:
    """"대화에서 찾던 공고" 표의 "찾던 이유" 칸을 대화 기록과 맞춘다. 대화 기록에 없는 날짜를 댄 이유는 지운다. 대화 답에 실렸다고
    했는데 실제로는 실리지 않은 공고는(실측: 6줄 가운데 5줄이 "12-05 대화 답에 실린 공고"였지만 실제로 실린 것은 1건) 그날의
    질문을 이유로 바꾼다(그날 질문이 없으면 지운다). 대화 답에 실렸던 공고(recent 의 notices)는 이유가 비면
    "MM-DD 대화 답에 실린 공고"로 채운다(코드가 아는 사실만)."""
    recent = recent or {}
    days = {entry.get('day') for entry in [*(recent.get('questions') or []), *(recent.get('notices') or [])] if entry.get('day')}
    shown = {entry['n']: entry for entry in recent.get('notices') or [] if 'n' in entry}
    asked: dict[str, str] = {}
    for entry in recent.get('questions') or []:
        asked.setdefault(entry.get('day') or '', ' '.join(str(entry.get('question') or '').split()))
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    lines = (answer or '').split('\n')
    for table in _layout(lines):
        at = next((at for at, name in enumerate(table['header']) if '찾던' in name), None)
        if table['section'] != '대화' or at is None:
            continue
        for index in range(table['start'], table['end']):
            cells = tables.cells(lines[index])
            if at >= len(cells):
                continue
            named = {f'{int(a or c):02d}-{int(b or d):02d}' for a, b, c, d in _MONTH_DAY.findall(cells[at])
                     if 1 <= int(a or c) <= 12 and 1 <= int(b or d) <= 31}
            reason = cells[at] if named <= days and cells[at].strip(' -—–') else ''      # "-"는 빈 칸(_row 가 비운 자리에 쓴다)
            item = _row_source(cells, items)
            seen = shown.get((item or {}).get('n'))
            if reason and not seen and _SHOWN_CLAIM.search(reason):
                day = next((value for value in sorted(named) if asked.get(value)), '')
                question = asked.get(day, '')
                reason = f'{day} "{question[:30] + ("…" if len(question) > 30 else "")}" 질문' if question else ''
            if not reason.strip() and seen:
                reason = f'{seen["day"]} 대화 답에 실린 공고'
            if reason != cells[at]:
                cells[at] = reason
                lines[index] = '| ' + ' | '.join(cells) + ' |'
    return '\n'.join(lines)


def mail_text(answer: str) -> str:
    """메일에 싣는 보고: "그 밖에 N건: [번호]…"의 번호를 뗀다(그 공고들은 메일 끝의 전체 목록에 있다)."""
    return '\n'.join(f'그 밖에 {found[1]}건' if (found := tables.REST_LINE.match(line)) else line for line in (answer or '').split('\n'))


def has_rest(answer: str) -> bool:
    return any(tables.REST_LINE.match(line) for line in (answer or '').split('\n'))


def full_rows(answer: str, sources: list[dict[str, Any]]) -> list[list[str]]:
    """전체 목록의 엑셀 줄(REST_COLUMNS 차례): 보고의 공고 표와 "그 밖에" 공고 모두. 출처 번호는 떼고 공고 주소를 칸으로 둔다."""
    items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
    names = dict(tasks.SECTIONS)
    lines = expand(answer, sources).split('\n')
    rows = []
    for table in _layout(lines):
        columns = tables.notice_columns(table['header']) or {}
        reason_at = next((at for at, name in enumerate(table['header']) if '찾던' in name or '이유' in name), None)
        for row in lines[table['start']:table['end']]:
            cells = tables.cells(row)
            item = _row_source(cells, items) or {}

            def cell(at: int | None) -> str:
                return re.sub(r'\s*\[\d{1,3}(?:\s*,\s*\d{1,3})*\]', '', cells[at]).strip() if at is not None and at < len(cells) else ''
            rows.append([names.get(table['section'], ''), cell(columns.get('title')), cell(columns.get('region')),
                         tables.source_window(item)[0], cell(columns.get('due')), cell(columns.get('summary')), cell(columns.get('money')),
                         cell(columns.get('prepare')), cell(columns.get('verdict')), cell(reason_at), str(item.get('url') or '')])
    return rows


async def settle_report(answer: str, sources: list[dict[str, Any]], local: Any, day: str, llm: Any = None, topics: list[str] | None = None) -> str:
    """데일리 보고를 내보내기 전에 공고 표를 원자료와 맞춘다(fix_report). 내 정보는 local.profile(interests.profile_state)로,
    발췌는 local.hub 의 자료 서버에서 직접 받는다. llm 을 주면 지원 금액 칸을 공고마다 공고문 전체로 다시 쓴다(notice_money).
    에이전트가 고르기만 한 글(rows.is_selection)이면 공고마다 칸을 따로 써서 표를 조립한 뒤(rows.build) 같은 검사를 거친다."""
    answer = trim_references(trim_preamble(answer))
    missing, company = interests.profile_state(local)
    if rows.is_selection(answer):
        answer, excerpts, money = await rows.build(answer, sources, local, day, llm, topics)
    else:
        if '|' not in (answer or ''):
            return answer
        hub = getattr(local, 'hub', None)
        excerpts = await daily_money.notice_excerpts(hub, report_notices(answer, sources))
        money = await daily_money.notice_money(llm, hub, excerpts, (company or {}).get('applicant') or '')
        if company and any(company.get(key) not in ('', None, []) for key in interests.FACTS) and has_rest(answer):
            items = {item['n']: item for item in sources if isinstance(item, dict) and 'n' in item}
            rest_ids = list(dict.fromkeys(
                key for line in answer.split('\n') if tables.REST_LINE.match(line)
                for number in tables.cited_in_order(line)
                if (item := items.get(number)) and (found := daily_money.NOTICE_IDS.search(str(item.get('url') or '')))
                and (key := found[0]) not in excerpts))
            if rest_ids:
                excerpts = {**excerpts, **await daily_money.notice_excerpts(hub, rest_ids)}
    settled = one_section_each(drop_impossible(fix_report(answer, sources, day, missing, company, excerpts, money)[0]), sources)
    report = refresh_summary(newest_first(fix_rest(move_upcoming(settled, sources, day), sources, day, company=company, excerpts=excerpts), sources, excerpts))
    try:
        today = date.fromisoformat(tables.day_of(day))
    except ValueError:
        today = date.today()
    return conditions.fix_start_words(conditions.fix_weekdays(report, today), today)

