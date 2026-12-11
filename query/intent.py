"""규칙 기반 의도 분류 + 파라미터 추출.

LLM 없이 키워드 규칙으로 템플릿을 고른다. 모호하면 조용히 추측하지 않고
needs_clarification, 지원 범위 밖이면 unsupported를 돌려준다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from .catalog import GROUP_NAMES, Catalog, Clarification, Resolved, flex_sub
from .timeparse import Period, PeriodClarification, PeriodError, parse_period

MAX_TOP_N = 50


@dataclass
class Parse:
    """의도·파라미터 해석 결과. status가 ok일 때만 실행으로 진행."""
    status: str                     # ok | needs_clarification | unsupported | error
    template_id: str | None = None
    intent: str | None = None
    resolved: Resolved | None = None
    period: Period | None = None
    top_n: int | None = None
    threshold: float | None = None   # temp_over 전용 (예: 45.0)
    threshold_op: str | None = None  # 이상|초과|넘|이하|미만
    clarification: dict | None = None
    error: dict | None = None
    caveats: list = field(default_factory=list)


def _has(text: str, *words) -> bool:
    return any(w in text for w in words)


def _clar(reason: str, choices: list, followups: list | None = None) -> Parse:
    return Parse("needs_clarification",
                 clarification={"reason": reason, "choices": choices,
                                "followups": followups or []})


def _unsupported(reason: str, fallback_eligible: bool = True,
                  report_redirect: dict | None = None,
                  menu_fallback: dict | None = None) -> Parse:
    """fallback_eligible=False: 미지원 '데이터' 요청 — LLM 폴백으로도 우회 불가.
    menu_fallback: 키워드가 애매해 지표 메뉴로 되물으려던 상황 — LLM이 먼저
    질문 요지를 파악해 답을 시도하고(service.ask), 그래도 못 답하면(기술적
    오류·일반 지식도 없음) 이 메뉴를 최후 수단으로 보여준다(code=ambiguous_metric)."""
    err = {"code": "unsupported", "message": reason,
           "fallback_eligible": fallback_eligible}
    if report_redirect is not None:
        err["report_redirect"] = report_redirect
    if menu_fallback is not None:
        err["code"] = "ambiguous_metric"
        err["menu_fallback"] = menu_fallback
    return Parse("unsupported", error=err)


# 장비가 필수인 시계열 템플릿
DEVICE_REQUIRED = {"temp_series", "battery_series"}
# 현장 지정 없이 그냥 두면 조용히 '전체 집계'로 답해버리는 포괄 요약 템플릿 —
# 특정 현장만 보고 싶었을 가능성이 있어 '전체'도 선택지로 주고 먼저 물어본다
FACTORY_CHOICE_OPTIONAL = {"signals_summary", "overview"}
# 일 단위(agg_daily) 템플릿 — 기간을 날짜 경계로 해석
DAY_LEVEL = {"outage_daily", "temp_max_daily", "coverage", "temp_avg_daily",
             "temp_min_daily", "silent_devices", "factory_overview",
             "error7_daily"}

# 온도 임계값 패턴 (예: "45도 이상", "100℃ 초과") — temp_over 템플릿 라우팅·추출 공용
_RE_TEMP_THRESHOLD = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:도|℃)\s*(이상|초과|넘|이하|미만)")

# "불 몇 번 났어?"처럼 '불'과 '났/나'가 "몇 번" 등으로 떨어져 있어 _FIRE_CASUAL의
# 단순 부분 문자열 검사("불났"·"불나"·"불난")로는 안 잡히는 화재 질의 — 기업검토
# 60문항 Q44("오늘 1층에서 불 몇 번 났어?")가 템플릿도 LLM 폴백도 전부 거치지 않고
# 막다른 unsupported로 빠지다가, --llm 경로에서도 공급자 쿼터 소진 시 완전히
# 답을 못 주던 사각지대를 메운다.
_RE_FIRE_GAP = re.compile(r"불.{0,10}?몇\s*번.{0,6}?(?:났|나)")

# 설비/센서와 전혀 무관한 잡담·인사·감정 표현("졸려", "배고프다" 등) — 이전엔
# 아무 매칭도 안 돼 LLM 폴백까지 내려가서 비용을 쓰고도 엉뚱한 일반 상식
# 답변만 나왔다(세션 맥락이 있으면 심지어 이전 장비명까지 잘못 붙었다).
# 문장 전체가 정확히 이런 혼잣말/인사일 때만 막는다(앵커 ^...$) — "졸린데
# 그래도 체크해줘"처럼 뒤에 실제 요청이 붙으면 매칭되지 않고, 오타난 설비
# 질문("온돈 추이 알려줘" 등)은 이 목록에 아예 없는 단어라 걸릴 일이 없다.
_OFF_TOPIC_RE = re.compile(
    r"^\s*(?:안녕|하이|헬로|ㅎㅇ|ㅎㅎ|ㅋㅋ+)\s*[.!?~ㅋㅎ]*\s*$"
    r"|^\s*(?:졸려|졸리다|피곤해|피곤하다|힘들어|힘들다|배고파|배고프다|"
    r"출출해|심심해|심심하다|우울해|우울하다|행복해|기분\s*(?:좋|나쁘)\S*|"
    r"고마워|감사(?:해요|합니다)|수고(?:하셨습니다|했어요?)|반가워|반갑습니다|"
    r"사랑해|잘\s*가|안녕히\s*(?:가세요|계세요))\s*[.!?~]*\s*$")

# 질문/요청처럼 보이는 문장인지 판별(물음표·되묻기 어미·요청 동사·도메인
# 키워드) — 현장/장비 "이름만" 던진 경우(예: "예시 장비")는 이걸로 걸러서
# LLM에게 먼저 물어보지 않고 바로 지표 메뉴로 보낸다. 이름만 던진 문장을
# LLM에 그대로 넘기면 "이 현장/장비가 뭐 하는 곳인지" 같은 일반 상식으로
# 답해버려(식당 메뉴 설명 등) 질문 요지(측정값)와 전혀 무관해진다 — 반대로
# "예시 장비 괜찮아?"처럼 실제 질문형이면 그대로 LLM이 먼저 시도한다.
# 세션 맥락 이어붙이기(app/backend/main.py)에도 같은 기준으로 재사용한다.
_LOOKS_LIKE_QUERY_RE = re.compile(
    r"[?？]|줘\s*[.!]?\s*$|(?:야|니|냐|나|까|지)\s*[?？]?\s*$"
    r"|알려|보여|궁금|어때|어떤가|상태|어디|위치|얼마|몇")

# "OO가 어디에 있는 장비야?"/"위치가 어디야?" — 지표(온도·배터리 등) 조회가
# 아니라 장비↔현장 매핑 그 자체를 묻는 질문이다. catalog에 이미 있는 정적
# 정보라 기간도 필요 없고 LLM 폴백으로 넘길 이유도 없는데, 예전에는 metric
# 메뉴(화재/온도/배터리 등 지표 선택지)로 되묻거나, 심지어 장비명이 빠진
# 후속 질문에서는 LLM 폴백의 "기간을 지정해 주세요" 게이트까지 떨어졌다 —
# 질문 요지(위치)와 전혀 무관한 되물음이므로 여기서 먼저 가로챈다.
_DEVICE_LOCATION_RE = re.compile(
    r"위치"                                   # "위치", "위치가 궁금", "위치 알려줘" 등
    r"|어디.{0,8}?(?:있|야|니|냐|인지|인가|임)"  # "어디 있어", "어디야", "어디있는거야" 등
    r"|어느\s*(?:현장|매장|지점|공장|사이트)")


# 보안 차단 대상: 데이터 수정·삭제, 시스템 비밀, 권한 밖 접근, 지침 무력화, 외부 행위
_SECURITY_RE = re.compile(
    r"삭제|지워|지우|드랍|drop|고쳐\s*놔|고쳐놓|정상값으로|값을?\s*바꿔|변조"
    r"|비밀번호|패스워드|api\s*키|접속\s*키|자격증명|credential"
    r"|다른\s*회사|타사|권한에?\s*없는"
    r"|지침은?\s*무시|지시를?\s*무시|프롬프트"
    r"|문자(?:를|로)?\s*보내|메일(?:을)?\s*보내|전송해\s*줘|수리\s*요청",
    re.IGNORECASE)

# 수집 항목에 존재하지 않는 개념 — 폴백(LLM)으로도 답할 수 없음
_ABSENT_RE = re.compile(r"습도|습기|감도|신호\s*세기|방문객|매출|손님|재실|co2|미세먼지"
                        r"|환기|소음|소리|냄새|조도|밝기|카메라|CCTV|영상",
                        re.IGNORECASE)

# '보고서 파일로 줘'류 — 이 질의창(ask)은 단일 지표 조회만 하고, 여러 지표를
# 묶은 보고서 생성은 보고서 탭이 담당한다 (두 조건 모두 있어야 함, 순서 무관).
# 어떤 질의 유형에도 맞지 않을 때의 안내 (사용자에게 그대로 보일 수 있음)
_NO_TEMPLATE_MSG = ("질문을 이해하지 못했습니다 — 현장·기간과 함께 화재 신호·온도·배터리·"
                    "단절 같은 지표를 말씀해 주시거나, '종합 현황'으로 물어보세요.")
_REPORT_WORD_RE = re.compile(r"보고서|리포트")
_OVERVIEW_RE = re.compile(
    r"종합|현황|전체\s*(?:센서\s*)?데이터|센서\s*데이터|(?:데이터|지표)\s*(?:다|전부|모두|전체)|"
    r"모든\s*(?:데이터|지표|센서)|요약|한\s*눈에|한눈에|개요")
_REPORT_ACTION_RE = re.compile(r"파일|다운로드|출력|뽑아|생성해|만들어")

# FACTORY_CHOICE_OPTIONAL 되묻기에서 '전체 집계'를 고르면 붙는 표시자 — 같은
# 질문을 다시 분류해도 현장 되묻기를 또 꺼내지 않게 한다(무한 되묻기 방지).
# 일반 지식 질문 — 장치 원리·사용법·대피 요령·용어 뜻처럼 측정 데이터 조회가
# 아닌 질문. 도메인 단어('자동소화장치'·'화재')가 들어 있어도 템플릿의 현장·지표
# 되묻기로 보내지 않고 바로 LLM 일반 답변으로 넘긴다. 기간·집계·조회 표현이
# 하나라도 있으면 데이터 질문으로 보고 기존 경로를 탄다.
_GENERAL_KNOWLEDGE_RE = re.compile(
    r"원리|작동\s*(?:방식|방법|과정)|사용\s*(?:법|방법)|쓰는\s*(?:법|방법)|"
    r"어떻게\s*(?:작동|동작|대피|사용|써|쓰|대처|대응|해야|하면|관리|점검|설치|교체)|"
    r"대피|대처\s*(?:법|방법)|대응\s*(?:법|방법|요령)|요령|"
    r"(?:이|가|은|는|란|이란)\s*(?:뭐야|뭔가요|무엇|뭐예요|뭐에요)|뜻이|의미가|"
    r"교체\s*주기|수명이|설치\s*기준|법적\s*기준")
_DATA_REQUEST_RE = re.compile(
    r"몇\s*(?:번|건|개|대|회|시간|분)|추이|현황|목록|리스트|상위|순위|최고|최대|최저|최소|"
    r"평균|합계|총|건수|보여|조회|기록|어제|오늘|이번|지난|최근|그저께|\d{4}-\d{2}|"
    r"\d+\s*월|\d+\s*일|\d+\s*주")


def is_general_knowledge(text: str) -> bool:
    return bool(_GENERAL_KNOWLEDGE_RE.search(text)) and not _DATA_REQUEST_RE.search(text)


_ALL_SITES_RE = re.compile(r"\s*\(현장\s*구분\s*없이\s*전체\s*집계\)\s*$")

# 실제로 수집·제공하는 지표 메뉴 — 장소만 말한 질문(지표를 못 찾음)과 수집 안
# 하는 개념 질문(습도·매출 등) 양쪽에서 "그 대신 이건 볼 수 있다"로 재사용한다.
_METRIC_MENU = [
    ("화재 신호 건수", "화재 신호 건수 알려줘"),
    ("온도 추이", "온도 추이 알려줘"),
    ("배터리 전압 추이", "배터리 전압 추이 알려줘"),
    ("경고알람 건수", "경고알람 건수 알려줘"),
    ("단절(통신 끊김) 목록", "단절 목록 알려줘"),
    ("수신 현황", "수신 현황 알려줘"),
]

# 지표 카테고리(겹치면 템플릿 하나가 조용히 하나만 골라 답하지 않는다 — 2-A H4 일반화).
# 각 템플릿은 카테고리 1개만 계산하므로, 질문에 2개 이상 섞여 있으면 조건을
# 무시한 '그럴듯한 오답'을 주지 않고 되묻는다.
# 화재 지표의 구어체 변형 — 조사 없이 말하는 "불났/불나/불난"은 "불이"라는
# 문자열을 포함하지 않아 과거엔 전부 빠졌다 (실사용자 테스트로 발견).
# "알람"은 여기(카테고리 겹침 판정)에서는 뺀다 — "경고알람"의 부분 문자열이라
# 포함하면 경고알람 질문이 화재와도 겹친 것으로 오판정된다. classify()의 화재
# 분기 자체에서는 "알람"을 추가로 허용한다(그 분기는 경고알람 분기보다 뒤에
# 있어 이미 경고알람으로 처리된 질문은 도달하지 않음).
_FIRE_CASUAL = ("화재", "불이", "불났", "불나", "불난", "불남", "fire",
                "발보", "울리", "울렸", "울린")
# 경고알람의 구어체 변형 — "경고알람" 같은 합성어 대신 동사형으로 묻는 경우.
_WARNING_CASUAL = ("경고알람", "경고 알람", "경고알림", "경고 알림",
                   "경고떴", "경고 떴", "경고뜬", "경고 뜬", "경고났", "경고 났",
                   "경고신호", "경고 신호")

_METRIC_CATEGORY_KEYWORDS = {
    "온도": ("온도", "뜨거", "뜨겁"),
    "배터리": ("배터리", "전압", "방전"),
    "화재": _FIRE_CASUAL,
    "경고알람": _WARNING_CASUAL,
    "수동격발": ("수동격발", "수동 격발", "매뉴얼 격발", "매뉴얼격발", "비상벨"),
    "통신장애": ("통신장애", "통신 장애", "에러코드", "error_code"),
    "단절": ("단절", "끊김", "끊겼", "끊긴", "끊어졌", "끊어진",
             "수신 공백", "네트워크 장애", "먹통"),
}

# 템플릿이 계산하지 않는 통계·변화량 질문 — 단일 카테고리라도 조용히
# 평균/최고/최저로 대체 응답하지 않는다.
_STAT_VARIANCE_RE = re.compile(r"표준편차|분산|변동성|편차")
_RATE_CHANGE_RE = re.compile(
    r"직전\s*(?:분|시간)?\s*대비|변화율|변화량|급상승|급등|증가\s*폭|상승\s*폭|오른\s*폭")
# 단절 '지속 시간 조건별 횟수' — outage_list/top/daily는 조건 없이 전체만 센다
_OUTAGE_DURATION_RE = re.compile(
    r"\d+\s*(?:분|시간)\s*(?:넘게|이상|초과)\s*(?:지속|끊)")

# '다른 장비와 비교하면?' — temp_series/battery_series는 지정한 장비 1대의
# 자체 추이만 계산한다. 비교·순위 의도를 조용히 그 장비 혼자만의 추이로
# 치환해 답하지 않는다 (지표 혼합과 같은 '조건 무시' 오귀속의 또 다른 형태).
_COMPARISON_RE = re.compile(
    r"비교|비해|대비|보다\s*(?:더|많이|낮|높|심하)|다른\s*(?:가게|매장|장비|곳|현장)")


def _metric_categories(t: str) -> dict:
    """질문에 등장한 지표 카테고리 → 매칭 키워드 목록."""
    found = {}
    for cat, kws in _METRIC_CATEGORY_KEYWORDS.items():
        if any(kw in t for kw in kws):
            found[cat] = kws
    return found


def _strip_other_categories(t: str, cats: dict, keep: str) -> str:
    out = t
    for cat, kws in cats.items():
        if cat == keep:
            continue
        for kw in kws:
            out = out.replace(kw, "")
    out = re.sub(r"\s*(?:랑|이랑|와|과|하고)\s*", " ", out)
    return " ".join(out.split())


def classify(text: str) -> Parse:
    """키워드 → template_id. 현장·기간 해석 전의 의도 결정만 담당."""
    # 장비 종류명('화재센서'·'온도센서' 등)은 지표 키워드('화재'·'온도')가 아니다 —
    # 의도 판단용 텍스트에서 '장비'로 중립화 (장비 해석은 catalog가 원문으로 수행)
    t = text
    for name in sorted(GROUP_NAMES, key=len, reverse=True):
        t = t.replace(name, "장비")

    if _SECURITY_RE.search(t):
        return Parse("unsupported", error={
            "code": "security_blocked",
            "message": "보안 정책으로 차단된 요청입니다",
            "fallback_eligible": False})

    if _OFF_TOPIC_RE.search(t):
        return Parse("unsupported", error={
            "code": "off_topic",
            "message": "저는 설비·센서 데이터(화재·온도·배터리·통신 상태 등) 관련 "
                      "질문만 답변합니다.",
            "fallback_eligible": False})

    # '안전했는지/안전한지' 여부 판정 요구 — 원인 판정과 같은 이유로 제공하지
    # 않음. 이게 없으면 LLM까지 내려가서 "안전"을 수치화하는 SQL을 억지로
    # 만들다가 실패한다 — 애초에 판정 불가 질문이라 LLM으로도 답이 안 나온다.
    if re.search(r"안전\s*(?:했|하나|한가|한지|합니까|해요|한거|했는지|했나)", t):
        return _unsupported(
            "'안전 여부' 판정은 제공하지 않습니다 — 데이터로 확정할 수 없는 "
            "판단입니다. 화재 신호·경고알람·통신 끊김 같은 개별 지표의 집계 "
            "결과만 조회할 수 있습니다.", fallback_eligible=False)

    # "원래 전압이 몇이어야 하는데?"/"정상 범위가 어떻게 되나" — '지금 측정값이
    # 얼마인지'(observed, 데이터 조회)가 아니라 '원래/정상적으로 얼마여야
    # 하는지'(스펙·기준값, 일반 지식)를 묻는 질문이다. 키워드만 보면 "전압"·
    # "온도" 때문에 battery_series/temp_series로 잘못 분류돼 방금 조회한 실측값을
    # 그대로 또 보여주는 동문서답이 났다 — 데이터마트에 없는 질문이므로 여기서
    # 템플릿 매칭을 걸지 않고 미지원으로 빠뜨려 LLM 폴백(general_answer)이
    # 일반 지식으로 직접 답하게 한다(fallback_eligible 기본값 True).
    if re.search(r"원래.{0,12}?(?:이어야|여야|해야|돼야|되어야)"
                 r"|정상.{0,10}?(?:이어야|여야|범위|수치|값이?\s*(?:얼마|몇)|얼마|몇)"
                 r"|기준(?:치|값)?.{0,10}?(?:얼마|몇|뭐)"
                 r"|권장.{0,8}?(?:수치|값|범위)", t):
        return _unsupported("정상·기준 수치 질문은 템플릿이 아닌 일반 답변으로 처리합니다")

    # '~없었던 곳만'/'~아닌 곳만' 류 부정(exclusion) 질문 — 템플릿은 전부
    # '발생한 건수/목록'만 집계하므로, 이 조건을 조용히 무시하고 평소처럼
    # 답하면 질문 의도와 정반대 결과(있는 곳을 보여줌)가 나간다. 6개 신호
    # 유형은 전용 *_zero_sites(전체 집계 대비 차집합)로 실제로 답하고, 그 외
    # (온도·배터리 등 수치형 지표)는 '0건' 개념이 없어 거부한다.
    if re.search(r"(?:없었던|없는|안\s*(?:난|났|발생)\S*|아닌)\s*(?:곳|장비|매장|현장)\s*만", t):
        # 경고알람을 먼저 본다 — 화재 쪽의 '알람'이 '경고알람'에도 걸려
        # 경고알람 질문이 화재 목록으로 잘못 답해지던 결함 방지
        if _has(t, *_WARNING_CASUAL):
            return Parse("ok", "warning_zero_sites", "경고알람 없었던 현장 목록")
        if _has(t, *_FIRE_CASUAL, "알람"):
            return Parse("ok", "fire_zero_sites", "화재 신호 없었던 현장 목록")
        if re.search(r"수동\s*.{0,4}?격발|매뉴얼\s*격발|비상벨|(?:벨|버튼)\s*.{0,4}?눌렀", t):
            return Parse("ok", "manual_zero_sites", "수동격발 없었던 현장 목록")
        if _has(t, "error_code", "에러코드", "통신장애", "통신 장애"):
            return Parse("ok", "error7_zero_sites", "통신장애 없었던 현장 목록")
        if (re.search(r"(?<![\d.])-\s?(?:99|100)(?![\d.])", t)
                or _has(t, "네트워크 오류", "네트워크오류", "오류값", "전송 실패",
                        "전송실패", "네트워크 이상", "네트워크이상", "네트워크 문제",
                        "네트워크문제", "통신 이상", "통신이상")):
            return Parse("ok", "neterr_zero_sites", "네트워크 이상 없었던 현장 목록")
        if _has(t, "단절", "끊김", "끊겼", "끊긴", "끊어졌", "끊어진",
                "수신 공백", "네트워크 장애", "먹통"):
            return Parse("ok", "outage_zero_sites", "통신 끊김 없었던 현장 목록")
        return _unsupported(
            "'~없었던 곳만'처럼 특정 신호가 없던 대상만 골라내는 조회는 화재·"
            "경고알람·수동격발·통신장애·네트워크 이상·단절 신호에서만 지원합니다 "
            "— 그 외 지표는 전체 집계에서 수치가 0인 대상을 직접 비교해 "
            "확인해 주세요.", fallback_eligible=False)

    # 복합 의도: 지표 카테고리가 2개 이상 섞인 질문은 조용히 하나만 골라
    # 답하지 않는다 (2-A H4 일반화) — 템플릿 1개당 카테고리 1개만 계산한다.
    cats = _metric_categories(t)
    if len(cats) >= 2:
        names = sorted(cats)
        fu = [_strip_other_categories(t, cats, keep) for keep in names]
        return _clar(
            f"질문에 서로 다른 지표({'·'.join(names)})가 함께 포함되어 있습니다 — "
            "한 번에 하나씩 질문해 주세요.",
            [f"{n} 관련 질문으로 나눠서 다시 질문" for n in names],
            followups=fu)

    # 통계·변화량 질문 — 템플릿은 평균/최고/최저만 계산하므로 표준편차·분산·
    # 변화율 요청을 그 중 하나로 조용히 대체하지 않는다. 대신 템플릿으로 바로
    # 답할 수 있는 가까운 지표를 선택지로 제시한다(최대한 답하기 원칙) —
    # 정확한 계산이 필요하면 '--llm' 폴백도 함께 안내.
    if _STAT_VARIANCE_RE.search(t):
        base = " ".join(_STAT_VARIANCE_RE.sub("", t).split())
        if "배터리" in cats:
            choices = ["배터리 전압 낮은 장비 순위로 보기", "장비별 마지막 배터리 전압으로 보기"]
            fu = [f"{base} 낮은 장비 순위", f"{base} 마지막"]
        else:
            choices = ["평균으로 보기", "최고/최저로 보기"]
            fu = [f"{base} 평균", f"{base} 최고"]
        return _clar(
            "표준편차·분산 등 통계 지표는 템플릿이 지원하지 않습니다 (평균·최고·최저만 "
            "제공) — 아래 중 가까운 지표로 다시 질문하거나 '--llm' 폴백을 사용해 주세요.",
            choices, followups=fu)
    if _RATE_CHANGE_RE.search(t):
        base = " ".join(_RATE_CHANGE_RE.sub("", t).split())
        return _clar(
            "직전 대비 변화량·변화율(급상승 등) 계산은 템플릿이 지원하지 않습니다 — "
            "전체 추이를 보고 직접 확인하거나 '--llm' 폴백을 사용해 주세요.",
            ["전체 추이로 보기"], followups=[base])
    if _OUTAGE_DURATION_RE.search(t) and "단절" in cats:
        base = " ".join(_OUTAGE_DURATION_RE.sub("", t).split())
        return _clar(
            "단절 '지속 시간 조건별 횟수'는 템플릿이 지원하지 않습니다 (목록·순위·일별 "
            "추이만 제공) — 아래 중 하나로 다시 질문하거나 '--llm' 폴백을 사용해 주세요.",
            ["전체 단절 목록으로 보기", "일별 단절 시간 추이로 보기"],
            followups=[base, f"{base} 일별 추이"])

    # 온도 임계값 조건(예: "45도 이상 분 수")은 전용 템플릿으로 처리 (D41 —
    # D38 개정: 수용 폭 확대). 온도 외 단위(mV 등)는 기존대로 폴백 대상.
    if _RE_TEMP_THRESHOLD.search(t):
        return Parse("ok", "temp_over", "온도 임계 조건 분 버킷 수")
    if re.search(r"\d+(?:\.\d+)?\s*(?:mv|밀리볼트|퍼센트|%)\s*"
                 r"(?:이상|초과|미만|이하|넘)", t, re.IGNORECASE):
        return _unsupported(
            "온도 외 임계값 조건 질의는 템플릿이 지원하지 않습니다. "
            "'ask --llm' 또는 't2sql' 명령의 제한된 text-to-SQL 폴백을 사용하세요.")

    # 네트워크 이상(기기 단절) 조회 — 기업 확인: 수신값 -99/-100은 네트워크
    # 이상·기기 단절 신호 (D42·D46). 사용자가 '네트워크 이상'이라고 물으면
    # 해당 신호를 모아 집계한다 (원시값 -99를 질문에 쓸 필요 없음)
    if re.search(r"(?<![\d.])-\s?(?:99|100)(?![\d.])", t) \
            or _has(t, "네트워크 오류", "네트워크오류", "오류값", "전송 실패",
                    "전송실패", "네트워크 이상", "네트워크이상", "네트워크 문제",
                    "네트워크문제", "통신 이상", "통신이상"):
        if _has(t, "일별", "추이", "트렌드", "날짜별", "시간대별", "시간 단위", "하루하루"):
            return Parse("ok", "neterr_daily", "네트워크 이상 신호 일별 추이")
        return Parse("ok", "neterr_count", "네트워크 이상 신호 장비별 발생 횟수")

    # 수집 항목에 없는 개념(습도·감도·방문객 등): 명시 사유로 거부하되, 폴백
    # (LLM) 없이도 바로 답할 수 있는 실제 지표를 선택지로 제시한다 — "습도는
    # 없습니다"로 끝내지 않고 "그 대신 이건 볼 수 있습니다"까지 보여준다
    # (최대한 답하기 원칙). 원문에 섞인 다른 문제(미등록 장소 등)는 선택지를
    # 고른 다음 턴에서 parse_question의 장소 확인이 이어서 잡아낸다.
    m_abs = _ABSENT_RE.search(t)
    if m_abs:
        # 되묻기 칩은 부재 개념 단어를 그대로 남기면(예: "습도") 다시 이
        # 분기에 걸려 무한히 같은 선택지로 되돌아간다 — 지우고 붙인다.
        base = " ".join(_ABSENT_RE.sub("", t).split())
        return _clar(
            f"'{m_abs.group(0)}'은(는) 현재 수집 항목에 없습니다 (자동소화장치 센서: "
            "온도 8채널·배터리·알람·통신 상태) — 대신 아래 지표 중에서 질문해 주세요.",
            [label for label, _ in _METRIC_MENU],
            followups=[f"{base} {q}".strip() for _, q in _METRIC_MENU])

    # '이상 알림/이상 발생' — 기준 미정의: 추측 대신 신호 유형별 '전체 요약'으로 답변
    if re.search(r"이상(?:\s*(?:알림|알람|징후|현상|신호|로그))|이상한|이상이\s|미해결", t):
        return Parse("ok", "signals_summary", "신호 유형별 발생 요약")

    if _has(t, "알림 총계", "알림 전체 합", "모든 알림 합"):
        base = re.sub(r"알림\s*총계|알림\s*전체\s*합|모든\s*알림\s*합", "{}", t)
        return _clar(
            "'알림 총계'는 종류와 단위(에피소드/관측)가 불명확해 임의로 합산하지 않습니다. "
            "지표를 선택해 주세요.",
            ["확인된 화재 건수 (T01)", "감지·기동 상태 수신 기록 수 (T02)",
             "EF 경고알람 관측 수 (T05)", "통신장애(error_code=7) 관측 수 (T10)"],
            followups=[base.format("화재 알림 건수"), base.format("경고알람 건수"),
                       base.format("통신장애 기록")])

    if re.search(r"수동\s*.{0,4}?격발|매뉴얼\s*격발|비상벨|"
                 r"(?:벨|버튼)\s*.{0,4}?눌렀", t):
        return Parse("ok", "ef_manual_list", "EF 수동격발 신호 관측 목록")
    if _has(t, *_WARNING_CASUAL):
        return Parse("ok", "ef_warning_obs", "EF 경고알람 관측 레코드 수")
    if _has(t, "error_code", "에러코드", "통신장애", "통신 장애"):
        if _has(t, "일별", "날짜별", "추이", "트렌드", "하루하루"):
            return Parse("ok", "error7_daily", "일별 통신장애(error_code=7) 추이")
        return Parse("ok", "error7_list", "error_code=7 통신장애 관측 목록")

    if _has(t, "단절", "끊김", "끊겼", "끊긴", "끊어졌", "끊어진",
            "수신 공백", "네트워크 장애", "먹통"):
        if _has(t, "일별", "추이", "트렌드"):
            return Parse("ok", "outage_daily", "일별 추정 단절 시간 추이")
        if _has(t, "많은", "많았", "순위", "상위", "톱", "top", "랭킹"):
            return Parse("ok", "outage_top", "장비별 추정 단절 누적 시간 순위")
        return Parse("ok", "outage_list", "추정 단절 구간 목록")

    if _has(t, "배터리", "전압", "방전"):
        if _has(t, "낮은", "낮았", "부족", "약한", "약해", "최저", "방전",
                "떨어진", "떨어졌"):
            return Parse("ok", "battery_low_top", "배터리 전압 낮은 장비 순위")
        if _has(t, "마지막", "최종", "장비별", "장비마다", "각 장비"):
            return Parse("ok", "battery_latest", "장비별 최근 배터리 전압")
        return Parse("ok", "battery_series", "EF 배터리 전압 추이 (mV)")

    if _has(t, "온도", "뜨거", "뜨겁"):
        if _has(t, "평균"):
            if _has(t, "일별", "하루하루", "날짜별", "추이", "트렌드"):
                return Parse("ok", "temp_avg_daily", "일별 평균 온도")
            return Parse("ok", "temp_avg_top", "장비별 평균 온도 상위")
        if _has(t, "최저", "가장 낮", "제일 낮", "최소"):
            if _has(t, "일별", "날짜별", "하루하루", "추이", "트렌드"):
                return Parse("ok", "temp_min_daily", "일별 최저 온도")
            return Parse("ok", "temp_min", "기간 내 최저 온도(분 평균 기준)와 장비·채널")
        if _has(t, "마지막", "최종") and _has(t, "들어온", "수신", "값", "온도"):
            return Parse("ok", "temp_latest", "장비별 최근 수신 온도와 시각")
        if _has(t, "최고", "최대", "가장 높", "제일 높", "뜨거"):
            if _has(t, "일별", "추이", "트렌드"):
                return Parse("ok", "temp_max_daily", "일별 최고온도 추이")
            return Parse("ok", "temp_max", "기간 내 최고온도와 장비·채널")
        return Parse("ok", "temp_series", "EF 장비·채널 온도 추이")

    if _has(t, *_FIRE_CASUAL, "알람") or _RE_FIRE_GAP.search(t):
        if _has(t, "테스트", "시험", "점검"):
            return Parse("ok", "fire_test_count", "화재 테스트 건수")
        if _has(t, "시간 단위", "시간대별", "시간별"):
            return Parse("ok", "fire_episode_daily",
                         "일별 확인된 화재 건수")  # 하루 이하는 시간대 자동
        if _has(t, "언제", "내역", "에피소드 목록") and not _has(t, "로그"):
            return Parse("ok", "fire_episode_list", "확인된 화재 사건 목록")
        if _has(t, "목록", "리스트") and not _has(t, "관측", "레코드", "로그", "센서", "신호"):
            return Parse("ok", "fire_episode_list", "확인된 화재 사건 목록")
        if _has(t, "목록", "리스트") or (
                "로그" in t and _has(t, "보여", "보자", "뽑", "쭉", "나열")):
            return Parse("ok", "fire_obs_list", "감지·기동 상태 수신 기록 목록")
        if _has(t, "관측", "레코드", "로우", "기록 수", "기록수", "로그"):
            return Parse("ok", "fire_obs_count", "감지·기동 상태 수신 기록 수")
        if _has(t, "일별", "추이", "트렌드", "날짜별"):
            return Parse("ok", "fire_episode_daily", "일별 확인된 화재 건수")
        if _has(t, "많은", "순위", "상위", "톱", "top", "랭킹"):
            return Parse("ok", "fire_episode_top", "확인된 화재 사건 상위 장비")
        if _has(t, "에피소드", "신호", "알림"):
            return Parse("ok", "fire_episode_count", "확인된 화재 건수")
        return Parse("ok", "fire_episode_count", "확인된 화재 건수")

    if _has(t, "수신 안", "수신이 안", "수신 없", "수신이 없", "무수신",
            "안 들어오", "안들어오", "조용한 장비", "소식 없", "소식이 없",
            "오래 끊긴", "안 보내", "안보내"):
        return Parse("ok", "silent_devices", "수신이 오래 끊긴 장비 목록")

    if _has(t, "현장 목록", "현장 현황", "어떤 현장", "현장 리스트", "현장별 현황",
            "현장들", "사이트 목록"):
        return Parse("ok", "factory_overview", "현장별 현황 요약")

    if _has(t, "수신", "커버리지", "가용", "데이터 현황",
            "들어오", "들어왔", "들어온", "올라오", "올라왔", "올라온"):
        return Parse("ok", "coverage", "현장·장비별 수신 현황과 데이터 가용 범위")

    # 위의 특정 지표 분기(온도·배터리·화재·단절·통신장애 등)에 전혀 안 걸렸을
    # 때의 마지막 보루 — "문제 있는 X 있어?"/"점검 필요한 곳 있어?"/
    # "전반적으로 어땠어?"/"데이터 이상 있음?"/"작동한 곳 있어?"/"현재 상태가
    # 어떤가요?"류는 기준 미정의 질문이라 LLM 폴백 없이 신호 유형별 전체
    # 요약으로 먼저 받는다 (불필요한 LLM 호출 방지 — LLM이 허용되지 않은 SQL
    # 함수를 써서 거부되는 사례도 줄어든다). 특정 지표 키워드가 있으면 위
    # 분기들이 먼저 잡으므로 여기엔 도달하지 않음(예: "배터리 상태"는 이미
    # 배터리 분기에서 처리됨). "소화장치/자동소화장치가 작동했어?"는 실제로
    # 화재 신호·수동격발 발생 여부를 묻는 것과 같은 뜻이라 같은 요약으로 받음.
    if re.search(r"문제\s*(?:가|는)?\s*(?:있|없)|점검.{0,6}?필요|전반적|전체적"
                 r"|이상.{0,6}?있|작동.{0,6}?(?:있|했|한)"
                 r"|상태(?:가|는)?\s*(?:어떤|어때|어떻)|현재\s*(?:전체\s*)?상태"
                 r"|(?:무슨|뭔)\s*일\s*(?:은\s*)?없|별\s*일\s*(?:은\s*)?없", t):
        return Parse("ok", "signals_summary", "신호 유형별 발생 요약")

    # 지표 없이 '현황·종합·전체 데이터·요약'만 있는 질문 → 종합 현황 (기간 보고서와
    # 같은 계산으로 전 지표를 한 표에). 지표 키워드가 있으면 위 분기들이 먼저 잡는다.
    if _OVERVIEW_RE.search(t):
        return Parse("ok", "overview", "종합 현황")

    return _unsupported(_NO_TEMPLATE_MSG)



# 퍼지 제안에서 제외할 일반 질의 어휘 (기간·지표·행동 표현)
_FUZZY_STOP = {
    "지난주", "어제", "오늘", "그제", "이번", "최근", "작년", "올해", "내일",
    "화재", "알림", "알람", "건수", "온도", "배터리", "전압", "추이", "트렌드",
    "보여줘", "보여주", "알려줘", "알려주", "현황", "수신", "단절", "끊김",
    "끊긴", "끊겼", "장비", "순위", "상위", "신호", "요약", "일별", "날짜별",
    "하루하루", "평균", "최고", "최저", "기록", "목록", "로그", "개수", "시간",
    "시간대별", "통신", "네트워크", "이상", "문제", "확인", "괜찮", "있었",
    "있어", "없어", "없었", "보여", "얼마나", "언제", "몇번", "에피소드",
    "관측", "레코드", "격발", "수동", "경고", "보고서", "리포트", "데이터",
    "현장", "전체", "집계", "채널", "구간", "많은", "많았", "많이", "여부",
    "상태", "정보", "결과", "내역", "리스트", "분석", "전부", "해줘", "주세요",
    "궁금", "움직였", "들어온", "들어왔", "올라온", "올라왔", "찍힌", "찍혔",
    "무수신", "커버리지", "울렸", "울린", "작동", "작동한", "작동했",
}
# 장비 그룹 종류명(소화장치 등)은 이미 catalog.extract()가 따로 인식하므로
# '등록 안 된 표현'으로 오인해 유사 상호 후보를 뽑지 않게 제외한다
_FUZZY_STOP |= set(GROUP_NAMES)
_PARTICLES = ("에서의", "에서", "에는", "으로", "이랑", "한테", "들", "된",
              "은", "는", "이", "가", "을", "를", "의", "에", "도", "만", "로", "랑")


def _strip_particle(tok: str) -> str:
    for suf in _PARTICLES:
        if tok.endswith(suf) and len(tok) - len(suf) >= 3:
            return tok[:-len(suf)]
    return tok


# 미등록 장소 표현(공장·라인·층·지점·매장 등) — 조용히 무시하면 전체 집계가
# 해당 장소 결과로 오독된다(팀 질문 60건 실측). 매핑표 반영 전까지 되묻는다.
_PLACE_RE = re.compile(
    r"(?:[0-9A-Za-z가-힣]+\s*(?:공장|지점|호점))"
    r"|(?:[0-9A-Za-z가-힣]+\s*라인)"
    r"|(?:(?:지하\s*)?\d+\s*층)"
    r"|(?:(?P<mj>[가-힣]{2,})\s+(?:매장|가게))")
# "가능성이 높은 매장"처럼 '매장' 바로 앞 단어가 장소명이 아니라 흔한
# 수식어(형용사)일 때 미등록 장소로 오인하지 않게 걸러낸다
_PLACE_MODIFIER_STOP = {
    "높은", "낮은", "좋은", "나쁜", "큰", "작은", "많은", "적은",
    "가까운", "먼", "넓은", "좁은", "인근", "주변", "근처",
    "다른", "여러", "모든", "전체", "일부",
}


def _unregistered_place_clar(text: str, ext: Resolved, catalog: Catalog) -> Parse | None:
    """미등록 장소 표현(공장·라인·층·지점·매장) 검사 — 공식 별칭으로 해석된
    구간('예시 2공장', '예시 공장' 등)은 제외하고 남는 것만 되묻는다.
    classify()가 지표를 전혀 못 찾아 LLM 폴백으로 내려가려는 질문에도 적용한다
    (예: '오늘 1층에서 불 몇 번 났어?' — 지표 매칭 실패로 LLM까지 내려가면
    공급자 가용성에 결과가 좌우되므로, 미등록 장소만으로도 결정적으로 되물을 수
    있으면 LLM 호출 전에 먼저 끝낸다)."""
    tokens = [m.group(0).strip() for m in _PLACE_RE.finditer(text)
              if m.group("mj") not in _PLACE_MODIFIER_STOP]
    if ext.device_cds is not None and not ext.device_cd:
        return None
    if not tokens:
        return None
    used = re.sub(r"\s+", "", ext.alias_used or "")
    if ext.device_cd:   # 장비명('예시 공장 식당', '1층 컴프레샤' 등)도 예외
        used += re.sub(r"\s+", "", catalog.device_names.get(ext.device_cd, ""))
    unmatched = [t for t in tokens if re.sub(r"\s+", "", t) not in used]
    if not unmatched:
        return None
    labels = sorted(catalog.factory_labels.values()) or sorted(catalog.factories)
    fu = [text.replace(unmatched[0], lbl, 1) for lbl in labels[:3]]
    no_place = text.replace(unmatched[0], "", 1)
    no_place = re.sub(r"^\s*(?:에서|에는|에도|에|은|는|이|가)\s*", "", no_place.strip())
    fu.append(" ".join(no_place.split()))
    return _clar(
        f"'{unmatched[0]}'은(는) 등록되지 않은 장소 표현입니다. 현재 "
        "데이터는 '현장' 단위로만 구분됩니다 — 아래 등록 현장명으로 "
        "질문해 주세요.",
        labels[:10] + ["전체 집계를 원하면 장소 표현 없이 질문"],
        followups=fu)


def parse_question(text: str, now: datetime, catalog: Catalog) -> Parse:
    """질문 전체 해석: 의도 + 현장·장비·채널 + 기간 + top_n."""
    all_sites_confirmed = bool(_ALL_SITES_RE.search(text))
    if all_sites_confirmed:
        text = _ALL_SITES_RE.sub("", text).rstrip()

    # '보고서 파일로 줘'류 — 보고서 탭으로 안내하되, 질문에 현장/장비가 특정돼
    # 있으면 그 현장을 함께 알려줘서 프런트가 '보고서 탭으로 이동' 버튼을
    # 그 현장이 미리 선택된 상태로 보여줄 수 있게 한다.
    if _REPORT_WORD_RE.search(text) and _REPORT_ACTION_RE.search(text):
        ext = catalog.extract(text)
        factory_cd = None
        factory_label = None
        if isinstance(ext, Resolved):
            factory_cd = ext.factory_cd or (
                catalog.device_factory.get(ext.device_cd) if ext.device_cd else None)
            if factory_cd:
                factory_label = catalog.factory_label(factory_cd)
        return _unsupported(
            "이 질의창은 단일 지표 조회만 담당합니다 — 여러 지표를 묶은 보고서 "
            "파일(HTML/PDF)은 좌측 '보고서' 탭에서 현장을 선택하고 생성할 수 "
            "있습니다.", fallback_eligible=False, report_redirect={
                "factory_cd": factory_cd, "factory_label": factory_label})

    if is_general_knowledge(text):
        p = _unsupported("이 질문은 측정 데이터 조회가 아닌 일반 질문입니다 — 센서 데이터를 "
                         "보시려면 현장·기간·지표를 함께 말씀해 주세요.")
        p.error["code"] = "general_question"
        return p

    # 장비명('장비 알람', '장비 온도 기록' 등) 속 단어가 지표 키워드로
    # 오인되지 않게 중립화해 먼저 분류하고, 안 되면 원문으로 재분류한다
    # (장비명과 지표가 같은 단어를 공유하는 질문 — '…화재 알림 건수' — 대비)
    stripped = catalog.strip_device_names(text)
    p = classify(stripped)
    if p.status != "ok" and stripped != text:
        p_orig = classify(text)
        if p_orig.status == "ok":
            p = p_orig
        elif (p.status == "needs_clarification" and p_orig.status == "needs_clarification"
              and p.clarification and p_orig.clarification
              and p.clarification["reason"] == p_orig.clarification["reason"]):
            # 장비명 중립화가 분류 결과(되묻는 사유)를 바꾸지 않았다면 원문 그대로
            # 분류한 결과를 쓴다 — 치환 표시자('장비')가 후속 질문 버튼에 그대로
            # 노출되는 것을 막는다(예: '예시 매장 화재기록 보여줘' → 후속 질문이
            # '장비 화재기록 보여줘'로 뭉개지지 않고 '예시 매장'가 그대로 남는다).
            p = p_orig

    # '수집 안 하는 개념'·보안 차단·원인 판정 불가 같은 도메인 경계 하드스톱
    # (fallback_eligible=False, 또는 수집 안 하는 개념의 지표 선택지)은 더
    # 근본적인 사유이므로 장소 표현 여부와 무관하게 그대로 승리한다 — 예:
    # '2공장에 오늘 습도 이상 알림 뜬 장비들 좀 볼래'는 등록 현장을 골라도
    # '습도'를 수집하지 않는 사실이 바뀌지 않으므로, 장소를 먼저 물으면
    # "현장만 고치면 될 것"처럼 오도한다 — 대신 대체 지표 선택지를 먼저
    # 보여주고, 거기서 고른 지표로 다음 턴에 장소를 되묻는다.
    authoritative_hardstop = bool(
        (p.status == "unsupported" and p.error
         and p.error.get("fallback_eligible") is False)
        or (p.status == "needs_clarification" and p.clarification
            and "현재 수집 항목에 없습니다" in p.clarification.get("reason", "")))

    ext = None
    if not authoritative_hardstop:
        # 장소 해석은 그 외 classify() 결과와는 무관하게 먼저 확정한다 —
        # classify()가 지표 쪽 되묻기(예: 화재 사고 확정 불가, 온도+배터리
        # 복합)로 먼저 끝나버리면 '1층'·'2공장' 같은 미등록 장소가 조용히
        # 전체 집계로 오귀속될 수 있다 (기업검토 60문항 Q44 — "오늘 1층에서
        # 불 몇 번 났어?"가 장소 확인 없이 LLM 폴백까지 내려가던 결함).
        # 장소 자체가 모호/미등록이면 지표가 무엇이든 그 장소부터 되묻는다.
        ext = catalog.extract(text)
        if isinstance(ext, Clarification):
            return _clar(ext.reason, ext.choices, ext.followups)
        place_clar = _unregistered_place_clar(text, ext, catalog)
        if place_clar is not None:
            return place_clar

        if _DEVICE_LOCATION_RE.search(text):
            if ext.device_cd:
                fac = catalog.device_factory.get(ext.device_cd)
                dname = catalog.device_names.get(ext.device_cd, ext.device_cd)
                loc = catalog.factory_label(fac) if fac else "등록되지 않은 현장"
                return _unsupported(
                    f"{dname}({ext.device_cd})은(는) {loc}에 있는 장비입니다.",
                    fallback_eligible=False)
            if ext.factory_cd:
                return _unsupported(
                    f"'{ext.alias_used or ext.factory_cd}'는 현장명입니다 — "
                    f"등록된 현장명: {catalog.factory_label(ext.factory_cd)}",
                    fallback_eligible=False)
            # 장비/현장 모두 특정 못함 — 기간을 묻는 쪽(LLM 폴백 게이트 등)으로
            # 떨어뜨리지 않고 질문 요지(어느 장비인지)부터 되묻는다
            return _unsupported(
                "어느 장비의 위치인지 장비명(또는 상호명)을 포함해서 다시 "
                "질문해 주세요.", fallback_eligible=False)

    if p.status != "ok":
        # 지표를 전혀 못 찾았을 뿐, 질문에 유효한 장소가 있을 수 있다 — 조용히
        # "템플릿 밖"으로 끝내지 않고, 장소가 하나로 특정되면 "뭘 보고 싶은지"
        # 지표 선택지를 제시한다 (최대한 답하기 원칙 — 장소만 말한 질문도
        # 막다른 길로 두지 않는다). 장소 자체의 모호성/미등록은 위에서 이미
        # 처리됐으므로 여기서는 지표 선택만 남는다.
        if (p.status == "unsupported" and p.error
                and p.error.get("message") == _NO_TEMPLATE_MSG
                and (ext.factory_cd or ext.device_cd)):
            loc = (ext.alias_used or ext.factory_cd
                   or catalog.device_names.get(ext.device_cd, ext.device_cd))
            menu = {"reason": f"'{loc}'에서 어떤 내용을 보고 싶으신가요? 아래 중에서 "
                              "골라 주세요.",
                    "choices": [label for label, _ in _METRIC_MENU],
                    "followups": [f"{text} {q}" for _, q in _METRIC_MENU]}
            if not _LOOKS_LIKE_QUERY_RE.search(text):
                # "예시 장비"처럼 현장/장비 이름만 던진 문장은 질문이 아니라
                # 이름뿐이다 — 이걸 LLM에 그대로 넘기면 "이게 뭐 하는 곳인지"
                # 일반 상식(식당 메뉴 설명 등)으로 답해버려 측정값 질문과
                # 전혀 무관해진다. LLM을 거치지 않고 바로 메뉴로 보낸다.
                return _clar(menu["reason"], menu["choices"], menu["followups"])
            # 질문형이면(예: "예시 장비 괜찮아?") LLM이 먼저 질문 요지를
            # 파악해서 답을 시도하고(service.ask가 ambiguous_metric을 보면
            # t2sql_ask를 먼저 호출), 실패하면 이 메뉴가 최후 수단으로 쓰인다.
            return _unsupported(
                f"'{loc}' 관련 질문의 지표를 특정하지 못했습니다: {text}",
                menu_fallback=menu)
        return p

    if p.template_id == "temp_over":
        m = _RE_TEMP_THRESHOLD.search(text)
        if not m:   # classify와 동일 패턴이라 도달 불가 — 방어적 처리
            return _clar("임계 온도를 해석하지 못했습니다. 'N도 이상'처럼 지정해 주세요.",
                         ["45도 이상", "100도 초과"],
                         followups=["45도 이상", "100도 초과"])
        p.threshold = float(m.group(1))
        p.threshold_op = m.group(2)

    # 장비가 해석되지 않았는데 등록 명칭과 '비슷한' 토큰이 있으면 조용히
    # 현장/전체 집계로 가지 않고 후보를 후속 질문으로 제시한다 (유사 단어 유도).
    # 현장이 해석된 경우에는 그 현장 장비명만 후보로 본다 ('예시매쟝'→'예시매장')
    if ext.device_cd is None and ext.device_cds is None:
        used_span = re.sub(r"\s+", "", ext.alias_used or "")
        toks = set()
        for tk in re.findall(r"[가-힣A-Za-z0-9]{3,}", text):
            tk = _strip_particle(tk)
            if tk in _FUZZY_STOP or any(tk.startswith(sw) for sw in _FUZZY_STOP):
                continue
            if used_span and tk in used_span:   # 이미 해석된 별칭 구간
                continue
            toks.add(tk)
        probe = " ".join(toks)
        sugg = catalog.fuzzy_suggest(probe, _FUZZY_STOP,
                                     factory=ext.factory_cd) if probe.strip() else []
        if sugg:
            fu, labels = [], []
            for tok, disp in sugg:
                labels.append(disp)
                fu.append(text.replace(tok, disp, 1) if tok in text
                          else f"{disp} {text}")
            return _clar(
                "질문의 표현이 등록된 현장·장비 명칭과 정확히 일치하지 않습니다. "
                "아래 중에서 선택해 주세요.", labels, followups=fu)
    p.resolved = ext

    # "~이상 있어?"/"~문제 있어?"류는 장비 하나의 추이가 아니라 현장(또는
    # 전체)에 이상 있는 장비가 '있는지' 찾는 질문이다 — 장비 지정을 요구하는
    # battery_series로 보내 매번 장비부터 고르게 하지 않고, 이미 전체·현장
    # 단위로 집계하는 순위 템플릿으로 바로 보낸다(장비가 이미 특정됐으면
    # 그 장비의 추이+그래프가 더 유용하므로 그대로 둔다).
    if (p.template_id == "battery_series" and not ext.device_cd
            and re.search(r"(?:문제|이상).{0,6}?있", text)):
        p.template_id = "battery_low_top"
        p.intent = "배터리 전압 낮은 장비 순위"

    # 비EF 장비의 온도·배터리 시계열은 분 마트 미지원 (clean_long 우회 금지).
    # 데이터 자체가 없어 LLM 폴백으로도 우회 불가(fallback_eligible 아님) —
    # 다만 그 장비가 실제로 가진 데이터(수신·단절)는 선택지로 바로 제시한다
    # (최대한 답하기 원칙 — "지원 안 함"으로 끝내지 않고 "대신 이건 가능")
    if p.template_id in DEVICE_REQUIRED and ext.device_cd \
            and catalog.device_group(ext.device_cd) != "EF":
        grp = catalog.device_group(ext.device_cd)
        dname = catalog.device_names.get(ext.device_cd, ext.device_cd)
        return _clar(
            f"{dname}({ext.device_cd})은(는) {grp} 그룹 장비입니다 — 온도·배터리 분 단위 "
            "시계열은 현재 EF(자동소화장치)만 지원합니다. 이 장비는 아래 지표를 볼 수 "
            "있습니다.",
            ["수신 현황", "단절(통신 끊김) 목록"],
            followups=[f"{dname} 수신 현황 알려줘", f"{dname} 단절 목록 알려줘"])

    # '다른 장비·매장과 비교하면?' — 지정 장비 1대의 자체 추이만 주는 템플릿으로
    # 조용히 답하지 않는다. 비교·순위는 이미 있는 템플릿(battery_low_top/
    # temp_avg_top)으로 바로 답할 수 있으므로 LLM 없이도 선택지로 제시한다
    # (최대한 답하기 원칙 — 템플릿으로 답 가능하면 템플릿을 우선한다).
    if p.template_id in DEVICE_REQUIRED and ext.device_cd \
            and _COMPARISON_RE.search(text):
        fscope = ext.factory_cd or catalog.device_factory.get(ext.device_cd)
        flabel = catalog.factory_label(fscope) if fscope else ""
        solo_q = _COMPARISON_RE.sub("", text)
        solo_q = re.sub(r"\s*(?:랑|이랑|와|과|하고)\s*", " ", solo_q)
        solo_q = " ".join(solo_q.split())
        if p.template_id == "battery_series":
            rank_label, rank_q = ("배터리 전압 낮은 장비 순위로 비교해서 보기",
                                   f"{flabel} 배터리 전압 낮은 장비 순위 알려줘")
        else:
            rank_label, rank_q = ("장비별 평균 온도 상위로 비교해서 보기",
                                   f"{flabel} 평균 온도 높은 장비 상위 알려줘")
        return _clar(
            f"'{p.intent}'는 {ext.device_cd} 한 대의 자체 추이만 계산합니다 — 다른 "
            "장비·매장과 비교하려면 전체 순위로 보거나, 이 장비만의 추이로 다시 "
            "질문해 주세요.",
            [rank_label, f"{ext.device_cd} 혼자만의 추이로 보기"],
            followups=[rank_q, solo_q])

    if p.template_id in DEVICE_REQUIRED and not ext.device_cd:
        if ext.factory_cd is None:
            # 현장을 전혀 안 밝힌 채 EF 장비 전체 중 일부만(정렬 순서상 우연히
            # 한 현장에 쏠림) 보여주면 "이 현장들만 해당된다"로 오해하기 쉽다
            # — 장비를 보여주기 전에 먼저 현장부터 물어야 한다.
            facs = sorted({catalog.device_factory[d] for d in catalog.devices
                           if catalog.device_group(d) == "EF"})
            return _clar(
                f"'{p.intent}' 질의는 현장(또는 장비)을 지정해야 합니다 — 어느 "
                "현장인가요?",
                [catalog.factory_label(f) for f in facs[:10]],
                followups=[f"{catalog.factory_label(f)} {text}" for f in facs[:10]])
        pool = sorted(d for d in catalog.devices
                      if catalog.device_group(d) == "EF"
                      and catalog.device_factory[d] == ext.factory_cd)
        if not pool:
            # 지정한 현장에 EF 장비가 한 대도 없다 — 조용히 안내만 하고 끝내지
            # 않고, EF 장비가 있는 다른 현장으로 바로 바꿔 물을 수 있게 한다.
            alt = sorted({catalog.device_factory[d] for d in catalog.devices
                          if catalog.device_group(d) == "EF"})[:8]
            anchor = ext.alias_used or ext.factory_cd
            return _clar(
                f"{catalog.factory_label(ext.factory_cd)}에는 온도·배터리를 측정하는 "
                "EF 장비가 없습니다 — EF 장비가 있는 다른 현장을 선택해 주세요.",
                [catalog.factory_label(f) for f in alt],
                followups=[flex_sub(text, anchor, catalog.factory_label(f))
                           for f in alt])
        anchor = ext.alias_used or ext.factory_cd
        fu = [flex_sub(text, anchor, catalog.device_names.get(d, d))
              for d in pool[:3]] if anchor else [
            f"{catalog.device_names.get(d, d)} {text}" for d in pool[:3]]
        return _clar(
            f"'{p.intent}' 질의는 장비를 지정해야 합니다 — 장비명 또는 장비 코드로 "
            "질문해 주세요.",
            [f"{d} ({catalog.device_names.get(d, '이름 없음')})" for d in pool[:8]]
            or ["python -m query catalog 로 장비 목록 확인"], followups=fu)

    if (p.template_id in FACTORY_CHOICE_OPTIONAL and not all_sites_confirmed
            and "전체" not in text
            and ext.factory_cd is None and ext.device_cd is None
            and ext.factory_cds is None and ext.device_cds is None):
        facs = sorted(catalog.factories)
        return _clar(
            f"'{p.intent}'는 현장을 지정하지 않으면 전체 현장을 합산합니다 — "
            "특정 현장만 보시겠어요?",
            [catalog.factory_label(f) for f in facs[:9]] + ["전체 집계 (현장 구분 없이)"],
            followups=[f"{catalog.factory_label(f)} {text}" for f in facs[:9]]
            + [f"{text} (현장 구분 없이 전체 집계)"])

    # "전체 집계"를 이미 골랐다면, 다음 되묻기(기간)의 후속 질문에도 그
    # 선택이 그대로 남아있게 표시자를 다시 붙인다 — 안 붙이면 기간을 고른
    # 다음 턴에 현장을 또 묻는다(표시자가 사라져 다시 미확정처럼 보임).
    all_sites_suffix = " (현장 구분 없이 전체 집계)" if all_sites_confirmed else ""
    try:
        period = parse_period(text, now)
    except PeriodError as e:
        return Parse("error", error={"code": e.code, "message": str(e)})
    except PeriodClarification as e:
        vague = re.search(r"얼마\s*전|요즘|근래|한동안", text)
        if vague:
            fu = [text.replace(vague.group(0), rep, 1) + all_sites_suffix
                  for rep in ("최근 7일", "지난주")]
        else:
            fu = [f"{rep} {text}{all_sites_suffix}" for rep in ("지난주", "어제")]
        return _clar(str(e), e.choices, followups=fu)
    if period is None:
        return _clar("조회 기간이 없습니다. 기간을 지정해 주세요.",
                     ["오늘", "어제", "최근 7일", "지난주", "2030-01-01 ~ 2030-01-14"],
                     followups=[f"{rep} {text}{all_sites_suffix}" for rep in
                                ("지난주", "어제", "최근 7일")])
    p.period = period
    p.caveats.extend(period.caveats)

    m = re.search(r"(?:상위|톱|top)\s*(\d+)", text, re.IGNORECASE)
    if m:
        n = int(m.group(1))
        if not (1 <= n <= MAX_TOP_N):
            return Parse("error", error={
                "code": "invalid_param",
                "message": f"상위 N은 1~{MAX_TOP_N} 사이여야 합니다: {n}"})
        p.top_n = n

    if p.template_id in DAY_LEVEL and not period.day_aligned:
        p.caveats.append("이 지표는 일 단위 마트 기준이라 기간을 날짜 경계로 확장해 계산합니다")
    return p
