"""질의 보고서 — 채팅 질문(기간·데이터·장소 확정)의 결과를 그대로 문서화한다.

흐름: 질문 재실행(결정적 SQL) → 결과 형태 판별(classify) → 선택한 차트 종류 렌더
      → 핵심 수치(facts) → 직전 같은 길이 기간 비교 → 서술(LLM 1회, 선택) → HTML/JSON

토큰 원칙 (최적화 전제):
- 차트 종류 선택·렌더는 규칙표+matplotlib — LLM 0 토큰. 차트를 몇 개 골라도 같다.
- LLM에는 원본 행을 보내지 않는다. 요약 수치(facts, 보통 5~10개)만 보낸다.
- 서술은 facts에만 의존하고 차트 선택과 무관하다 (같은 결과로 차트만 바꿔도 서술 재사용 가능).
- 비교 기간 재조회도 결정적 SQL — LLM 호출 없음.
양식은 주간 보고서와 같은 REPORT_CSS를 쓴다.
"""
from __future__ import annotations

import html as html_mod
import json
import os
import statistics
import tempfile
import uuid
import base64
from datetime import datetime, time as dtime, timedelta
from pathlib import Path

from .catalog import Catalog
from .executor import QueryError
from .llm import BaseProvider, usage_summary
from .report import REPORT_CSS, _NARRATIVE_RULES, _fact, _llm_sentences
from .report_charts import CHART_LABELS, fmt_value, render as render_chart
from .service import ask, _san

CHART_KINDS = tuple(CHART_LABELS)
LEVEL_UNITS = {"℃", "mV"}
TIME_COLS = ("date", "bucket")
LABEL_COLS = ("signal_type", "device_cd", "factory_cd", "signal", "channel")
INTERVAL_PAIRS = (("clip_start", "clip_end"), ("start_ts", "end_ts"),
                  ("last_seen_ts", "next_seen_ts"))
EVENT_TIME_COLS = ("obs_ts", "reg_dt", "start_ts")
TABLE_MAX_ROWS = 50
HIDDEN_COLS = {"start_censored_n", "split_by_gap_n", "mixed_second_n", "open_end_n",
               "device_group", "coverage_seconds", "batt_mv_n", "neterr_minutes",
               "end_observed", "outage_n", "ord", "factory_label"}
SECOND_COLS = {"gap_seconds", "overlap_seconds", "outage_seconds_in_period",
               "outage_seconds_est", "coverage_seconds"}
COL_LABELS = {   # 프런트 format.ts COLMAP과 같은 한국어 열 이름
    "incident_id": "사건 ID", "source": "확인 근거", "test_n": "테스트 건수",
    "factory_cd": "위치", "device_cd": "장비", "signal": "신호",
    "episode_start_n": "확인된 화재 건수", "obs_n": "기록 수", "date": "날짜", "bucket": "시각",
    "max_c": "최고 온도(℃)", "temp_min_c": "최저 온도(℃)", "temp_avg_c": "평균 온도(℃)",
    "temp_max_c": "최고 온도(℃)", "channel": "채널", "at_minute": "기록 분",
    "min_avg_c": "최저 평균(℃)", "temp_wavg_c": "평균 온도(℃)", "over_minutes": "해당 분 수",
    "outage_seconds_in_period": "끊김 누적", "outage_seconds_est": "끊김",
    "outage_day_n": "끊김 구간 수", "last_seen_ts": "마지막 수신", "next_seen_ts": "다음 수신",
    "gap_seconds": "공백", "clip_start": "구간 시작(기간 내)", "clip_end": "구간 끝(기간 내)",
    "overlap_seconds": "기간 내 끊김", "days_with_rx": "수신일수", "rx_total": "수신 레코드",
    "first_rx": "첫 수신", "last_rx": "마지막 수신", "batt_mv_avg": "전압 평균(mV)",
    "batt_mv_max": "전압 최대(mV)", "batt_mv_min_avg": "최저 전압(mV)",
    "batt_zero_n": "전압 0 관측", "neterr_obs_n": "네트워크 이상 신호",
    "signal_type": "신호 유형", "count_n": "건수", "start_ts": "시작", "end_ts": "종료",
    "reg_dt": "기록 시각", "last_minute": "마지막 수신 분", "device_n": "장비 수",
    "error7_n": "통신장애 건수", "obs_ts": "기록 시각", "interval_n": "구간 수",
    "manual_item": "수동격발 신호", "with_fire_mode_same_ts": "동시 화재모드",
    "first_seen": "첫 발생", "last_seen": "마지막 발생",
}


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _col_label(c: str) -> str:
    if c in COL_LABELS:
        return COL_LABELS[c]
    if c.startswith("temp") and "_" in c:          # tempA1_avg → A1 평균(℃)
        ch, kind = c[4:].split("_", 1)
        return f"{ch} " + {"avg": "평균(℃)", "max": "최고(℃)", "n": "관측 수"}.get(kind, kind)
    return c.replace("_", " ")


# ---------------- 결과 형태 판별 → 차트 선택지 ----------------

def classify(r: dict, names: dict | None = None) -> dict:
    """질의 결과 → spec(형태·축·단위·차트 선택지). 템플릿·LLM 폴백 결과 공용 규칙."""
    rows = r.get("rows") or []
    metric = r.get("metric") or {}
    # 단위 정규화: '℃/일'·'초/일'·'건/일' → 기준 단위. 표시용으로는 짧은 단위만 붙인다
    # ('수신 시각 수'·'분 버킷' 같은 설명형 단위는 숫자 뒤에 붙이지 않음)
    unit = (metric.get("unit") or "").split("/")[0].strip()
    unit = unit if len(unit) <= 2 else ""
    nature = "level" if unit in LEVEL_UNITS else ("duration" if unit == "초" else "count")
    spec = {"shape": "empty", "unit": unit, "nature": nature, "names": names or {},
            "options": [], "y": None}
    if not rows:
        return spec
    cols = list(rows[0].keys())
    sample = rows[:50]
    num_cols = [c for c in cols if any(_is_num(x.get(c)) for x in sample)
                and c not in HIDDEN_COLS]
    y = metric.get("name") if metric.get("name") in num_cols else None
    if y is None:
        y = next((c for c in num_cols if not c.endswith("_n") or len(num_cols) == 1),
                 num_cols[0] if num_cols else None)
    spec["y"] = y
    spec["y_label"] = _col_label(y) if y else ""
    spec["label_col"] = next((c for c in LABEL_COLS if c in cols
                              and len({x.get(c) for x in rows}) > 1),
                             next((c for c in LABEL_COLS if c in cols), None))
    if spec["label_col"] == "signal" and "device_cd" in cols:
        spec["label_col"] = "device_cd"
    lc = spec["label_col"]
    if lc and "channel" in cols and len({x.get(lc) for x in rows}) < len(rows):
        spec["detail_col"] = "channel"   # 장비×채널 행 — 라벨에 채널 병기

    pair = next((p for p in INTERVAL_PAIRS if p[0] in cols and p[1] in cols), None)
    tcol = next((c for c in TIME_COLS if c in cols), None)
    if pair:
        spec.update(shape="interval", start_col=pair[0], end_col=pair[1],
                    label_col="device_cd" if "device_cd" in cols else spec["label_col"])
    elif tcol and y:
        avg_series = [c for c in cols if c.startswith("temp") and c.endswith("_avg")]
        spec["x"] = tcol
        spec["granularity"] = ("hour" if tcol == "bucket" and len(rows) <= 48
                               else "minute" if tcol == "bucket" else "day")
        if len(avg_series) > 1 or len(rows) > 200:
            spec["shape"] = "multi"
            spec["series"] = [(c, _col_label(c)) for c in (avg_series or [y])]
            spec["unit"] = unit or ("℃" if avg_series else "")
            spec["nature"] = "level"
        else:
            spec["shape"] = "time"
    elif not num_cols:
        ecol = next((c for c in EVENT_TIME_COLS if c in cols), None)
        if ecol:
            spec.update(shape="events", time_col=ecol,
                        label_col="device_cd" if "device_cd" in cols else spec["label_col"])
        else:
            spec["shape"] = "nonum"
    elif len(rows) == 1:
        spec["shape"] = "single"
    elif ("signal" in cols and spec["label_col"] in ("factory_cd", "device_cd")
          and len({x.get("signal") for x in rows}) > 1):
        spec.update(shape="grouped", group_col="signal")
    else:
        spec["shape"] = "snapshot" if len(rows) > 30 else "rank"
        spec["ascending"] = bool(r.get("template_id") in ("battery_low_top", "temp_min",
                                                          "silent_devices"))

    level = spec["nature"] == "level"
    dense = len(rows) > 62   # 막대 62개 초과는 읽을 수 없음 → 선만
    spec["options"] = {
        "time": ["line"] if dense else (["line", "bar"] if level else ["bar", "line"]),
        "multi": ["line"],
        "rank": ["hbar", "bar"],
        "snapshot": ["hist", "hbar"],
        "grouped": ["grouped", "hbar"],
        "interval": ["timeline", "hbar"],
        "events": ["bar", "timeline"] if len(rows) > 300 else ["timeline", "bar"],
    }.get(spec["shape"], [])
    return spec


# 종합 현황 보고서 = 기간 보고서. 데이터마다 어울리는 그래프가 정해져 있어
# 사용자는 '형태'가 아니라 '넣을 데이터'를 고른다 (형태는 고정, 라벨에 표기)
OVERVIEW_SECTIONS = [("fire", "확인된 화재 · 막대"), ("outage", "단절 시간 · 막대"),
                     ("temp", "최고 온도 · 선")]


def chart_options(r: dict) -> dict:
    """프런트 선택지용 — [{key,label}], 기본값(첫 항목), 형태 안내."""
    if r.get("template_id") == "overview":
        fire_known = (r.get("facts") or {}).get("fire_episode_total", {}).get("value") is not None
        sections = [(k, label) for k, label in OVERVIEW_SECTIONS if k != "fire" or fire_known]
        return {"shape": "overview",
                "options": [{"key": k, "label": lb} for k, lb in sections],
                "default": [k for k, _ in sections],
                "note": "데이터마다 어울리는 형태로 그립니다. 넣을 데이터를 골라 주세요. "
                        "배터리·수신·통신장애는 표로 정리됩니다."}
    spec = classify(r)
    opts = [{"key": k, "label": CHART_LABELS[k]} for k in spec["options"]]
    note = {"nonum": "이 결과는 숫자 없는 목록이라 표로만 정리됩니다.",
            "single": "결과가 수치 1개라 차트 없이 수치로 강조합니다.",
            "empty": "결과가 없어 표·차트 없이 조회 조건만 정리됩니다."}.get(spec["shape"])
    return {"shape": spec["shape"], "options": opts,
            "default": spec["options"][:1], "note": note}


# ---------------- 핵심 수치(facts) — LLM에 보내는 유일한 입력 ----------------

def _facts(r: dict, spec: dict, scope_d: dict, period_d: dict, version) -> dict:
    rows, unit, y = r.get("rows") or [], spec["unit"], spec.get("y")
    names = spec["names"]
    metric = r.get("metric") or {}
    F = {}

    def add(fid, name, value, display, definition=""):
        F[fid] = _fact(fid, name, unit, definition or name, value, display,
                       scope_d, period_d, {"query_ref": r.get("template_id") or "t2sql",
                                           "params": {}}, version)

    def lab(row):
        c = spec.get("label_col")
        v = row.get(c) if c else None
        text = str(names.get(v, v)) if v is not None else "-"
        det = spec.get("detail_col")
        return f"{text} {row[det]}" if det and row.get(det) is not None else text

    add("result_rows", "결과 행 수", r.get("row_count", len(rows)),
        f"{r.get('row_count', len(rows)):,}건", "조회 결과 표의 행 수")
    vals = [x.get(y) for x in rows if y and _is_num(x.get(y))]
    shape = spec["shape"]
    if shape in ("time", "multi") and rows:
        xcol = spec["x"]
        if shape == "multi":
            for col, label in (spec.get("series") or [])[:4]:
                pts = [(x[xcol], x[col]) for x in rows if _is_num(x.get(col))]
                if pts:
                    at, mx = max(pts, key=lambda p: p[1])
                    add(f"max_{col}", f"{label} 최고", mx, f"{fmt_value(mx, unit)} ({str(at)[:16]})")
        elif vals:
            pts = [(x[xcol], x[y]) for x in rows if _is_num(x.get(y))]
            at, mx = max(pts, key=lambda p: p[1])
            add("max", f"{spec['y_label']} 최댓값", mx, f"{fmt_value(mx, unit)} ({str(at)[:16]})")
            if spec["nature"] == "level":
                at2, mn = min(pts, key=lambda p: p[1])
                add("min", f"{spec['y_label']} 최솟값", mn, f"{fmt_value(mn, unit)} ({str(at2)[:16]})")
                avg = round(statistics.mean(vals), 1)
                add("avg", f"{spec['y_label']} 구간 평균", avg, fmt_value(avg, unit),
                    "버킷 값의 단순 평균 (관측 수 가중 아님)")
            else:
                add("total", f"{spec['y_label']} 합계", sum(vals), fmt_value(sum(vals), unit))
                nz = sum(1 for v in vals if v)
                add("active_buckets", "발생 구간 수", nz, f"{nz}/{len(vals)}개 구간")
    elif shape in ("rank", "snapshot", "single", "grouped") and vals:
        best = (min if spec.get("ascending") else max)(
            (x for x in rows if _is_num(x.get(y))), key=lambda x: x[y])
        add("top1", f"{spec['y_label']} {'최저' if spec.get('ascending') else '최고'} 항목",
            best[y], f"{lab(best)} {fmt_value(best[y], unit)}")
        if spec["nature"] != "level":
            add("total", f"{spec['y_label']} 합계", sum(vals), fmt_value(sum(vals), unit))
        if shape == "snapshot":
            med = statistics.median(vals)
            add("median", f"{spec['y_label']} 중앙값", med, fmt_value(med, unit))
            add("range", f"{spec['y_label']} 범위", max(vals) - min(vals),
                f"{fmt_value(min(vals), unit)} ~ {fmt_value(max(vals), unit)}")
    elif shape == "interval" and rows:
        s, e = spec["start_col"], spec["end_col"]
        durs = [((datetime.fromisoformat(str(x[e])) - datetime.fromisoformat(str(x[s])))
                 .total_seconds(), x) for x in rows if x.get(s) and x.get(e)]
        devs = {x.get("device_cd") for x in rows}
        tot = sum(d for d, _ in durs)
        add("interval_n", "구간 수", len(durs), f"{len(durs):,}개")
        add("devices", "해당 장비 수", len(devs), f"{len(devs):,}대")
        F["total_dur"] = _fact("total_dur", "구간 길이 합계", "초", "기간 내 구간 길이 합",
                               tot, fmt_value(tot, "초"), scope_d, period_d,
                               {"query_ref": r.get("template_id"), "params": {}}, version)
        if durs:
            d, x = max(durs, key=lambda p: p[0])
            F["longest"] = _fact("longest", "가장 긴 구간", "초", "단일 구간 최대 길이", d,
                                 f"{lab(x)} {fmt_value(d, '초')}", scope_d, period_d,
                                 {"query_ref": r.get("template_id"), "params": {}}, version)
    elif shape == "events" and rows:
        tcol = spec["time_col"]
        ts = sorted(str(x[tcol]) for x in rows if x.get(tcol))
        devs = {x.get("device_cd") for x in rows}
        add("devices", "해당 장비 수", len(devs), f"{len(devs):,}대")
        if ts:
            add("first", "첫 기록", ts[0], ts[0][:16])
            add("last", "마지막 기록", ts[-1], ts[-1][:16])
            day = max({t[:10] for t in ts}, key=lambda d: sum(1 for t in ts if t[:10] == d))
            n = sum(1 for t in ts if t[:10] == day)
            add("busiest_day", "가장 많았던 날", n, f"{day} {n:,}건")
    elif shape == "nonum" and rows:
        c = spec.get("label_col")
        items = [str(names.get(x.get(c), x.get(c))) for x in rows][:10] if c else []
        add("items", "목록", len(rows), ", ".join(items) + (" 외" if len(rows) > 10 else ""))
    return F


# 질의 보고서 전용 서술 — 사실을 1:1로 나열하지 말고 3~5문장으로 묶는다
QUERY_NARRATIVE_MAX = 5
NARRATIVE_SYSTEM_QUERY = (
    "너는 사용자가 조회한 IoT 소화 장비 데이터 결과를 짧은 보고서 요약으로 쓴다. "
    "아래 facts만 근거로 3~5개의 완결된 한국어 문장을 만든다. 첫 문장은 결과 전체를 "
    "요약하고(summary), 이어서 눈에 띄는 값을 짚고(highlight), 품질 관련 flags가 있을 "
    "때만 마지막에 한 문장(quality_note)으로 알린다. facts를 하나씩 나열하지 말고 관련된 "
    "값은 한 문장에 묶어라. " + _NARRATIVE_RULES)


def _det_sentences(F: dict) -> list[str]:
    """LLM 미사용·실패 시 결정적 요약 — 핵심 수치를 그대로 문장으로."""
    return [f"{f['metric']['name']}: {f['display']}." for f in list(F.values())[:6]]


def _headline(F: dict) -> list[str]:
    return [k for k in ("result_rows", "total", "max", "top1", "interval_n", "total_dur",
                        "devices", "avg") if k in F]


def _compare(cur_F: dict, prev_F: dict) -> list[dict]:
    out = []
    for k in _headline(cur_F):
        if k not in prev_F:
            continue
        c, p = cur_F[k]["value"], prev_F[k]["value"]
        item = {"metric": cur_F[k]["metric"]["name"], "unit": cur_F[k]["metric"]["unit"],
                "current": cur_F[k]["display"], "previous": prev_F[k]["display"],
                "abs_diff": None, "pct_change": None, "notes": []}
        if _is_num(c) and _is_num(p):
            item["abs_diff"] = round(c - p, 1)
            if p:
                item["pct_change"] = round((c - p) / p * 100, 1)
            else:
                item["notes"].append("직전 기간 0 — 증감률 생략")
        if k == "top1":
            item["notes"].append("항목(장비)이 다를 수 있음")
        out.append(item)
    return out


# ---------------- 본체 ----------------

def _overview_report(r: dict, now: datetime, *, marts_dir, out_dir, charts,
                     llm_narrative, provider, question) -> dict:
    """종합 현황 → 기간 보고서 (같은 facts 계산, 데이터별 고정 그래프)."""
    from .report import period_report
    res = r.get("resolved") or {}
    rp = r["requested_period"]
    s = datetime.fromisoformat(rp["start"])
    e = datetime.fromisoformat(rp["end"]) - timedelta(microseconds=1)
    allowed = [k for k, _ in OVERVIEW_SECTIONS]
    bad = [c for c in (charts or []) if c not in allowed]
    if bad:
        return {"status": "error", "question": question, "error": {
            "code": "invalid_param",
            "message": f"종합 현황 보고서에 넣을 수 없는 항목: {', '.join(bad)} "
                       f"(가능: {', '.join(allowed)})"}}
    rep = period_report(now, start=s.date(), end=e.date(), marts_dir=marts_dir,
                        factory=res.get("factory_cd") or res.get("device_factory_cd"),
                        device=res.get("device_cd"), out_dir=out_dir, charts=charts,
                        llm_narrative=llm_narrative, provider=provider)
    rep.update(question=question, shape="overview", charts_requested=charts)
    if s.time() != dtime.min or (e + timedelta(microseconds=1)).time() != dtime.min:
        rep.setdefault("caveats", []).append(
            "종합 현황 보고서는 날짜 단위로 집계합니다 (시각 범위는 해당 날짜 전체로 확장)")
    return rep


def query_report(question: str, now: datetime, *, marts_dir="data_out",
                 out_dir="query_out/reports", charts: list[str] | None = None,
                 compare: bool = True, llm_narrative: bool = False,
                 provider: BaseProvider | None = None) -> dict:
    """charts: classify()가 허용한 종류의 부분집합 (None = 기본 1종, [] = 차트 없음)."""
    report_id = f"qr_{datetime.now().strftime('%Y%m%dT%H%M%S')}_{uuid.uuid4().hex[:6]}"
    meta = {"status": None, "report_id": report_id, "kind": "query",
            "question": question, "now_used": now.isoformat(sep=" "),
            "caveats": [], "paths": {}, "narrative_source": "deterministic",
            "llm_usage": None}
    try:
        cat = Catalog.from_marts_dir(marts_dir)
        r = ask(question, now, marts_dir=marts_dir, make_chart=False, catalog=cat)
        if r.get("status") == "ok" and r.get("template_id") == "overview":
            return _overview_report(r, now, marts_dir=marts_dir, out_dir=out_dir,
                                    charts=charts, llm_narrative=llm_narrative,
                                    provider=provider, question=question)
        if r.get("status") != "ok":
            raise QueryError(r.get("status") or "error",
                             "문서화할 수 있는 조회 결과가 아닙니다 "
                             f"(status={r.get('status')}) — 먼저 조회가 되는 질문으로 해 주세요")
        names = {**{d: f"{n} ({d})" for d, n in cat.device_names.items()},
                 **{f: cat.factory_label(f) for f in cat.factories}}
        spec = classify(r, names)
        allowed = spec["options"]
        if charts is None:
            charts = allowed[:1]
        bad = [c for c in charts if c not in allowed]
        if bad:
            raise QueryError("invalid_param",
                             f"이 결과에 쓸 수 없는 차트: {', '.join(bad)} "
                             f"(가능: {', '.join(allowed) or '없음'})")
        charts = [c for c in allowed if c in charts]

        res = r.get("resolved") or {}
        fac = res.get("factory_cd") or res.get("device_factory_cd")
        dev = res.get("device_cd")
        scope_label = (names.get(dev, dev) if dev else
                       cat.factory_label(fac) if fac else "전체 현장")
        rp = r["requested_period"]
        start, end = datetime.fromisoformat(rp["start"]), datetime.fromisoformat(rp["end"])
        period_d = {"start": rp["start"], "end": rp["end"]}
        scope_d = {"factory_cd": fac, "device_cd": dev, "channel": None}
        title = r.get("intent") or (r.get("metric") or {}).get("name") or "조회"
        meta.update(labels={"title": f"{title} 보고서", "unit": "기간", "cur": "이번 기간",
                            "prev": "직전 기간"},
                    scope={"factory_cd": fac, "device_cd": dev, "label": scope_label},
                    period={"start": rp["start"], "end": rp["end"], "end_exclusive": True},
                    template_id=r.get("template_id"), shape=spec["shape"],
                    charts_requested=charts, mart_version=r.get("mart_version"))
        F = _facts(r, spec, scope_d, period_d, r.get("mart_version"))

        comparisons = []
        if compare:
            span = end - start
            ps, pe = start - span, start
            avail = r.get("data_available_range") or {}
            a_start = avail.get("start")
            if a_start and pe <= datetime.fromisoformat(str(a_start)[:19].replace("T", " ")):
                meta["caveats"].append("직전 같은 길이 기간이 데이터 범위 밖 — 비교 생략")
            else:
                pr = ask(question, now, marts_dir=marts_dir, make_chart=False, catalog=cat,
                         period_override=(ps, pe))
                if pr.get("status") == "ok":
                    pspec = classify(pr, names)
                    comparisons = _compare(F, _facts(pr, pspec, scope_d, period_d, None))
                    meta["compare_period"] = {"start": str(ps), "end": str(pe)}

        usage_before = len(provider.usage_log) if provider is not None else 0
        if llm_narrative and provider is not None:
            sentences, src = _llm_sentences(provider, F, fallback=_det_sentences,
                                            system=NARRATIVE_SYSTEM_QUERY,
                                            max_sentences=QUERY_NARRATIVE_MAX,
                                            cache_dir=out_dir)
            meta["llm_usage"] = {"calls": provider.usage_log[usage_before:],
                                 "summary": usage_summary(provider.usage_log[usage_before:])}
        else:
            sentences, src = _det_sentences(F), "deterministic"
        meta["narrative_source"] = src
        caveats = list(dict.fromkeys(list(r.get("caveats") or []) + meta["caveats"]))

        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        payload = {**meta, "facts": F, "comparisons": comparisons, "narrative": sentences,
                   "caveats": caveats, "metric": r.get("metric"),
                   "rows": (r.get("rows") or [])[:TABLE_MAX_ROWS],
                   "row_count": r.get("row_count"), "status": "ok"}
        with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
            tmpd = Path(tmp)
            chart_paths = {}
            base = {**spec, "subtitle": f"{scope_label} · {_period_text(rp)}",
                    "caption": "시간은 한국시간 가정(기업 확인 전)"}
            for k in charts:
                path = tmpd / f"{report_id}_{k}.png"
                render_chart(k, {**base, "title": f"{title} ({CHART_LABELS[k]})"},
                             r.get("rows") or [], path)
                chart_paths[k] = path
            html = _render_html(payload, spec, chart_paths, names)
            (tmpd / f"{report_id}.json").write_text(
                json.dumps(_san(payload), ensure_ascii=False, indent=2, default=str),
                encoding="utf-8")
            (tmpd / f"{report_id}.html").write_text(html, encoding="utf-8")
            for f in list(tmpd.iterdir()):
                os.replace(f, out_dir / f.name)
        meta.update(status="ok", facts=F, comparisons=comparisons, narrative=sentences,
                    caveats=caveats,
                    paths={"json": str(out_dir / f"{report_id}.json"),
                           "html": str(out_dir / f"{report_id}.html"),
                           "charts": {k: str(out_dir / p.name) for k, p in chart_paths.items()}})
        return _san(meta)
    except QueryError as e:
        meta.update(status="error", error={"code": e.code, "message": str(e)})
        return _san(meta)
    except Exception as e:
        meta.update(status="error", error={"code": "error",
                                           "message": f"{type(e).__name__}: {e}"})
        return _san(meta)


def _period_text(rp: dict) -> str:
    s = rp["start"][:10]
    e = (datetime.fromisoformat(rp["end"]) - timedelta(microseconds=1))
    e_txt = e.strftime("%Y-%m-%d") if rp["end"][11:19] in ("", "00:00:00") \
        else e.strftime("%Y-%m-%d %H:%M")
    return s if s == e_txt else f"{s} ~ {e_txt}"


def _cell(c: str, v, names: dict) -> str:
    if v is None:
        return "-"
    if c in ("device_cd", "factory_cd"):
        return str(names.get(v, v))
    if c in SECOND_COLS and _is_num(v):
        return fmt_value(v, "초")
    if isinstance(v, bool):
        return "예" if v else "아니오"
    if _is_num(v):
        return f"{v:,.1f}" if isinstance(v, float) and not v.is_integer() else f"{int(v):,}"
    s = str(v)
    return s[:16] if len(s) >= 16 and s[4] == "-" else s


def _render_html(p: dict, spec: dict, charts: dict, names: dict) -> str:
    e = html_mod.escape
    m = p.get("metric") or {}
    sec = iter(range(1, 20))
    rows = p.get("rows") or []
    cols = [c for c in (rows[0].keys() if rows else []) if c not in HIDDEN_COLS]
    num = {c for c in cols if any(_is_num(x.get(c)) for x in rows[:20])}
    table = ""
    if rows:
        head = "".join(f'<th{" class=num" if c in num else ""}>{e(_col_label(c))}</th>'
                       for c in cols)
        body = "".join("<tr>" + "".join(
            f'<td{" class=num" if c in num else ""}>{e(_cell(c, x.get(c), names))}</td>'
            for c in cols) + "</tr>" for x in rows)
        more = (f"<p>전체 {p['row_count']:,}행 중 {len(rows)}행만 표시합니다.</p>"
                if (p.get("row_count") or 0) > len(rows) else "")
        table = (f'<section><h2>{next(sec) + 3}. 결과 표</h2><div class="twrap"><table>'
                 f"<tr>{head}</tr>{body}</table></div>{more}</section>")
    narrative = "".join(f"<li>{e(s)}</li>" for s in p["narrative"])
    facts = "".join(f"<tr><td>{e(f['metric']['name'])}</td><td class=num>{e(str(f['display']))}"
                    f"</td><td>{e(f['metric']['definition'])}</td></tr>"
                    for f in p["facts"].values())
    no = 4 + (1 if rows else 0)
    imgs = "".join(
        f'<figure><img alt="{e(CHART_LABELS[k])}" src="data:image/png;base64,'
        f'{base64.b64encode(Path(path).read_bytes()).decode()}"></figure>'
        for k, path in charts.items())
    chart_sec = ""
    if imgs:
        chart_sec = f"<section><h2>{no}. 차트</h2>{imgs}</section>"
        no += 1
    comp = ""
    if p["comparisons"]:
        cp = p.get("compare_period") or {}
        crow = "".join(
            f"<tr><td>{e(c['metric'])}</td><td class=num>{e(str(c['current']))}</td>"
            f"<td class=num>{e(str(c['previous']))}</td><td class=num>"
            f"{e(str(c['pct_change']) + '%' if c['pct_change'] is not None else '-')}</td>"
            f"<td>{e('; '.join(c['notes']) or '-')}</td></tr>" for c in p["comparisons"])
        comp = (f"<section><h2>{no}. 직전 기간 비교</h2><p>직전 기간 "
                f"{e(str(cp.get('start', ''))[:10])} ~ "
                f"{e(str((datetime.fromisoformat(cp['end']) - timedelta(seconds=1)).date()) if cp.get('end') else '')}"
                f"</p><div class=twrap><table class=compare><tr><th>지표</th><th>이번 기간</th>"
                f"<th>직전 기간</th><th>증감률</th><th>비고</th></tr>{crow}</table></div></section>")
        no += 1
    caveats = "".join(f"<li>{e(c)}</li>" for c in p["caveats"])
    scope = p["scope"]["label"]
    title = p["labels"]["title"]
    rp = p["period"]
    return f"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)} {e(p['report_id'])}</title>
<style>
{REPORT_CSS}</style></head><body>
<header class="doc">
  <p class="eyebrow">자동소화장치 IoT 안전 모니터링 · 질의 보고서</p>
  <h1>{e(scope)} {e(title)}</h1>
  <dl class="meta-grid">
    <dt>보고 기간</dt><dd>{e(_period_text(rp))}</dd>
    <dt>원 질문</dt><dd>{e(p['question'])}</dd>
    <dt>작성 기준 시각</dt><dd>{e(p['now_used'])} (Asia/Seoul 가정)</dd>
    <dt>데이터 버전</dt><dd>{e(str(p.get('mart_version')))}</dd>
  </dl>
</header>
<section><h2>1. 요약</h2><ul class="narrative">{narrative}</ul></section>
<section><h2>2. 조회 조건</h2><div class="twrap"><table>
  <tr><th>항목</th><th>내용</th></tr>
  <tr><td>기간</td><td>{e(_period_text(rp))}</td></tr>
  <tr><td>장소</td><td>{e(scope)}</td></tr>
  <tr><td>데이터</td><td>{e(_col_label(str(m.get('name', ''))))} [{e(str(m.get('unit', '')))}] · {e(str(m.get('definition', '')))}</td></tr>
  <tr><td>결과</td><td>{e(f"{(p.get('row_count') or 0):,}행")}</td></tr>
</table></div></section>
<section><h2>3. 핵심 수치</h2><div class="twrap"><table>
  <tr><th>지표</th><th class="num">값</th><th>설명</th></tr>{facts}</table></div></section>
{table}
{chart_sec}
{comp}
<section><h2>{no}. 데이터 품질 및 참고 사항</h2><ul class="plain">{caveats}
  <li>기업 확인 대기 항목: BatteryVoltage=0의 의미, 시간대(한국표준시 가정), 단절 판정 기준</li>
</ul></section>
<footer class="doc">본 보고서는 등록된 센서의 실측 신호를 집계한 자료이며, 화재 등
실제 사고 발생 여부를 확정하지 않습니다 · 보고서 ID {e(p['report_id'])}</footer>
</body></html>"""
