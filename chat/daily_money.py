"""데일리 보고의 공고별 금액·사업 내용·준비할 것 검증과 공고문 발췌·전체 읽기.

모델이 쓴 사업 내용·지원 금액·준비할 것 칸을 원자료(공고문 발췌 또는 공고문 전체)와 대조해
근거 없는 숫자·비율·기간·낱말을 덜어 낸다. 다른 내부 모듈은 llm 만 읽는다.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from .llm import background_gate, careful

REQUIREMENTS = 'get_history_requirements'
REQUIREMENTS_BATCH = 30


class _NoticeIds:
    """글·주소에서 공고 번호를 찾는다: 기업마당 PBLN_…, IRIS IRIS_…(IRIS 주소의 ancmId=… 도 IRIS_… 로 읽는다).
    search 는 [0] 이 공고 번호인 것(없으면 None), findall 은 공고 번호 목록을 준다."""
    _FOUND = re.compile(r'PBLN_\d{6,20}|IRIS_\d{4,10}|iris\.go\.kr/[^\s"\'<>)]*?[?&]ancmId=(\d{4,10})')

    def _id(self, match: re.Match) -> str:
        return 'IRIS_' + match[1] if match[1] else match[0]

    def search(self, text: str) -> tuple[str] | None:
        match = self._FOUND.search(text or '')
        return (self._id(match),) if match else None

    def findall(self, text: str) -> list[str]:
        return [self._id(match) for match in self._FOUND.finditer(text or '')]


NOTICE_IDS = _NoticeIds()
_PBLN = NOTICE_IDS
_UNITS = {'조': 10 ** 12, '억': 10 ** 8, '천만': 10 ** 7, '백만': 10 ** 6, '만': 10 ** 4, '천': 10 ** 3}
_MONEY = re.compile(r'(?:\d+(?:,\d{3})*(?:\.\d+)?\s*(?:조|억|천만|백만|만|천)\s*)+(?:\d+(?:,\d{3})*\s*)?원?|\d+(?:,\d{3})*\s*원')
_MONEY_PART = re.compile(r'(\d+(?:,\d{3})*(?:\.\d+)?)\s*(조|억|천만|백만|만|천)?')
_PERCENT = re.compile(r'(\d+(?:\.\d+)?)\s*%')
_AROUND = (r'(?:(?:기업|과제|업체|팀|건|개사|인|컨소시엄)당\s*|\d+\s*개\s*(?:기업|사)\s*|연간?\s*|총\s*|최대\s*|최고\s*|약\s*'
           r'|(?:정부\s*)?(?:사업비|지원금|지원\s*금액|지원\s*한도|출연금|국비)\s*[:：]?\s*)*')      # 뺄 금액 앞에 붙은 말(함께 뺀다)
_AFTER = r'(?:\s*(?:이내|이하|내외|한도|까지|수준|상당))*'


def _money(text: str) -> set[int]:
    """글에 나온 금액(원). 단위(억·만 …)나 "원"이 붙은 수만 금액으로 본다("3천" 처럼 단위가 천뿐이고 원이 없으면 뺀다)."""
    values = set()
    for found in _MONEY.finditer(text or ''):
        expression = found.group(0)
        units = _MONEY_PART.findall(expression)
        if not expression.rstrip().endswith('원') and all(unit in ('', '천') for _, unit in units):
            continue
        total = 0.0
        for number, unit in units:
            total += float(number.replace(',', '')) * _UNITS.get(unit, 1)
        values.add(round(total))
    return values


def unbacked(summary: str, backing: str) -> str:
    """사업 내용(요약)에서 근거 글(backing)에 없는 금액·비율을 뺀 글. 뺄 것이 없으면 그대로. 뺀 말이 괄호 안에 있었고 남은 말이 짧으면
    (예: "(1개사 최대 2억 원)") 괄호째 뺀다."""
    known_money, known_rate = _money(backing), {float(rate) for rate in _PERCENT.findall(backing or '')}
    text = summary
    for found in list(_MONEY.finditer(summary)):
        value = _money(found.group(0))
        if value and not value <= known_money:
            text = re.sub(_AROUND + re.escape(found.group(0).strip()) + _AFTER, '\x00', text)
    for rate in _PERCENT.findall(summary):
        if float(rate) not in known_rate:
            text = re.sub(_AROUND + re.escape(rate) + r'\s*%' + _AFTER, '\x00', text)
    if text == summary:
        return summary

    def bracket(match: re.Match) -> str:
        inside = match.group(1)
        if '\x00' not in inside:
            return match.group(0)
        rest = re.sub(r'[\x00\s,·/~-]+', ' ', inside).strip()
        return '' if len(rest.replace(' ', '')) <= 5 else f'({rest})'
    text = re.sub(r'\(([^()]*)\)', bracket, text).replace('\x00', ' ')
    text = re.sub(r',\s*\(', ' (', re.sub(r'\s+([,.)])', r'\1', re.sub(r'\s{2,}', ' ', text))).strip(' ,·')
    return text if len(re.sub(r'\W', '', text)) >= 4 else '지원 내용 공고문 확인 필요'


SUMMARY_CHARS, SUMMARY_MAX = 70, 110                       # 내용 요약: 이보다 길면 쉼표로 나뉜 앞 대목만(금액이 든 대목은 SUMMARY_MAX 까지 남긴다)
_EXCLUSION = re.compile(r'제외|불가|우선|제한|예외')


def short_summary(text: str, limit: int = SUMMARY_CHARS, money_limit: int = 0) -> str:
    """요약·이유를 짧게: 괄호 밖의 쉼표로 나눈 대목을 앞에서부터 limit 자까지 남긴다(첫 대목은 늘 남긴다). money_limit 를 주면
    금액·비율이 든 대목은 그 길이까지 남기고, 제외·우선 같은 조건 대목은 뺀다. 실측: 표 점검(RECHECK)이 빠진 조건을 요약 칸에 더해
    "…지원, 펫 영양제·간식…, 상호출자제한기업집단 제외"처럼 150자를 넘겼다(자격 조건은 내 조건 칸이 맡는다).
    글을 지어 넣지 않고 대목을 덜어 낼 뿐이라 뜻이 바뀌지 않는다. 수 안의 쉼표(16,000)에서는 나누지 않는다."""
    text = ' '.join(str(text or '').split())
    if len(text) <= limit:
        return text
    parts, depth, start = [], 0, 0
    for at, char in enumerate(text):
        depth += 1 if char in '([' else -1 if char in ')]' and depth else 0
        if char in ',;' and depth == 0 and not (text[at - 1:at].isdigit() and text[at + 1:at + 2].isdigit()):
            parts.append(text[start:at].strip())
            start = at + 1
    parts.append(text[start:].strip())
    kept = parts[0]
    for part in parts[1:]:
        priced = bool(money_limit) and bool(_money(part) or _PERCENT.search(part)) and not _EXCLUSION.search(part)
        if len(kept) + 2 + len(part) <= (money_limit if priced else limit) and not (money_limit and _EXCLUSION.search(part)):
            kept += ', ' + part
        elif not money_limit:                            # 이유는 앞에서부터 차례대로만(가운데를 건너뛰지 않는다)
            break
    return kept


DESCRIBE_CHARS, DESCRIBE_ONE, DESCRIBE_MONEY = 200, 85, 110  # 사업 내용: 두 문장을 합친 상한, 한 문장뿐일 때(옛 보고)의 길이
_SENTENCE_END = re.compile(r'(?<=[.!?。])\s+(?=\S)|(?<=[다요음함임])\.(?=\S)')


def short_description(text: str) -> str:
    """사업 내용(두 문장: 어떤 사업인지 + 받는 것)을 짧게. 문장 안에서는 자르지 않는다 — 실측(8라운드): 쉼표 대목으로 덜어 내니
    "선정 기업은 가속기·스토리지(기본 50TB), AI 개발도구"처럼 문장이 목록 가운데서 끊겼다. 첫 문장은 늘 남기고, 둘째 문장은 합쳐
    DESCRIBE_CHARS 를 넘지 않을 때만, 셋째 문장부터는 뺀다. 한 문장뿐인 옛 "내용 요약"은 예전처럼 쉼표 대목으로 줄인다.
    글을 지어 넣지 않고 덜어 낼 뿐이다. "3.5억" 같은 수 안의 점에서는 나누지 않는다."""
    text = ' '.join(str(text or '').split())
    sentences = [part.strip() for part in _SENTENCE_END.split(text) if part.strip()]
    if len(sentences) <= 1:
        return short_summary(text, DESCRIBE_ONE, DESCRIBE_MONEY)
    first = sentences[0] if sentences[0].endswith(('.', '!', '?')) else sentences[0] + '.'
    return f'{first} {sentences[1]}' if len(first) + 1 + len(sentences[1]) <= DESCRIBE_CHARS else first


# ── 지원 금액: 발췌에 적힌 금액·기간만 남기기 ───────────────────────
# 9라운드(사용자 의견 "메일에 금액도"): 단계·연차별로 얼마씩, 총 얼마인지를 따로 칸에 적는다. 모델은 금액을 더하거나 단위를 바꾸다
# 틀리기 쉬워, 발췌에 없는 금액·비율·기간·낱말이 든 항목은 통째로 뺀다. 그래서 총액도 공고에 적힌 것만 남는다(코드가 더해 만들지 않는다 —
# 다음 단계에는 일부만 올라가는 사업이 많아 더한 값은 받는 돈이 아니다). 글을 지어 넣지 않고 모델이 쓴 항목을 덜어 낼 뿐이다.
UNKNOWN_MONEY = '공고문 확인'
MONEY_ITEMS, MONEY_CHARS = 4, 170
_MONEY_SPLIT = re.compile(r'\s+[·•ㆍ]\s+|\s*;\s*|\n')
# 비율은 지원·부담에 대한 것일 때만 금액으로 친다(실측 12-02: "10개사(강원 소재 50%, 그 외 50%)"처럼 뽑는 몫의 비율이 금액 칸에 남았다)
_PRICED_RATE = re.compile(r'지원|부담|보조|분담|비용|사업비|매칭|감면|할인')
# 돈을 받지 않고 서비스·장비를 쓰는 사업은 "무상", "부담 없음"이 이 칸의 알맹이다(실측 12-03: "고성능 컴퓨터(HPC) 무상 이용 지원"이
# 금액이 없다고 "공고문 확인"이 됐다). 이 말도 낱말 검사를 거쳐 공고문에 있을 때만 남는다
_FREE = re.compile(r'무상|무료|전액|부담\s*(?:없음|없이|없는)|비용\s*없')
_COUNTED = re.compile(r'\d+(?:\.\d+)?\s*(?:개월|년\s*차|차\s*년도|년|주|일|회|개사|개\s*기업|명|단계|차)')
# 금액 앞뒤에 붙는 흔한 말(공고문에 그 글자가 없어도 뜻을 지어내지 않는다)
_MONEY_WORDS = {'최대', '최고', '이내', '이하', '내외', '한도', '까지', '상당', '수준', '약', '총', '총액', '합계', '월', '연', '연간', '매월', '매년',
                '지원', '지원금', '정부', '정부지원금', '국비', '보조금', '자부담', '부담', '기업부담', '사업비', '총사업비', '현금', '현물', '원',
                '기업당', '과제당', '업체당', '팀당', '개사당', '인당', '건당', '기업', '과제', '등', '및', '각', '또는', '부터', '협약일', '협약',
                '기간', '단계', '차', '년차', '차년도', '의', '중', '내', '별'}


def _unbacked_word(item: str, bare_backing: str) -> str:
    """금액·비율·횟수를 뺀 나머지 낱말(단계에서 하는 일 등) 가운데 발췌에 글자로 없는 첫 낱말(끝의 조사는 떼고 본다). 모두 있으면 ''."""
    rest = _PERCENT.sub(' ', _MONEY.sub(' ', _COUNTED.sub(' ', item)))
    for raw in re.split(r'[\s·・‧/:：()\[\]~,.\-→>]+', rest):
        word = bare(raw)
        if not word or any(char.isdigit() for char in word) or word in _MONEY_WORDS:
            continue
        stem = _PARTICLE.sub('', word)
        if word in bare_backing or (len(stem) >= 2 and stem in bare_backing) or stem in _MONEY_WORDS or len(stem) < 2:
            continue
        return raw.strip()
    return ''


def _backed_words(item: str, bare_backing: str) -> bool:
    return not _unbacked_word(item, bare_backing)


# R&D 공고는 금액을 "[단위 : 억원] … 12.9(11.02+1.88) 132.75(113.75+19)"처럼 단위를 표 머리에만 적는다(실측 12-03: 대구 AX R&D).
# 그 단위 뒤의 수는 그 단위의 금액으로 본다(공고문에 있는 수만 더할 뿐 새 금액을 만들지 않는다).
# 표 머리의 단위는 "(단위 : 천원)", "지원금액(천원)"처럼도 적는다(실측 12-03: 스마트 휴머니제이션 공고)
_TABLE_UNIT = re.compile(r'단위\s*[:：]?\s*(억|천만|백만|만|천)\s*원|[(（]\s*(억|천만|백만|만|천)\s*원\s*[)）]')
_LINE_UNIT = re.compile(r'(억|천만|백만|만|천)\s*원')
_LAYOUT_TABLE = re.compile(r'\[표 \d+ 시작\](.*?)\[표 \d+ 끝\]', re.S)      # read_history_layout 의 표 자리
_TABLE_NUMBER = re.compile(r'(?<![\d.,])(\d+(?:,\d{3})*(?:\.\d+)?)(?![\d.,]|\s*(?:%|원|조|억|천|백|만|년|월|일|개|명|차|단계|건|회|시|분|쪽))')


def _table_money(text: str) -> set[int]:
    """수와 단위가 떨어져 적힌 금액(원). (1) 표 머리의 단위 표기 뒤 600자 안의 수를 그 단위로, (2) 한 줄 안에 단위("백만원")와 수가
    함께 있으면 그 수를 그 단위로 셈한다 — PDF 표에서 뽑은 글은 칸 순서가 섞여 "최대 백만원 건50"처럼 된다(실측 12-03).
    공고문에 있는 수와 단위를 짝지을 뿐 새 수를 만들지 않는다."""
    values = set()
    text = text or ''
    for found in _TABLE_UNIT.finditer(text):
        unit = found.group(1) or found.group(2)
        for number in _TABLE_NUMBER.findall(text[found.end():found.end() + 600]):
            values.add(round(float(number.replace(',', '')) * _UNITS[unit]))
    for segment in _LAYOUT_TABLE.findall(text):          # 표 머리의 단위는 그 표 안의 수 모두에 붙는다
        units = {first or second for first, second in _TABLE_UNIT.findall(segment)}
        for number in _TABLE_NUMBER.findall(segment) if units else []:
            values.update(round(float(number.replace(',', '')) * _UNITS[unit]) for unit in units)
    for line in text.split('\n'):
        units = set(_LINE_UNIT.findall(line))
        if not units:
            continue
        for number in _TABLE_NUMBER.findall(line):
            values.update(round(float(number.replace(',', '')) * _UNITS[unit]) for unit in units)
    return values


# "현금"은 우리가 내는 몫(현금 부담 10% 이상)에 흔히 쓰여 낱말 검사를 지나간다. 받는 돈을 현금이라 한 항목은 공고문이 현금으로
# 준다고 적었을 때만 남긴다(사용자 의견 12-03: R&D 연구개발비를 현금으로 주는 것처럼 읽히면 안 된다)
_CASH_CLAIM = re.compile(r'현금(?!\s*(?:으로\s*)?(?:부담|매칭|출자|비율|대응))')
_CASH_BACKED = re.compile(r'현금\s*(?:으로\s*)?(?:지원|지급|지원금|보조)')


# 돈을 주지 않는 사업(기술지도·교육·장비 이용)은 "공고문 확인" 대신 "금액 지원 없음 — 무엇을 지원"으로 적는다(사용자 의견 12-03: 금액이
# 없으면 공고를 확인하라는 말이 아니라 금액 지원이 아닌 공고라고 알려야 한다). 공고문 전체를 읽은 칸에서만 받는다(발췌는 일부라
# 금액 대목이 빠져 있을 수 있다). 공고문에 지원·사업비 같은 말과 함께 적힌 금액이나 단위 표기("단위 : 억원")가 있으면 받지 않는다.
NO_MONEY = '금액 지원 없음'
_NO_MONEY = re.compile(r'^\s*(?:금액|현금|자금)\s*지원\s*(?:없음|없는\s*사업|아님)\s*[—–\-:：]?\s*')
_SUPPORT_LINE = re.compile(r'지원|한도|규모|사업비|보조|출연|국비|상금|바우처')


_NOT_SUPPORT_MONEY = re.compile(r'(?:매출|자산|자본|부채|투자|수출|연봉|임금|급여|보증|과태료|위약)[^\n]{0,12}$')


def _support_money(backing: str) -> bool:
    """공고문에 지원 금액으로 보이는 것이 있는가(지원·사업비 같은 말이 있는 줄의 금액, 또는 금액표의 단위 표기).
    "매출액 120억원 이하"처럼 자격 조건의 금액은 지원 금액으로 치지 않는다."""
    if _TABLE_UNIT.search(backing or ''):
        return True
    for line in (backing or '').split('\n'):
        if not _SUPPORT_LINE.search(line):
            continue
        if any(not _NOT_SUPPORT_MONEY.search(line[:found.start()]) for found in _MONEY.finditer(line) if _money(found.group(0))):
            return True
    return False


def _money_items(cell: str) -> list[str]:
    text = ' '.join(re.sub(r'\[\d{1,3}(?:\s*,\s*\d{1,3})*\]|\*\*|<br\s*/?>', ' ', str(cell or '')).split())
    return [item for item in (part.strip(' .,') for part in _MONEY_SPLIT.split(text)) if item and bare(item) != bare(UNKNOWN_MONEY)]


class _Backing:
    """근거 글에서 한 번만 셈해 두는 것: 아는 금액·비율, 견줄 모양. whole: 공고문 전체인가(발췌가 아닌가)."""

    def __init__(self, backing: str, whole: bool = False):
        self.text = str(backing or '')
        self.no_money = whole and not _support_money(self.text)
        self.money = _money(self.text) | _table_money(self.text)
        self.rates = {float(rate) for rate in _PERCENT.findall(self.text)}
        self.bare = bare(self.text)
        self.cash = bool(_CASH_BACKED.search(self.text))


_HAN = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+')


def _item_problem(item: str, known: _Backing) -> str:
    """항목이 근거 글로 확인되지 않는 까닭(모델에 되물을 때 쓴다). 확인되면 ''."""
    said = _NO_MONEY.match(item)
    if said:
        if not known.no_money:
            return '공고문에 지원 금액이 적혀 있습니다' if known.text and _support_money(known.text) else '금액 지원이 없는지 공고문 전체로 확인하지 못했습니다'
        item = item[said.end():]
        if not item.strip():
            return ''
    unknown_money = [found.group(0).strip() for found in _MONEY.finditer(item) if not _money(found.group(0)) <= known.money]
    if unknown_money:
        return '공고문에서 찾지 못한 금액: ' + ', '.join(unknown_money)
    unknown_rates = [f'{rate}%' for rate in _PERCENT.findall(item) if float(rate) not in known.rates]
    if unknown_rates:
        return '공고문에서 찾지 못한 비율: ' + ', '.join(unknown_rates)
    unknown_counts = [found for found in _COUNTED.findall(item) if bare(found) not in known.bare]
    if unknown_counts:
        return '공고문에서 찾지 못한 기간·수: ' + ', '.join(unknown_counts)
    foreign = [run for run in _HAN.findall(item) if run not in known.text]      # 실측 12-08: 모델이 "사업화연계是直接지원"처럼 한자를 섞어 썼다
    if foreign:
        return f'공고문에 없는 글자: "{foreign[0]}"'
    word = _unbacked_word(item, known.bare)
    if word:
        return f'공고문에 없는 말: "{word}"'
    if _CASH_CLAIM.search(item) and not known.cash:
        return '공고문은 현금으로 준다고 적지 않았습니다'
    return ''


def money_problems(cell: str, backing: str, whole: bool = True) -> list[tuple[str, str]]:
    """지원 금액 칸의 항목 가운데 근거 글로 확인되지 않는 것과 그 까닭: [(항목, 까닭)]. whole: 근거가 공고문 전체인가."""
    known = _Backing(backing, whole)
    return [(item, problem) for item in _money_items(cell) for problem in [_item_problem(item, known)] if problem]


def checked_money(cell: str, backing: str, whole: bool = False) -> str:
    """지원 금액 칸을 근거 글(발췌·출처 요약)로 맞춘다. 항목(" · " 로 나뉜 것)마다 금액·비율이 발췌에 있고, 기간·단계 같은 수(6개월, 2단계)와
    나머지 낱말도 발췌에 있을 때만 남긴다. 앞에서부터 MONEY_ITEMS 개, MONEY_CHARS 자까지. 금액·비율이 든 항목이 하나도 남지 않으면 "공고문 확인".
    whole(근거가 공고문 전체)일 때만 "금액 지원 없음 — …" 항목을 받는다(공고문에 지원 금액이 없을 때)."""
    if not str(backing or '').strip():
        return UNKNOWN_MONEY
    known = _Backing(backing, whole)
    kept: list[str] = []
    priced = False
    for item in _money_items(cell):
        if _item_problem(item, known):
            continue
        money, rates = _money(item), {float(rate) for rate in _PERCENT.findall(item)}
        said = _NO_MONEY.match(item)
        if said:                                         # 모양을 "금액 지원 없음 — …"으로 맞춘다
            item = NO_MONEY + (' — ' + item[said.end():].strip() if item[said.end():].strip() else '')
        if len(kept) >= MONEY_ITEMS or len(' · '.join([*kept, item])) > MONEY_CHARS:
            break
        kept.append(item)
        priced = priced or bool(said) or bool(money) or bool(rates and _PRICED_RATE.search(item)) or bool(_FREE.search(item))
    return ' · '.join(kept) if priced else UNKNOWN_MONEY


# 우리 쪽이 내는 몫은 기업 형태마다 다르다("중소기업 25% 이상, 중견기업 30% 이상"). 내 기업 형태가 아닌 형태의 비율만 적힌 항목은 뺀다
# (실측 12-03: 예비창업자 보고에 "중소기업은 25% 이상 기관부담"이 실렸다 — 프롬프트로 시켜도 모델이 지키지 않았다)
_SHARE_TYPE = re.compile(r'중소\s*기업|중견\s*기업|(?<![가-힣])대\s*기업|공기업|비영리|대학|연구\s*기관|예비\s*창업자|소상공인|개인\s*사업자')
_MY_TYPES = {'예비창업자': ('예비창업자',), '개인사업자': ('개인사업자', '소상공인', '중소기업'), '법인 중소기업': ('중소기업', '소상공인'),
             '중견기업': ('중견기업',), '대학·연구기관': ('대학', '연구기관', '비영리')}


def mine_only(cell: str, applicant: str) -> str:
    """지원 금액 칸에서, 기업 형태 이름이 붙은 비율 항목 가운데 내 기업 형태(applicant)가 아닌 것만 가리키는 항목을 뺀다.
    기업 형태를 모르면 그런 항목은 모두 뺀다. 금액·비율이 든 항목이 하나도 남지 않으면 "공고문 확인"."""
    if not cell or cell == UNKNOWN_MONEY:
        return cell
    mine = _MY_TYPES.get(applicant or '', ())
    kept = []
    for item in cell.split(' · '):
        names = {re.sub(r'\s', '', name) for name in _SHARE_TYPE.findall(item)} if _PERCENT.search(item) else set()
        if names and not any(own in name for name in names for own in mine):
            continue
        kept.append(item)
    if any(_money(item) or _PERCENT.search(item) or _FREE.search(item) or _NO_MONEY.match(item) for item in kept):
        return ' · '.join(kept)
    return UNKNOWN_MONEY


# ── 지원 금액: 공고마다 공고문 전체를 읽혀 쓰기 ───────────────────────
# 사용자 의견 12-03: 대구 AX R&D 공고는 금액·자부담이 PDF 공고문 뒤쪽에 있었는데 발췌가 놓쳐 칸이 비었다. 보고를 쓰는 모델에 공고문을
# 다 넣기에는 길어(접수 중 공고문 중간값 7천 자, 상위 10% 2.7만 자 이상), 보고를 다 쓴 뒤 공고마다 따로 공고문 전체를 주고 이 칸만 쓰게 한다.
# 그 결과도 공고문 전체와 대조해(checked_money) 공고문에 없는 금액·비율·낱말이 든 항목은 뺀다.
READ_DOCUMENT = 'read_history_document'
MONEY_DOC_CHARS = 200000         # 공고문을 이만큼까지 읽힌다(사실상 전체. 이보다 긴 공고문은 앞쪽만)
MONEY_TIMEOUT = 600.0            # 이 칸을 쓰는 데 쓰는 시간 전체(넘으면 다 쓴 것까지만 쓰고, 나머지는 보고에 적힌 대로 둔다)
MONEY_PROMPT = """아래는 지원사업 공고문 전문입니다. 이 공고에 뽑히면 받는 지원을, 메일의 "지원 금액" 칸에 넣을 한 줄로 적어 주세요.

- 현금(지원금)으로 받는 것이 아니면 맨 앞 항목에 받는 방식을 공고문의 말로 적습니다(예: 연구개발비, 바우처, 컨설팅, 융자, 무상 이용).
  공고문에 그 말이 없으면 붙이지 않습니다(연구개발 과제가 아닌 사업을 "연구개발비"라 하지 않습니다).
- 우리 쪽이 내는 금액(이용료·기업부담금)은 받는 금액과 헷갈리지 않게 "기업부담금", "이용료"처럼 공고문의 말을 붙입니다.
- 얼마를 얼마 동안 받는지 공고문에 적힌 금액·비율·기간을 그대로 옮깁니다. 금액이 "[단위 : 억원]" 같은 표에 수만 있으면 그 단위를 붙입니다.
- 단계·연차·차수별로 금액이 다르면 단계마다 한 항목으로 "단계(기간) 하는 일: 금액" 꼴로 적습니다. 하는 일은 공고문에 적힌 말로 짧게.
- 우리 쪽이 함께 내야 하는 몫(기관부담·민간부담·자부담·매칭)이 있으면, 우리 기업 형태({applicant})에 맞는 비율 하나만 기업 형태 이름과 함께 적습니다.
  공고문에 우리 기업 형태의 비율이 없으면 이 항목은 쓰지 않습니다.
- 총액은 공고문에 적혀 있을 때만 적습니다. 단계별 금액을 더하거나 월 금액에 개월 수를 곱해 총액을 만들지 않습니다.
- 금액은 공고문의 단위 그대로 옮깁니다("10,000천원"은 그대로 적거나 "1천만 원"으로).
- 항목은 " · "로 잇고 4개, 170자를 넘지 않게 씁니다. 설명·인사·따옴표 없이 그 한 줄만 답합니다.
- 돈(지원금·사업비)을 주지 않고 기술지도·컨설팅·교육·장비 이용처럼 다른 것을 지원하는 사업이면 "금액 지원 없음 — " 뒤에 무엇을
  지원받는지 공고문의 말로 짧게 적습니다(예: "금액 지원 없음 — 기술지도(1시간 수준) · 협약체결일 ~ 2026. 11. 15.").
- 금액이 있는지 공고문에서 확인하지 못했으면 "공고문 확인"이라고만 답합니다.

예:
연구개발비(국비+지방비) '26년 12.9억 원 · 총 132.75억 원(2030년까지) · 중소기업은 25% 이상 기관부담(민간부담금 매칭)
1단계(6개월) 진단·설계: 최대 5천만 원 · 2단계(1년) 구축·실증: 최대 2억 원
기업당 최대 5천만 원(사업비의 70%, 자부담 30%) · 협약일부터 8개월
바우처 기업당 최대 3천만 원 · 자부담 20%

공고명: {title}
우리 기업 형태: {applicant}

공고문:
{document}"""


LAYOUT, PARTS = 'read_history_layout', 'view_history_parts'
MONEY_IMAGES = 4                 # 공고 하나에 그림으로 붙이는 표·그림 조각 수
_PART_HEAD = re.compile(r'지원\s*금액|지원\s*규모|지원\s*한도|지원\s*내용|연구\s*비|사업\s*비|예산|부담\s*금|매칭|보조금|출연금')
_PART_MONEY = re.compile(r'\d[\d,.]*\s*(?:조|억|천만|백만|만|천)?\s*원|금액|부담|\d\s*%|한도')
MONEY_LAYOUT_NOTE = ('\n\n공고문의 "[표 n 시작] … [표 n 끝]" 사이 글은 PDF 표에서 뽑은 것이라 칸 순서가 섞여 있을 수 있습니다. '
                     '금액과 관계있는 표·그림({names})은 아래에 그림으로 붙였으니, 표는 그림을 보고 읽습니다.')
MONEY_REPAIR = """방금 쓴 줄에서 아래 항목은 공고문에서 확인되지 않았습니다.
{problems}
공고문(붙인 표 그림 포함)에 적힌 말과 금액 그대로, 같은 꼴의 한 줄을 다시 써 주세요. 사업·항목 이름은 공고문의 글자 그대로 쓰고,
공고문에서 확인할 수 없는 항목은 지어내지 말고 뺍니다. 설명 없이 그 한 줄만 답합니다."""


def money_parts(parts: list[dict[str, Any]]) -> list[int]:
    """read_history_layout 의 표·그림 조각 가운데 금액과 관계있는 것(그림으로 붙일 것)의 번호. 표 안의 금액·머리말과
    바로 앞 줄의 단위 표기로 점수를 매겨 MONEY_IMAGES 개까지(실측 12-03: 대구 AX 공고는 표 16개 가운데 금액표가 앞쪽이 아니었다)."""
    def score(part: dict[str, Any]) -> int:
        body, before = str(part.get('text') or ''), str(part.get('before') or '')
        return (len(_PART_MONEY.findall(body)) + 3 * len(_PART_HEAD.findall(body)) + 2 * len(_PART_HEAD.findall(before))
                + 5 * bool(_TABLE_UNIT.search(before + body[:200])))
    ranked = sorted((part for part in parts if isinstance(part, dict) and isinstance(part.get('n'), int) and score(part) >= 3),
                    key=score, reverse=True)[:MONEY_IMAGES]
    return sorted(part['n'] for part in ranked)


async def _read_whole(hub: Any, tool: str, notice: str, document: str) -> tuple[str, dict[str, Any]]:
    """자료 서버의 읽기 도구로 글을 MONEY_DOC_CHARS 자까지 이어 읽는다. (글, 첫 응답). 못 읽으면 ('', {})."""
    parts, offset, first = [], 0, {}
    while offset is not None and offset < MONEY_DOC_CHARS:
        result = await hub.call(tool, {'notice_id': notice, 'document_id': document, 'offset': offset,
                                       'limit': min(30000, MONEY_DOC_CHARS - offset)})
        if result.is_error:
            break
        try:
            data = json.loads(result.text)
        except ValueError:
            break
        first = first or data
        parts.append(str(data.get('content') or ''))
        offset = data.get('next_offset')
    return ''.join(parts), first


async def notice_document(hub: Any, notice: str, excerpt: dict[str, Any]) -> tuple[str, list[tuple[str, str]], list[str]]:
    """공고문 글과, PDF 면 금액과 관계있는 표·그림 조각의 그림. 돌려주는 것: (글, [(mime, base64)], 조각 이름들).
    PDF 는 표 칸 순서가 섞이지 않게 표·그림을 따로 잘라 받는다(read_history_layout). 그 밖의 문서(HWP 등)는 글만 받는다."""
    document = str(excerpt.get('document_id') or '')
    if str(excerpt.get('document') or '').lower().endswith('.pdf') and LAYOUT in getattr(hub, 'tools', {}):
        text, first = await _read_whole(hub, LAYOUT, notice, document)
        if text.strip():
            names, images = [], []
            chosen = money_parts(first.get('parts') or [])
            if chosen and PARTS in hub.tools:
                result = await hub.call(PARTS, {'notice_id': notice, 'document_id': document, 'parts': chosen})
                if not result.is_error and result.images:
                    kinds = {part['n']: part.get('kind') for part in first.get('parts') or [] if isinstance(part, dict)}
                    names = [('그림' if kinds.get(number) == 'figure' else '표') + f' {number}' for number in chosen][:len(result.images)]
                    images = result.images[:len(names)]
            return text, images, names
    text, _ = await _read_whole(hub, READ_DOCUMENT, notice, document)
    return text, [], []


async def notice_money(llm: Any, hub: Any, excerpts: dict[str, dict[str, Any]], applicant: str,
                       timeout: float = MONEY_TIMEOUT) -> dict[str, dict[str, str]]:
    """공고마다 공고문 전체(PDF 면 금액 표·그림은 그림으로도)를 모델에 주고 지원 금액 칸을 쓰게 한다.
    돌려주는 것: 공고 번호 → {'cell': 모델이 쓴 칸, 'backing': 공고문 글}. 모델·자료 서버가 없거나 공고문이 없는 공고는 빠진다.
    쓴 칸에 공고문으로 확인되지 않는 항목이 있으면 그 까닭을 짚어 한 번 다시 쓰게 한다(사용자 의견 12-03: 모델이 공고문에 없는 이름을
    붙이면 그 줄의 맞는 금액까지 통째로 빠졌다 — "연구개발비 최대 16,000천원"이 정부지원금인데 연구개발비라 붙여서). 다시 쓴 것이
    확인되는 항목을 더 많이 남기면 그것을 쓴다."""
    found: dict[str, dict[str, str]] = {}
    if llm is None or hub is None or READ_DOCUMENT not in getattr(hub, 'tools', {}):
        return found
    async def one(notice: str, excerpt: dict[str, Any]) -> None:
        async with background_gate(llm):
            read = await money_one(llm, hub, notice, excerpt, applicant)
        if read:
            found[notice] = read
    jobs = [one(notice, excerpt) for notice, excerpt in excerpts.items() if money_ready(excerpt)]
    try:
        await asyncio.wait_for(asyncio.gather(*jobs, return_exceptions=True), timeout)
    except Exception:                                    # 시간이 넘어도 다 쓴 것까지는 쓴다
        pass
    return found


def money_ready(excerpt: Any) -> bool:
    """공고문을 읽어 지원 금액 칸을 쓸 수 있는 발췌인가(공고문 파일이 있다)."""
    return isinstance(excerpt, dict) and not excerpt.get('error') and bool(excerpt.get('document_id'))


async def money_one(llm: Any, hub: Any, notice: str, excerpt: dict[str, Any], applicant: str) -> dict[str, str] | None:
    """공고 하나의 지원 금액 칸: 공고문 전체(PDF 면 금액 표·그림은 그림으로도)를 모델에 주고 쓰게 한다. {'cell', 'backing'} 또는 None.
    쓴 칸에 공고문으로 확인되지 않는 항목이 있으면 그 까닭을 짚어 한 번 다시 쓰게 하고, 확인되는 항목을 더 많이 남기는 쪽을 쓴다."""
    if llm is None or hub is None or READ_DOCUMENT not in getattr(hub, 'tools', {}) or not money_ready(excerpt):
        return None
    document, images, names = await notice_document(hub, notice, excerpt)
    if not document.strip():
        return None
    prompt = MONEY_PROMPT.format(applicant=applicant or '모름', title=str(excerpt.get('title') or ''), document=document)
    content: Any = prompt
    if images:
        content = [{'type': 'text', 'text': prompt + MONEY_LAYOUT_NOTE.format(names=', '.join(names))}]
        for name, (mime, data) in zip(names, images):
            content += [{'type': 'text', 'text': f'{name}:'}, {'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{data}'}}]
    messages = [{'role': 'user', 'content': content}]
    reply = await llm.complete(messages, max_tokens=600, **careful(llm))
    cell = ' '.join(str(reply.get('content') or '').split()).strip('"“”')
    problems = money_problems(cell, document)
    if cell and problems:
        listed = '\n'.join(f'- {item} — {why}' for item, why in problems)
        messages += [{'role': 'assistant', 'content': cell}, {'role': 'user', 'content': MONEY_REPAIR.format(problems=listed)}]
        again = ' '.join(str((await llm.complete(messages, max_tokens=600, **careful(llm))).get('content') or '').split()).strip('"“”')
        if again and len(_money_items(checked_money(again, document, True))) >= len(_money_items(checked_money(cell, document, True))):
            cell = again
    return {'cell': cell, 'backing': document} if cell else None


# ── 준비할 것: 발췌에 적힌 서류·요건만 남기기 ───────────────────────
# 모델이 "흔히 내는 서류"(사업자등록증, 재무제표 …)를 발췌에 없는데도 적을 수 있다. 글자로 발췌에 있는 것만 남기고, 하나도 없으면 "공고문 확인".
UNKNOWN_PREPARE = '공고문 확인'
PREPARE_ITEMS, PREPARE_CHARS = 5, 90
PREPARE_KEYS = ('documents', 'eligibility', 'support', 'overview')      # 근거로 보는 발췌
_PREPARE_SPLIT = re.compile(r'\s+·\s+|\s*[,;/]\s*|\s*、\s*')            # 항목 사이(" · ")와 모델이 쓰곤 하는 쉼표. "국세·지방세"처럼 붙은 가운뎃점은 항목 안이다
_PARTICLE = re.compile(r'(?:으로|에서|이나|이며|및|등|을|를|이|가|은|는|의|와|과|로|에|도)$')
_GUARD, _UNGUARD = str.maketrans(',;/·、', '\x01\x02\x03\x04\x05'), str.maketrans('\x01\x02\x03\x04\x05', ',;/·、')
_FILLER = {'등', '및', '각', '각종', '또는', '그리고', '1부', '사본', '원본'}


def bare(text: str) -> str:
    """견줄 때 쓰는 모양: 띄어쓰기·문장부호를 뺀 글(한글·영문·숫자만)."""
    return re.sub(r'[^0-9A-Za-z가-힣]', '', str(text or '')).lower()


def _backed_item(item: str, backing: str) -> bool:
    """항목이 근거 글(_bare 모양)에 글자로 있는가. 통째로 있거나, 띄어 쓴 낱말마다(끝의 조사는 떼고) 있으면 있는 것으로 본다
    (예: "국세·지방세 납세증명서" ↔ "국세 및 지방세 납세증명서", "사전 진단 완료" ↔ "사전진단을 완료한 기업")."""
    whole = bare(item)
    if len(whole) < 2:
        return False
    if whole in backing:
        return True
    words = [bare(word) for word in re.split(r'[\s·・‧]+', item)]
    words = [word for word in words if word and word not in _FILLER]
    if len(words) < 2:
        return False
    for word in words:
        if word in backing:
            continue
        stem = _PARTICLE.sub('', word)
        if len(stem) < 2 or stem not in backing:
            return False
    return True


def checked_prepare(cell: str, excerpt: dict[str, Any] | None) -> str:
    """준비할 것 칸을 발췌로 맞춘다. 발췌(documents·eligibility·support·overview)에 글자로 있는 항목만 앞에서부터 PREPARE_ITEMS 개,
    PREPARE_CHARS 자까지 남긴다. 괄호 안 비고(서식 번호 등)는 발췌에 있을 때만 남긴다. 발췌가 없거나 남는 항목이 없으면 "공고문 확인".
    글을 지어 넣지 않고 모델이 쓴 항목을 덜어 낼 뿐이다."""
    texts = [str(part) for key in PREPARE_KEYS for value in [(excerpt or {}).get(key)]
             for part in (value if isinstance(value, list) else [value]) if isinstance(part, str) and part.strip()]
    backing = bare(' '.join(texts))
    text = ' '.join(re.sub(r'\[\d{1,3}(?:\s*,\s*\d{1,3})*\]|\*\*|<br\s*/?>', ' ', str(cell or '')).split())
    if not backing or not text:
        return UNKNOWN_PREPARE
    kept: list[str] = []
    seen: set[str] = set()
    guarded = re.sub(r'\([^()]*\)', lambda found: found.group(0).translate(_GUARD), text)      # 괄호 안의 쉼표·가운뎃점에서는 나누지 않는다
    for raw in (piece.translate(_UNGUARD) for piece in _PREPARE_SPLIT.split(guarded)):
        notes = re.findall(r'\(([^()]*)\)', raw)
        item = ' '.join(re.sub(r'\([^()]*\)', ' ', raw).split()).strip(' .·-')
        if not item or bare(item) == bare(UNKNOWN_PREPARE) or not _backed_item(item, backing) or bare(item) in seen:
            continue
        shown = item + ''.join(f'({note.strip()})' for note in notes if note.strip() and bare(note) and bare(note) in backing)
        if len(kept) >= PREPARE_ITEMS or len(' · '.join([*kept, shown])) > PREPARE_CHARS:
            break
        kept.append(shown)
        seen.add(bare(item))
    return ' · '.join(kept) or UNKNOWN_PREPARE



async def notice_excerpts(hub: Any, ids: list[str], timeout: float = 90.0) -> dict[str, dict[str, Any]]:
    """공고문 발췌를 자료 서버에서 직접 받는다(공고 번호 → 결과). 서버가 없거나 답하지 않으면 받은 것까지만."""
    found: dict[str, dict[str, Any]] = {}
    if hub is None or not ids or REQUIREMENTS not in getattr(hub, 'tools', {}):
        return found

    async def batch(part: list[str]) -> None:
        result = await hub.call(REQUIREMENTS, {'notice_ids': part})
        if result.is_error:
            return
        try:
            data = json.loads(result.text)
        except ValueError:
            return
        for entry in data.get('results') or [] if isinstance(data, dict) else []:
            key = _PBLN.search(str(entry.get('notice_id') or '')) if isinstance(entry, dict) else None
            if key:
                found[key[0]] = entry
    try:
        await asyncio.wait_for(asyncio.gather(*(batch(ids[start:start + REQUIREMENTS_BATCH]) for start in range(0, len(ids), REQUIREMENTS_BATCH))), timeout)
    except Exception:                                    # 발췌를 못 받아도 보고는 낸다(마감일·내 조건의 다른 장치는 그대로 돈다)
        pass
    return found

