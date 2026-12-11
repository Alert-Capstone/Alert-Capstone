"""질의 오케스트레이션: 해석 → 검증 → 템플릿 실행 → 구조화 결과 (+차트).


"""
from __future__ import annotations

import math
import uuid
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

from .catalog import Catalog
from .executor import ALLOWED_MARTS, Executor, QueryError
from .intent import Parse, parse_question
from .templates import DEFAULT_TOP_N, TEMPLATES
from .fire_incidents import INCIDENT_TEMPLATES, FIRE_LABEL, TEST_LABEL, UNVERIFIED

TZ_ASSUMPTION = "Asia/Seoul (unconfirmed — REG_DT는 naive, 변환하지 않음)"

# '~없었던 곳만' 템플릿 — SQL은 현장별 집계만 하고, 등록 현장 전체와의
# 차집합(0건인 현장)은 아래에서 Python으로 구한다. 값은 캐비엇 문구용 명칭.
_ZERO_SITE_LABELS = {
    "fire_zero_sites": "확인된 화재 사건",
    "warning_zero_sites": "경고알람 관측",
    "manual_zero_sites": "수동격발 관측",
    "error7_zero_sites": "통신장애(error_code=7) 관측",
    "neterr_zero_sites": "네트워크 이상 신호",
    "outage_zero_sites": "추정 단절 구간",
}


def _san(v):
    """JSON 안전화: NaN/Inf → None, datetime/date → ISO 문자열."""
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    if isinstance(v, datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        return [_san(x) for x in v]
    if isinstance(v, dict):
        return {k: _san(x) for k, x in v.items()}
    return v


def _rows_to_dicts(res: dict) -> list[dict]:
    return [dict(zip(res["columns"], r)) for r in res["rows"]]


def _base_result(question: str, now: datetime, p: Parse | None = None) -> dict:
    return {
        "status": None, "question": question,
        "template_id": p.template_id if p else None,
        "intent": p.intent if p else None,
        "resolved": None, "now_used": now.isoformat(sep=" "),
        "timezone_assumption": TZ_ASSUMPTION,
        "metric": None, "rows": [], "row_count": 0,
        "requested_period": None, "data_available_range": None,
        "partial_period": False, "caveats": [], "marts_used": [],
        "query_id": "q_" + datetime.now().strftime("%Y%m%dT%H%M%S") + "_"
                    + uuid.uuid4().hex[:6],
        "elapsed_ms": None, "truncated": False, "downsampled": None,
        "chart_path": None,
    }


# 종합 현황 행 → 눌렀을 때 이어서 볼 상세 질문 (기간·범위는 그대로 붙인다)
_OVERVIEW_DRILL = {
    "coverage_days": "수신 현황", "devices_observed": "수신 현황",
    "fire_episode_total": "일별 화재 추이",
    "fire_obs_total": "화재 신호 관측 목록",
    "warning_obs_total": "경고알람 기록", "manual_obs_total": "수동격발 기록",
    "temp_max": "최고 온도", "battery_wavg": "배터리 전압 낮은 장비",
    "outage_device_cum": "단절 목록", "outage_intervals": "단절 목록",
    "outage_devices": "단절 많은 장비", "error7_total": "통신장애 기록",
}


def _overview(ex, cat, p, res, avail_s, avail_e) -> dict:
    """기간 보고서와 같은 계산(_collect_week + build_facts)으로 전 지표를 한 표에."""
    from .report import _collect_week, build_facts   # 지연 임포트 (순환 방지)
    start, end = p.period.start, p.period.end
    fac = res.factory_cd or (cat.device_factory.get(res.device_cd)
                             if res.device_cd else None)
    hourly = end - start <= timedelta(days=1)
    cur = _collect_week(ex, start, end, fac, res.device_cd, hourly)
    partial = start < avail_s or end > avail_e
    F = build_facts(cur, cat, start, end, avail_s, avail_e, partial,
                    fac, res.device_cd, ex.version, "기간")
    scope = res.device_cd or (cat.factory_label(fac) if fac else "")
    last = (end - timedelta(microseconds=1)).date()
    per = (f"{start.date()}" if start.date() == last else f"{start.date()} ~ {last}")
    rows = []
    for fid, f in F.items():
        if res.device_cd and fid in ("devices_observed", "outage_devices"):
            continue   # 장비 1대 범위에선 '장비 수'가 의미 없음
        drill = _OVERVIEW_DRILL.get(fid)
        if res.device_cd and fid == "battery_wavg":
            drill = "배터리 전압 추이"
        if f["value"] in (0, None):
            drill = None   # 0건·관측 없음은 눌러도 빈 결과 → 이어보기 없음
        rows.append({"item": f["metric"]["name"], "value": f["display"],
                     "fact_id": fid,
                     "followup": " ".join(x for x in (scope, per, drill) if x)
                     if drill else None})
    return {"rows": rows, "row_count": len(rows), "facts": F}


def ask(question: str, now: datetime, marts_dir: str | Path = "data_out",
        make_chart: bool = True, out_dir: str | Path = "query_out",
        timeout_s: float = 30, row_limit: int = 2000,
        catalog: Catalog | None = None,
        llm: bool = False, llm_provider=None,
        period_override: tuple[datetime, datetime] | None = None,
        parsed_override: Parse | None = None) -> dict:
    """llm=False(기본)면 LLM은 어떤 경로에서도 호출되지 않는다 (D33).
    llm=True일 때만, '템플릿 밖(unsupported)' 질문에 한해 t2sql 폴백으로 위임한다 —
    needs_clarification(모호성)은 폴백으로 우회하지 않는다.
    period_override=(start, end): 질문은 그대로 두고 조회 기간만 바꿔 실행
    (질의 보고서의 '직전 같은 길이 기간' 비교용 — 같은 템플릿·범위 보장)."""
    r = _base_result(question, now)
    try:
        cat = catalog or Catalog.from_marts_dir(marts_dir)
    except (FileNotFoundError, QueryError) as e:
        code = getattr(e, "code", "config_error")
        r.update(status="error", error={"code": code, "message": str(e)})
        return _san(r)

    p = parsed_override or parse_question(question, now, cat)
    r["template_id"], r["intent"] = p.template_id, p.intent
    r["caveats"] = list(p.caveats)
    if p.status == "needs_clarification":
        r.update(status="needs_clarification", clarification=p.clarification)
        return _san(r)
    if p.status == "unsupported":
        # ambiguous_metric: 키워드로 지표를 못 찾아 메뉴로 되물으려던 질문 —
        # 메뉴부터 들이밀지 않고 LLM이 먼저 질문 요지를 파악해 답을 시도한다.
        # LLM이 실제로 도움이 된 경우(실데이터·일반 지식 답변·더 구체적인
        # 되물음)만 그 결과를 쓰고, 기술적 실패(미설정·오류·timeout·infeasible
        # 등)일 때만 원래의 지표 선택 메뉴를 최후 수단으로 보여준다.
        is_ambiguous_menu = p.error.get("code") == "ambiguous_metric"
        if llm and p.error.get("fallback_eligible", True):
            from .t2sql import t2sql_ask   # 지연 임포트 (순환 방지)
            from .llm import get_provider
            provider = llm_provider or get_provider(purpose="sql")
            res = t2sql_ask(question, now, provider, marts_dir=marts_dir,
                            out_dir=out_dir, catalog=cat)
            if not is_ambiguous_menu:
                return res
            helpful = (res.get("status") in ("ok", "needs_clarification")
                      or (res.get("status") == "unsupported"
                          and res.get("error", {}).get("code") == "general_reference"))
            if helpful:
                return res
        if is_ambiguous_menu:
            r.update(status="needs_clarification",
                     clarification=p.error["menu_fallback"])
            return _san(r)
        r.update(status="unsupported", error=p.error)
        r["caveats"].append(
            "템플릿 밖 분석은 --llm 옵션으로 제한된 text-to-SQL 폴백을 쓸 수 있습니다")
        return _san(r)
    if p.status == "error":
        r.update(status="error", error=p.error)
        return _san(r)

    if period_override is not None:
        from .timeparse import Period
        s, e = period_override
        p.period = Period(s, e, f"{s.date()} ~ {(e - timedelta(microseconds=1)).date()}"
                          " (비교 기간)", True)
    tpl = TEMPLATES[p.template_id]
    res = p.resolved
    r["resolved"] = {"factory_cd": res.factory_cd, "device_cd": res.device_cd,
                     "channels": res.channels, "alias_used": res.alias_used,
                     "period": p.period.as_dict()}
    if res.factory_cds is not None or res.device_cds is not None:
        r['resolved'].update(factory_cds=res.factory_cds, device_cds=res.device_cds)
        r['scope_label'] = res.alias_used
        r['caveats'].append(res.scope_note or '지정 범위의 자료만 집계했습니다.')
    if res.device_cd:
        # 기업 매핑표 장비명(설치 장소) — 표시용
        name = cat.device_names.get(res.device_cd)
        if name:
            r["resolved"]["device_name"] = name
    if res.device_cd and not res.factory_cd:
        # 장비만 지정된 경우 소속 현장을 표시용으로 보강 (차트 제목 등)
        r["resolved"]["device_factory_cd"] = cat.device_factory.get(res.device_cd)
    r["requested_period"] = p.period.as_dict()
    r["metric"] = dict(tpl.metric)
    r["marts_used"] = list(tpl.marts)
    r["caveats"] += tpl.fixed_caveats

    # 일 경계 변환 ([start,end) → 날짜 축)
    dstart = p.period.start.date()
    dend = p.period.end.date() if p.period.end.time() == dtime.min \
        else p.period.end.date() + timedelta(days=1)

    params = {"start": p.period.start, "end": p.period.end,
              "dstart": dstart, "dend": dend,
              "factory": res.factory_cd, "device": res.device_cd,
              "channels": res.channels, "top_n": p.top_n or DEFAULT_TOP_N,
              "threshold": p.threshold, "threshold_op": p.threshold_op}

    ex = None
    try:
        ex = Executor(marts_dir, timeout_s=timeout_s, row_limit=row_limit, scope=res)
        incident_factory = res.factory_cd or cat.device_factory.get(res.device_cd)
        fire_counts = ex.fire_ledger.counts(
            p.period.start, p.period.end, incident_factory, res.device_cd)
        r["fire_registry_version"] = ex.fire_ledger.version
        r["fire_review_complete"] = ex.fire_ledger.verified(
            p.period.start, p.period.end, incident_factory, res.device_cd)
        if p.template_id in INCIDENT_TEMPLATES or p.template_id in ("signals_summary", "overview"):
            r["caveats"].append("확인된 화재는 제공 자료의 확인 근거가 있는 사건만 집계합니다. 기록이 없으면 0건이며 센서 ON/OFF·기동·테스트는 제외합니다.")
        r["mart_version"] = ex.version
        r["mart_mode"] = ex.mode   # snapshot(불변 버전 고정) | flat(run_id 검사)
        if ex.mode == "flat" and ex.version is None:
            r["caveats"].append(
                "run_log가 없어 마트 버전 일관성 검사를 생략했습니다")
        if p.template_id == "battery_series" and not ex.has_batt_zero:
            raise QueryError(
                "config_error",
                "분 마트가 구버전(batt_zero_n 없음)입니다. 0으로 가장하지 않습니다 — "
                "'python -m pipeline marts'로 마트를 재생성하세요")
        if p.template_id in ("neterr_count", "neterr_daily",
                             "signals_summary") and not ex.has_neterr:
            raise QueryError(
                "config_error",
                "분 마트가 구버전(neterr_n 없음)입니다 — "
                "'python -m pipeline marts'로 마트를 재생성하세요")
        mn, mx = ex.data_available_range()
        avail_start = datetime.combine(mn, dtime.min)
        avail_end = datetime.combine(mx, dtime.min) + timedelta(days=1)
        r["data_available_range"] = {
            "start": avail_start.isoformat(sep=" "),
            "end": avail_end.isoformat(sep=" "),
            "note": "min/max 사이 전 기간 관측 보장 없음"}
        if p.period.end <= avail_start or p.period.start >= avail_end:
            r.update(status="no_data")
            r["caveats"].append("요청 기간이 데이터 가용 범위와 겹치지 않습니다")
            return _san(r)
        if p.period.start < avail_start or p.period.end > avail_end:
            r["partial_period"] = True
            r["caveats"].append("요청 기간 일부만 데이터 가용 범위와 겹칩니다 (부분 기간)")

        if p.template_id == "overview":
            r.update(_overview(ex, cat, p, res, avail_start, avail_end))
            r["elapsed_ms"] = None
            r["status"] = "ok"
            return _san(r)
        queries = tpl.build(params)
        aux: dict[str, object] = {}
        main = None
        total_ms = 0.0
        for name, sql, binds in queries:
            out = ex.run(sql, binds)
            total_ms += out["elapsed_ms"]
            if name == "main":
                main = out
            else:
                aux[name] = out
        rows = _rows_to_dicts(main)
        if p.template_id == "signals_summary":
            # 확인된 사건만 표시하고 테스트는 종합 요약에서 제외한다.
            for row in rows:
                if row["signal_type"] == FIRE_LABEL:
                    row["count_n"] = fire_counts["confirmed_fire"]
        r["elapsed_ms"] = round(total_ms, 1)
        r["truncated"] = main["truncated"]
        if main["truncated"]:
            r["caveats"].append(f"결과가 {row_limit}행으로 잘렸습니다")
    except QueryError as e:
        r.update(status="error", error={"code": e.code, "message": str(e)})
        return _san(r)
    finally:
        if ex is not None:
            ex.close()

    # 템플릿별 후처리
    if p.template_id == "fire_episode_count" and "started_before_active" in aux:
        n_before = aux["started_before_active"]["rows"][0][0]
        r["started_before_active_n"] = n_before
        if n_before:
            r["caveats"].append(
                f"기간 이전에 시작해 기간에 걸친 에피소드 {n_before}건은 "
                "시작 기준 집계에 포함되지 않습니다")
    if p.template_id == "temp_series":
        chs = params.get("_channels", [])
        keep = [c for c in chs
                if any(row.get(f"temp{c}_n") for row in rows)]
        drop_cols = [f"temp{c}{suf}" for c in chs if c not in keep
                     for suf in ("_avg", "_max", "_n")]
        rows = [{k: v for k, v in row.items() if k not in drop_cols}
                for row in rows]
        r["resolved"]["channels"] = keep
        if not res.channels:
            r["caveats"].append(f"채널 미지정 — 값이 있는 채널({', '.join(keep) or '없음'})만 표시")
    if p.template_id in ("fire_episode_daily", "outage_daily", "neterr_daily"):
        r["resolution"] = params.get("_bucket", "day")
        if r["resolution"] == "hour":
            r["caveats"].append("하루 이하 조회 — 일별 대신 시간대별로 집계해 표시")
            if p.template_id == "outage_daily":
                r["caveats"].append("단절 구간을 시간 버킷과 겹치는 초로 분할 합산 "
                                    "— 일 단위 합과 동일한 상한 추정")
    if p.template_id in ("temp_series", "battery_series"):
        bucket = params.get("_bucket", "minute")
        r["resolution"] = bucket
        if bucket != "minute":   # hour·day 모두 다운샘플 고지 (2-B 재검증 지적)
            name = {"hour": "시간", "day": "일"}.get(bucket, bucket)
            r["downsampled"] = (f"기간이 길어 {name} 버킷으로 다운샘플 — 평균은 "
                                "관측 수 가중, 최댓값은 별도 보존(피크 유지)")
    if p.template_id == "battery_series":
        if r["truncated"]:
            # 잘린 행만으로 기간 파생지표를 계산하지 않는다 (2-B 지적 1)
            r["weighted_avg_mv"] = None
            r["caveats"].append(
                "결과가 잘려 기간 전체 가중평균을 산출하지 않았습니다 "
                "(--row-limit 상향 또는 기간 축소)")
        else:
            tot_n = sum(row["batt_mv_n"] or 0 for row in rows)
            wsum = sum((row["batt_mv_avg"] or 0) * (row["batt_mv_n"] or 0)
                       for row in rows)
            r["weighted_avg_mv"] = round(wsum / tot_n, 1) if tot_n else None
        zero_n = aux["zero_obs"]["rows"][0][0] if "zero_obs" in aux else 0
        r["battery_zero_obs_n"] = zero_n
        if zero_n:
            # 스키마 v2: 분 마트 batt_zero_n — 요청 시각 범위와 같은 버킷 기준 정확
            r["caveats"].append(
                f"BatteryVoltage=0 관측 {zero_n}건 포함 "
                "(분 해상도 기준 정확, 의미 미확정)")
    if p.template_id == "outage_list":
        r["affected_device_n"] = len({row["device_cd"] for row in rows})
        r["interval_n"] = len(rows)
        r["error7_rows"] = _rows_to_dicts(aux["error7"]) if "error7" in aux else []
        r["caveats"].append("구간 수와 영향 장비 수는 별개 지표입니다 "
                            f"(구간 {r['interval_n']}개 / 장비 {r['affected_device_n']}대)")
    if p.template_id in _ZERO_SITE_LABELS:
        # '없었던 곳만' — 전체 현장(또는 지정 현장 하나)에서 신호가 1건이라도
        # 있던 현장을 빼고, 0건인 쪽만 보여준다 (SQL은 집계만, 차집합은 여기서)
        present = {row["factory_cd"] for row in rows}
        universe = {res.factory_cd} if res.factory_cd else set(res.factory_cds) if res.factory_cds is not None else {cat.device_factory[d] for d in res.device_cds if d in cat.device_factory} if res.device_cds is not None else set(cat.factories)
        zero = sorted(universe - present)
        rows = [{"factory_cd": f, "factory_label": cat.factory_label(f)} for f in zero]
        r["caveats"].append(
            f"집계 대상 {len(universe)}개 현장 중 {_ZERO_SITE_LABELS[p.template_id]}가 "
            "0건인 현장만 표시합니다")

    r["rows"] = rows
    r["row_count"] = len(rows)
    if not rows:
        r["caveats"].append("조건과 겹치는 데이터가 없습니다 (기간은 가용 범위와 겹침)")
    r["status"] = "ok"

    if make_chart and tpl.chart and rows:
        from . import charts
        out_path = Path(out_dir) / f"{r['query_id']}.png"
        try:
            plotted = charts.render(tpl.chart, p.template_id, r, out_path,
                                    device_names=cat.device_names)
            r["chart_path"] = str(out_path)
            r["_chart_plotted"] = plotted   # 테스트 대조용 (JSON 출력 시 제거)
        except Exception as e:   # 차트 실패는 질의 결과를 깨지 않음
            r["caveats"].append(f"차트 생성 실패: {type(e).__name__}: {e}")
    return _san(r)


def format_human(r: dict, max_rows: int = 20) -> str:
    """사람이 읽는 요약 — 모든 수치는 결과 데이터(r)에서만 가져온다."""
    L = []
    st = r["status"]
    L.append(f"[{st}] {r.get('intent') or r.get('template_id') or ''}".strip())
    if st == "needs_clarification":
        c = r["clarification"]
        L.append(f"  질문을 보완해 주세요: {c['reason']}")
        for ch in c.get("choices", []):
            L.append(f"   - {ch}")
        return "\n".join(L)
    if st in ("unsupported", "error"):
        L.append(f"  {r['error']['code']}: {r['error']['message']}")
        return "\n".join(L)
    rp = r.get("requested_period")
    if rp:
        L.append(f"  기간: {rp['label']} (기준 시각 {r['now_used']})")
    sc = r.get("resolved") or {}
    scope = sc.get("device_cd") or sc.get("factory_cd") or "전체 현장"
    L.append(f"  범위: {scope}" + (f" (별칭 '{sc['alias_used']}')" if sc.get("alias_used") else ""))
    if st == "no_data":
        L.append("  요청 기간에 데이터가 없습니다. 가용 범위: "
                 f"{r['data_available_range']['start']} ~ {r['data_available_range']['end']}")
        return "\n".join(L)
    m = r.get("metric") or {}
    L.append(f"  지표: {m.get('name')} [{m.get('unit')}] — {m.get('definition')}")
    if r.get("partial_period"):
        L.append("  ※ 부분 기간: 요청 기간 일부만 데이터가 있습니다")
    rows = r.get("rows", [])
    L.append(f"  결과 {r['row_count']}행" + (" (잘림)" if r.get("truncated") else ""))
    if rows:
        cols = list(rows[0].keys())
        L.append("  " + " | ".join(cols))
        for row in rows[:max_rows]:
            L.append("  " + " | ".join("" if row[c] is None else str(row[c])
                                       for c in cols))
        if len(rows) > max_rows:
            L.append(f"  … {len(rows) - max_rows}행 생략 (--json으로 전체 확인)")
    for extra in ("weighted_avg_mv", "battery_zero_obs_n", "affected_device_n",
                  "interval_n", "started_before_active_n"):
        if r.get(extra) is not None:
            L.append(f"  {extra}: {r[extra]}")
    if r.get("downsampled"):
        L.append(f"  다운샘플: {r['downsampled']}")
    if r.get("chart_path"):
        L.append(f"  차트: {r['chart_path']}")
    for c in r.get("caveats", []):
        L.append(f"  ⚠ {c}")
    return "\n".join(L)
