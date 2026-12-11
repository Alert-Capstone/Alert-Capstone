"""Event-relative analysis over sensor observations.

'사고 전후'가 아니라 **이벤트 전후 분석**이다 — 실제 사고 레이블이 없으므로
사고·소화 성공·인과관계를 판정하지 않는다. 시각 하드코딩 없이 마트에서
이벤트를 선택하거나 장비·기준 시각을 명시해 실행한다.

- RS와 EF의 설치 위치·인접 관계는 확인되지 않았다 — RS 발보 마커를 EF 온도와
  겹쳐 보려면 사용자가 RS 장비를 **명시 선택**해야 하며, 자동 연결하지 않는다.
- 이벤트는 초 해상도, 센서값은 분 해상도다 — 윈도우 경계 분은 '버킷 시작 시각이
  [t0-N, t0+N) 안에 드는 분'으로 포함하며 실제 포함 버킷 범위를 결과에 표시한다.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from pathlib import Path

from .catalog import CHANNELS, Catalog
from .executor import Executor, QueryError
from .service import TZ_ASSUMPTION, _san

FIXED_CAVEATS = [
    "'이벤트 전후 분석'입니다 — 실제 사고 여부·인과관계·소화 성공을 판정하지 않습니다",
    "동시 발생 마커(수동격발+화재모드 등)는 별개 사고 여러 건이 아닙니다",
    "이벤트는 초 해상도, 센서값은 분 해상도입니다 (경계 분 포함 정책: 버킷 시작이 "
    "윈도우 안인 분)",
]


def list_events(start: str, end: str, marts_dir="data_out",
                factory: str | None = None) -> dict:
    """선택 가능한 이벤트 목록: 화재·수동격발 에피소드 + error_code7 관측."""
    r = {"status": None, "period": {"start": start, "end": end},
         "timezone_assumption": TZ_ASSUMPTION, "events": [], "caveats":
         list(FIXED_CAVEATS)}
    try:
        ex = Executor(marts_dir)
    except QueryError as e:
        r.update(status="error", error={"code": e.code, "message": str(e)})
        return _san(r)
    try:
        r["mart_version"], r["mart_mode"] = ex.version, ex.mode
        out = ex.run(f"""
          SELECT factory_cd, device_cd, item_cd_norm, start_ts, obs_n,
                 end_observed, start_censored
          FROM fact_event_episode
          WHERE item_cd_norm IN ('fire','ESystemFire','eSystemManualA',
                                 'eSystemManualB')
            AND start_ts >= ? AND start_ts < ?
            AND (? IS NULL OR factory_cd = ?)
          ORDER BY start_ts""", [start, end, factory, factory])
        r["events"] = [dict(zip(out["columns"], row)) for row in out["rows"]]
        r["row_count"] = len(r["events"])
        r["truncated"] = out["truncated"]
        r["status"] = "ok"
        r["usage"] = ("event-analyze --device <EF장비> --at '<start_ts>' "
                      "[--rs-device <같은 현장 RS>] 로 전후 분석을 실행하세요")
        return _san(r)
    finally:
        ex.close()


def analyze_event(device: str, at: str, hours: float = 3.0,
                  rs_device: str | None = None, marts_dir="data_out",
                  out_dir="query_out/events", row_limit: int = 5000) -> dict:
    r = {"status": None, "kind": "event_window",
         "timezone_assumption": TZ_ASSUMPTION, "caveats": list(FIXED_CAVEATS),
         "chart_path": None,
         "query_id": "ev_" + datetime.now().strftime("%Y%m%dT%H%M%S")
                     + "_" + uuid.uuid4().hex[:6]}
    try:
        t0 = datetime.fromisoformat(at)
    except ValueError as e:
        r.update(status="error", error={"code": "invalid_param",
                                        "message": f"기준 시각 형식 오류: {e}"})
        return _san(r)
    if hours <= 0 or hours > 72:
        r.update(status="error", error={"code": "invalid_param",
                                        "message": "hours는 0~72 사이여야 합니다"})
        return _san(r)
    ex = None
    try:
        cat = Catalog.from_marts_dir(marts_dir)
        if device not in cat.devices:
            r.update(status="error", error={
                "code": "invalid_param", "message": f"알 수 없는 장비: {device}"})
            return _san(r)
        dev_factory = cat.device_factory[device]
        if cat.device_group(device) == "RS" and rs_device is None:
            # RS 이벤트: 센서 시계열을 볼 EF 장비를 사용자가 선택해야 한다
            candidates = sorted(d for d, f in cat.device_factory.items()
                                if f == dev_factory and d.startswith("EF_"))
            r.update(status="needs_clarification", clarification={
                "reason": (f"{device}는 RS(화재센서)라 온도·배터리 시계열이 없습니다. "
                           "함께 볼 EF 장비를 --device로 지정하고 이 RS를 "
                           "--rs-device로 넘기세요. 같은 현장이라도 설치 위치·인접 "
                           "관계는 확인되지 않았습니다 — 자동으로 고르지 않습니다."),
                "choices": candidates[:10] or ["(같은 현장 EF 없음)"]})
            return _san(r)
        if cat.device_group(device) != "EF":
            # ask/t2sql과 동일하게 미지원은 오류가 아닌 unsupported 상태 (최종 B #1)
            r.update(status="unsupported", error={
                "code": "unsupported",
                "message": f"{device}는 {cat.device_group(device)} 그룹 — 센서 "
                           "시계열 전후 분석은 EF 장비 기준으로만 지원합니다"})
            return _san(r)
        if rs_device is not None:
            if rs_device not in cat.devices \
                    or not rs_device.startswith("RS_"):
                r.update(status="error", error={
                    "code": "invalid_param",
                    "message": f"--rs-device가 RS 장비가 아닙니다: {rs_device}"})
                return _san(r)
            if cat.device_factory[rs_device] != dev_factory:
                r.update(status="needs_clarification", clarification={
                    "reason": (f"{rs_device}({cat.device_factory[rs_device]})와 "
                               f"{device}({dev_factory})는 현장이 다릅니다. "
                               "같은 현장 RS를 선택하세요."),
                    "choices": sorted(d for d, f in cat.device_factory.items()
                                      if f == dev_factory
                                      and d.startswith("RS_"))[:10]})
                return _san(r)
            r["caveats"].append(
                f"RS 마커({rs_device})는 사용자가 명시 선택한 장비입니다 — 같은 "
                "현장일 뿐 인접 센서·원인 장비로 단정하지 않습니다")

        win_s, win_e = t0 - timedelta(hours=hours), t0 + timedelta(hours=hours)
        ex = Executor(marts_dir, row_limit=row_limit)
        r["mart_version"], r["mart_mode"] = ex.version, ex.mode
        mn, mx = ex.data_available_range()
        avail_s = datetime.combine(mn, datetime.min.time())
        avail_e = datetime.combine(mx, datetime.min.time()) + timedelta(days=1)
        clip_s, clip_e = max(win_s, avail_s), min(win_e, avail_e)
        partial = clip_s > win_s or clip_e < win_e
        r["window"] = {"t0": str(t0), "requested": [str(win_s), str(win_e)],
                       "effective": [str(clip_s), str(clip_e)],
                       "partial": partial}
        if clip_s >= clip_e:
            r.update(status="no_data")
            r["caveats"].append("윈도우가 데이터 가용 범위와 겹치지 않습니다")
            return _san(r)
        if partial:
            r["caveats"].append("윈도우 일부가 데이터 경계를 벗어나 잘렸습니다 "
                                "(부분 윈도우)")

        # 센서 시계열 (분 버킷 — 윈도우 안에 시작하는 분)
        cols = ", ".join(f"temp{c}_avg, temp{c}_max, temp{c}_n" for c in CHANNELS)
        sm = ex.run(f"""
          SELECT minute AS bucket, {cols}, batt_mv_avg, batt_mv_n, batt_zero_n
          FROM fact_sensor_minute
          WHERE device_cd = ? AND minute >= ? AND minute < ?
          ORDER BY minute""", [device, clip_s, clip_e])
        series = [dict(zip(sm["columns"], row)) for row in sm["rows"]]
        chans = [c for c in CHANNELS
                 if any(row.get(f"temp{c}_n") for row in series)]
        r["channels"] = chans
        r["series_rows"] = len(series)
        r["series_truncated"] = sm["truncated"]
        if sm["truncated"]:   # 잘림을 조용히 넘기면 '무신호'로 오독된다 (3-D 지적)
            r["caveats"].append(
                f"센서 시계열이 행 제한({row_limit}행)으로 잘렸습니다 — "
                "표시된 버킷 범위 이후는 '무신호'가 아니라 '미조회'입니다. "
                "--hours를 줄여 다시 실행하세요")
        if series:
            r["included_buckets"] = [str(series[0]["bucket"]),
                                     str(series[-1]["bucket"])]
        if any(row.get("batt_zero_n") for row in series):
            r["caveats"].append(
                "창 안에 BatteryVoltage=0 관측이 있습니다 — 0의 의미(방전·미장착·"
                "전송값 특성)는 기업 확인 전까지 미확정입니다")

        # 마커: 기준 EF 장비의 플래그 관측 + (선택) RS 발보 + error7 + 단절 구간
        devs = [device] + ([rs_device] if rs_device else [])
        ph = ", ".join("?" for _ in devs)
        mk = ex.run(f"""
          SELECT device_cd, item_cd_norm, reg_dt, event_kind
          FROM fact_event_obs
          WHERE device_cd IN ({ph}) AND reg_dt >= ? AND reg_dt < ?
          ORDER BY reg_dt""", devs + [clip_s, clip_e])
        markers = [dict(zip(mk["columns"], row)) for row in mk["rows"]]
        r["markers_truncated"] = mk["truncated"]
        if mk["truncated"]:
            r["caveats"].append(
                f"이벤트 마커가 행 제한({row_limit}행)으로 잘렸습니다 — "
                "--hours를 줄여 다시 실행하세요")
        cn = ex.run(f"""
          SELECT device_cd, kind, greatest(last_seen_ts, ?) AS clip_start,
                 least(coalesce(next_seen_ts, ?), ?) AS clip_end,
                 last_seen_ts, next_seen_ts, is_open
          FROM fact_connectivity
          WHERE device_cd IN ({ph})
            AND ((kind = 'gap_inferred' AND next_seen_ts > ? AND last_seen_ts < ?)
              OR (kind = 'error_code7' AND last_seen_ts >= ? AND last_seen_ts < ?)
              OR (kind = 'trailing_open_candidate' AND last_seen_ts < ?))
          ORDER BY last_seen_ts""",
          [clip_s, clip_e, clip_e] + devs
          + [clip_s, clip_e, clip_s, clip_e, clip_e])
        conn_rows = [dict(zip(cn["columns"], row)) for row in cn["rows"]]
        outages = [c for c in conn_rows if c["kind"] == "gap_inferred"]
        err7 = [c for c in conn_rows if c["kind"] == "error_code7"]
        trailing = [c for c in conn_rows if c["kind"] == "trailing_open_candidate"]
        r["markers"] = markers
        r["outages"] = outages
        r["error7"] = err7
        if trailing:
            r["trailing_candidates"] = trailing
            r["caveats"].append("열린 trailing 후보 구간은 확정 단절과 구분되며 "
                                "차트에서 기본 제외됩니다")
        same_ts = {}
        for m in markers:
            same_ts.setdefault(str(m["reg_dt"]), []).append(m["item_cd_norm"])
        if any(len(v) > 1 for v in same_ts.values()):
            r["caveats"].append("같은 시각의 복수 마커는 한 상황의 여러 신호일 수 "
                                "있습니다 — 건수로 합산하지 않습니다")

        chart = _render_event_chart(device, rs_device, t0, clip_s, clip_e,
                                    series, chans, markers, outages, err7,
                                    Path(out_dir), r["query_id"],
                                    truncated=r["series_truncated"])
        r["chart_path"] = chart
        r["status"] = "ok"
        return _san(r)
    except QueryError as e:
        r.update(status="error", error={"code": e.code, "message": str(e)})
        return _san(r)
    finally:
        if ex is not None:
            ex.close()


def _render_event_chart(device, rs_device, t0, s, e, series, chans, markers,
                        outages, err7, out_dir: Path, qid: str,
                        truncated: bool = False) -> str | None:
    if not series and not markers:
        return None
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt
    from .charts import GRAY, LINEC, _gap_break, _style, _time_axis
    out_dir.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(12, 5.5))
    try:
        # t0 선을 먼저 그려 동시각 마커가 가려지지 않게 한다 (3-D 지적)
        ax.axvline(t0, color="black", linewidth=1.2, label="기준 시각",
                   zorder=1)
        xs = [row["bucket"] for row in series]
        for c in chans[:8]:
            gx, gy = _gap_break(xs, [row.get(f"temp{c}_avg") for row in series], 60)
            ax.plot(gx, gy, label=f"{c} 채널 온도", linewidth=1.6)
        style = {"ESystemFire": ("red", "-", "화재모드 신호"),
                 "eSystemManualA": ("darkorange", "--", "수동격발 신호"),
                 "eSystemManualB": ("darkorange", "--", "수동격발 신호"),
                 "fire": ("crimson", ":", "화재센서(RS) 발보")}
        seen_lbl = set()
        by_item: dict[str, list] = {}
        for m in markers:
            by_item.setdefault(m["item_cd_norm"], []).append(m["reg_dt"])
        for item, times in by_item.items():
            color, ls, lbl = style.get(item, ("gray", ":", item))
            if len(times) > 20:
                # 다수 반복 관측은 개별 수직선 대신 구간 음영 + 건수 라벨
                # (시계열을 가리지 않음; 관측 수 ≠ 발생 횟수 고지는 caveat에 있음)
                lbl2 = f"{lbl} {len(times)}건 관측 구간"
                ax.axvspan(min(times), max(times), color=color, alpha=0.12,
                           label=lbl2)
                seen_lbl.add(lbl2)
            else:
                for ts in times:
                    label = lbl if lbl not in seen_lbl else None
                    seen_lbl.add(lbl)
                    ax.axvline(ts, color=color, linestyle=ls, alpha=0.8,
                               label=label)
        for o in outages:
            lbl = "통신 끊김 구간 (추정)"
            ax.axvspan(o["clip_start"], o["clip_end"], color="steelblue",
                       alpha=0.15, label=lbl if lbl not in seen_lbl else None)
            seen_lbl.add(lbl)
        for o in err7:
            lbl = "장비가 보고한 통신 오류"
            ax.plot(o["last_seen_ts"], ax.get_ylim()[0], marker="x", color="red",
                    markersize=9, linestyle="none",
                    label=lbl if lbl not in seen_lbl else None)
            seen_lbl.add(lbl)
        ax.set_xlim(mdates.date2num(s), mdates.date2num(e))
        scope = device + (f"  (화재센서 {rs_device} 발보 함께 표시)"
                          if rs_device else "")
        suffix = "  ⚠ 행 제한 잘림 — 후반부는 미조회" if truncated else ""
        fig.suptitle("이벤트 전후 분석", x=0.035, y=0.975, ha="left",
                     fontsize=13.5, fontweight="bold")
        ax.set_title(f"{scope} · 기준 시각 {t0} · 표시 구간 "
                     f"{s:%m-%d %H:%M} ~ {e:%m-%d %H:%M}{suffix}",
                     loc="left", fontsize=9.5, color=GRAY, pad=10)
        ax.set_ylabel("온도 (℃)")
        _style(ax)
        _time_axis(ax, (e - s).total_seconds())
        ax.legend(loc="best", fontsize=8.5, frameon=False)
        ax.grid(alpha=0.3, color=LINEC)
        fig.autofmt_xdate(rotation=0, ha="center")
        fig.text(0.035, 0.015, "ⓘ 선이 끊긴 구간은 데이터 미수신 · 사고 여부를 "
                               "판정하지 않음 · 시간은 한국시간 가정(기업 확인 전)",
                 fontsize=8, color=GRAY)
        fig.tight_layout(rect=(0, 0.05, 1, 0.92))
        path = out_dir / f"{qid}.png"
        fig.savefig(path, dpi=160)   # 확대(줌) 열람 대비 고해상도
        return str(path)
    finally:
        plt.close(fig)
