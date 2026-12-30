"""표의 "내 조건" 판정 칸을 내 정보와 기계적으로 맞춘다.

모르는 사실로 "가능"이라 적었거나, 코드가 확인한 사실과 어긋나게 적힌 판정 줄을 바로잡는다(fix_judgements).
내 정보에 칸이 없는 요건(품목허가·성장률 등)을 "미입력"이라 쓴 말은 "미확인"으로 바꾼다(unfield).
채팅 답(agent), 데일리 보고(daily_report), 엑셀 내보내기(localtools)가 함께 쓴다.
"""
from __future__ import annotations

from datetime import date
import re
from typing import Any

from . import interests, matching, tables

_REGION_WORDS = '|'.join(interests.REGIONS)
_POSSIBLE = re.compile(r'^[\s*_]*가능(?![가-힣])')
_IMPOSSIBLE = re.compile(r'^[\s*_]*불가(?![가-힣])')
_PENDING = re.compile(r'확인\s*(?:이\s*)?(?:필요|요망)|확인해야|여부\s*(?:는\s*|가\s*)?(?:확인|미확인|불분명|모름)|미확인|불분명')      # 이유에 남은 확인할 것
_CITES_AGE = re.compile(r'업력|창업|설립|\d+\s*년')
# 불가의 이유가 "내 정보에 없다"는 것뿐인가: 비었거나(미입력·정보 없음), 내 정보에 칸이 없는 요건(허가·실적·시설 등)이 없다고 짐작했다
_NOT_KNOWN = re.compile(r'미입력|(?:정보|기재)\s*(?:가|이)?\s*없|확인되지\s*않|알\s*수\s*없|불명|모름|미확인')
# 신청 주체가 다르다는 이유(병원·대학·연구기관만, 기업은 해당 없음): 기업 형태는 내 정보로 아는 것이라 "불가"를 그대로 둔다
# (코드 검토 12-09: "임상시험 실시기관(병원)만 신청 가능, 기업은 해당 없음"을 "확인 필요 — 임상 보유 여부"로 낮췄다)
_KIND_MISMATCH = re.compile(r'(?:병원|의료\s*기관|대학|연구\s*기관|공공\s*기관|비영리|협회|단체|조합|지자체|개인|예비\s*창업자|학생|교원|연구자)'
                            r'(?:\([^)]*\))?\s*(?:만|에\s*한함|으로\s*한정|대상)|기업은\s*(?:해당\s*(?:이\s*)?없|대상\s*(?:이\s*)?아니|신청\s*(?:할\s*수\s*없|불가))')
_OUTSIDE_PROFILE = re.compile(r'허가|인허가|승인|실적|경험|시설|장비|면허|등록증|지정서|임상|수상|자격증')
_ABSENT = re.compile(r'미비|미보유|없음|없어|없고|없으며|없는|없다|보유하지\s*않|뿐(?:이|이라|임|으로)?')


_GROWTH = re.compile(r'증가율|성장률|성장성|연평균|증가\s*(?:여부|추이)|추이')
_GROWTH_MISSING = re.compile(r'((?:증가율|성장률|성장성|연평균)[^|,—]{0,20}?)\s*미입력')     # "성장성(매출·고용 증가율) 미입력"(여부 없이)
# 판정 칸의 앞 절("국내 소재 법인은 충족하나")을 떼는 말끝. 가·이는 명사 끝(품목허가)과 겹쳐 넣지 않는다
_CLAUSE_END = re.compile(r'(?:나|며|고|면|서|지만|는데|은|는|을|를|에서|으로|로서|도|만)$')
_UNFIELD = re.compile(r'([^,·(—]{0,30}?)\s*(여부|해당\s*여부)\s*(?:는|은|가|이)?\s*미입력')


def _subject(text: str) -> str:
    """"…, 국내 소재 법인은 충족하나 의료기기 품목허가 보유" → "의료기기 품목허가 보유"(여부 바로 앞의 말, 네 낱말까지)."""
    kept: list[str] = []
    for word in reversed(text.split()):
        if kept and _CLAUSE_END.search(word):
            break
        kept.insert(0, word)
        if len(kept) == 4:
            break
    return ' '.join(kept)


def _unfield(cell: str) -> str:
    """"○○ 여부 미입력"인데 ○○ 가 내 정보의 칸이 아니면(의료기기 품목허가, 신산업 분야 등) "미확인"으로 바꾼다. "미입력"은 사용자가 채울 수 있는
    칸이 비었다는 뜻이라, 칸이 없는 것에 쓰면 사실과 다르다(12-09 실측: "의료기기 품목허가 보유 여부 미입력")."""
    def repair(found: re.Match) -> str:
        subject = _subject(found[1])                     # 실측(12-09): 앞 절의 "국내 소재"를 보고 품목허가의 미입력을 남겼다
        if _GROWTH.search(subject):                      # 증가율·성장성은 내 정보 칸이 아니다(매출이란 말이 들어 있어도. 내 정보는 지금 값만)
            return f'{found[1]} {found[2]} 미확인' if found[1].strip() else f' {found[2]} 미확인'
        if (any(re.search(words, subject) for words in interests._STALE_WORDS.values())
                or re.search(interests.PRODUCT.split('·')[0], subject)
                or any(pattern.search(subject) for pattern in interests._NEEDS.values())):     # "중소기업 여부", "창업 7년 이내 여부", "강원 소재 여부"도 내 정보 칸이다
            return found[0]
        return f'{found[1]} {found[2]} 미확인' if found[1].strip() else f' {found[2]} 미확인'
    return _GROWTH_MISSING.sub(lambda found: f'{found[1]} 미확인', _UNFIELD.sub(repair, cell))


unfield = _unfield


def _unknown_reason(reason: str) -> str:
    """내 정보에 칸이 없는 요건을 "없다"고 한 이유는 "○○ 보유 여부"로 바꾼다(없다고 단정하지 않는다). 비어 있다는 이유는 그대로."""
    candidates = [] if _NOT_KNOWN.search(reason) else [*_OUTSIDE_PROFILE.finditer(reason)]
    if not candidates:
        return reason
    # 앞말이 붙은 낱말("품목허가")을 먼저 고른다. 없으면 마지막 것("의료기기 허가 서류 미비"의 허가).
    # (12-09: "의료기기 품목허가 보유 기업만, 허가 없음"에서 뒤의 "허가"를 골라 "보유 기업만, 허가 보유 여부"가 됐다)
    found = next((match for match in candidates if match.start() and re.match(r'[가-힣A-Za-z]', reason[match.start() - 1])), candidates[-1])
    before = reason[:found.start()]
    glued = re.search(r'[가-힣A-Za-z]*$', before)[0]               # 낱말에 붙은 앞말("품목허가"의 품목)
    kept: list[str] = []
    for word in reversed(before[:len(before) - len(glued)].split()[-2:]):      # 그 앞의 명사 두 개까지("공공기관 납품 실적")
        if re.search(r'(?:라|고|며|서|면|뿐|은|는|이|가|을|를|에|의|로|도|만|[,.;:)\]])$', word):
            break
        kept.insert(0, word)
    return ' '.join([*kept, glued + found[0]]) + ' 보유 여부'


def _unknowable(reason: str) -> bool:
    if _KIND_MISMATCH.search(reason):
        return False
    if _NOT_KNOWN.search(reason):
        return True
    return bool(_OUTSIDE_PROFILE.search(reason) and _ABSENT.search(reason)) and not _CITES_PLACE.search(reason)


def fix_judgements(answer: str, missing: list[str] | None, company: dict[str, Any] | None = None, today: date | None = None) -> tuple[str, int]:
    """표의 "내 조건" 칸을 내 정보와 기계적으로 맞춘다. 바꾼 줄 수를 함께 돌려준다. missing 이 None 이면(내 정보를 모르는 실행) 건드리지 않는다.
    - "가능"인데 그 줄의 신청 자격이나 이유가 비어 있는 항목에 기대면 "확인 필요 — ○○ 미입력"(모르는 사실로 가능이라 하지 않는다).
    - 공고가 제품·기술을 정해 두었는데(의료기기 제조기업 등) 주력 제품·기술이 비어 있으면 "가능"을 "확인 필요 — 주력 제품·기술 미입력"으로.
    - 업력 조건은 설립일로 셈해 본다: 조건을 못 채우는데 "가능"이거나, 채우는데 업력을 이유로 "불가"라 했으면 "확인 필요"로 낮추고 셈한 업력을 적는다
      (실측: 업력 4년 9개월인데 "불가 — 창업 7년 미만(업력 4년 9개월)"). 코드는 가능·불가를 단정하지 않는다(다른 조건은 모른다)."""
    if missing is None or '|' not in (answer or ''):
        return answer, 0
    founded = (company or {}).get('founded') or ''
    lines, fixed = (answer or '').split('\n'), 0
    judge = need = -1
    for index, line in enumerate(lines):
        if tables.RULE.match(line) and index and tables.ROW.match(lines[index - 1]):
            header = tables.cells(lines[index - 1])
            judge = next((at for at, cell in enumerate(header) if re.search(r'내\s*(?:정보|조건)', cell)), -1)
            need = next((at for at, cell in enumerate(header) if re.search(r'자격|신청\s*주체|지원\s*대상', cell)), -1)
            continue
        if not tables.ROW.match(line):                          # 표가 끝났다
            judge = need = -1
            continue
        if judge < 0:
            continue
        cells = tables.cells(line)
        if judge >= len(cells):
            continue
        requirement = cells[need] if 0 <= need < len(cells) else ''
        possible, impossible = bool(_POSSIBLE.match(cells[judge])), bool(_IMPOSSIBLE.match(cells[judge]))
        if possible and _PENDING.search(cells[judge].partition('—')[2]):
            # 14라운드 실측: "가능 — …, 의료기기 품목허가 보유 여부 확인 필요". 확인할 것이 남았으면 가능이 아니다(이유는 그대로 두고 판정만 낮춘다)
            cells[judge] = '확인 필요 — ' + cells[judge].partition('—')[2].strip()
            indent = line[:len(line) - len(line.lstrip())]
            lines[index] = line = indent + '| ' + ' | '.join(cells) + ' |'
            fixed += 1
            possible = False
        stale = _MISSING.search(cells[judge])
        if stale and _GROWTH.search(stale[1]):           # "매출·고용 증가율 미입력": 내 정보에는 지금 값만 있다 → 대조로 바꾸지 않는다(아래 _unfield 가 미확인으로)
            stale = None
        if stale and company:                            # "○○ 미입력"이라 했는데 내 정보에 있다(그 차례에 update_profile 로 저장한 것 등)
            named = [key for key in interests.FACTS if re.search(interests._STALE_WORDS[key], stale[1])]
            known, still = [key for key in named if key not in missing], [interests.FACTS[key] for key in named if key in missing]
            if known:
                cells[judge] = '확인 필요 — ' + ', '.join([*(f'{interests.FACTS[key]}({interests._value(company, key, today)}) 대조' for key in known),
                                                         *([f'{"·".join(still)} 미입력'] if still else [])])
                indent = line[:len(line) - len(line.lstrip())]
                lines[index] = indent + '| ' + ' | '.join(cells) + ' |'
                fixed += 1
                continue
        unfielded = _unfield(cells[judge])
        if unfielded != cells[judge]:
            cells[judge] = unfielded
            indent = line[:len(line) - len(line.lstrip())]
            lines[index] = line = indent + '| ' + ' | '.join(cells) + ' |'
            fixed += 1
        found = matching.check(requirement, company, today) if company and requirement else []
        settled = {key for key in interests.FACTS if any(entry[0] == key for entry in found) and all(entry[1] == 'ok' for entry in found if entry[0] == key)}
        if not possible and not impossible:
            relaxed = _relax(cells[judge], found, settled, company)
            if relaxed is None:
                continue
            cells[judge] = relaxed
            indent = line[:len(line) - len(line.lstrip())]
            lines[index] = indent + '| ' + ' | '.join(cells) + ' |'
            fixed += 1
            continue
        lacking = interests.unknown_needs(cells[judge] + ' ' + requirement, missing) if possible else []
        meets = interests.age_check(requirement + ' ' + cells[judge], founded, today)
        span = interests.age_text(founded, today).split('(')[0] if founded else ''
        against = [label for _, verdict, label in found if verdict == 'no']
        place = next((label for key, verdict, label in found if key == 'region' and verdict == 'ok'), '')
        if lacking:
            cells[judge] = f'확인 필요 — {"·".join(lacking[:3])} 미입력'
        elif possible and meets is False:
            cells[judge] = f'확인 필요 — 업력 조건 확인({span})'
        elif possible and against:                       # 코드가 맞춰 보니 어긋나는 조건이 있다(예: 대구 소재 조건인데 가능)
            cells[judge] = f'확인 필요 — {"·".join(against[:2])}'
        elif possible and company is not None and not company.get('product') and _PRODUCT_RULE.search(requirement + ' ' + cells[judge].split('—')[-1]):
            cells[judge] = f'확인 필요 — {interests.PRODUCT} 미입력'      # 제품·기술 조건인데 주력 제품·기술을 모른다(실측: 의료기기·슬립테크 조건)
        elif impossible and not against and _unknowable(cells[judge].partition('—')[2]):
            # 실측(12-09): "불가 — 보유 인증이 벤처기업뿐이라 의료기기 허가 서류 미비". 품목허가는 내 정보에 없는 항목이라 없다고 단정할 수 없다
            cells[judge] = '확인 필요 — ' + _unknown_reason(cells[judge].partition('—')[2].strip())
        elif impossible and _BONUS.search(cells[judge].split('—')[-1]) and not _LIMITED.search(cells[judge].split('—')[-1]):
            # 실측: "충청권 소재 가점"인데 "불가 — 충청권 소재 우대(강원 소재)". 우대·가점은 신청을 막지 않는다
            cells[judge] = '확인 필요 — 지역·조건 우대(가점)는 신청 제한이 아님, 다른 자격 확인'
        elif (impossible and meets is True and not against and _CITES_AGE.search(cells[judge].split('—')[-1])
              and not (_CITES_PLACE.search(cells[judge].split('—')[-1]) and not place)):
            # 이유가 지역도 말하는데 코드가 지역 충족을 확인하지 못했으면 두지 않는다(실측 12-09: 신청 자격 칸이 없는 데일리 표에서
            # "불가 — 창원 소재·창업 7년 이내 기업만, 대구 소재"를 업력만 보고 "확인 필요"로 낮춰 불가 공고가 보고에 남았다)
            # 다른 조건이 어긋나 불가인 줄(실측: "대구 소재 … 창업 7년 이내"인데 업력만 보고 낮췄다)은 건드리지 않는다
            cells[judge] = f'확인 필요 — 업력 조건은 충족({span}), 다른 자격 확인'
        elif impossible and place and _CITES_PLACE.search(cells[judge].split('—')[-1]) and not against:
            cells[judge] = f'확인 필요 — {place}, 다른 자격 확인'
        else:
            continue
        indent = line[:len(line) - len(line.lstrip())]
        lines[index] = indent + '| ' + ' | '.join(cells) + ' |'
        fixed += 1
    return '\n'.join(lines), fixed


_STAGE_WORDS = {word for name, words in interests.TAXONOMY if name in dict(interests.TAG_GROUPS)['사업 단계'] for word in (name, *words)}
_PRODUCT_WORDS = sorted({word for name, words in interests.TAXONOMY for word in (name, *words) if word not in _STAGE_WORDS} | {'슬립테크', '푸드테크', '의료로봇', '디지털치료제'},
                        key=len, reverse=True)
# 공고가 대상 기업의 제품·기술을 정해 둔 조건(예: "의료기기 제조기업", "슬립테크 기업", "로봇 개발 업체"). 주력 제품·기술을 모르면 "가능"이라 쓸 수 없다
_PRODUCT_RULE = re.compile('(?:' + '|'.join(re.escape(word) for word in _PRODUCT_WORDS) + r')\s*(?:제품\s*)?(?:제조|개발|생산|서비스|솔루션|분야|관련)?\s*(?:기업|업체|스타트업)')
_BONUS = re.compile(r'우대|가점|가산')
_LIMITED = re.compile(r'대상|한정|전용|만\s|제한|소재\s*(?:기업|법인)')
_CITES_PLACE = re.compile(rf'소재|지역|관내|본사|주소|{_REGION_WORDS}')
# 판정 칸의 이유 한 조각이 어느 항목을 말하는지(interests._FACT_WORDS 에 인증·소재지의 다른 말을 더한 것)
_PART_WORDS = {**interests._FACT_WORDS, 'region': rf'소재|지역|관내|본사|주소|{_REGION_WORDS}', 'certs': r'인증|벤처|이노비즈|메인비즈|연구소|확인서',
               'applicant': r'기업\s*형태|중소\s*기업|중견|법인|기업\s*규모', 'founded': r'설립|업력|창업\s*(?:\d|기업)|\d+\s*년'}


_FILLER = re.compile(r'소재지|확인서|미확인|상시|규모|수|대상|기업|업체|소재|확인|필요|여부|요건|조건|충족|해당|기준|보유|이어야|여야|만|및|등|내|함|의|이|가|은|는|으로|로')


def _pieces(reason: str) -> list[str]:
    """이유 글을 괄호 밖의 [·,/] 에서 나눈다. 나눈 자리의 구분자도 조각으로 남겨, 빼고 남은 것을 원래 모양대로 다시 이을 수 있게 한다.
    실측(14라운드): 괄호 안까지 나눠 "AI 융합 의료기기(SaMD/SiMD) 제조 및 연구개발 중소기업 대상"이 "AI 융합 의료기기(SaMD·…"로 망가졌다."""
    out, depth, start = [], 0, 0
    for index, char in enumerate(reason):
        depth += char in '(（['
        depth -= char in ')）]' and depth > 0
        if depth == 0 and char in '·,/':
            out += [reason[start:index], char]
            start = index + 1
    return out + [reason[start:]]


def _only_about(piece: str, keys: set[str], extra: list[str]) -> bool:
    """조각이 그 항목(들)만 말하는가(예: "소재지", "춘천·강릉 소재", "벤처 확인서"). 그 밖의 조건(제품·업종·사업 내용 등)이 남으면 거짓."""
    rest = piece
    for word in extra:
        rest = rest.replace(word, '')
    for key in keys:
        rest = re.sub(_PART_WORDS[key], '', rest)
    rest = re.sub(r'[^가-힣A-Za-z0-9]', '', _FILLER.sub('', rest))
    return len(rest) < 2


def _relax(cell: str, found: list[tuple[str, str, str]], settled: set[str], company: dict[str, Any] | None = None) -> str | None:
    """"확인 필요"의 이유가 코드가 충족을 확인한 항목(예: 춘천 회사에 "춘천·강릉 소재" 조건의 소재지)을 미뤘으면 그 조각을 빼고 충족으로
    적는다. 가능으로 올리지는 않는다(코드가 모르는 조건이 더 있을 수 있다). 바꿀 것이 없으면 None.
    빼는 것은 그 항목만 말하는 조각뿐이다. "AI 의료기기 제조 중소기업 대상"처럼 다른 조건과 함께 적힌 조각은 모델의 글 그대로 둔다."""
    head, dash, reason = cell.partition('—')
    if not dash or not re.match(r'^[\s*_]*확인\s*필요', head) or not settled:
        return None
    named = ([place['city'] for place in (company or {}).get('places') or [] if place.get('city')]
             + [inner for _, verdict, label in found if verdict == 'ok' for inner in re.findall(r'\(([^()]*)\)', label)])
    places = [word for text in named for word in re.split(r'[,·\s]+', text) if word]
    tokens = _pieces(reason.strip())
    dropped: set[str] = set()
    for at in range(0, len(tokens), 2):
        piece = tokens[at]
        keys = {key for key, words in _PART_WORDS.items() if re.search(words, piece)}
        if keys and keys <= settled and not re.search(r'미입력|어긋|다름|불가|충족\(', piece) and _only_about(piece, keys, places):      # 충족(…): 이미 코드가 적은 것
            dropped |= keys
            tokens[at] = ''
    if not dropped:
        return None
    kept = [tokens[at].strip() for at in range(0, len(tokens), 2) if tokens[at].strip()]
    rebuilt = ''
    for at in range(0, len(tokens), 2):                  # 남은 조각을 원래 구분자로 다시 잇는다(빠진 조각 앞뒤의 구분자는 하나만)
        if tokens[at].strip():
            separator = tokens[at - 1] if at and rebuilt else ''
            rebuilt += (separator + (' ' if separator == ',' else '') if rebuilt else '') + tokens[at].strip()
    met = [label for key, verdict, label in found if key in dropped and verdict == 'ok']
    if kept:
        return f'확인 필요 — {rebuilt} · {", ".join(met)}'
    return f'확인 필요 — {", ".join(met)}, 다른 자격 공고문 확인'


_MISSING = re.compile(r'확인\s*필요\s*[—–-]\s*([^|]*?)\s*미입력')
ASK_AT = 3                                         # 표의 이만큼 줄이 같은 빈 항목 때문에 확인 필요면, 표를 내기 전에 그 항목을 묻는다


def common_gap(answer: str, missing: list[str] | None) -> tuple[str, int] | None:
    """표의 "내 조건" 칸에서 "확인 필요 — ○○ 미입력"이 가장 많은 빈 항목과 그 줄 수(ASK_AT 줄 이상일 때만). 내 정보에서 실제로 비어 있는
    항목만 센다(missing 이 None 이면 보지 않는다)."""
    if missing is None:
        return None
    names = {interests.FACTS[key] for key in missing}
    counts: dict[str, int] = {}
    for line in (answer or '').split('\n'):
        if not tables.ROW.match(line) or tables.RULE.match(line):
            continue
        found = _MISSING.search(line)
        for label in set(re.split(r'[·,\s]+', found[1])) if found else ():
            name = next((name for name in names if label and (label == name or label in name or name in label)), '')
            if name:
                counts[name] = counts.get(name, 0) + 1
    if not counts:
        return None
    name, count = max(counts.items(), key=lambda item: item[1])
    return (name, count) if count >= ASK_AT else None


def ask_note(name: str, count: int) -> str:
    """빈 항목 하나 때문에 확인 필요가 많은 표를 돌려보낼 때 붙이는 글."""
    return (f'[답을 내기 전 확인] 방금 표의 {count}개 줄이 내 정보에서 비어 있는 "{name}" 때문에 확인 필요입니다. 이 표는 내지 말고, 지금 ask_user 로 '
            f'"{name}"만 물으세요(고를 수 있는 짧은 답 몇 개와 함께, why 에는 그 항목을 따지는 공고가 몇 건인지). 답을 받으면 update_profile 로 저장한 뒤 표를 씁니다.')


__all__ = ['ASK_AT', 'unfield', 'fix_judgements', 'common_gap', 'ask_note']
