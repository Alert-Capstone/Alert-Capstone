"""한국어 기간 표현 → [start, end) 해석.

기준 시각(now)은 호출자가 주입한다. 기본은 실제 실행 시각이며,
데이터가 과거라는 이유로 자동으로 바꾸지 않는다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

MAX_PERIOD_DAYS = 400


class PeriodError(Exception):
    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code = code


class PeriodClarification(Exception):
    """기간 표현이 모호 — 실행하지 말고 선택지를 반환."""
    def __init__(self, msg: str, choices: list[str]):
        super().__init__(msg)
        self.choices = choices


@dataclass
class Period:
    start: datetime
    end: datetime                      # 배타적
    label: str
    day_aligned: bool = True
    caveats: list = field(default_factory=list)

    def as_dict(self):
        return {"start": self.start.isoformat(sep=" "),
                "end": self.end.isoformat(sep=" "), "label": self.label,
                "end_exclusive": True}


def _day(d: date) -> datetime:
    return datetime.combine(d, time.min)


def _validate(p: Period) -> Period:
    if p.end <= p.start:
        raise PeriodError("invalid_period",
                          f"종료({p.end})가 시작({p.start})보다 이르거나 같습니다")
    if (p.end - p.start) > timedelta(days=MAX_PERIOD_DAYS):
        raise PeriodError("invalid_period",
                          f"기간이 {MAX_PERIOD_DAYS}일을 초과합니다")
    return p


_DATE = r"(\d{4})-(\d{1,2})-(\d{1,2})"
_TIME = r"(\d{1,2}):(\d{2})(?::(\d{2}))?"
_KDATE = r"(?:(\d{4})년\s*)?(\d{1,2})월\s*(\d{1,2})일"
_SEP = r"\s*(?:~|-|부터|에서)\s*"

_RE_RANGE = re.compile(
    rf"{_DATE}(?:[ T]{_TIME})?{_SEP}{_DATE}(?:[ T]{_TIME})?(?:\s*까지)?")
_RE_SINGLE = re.compile(rf"{_DATE}(?:[ T]{_TIME})?")
_RE_KRANGE = re.compile(rf"{_KDATE}{_SEP}{_KDATE}(?:\s*까지)?")
_RE_KSINGLE = re.compile(_KDATE)
_RE_RECENT = re.compile(r"(?:최근|지난)\s*(\d+)\s*일")
_RE_VAGUE = re.compile(r"최근|얼마\s*전|요즘|근래")


def _mk(y, m, d, hh=None, mm=None, ss=None):
    try:
        dt = datetime(int(y), int(m), int(d))
        if hh is not None:   # 24:00, 10:60 등 잘못된 시각도 구조화 오류로 (2-A H1)
            dt = dt.replace(hour=int(hh), minute=int(mm), second=int(ss or 0))
        return dt
    except ValueError as e:
        raise PeriodError("invalid_period",
                          f"잘못된 날짜/시각: {y}-{m}-{d} {hh or ''}:{mm or ''} ({e})")


# 한글 복합어 오탐 방지: '오늘내일', '어제오늘'은 상대 날짜 키워드가 아님 (2-A H3)
_RE_TODAY = re.compile(r"오늘(?!내일)")
_RE_YESTER = re.compile(r"어제(?!오늘)")
# '그제서야'(그제야 = '그때가 되어서야') 는 날짜가 아니라 시점 부사라 제외
_RE_DBY = re.compile(r"그저께|그제(?!서?야)")
_RE_WEEK_THIS = re.compile(r"이번\s*주")
_RE_WEEK_LAST = re.compile(r"지난\s*주|저번\s*주")
_RE_ONEWEEK = re.compile(r"일주일|1주일")
_RE_SLASH = re.compile(r"\b(\d{1,2})/(\d{1,2})\b")


def _relative_hits(text: str) -> list[str]:
    hits = []
    if _RE_TODAY.search(text):
        hits.append("오늘")
    if _RE_YESTER.search(text):
        hits.append("어제")
    if _RE_DBY.search(text):
        hits.append("그저께")
    if _RE_WEEK_THIS.search(text):
        hits.append("이번 주")
    if _RE_WEEK_LAST.search(text):
        hits.append("지난주")
    if _RE_RECENT.search(text):
        hits.append("최근 N일")
    return hits


def parse_period(text: str, now: datetime) -> Period | None:
    """텍스트에서 기간을 해석. 기간 표현이 없으면 None."""
    # 숫자와 날짜 단위 사이의 공백 및 생략된 두 번째 월을 정규화한다.
    text = re.sub(r"(\d)\s+(년|월|일)", r"\1\2", text)
    text = re.sub(r"((?:\d{4}년\s*)?(\d{1,2})월\s*\d{1,2}일)"
                  r"(\s*(?:부터|에서|~|-)\s*)(\d{1,2})일",
                  lambda m: f"{m[1]}{m[3]}{m[2]}월 {m[4]}일", text)
    # 연도 없는 점/하이픈 날짜도 지원하되 장비 ID나 ISO 날짜 일부는 건드리지 않는다.
    text = re.sub(r"(?<![\w.\-/])(\d{1,2})[.\-](\d{1,2})(?![\d.\-/])",
                  r"\1/\2", text)
    today = _day(now.date())

    # '어제부터 오늘까지' 류 상대 범위 (2-A H2)
    if re.search(r"어제\s*(?:부터|에서|~)\s*오늘", text):
        return _validate(Period(today - timedelta(days=1), today + timedelta(days=1),
                                f"어제~오늘 ({(today - timedelta(days=1)).date()} ~ {today.date()})"))
    if re.search(r"오늘\s*(?:부터|에서|~)\s*어제", text):
        raise PeriodError("invalid_period", "'오늘부터 어제까지'는 역순 기간입니다")

    m = _RE_RANGE.search(text)
    if m:
        g = m.groups()
        s_has_time, e_has_time = g[3] is not None, g[9] is not None
        start = _mk(g[0], g[1], g[2], *(g[3:6] if s_has_time else (None,) * 3))
        end = _mk(g[6], g[7], g[8], *(g[9:12] if e_has_time else (None,) * 3))
        caveats = []
        if e_has_time or s_has_time:
            if not e_has_time:          # 종료가 날짜만이면 그 날짜 포함
                end = end + timedelta(days=1)
            label = f"{start} ~ {end} (종료 배타)"
            day_aligned = (start.time() == time.min and end.time() == time.min)
            if e_has_time:
                caveats.append("종료 시각은 포함되지 않습니다 ([start, end) 구간)")
        else:
            end = end + timedelta(days=1)   # 한국어 종료일 포함 → 다음날 00:00 배타
            label = f"{start.date()} ~ {(end - timedelta(days=1)).date()} (양끝 포함)"
            day_aligned = True
        return _validate(Period(start, end, label, day_aligned, caveats))

    m = _RE_KRANGE.search(text)
    if m:
        g = m.groups()
        y1 = g[0] or now.year
        y2 = g[3] or y1
        start = _mk(y1, g[1], g[2])
        end = _mk(y2, g[4], g[5]) + timedelta(days=1)
        if end <= start and not (g[0] or g[3]):   # 연도 미지정 교차 범위 (2-A M4)
            raise PeriodClarification(
                f"연도가 없어 두 날짜를 모두 {now.year}년으로 해석하면 종료가 시작보다 "
                "이릅니다. 연도를 명시해 주세요.",
                [f"{now.year}년 12월 30일부터 {now.year + 1}년 1월 2일까지"])
        caveats = [] if g[0] else [f"연도가 없어 기준 시각의 연도({now.year})로 해석했습니다"]
        return _validate(Period(start, end,
                                f"{start.date()} ~ {(end - timedelta(days=1)).date()} (양끝 포함)",
                                True, caveats))

    # M/D 슬래시 범위 (예: 10/5~10/7) — 연도는 기준 시각 기준
    m = re.search(rf"(\d{{1,2}})/(\d{{1,2}}){_SEP}(\d{{1,2}})/(\d{{1,2}})(?:\s*까지)?",
                  text)
    if m:
        start = _mk(now.year, m.group(1), m.group(2))
        end = _mk(now.year, m.group(3), m.group(4)) + timedelta(days=1)
        return _validate(Period(
            start, end,
            f"{start.date()} ~ {(end - timedelta(days=1)).date()} (양끝 포함)", True,
            [f"연도가 없어 기준 시각의 연도({now.year})로 해석했습니다"]))

    # 날짜 2개(비범위)·명시 날짜+상대 표현 공존 → 조용히 고르지 않는다 (2-A H3)
    n_explicit = (len(_RE_SINGLE.findall(text)) + len(_RE_KSINGLE.findall(text))
                  + len(_RE_SLASH.findall(text)))
    rel = _relative_hits(text)
    if n_explicit >= 2:
        raise PeriodClarification(
            "날짜가 여러 개 인식되어 조회 기간을 정할 수 없습니다. "
            "범위('~' 또는 '부터…까지')로 지정해 주세요.",
            ["2030-01-01 ~ 2030-01-03", "2030-01-01 하루"])
    if n_explicit >= 1 and rel:
        raise PeriodClarification(
            f"명시 날짜와 상대 표현({', '.join(rel)})이 함께 있어 기간이 모호합니다. "
            "하나만 사용해 주세요.",
            ["명시 날짜만 (예: 2030-01-01)", "상대 표현만 (예: 어제)"])

    m = _RE_RECENT.search(text)
    if m:
        n = int(m.group(1))
        if n <= 0:
            raise PeriodError("invalid_period", f"최근 {n}일은 해석할 수 없습니다")
        start = today - timedelta(days=n - 1)
        end = today + timedelta(days=1)
        return _validate(Period(
            start, end, f"최근 {n}일 ({start.date()} ~ {today.date()}, 오늘 포함)",
            True, ["'최근 N일' = 오늘 포함 N개 달력일"]))

    if _RE_ONEWEEK.search(text):
        start = today - timedelta(days=6)
        return _validate(Period(start, today + timedelta(days=1),
                                f"일주일 ({start.date()} ~ {today.date()}, 오늘 포함)",
                                True, ["'일주일'은 오늘 포함 최근 7일로 해석했습니다"]))
    if len(rel) >= 2:
        raise PeriodClarification(
            f"상대 날짜 표현이 여러 개입니다({', '.join(rel)}). 하나만 사용해 주세요.",
            rel)
    if _RE_TODAY.search(text):
        return _validate(Period(today, today + timedelta(days=1),
                                f"오늘 ({today.date()})"))
    if _RE_YESTER.search(text):
        y = today - timedelta(days=1)
        return _validate(Period(y, today, f"어제 ({y.date()})"))
    if _RE_DBY.search(text):
        d = today - timedelta(days=2)
        return _validate(Period(d, d + timedelta(days=1), f"그저께 ({d.date()})"))
    if _RE_WEEK_THIS.search(text):
        mon = today - timedelta(days=today.weekday())
        return _validate(Period(mon, mon + timedelta(days=7),
                                f"이번 주 ({mon.date()} 월요일부터 7일, 주 시작=월요일)"))
    if _RE_WEEK_LAST.search(text):
        mon = today - timedelta(days=today.weekday() + 7)
        return _validate(Period(mon, mon + timedelta(days=7),
                                f"지난주 ({mon.date()} 월요일부터 7일, 주 시작=월요일)"))

    m = _RE_SLASH.search(text)
    if m:
        start = _mk(now.year, m.group(1), m.group(2))
        return _validate(Period(start, start + timedelta(days=1),
                                f"{start.date()} 하루", True,
                                [f"연도가 없어 기준 시각의 연도({now.year})로 해석했습니다"]))

    m = _RE_SINGLE.search(text)
    if m:
        g = m.groups()
        if g[3] is not None:   # 단일 시각 — 기간으로 부적합
            raise PeriodError("invalid_period",
                              "단일 시각만으로는 기간을 정할 수 없습니다. 범위로 지정하세요")
        start = _mk(g[0], g[1], g[2])
        return _validate(Period(start, start + timedelta(days=1),
                                f"{start.date()} 하루"))

    m = _RE_KSINGLE.search(text)
    if m:
        y = m.group(1) or now.year
        start = _mk(y, m.group(2), m.group(3))
        caveats = [] if m.group(1) else [
            f"연도가 없어 기준 시각의 연도({now.year})로 해석했습니다"]
        return _validate(Period(start, start + timedelta(days=1),
                                f"{start.date()} 하루", True, caveats))

    # 월 전체 요청: 말일은 달력으로 계산하며 윤년/12월도 포함한다.
    m = re.search(r"(?:(\d{4})년\s*)?(\d{1,2})월(?!\s*\d+일)", text)
    if m:
        year, month = int(m[1] or now.year), int(m[2])
        start = _mk(year, month, 1)
        end = _mk(year + (month == 12), 1 if month == 12 else month + 1, 1)
        caveats = [] if m[1] else [f"연도가 없어 기준 시각의 연도({now.year})로 해석했습니다"]
        return _validate(Period(start, end, f"{year}년 {month}월 전체", True, caveats))

    if re.search(r"최근", text):
        # 수량 없는 '최근'은 관례적 기본값(7일)으로 해석하고 명시 고지 (수용 폭 확대)
        start = datetime.combine(now.date(), time.min) - timedelta(days=6)
        return _validate(Period(
            start, datetime.combine(now.date(), time.min) + timedelta(days=1),
            "최근 7일 (오늘 포함)", True,
            ["기간 수량이 없어 '최근'을 최근 7일로 해석했습니다 — 다른 기간은 "
             "'최근 N일'로 지정"]))
    if _RE_VAGUE.search(text):
        raise PeriodClarification(
            "'얼마 전'·'요즘' 같은 표현은 기간이 모호합니다. 기간을 구체적으로 지정해 주세요.",
            ["최근 7일", "어제", "지난주", "2030-01-01 ~ 2030-01-14"])
    return None
