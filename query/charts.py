"""기본 차트 3종 (PNG, matplotlib) — 입력은 질의 결과 rows 그대로.

- 미관측 버킷은 선으로 연결하지 않는다 (간격 > 버킷×1.5 → NaN 삽입).
- 다운샘플 시 가중평균 실선 + 최댓값 점선(피크 보존).
- 타임라인: 구간은 기간 경계 클립값 사용, error_code7은 점 마커,
  trailing 후보는 입력에 포함되지 않음(T07이 gap_inferred만 반환).
- 시각 표현은 일반 사용자 기준: 쉬운 제목, 값 라벨, 연도 없는 날짜·요일,
  전문용어는 하단 캡션으로. 데이터 자체는 바꾸지 않는다.
반환값: 실제로 그린 데이터(plotted) — 테스트가 결과 rows와 대조한다.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.ticker import FuncFormatter, MultipleLocator

plt.rcParams["font.family"] = ["Malgun Gothic", "Noto Sans CJK KR", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

MAX_TIMELINE_DEVICES = 20
_BUCKET_SEC = {"minute": 60, "hour": 3600}

ACCENT = "#2563eb"      # 기본
DARK = "#1e3a8a"        # 강조(최댓값 등)
GRAY = "#6b7280"
LINEC = "#c7ccd1"       # 격자선(눈금선) — 단색, 그라데이션 없음
_KD = "월화수목금토일"

# 화면 제목·캡션 (정식 지표명은 결과 JSON의 metric에 그대로 있음)
_FRIENDLY = {
    "fire_episode_daily": ("날짜별 확인된 화재 횟수",
                           "확인된 사건만 집계 · 사건 발생일 기준 · "
                           "센서 상태·테스트 제외"),
    "outage_daily": ("날짜별 통신 끊김 시간 (추정)",
                     "수신 공백(3분 초과) 기반 추정 — 실제 끊김의 상한값"),
    "temp_series": ("온도 변화", "선이 끊긴 구간은 데이터 미수신"),
    "battery_series": ("배터리 전압 변화",
                       "선이 끊긴 구간은 데이터 미수신 · 전압 0의 의미는 "
                       "기업 확인 전까지 미확정"),
    "temp_max_daily": ("날짜별 최고 온도", "점이 없는 날은 데이터 미수신"),
    "outage_list": ("통신 끊김 구간 (추정)",
                    "파란 막대 = 수신 공백으로 추정한 끊김 구간(상한) · "
                    "× = 장비가 보고한 통신 오류(에러코드 7)"),
    "neterr_daily": ("날짜별 네트워크 이상 신호 관측",
                     "네트워크 이상·기기 단절 시 기록되는 신호값(-99/-100, 기업 확인) "
                     "— 센서 측정값이 아님"),
}


def _ts(v) -> datetime:
    return v if isinstance(v, datetime) else datetime.fromisoformat(str(v))


def _gap_break(xs, ys, bucket_sec):
    """버킷 간격의 1.5배를 넘는 공백에 NaN을 삽입해 선 연결을 끊는다."""
    ox, oy = [], []
    prev = None
    for x, y in zip(xs, ys):
        if prev is not None and (x - prev).total_seconds() > bucket_sec * 1.5:
            ox.append(prev + timedelta(seconds=bucket_sec))
            oy.append(math.nan)
        ox.append(x)
        oy.append(y if y is not None else math.nan)
        prev = x
    return ox, oy


def _dur_short(sec: float) -> str:
    """75600 → '21시간', 7130 → '1시간 59분' — 값 라벨용 짧은 표기."""
    sec = int(round(sec))
    if sec <= 0:
        return "0"
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    parts = []
    if d:
        parts += [f"{d}일"] + ([f"{h}시간"] if h else [])
    elif h:
        parts += [f"{h}시간"] + ([f"{m}분"] if m else [])
    elif m:
        parts += [f"{m}분"] + ([f"{s}초"] if s else [])
    else:
        parts = [f"{s}초"]
    return " ".join(parts[:2])


def _scope_text(result) -> str:
    sc = result.get("resolved") or {}
    scope = sc.get("device_cd") or sc.get("factory_cd") or "전체 현장"
    # 장비만 지정된 경우 소속 현장을 병기 (2-C 지적 4 / 최종 B 지적 2)
    if sc.get("device_cd") and not sc.get("factory_cd"):
        fac = sc.get("device_factory_cd") or (
            result["rows"][0].get("factory_cd") if result.get("rows") else None)
        if fac:
            scope = f"{fac} / {scope}"
    return scope


def _subtitle(result) -> str:
    rp = result.get("requested_period") or {}
    label = (rp.get("label") or "").split(" (")[0]
    try:  # 끝 미포함 → 사람 눈에는 양끝 포함 날짜로, 연도는 제거
        s = _ts(rp["start"])
        e = _ts(rp["end"]) - timedelta(seconds=1)
        label = label.replace(f"{s.year}-", "")
        dates = (s.strftime("%m-%d") if s.date() == e.date()
                 else f"{s.strftime('%m-%d')} ~ {e.strftime('%m-%d')}")
        if dates not in label:
            label = f"{label} ({dates})" if label else dates
    except Exception:
        pass
    suffix = "  ⚠ 행 상한 잘림 — 일부만 표시" if result.get("truncated") else ""
    return f"{_scope_text(result)} · {label}{suffix}"


def _header(result, template_id: str | None) -> tuple[str, str]:
    tid = template_id or result.get("template_id")
    friendly = _FRIENDLY.get(tid)
    title = friendly[0] if friendly else (result.get("intent") or "")
    caption = friendly[1] if friendly else ""
    if result.get("resolution") == "hour":
        if tid == "fire_episode_daily":
            title = "시간대별 확인된 화재 횟수"
            caption = ("확인된 사건 ID당 1건 · 사건 발생 시각 기준 · "
                       "센서 상태·테스트 제외")
        elif tid == "outage_daily":
            title = "시간대별 통신 끊김 시간 (추정)"
            caption = ("끊김 구간을 시간 버킷과 겹치는 초로 분할 — "
                       "수신 공백 기반 추정, 실제 끊김의 상한값")
        elif tid == "neterr_daily":
            title = "시간대별 네트워크 이상 신호 관측"
        elif tid == "temp_max_daily":
            title = "시간대별 최고 온도"
            caption = "점이 없는 시간대는 데이터 미수신"
    return title, caption


def _style(ax) -> None:
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(LINEC)
    ax.tick_params(colors=GRAY, labelsize=9)
    ax.yaxis.label.set_color(GRAY)


def _finish(fig, ax, result, template_id, out_path, extra_caption="") -> None:
    title, caption = _header(result, template_id)
    if extra_caption:
        caption = f"{caption} · {extra_caption}" if caption else extra_caption
    fig.suptitle(title, x=0.04, y=0.975, ha="left",
                 fontsize=13.5, fontweight="bold")
    ax.set_title(_subtitle(result), loc="left", fontsize=9.5, color=GRAY, pad=10)
    if caption:
        fig.text(0.04, 0.015, "ⓘ " + caption, fontsize=8, color=GRAY)
    fig.tight_layout(rect=(0, 0.05 if caption else 0.01, 1, 0.92))
    fig.savefig(out_path, dpi=160)   # 확대(줌) 열람 대비 고해상도
    plt.close(fig)


def render(kind: str, template_id: str, result: dict, out_path: Path,
           device_names: dict | None = None) -> dict:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows = result["rows"]
    try:
        if kind == "line":
            return _line(template_id, result, rows, out_path)
        if kind == "bar":
            return _bar(template_id, result, rows, out_path)
        if kind == "timeline":
            return _timeline(result, rows, out_path, device_names or {})
        raise ValueError(f"알 수 없는 차트 종류: {kind}")
    except Exception:
        plt.close("all")   # 실패·취소 시에도 figure 누수 없이 해제 (3-A)
        raise


def _time_axis(ax, span_sec: float) -> None:
    """연도 없는 시각 축 — 범위에 맞는 해상도로."""
    if span_sec <= 86400 * 1.2:
        fmt = mdates.DateFormatter("%H:%M")
    elif span_sec <= 86400 * 3:
        fmt = mdates.DateFormatter("%m-%d %H시")
    else:
        fmt = mdates.DateFormatter("%m-%d")
    ax.xaxis.set_major_locator(mdates.AutoDateLocator(maxticks=9))
    ax.xaxis.set_major_formatter(fmt)


def _annotate_extreme(ax, xs, ys, text_fn, mode="max") -> None:
    """유효값의 최고/최저 지점에 값 라벨을 붙인다 (일반 사용자용 길잡이)."""
    pts = [(x, y) for x, y in zip(xs, ys)
           if y is not None and not (isinstance(y, float) and math.isnan(y))]
    if not pts:
        return
    x, y = (max if mode == "max" else min)(pts, key=lambda p: p[1])
    ax.annotate(text_fn(y), (x, y), textcoords="offset points",
                xytext=(0, 9 if mode == "max" else -14),
                ha="center", fontsize=9, fontweight="bold", color=DARK)


def _line(template_id, result, rows, out_path):
    bucket = result.get("resolution", "minute") \
        if template_id in ("temp_series", "battery_series") else "day"
    bsec = _BUCKET_SEC.get(bucket, 86400)
    downsampled = bool(result.get("downsampled"))
    fig, ax = plt.subplots(figsize=(11, 5))
    plotted = {}
    ann_xs, ann_ys = [], []           # 극값 주석 후보

    if template_id == "temp_series":
        xkey = "bucket"
        chans = result["resolved"]["channels"]
        for c in chans[:8]:
            xs = [_ts(r[xkey]) for r in rows]
            ys = [r.get(f"temp{c}_avg") for r in rows]
            gx, gy = _gap_break(xs, ys, bsec)
            ax.plot(gx, gy, label=f"{c} 채널", linewidth=1.6)
            plotted[f"{c}_avg"] = (xs, ys)
            ann_xs += xs; ann_ys += ys
            if downsampled:
                mx = [r.get(f"temp{c}_max") for r in rows]
                gx2, gy2 = _gap_break(xs, mx, bsec)
                ax.plot(gx2, gy2, linestyle="--", alpha=0.55,
                        label=f"{c} 채널 순간 최고")
                plotted[f"{c}_max"] = (xs, mx)
                ann_xs += xs; ann_ys += mx
        ax.set_ylabel("온도 (℃)")
        _annotate_extreme(ax, ann_xs, ann_ys, lambda v: f"최고 {v:g}℃")
    elif template_id == "battery_series":
        xs = [_ts(r["bucket"]) for r in rows]
        ys = [r.get("batt_mv_avg") for r in rows]
        gx, gy = _gap_break(xs, ys, bsec)
        ax.plot(gx, gy, label="평균 전압", color=ACCENT, linewidth=1.6)
        plotted["batt_mv_avg"] = (xs, ys)
        if downsampled:
            mx = [r.get("batt_mv_max") for r in rows]
            gx2, gy2 = _gap_break(xs, mx, bsec)
            ax.plot(gx2, gy2, linestyle="--", alpha=0.55, label="순간 최대")
            plotted["batt_mv_max"] = (xs, mx)
        ax.set_ylabel("전압 (mV)")
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}"))
        _annotate_extreme(ax, xs, ys, lambda v: f"최저 {v:,.0f}mV", mode="min")
    else:   # temp_max_daily — 미관측일은 NaN(선 끊김), 0으로 그리지 않음
        # 하루 이하 보고서는 시간대 버킷(bucket) 행이 들어온다
        hourly = result.get("resolution") == "hour"
        xs = [_ts(str(r["bucket"] if hourly else r["date"])) for r in rows]
        ys = [r.get("temp_max_c") for r in rows]
        gx, gy = _gap_break(xs, ys, 3600 if hourly else 86400)
        ax.plot(gx, gy, marker="o", color=ACCENT,
                label="시간대 최고 온도" if hourly else "그날의 최고 온도")
        plotted["temp_max_c"] = (xs, ys)
        ax.set_ylabel("온도 (℃)")
        _annotate_extreme(ax, xs, ys, lambda v: f"최고 {v:g}℃")

    _style(ax)
    ax.grid(axis="both", alpha=0.6, color=LINEC, linewidth=0.8)
    ax.set_axisbelow(True)
    if rows:
        try:
            first = _ts(rows[0].get("bucket") or str(rows[0]["date"]))
            last = _ts(rows[-1].get("bucket") or str(rows[-1]["date"]))
            _time_axis(ax, (last - first).total_seconds())
        except Exception:
            pass
    if len(ax.get_legend_handles_labels()[0]) > 1:
        ax.legend(loc="best", fontsize=8.5, frameon=False)
    fig.autofmt_xdate(rotation=0, ha="center")
    _finish(fig, ax, result, template_id, out_path,
            extra_caption="시간은 한국시간 가정(기업 확인 전)")
    return plotted


def _bar(template_id, result, rows, out_path):
    cfg = {"fire_episode_daily":
               ("episode_start_n", "알람 횟수 (건)",
                lambda v: f"{int(v):,}"),
           "outage_daily":
               ("outage_seconds_est", "끊김 시간",
                _dur_short),
           "neterr_daily":
               ("neterr_obs_n", "이상 신호 관측 (건)",
                lambda v: f"{int(v):,}")}[template_id]
    ycol, ylabel, fmt = cfg
    xkey = "date" if rows and "date" in rows[0] else "bucket"
    hourly = xkey == "bucket"            # 하루 이하 조회 → 시간대별 버킷
    xs = [str(r[xkey]) for r in rows]
    ys = [r[ycol] if r[ycol] is not None else 0 for r in rows]
    fig, ax = plt.subplots(figsize=(max(7, len(xs) * (0.55 if hourly else 0.9)),
                                    4.6))

    # 라벨: 시간대는 "9시", 날짜는 연도 제거 + 요일 병기, 가로 표기
    ticklabels = []
    for s in xs:
        try:
            d = datetime.fromisoformat(s)
            ticklabels.append(f"{d.hour}시" if hourly
                              else f"{d.strftime('%m-%d')}\n{_KD[d.weekday()]}")
        except ValueError:
            ticklabels.append(s)
    pos = range(len(xs))
    peak = max(ys) if ys else 0
    colors = [DARK if (len(ys) > 1 and y == peak and peak > 0) else ACCENT
              for y in ys]
    ax.bar(pos, ys, width=0.35 if len(xs) == 1 else 0.6, color=colors)
    if len(xs) == 1:        # 막대 1개가 화면을 꽉 채우지 않게 여백 확보
        ax.set_xlim(-1, 1)
    ax.set_xticks(list(pos))
    ax.set_xticklabels(ticklabels, fontsize=9)

    # 막대 위 값 라벨 — 눈금을 따라가지 않아도 읽히게.
    # 시간대 모드(막대 24개)에서는 0 라벨을 생략해 소음을 줄인다.
    for p, y in zip(pos, ys):
        if hourly and not y:
            continue
        ax.annotate(fmt(y) if y else "0", (p, y), textcoords="offset points",
                    xytext=(0, 4), ha="center", fontsize=9.5,
                    fontweight="bold", color="#374151")
    if peak > 0:
        ax.set_ylim(0, peak * 1.18)
    if template_id == "outage_daily":   # y축도 초가 아니라 시간/분으로
        if peak >= 2 * 3600:
            unit, uname = 3600, "시간"
        elif peak >= 120:
            unit, uname = 60, "분"
        else:
            unit, uname = 1, "초"
        # 눈금이 단위의 정수 배에 떨어지게 (8.33333분 같은 눈금 방지)
        base = max(1, math.ceil((peak or 1) / 5 / unit)) * unit
        ax.yaxis.set_major_locator(MultipleLocator(base))
        ax.yaxis.set_major_formatter(FuncFormatter(
            lambda v, _: f"{v/unit:g}{uname}"))
    else:
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{int(v):,}"))

    ax.set_ylabel(ylabel)
    _style(ax)
    ax.grid(axis="both", alpha=0.6, color=LINEC, linewidth=0.8)
    ax.set_axisbelow(True)
    _finish(fig, ax, result, template_id, out_path)
    return {ycol: (xs, ys)}


def _timeline(result, rows, out_path, device_names: dict):
    # 장비별 추정 단절 구간(클립) + error_code7 점 마커
    by_dev: dict[str, list] = {}
    for r in rows:
        by_dev.setdefault(r["device_cd"], []).append(
            (_ts(r["clip_start"]), _ts(r["clip_end"])))
    limited = False
    if len(by_dev) > MAX_TIMELINE_DEVICES:
        totals = {d: sum((e - s).total_seconds() for s, e in v)
                  for d, v in by_dev.items()}
        keep = sorted(totals, key=totals.get, reverse=True)[:MAX_TIMELINE_DEVICES]
        by_dev = {d: by_dev[d] for d in keep}
        limited = True
    err7 = result.get("error7_rows", [])
    # 단절 구간이 없어도 error7 관측이 있는 장비는 축에 표시하되,
    # 전체 장비 수는 상한을 넘기지 않는다 (2-C 지적 5)
    err7_only = sorted({e["device_cd"] for e in err7} - set(by_dev))
    devices = sorted(
        (sorted(by_dev) + err7_only)[:MAX_TIMELINE_DEVICES]
        if len(by_dev) + len(err7_only) > MAX_TIMELINE_DEVICES
        else sorted(by_dev) + err7_only)
    fig, ax = plt.subplots(figsize=(11, max(3, 0.4 * len(devices) + 1.8)))
    plotted = {"intervals": {}, "error7": []}
    for i, d in enumerate(devices):
        ivs = by_dev.get(d, [])
        spans = [(mdates.date2num(s), mdates.date2num(e) - mdates.date2num(s))
                 for s, e in ivs]
        if spans:
            ax.broken_barh(spans, (i - 0.35, 0.7), color=ACCENT, alpha=0.8)
            plotted["intervals"][d] = ivs
    e_map = {d: i for i, d in enumerate(devices)}
    for e in err7:
        d = e["device_cd"]
        if d in e_map:
            ax.plot(_ts(e["obs_ts"]), e_map[d], marker="x", color="#dc2626",
                    markersize=8, linestyle="none")
            plotted["error7"].append((d, _ts(e["obs_ts"])))
    ax.set_yticks(range(len(devices)))
    ax.set_yticklabels([device_names.get(d, d) for d in devices], fontsize=8)
    rp = result["requested_period"]
    ax.set_xlim(mdates.date2num(_ts(rp["start"])), mdates.date2num(_ts(rp["end"])))
    ax.xaxis_date()
    _time_axis(ax, (_ts(rp["end"]) - _ts(rp["start"])).total_seconds())
    handles = [Patch(facecolor=ACCENT, alpha=0.8, label="통신 끊김 구간 (추정)")]
    if plotted["error7"]:
        handles.append(Line2D([], [], marker="x", color="#dc2626",
                              linestyle="none", label="장비가 보고한 통신 오류"))
    ax.legend(handles=handles, loc="upper right", fontsize=8.5, frameon=False)
    _style(ax)
    ax.grid(axis="both", alpha=0.6, color=LINEC, linewidth=0.8)
    ax.set_axisbelow(True)
    fig.autofmt_xdate(rotation=0, ha="center")
    _finish(fig, ax, result, result.get("template_id") or "outage_list", out_path,
            extra_caption="단절 상위 20개 장비만 표시" if limited else "")
    return plotted
