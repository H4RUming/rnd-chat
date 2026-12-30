"""공고문의 신청 자격 글을 내 정보와 글자로 맞춰 본다(코드가 셈한 대조).

실측: 춘천에 있는 벤처기업인데 "춘천·강릉 소재" 조건을 "확인 필요 — 소재지 확인", "벤처 확인서" 조건도 "확인 필요"로 적었다. 모델이
자격 글과 내 정보를 머릿속으로 맞추다 아는 사실까지 미룬다. 그래서 공고문 발췌(get_history_requirements)를 받을 때 공고마다 이 대조를
붙여 주고(annotate), 답의 판정 칸도 이것으로 한 번 더 맞춘다(judgements.fix_judgements).

- 코드는 글자로 맞출 뿐이라 단정하지 않는다: 충족(ok)·어긋남(no)·비어 있음(missing)·값만 알려 줌(value) 네 가지로 알리고, 가능·불가는 모델이 정한다.
- 시·군 이름은 흔한 낱말과 겹친다(예산·양산·음성·상주 …). 뒤에 시·군이 붙었거나, 다른 지명과 나란히 적혔거나, 뒤에 "내·소재·관내"가 올 때만 지명으로 본다.
"""
from __future__ import annotations

from datetime import date
import json
import re
from typing import Any

from . import interests

# 시도마다 시·군(광역시의 구는 소재지 조건에 거의 쓰이지 않아 뺀다)
CITIES: dict[str, tuple[str, ...]] = {
    '부산': ('기장',), '대구': ('달성', '군위'), '인천': ('강화', '옹진'), '울산': ('울주',),
    '경기': ('수원', '성남', '고양', '용인', '부천', '안산', '안양', '남양주', '화성', '평택', '의정부', '시흥', '파주', '김포', '광명', '광주', '군포',
           '하남', '오산', '이천', '안성', '의왕', '양주', '구리', '포천', '동두천', '과천', '여주', '양평', '가평', '연천'),
    '강원': ('춘천', '원주', '강릉', '동해', '태백', '속초', '삼척', '홍천', '횡성', '영월', '평창', '정선', '철원', '화천', '양구', '인제', '고성', '양양'),
    '충북': ('청주', '충주', '제천', '보은', '옥천', '영동', '증평', '진천', '괴산', '음성', '단양'),
    '충남': ('천안', '공주', '보령', '아산', '서산', '논산', '계룡', '당진', '금산', '부여', '서천', '청양', '홍성', '예산', '태안'),
    '전북': ('전주', '군산', '익산', '정읍', '남원', '김제', '완주', '진안', '무주', '장수', '임실', '순창', '고창', '부안'),
    '전남': ('목포', '여수', '순천', '나주', '광양', '담양', '곡성', '구례', '고흥', '보성', '화순', '장흥', '강진', '해남', '영암', '무안', '함평', '영광',
           '장성', '완도', '진도', '신안'),
    '경북': ('포항', '경주', '김천', '안동', '구미', '영주', '영천', '상주', '문경', '경산', '의성', '청송', '영양', '영덕', '청도', '고령', '성주', '칠곡',
           '예천', '봉화', '울진', '울릉'),
    '경남': ('창원', '진주', '통영', '사천', '김해', '밀양', '거제', '양산', '의령', '함안', '창녕', '고성', '남해', '하동', '산청', '함양', '거창', '합천'),
    '제주': ('서귀포',),
}
_PROVINCE_OF: dict[str, set[str]] = {}
for _province, _names in CITIES.items():
    for _name in _names:
        _PROVINCE_OF.setdefault(_name, set()).add(_province)
_ALL_CITIES = sorted(_PROVINCE_OF, key=len, reverse=True)
_RISKY = {'예산', '부여', '양산', '상주', '음성', '영양', '장수', '고령', '영광', '수원', '화성', '고양', '구리', '광명', '동해', '진도', '보은', '성주',
          '청도', '광주', '고성', '보성', '강진', '신안', '금산', '공주', '단양', '안성', '하남', '이천', '오산', '영동', '사천', '산청', '의령'}

# 시도의 다른 이름(공고문은 "강원특별자치도", "전라남도"처럼 쓴다)과 묶어 쓰는 이름
_REGION_NAMES = {
    '서울': ('서울특별시', '서울시', '서울'), '부산': ('부산광역시', '부산시', '부산'), '대구': ('대구광역시', '대구시', '대구'),
    '인천': ('인천광역시', '인천시', '인천'), '광주': ('광주광역시', '광주'), '대전': ('대전광역시', '대전시', '대전'),
    '울산': ('울산광역시', '울산시', '울산'), '세종': ('세종특별자치시', '세종시', '세종'), '경기': ('경기도', '경기'),
    '강원': ('강원특별자치도', '강원도', '강원'), '충북': ('충청북도', '충북'), '충남': ('충청남도', '충남'),
    '전북': ('전북특별자치도', '전라북도', '전북'), '전남': ('전라남도', '전남'), '경북': ('경상북도', '경북'), '경남': ('경상남도', '경남'),
    '제주': ('제주특별자치도', '제주도', '제주'),
}
_GROUPS = {'전남광주': '전남·광주', '광주전남': '광주·전남', '대구경북': '대구·경북', '부울경': '부산·울산·경남', '충청권': '대전·세종·충북·충남',
           '호남권': '광주·전북·전남', '영남권': '부산·대구·울산·경북·경남', '동남권': '부산·울산·경남', '대경권': '대구·경북'}
_CAPITAL = {'서울', '경기', '인천'}
_AFTER = r'(?=\s*(?:내|관내|소재|지역|도내|시내|군내|기업|업체|에\s*(?:본사|주|소재|사업장))(?![가-힣])|\s*[·ㆍ,/、(]|\s*\)|\s*$)'
_SEP = r'\s*[·ㆍ,/、]\s*'
_ANY_CITY = '(?:' + '|'.join(_ALL_CITIES) + ')'
_LISTED_BEFORE = re.compile(rf'(?<![가-힣]){_ANY_CITY}(?:시|군)?{_SEP}$')
_NOT_ECONOMY = re.compile(r'경기\s*(?:침체|불황|둔화|변동|악화|회복|부진|위축|상황|부양)')


def _stem(city: str) -> str:
    city = re.sub(r'\s+', '', city or '')
    return city[:-1] if len(city) >= 3 and city[-1] in '시군구' else city


def _prepare(text: str) -> str:
    text = ' '.join(str(text or '').split())
    for group, spread in _GROUPS.items():
        text = text.replace(group, spread)
    return _NOT_ECONOMY.sub(' ', text)


def cities(text: str) -> list[str]:
    """글에 지명으로 적힌 시·군(적힌 순서)."""
    text = _prepare(text)
    found: dict[str, int] = {}
    for name in _ALL_CITIES:
        for match in re.finditer(rf'(?<![가-힣]){name}(시|군)?', text):
            rest = text[match.end():]
            suffixed = bool(match.group(1)) and (not re.match(r'[가-힣]', rest) or bool(re.match(r'(?:내|청|에|의|와|과|는|은|및|소재|관내)', rest)))
            listed = bool(re.match(_SEP + _ANY_CITY, rest)) or bool(_LISTED_BEFORE.search(text[:match.start()]))
            placed = bool(re.match(_AFTER, rest)) and (name not in _RISKY or len(name) > 2)
            if suffixed or listed or placed:
                found.setdefault(name, match.start())
    return sorted(found, key=found.get)


def regions(text: str) -> list[str]:
    """글에 적힌 시도(묶음 이름은 풀어서)."""
    text = _prepare(text)
    found: dict[str, int] = {}
    for region, names in _REGION_NAMES.items():
        for name in names:
            for match in re.finditer(rf'(?<![가-힣]){name}', text):
                rest = text[match.end():]
                if len(name) > 2 or re.match(_AFTER, rest) or re.match(r'\s+[가-힣]', rest) and region not in ('광주', '경기', '세종', '제주', '대구'):
                    found.setdefault(region, match.start())
                    break
    return sorted(found, key=found.get)


_HEAD_OFFICE = re.compile(r'본사|주된\s*사무소|본점')


def _region_check(text: str, company: dict[str, Any]) -> tuple[str, str] | None:
    """소재지 조건. 소재지가 여러 곳이면 곳마다 따져 한 곳이라도 맞으면 충족이다. 다만 공고가 본사 소재를 따지는데 맞는 곳이 첫 곳(본사인지
    모른다)이 아니면 대조로 둔다. 어느 곳도 맞지 않으면 첫 곳의 결과(어긋남·시군 미입력)를 쓴다."""
    places = company.get('places') or ([{'region': company.get('region') or '', 'city': company.get('city') or ''}] if company.get('region') else [])
    if not places:
        return ('missing', '소재지 미입력') if interests._NEEDS['region'].search(text) else None
    results = [_place_check(text, place['region'], _stem(place.get('city') or '')) for place in places]
    if len(places) == 1:
        return results[0]
    for at, result in enumerate(results):
        if result and result[0] == 'ok':
            if at and _HEAD_OFFICE.search(text):
                return 'value', f'소재지({"·".join(interests.place_names(company))}) 대조 — 본사 기준'
            return result
    if any(result is None for result in results):
        return None
    return next((result for result in results if result[0] == 'missing'), results[0])


def _place_check(text: str, region: str, city: str) -> tuple[str, str] | None:
    named_cities, named_regions = cities(text), regions(text)
    if city and city in named_cities:
        return 'ok', f'소재지 충족({city})'
    capital = re.search(r'수도권\s*(?:소재\s*)?(?:기업\s*)?(?:은\s*)?제외|비\s*수도권|지방\s*소재', text)
    if capital:
        return ('no', '소재지 어긋남(수도권 제외)') if region in _CAPITAL else ('ok', f'소재지 충족({region}, 비수도권)')
    own = [name for name in named_cities if region in _PROVINCE_OF[name]]
    others = [name for name in named_cities if region not in _PROVINCE_OF[name]]
    if own and city:                                      # 같은 시도의 다른 시·군만 적혀 있다(예: 원주 회사에 "춘천·강릉 소재")
        return 'no', f'소재지 어긋남({"·".join(own[:4])} 한정, {city} 없음)'
    if own:
        return 'missing', f'시·군 미입력({"·".join(own[:4])} 한정)'
    if region in named_regions:
        if others and not re.search(r'전국|도내|시도', text):
            return 'no', f'소재지 어긋남({"·".join(others[:4])} 한정)'
        return 'ok', f'소재지 충족({region})'
    if re.search(r'전국|지역\s*(?:제한\s*)?없음|국내\s*(?:기업|중소)', text):
        return None
    foreign = named_regions + [name for name in others if not set(_PROVINCE_OF[name]) & set(named_regions)]
    foreign = [name for name in foreign if _required_place(text, name)]
    if foreign:
        return 'no', f'소재지 어긋남({"·".join(foreign[:4])})'
    return None


# 회사 소재지가 적히지 않은 글에서 다른 지역 이름이 "소재 요건"으로 쓰였는지. 실측(12-09): 지역 지정 없는 공고의 사업 목적
# "전남광주통합특별시의 실증거점을 활용하여"를 소재 요건으로 읽어 "소재지 어긋남(전남)"을 붙였다
_REQUIRED_AFTER = re.compile(r'[^.。\n]{0,14}?(?:소재|관내|지역\s*(?:내|기업|업체|중소)|도내|시내|군내|기업|업체|사업장|본사|주된\s*사무소|이전|위치|에\s*있)')
_REQUIRED_BEFORE = re.compile(r'(?:본사|주된\s*사무소|본점|사업장|공장|소재지|주소지)\s*(?:가|이|를|을|은|는)?\s*$|(?:주소지|소재지|소재|기업|업체|지역)\s*[(（]\s*$')
_LISTED = re.compile(r'(?:[가-힣]{2,8}\s*[·ㆍ,/、]\s*)+$')                 # "(전남·광주)"의 광주: 앞의 "전남·"을 건너 "기업("을 본다


def _required_place(text: str, name: str) -> bool:
    text = _prepare(text)
    for spelled in _REGION_NAMES.get(name, (f'{name}시', f'{name}군', name)):
        for match in re.finditer(rf'(?<![가-힣]){re.escape(spelled)}', text):
            if _REQUIRED_AFTER.match(text[match.end():]) or _REQUIRED_BEFORE.search(_LISTED.sub('', text[:match.start()])):
                return True
    return False


_SME = re.compile(r'중소\s*(?:기업|·|ㆍ|,|/|및|벤처)|대기업\s*(?:은\s*)?제외|\(대기업\s*제외')
_MIDSIZE = re.compile(r'중견\s*기업|중견|중소\s*[·ㆍ,/]\s*중견')
_PRE_ONLY = re.compile(r'예비\s*창업자\s*(?:만|전용|에\s*한)|예비\s*창업자\s*\(사업자\s*등록\s*(?:전|없는)')
_CORP_ONLY = re.compile(r'법인\s*(?:사업자\s*)?(?:만|에\s*한|한정)|법인\s*기업만')
_SMALL = re.compile(r'소상공인')
_STARTUP = re.compile(r'(?:초기|창업)\s*기업|스타트업|창업\s*\d+\s*년')


def _applicant_check(text: str, company: dict[str, Any]) -> list[tuple[str, str, str]]:
    kind = company.get('applicant') or ''
    found: list[tuple[str, str, str]] = []
    if not kind:
        return [('applicant', 'missing', '기업 형태 미입력')] if interests._NEEDS['applicant'].search(text) else []
    if _PRE_ONLY.search(text):
        found.append(('applicant', 'ok', '기업 형태 충족(예비창업자)') if kind == '예비창업자' else ('applicant', 'no', '기업 형태 어긋남(예비창업자 전용)'))
    elif _CORP_ONLY.search(text):
        found.append(('applicant', 'ok', '기업 형태 충족(법인)') if kind == '법인 중소기업' else ('applicant', 'no', '기업 형태 어긋남(법인 한정)'))
    elif kind in ('법인 중소기업', '개인사업자') and _SME.search(text):
        found.append(('applicant', 'ok', '기업 형태 충족(중소기업)'))
    elif kind == '중견기업' and _MIDSIZE.search(text):
        found.append(('applicant', 'ok', '기업 형태 충족(중견기업)'))
    elif kind == '중견기업' and _SME.search(text) and not re.search(r'대기업\s*(?:은\s*)?제외', text):
        found.append(('applicant', 'no', '기업 형태 어긋남(중소기업 대상)'))
    if _SMALL.search(text):
        employees = interests.size_name('employees', company.get('employees'))      # 12명, 예전 구간이면 10–49명
        found.append(('employees', 'missing', '소상공인 여부: 상시근로자 미입력') if not employees else
                     ('employees', 'value', f'소상공인 기준과 대조(상시근로자 {employees})'))
    return found


def _age_check(text: str, company: dict[str, Any], today: date) -> tuple[str, str] | None:
    founded = company.get('founded') or ''
    if company.get('applicant') == '예비창업자':
        return None
    span = interests.age_text(founded, today).split('(')[0] if founded else ''
    rule = interests._AGE_RULE.search(text)
    if rule:
        meets = interests.age_check(text, founded, today)
        if meets is None:
            return 'missing', '설립일 미입력'
        limit = rule.group(0).strip()
        return ('ok', f'업력 충족({span.replace("업력 ", "")}, {limit})') if meets else ('no', f'업력 어긋남({span.replace("업력 ", "")}, {limit})')
    if interests._NEEDS['founded'].search(text) and not founded:
        return 'missing', '설립일 미입력'
    return None


_CERT_WORDS = {'벤처기업': r'벤처\s*(?:기업|확인|인증)', '이노비즈': r'이노비즈|기술\s*혁신형\s*중소기업', '메인비즈': r'메인비즈|경영\s*혁신형\s*중소기업',
               '기업부설연구소': r'기업\s*부설\s*연구소', '연구전담부서': r'연구\s*개발?\s*전담\s*부서', '여성기업': r'여성\s*기업',
               '장애인기업': r'장애인\s*기업', '사회적기업': r'사회적\s*기업', '특허 보유': r'특허(?:권)?\)?\s*(?:을|를|가|이)?\s*(?:\d+\s*건\s*(?:이상\s*)?)?(?:보유|소지|가진|가지고|있는)|(?:보유|보유한|등록된|등록)\s*특허'}
# 특허: 보유를 말할 때만(12-09 실측: "특허 출원·S/W 등록비를 지원"을 특허가 있어야 하는 조건으로 읽어 "확인 필요 — 특허 보유 없음")


def _conditional(text: str, at: int) -> bool:
    """괄호 안에서 "연구소는 기업부설연구소 인정서 필수"처럼 어떤 경우에만 붙는 조건인지(실측: 이것을 "기업부설연구소 없음"으로 알려 확인 필요가 됐다)."""
    opened = text.rfind('(', 0, at)
    if opened < 0 or text.rfind(')', 0, at) > opened:
        return False
    return bool(re.search(r'[가-힣](?:은|는|인\s*경우|일\s*때|의\s*경우)\s', text[opened:at]))


# 인증 이름이 나와도 신청 조건이 아닌 경우: 우대·가점, 제외 대상, 소재지 설명(실측: "기업부설연구소 소재지만으로 인정되지 않으며"를
# 연구소가 있어야 하는 조건으로 읽어 맞게 쓴 "가능"을 "확인 필요 — 기업부설연구소 없음"으로 낮췄다)
_CERT_AFTER = re.compile(r'^[^.\n]{0,12}?(?:소재|주소|만으로|인정되지)')
_CERT_AROUND = re.compile(r'우대|가점|가산|제외')


# 기관 이름의 일부: "중소벤처기업부"·"중소벤처기업진흥공단"·"여성기업종합지원센터"·"사회적기업진흥원", 그리고 "중소·벤처기업"(둘 중 하나면 되는 대상)
# (12-09 실측: 소관 "중소벤처기업부"를 벤처기업이어야 하는 조건으로 읽어, 벤처 인증이 없는 회사의 "가능"을 "확인 필요 — 벤처기업 없음"으로 낮췄다)
_ORG_BEFORE = re.compile(r'중소\s*[·ㆍ,/]?\s*$')
_ORG_AFTER = re.compile(r'^\s*(?:부(?![가-힣])|부\s*(?:장관|소관|공고|고시)|진흥|협회|재단|공단|(?:종합\s*)?지원\s*센터|센터|확인\s*기관|정책|육성\s*(?:법|자금))')


# 인증이 없어도 된다는 말("특허를 보유하지 않은 기업도 신청 가능", "벤처 인증 여부 무관")은 조건이 아니다(코드 검토 12-09)
_CERT_NEGATED = re.compile(r'^[^.\n]{0,20}?(?:아니어도|없어도|않아도|무관|불문|상관\s*없|하지\s*않은\s*(?:기업|업체|곳)도|미보유\s*(?:기업|업체)도)')


def _mention_only(text: str, match: re.Match) -> bool:
    return bool(_CERT_NEGATED.search(text[match.end():match.end() + 30]) or _CERT_AFTER.search(text[match.end():match.end() + 16]) or _CERT_AROUND.search(text[max(0, match.start() - 20):match.end() + 20])
                or _ORG_BEFORE.search(text[max(0, match.start() - 4):match.start()]) or _ORG_AFTER.search(text[match.end():match.end() + 12]))


def _cert_checks(text: str, company: dict[str, Any]) -> list[tuple[str, str, str]]:
    held = company.get('certs') or []
    found = []
    for cert, pattern in _CERT_WORDS.items():
        hits = [match for match in re.finditer(pattern, text) if not _conditional(text, match.start()) and not _mention_only(text, match)]
        if not hits:
            continue
        if cert in held:
            found.append(('certs', 'ok', f'{cert} 보유'))
        elif held:                                       # 인증·보유를 적어 두었으면 적힌 것만 있다
            found.append(('certs', 'no', f'{cert} 없음'))
        else:
            found.append(('certs', 'missing', f'{cert} 여부 미입력'))
    return found


def _leader_checks(text: str, company: dict[str, Any]) -> list[tuple[str, str, str]]:
    held = company.get('leader') or []
    found = []
    for item, pattern in (('청년', r'청년\s*(?:창업|대표|기업|ceo|CEO|사업자)|만\s*39\s*세\s*이하\s*(?:대표|창업)|대표자?\s*(?:가|의|는)?\s*청년'),
                          ('여성', r'여성\s*(?:대표|기업인|창업)|대표자?\s*(?:가|의|는)?\s*여성')):
        if not re.search(pattern, text):
            continue
        name = interests.LEADER_NAMES[item]
        found.append(('leader', 'ok', f'대표자 {name}') if item in held else ('leader', 'no', f'대표자 {name} 아님') if held else
                     ('leader', 'missing', '대표자 미입력'))
    return found


# 상시근로자·매출 기준("상시근로자 5인 이상 50인 미만", "매출액 10억 원 이상"). 공고문은 기준 뒤에 "제외"·"우대"를 붙이거나(뜻이 뒤집히거나
# 신청 자격이 아니다), "또는"으로 다른 기준과 엮거나, "~인 경우"처럼 어떤 때만의 조건으로 적고, 고용·채용 인원이나 평균·수출·월 매출도 같은
# 모양으로 적는다. 그런 글은 셈하지 않고 값만 알린다(틀린 판정보다 판정 없음이 낫다)
_LIMIT = r'(이상|이하|미만|초과)'
_JOIN = r'\s*(?:~|-|–|,|및|이고|이면서|에서|부터)?\s*'
_HEAD_BOUND = rf'(\d[\d,]*)\s*(?:인|명)\s*{_LIMIT}'
_MONEY_BOUND = rf'(\d[\d,]*(?:\.\d+)?)\s*(조\s*원?|억\s*원?|천만\s*원?|백만\s*원?|만\s*원|원)\s*{_LIMIT}'
_SIZE_RULES = {
    'employees': (re.compile(rf'(?:상시\s*근로자|근로자|종업원|직원)(?:\s*수)?\s*(?:가|는|이|기준)?\s*({_HEAD_BOUND}(?:{_JOIN}{_HEAD_BOUND})?)'),
                  re.compile(_HEAD_BOUND)),
    'revenue': (re.compile(rf'(?:연\s*)?매출(?:액)?(?:\s*(?:규모|실적))?\s*(?:이|은|가|기준)?\s*({_MONEY_BOUND}(?:{_JOIN}{_MONEY_BOUND})?)'),
                re.compile(_MONEY_BOUND)),
}
_SIZE_BEFORE = re.compile(r'신규|추가|채용|고용|평균|누적|합계|수출|해외|월\s*$')         # 바로 앞: 다른 인원·다른 매출
_SIZE_AFTER = re.compile(r'채용|고용|창출|증가|감소|유지|이면')                               # 바로 뒤: 늘릴 인원, 어떤 때만
# 같은 문장 어디에든: 뜻이 뒤집히거나(…은 제외, 신청 불가) 자격이 아니거나(우대·가점) 다른 기준과 엮였다(또는, 중 하나)
_SIZE_SENTENCE = re.compile(r'제외|우대|가점|가산|불가|제한|않|아닌|경우|때|다만|단\s*,|또는|혹은|이거나|중\s*(?:하나|1|어느)|하나\s*이상')
_BREAK = re.compile(r'(?<!\d)\.|\.(?!\d)|[;\n]')      # 문장 끝(3.5억의 점은 아니다)
_UNIT_EOK = {'조': 10_000, '억': 1, '천만': 0.1, '백만': 0.01, '만': 0.0001, '원': 1e-8}      # 매출은 억 원으로 견준다
_TESTS = {'이상': lambda value, limit: value >= limit, '초과': lambda value, limit: value > limit,
          '이하': lambda value, limit: value <= limit, '미만': lambda value, limit: value < limit}


def _size_checks(text: str, company: dict[str, Any], key: str) -> list[tuple[str, str, str]]:
    """공고의 상시근로자·매출 기준을 내 정보와 견준다. 정확한 수면 그대로, 예전 구간이면 구간 전체가 기준의 한쪽에 있을 때만 충족·어긋남이라
    하고 걸치면 값만 알린다. 기준이 없거나 셈할 수 없는 글이면 빈 목록."""
    span = interests.size_range(key, company.get(key))
    if span is None:
        return []
    rule, bound = _SIZE_RULES[key]
    shown, name = interests.size_name(key, company.get(key)), '상시근로자' if key == 'employees' else '최근 매출'
    found: list[tuple[str, str, str]] = []
    for match in rule.finditer(text):
        start, end = match.start(), match.end()
        head = max((stop.end() for stop in _BREAK.finditer(text, 0, start)), default=0)
        tail = next((stop.start() for stop in _BREAK.finditer(text, end)), len(text))
        sentence = text[head:tail]
        if (_SIZE_BEFORE.search(text[max(0, start - 12):start]) or _SIZE_AFTER.search(text[end:end + 15]) or _SIZE_SENTENCE.search(sentence)
                or _conditional(text, start)):
            continue
        verdicts = []
        for part in bound.finditer(match[1]):
            if key == 'employees':
                limit, word = float(part[1].replace(',', '')), part[2]
            else:
                limit, word = float(part[1].replace(',', '')) * _UNIT_EOK[next(unit for unit in _UNIT_EOK if part[2].startswith(unit))], part[3]
            low, high = _TESTS[word](span[0], limit), _TESTS[word](span[1], limit)      # 기준은 한쪽으로만 커지므로 양 끝을 보면 된다
            verdicts.append(low if low == high else None)
        limit_text = ' '.join(match[1].split())
        if False in verdicts:
            entry = (key, 'no', f'{name} 어긋남({shown}, {limit_text})')
        elif all(verdicts):
            entry = (key, 'ok', f'{name} 충족({shown}, {limit_text})')
        else:
            entry = (key, 'value', f'{interests.FACTS[key]}({shown}) 대조')
        if entry not in found:
            found.append(entry)
    return found


def check(text: Any, company: dict[str, Any] | None, today: date | None = None) -> list[tuple[str, str, str]]:
    """자격 글과 내 정보의 대조. [(항목 키, ok|no|missing|value, 짧은 글)]. 내 정보가 비어 있으면 빈 목록."""
    if not company or not any(company.get(key) not in ('', None, []) for key in interests.FACTS):
        return []
    if isinstance(text, list):
        text = ' '.join(str(part) for part in text)
    text = _prepare(text)
    today = today or date.today()
    found: list[tuple[str, str, str]] = []
    region = _region_check(text, company)
    if region:
        found.append(('region', *region))
    found += _applicant_check(text, company)
    age = _age_check(text, company, today)
    if age:
        found.append(('founded', *age))
    for key in ('employees', 'revenue', 'industry'):
        sized = _size_checks(text, company, key) if key != 'industry' else []
        if sized:
            found += sized
            continue
        if key == 'employees' and any(entry[0] == 'employees' for entry in found):
            continue
        if not interests._NEEDS[key].search(text):
            continue
        value = company.get(key)
        if value in ('', None, []):
            found.append((key, 'missing', f'{interests.FACTS[key]} 미입력'))
        else:
            found.append((key, 'value', f'{interests.FACTS[key]}({interests._value(company, key, today)}) 대조'))
    found += _cert_checks(text, company)
    found += _leader_checks(text, company)
    return found


def describe(found: list[tuple[str, str, str]]) -> str:
    return ' · '.join(label for _, _, label in found) or '내 정보로 따질 조건을 글에서 찾지 못함'


CHECK_KEY = 'my_info_check'


def annotate(text: str, company: dict[str, Any] | None, today: date | None = None) -> str:
    """공고문 발췌 결과(JSON 글)의 공고마다 my_info_check(코드가 셈한 대조)를 붙인다. JSON 이 아니거나 내 정보가 비어 있으면 그대로."""
    if not company or not any(company.get(key) not in ('', None, []) for key in interests.FACTS):
        return text
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return text
    entries = data.get('results') if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return text
    touched = False
    for entry in entries:
        if isinstance(entry, dict) and entry.get('eligibility'):
            entry[CHECK_KEY] = describe(check(entry['eligibility'], company, today))
            touched = True
    return json.dumps(data, ensure_ascii=False) if touched else text
