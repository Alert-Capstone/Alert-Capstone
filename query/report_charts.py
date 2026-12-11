"""질의 보고서용 차트 6종 (matplotlib, PNG) — LLM을 쓰지 않는 결정적 렌더링.

세로 막대(bar) · 선(line) · 가로 막대(hbar) · 묶음 막대(grouped) · 분포(hist) · 타임라인(timeline)

입력은 질의 결과 rows와 query_report.classify()가 만든 spec(결과 형태·축 컬럼·단위)이다.
차트 종류를 늘려도 토큰 소모는 0 — 종류 선택은 규칙표, 그림은 코드가 그린다.
스타일(색·격자·글꼴)은 기존 query/charts.py와 같다.
"""
from __future__ import annotations

import math
import statistics
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from matplotlib.ticker import FuncFormatter

from .charts import ACCENT, DARK, GRAY, LINEC, _KD, _style, mdates, plt

CHART_LABELS = {"bar": "세로 막대", "line": "선", "hbar": "가로 막대",
                "grouped": "묶음 막대", "hist": "분포", "timeline": "타임라인"}
TOP_N = 15                 # 가로 막대 최대 항목 수
TIMELINE_MAX_ROWS = 20     # 타임라인 최대 장비 수
_SERIES_COLORS = [ACCENT, "#f59e0b", "#10b981", "#8b5cf6", "#ef4444", "#0ea5e9",
                  "#64748b", "#d946ef"]


def _ts(v) -> datetime:
    return v if isinstance(v, datetime) else datetime.fromisoformat(str(v))


def fmt_value(v, unit: str) -> str:
    """단위별 표시 — 초는 시간/분, 나머지는 천 단위 구분."""
    if v is None:
        return "-"
    if unit == "초":
        s = int(round(v))
        if s >= 86400:
            return f"{s // 86400}일 {s % 86400 // 3600}시간"
        if s >= 3600:
            return f"{s // 3600}시간 {s % 3600 // 60}분"
        return f"{s // 60}분 {s % 60}초"
    if isinstance(v, float) and not v.is_integer():
        return f"{v:,.1f}{unit}"
    return f"{int(v):,}{unit}"


def _axis_fmt(ax, unit: str, axis="y"):
    if unit == "초":
        peak = max(ax.get_ylim()[1] if axis == "y" else ax.get_xlim()[1], 1)
        div, name = (3600, "시간") if peak >= 7200 else ((60, "분") if peak >= 120 else (1, "초"))
        f = FuncFormatter(lambda v, _: f"{v / div:g}{name}")
    else:
        f = FuncFormatter(lambda v, _: f"{v:,.0f}" if abs(v) >= 100 or float(v).is_integer()
                          else f"{v:,.1f}")
    (ax.yaxis if axis == "y" else ax.xaxis).set_major_formatter(f)


def _x_label(v, granularity: str) -> str:
    d = _ts(v)
    if granularity == "hour":
        return f"{d.hour}시"
    return f"{d.strftime('%m-%d')}\n{_KD[d.weekday()]}"


def _finish(fig, ax, spec, out_path, legend=False):
    fig.suptitle(spec["title"], x=0.04, y=0.975, ha="left", fontsize=13.5,
                 fontweight="bold")
    ax.set_title(spec.get("subtitle", ""), loc="left", fontsize=9.5, color=GRAY, pad=10)
    cap = spec.get("caption")
    if cap:
        fig.text(0.04, 0.015, "ⓘ " + cap, fontsize=8, color=GRAY)
    if legend and len(ax.get_legend_handles_labels()[0]) > 1:
        ax.legend(loc="best", fontsize=8.5, frameon=False)
    ax.grid(axis="both", alpha=0.6, color=LINEC, linewidth=0.8)
    ax.set_axisbelow(True)
    fig.tight_layout(rect=(0, 0.05 if cap else 0.01, 1, 0.92))
    fig.savefig(out_path, dpi=150)
    plt.close(fig)


# ---------- 데이터 준비 (형태별 → 차트 입력) ----------

def _label(spec, row) -> str:
    lab = spec.get("label_col")
    raw = row.get(lab) if lab else None
    names = spec.get("names") or {}
    text = str(names.get(raw, raw)) if raw is not None else "-"
    # 같은 장비가 채널별로 여러 행이면 채널을 붙여 구분 (예: '… (EF_DEMO_B_002) A1')
    det = spec.get("detail_col")
    if det and row.get(det) is not None:
        text = f"{text} {row[det]}"
    return text


def _ranked(spec, rows, top=TOP_N):
    """(라벨, 값) 내림차순 상위 N — 순위·분포·단일 다행 결과 공용."""
    y = spec["y"]
    pairs = [(_label(spec, r), r.get(y)) for r in rows if r.get(y) is not None]
    rev = spec.get("ascending") is not True
    pairs.sort(key=lambda p: p[1], reverse=rev)
    return pairs[:top], len(pairs) > top


def _interval_by_label(spec, rows):
    s, e = spec["start_col"], spec["end_col"]
    tot = defaultdict(float)
    for r in rows:
        if r.get(s) and r.get(e):
            tot[_label(spec, r)] += (_ts(r[e]) - _ts(r[s])).total_seconds()
    return sorted(tot.items(), key=lambda p: p[1], reverse=True)


def _event_counts(spec, rows):
    """이벤트 시각 → 일별(하루 이하는 시간대별) 건수."""
    tcol = spec["time_col"]
    times = [_ts(r[tcol]) for r in rows if r.get(tcol)]
    if not times:
        return [], "day"
    span = (max(times) - min(times)).total_seconds()
    gran = "hour" if span <= 86400 else "day"
    key = (lambda t: t.replace(minute=0, second=0, microsecond=0)) if gran == "hour" \
        else (lambda t: t.replace(hour=0, minute=0, second=0, microsecond=0))
    c = Counter(key(t) for t in times)
    return sorted(c.items()), gran


# ---------- 차트 종류별 렌더러 ----------

def _bar(spec, rows, out_path):
    shape, unit = spec["shape"], spec["unit"]
    if shape == "events":
        pts, gran = _event_counts(spec, rows)
        xs = [_x_label(t, gran) for t, _ in pts]
        ys = [n for _, n in pts]
        unit = "건"
    elif shape in ("time",):
        xs = [_x_label(r[spec["x"]], spec["granularity"]) for r in rows]
        ys = [r.get(spec["y"]) or 0 for r in rows]
    else:   # rank / snapshot / single-multirow → 세로 막대(상위 N)
        pairs, _ = _ranked(spec, rows)
        xs = [p[0] for p in pairs]
        ys = [p[1] for p in pairs]
    fig, ax = plt.subplots(figsize=(max(7, len(xs) * 0.6), 4.8))
    peak = max(ys) if ys else 0
    ax.bar(range(len(xs)), ys, width=0.6,
           color=[DARK if (y == peak and peak > 0 and len(ys) > 1) else ACCENT for y in ys])
    ax.set_xticks(range(len(xs)))
    rot = 0 if shape in ("time", "events") or len(xs) <= 6 else 35
    ax.set_xticklabels(xs, fontsize=8.5, rotation=rot, ha="right" if rot else "center")
    if len(xs) <= 31:
        for i, y in enumerate(ys):
            if y:
                ax.annotate(fmt_value(y, unit), (i, y), textcoords="offset points",
                            xytext=(0, 3), ha="center", fontsize=8, color="#374151")
    if peak > 0:
        ax.set_ylim(0, peak * 1.18)
    _axis_fmt(ax, unit)
    _style(ax)
    _finish(fig, ax, spec, out_path)


def _line(spec, rows, out_path):
    fig, ax = plt.subplots(figsize=(11, 5))
    x = spec["x"]
    xs = [_ts(r[x]) for r in rows]
    series = spec.get("series") or [(spec["y"], spec.get("y_label", ""))]
    for i, (col, lab) in enumerate(series[:8]):
        ys = [r.get(col) for r in rows]
        ax.plot(xs, [float("nan") if v is None else v for v in ys],
                color=_SERIES_COLORS[i % len(_SERIES_COLORS)], linewidth=1.5,
                marker="o" if len(xs) <= 40 else None, markersize=4, label=lab)
    span = (max(xs) - min(xs)).total_seconds() if len(xs) > 1 else 0
    fmt = "%H:%M" if span <= 86400 * 1.5 else "%m-%d"
    ax.xaxis.set_major_formatter(mdates.DateFormatter(fmt))
    ax.xaxis.set_major_locator(mdates.AutoDateLocator(maxticks=9))
    _axis_fmt(ax, spec["unit"])
    _style(ax)
    fig.autofmt_xdate(rotation=0, ha="center")
    _finish(fig, ax, spec, out_path, legend=True)


def _hbar(spec, rows, out_path):
    unit = spec["unit"]
    if spec["shape"] == "interval":
        pairs = _interval_by_label(spec, rows)
        more = len(pairs) > TOP_N
        pairs = pairs[:TOP_N]
        unit = "초"
    elif spec["shape"] == "grouped":
        tot = defaultdict(float)
        for r in rows:
            tot[_label(spec, r)] += r.get(spec["y"]) or 0
        pairs = sorted(tot.items(), key=lambda p: p[1], reverse=True)[:TOP_N]
        more = len(tot) > TOP_N
    else:
        pairs, more = _ranked(spec, rows)
    labels = [p[0] for p in pairs][::-1]
    vals = [p[1] for p in pairs][::-1]
    fig, ax = plt.subplots(figsize=(9, max(3.2, 0.42 * len(labels) + 1.6)))
    ax.barh(range(len(labels)), vals, height=0.6,
            color=[DARK if i == len(vals) - 1 else ACCENT for i in range(len(vals))])
    ax.set_yticks(range(len(labels)))
    ax.set_yticklabels(labels, fontsize=8.5)
    peak = max(vals) if vals else 0
    for i, v in enumerate(vals):
        ax.annotate(fmt_value(v, unit), (v, i), textcoords="offset points",
                    xytext=(4, 0), va="center", fontsize=8, color="#374151")
    if peak > 0:
        ax.set_xlim(0, peak * 1.22)
    _axis_fmt(ax, unit, axis="x")
    _style(ax)
    if more:
        spec = {**spec, "caption": f"상위 {TOP_N}개만 표시"
                + (f" · {spec['caption']}" if spec.get("caption") else "")}
    _finish(fig, ax, spec, out_path)


def _grouped(spec, rows, out_path):
    a, b, y = spec["label_col"], spec["group_col"], spec["y"]
    names = spec.get("names") or {}
    cats = sorted({r.get(a) for r in rows}, key=lambda k: -sum(
        (r.get(y) or 0) for r in rows if r.get(a) == k))[:TOP_N]
    groups = sorted({r.get(b) for r in rows})
    val = {(r.get(a), r.get(b)): r.get(y) or 0 for r in rows}
    w = 0.8 / max(len(groups), 1)
    fig, ax = plt.subplots(figsize=(max(7, len(cats) * 1.1), 4.8))
    for gi, g in enumerate(groups):
        xs = [i + (gi - (len(groups) - 1) / 2) * w for i in range(len(cats))]
        ax.bar(xs, [val.get((c, g), 0) for c in cats], width=w,
               color=_SERIES_COLORS[gi % len(_SERIES_COLORS)], label=str(g))
    ax.set_xticks(range(len(cats)))
    ax.set_xticklabels([str(names.get(c, c)) for c in cats], fontsize=8.5,
                       rotation=0 if len(cats) <= 5 else 30,
                       ha="center" if len(cats) <= 5 else "right")
    _axis_fmt(ax, spec["unit"])
    _style(ax)
    _finish(fig, ax, spec, out_path, legend=True)


def _hist(spec, rows, out_path):
    vals = [r.get(spec["y"]) for r in rows if r.get(spec["y"]) is not None]
    fig, ax = plt.subplots(figsize=(9, 4.8))
    bins = max(5, min(20, int(math.sqrt(len(vals))) + 1)) if vals else 5
    ax.hist(vals, bins=bins, color=ACCENT, edgecolor="white")
    if vals:
        med = statistics.median(vals)
        ax.axvline(med, color=DARK, linestyle="--", linewidth=1.2)
        ax.annotate(f"중앙값 {fmt_value(med, spec['unit'])}", (med, ax.get_ylim()[1] * 0.92),
                    xytext=(6, 0), textcoords="offset points", fontsize=8.5, color=DARK)
    ax.set_ylabel("항목 수")
    ax.set_xlabel(spec.get("y_label") or "", color=GRAY)
    _axis_fmt(ax, spec["unit"], axis="x")
    _style(ax)
    _finish(fig, ax, spec, out_path)


def _timeline(spec, rows, out_path):
    names = spec.get("names") or {}
    lab = spec.get("label_col")
    if spec["shape"] == "interval":
        s, e = spec["start_col"], spec["end_col"]
        order = [p[0] for p in _interval_by_label(spec, rows)][:TIMELINE_MAX_ROWS]
        idx = {k: i for i, k in enumerate(order)}
        fig, ax = plt.subplots(figsize=(11, max(3.2, 0.38 * len(order) + 1.8)))
        for r in rows:
            k = str(names.get(r.get(lab), r.get(lab)))
            if k in idx and r.get(s) and r.get(e):
                a, b = mdates.date2num(_ts(r[s])), mdates.date2num(_ts(r[e]))
                ax.barh(idx[k], max(b - a, 1 / 1440), left=a, height=0.55, color=ACCENT)
    else:   # events — 시점 점 표시
        tcol = spec["time_col"]
        cnt = Counter(str(names.get(r.get(lab), r.get(lab))) for r in rows)
        order = [k for k, _ in cnt.most_common(TIMELINE_MAX_ROWS)]
        idx = {k: i for i, k in enumerate(order)}
        fig, ax = plt.subplots(figsize=(11, max(3.2, 0.38 * len(order) + 1.8)))
        xs, ys = [], []
        for r in rows:
            k = str(names.get(r.get(lab), r.get(lab)))
            if k in idx and r.get(tcol):
                xs.append(_ts(r[tcol]))
                ys.append(idx[k])
        ax.scatter(xs, ys, s=14, color=ACCENT, alpha=0.7)
    ax.set_yticks(range(len(order)))
    ax.set_yticklabels(order, fontsize=8.5)
    ax.invert_yaxis()
    ax.xaxis_date()
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d %H시"))
    ax.xaxis.set_major_locator(mdates.AutoDateLocator(maxticks=8))
    _style(ax)
    fig.autofmt_xdate(rotation=0, ha="center")
    _finish(fig, ax, spec, out_path)


_RENDER = {"bar": _bar, "line": _line, "hbar": _hbar, "grouped": _grouped,
           "hist": _hist, "timeline": _timeline}


def render(kind: str, spec: dict, rows: list[dict], out_path: Path) -> None:
    _RENDER[kind](spec, rows, Path(out_path))
