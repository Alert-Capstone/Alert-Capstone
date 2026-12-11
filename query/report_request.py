"""채팅 → 보고서 변환 요청 해석 (기간·범위·차트 슬롯 채우기).

"보고서로 만들어줘" 같은 요청을 감지해, 바로 생성하지 않고 미리 채운 조건을
담은 확인 제안(report_offer)을 만든다. 실제 생성은 사용자가 '예'를 눌렀을 때
period_report()로 한다.

- LLM을 쓰지 않는 결정적 규칙이다 (같은 문장 → 같은 조건).
- 슬롯 우선순위: 이번 문장 > 직전 대화 맥락(세션) > 기본값.
  기간 기본값 = 최근 7일, 범위 기본값 = 전체 현장, 차트 기본값 = 전부.
- 차트는 '차트/그래프/추이'를 말하거나 'OO만'처럼 한정할 때만 골라 넣는다
  ("화재 보고서 만들어줘"는 주제 언급일 뿐 → 차트 전부).
"""
from __future__ import annotations

import json
import re
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

from .catalog import Catalog, Clarification
from .report import MAX_REPORT_DAYS, REPORT_CHARTS, REPORT_CHART_LABELS
from .timeparse import PeriodClarification, PeriodError, parse_period

DEFAULT_DAYS = 7

_REPORT_RE = re.compile(r"보고서|리포트|레포트|문서화|문서로")
_ALL_SCOPE_RE = re.compile(r"전체|모든\s*(현장|장비|매장|데이터)")
# 보고서 전용 기간 표현: "7일 전/7일간/7일치/7일 동안", "최근 7일", "하루", "N주"
_DAYS_RE = re.compile(r"(\d{1,3})\s*일\s*(?:전|간|치|동안)|최근\s*(\d{1,3})\s*일")
_ONE_DAY_RE = re.compile(r"하루")
_EXPLICIT_DATE_RE = re.compile(
    r"\d{4}\s*[-./년]\s*\d{1,2}|\d{1,2}\s*월\s*\d{1,2}\s*일|\b\d{1,2}/\d{1,2}\b")
_WEEKLY_RE = re.compile(r"주간\s*(?:보고서|리포트|레포트)")
_WEEKS_RE = re.compile(r"(\d|한|두|세|네)\s*주(?:일|간|치)?(?!\s*년)")
_WEEK_NUM = {"한": 1, "두": 2, "세": 3, "네": 4}
_CHART_KW = {
    "fire": re.compile(r"화재|알람|fire", re.I),
    "outage": re.compile(r"단절|끊김|통신|outage", re.I),
    "temp": re.compile(r"온도|temp", re.I),
}
_CHART_WORD_RE = re.compile(r"차트|그래프|추이")
# 'OO만' 한정 — '만들어'의 '만'은 제외
_ONLY_RE = re.compile(r"(화재|알람|단절|끊김|통신|온도)\s*(?:차트|그래프)?\s*만(?!들)")


def is_report_request(text: str) -> bool:
    return bool(_REPORT_RE.search(text or ""))


# "…보고서로 만들어줘 / 문서화해줘 / 리포트 뽑아줘" 꼬리 — 떼어 내면 조회 질문만 남는다
_REPORT_TAIL_RE = re.compile(
    r"(?:을|를)?\s*문서화\S*(?:\s*(?:해|하|진행)\S*)?"   # '문서'보다 먼저 — '문서화해줘'가 '화해줘'로 남지 않게
    r"|(?:을|를)?\s*(?:보고서|리포트|레포트|문서)(?:로|으로|를|형태로)?"
    r"(?:\s*(?:만들|작성|정리|뽑|생성|변환|바꿔|출력)\S*)?")
# '이 결과/방금 거' 등 직전 답변을 가리키는 표현 — 새 조회가 아니라 직전 결과 문서화
_PREV_REF_RE = re.compile(r"(?:이|위|방금|그|앞)\s*(?:결과|거|것|내용|데이터|표)|이거|이걸|이것")


def refers_to_previous(text: str) -> bool:
    return bool(_PREV_REF_RE.search(text or ""))
_ONLY_TAIL_RE = re.compile(r"(?:차트|그래프)?\s*만\b(?!들)")


# 차트 '종류' 표현 → 질의 보고서 차트 키 (query_report.CHART_KINDS)
_KIND_PATTERNS = [
    ("hbar", re.compile(r"가로\s*(?:막대|바)")),
    ("grouped", re.compile(r"(?:묶음|그룹|그룹형)\s*막대")),
    ("hist", re.compile(r"분포|히스토그램")),
    ("timeline", re.compile(r"타임\s*라인|간트")),
    ("line", re.compile(r"꺾은선|(?:선|라인)\s*(?:그래프|차트)|추세선")),
    ("bar", re.compile(r"(?:세로\s*)?막대|바\s*(?:그래프|차트)")),
]
_KIND_PHRASE_RE = re.compile(
    r"(?:가로|세로|묶음|그룹형?)?\s*(?:막대|꺾은선|히스토그램|타임\s*라인|분포|간트)\s*"
    r"(?:그래프|차트|도)?\s*(?:로|으로|형태로)?"
    r"|(?:선|라인|바)\s*(?:그래프|차트)\s*(?:로|으로|형태로)?")


def parse_chart_kinds(text: str) -> list[str] | None:
    """'가로 막대로', '선 그래프랑 막대' → ['hbar'] / ['line','bar']. 언급 없으면 None.
    '가로 막대'의 '막대'가 세로 막대로 이중 인식되지 않게 앞에서 찾은 구간은 지운다."""
    t, found = text or "", []
    for kind, pat in _KIND_PATTERNS:
        if pat.search(t):
            found.append(kind)
            t = pat.sub(" ", t)
    return found or None


def strip_report_words(text: str) -> str:
    """보고서 요청 문장에서 보고서 표현을 뗀 조회 질문 — 먼저 결과 표를
    보여준 뒤 문서화로 넘어가기 위해 쓴다. ('온도만' 같은 차트 한정 표현은
    차트 선택에 쓰이므로 질문에서는 '만'만 떼고 지표 단어는 남긴다.)"""
    t = _REPORT_TAIL_RE.sub(" ", text or "")
    t = _KIND_PHRASE_RE.sub(" ", t)      # 차트 종류 표현은 조회 질문에서 제외
    t = _ONLY_TAIL_RE.sub(" ", t)
    # 차트 표현을 떼고 홀로 남은 접속 조사('막대그래프랑 선 그래프' → '랑')
    t = re.sub(r"(?:^|(?<=\s))(?:이?랑|와|과|하고)(?=\s|$)", " ", t)
    t = re.sub(r"\s*[,.]\s*", " ", t)
    return re.sub(r"\s{2,}", " ", t).strip()


def _days_from_text(text: str) -> int | None:
    m = _DAYS_RE.search(text)
    if m:
        return int(m.group(1) or m.group(2))
    if _ONE_DAY_RE.search(text):
        return 1
    m = _WEEKS_RE.search(text)
    if m:
        g = m.group(1)
        return 7 * (int(g) if g.isdigit() else _WEEK_NUM[g])
    return None


def parse_charts(text: str) -> list[str] | None:
    """넣을 차트 목록. 한정 표현이 없으면 None(= 전부)."""
    found = [k for k in REPORT_CHARTS if _CHART_KW[k].search(text)]
    if found and (_CHART_WORD_RE.search(text) or _ONLY_RE.search(text)):
        return found
    return None


def _period_slot(text: str, now: datetime, ctx: dict | None) -> dict:
    """→ {"start": date, "end": date(포함), "days": int, "source": ...}"""
    today = now.date()
    # 명시 날짜가 있으면 그 날짜가 우선 ("2030-01-12 하루" = 10-12 하루)
    days = None if _EXPLICIT_DATE_RE.search(text) else _days_from_text(text)
    if days is not None:
        if days < 1 or days > MAX_REPORT_DAYS:
            raise PeriodError("invalid_period",
                              f"보고서 기간은 1~{MAX_REPORT_DAYS}일만 가능합니다")
        return {"start": today - timedelta(days=days - 1), "end": today,
                "days": days, "source": "question"}
    p = parse_period(text, now)          # 명시 날짜·어제·지난주 등 (모호하면 예외)
    if p is not None:
        s = p.start.date()
        e = (p.end - timedelta(microseconds=1)).date()
        return {"start": s, "end": e, "days": (e - s).days + 1,
                "source": "question"}
    if _WEEKLY_RE.search(text):          # "주간 보고서" → 최근 7일
        return {"start": today - timedelta(days=6), "end": today,
                "days": 7, "source": "question"}
    prev = (ctx or {}).get("period")
    if prev:
        s, e = date.fromisoformat(prev["start"]), date.fromisoformat(prev["end"])
        return {"start": s, "end": e, "days": (e - s).days + 1,
                "source": "context"}
    return {"start": today - timedelta(days=DEFAULT_DAYS - 1), "end": today,
            "days": DEFAULT_DAYS, "source": "default"}


def _scope_slot(text: str, cat: Catalog, ctx: dict | None):
    """→ (factory_cd, device_cd, source) 또는 Clarification."""
    if _ALL_SCOPE_RE.search(text):
        return None, None, "question"
    ext = cat.extract(text)
    if isinstance(ext, Clarification):
        return ext
    if ext.device_cd or ext.factory_cd:
        fac = ext.factory_cd or cat.device_factory.get(ext.device_cd)
        return fac, ext.device_cd, "question"
    if ctx and (ctx.get("factory_cd") or ctx.get("device_cd")):
        dev = ctx.get("device_cd")
        fac = ctx.get("factory_cd") or cat.device_factory.get(dev)
        return fac, dev, "context"
    return None, None, "default"


def _scope_label(cat: Catalog, factory: str | None, device: str | None) -> str:
    if device:
        name = cat.device_names.get(device)
        return f"{name} ({device})" if name else device
    if factory:
        return cat.factory_label(factory)
    return "전체 현장"


def _period_label(p: dict) -> str:
    s, e = p["start"].isoformat(), p["end"].isoformat()
    rng = s if s == e else f"{s} ~ {e}"
    return f"{rng} ({p['days']}일)"


def build_report_offer(text: str, now: datetime, cat: Catalog,
                       ctx: dict | None = None) -> dict:
    """보고서 요청 문장 → 확인 제안. 기간·범위가 모호하면 되묻기를 돌려준다."""
    base = {"question": text, "now_used": now.isoformat(sep=" "),
            "caveats": []}
    try:
        period = _period_slot(text, now, ctx)
    except PeriodClarification as e:
        return {**base, "status": "needs_clarification",
                "clarification": {"reason": str(e), "choices": e.choices,
                                  "followups": []}}
    except PeriodError as e:
        return {**base, "status": "error",
                "error": {"code": e.code, "message": str(e)}}
    scope = _scope_slot(text, cat, ctx)
    if isinstance(scope, Clarification):
        return {**base, "status": "needs_clarification",
                "clarification": scope.as_dict()}
    factory, device, scope_src = scope
    charts = parse_charts(text)

    notes = []
    if period["source"] == "context":
        notes.append("기간은 직전 답변의 조회 기간을 이어받았습니다")
    elif period["source"] == "default":
        notes.append(f"기간 언급이 없어 최근 {DEFAULT_DAYS}일로 제안합니다")
    if scope_src == "context":
        notes.append("범위는 직전 대화의 현장·장비를 이어받았습니다")
    elif scope_src == "default":
        notes.append("현장 언급이 없어 전체 현장으로 제안합니다")
    if charts is None:
        notes.append("차트 지정이 없어 추이 차트를 모두 넣습니다")

    req = {"factory_cd": factory, "device_cd": device,
           "scope_label": _scope_label(cat, factory, device),
           "scope_source": scope_src,
           "start": period["start"].isoformat(), "end": period["end"].isoformat(),
           "days": period["days"], "period_label": _period_label(period),
           "period_source": period["source"],
           "charts": charts,
           "chart_labels": [REPORT_CHART_LABELS[c]
                            for c in (charts or REPORT_CHARTS)],
           "source_question": (ctx or {}).get("question")}
    summary = (f"{req['scope_label']} · {req['period_label']} · 차트: "
               f"{', '.join(req['chart_labels'])}. 이 조건으로 보고서를 만들까요?")
    return {**base, "status": "report_offer", "summary": summary,
            "report_request": req, "caveats": notes,
            "choices": [{"label": "예, 생성", "action": "report_confirm"},
                        {"label": "아니오", "action": "report_cancel"}]}


# ---- 보고서 요청 기록 (누가 어떤 질문에서 어떤 조건으로 만들었는지) ----
_LOG_LOCK = threading.Lock()
LOG_NAME = "report_requests.jsonl"


def record_report_request(out_dir, entry: dict) -> Path:
    """보고서 폴더에 JSONL 한 줄 추가. 데이터 마트(data_out)는 읽기 전용이라
    건드리지 않는다. 키·개인정보는 넣지 않는다 (세션 id·조건·결과 id만)."""
    path = Path(out_dir) / LOG_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"logged_at": datetime.now().isoformat(timespec="seconds"),
                       **entry}, ensure_ascii=False, default=str)
    with _LOG_LOCK, path.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    return path
