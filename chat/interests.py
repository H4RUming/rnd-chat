"""내 정보: 사용자가 한 번 적어 두는 기업 정보(company)와 관심 분야 태그(tags).

- company: 소재지·기업 형태·설립일·상시근로자·최근 매출·업종·주력 제품·기술·인증·대표자. 모두 고르지 않아도 된다(비어 있으면 모름).
  소재지는 여러 곳(places: [{region 시도, city 시군구}], 본사·지사·공장 등)이고 region·city 는 그 첫 곳이다(예전 계정의 한 곳도 그대로 읽는다).
  업종도 여러 개(목록)다.
  상시근로자(명, 정수)와 최근 매출(억 원, 소수 가능, 0 = 매출 없음)은 사용자가 적은 수 그대로 둔다. 한동안 구간(EMPLOYEE_BANDS·
  REVENUE_BANDS 의 키, 예: '10-49')으로 고르게 했던 계정은 그 키를 그대로 읽고 보인다(구간에서 정확한 수를 지어내지 않는다). 업종은 정해 둔 12가지(INDUSTRIES) 가운데서 고르되, 예전에 적은 글(한 개)도 그대로 읽는다.
  업력은 저장하지 않고 설립일에서 그날그날 셈한다. 예전에 검색 조건에 두던 신청 주체(conditions.applicant)는 읽을 때 기업 형태로 옮긴다.
- tags: 관심 분야. 정해 둔 분야(TAXONOMY)는 검색어로 쓸 같은 말(동의어)이 붙어 있고, 목록에 없는 태그는 적힌 그대로 찾는다.
  데일리 보고의 주제(topics)와 같은 것이다(web.py 가 둘을 맞춘다). 설문에서는 TAG_GROUPS 의 묶음으로 보인다.
- 계정의 onboarding: 첫 설문을 어떻게 했는지(done = 고르고 찾기 시작, later = 나중에, 없음 = 아직). 없고 아는 기업 정보가 3개보다 적으면
  에이전트 대화 끝에 설문을 띄운다(needs_questionnaire).
- 모델에는 내 정보를 짧은 한국어로 알리고(note), 공고의 신청 자격을 이것과 대조해 "내 조건" 칸을 쓰게 한다. 판단에 필요한 정보가
  비어 있는데 "가능"이라 쓴 줄은 답을 내보내기 전에 "확인 필요"로 바로잡는다(fix_judgements).
- update_profile 도구: 질문 카드의 답처럼 사용자가 확인해 준 사실을 내 정보에 저장한다(다음에 다시 묻지 않게).
"""
from __future__ import annotations

from datetime import date
import json
import re
from typing import Any, Callable

from .tools import ToolResult

REGIONS = ('서울', '부산', '대구', '인천', '광주', '대전', '울산', '세종', '경기', '강원', '충북', '충남', '전북', '전남', '경북', '경남', '제주')
APPLICANTS = ('예비창업자', '개인사업자', '법인 중소기업', '중견기업', '대학·연구기관')
CERTS = ('벤처기업', '이노비즈', '메인비즈', '기업부설연구소', '연구전담부서', '여성기업', '장애인기업', '사회적기업', '특허 보유')
LEADERS = ('청년', '여성')                     # 대표자: 청년(만 39세 이하), 여성
NO_CERT, NO_LEADER = '없음', '해당 없음'        # 고르면 "목록의 것이 하나도 없다"(비워 두면 모름)
LEADER_NAMES = {'청년': '청년(만 39세 이하)', '여성': '여성'}
MAX_TAGS, TAG_CHARS = 20, 40                   # 태그 수와 길이(화면에서 직접 적는 태그는 20자까지. 에이전트가 더한 주제는 조금 길 수 있다)
CITY_CHARS, INDUSTRY_CHARS, PRODUCT_CHARS = 20, 40, 80
MAX_PLACES = 10                                # 소재지(본사·지사·공장 등) 수
MAX_EMPLOYEES, MAX_REVENUE = 1_000_000, 10_000_000      # 상한: 상시근로자 수(명), 최근 매출(억 원)
# 예전 구간: (저장된 키, 화면의 이름, 모델에 알리는 말). 새로 고르지는 않고, 이 키가 저장된 계정을 읽을 때와 사용자·모델이 구간으로만 답했을 때 쓴다.
# 경계(_FLOORS)는 구간의 양 끝을 셈할 때 쓴다(경계값은 위 구간: 10억 → 10–50억)
EMPLOYEE_BANDS: tuple[tuple[str, str, str], ...] = (
    ('1', '1인', '1인'), ('2-4', '2–4명', '2~4명'), ('5-9', '5–9명', '5~9명'), ('10-49', '10–49명', '10~49명'),
    ('50-99', '50–99명', '50~99명'), ('100-299', '100–299명', '100~299명'), ('300+', '300명 이상', '300명 이상'))
REVENUE_BANDS: tuple[tuple[str, str, str], ...] = (
    ('0', '매출 없음', '매출 없음'), ('<1', '1억 미만', '1억 원 미만'), ('1-10', '1–10억', '1억 원 이상 10억 원 미만'),
    ('10-50', '10–50억', '10억 원 이상 50억 원 미만'), ('50-120', '50–120억', '50억 원 이상 120억 원 미만'), ('120+', '120억 이상', '120억 원 이상'))
_EMPLOYEE_FLOORS = ((300, '300+'), (100, '100-299'), (50, '50-99'), (10, '10-49'), (5, '5-9'), (2, '2-4'), (0, '1'))
_REVENUE_FLOORS = ((120, '120+'), (50, '50-120'), (10, '10-50'), (1, '1-10'), (1e-9, '<1'), (0, '0'))
INDUSTRIES = ('제조업', '정보통신업(SW)', '전문·과학·기술 서비스', '도소매', '보건·의료', '농림어업', '건설', '운수·물류', '교육', '문화·콘텐츠',
              '숙박·음식', '그 밖의 업종')
ONBOARDING = ('done', 'later')                 # 첫 설문: 고르고 찾기 시작 | 나중에
ASK_BELOW = 3                                  # 아는 기업 정보가 이만큼보다 적으면 설문을 띄운다

# 관심 분야 → 검색어로 쓸 같은 말(검색 도구는 낱말 일치라 표기가 다른 자료가 빠진다). 뜻이 더 넓은 말은 넣지 않는다
TAXONOMY: tuple[tuple[str, tuple[str, ...]], ...] = (
    ('인공지능', ('AI', '인공지능', '머신러닝', '딥러닝')),
    ('생성형 AI', ('생성형', '생성AI', 'LLM', '거대언어모델', '초거대')),
    ('소프트웨어', ('소프트웨어', 'SW', 'SaaS')),
    ('빅데이터', ('빅데이터', '데이터바우처', '데이터 바우처', '공공데이터', '데이터 플랫폼')),
    ('클라우드', ('클라우드', 'SaaS', 'IaaS', 'PaaS')),
    ('사이버보안', ('정보보호', '정보보안', '사이버보안', '개인정보보호', '해킹')),
    ('메타버스', ('메타버스', 'XR', '가상현실', '증강현실', '확장현실')),
    ('블록체인', ('블록체인', 'NFT', '분산원장')),
    ('양자', ('양자컴퓨팅', '양자기술', '양자암호', '양자센서', '양자통신')),
    ('반도체', ('반도체', '시스템반도체', '팹리스', '파운드리')),
    ('디스플레이', ('디스플레이', 'OLED', '마이크로LED')),
    ('이차전지', ('이차전지', '2차전지', '배터리', '전고체')),
    ('미래 모빌리티', ('모빌리티', '자율주행', '전기차', 'UAM', '수소차', '도심항공')),
    ('자율주행', ('자율주행', '자율차', 'ADAS', '라이다')),
    ('전기차', ('전기차', '전기자동차', '전동화', '충전기')),
    ('자동차부품', ('자동차부품', '자동차 부품', '차량부품', '미래차')),
    ('수소', ('수소', '연료전지', '수전해')),
    ('신재생에너지', ('신재생', '재생에너지', '태양광', '풍력', '지열')),
    ('에너지효율', ('에너지효율', '에너지 효율', '에너지절감', 'ESS', '에너지저장')),
    ('탄소중립', ('탄소중립', '온실가스', '탄소저감', '넷제로', 'CCUS')),
    ('자원순환', ('자원순환', '재활용', '폐기물', '수처리', '대기오염')),
    ('로봇', ('로봇', '로보틱스', '협동로봇', '서비스로봇')),
    ('드론', ('드론', '무인기', '무인항공기', 'UAV')),
    ('우주항공', ('우주', '위성', '발사체', '항공우주', '항공기')),
    ('스마트제조', ('스마트공장', '스마트 공장', '스마트제조', '제조혁신', '제조AI')),
    ('소재·부품·장비', ('소재부품장비', '소부장', '소재·부품', '핵심소재', '뿌리기술')),
    ('기계·장비', ('기계장비', '산업기계', '공작기계', '건설기계')),
    ('조선·해양플랜트', ('조선', '선박', '해양플랜트', '친환경선박')),
    ('해양수산', ('해양', '수산', '어업', '양식', '수산식품')),
    ('바이오', ('바이오', '생명공학', '바이오헬스', '합성생물학')),
    ('제약·신약', ('신약', '제약', '의약품', '임상')),
    ('의료기기', ('의료기기', '체외진단', '진단기기', '의료장비')),
    ('디지털헬스', ('디지털헬스', '디지털 헬스', '헬스케어', '원격의료', '웰니스')),
    ('화장품·뷰티', ('화장품', '뷰티', '코스메틱')),
    ('식품', ('식품', '푸드테크', '가공식품', '기능성식품')),
    ('농식품', ('농식품', '농업', '농산물', '애그테크')),
    ('스마트팜', ('스마트팜', '스마트 팜', '스마트농업', '수직농장')),
    ('축산', ('축산', '가축', '낙농', '축산물')),
    ('산림', ('산림', '임업', '목재', '임산물')),
    ('콘텐츠', ('콘텐츠', '컨텐츠', '웹툰', '애니메이션', '캐릭터')),
    ('게임', ('게임', 'e스포츠', '이스포츠')),
    ('문화예술', ('문화예술', '공연', '전시', '예술인')),
    ('관광', ('관광', '여행', 'MICE', '숙박')),
    ('스포츠', ('스포츠', '체육', '레저')),
    ('패션·섬유', ('패션', '섬유', '의류', '텍스타일')),
    ('스마트시티·건설', ('스마트시티', '스마트 시티', '스마트건설', '건설기술')),
    ('물류·유통', ('물류', '유통', '공급망', '풀필먼트')),
    ('핀테크', ('핀테크', '금융기술', '간편결제', '디지털금융')),
    ('전자상거래', ('전자상거래', '이커머스', '라이브커머스', '온라인 판로')),
    ('수출·해외진출', ('수출', '해외진출', '해외 진출', '해외마케팅', '수출바우처')),
    ('창업', ('창업', '스타트업', '예비창업', '초기창업')),
    ('사회적경제', ('사회적경제', '사회적기업', '협동조합', '소셜벤처')),
    ('에듀테크', ('에듀테크', '이러닝', '교육 콘텐츠', '교육플랫폼')),
    ('통신·네트워크', ('5G', '6G', '이동통신', '네트워크', '위성통신')),
    ('사물인터넷', ('IoT', '사물인터넷', '센서')),
    ('방산', ('방산', '국방', '방위산업')),
    ('원자력', ('원자력', '원전', 'SMR', '소형모듈원자로')),
    ('재난안전', ('재난안전', '재난', '방재', '산업안전')),
)
# 예전 첫 만남의 분야 이름 → 지금 분야(글자 그대로 찾으면 잘 맞지 않는 것만)
ALIASES = {'AI·SW': '인공지능', '제조·소부장': '소재·부품·장비', 'AI': '인공지능', '소부장': '소재·부품·장비'}
# 설문에서 관심 분야를 보이는 묶음(TAXONOMY 의 이름을 모두 한 번씩)
TAG_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ('디지털', ('인공지능', '생성형 AI', '소프트웨어', '빅데이터', '클라우드', '사이버보안', '메타버스', '블록체인', '양자', '통신·네트워크', '사물인터넷')),
    ('바이오·헬스', ('바이오', '제약·신약', '의료기기', '디지털헬스', '화장품·뷰티')),
    ('모빌리티·제조', ('미래 모빌리티', '자율주행', '전기차', '자동차부품', '반도체', '디스플레이', '이차전지', '로봇', '드론', '우주항공', '스마트제조',
                  '소재·부품·장비', '기계·장비', '조선·해양플랜트', '방산')),
    ('에너지·환경', ('수소', '신재생에너지', '에너지효율', '탄소중립', '자원순환', '원자력', '재난안전')),
    ('농식품·생활', ('식품', '농식품', '스마트팜', '축산', '산림', '해양수산', '패션·섬유')),
    ('문화·서비스', ('콘텐츠', '게임', '문화예술', '관광', '스포츠', '에듀테크', '핀테크', '전자상거래', '물류·유통', '스마트시티·건설')),
    ('사업 단계', ('창업', '수출·해외진출', '사회적경제')),
)
# 신청 자격과 대조하는 기업 정보(gaps 가 비어 있는 것을 알리는 항목). 주력 제품·기술은 글자로 대조할 수 없어 따로 둔다(PRODUCT)
FACTS = {'region': '소재지', 'applicant': '기업 형태', 'founded': '설립일', 'employees': '상시근로자 수', 'revenue': '최근 매출',
         'industry': '업종', 'certs': '인증·보유', 'leader': '대표자'}
PRODUCT = '주력 제품·기술'


def same(text: str) -> str:
    """태그를 견줄 때 쓰는 모양(띄어쓰기·대소문자·가운뎃점을 가리지 않는다)."""
    return re.sub(r'[\s·ㆍ.,/]+', '', str(text)).lower()


_BY_KEY = {same(name): name for name, _ in TAXONOMY}
_WORDS = dict(TAXONOMY)


def names() -> list[str]:
    return [name for name, _ in TAXONOMY]


def canonical(tag: Any) -> str:
    """태그 하나를 다듬는다: 정해 둔 분야와 같으면 그 이름으로, 아니면 앞뒤 공백을 줄여 그대로."""
    text = ' '.join(str(tag or '').split())[:TAG_CHARS] if isinstance(tag, (str, int, float)) else ''
    if not text:
        return ''
    alias = ALIASES.get(text) or next((value for key, value in ALIASES.items() if same(key) == same(text)), '')
    return alias or _BY_KEY.get(same(text), text)


def clean_tags(value: Any) -> list[str]:
    """태그 목록(겹치는 것은 하나만, MAX_TAGS 까지). 쉼표로 이은 글도 받는다."""
    if isinstance(value, str):
        value = re.split(r'[,\n]+', value)
    found: list[str] = []
    for entry in value if isinstance(value, list) else []:
        tag = canonical(entry)
        if tag and same(tag) not in {same(known) for known in found}:
            found.append(tag)
    return found[:MAX_TAGS]


def query_words(tag: str) -> str:
    """그 태그로 찾을 때 검색어(`|` 로 이은 같은 말). 목록에 없는 태그는 적힌 그대로."""
    words = _WORDS.get(canonical(tag))
    return '|'.join(words) if words else canonical(tag)


# ── 기업 정보 ──────────────────────────────────────────────

class ProfileError(ValueError):
    """받아들일 수 없는 값. field: 어느 칸인지(화면이 그 칸을 짚는다)."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


EMPTY: dict[str, Any] = {'region': '', 'city': '', 'places': [], 'applicant': '', 'founded': '', 'employees': '', 'revenue': '', 'industry': [],
                         'product': '', 'certs': [], 'leader': []}
LABELS = {**FACTS, 'city': '시군', 'places': '소재지', 'product': PRODUCT}


def _short(value: Any, limit: int) -> str:
    return ' '.join(str(value).split())[:limit] if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ''


def _founded(value: Any, today: date) -> str:
    """설립일: 'YYYY-MM-DD' 또는 'YYYY-MM'(달까지만 알 때). '2022.3', '2022년 3월' 같은 표기도 받는다."""
    text = str(value or '').strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ''
    if not text:
        return ''
    found = re.fullmatch(r'(\d{4})\s*[-./년]\s*(\d{1,2})\s*(?:월)?(?:\s*[-./]?\s*(\d{1,2})\s*일?)?\.?', text)
    if not found:
        raise ProfileError('founded', '설립일은 "2022-03-15" 같은 날짜여야 합니다.')
    year, month, day = int(found[1]), int(found[2]), int(found[3] or 1)
    try:
        moment = date(year, month, day)
    except ValueError:
        raise ProfileError('founded', '설립일이 없는 날짜입니다.') from None
    if moment.year < 1900 or moment > today:
        raise ProfileError('founded', '설립일은 1900년부터 오늘까지만 됩니다.')
    return moment.isoformat() if found[3] else moment.isoformat()[:7]


_BANDS = {'employees': EMPLOYEE_BANDS, 'revenue': REVENUE_BANDS}
_FLOORS = {'employees': _EMPLOYEE_FLOORS, 'revenue': _REVENUE_FLOORS}
_UNKNOWN = {'', '모름', '알 수 없음', '미상', 'unknown'}


def _dash(text: str) -> str:
    """구간 이름을 견줄 모양: 띄어쓰기를 빼고 물결·대시를 '-' 로(2~4명 · 2–4명 · 2-4명)."""
    return re.sub(r'[~–—−]', '-', re.sub(r'\s+', '', text))


_NUMBER = re.compile(r'(-?[\d,]*\d(?:\.\d+)?)\s*(?:명|인|억\s*원?|원)?')      # 12 · 12명 · 1,200 · 3.5억 · 3억 원(휴대폰에서 단위·쉼표까지 적는다)


def _size(value: Any, field: str, spoken: bool = False) -> int | float | str:
    """상시근로자(명, 정수)·최근 매출(억 원)을 수로. 숫자나 "12명"·"1,200"·"3.5억 원" 같은 글은 그 수로, 예전 구간 키나 이름(10-49, 10–49명)은
    그 구간 키로 둔다. 비었거나 "모름"이면 ''. 글 "1"·"0" 은 예전 구간 키(1인·매출 없음)와 같아 구간으로 읽는데, spoken(update_profile 로
    들은 말)이면 수로 읽는다(설문 화면은 적은 수를 숫자로 보내고, 예전 구간은 키 그대로 돌려보낸다)."""
    if value is None:
        return ''
    if isinstance(value, bool):
        raise ProfileError(field, f'{FACTS[field]}는 숫자여야 합니다.')
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if text.lower() in _UNKNOWN:
            return ''
        found = _NUMBER.fullmatch(text)
        if not (spoken and found):
            for key, name, said in _BANDS[field]:
                if _dash(text) in (key, _dash(name), _dash(said)):
                    return key
        if not found:
            raise ProfileError(field, f'{FACTS[field]}는 숫자여야 합니다({"명" if field == "employees" else "억 원"} 단위).')
        number = float(found[1].replace(',', ''))
    else:
        raise ProfileError(field, f'{FACTS[field]}는 숫자여야 합니다.')
    limit = MAX_EMPLOYEES if field == 'employees' else MAX_REVENUE
    if number != number or not 0 <= number <= limit:
        raise ProfileError(field, f'{FACTS[field]}는 0부터 {limit:,.0f}까지만 됩니다.')
    if field == 'employees':
        if number != int(number):
            raise ProfileError(field, f'{FACTS[field]}는 정수여야 합니다.')
        return int(number)
    rounded = round(number, 4) or (0.0001 if number else 0.0)      # 만 원 단위까지. 아주 적어도 0(매출 없음)으로 만들지 않는다
    return int(rounded) if rounded == int(rounded) else rounded


def is_band(field: str, value: Any) -> bool:
    """저장된 값이 예전 구간 키인지(정확한 수가 아니다)."""
    return isinstance(value, str) and any(key == value for key, _, _ in _BANDS.get(field, ()))


def _figure(number: float) -> str:
    """1200 → "1,200", 3.5 → "3.5", 0.3 → "0.3"."""
    return f'{number:,.4f}'.rstrip('0').rstrip('.')


def size_name(field: str, value: Any) -> str:
    """화면·판정 칸에 적을 값: "12명", "3.5억 원", "매출 없음". 예전 구간이면 구간 이름("10–49명", "1–10억 원"). 모르면 빈 글."""
    if is_band(field, value):
        name = band_name(field, value)
        if field == 'employees':
            return name
        return name + ' 원' if name.endswith('억') else name.replace('억 ', '억 원 ')      # 1–10억 원 · 1억 원 미만 · 매출 없음
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return ''
    if field == 'employees':
        return f'{_figure(value)}명'
    return '매출 없음' if value == 0 else f'{_figure(value)}억 원'


def size_said(field: str, value: Any) -> str:
    """모델에 알리는 값: 정확한 수는 size_name 과 같고, 예전 구간은 경계를 풀어 쓴 말(1억 원 이상 10억 원 미만)."""
    return band_said(field, value) if is_band(field, value) else size_name(field, value)


def size_range(field: str, value: Any) -> tuple[float, float] | None:
    """(가장 작은 값, 가장 큰 값). 정확한 수면 둘이 같고, 예전 구간이면 그 구간의 양 끝(매출은 위 경계 바로 아래, 맨 위 구간은 끝이 없다).
    공고의 "N인 이상" 같은 기준과 견줄 때 쓴다. 모르면 None."""
    if is_band(field, value):
        floors = sorted(_FLOORS[field])
        at = next(index for index, (_, key) in enumerate(floors) if key == value)
        step = 1 if field == 'employees' else 1e-9
        top = floors[at + 1][0] - step if at + 1 < len(floors) else float('inf')
        return float(floors[at][0]), float(top)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value), float(value)


def band_name(field: str, key: Any) -> str:
    """구간 키 → 화면의 이름(10–49명). 모르는 키면 빈 글."""
    return next((name for band, name, _ in _BANDS.get(field, ()) if band == key), '')


def band_said(field: str, key: Any) -> str:
    """구간 키 → 모델에 알리는 말(1억 원 이상 10억 원 미만)."""
    return next((said for band, _, said in _BANDS.get(field, ()) if band == key), '')


def _industry(value: Any) -> list[str]:
    """업종 목록: 정해 둔 12가지와 같으면 그 이름으로(그 차례로), 아니면 적힌 글 그대로(예전에 자유롭게 적은 것, 뒤에). 예전 한 개(글)도 받는다."""
    items = value if isinstance(value, list) else [value]
    named, other = set(), []
    for item in items:
        text = _short(item, INDUSTRY_CHARS)
        name = next((name for name in INDUSTRIES if same(name) == same(text)), '')
        if name:
            named.add(name)
        elif text and text not in other:
            other.append(text)
    return [name for name in INDUSTRIES if name in named] + other[:3]


def _places(raw: dict[str, Any], strict: bool) -> list[dict[str, str]]:
    """소재지 목록 [{region, city}]. places 가 있으면 그것을, 없으면 예전 모양(region·city 한 곳)을 읽는다. 같은 곳은 한 번만,
    시군을 고른 시도에 시군 없이 또 적힌 것은 뺀다(대구 북구가 있으면 "대구"는 겹친다)."""
    given = raw.get('places')
    items = given if isinstance(given, list) else [{'region': raw.get('region'), 'city': raw.get('city')}]
    out: list[dict[str, str]] = []
    for item in items:
        item = item if isinstance(item, dict) else {'region': item} if isinstance(item, str) else {}
        region = _short(item.get('region'), 10)
        if not region:
            continue
        if region not in REGIONS:
            if strict:
                raise ProfileError('region', f'소재지(시도)는 {", ".join(REGIONS)} 가운데서 고릅니다.')
            continue
        place = {'region': region, 'city': _short(item.get('city'), CITY_CHARS)}
        if place not in out:
            out.append(place)
    out = [place for place in out if place['city'] or not any(other['region'] == place['region'] and other['city'] for other in out)]
    if len(out) > MAX_PLACES and strict:
        raise ProfileError('region', f'소재지는 {MAX_PLACES}곳까지 고를 수 있습니다.')
    return out[:MAX_PLACES]


def strict_industry(value: Any) -> str:
    """도구가 준 업종 가운데 정해 둔 12가지에 없는 것(쉼표로). 화면은 예전 글을 그대로 돌려보내므로 도구에서만 따진다."""
    items = value if isinstance(value, list) else [value]
    return ', '.join(str(item) for item in items if not any(same(name) == same(str(item)) for name in INDUSTRIES))[:60]


def place_names(company: dict[str, Any]) -> list[str]:
    """소재지마다 "대구 북구" 같은 이름."""
    return [' '.join(part for part in (place['region'], place['city']) if part) for place in company.get('places') or []]


def _choices(value: Any, allowed: tuple[str, ...], none: str, field: str, strict: bool) -> list[str]:
    if value in (None, ''):
        return []
    items = value if isinstance(value, list) else [value] if isinstance(value, str) else None
    if items is None:
        raise ProfileError(field, f'{FACTS[field]}는 목록이어야 합니다.')
    picked = [str(item).strip() for item in items if isinstance(item, str)]
    unknown = [item for item in picked if item not in allowed and item != none]
    if unknown and strict:
        raise ProfileError(field, f'{FACTS[field]}는 {", ".join(allowed)}, {none} 가운데서 고릅니다: {", ".join(unknown)[:60]}')
    if none in picked:
        return [none]
    return [item for item in allowed if item in picked]


def clean_company(raw: Any, strict: bool = True, today: date | None = None) -> dict[str, Any]:
    """받은 기업 정보를 다듬는다. strict 면 고를 수 없는 값·범위를 벗어난 숫자·틀린 날짜를 ProfileError 로 알리고, 아니면 버린다
    (저장해 둔 것을 읽을 때). 빈 값은 모름이다."""
    raw = raw if isinstance(raw, dict) else {}
    today = today or date.today()
    company = dict(EMPTY)

    def pick(field: str, work: Callable[[], Any]) -> None:
        try:
            company[field] = work()
        except ProfileError:
            if strict:
                raise
    company['places'] = _places(raw, strict)
    first = company['places'][0] if company['places'] else {'region': '', 'city': ''}
    company['region'], company['city'] = first['region'], first['city']
    applicant = _short(raw.get('applicant'), 20)
    if applicant and applicant not in APPLICANTS and strict:
        raise ProfileError('applicant', f'기업 형태는 {", ".join(APPLICANTS)} 가운데 하나입니다.')
    company['applicant'] = applicant if applicant in APPLICANTS else ''
    pick('founded', lambda: _founded(raw.get('founded'), today))
    pick('employees', lambda: _size(raw.get('employees'), 'employees'))
    pick('revenue', lambda: _size(raw.get('revenue'), 'revenue'))
    company['industry'] = _industry(raw.get('industry'))
    company['product'] = _short(raw.get('product'), PRODUCT_CHARS)
    pick('certs', lambda: _choices(raw.get('certs'), CERTS, NO_CERT, 'certs', strict))
    pick('leader', lambda: _choices(raw.get('leader'), LEADERS, NO_LEADER, 'leader', strict))
    return company


def company_of(profile: dict[str, Any]) -> dict[str, Any]:
    """계정에 저장된 것(profile)에서 기업 정보. 예전 검색 조건의 신청 주체는 기업 형태로 옮겨 읽는다."""
    company = clean_company(profile.get('company'), strict=False)
    old = (profile.get('conditions') or {}).get('applicant') if isinstance(profile.get('conditions'), dict) else ''
    if not company['applicant'] and old in APPLICANTS and 'company' not in profile:
        company['applicant'] = old
    return company


def age(founded: str, today: date | None = None) -> tuple[int, int] | None:
    """설립일에서 오늘까지의 업력(년, 개월). 설립일이 없으면 None."""
    if not founded:
        return None
    start = date.fromisoformat(founded if len(founded) == 10 else founded + '-01')
    today = today or date.today()
    months = (today.year - start.year) * 12 + today.month - start.month - (1 if today.day < start.day else 0)
    months = max(0, months)
    return months // 12, months % 12


def age_text(founded: str, today: date | None = None) -> str:
    """"업력 3년 2개월(2023-09 설립)"."""
    years_months = age(founded, today)
    if years_months is None:
        return ''
    years, months = years_months
    span = ' '.join(part for part in ((f'{years}년' if years else ''), (f'{months}개월' if months or not years else '')) if part)
    return f'업력 {span}({founded[:7]} 설립)'


def gaps(company: dict[str, Any]) -> list[str]:
    """비어 있는(모르는) 항목의 키. 예비창업자는 아직 기업이 아니라 설립일·인원·매출을 묻지 않는다."""
    skip = {'founded', 'employees', 'revenue'} if company.get('applicant') == '예비창업자' else set()
    return [key for key in FACTS if key not in skip and company.get(key) in ('', None, [])]


def known(company: dict[str, Any]) -> int:
    """아는(적어 둔) 기업 정보 항목 수(FACTS 가운데). 설문을 띄울지, 메일에 "회사 정보 고르기"를 붙일지 정할 때 쓴다."""
    return sum(company.get(key) not in ('', None, []) for key in FACTS)


def needs_questionnaire(profile: dict[str, Any]) -> bool:
    """에이전트 대화 끝에 첫 설문을 띄울지: 설문을 끝내거나 미룬 적이 없고(onboarding), 아는 기업 정보가 ASK_BELOW 개보다 적다.
    새 계정과, 기업 정보가 거의 빈 예전 계정 모두 한 번 보게 된다."""
    return profile.get('onboarding') not in ONBOARDING and known(company_of(profile)) < ASK_BELOW


def facts(company: dict[str, Any], today: date | None = None) -> list[str]:
    """내 정보를 한 줄씩(비어 있는 것은 빼고)."""
    lines = []
    if company['places']:
        names = place_names(company)
        lines.append(f'소재지: {" · ".join(names)}' + (f' ({len(names)}곳: 본사·지사·공장 등, 어느 곳이 본사인지는 모름)' if len(names) > 1 else ''))
    if company['applicant']:
        lines.append(f'기업 형태: {company["applicant"]}')
    if company['founded']:
        lines.append(age_text(company['founded'], today))
    if size_said('employees', company['employees']):
        lines.append(f'상시근로자: {size_said("employees", company["employees"])}')
    if size_said('revenue', company['revenue']):
        lines.append(f'최근 매출: {size_said("revenue", company["revenue"])}')
    if company['industry']:
        lines.append(f'업종: {", ".join(company["industry"])}')
    if company.get('product'):
        lines.append(f'{PRODUCT}: {company["product"]}')
    if company['certs']:
        lines.append('인증·보유: ' + ('없음(아래 목록의 것 모두 없음)' if company['certs'] == [NO_CERT] else
                                     ', '.join(company['certs']) + ' (그 밖의 인증·보유는 없음)'))
    if company['leader']:
        held = [] if company['leader'] == [NO_LEADER] else company['leader']
        lines.append('대표자: ' + ', '.join([*(LEADER_NAMES[item] for item in held), *(f'{LEADER_NAMES[item]} 아님' for item in LEADERS if item not in held)]))
    return lines


def summary(company: dict[str, Any], today: date | None = None) -> str:
    """화면용 한 줄(업력 포함)."""
    return ' · '.join(facts(company, today))


def note(company: dict[str, Any], tags: list[str] | None = None, today: date | None = None) -> str:
    """모델에 덧붙이는 내 정보. 적어 둔 것이 없으면 빈 글(그때는 "내 조건" 칸을 쓰지 않는다)."""
    today = today or date.today()
    lines = facts(company, today)
    if not lines:
        return ''
    missing = [FACTS[key] for key in gaps(company)] + ([] if company.get('product') else [PRODUCT])
    listing = '\n'.join(f'- {line}' for line in lines)
    if tags:
        listing += f'\n- 관심 분야: {", ".join(tags)}'
    if missing:
        listing += f'\n- 비어 있음(모름): {", ".join(missing)}'
    return f'''

사용자가 "내 정보"에 적어 둔 기업 정보입니다(오늘 {today.isoformat()} 기준, 업력은 셈해 둔 값). 공고의 신청 자격을 이것과 대조합니다.
{listing}
- 공고 표의 마지막 칸 "내 조건": 공고문의 신청 자격(get_history_requirements 발췌)을 위 정보와 대조해 가능 / 불가 / 확인 필요 가운데 하나와 이유
  (예: "가능 — 춘천 소재·중소기업·업력 4년", "불가 — 예비창업자 전용", "확인 필요 — 매출 미입력"). 따로 정한 것이 없으면 이유는 30자 안팎,
  불가인 공고도 표에 남기고 가능 → 확인 필요 → 불가 순(검색 조건이 정한 지역 순서가 있으면 그 안에서).
- 발췌의 공고마다 붙은 my_info_check 는 코드가 자격 글을 위 정보와 글자로 맞춰 본 결과입니다(충족 · 어긋남 · 미입력). 충족인 항목은 확인 필요의
  이유로 쓰지 않습니다(예: 춘천 회사에 "춘천·강릉 소재" 조건은 충족). 발췌 글과 다르면 발췌를 따릅니다.
- 판정은 위 정보의 항목(소재지·기업 형태·업력·상시근로자·매출·업종·주력 제품·기술·인증·대표자)으로 따질 수 있는 조건만 봅니다. 그런 조건이 모두 충족이면 "가능"입니다.
  - 상시근로자·매출은 구간 값: 기준이 구간 안에 걸려 정할 수 없으면(예: 10~49명인데 "30인 이상") "확인 필요".
  - 소재지가 여러 곳이면 그 가운데 한 곳이라도 공고의 지역 조건에 맞으면 충족. 본사 소재를 따로 요구하는데 맞는 곳이 본사인지 모르면 확인 필요.
  - 업종이 여러 개면 그 가운데 하나라도 공고가 받는 업종이면 충족.
  - 업력 조건(창업 n년 이내·미만 등)은 위의 업력으로(업력이 n년보다 짧으면 충족). 인증·보유와 대표자는 적힌 것만 해당, 나머지는 해당 없음.
    다만 인증·보유는 고를 수 있는 목록({", ".join(CERTS)})만 적는 칸입니다. 목록에 없는 요건(의료기기 품목허가, 수행 실적, 시설·장비,
    면허·등록 등)은 위 정보로 알 수 없으니, 그런 요건이 판정을 가르면 불가가 아니라 "확인 필요"입니다.
  - "불가"는 위 정보로 공고의 신청 자격과 분명히 어긋남을 알 때만 씁니다(예: 소재지·기업 형태가 다름, 업력 초과).
  - 공고가 대상 기업의 제품·기술을 정해 두면(예: "AI 의료기기 제조 기업", "슬립테크 기업", "의료로봇 개발 기업") 위의 주력 제품·기술과 대조합니다.
    맞으면 충족, 분명히 다른 분야면 불가, 애매하면 확인 필요. 주력 제품·기술이 비어 있으면 그런 조건은 "확인 필요 — 주력 제품·기술 미입력".
  - 그 밖의 사업 내용 조건(AI 도입 수요, 수출 계획, 과제 주제처럼 위 정보에 없는 것)은 판정을 미루는 이유가 아니라 덧붙임(예: "가능 — 강원 소재·중소기업, AI 도입 과제 필요").
- "확인 필요"는 판단에 필요한 항목이 비어 있거나 위 정보만으로 정할 수 없을 때만(예: 업종이 비어 있는데 제조업만 받음 → "확인 필요 — 업종 미입력").
  비어 있는 항목을 짐작으로 채우기 금지, 신청 자격에 없는 조건을 이유로 만들기 금지.
- 표를 쓰기 전에 셉니다: 표에 실을 공고 가운데 3건 이상이 같은 빈 항목 하나 때문에 확인 필요가 되면(예: 여러 공고가 제조업·정보통신업만 받는데
  업종이 비어 있음), 표를 쓰지 말고 그 빈 항목만 ask_user 로 묻습니다(한 번에 1~3개, 고를 수 있는 답으로). 답을 받으면 update_profile 로 저장한 뒤
  표를 씁니다. 한두 건에만 걸리는 항목은 묻지 않고 확인 필요로 둡니다.'''


# ── 판정 칸 바로잡기 ────────────────────────────────────────

_REGION_WORDS = '|'.join(REGIONS)
_FACT_WORDS = {'region': '소재지', 'applicant': '기업\\s*형태', 'founded': '설립|업력', 'employees': '근로자|인원|직원', 'revenue': '매출',
               'industry': '업종', 'certs': '인증', 'leader': '대표자'}      # 판정 칸의 "○○ 미입력"이 어느 항목인지
# 실측(12-09): 인증·보유에 벤처기업이 적혀 있는데 "기업부설연구소 보유 법인사업자, 보유 여부 미입력". 인증 이름으로도 그 항목을 알아본다
_STALE_WORDS = {**_FACT_WORDS, 'certs': r'인증|벤처|이노비즈|메인비즈|기업\s*부설\s*연구소|연구\s*전담\s*부서|여성\s*기업|장애인\s*기업|사회적\s*기업|특허'}
# 공고문의 자격 조건이 어느 항목으로 판단되는지(그 항목이 비어 있으면 "가능"이라 쓸 수 없다)
_NEEDS = {
    'region': re.compile(rf'소재|본사|사업장|관내|도내|지역\s*(?:기업|업체|제한)|(?:{_REGION_WORDS})[가-힣]{{0,6}}\s*(?:내|소재|기업|업체|지역)'),
    'applicant': re.compile(r'중소\s*기업|중견\s*기업|예비\s*창업|개인\s*사업자|법인|대학|연구\s*기관|소상공인|스타트업|창업\s*기업'),
    'founded': re.compile(r'업력|창업\s*(?:후\s*)?\d+\s*년|설립\s*(?:후\s*)?\d+\s*년|\d+\s*년\s*(?:이내|미만|이하|경과)|초기\s*창업|창업\s*초기'),
    'employees': re.compile(r'상시\s*근로자|근로자\s*수|종업원|직원\s*수|\d+\s*인\s*(?:이상|이하|미만)'),
    'revenue': re.compile(r'매출'),
    'industry': re.compile(r'업종|제조\s*(?:업|기업|업체|분야)|KSIC|표준산업분류|업태'),
    'certs': re.compile(r'벤처|이노비즈|메인비즈|기업\s*부설\s*연구소|연구\s*전담\s*부서|여성\s*기업|장애인\s*기업|사회적\s*기업|특허'),
    # "청년기업의 경우 … 추가 제출"처럼 해당할 때만 붙는 말은 대표자 조건이 아니다(실측: 데일리 보고에서 가능 → 대표자 미입력으로 잘못 낮춤)
    'leader': re.compile(r'청년(?!\s*(?:기업|창업자|대표자?)?\s*(?:의|은|는|인)\s*경우)|만\s*\d+\s*세|여성\s*대표|대표자?\s*(?:가|의|는)?\s*여성'),
}
_ROW = re.compile(r'^\s*\|.*\|\s*$')
_RULE = re.compile(r'^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$')
_POSSIBLE = re.compile(r'^[\s*_]*가능(?![가-힣])')


def _cells(row: str) -> list[str]:
    return [cell.strip() for cell in row.strip().strip('|').split('|')]


def unknown_needs(text: str, missing: list[str]) -> list[str]:
    """글(자격 조건·이유)이 기대는 항목 가운데 비어 있는 것의 이름."""
    return [FACTS[key] for key in FACTS if key in missing and _NEEDS[key].search(text or '')]


_AGE_RULE = re.compile(r'(?:창업|설립|업력)[^|]{0,14}?(\d{1,2})\s*년\s*(이내|미만|이하|초과|이상)|(\d{1,2})\s*년\s*(이내|미만|이하)[^|]{0,6}?(?:창업|설립)')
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
_UNFIELD = re.compile(r'([^,·(—]{0,30}?)\s*(여부|해당\s*여부)\s*(?:는|은|가|이)?\s*미입력')


def _unfield(cell: str) -> str:
    """"○○ 여부 미입력"인데 ○○ 가 내 정보의 칸이 아니면(의료기기 품목허가, 신산업 분야 등) "미확인"으로 바꾼다. "미입력"은 사용자가 채울 수 있는
    칸이 비었다는 뜻이라, 칸이 없는 것에 쓰면 사실과 다르다(12-09 실측: "의료기기 품목허가 보유 여부 미입력")."""
    def repair(found: re.Match) -> str:
        subject = _subject(found[1])                     # 실측(12-09): 앞 절의 "국내 소재"를 보고 품목허가의 미입력을 남겼다
        if _GROWTH.search(subject):                      # 증가율·성장성은 내 정보 칸이 아니다(매출이란 말이 들어 있어도. 내 정보는 지금 값만)
            return f'{found[1]} {found[2]} 미확인' if found[1].strip() else f' {found[2]} 미확인'
        if (any(re.search(words, subject) for words in _STALE_WORDS.values()) or re.search(PRODUCT.split('·')[0], subject)
                or any(pattern.search(subject) for pattern in _NEEDS.values())):     # "중소기업 여부", "창업 7년 이내 여부", "강원 소재 여부"도 내 정보 칸이다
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


def age_check(requirement: str, founded: str, today: date | None = None) -> bool | None:
    """신청 자격의 업력 조건(창업 7년 이내 등)을 설립일로 따진다. 충족하면 True, 못 하면 False, 조건이나 설립일이 없으면 None."""
    found = _AGE_RULE.search(requirement or '')
    years_months = age(founded, today) if founded else None
    if not found or years_months is None:
        return None
    limit, word = (int(found[1]), found[2]) if found[1] else (int(found[3]), found[4])
    months, bound = years_months[0] * 12 + years_months[1], limit * 12
    return {'이내': months <= bound, '이하': months <= bound, '미만': months < bound, '초과': months > bound, '이상': months >= bound}[word]


def fix_judgements(answer: str, missing: list[str] | None, company: dict[str, Any] | None = None, today: date | None = None) -> tuple[str, int]:
    """표의 "내 조건" 칸을 내 정보와 기계적으로 맞춘다. 바꾼 줄 수를 함께 돌려준다. missing 이 None 이면(내 정보를 모르는 실행) 건드리지 않는다.
    - "가능"인데 그 줄의 신청 자격이나 이유가 비어 있는 항목에 기대면 "확인 필요 — ○○ 미입력"(모르는 사실로 가능이라 하지 않는다).
    - 공고가 제품·기술을 정해 두었는데(의료기기 제조기업 등) 주력 제품·기술이 비어 있으면 "가능"을 "확인 필요 — 주력 제품·기술 미입력"으로.
    - 업력 조건은 설립일로 셈해 본다: 조건을 못 채우는데 "가능"이거나, 채우는데 업력을 이유로 "불가"라 했으면 "확인 필요"로 낮추고 셈한 업력을 적는다
      (실측: 업력 4년 9개월인데 "불가 — 창업 7년 미만(업력 4년 9개월)"). 코드는 가능·불가를 단정하지 않는다(다른 조건은 모른다)."""
    if missing is None or '|' not in (answer or ''):
        return answer, 0
    from . import matching                             # matching 이 이 모듈을 읽으므로 여기서 읽는다
    founded = (company or {}).get('founded') or ''
    lines, fixed = (answer or '').split('\n'), 0
    judge = need = -1
    for index, line in enumerate(lines):
        if _RULE.match(line) and index and _ROW.match(lines[index - 1]):
            header = _cells(lines[index - 1])
            judge = next((at for at, cell in enumerate(header) if re.search(r'내\s*(?:정보|조건)', cell)), -1)
            need = next((at for at, cell in enumerate(header) if re.search(r'자격|신청\s*주체|지원\s*대상', cell)), -1)
            continue
        if not _ROW.match(line):                          # 표가 끝났다
            judge = need = -1
            continue
        if judge < 0:
            continue
        cells = _cells(line)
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
            named = [key for key in FACTS if re.search(_STALE_WORDS[key], stale[1])]
            known, still = [key for key in named if key not in missing], [FACTS[key] for key in named if key in missing]
            if known:
                cells[judge] = '확인 필요 — ' + ', '.join([*(f'{FACTS[key]}({_value(company, key, today)}) 대조' for key in known),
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
        settled = {key for key in FACTS if any(entry[0] == key for entry in found) and all(entry[1] == 'ok' for entry in found if entry[0] == key)}
        if not possible and not impossible:
            relaxed = _relax(cells[judge], found, settled, company)
            if relaxed is None:
                continue
            cells[judge] = relaxed
            indent = line[:len(line) - len(line.lstrip())]
            lines[index] = indent + '| ' + ' | '.join(cells) + ' |'
            fixed += 1
            continue
        lacking = unknown_needs(cells[judge] + ' ' + requirement, missing) if possible else []
        meets = age_check(requirement + ' ' + cells[judge], founded, today)
        span = age_text(founded, today).split('(')[0] if founded else ''
        against = [label for _, verdict, label in found if verdict == 'no']
        place = next((label for key, verdict, label in found if key == 'region' and verdict == 'ok'), '')
        if lacking:
            cells[judge] = f'확인 필요 — {"·".join(lacking[:3])} 미입력'
        elif possible and meets is False:
            cells[judge] = f'확인 필요 — 업력 조건 확인({span})'
        elif possible and against:                       # 코드가 맞춰 보니 어긋나는 조건이 있다(예: 대구 소재 조건인데 가능)
            cells[judge] = f'확인 필요 — {"·".join(against[:2])}'
        elif possible and company is not None and not company.get('product') and _PRODUCT_RULE.search(requirement + ' ' + cells[judge].split('—')[-1]):
            cells[judge] = f'확인 필요 — {PRODUCT} 미입력'      # 제품·기술 조건인데 주력 제품·기술을 모른다(실측: 의료기기·슬립테크 조건)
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


_STAGE_WORDS = {word for name, words in TAXONOMY if name in dict(TAG_GROUPS)['사업 단계'] for word in (name, *words)}
_PRODUCT_WORDS = sorted({word for name, words in TAXONOMY for word in (name, *words) if word not in _STAGE_WORDS} | {'슬립테크', '푸드테크', '의료로봇', '디지털치료제'},
                        key=len, reverse=True)
# 공고가 대상 기업의 제품·기술을 정해 둔 조건(예: "의료기기 제조기업", "슬립테크 기업", "로봇 개발 업체"). 주력 제품·기술을 모르면 "가능"이라 쓸 수 없다
_PRODUCT_RULE = re.compile('(?:' + '|'.join(re.escape(word) for word in _PRODUCT_WORDS) + r')\s*(?:제품\s*)?(?:제조|개발|생산|서비스|솔루션|분야|관련)?\s*(?:기업|업체|스타트업)')
_BONUS = re.compile(r'우대|가점|가산')
_LIMITED = re.compile(r'대상|한정|전용|만\s|제한|소재\s*(?:기업|법인)')
_CITES_PLACE = re.compile(rf'소재|지역|관내|본사|주소|{_REGION_WORDS}')
# 판정 칸의 이유 한 조각이 어느 항목을 말하는지(_FACT_WORDS 에 인증·소재지의 다른 말을 더한 것)
_PART_WORDS = {**_FACT_WORDS, 'region': rf'소재|지역|관내|본사|주소|{_REGION_WORDS}', 'certs': r'인증|벤처|이노비즈|메인비즈|연구소|확인서',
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
    named = [place['city'] for place in (company or {}).get('places') or [] if place.get('city')] + [inner for _, verdict, label in found if verdict == 'ok' for inner in re.findall(r'\(([^()]*)\)', label)]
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

def profile_state(local: Any) -> tuple[list[str] | None, dict[str, Any] | None]:
    """답을 고칠 때 쓰는 (비어 있는 항목, 기업 정보). local.profile 이 기업 정보를 돌려주는 함수면 지금 값을 읽는다(그 차례에 update_profile 로
    바뀐 것까지). 내 정보를 모르는 실행이면 (None, None)."""
    read = getattr(local, 'profile', None)
    if callable(read):
        company = read()
        return gaps(company), company
    return getattr(local, 'profile_gaps', None), getattr(local, 'profile_company', None)


def _value(company: dict[str, Any], key: str, today: date | None = None) -> str:
    """판정 칸에 적을 짧은 값(예: "12명", "업력 4년 9개월")."""
    value = company.get(key)
    if key == 'founded':
        return age_text(value, today).split('(')[0]
    if key in ('employees', 'revenue'):
        return size_name(key, value)                       # 12명 · 3.5억 원 · 매출 없음 · 예전 구간이면 10–49명 · 1–10억 원
    if key == 'region':
        return '·'.join(place_names(company)) or ' '.join(part for part in (value, company.get('city')) if part)
    if isinstance(value, list):
        return '·'.join(value)
    return str(value or '')[:20]


_MISSING = re.compile(r'확인\s*필요\s*[—–-]\s*([^|]*?)\s*미입력')
ASK_AT = 3                                         # 표의 이만큼 줄이 같은 빈 항목 때문에 확인 필요면, 표를 내기 전에 그 항목을 묻는다


def common_gap(answer: str, missing: list[str] | None) -> tuple[str, int] | None:
    """표의 "내 조건" 칸에서 "확인 필요 — ○○ 미입력"이 가장 많은 빈 항목과 그 줄 수(ASK_AT 줄 이상일 때만). 내 정보에서 실제로 비어 있는
    항목만 센다(missing 이 None 이면 보지 않는다)."""
    if missing is None:
        return None
    names = {FACTS[key] for key in missing}
    counts: dict[str, int] = {}
    for line in (answer or '').split('\n'):
        if not _ROW.match(line) or _RULE.match(line):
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


# ── update_profile 도구 ─────────────────────────────────────

NAME = 'update_profile'
SPEC = {'type': 'function', 'function': {
    'name': NAME,
    'description': f'''사용자의 "내 정보"(기업 정보)에 사용자가 확인해 준 사실을 저장한다. 저장하면 다음 질문부터 신청 자격 판단에 쓰이고, 사용자 화면의 내 정보에도 보인다.
질문 카드(ask_user)의 답이나 사용자의 말로 알게 된 것만 저장한다. 짐작한 것, "모름"·"건너뜀" 같은 답, 한 공고에만 해당하는 답은 저장하지 않는다.
바꿀 항목만 주면 나머지는 그대로 남는다. 내 정보에 없는 사정(취향, 빼 달라는 것 등)은 save_note 로 메모한다(그 도구가 있는 대화에서).

- places: 소재지 전체 목록(본사·지사·공장·연구소 등). 곳마다 region(시도: {", ".join(REGIONS)})과 city(시·군·구, 예: "춘천", 모르면 비움).
  주면 목록 전체가 바뀌므로 이미 저장된 곳도 함께 준다.
- applicant: 기업 형태({", ".join(APPLICANTS)}).
- founded: 설립일 "YYYY-MM-DD" 또는 달까지만 알면 "YYYY-MM". 업력은 여기서 셈하므로 업력만 들었으면 저장하지 않는다.
- employees: 상시근로자 수. 들은 수 그대로(명, 정수, 예: 12). 사용자가 구간으로만 답했으면({", ".join(name for _, name, _ in EMPLOYEE_BANDS)}) 그 구간 이름을 주고, 구간 안의 수를 지어내지 않는다.
- revenue: 최근 매출. 들은 금액 그대로(억 원, 예: 3.5, 3천만 원이면 0.3, 매출이 없으면 0). 사용자가 구간으로만 답했으면({", ".join(name for _, name, _ in REVENUE_BANDS)}) 그 구간 이름을 주고, 금액을 지어내지 않는다.
- industry: 업종의 전체 목록. {", ".join(INDUSTRIES)} 가운데 해당하는 것 모두(여러 업종을 하면 여럿).
- product: 주력 제품·기술 한 줄({PRODUCT_CHARS}자 이내, 예: "AI 기반 수면무호흡 진단 SW", "식품용 포장재 제조"). 공고의 제품·기술 조건을 대조하는 데 쓴다.
- certs: 보유한 인증·자격의 전체 목록({", ".join(CERTS)}). 하나도 없으면 ["{NO_CERT}"].
- leader: 대표자에 해당하는 것의 전체 목록(청년 = 만 39세 이하, 여성). 둘 다 아니면 ["{NO_LEADER}"].''',
    'parameters': {'type': 'object', 'properties': {
        'places': {'type': 'array', 'items': {'type': 'object', 'properties': {'region': {'type': 'string', 'enum': list(REGIONS)}, 'city': {'type': 'string'}},
                                                  'required': ['region']}},
        'applicant': {'type': 'string', 'enum': list(APPLICANTS)},
        'founded': {'type': 'string', 'description': '"YYYY-MM-DD" 또는 "YYYY-MM"'},
        'employees': {'type': 'string', 'description': '수(명, 예: "12"). 구간으로만 들었으면 구간 이름'},
        'revenue': {'type': 'string', 'description': '금액(억 원, 예: "3.5"). 구간으로만 들었으면 구간 이름'},
        'industry': {'type': 'array', 'items': {'type': 'string', 'enum': list(INDUSTRIES)}}, 'product': {'type': 'string'},
        'certs': {'type': 'array', 'items': {'type': 'string', 'enum': [*CERTS, NO_CERT]}},
        'leader': {'type': 'array', 'items': {'type': 'string', 'enum': [*LEADERS, NO_LEADER]}}}}}}


def update(arguments: dict[str, Any], load: Callable[[], dict[str, Any]], save: Callable[[dict[str, Any]], None],
           today: date | None = None) -> ToolResult:
    """update_profile: 준 항목만 바꿔 저장한다(화면에서 고칠 때와 같은 검사)."""
    given = {key: value for key, value in (arguments or {}).items() if key in EMPTY and value not in (None, '', [])}
    if not given:
        return ToolResult(f'저장할 항목이 없습니다. {", ".join(EMPTY)} 가운데 확인한 것만 주세요.', is_error=True)
    before = load()
    if 'city' in given and not given.get('region'):
        return ToolResult('소재지는 places 로 줍니다(곳마다 region 과 city).', is_error=True)
    if 'region' in given and 'places' not in given:      # 예전 모양(한 곳): 저장된 소재지에 더한다
        given['places'] = [*(before.get('places') or []), {'region': given['region'], 'city': given.get('city', '')}]
    for key in ('region', 'city'):
        given.pop(key, None)
    if 'industry' in given and isinstance(given['industry'], str):
        given['industry'] = [given['industry']]
    try:
        for key in ('employees', 'revenue'):          # 모델이 준 "1"·"0" 은 들은 수다(예전 구간 키 1인·매출 없음으로 읽지 않는다)
            if key in given:
                given[key] = _size(given[key], key, spoken=True)
        company = clean_company({**before, **given}, strict=True, today=today)
        if 'industry' in given and strict_industry(given['industry']):
            raise ProfileError('industry', f'업종은 {", ".join(INDUSTRIES)} 가운데서 고릅니다: {strict_industry(given["industry"])}')
    except ProfileError as exc:
        return ToolResult(f'{exc} 고쳐서 다시 호출하세요.', is_error=True)
    save(company)
    saved = list(dict.fromkeys(LABELS[key] for key in given))
    result = {'saved': saved, 'profile': facts(company, today), 'missing': [FACTS[key] for key in gaps(company)],
              'note': '내 정보에 저장했습니다. 다음 질문부터 이 정보로 신청 자격을 판단합니다.'}
    return ToolResult(json.dumps(result, ensure_ascii=False), summary={'profile': ', '.join(saved)})


__all__ = ['REGIONS', 'APPLICANTS', 'CERTS', 'LEADERS', 'NO_CERT', 'NO_LEADER', 'TAXONOMY', 'TAG_GROUPS', 'MAX_TAGS', 'TAG_CHARS', 'FACTS', 'PRODUCT',
           'EMPLOYEE_BANDS', 'REVENUE_BANDS', 'INDUSTRIES', 'ONBOARDING', 'NAME', 'SPEC', 'band_name', 'band_said', 'is_band', 'size_name', 'size_said', 'size_range', 'known', 'needs_questionnaire',
           'ProfileError', 'same', 'names', 'canonical', 'clean_tags', 'query_words', 'clean_company', 'company_of', 'age', 'age_text', 'gaps',
           'facts', 'summary', 'note', 'place_names', 'unknown_needs', 'age_check', 'fix_judgements', 'common_gap', 'ask_note', 'profile_state', 'update']
