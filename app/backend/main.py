"""대시보드 웹 백엔드 — 기존 질의 계층(query 패키지)을 REST로 감싼다.

- 템플릿으로 답할 수 있으면 템플릿 질의(ask)만 쓴다. 템플릿 밖(unsupported)
  질문은 LLM 폴백(query.t2sql, 허용목록 AST 검증 후 격리 실행)으로 넘어간다 —
  공급자·키는 환경변수(LLM_PROVIDER/GEMINI_API_KEY 등)로만 주입하며, 키가
  없으면 해당 질문만 안내 오류를 반환하고 템플릿 경로는 그대로 동작한다.
- 기준 시각(now)은 데이터 가용 범위의 마지막 날 23:59 — '오늘'이 마지막
  데이터 날짜가 되도록 해 데모에서도 상대 기간 질의가 자연스럽게 동작한다.
- 로컬 개발용 서비스. 데이터 마트 쓰기 없음 —
  서버가 쓰는 것은 보고서 파일과 보고서 요청 기록(REPORTS_DIR)뿐.
"""
from __future__ import annotations

import base64
import os
import re
import threading
import time
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from prediction.api import router as prediction_router
from prediction.numeric_api import router as numeric_prediction_router

from query.catalog import Catalog, Resolved
from query.executor import Executor
from query.intent import _LOOKS_LIKE_QUERY_RE
from query.intent import parse_question
from query.query_report import chart_options, query_report
from query.llm import usage_summary
from query.report_request import (is_report_request, parse_chart_kinds,
                                  record_report_request, refers_to_previous,
                                  strip_report_words)
from query.service import ask
from query.fire_incidents import FIRE_LABEL, TEST_LABEL, UNVERIFIED

MARTS_DIR = os.environ.get("MARTS_DIR", "data_out")
REPORTS_DIR = os.environ.get("REPORTS_DIR", "query_out/reports")

app = FastAPI(title="IoT 안전 모니터링 API", docs_url=None, redoc_url=None)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET", "POST"],
                   allow_headers=["*"])
app.include_router(prediction_router)
app.include_router(numeric_prediction_router)

_CAT: Catalog | None = None
_NOW: datetime | None = None

# 대화 맥락(세션) 기억 — 서버 재시작 시 사라지는 프로세스 메모리 저장이며
# DB·디스크에 남기지 않는다. 채팅 한 세션(프런트의 ChatSession.id)에서 마지막
# 으로 확정된 현장·장비만 기억했다가, 다음 질문에 장소 표현이 '전혀' 없을 때만
# (이미 등록/미등록 장소가 언급된 경우는 그 흐름을 그대로 존중) 조용히 이어
# 붙여 재질문("기간을 지정해 주세요" 같은 엉뚱한 게이트로 빠지는 것)을 막는다.
_SESSION_TTL_S = 2 * 3600
_SESSION_MAX = 2000
_SESSIONS: dict[str, dict] = {}
_SESSIONS_LOCK = threading.Lock()


def _session_get(session_id: str) -> dict | None:
    with _SESSIONS_LOCK:
        ctx = _SESSIONS.get(session_id)
        if ctx and time.time() - ctx["ts"] <= _SESSION_TTL_S:
            return ctx
        return None


def _session_set(session_id: str, factory_cd: str | None, device_cd: str | None) -> None:
    if not (factory_cd or device_cd):
        return
    _session_update(session_id, factory_cd=factory_cd, device_cd=device_cd)


def _session_update(session_id: str, **fields) -> None:
    """세션 맥락 병합 갱신 — 현장·장비 외에 직전 답변의 조회 기간(period)·
    원래 질문(question)도 기억해 '보고서로 만들어줘' 요청의 기본값으로 쓴다."""
    with _SESSIONS_LOCK:
        cur = _SESSIONS.get(session_id)
        if not cur or time.time() - cur["ts"] > _SESSION_TTL_S:
            cur = {"factory_cd": None, "device_cd": None}
        cur.update(fields)
        cur["ts"] = time.time()
        _SESSIONS[session_id] = cur
        if len(_SESSIONS) > _SESSION_MAX:
            drop = len(_SESSIONS) - _SESSION_MAX
            for k, _ in sorted(_SESSIONS.items(), key=lambda kv: kv[1]["ts"])[:drop]:
                _SESSIONS.pop(k, None)


def cat() -> Catalog:
    global _CAT
    if _CAT is None:
        _CAT = Catalog.from_marts_dir(MARTS_DIR)
    return _CAT


def now_used() -> datetime:
    """데이터 마지막 날 23:59 — '오늘'=마지막 데이터 날."""
    global _NOW
    if _NOW is None:
        ex = Executor(MARTS_DIR)
        try:
            _, mx = ex.data_available_range()
        finally:
            ex.close()
        _NOW = datetime.combine(mx, dtime(23, 59))
    return _NOW


def q(question: str, max_rows: int = 500, make_chart: bool = True) -> dict:
    r = ask(question, now_used(), marts_dir=MARTS_DIR, make_chart=make_chart,
            out_dir="query_out/chat_charts", llm=True)
    r.pop("_chart_plotted", None)
    chart_path = r.pop("chart_path", None)
    if chart_path:
        p = Path(chart_path)
        if p.is_file():
            r["chart_base64"] = base64.b64encode(p.read_bytes()).decode()
            try:
                p.unlink()   # 서버 디스크에 채팅 차트가 계속 쌓이지 않게 즉시 삭제
            except OSError:
                pass
    rows = r.get("rows") or []
    if len(rows) > max_rows:
        r["rows"] = rows[:max_rows]
        r["rows_truncated_for_api"] = True
    return r


def _rows(question: str) -> list:
    r = q(question)
    return r.get("rows") or [] if r["status"] == "ok" else []


@app.get("/api/meta")
def meta():
    c = cat()
    sites = {}
    for d, f in c.device_factory.items():
        s = sites.setdefault(f, {"factory": f, "label": c.factory_label(f),
                                 "devices": []})
        s["devices"].append(d)
    for s in sites.values():
        s["device_n"] = len(s.pop("devices"))
    ex = Executor(MARTS_DIR)
    try:
        mn, mx = ex.data_available_range()
    finally:
        ex.close()
    return {"now_used": now_used().isoformat(sep=" "),
            "data_range": {"start": str(mn), "end": str(mx)},
            "sites": sorted(sites.values(), key=lambda s: -s["device_n"])}


@app.get("/api/devices")
def devices():
    c = cat()
    return [{"device": d, "factory": f,
             "name": c.device_names.get(d),
             "group": c.device_group(d)}
            for d, f in sorted(c.device_factory.items())]


def _summary(scope: str) -> dict:
    """scope='' 전체 또는 현장 코드 — 대시보드 타일 수치 (전부 템플릿 질의)."""
    p = f"{scope} " if scope else ""
    out: dict = {"scope": scope or "전체"}
    # signals_summary는 현장 미지정 시 "전체 집계인지 특정 현장인지" 먼저
    # 되묻는다(채팅에서 조용히 전체로 오귀속되는 걸 막기 위한 안전장치) — 이
    # 대시보드 타일은 대화형이 아니라 항상 전체 집계를 원하므로, scope가
    # 비어있을 땐 "전체"를 명시해 그 되묻기를 우회한다(안 넣으면 빈
    # clarification이 와서 모든 신호 타일이 "-건"으로 깨진다).
    sig = _rows(f"최근 7일 {p or '전체 '}이상 신호 요약해줘")
    out["signals_7d"] = {r["signal_type"]: r["count_n"] for r in sig}
    fire_daily = _rows(f"최근 7일 {p}일별 화재 알림 추이")
    out["fire_daily_7d"] = [{"date": str(r["date"]), "n": r["episode_start_n"]}
                            for r in fire_daily]
    cov = q(f"최근 7일 {p}수신 현황")
    rows = cov.get("rows") or []
    out["coverage_7d"] = {
        "devices": len(rows),
        "full_days": sum(1 for r in rows if r["days_with_rx"] >= 7),
    }
    tmax = _rows(f"최근 7일 {p}최고 온도")
    if tmax:
        t = tmax[0]
        out["temp_max_7d"] = {"c": t["max_c"], "device": t["device_cd"],
                              "name": cat().device_names.get(t["device_cd"]),
                              "at": str(t["at_minute"])}
    otop = _rows(f"최근 7일 {p}단절 많은 장비 상위 5개")
    out["outage_top_7d"] = [
        {"device": r["device_cd"], "name": cat().device_names.get(r["device_cd"]),
         "seconds": r.get("outage_seconds_in_period") or 0}
        for r in otop]
    return out


@app.get("/api/overview")
def overview():
    return _summary("")


@app.get("/api/dashboard")
def dashboard_status():
    from query.dashboard import dashboard
    return dashboard(MARTS_DIR)


@app.get("/api/site/{factory}")
def site_summary(factory: str):
    if factory not in cat().factories:
        return {"error": "unknown_factory", "factory": factory}
    return _summary(factory)


@app.get("/api/device/{device_cd}")
def device_report(device_cd: str):
    c = cat()
    if device_cd not in c.devices:
        return {"error": "unknown_device", "device": device_cd}
    grp = c.device_group(device_cd)
    out = {"device": device_cd, "name": c.device_names.get(device_cd),
           "factory": c.device_factory[device_cd],
           "factory_label": c.factory_label(c.device_factory[device_cd]),
           "group": grp, "now_used": now_used().isoformat(sep=" ")}

    sig = _rows(f"최근 7일 {device_cd} 이상 신호 요약해줘")
    out["signals_7d"] = {r["signal_type"]: r["count_n"] for r in sig}
    cov = _rows(f"최근 14일 {device_cd} 수신 현황")
    if cov:
        out["coverage"] = {"days_with_rx": cov[0]["days_with_rx"],
                           "last_rx": str(cov[0]["last_rx"]),
                           "rx_total": cov[0]["rx_total"]}
    fire = _rows(f"최근 7일 {device_cd} 일별 화재 알림 추이")
    out["fire_daily_7d"] = [{"date": str(r["date"]), "n": r["episode_start_n"]}
                            for r in fire]

    if grp == "EF":   # 온도·배터리 시계열은 EF만 지원 (분 마트)
        temp = q(f"{device_cd} 오늘 온도 추이")
        trows = temp.get("rows") or []
        hourly: dict[str, dict] = {}
        for r in trows:   # 분 → 시간 축약 (API 페이로드 절감)
            hh = str(r["bucket"])[:13]
            cur = hourly.setdefault(hh, {"n": 0, "sum": 0.0, "max": None})
            for k, v in r.items():
                if k.endswith("_max") and v is not None:
                    cur["max"] = v if cur["max"] is None else max(cur["max"], v)
                if k.endswith("_avg") and v is not None:
                    cur["sum"] += v
                    cur["n"] += 1
        out["temp_hourly_today"] = [
            {"hour": h + ":00",
             "avg": round(v["sum"] / v["n"], 1) if v["n"] else None,
             "max": v["max"]}
            for h, v in sorted(hourly.items())]
        batt = q(f"{device_cd} 최근 3일 배터리 전압")
        brows = batt.get("rows") or []
        if brows:
            vals = [r["batt_mv_avg"] for r in brows if r["batt_mv_avg"] is not None]
            out["battery_3d"] = {
                "last_mv": round(vals[-1]) if vals else None,
                "min_mv": round(min(vals)) if vals else None,
                "zero_n": sum(r.get("batt_zero_n") or 0 for r in brows),
            }
        tmax = _rows(f"최근 7일 {device_cd} 최고 온도")
        if tmax:
            out["temp_max_7d"] = {"c": tmax[0]["max_c"],
                                  "channel": tmax[0]["channel"],
                                  "at": str(tmax[0]["at_minute"])}
    return out


def _dur(sec) -> str:
    sec = int(sec or 0)
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d}일 {h}시간"
    if h:
        return f"{h}시간 {m}분"
    return f"{m}분 {s}초"


def _dev(cd: str) -> str:
    n = cat().device_names.get(cd)
    return f"{n}({cd})" if n else cd


def summarize(r: dict) -> str:
    """질의 결과를 일반 사용자용 한 문장으로 · 채팅 화면의 본문."""
    st, tid = r.get("status"), r.get("template_id")
    rows = r.get("rows") or []
    if st == "no_data":
        return "조회는 성공했지만 해당 기간에 데이터가 없습니다."
    if st != "ok":
        return (r.get("error") or {}).get("message", "")
    if not rows:
        empty = {
            "neterr_count": "네트워크 이상 신호(기기 단절)가 없었습니다.",
            "neterr_daily": "네트워크 이상 신호(기기 단절)가 없었습니다.",
            "ef_manual_list": "수동격발 기록이 없습니다.",
            "ef_warning_obs": "경고알람 발생 이력이 없습니다.",
            "error7_list": "통신장애 기록이 없습니다.",
            "outage_list": "통신 끊김 구간이 없습니다.",
            "fire_episode_count": "확인된 화재가 없습니다 (0건).",
            "fire_episode_list": "확인된 화재가 없습니다 (0건).",
            "fire_obs_list": "감지·기동 상태 수신 기록이 없습니다 (0건).",
        }
        return empty.get(tid, "조건에 해당하는 데이터가 없습니다 (0건).")
    f = rows[0]
    try:
        if tid == "fire_test_count":
            return f"화재 테스트 총 {sum(x['test_n'] for x in rows):,}건입니다. 실제 화재 건수에는 포함하지 않습니다."
        if tid in ("fire_episode_count", "fire_obs_count"):
            total = sum(x.get("episode_start_n") or x.get("obs_n") or 0 for x in rows)
            name = "확인된 화재" if tid == "fire_episode_count" else "감지·기동 상태 수신 기록"
            return f"{name} 총 {total:,}건입니다."
        if tid in ("fire_episode_daily", "neterr_daily", "error7_daily"):
            key = next(k for k in ("episode_start_n", "neterr_obs_n", "error7_n")
                       if k in f)
            total = sum(x[key] or 0 for x in rows)
            name = {"fire_episode_daily": "확인된 화재",
                    "neterr_daily": "네트워크 이상 신호",
                    "error7_daily": "통신장애"}[tid]
            if total == 0:
                return f"{name}이 없었습니다 (0건)."
            peak = max(rows, key=lambda x: x[key] or 0)
            when = str(peak.get("date") or peak.get("bucket"))[:16]
            return f"{name} 총 {total:,}건 · 가장 많았던 때는 {when} ({peak[key]:,}건)입니다."
        if tid in ("fire_episode_top", "fire_obs_list", "fire_episode_list",
                   "ef_manual_list", "error7_list", "outage_list"):
            n = r.get("row_count", len(rows))
            if tid == "fire_episode_top":
                return (f"확인된 화재가 가장 많은 장비는 {_dev(f['device_cd'])} · "
                        f"{f['episode_start_n']:,}건입니다.")
            what = {"fire_obs_list": "감지·기동 상태 수신 기록", "fire_episode_list": "확인된 화재",
                    "ef_manual_list": "수동격발 기록", "error7_list": "통신장애 기록",
                    "outage_list": "통신 끊김 구간"}[tid]
            return f"{what} {n:,}건을 찾았습니다."
        if tid == "ef_warning_obs":
            total = sum(x.get("obs_n") or 0 for x in rows)
            return (f"경고알람 {total:,}건입니다." if total
                    else "경고알람 발생 이력이 없습니다.")
        if tid in ("temp_max", "temp_min"):
            v = f.get("max_c") if tid == "temp_max" else f.get("min_avg_c")
            lbl = "최고" if tid == "temp_max" else "최저(분 평균)"
            return (f"{lbl} 온도는 {v}℃ · {_dev(f['device_cd'])} {f['channel']} 채널, "
                    f"{str(f['at_minute'])[:16]} 기록입니다.")
        if tid in ("temp_max_daily", "temp_avg_daily", "temp_min_daily"):
            key = next(k for k in ("temp_max_c", "temp_avg_c", "temp_min_c") if k in f)
            vals = [(x["date"], x[key]) for x in rows if x[key] is not None]
            if not vals:
                return "해당 기간 온도 관측이 없습니다."
            pick = max(vals, key=lambda t: t[1]) if tid != "temp_min_daily" \
                else min(vals, key=lambda t: t[1])
            word = {"temp_max_daily": "최고", "temp_avg_daily": "평균",
                    "temp_min_daily": "최저"}[tid]
            return f"일별 {word} 온도 · 눈에 띄는 날은 {pick[0]} ({pick[1]}℃)입니다."
        if tid == "temp_avg_top":
            return (f"평균 온도가 가장 높은 장비는 {_dev(f['device_cd'])} · "
                    f"{f['temp_wavg_c']}℃입니다.")
        if tid == "temp_latest":
            return f"장비 {r.get('row_count', len(rows)):,}대의 마지막 수신 온도와 시각입니다."
        if tid == "temp_over":
            total = sum(x.get("over_minutes") or 0 for x in rows)
            return f"조건을 만족한 시간이 총 {total:,}분 (장비 {len(rows)}대)입니다."
        if tid == "temp_series":
            vals = [v for x in rows for k, v in x.items()
                    if k.endswith("_max") and v is not None]
            hi = f" · 기간 내 최고 {max(vals)}℃" if vals else ""
            return f"온도 추이 {r.get('row_count', len(rows)):,}개 구간입니다{hi}."
        if tid == "battery_series":
            vals = [x["batt_mv_avg"] for x in rows if x.get("batt_mv_avg") is not None]
            if not vals:
                return "해당 기간 배터리 관측이 없습니다."
            base = (f"배터리 전압 · 평균 {sum(vals)/len(vals):,.0f}mV, "
                    f"최저 {min(vals):,.0f}mV입니다.")
            # "문제/이상 있어?"처럼 있음/없음으로 물은 질문엔 그 답을 먼저 준다
            # — 유일하게 정의된 이상 신호인 0V(BatteryVoltage=0) 관측 건수 기준
            # (의미는 기업 확인 대기라 '정상/안전'으로 과장하지 않는다)
            if re.search(r"(?:문제|이상).{0,6}?있", r.get("question") or ""):
                zero_n = sum(x.get("batt_zero_n") or 0 for x in rows)
                lead = (f"0V(이상 의심) 관측 {zero_n:,}건이 있습니다." if zero_n
                        else "0V(이상 의심) 관측은 없습니다.")
                return f"{lead} {base}"
            return base
        if tid == "battery_low_top":
            base = (f"전압이 가장 낮았던 장비는 {_dev(f['device_cd'])} · "
                    f"분 평균 최저 {f['batt_mv_min_avg']:,.0f}mV입니다.")
            if re.search(r"(?:문제|이상).{0,6}?있", r.get("question") or ""):
                zero_devs = [x for x in rows if (x.get("batt_zero_n") or 0) > 0]
                lead = (f"0V(이상 의심) 관측이 있는 장비 {len(zero_devs):,}대 "
                        "있습니다." if zero_devs else "0V(이상 의심) 관측은 없습니다.")
                return f"{lead} {base}"
            return base
        if tid == "battery_latest":
            return f"장비 {r.get('row_count', len(rows)):,}대의 마지막 배터리 전압입니다."
        if tid == "outage_top":
            return (f"통신 끊김이 가장 많은 장비는 {_dev(f['device_cd'])} · "
                    f"누적 {_dur(f['outage_seconds_in_period'])}입니다.")
        if tid == "outage_daily":
            key = "outage_seconds_est"
            peak = max(rows, key=lambda x: x.get(key) or 0)
            when = str(peak.get("date") or peak.get("bucket"))[:16]
            return f"끊김이 가장 많았던 때는 {when} · {_dur(peak.get(key))}입니다."
        if tid == "neterr_count":
            total = sum(x.get("neterr_obs_n") or 0 for x in rows)
            return (f"네트워크 이상 신호 총 {total:,}건 (장비 {len(rows)}대)입니다."
                    if total else "네트워크 이상 신호(기기 단절)가 없었습니다.")
        if tid == "coverage":
            days = max((x.get("days_with_rx") or 0) for x in rows)
            full = sum(1 for x in rows if (x.get("days_with_rx") or 0) >= days)
            return (f"장비 {len(rows):,}대에서 수신 · 기간 전체 수신 {full:,}대, "
                    f"일부 무수신 {len(rows)-full:,}대입니다.")
        if tid == "silent_devices":
            return (f"가장 오래 조용한 장비는 {_dev(f['device_cd'])} · "
                    f"마지막 수신 {str(f['last_rx'])[:16]}입니다.")
        if tid == "factory_overview":
            total = sum(x.get("device_n") or 0 for x in rows)
            return f"현장 {len(rows)}곳, 장비 총 {total:,}대의 현황입니다."
        if tid == "overview":
            F = r.get("facts") or {}
            g = lambda k: (F.get(k) or {}).get("display", "-")
            return (f"종합 현황입니다 · 확인된 화재 {g('fire_episode_total')} · "
                    f"단절 {g('outage_intervals')} · 최고 온도 "
                    f"{str(g('temp_max')).split(' (')[0]}")
        if tid == "signals_summary":
            hits = [f"{x['signal_type']} {x['count_n']:,}건"
                    for x in rows if x.get("count_n")]
            unknown = any(x["signal_type"] == FIRE_LABEL and x["count_n"] is None for x in rows)
            lead = "확인된 화재 없음. " if not any(x["signal_type"] == FIRE_LABEL and x.get("count_n") for x in rows) else ""
            return lead + ("발생 신호 · " + " · ".join(hits)
                           if hits else "그 외 발생 신호가 없습니다.")
    except (KeyError, StopIteration, TypeError, ValueError):
        pass
    return f"{r.get('row_count', len(rows)):,}건의 결과를 찾았습니다."


class AskBody(BaseModel):
    question: str
    session_id: str | None = None


# 대화 맥락 이어붙이기는 "장소 표현이 없다" 만으로는 부족하다 — "졸려"처럼
# 장비·데이터와 아무 관련 없는 혼잣말에도 장소가 없으니 이전 장비명을 그냥
# 붙여버려서 엉뚱하게 그 장비 이야기로 오인되는 사고가 났다. 질문/요청처럼
# 보이는 문장에만 이어붙인다 (query.intent._LOOKS_LIKE_QUERY_RE 재사용).


@app.post("/api/ask")
def api_ask(body: AskBody):
    ctx = _session_get(body.session_id) if body.session_id else None
    question = body.question
    if is_report_request(question):
        # 보고서 요청이어도 처음부터 보고서를 만들지 않는다 — 보고서 표현을 뗀
        # 조회 질문으로 먼저 결과(표)를 보여주고, 프런트가 이어서 차트 선택 →
        # 문서화 메시지를 띄운다(report_intent). '이 결과 보고서로'처럼 조회
        # 내용 없이 직전 답변을 가리키면 직전 결과 기준 제안(report_offer).
        kinds = parse_chart_kinds(question)          # '막대로'·'타임라인으로' 등
        stripped = strip_report_words(question)
        if stripped and not refers_to_previous(stripped):
            p = parse_question(stripped, now_used(), cat())
            if p.status in ("ok", "needs_clarification"):
                r = _answer(stripped, body.session_id, ctx)
                return _with_report_options(r, kinds)
        # 직전 답변 문서화 — 세션의 직전 질문을 LLM 없이 재실행(템플릿만)해
        # 표는 다시 보이지 않고(doc_only) 문서화 질문만 띄운다
        prev_q = (ctx or {}).get("question")
        if prev_q:
            r = ask(prev_q, now_used(), marts_dir=MARTS_DIR, make_chart=False,
                    catalog=cat())
            if r.get("status") == "ok":
                r["doc_only"] = True
                return _with_report_options(r, kinds)
        return {"status": "unsupported", "question": question, "error": {
            "code": "nothing_to_document",
            "message": "문서화할 조회 결과가 없습니다. 기간·장소·데이터를 넣어 먼저 "
                       "조회한 뒤 '보고서로 만들어줘'라고 해 주세요."}}
    return _answer(question, body.session_id, ctx)


def _with_report_options(r: dict, kinds: list[str] | None) -> dict:
    """문서화 의도 표시 + 이 결과에 쓸 수 있는 차트 종류 선택지(규칙표, LLM 미사용).
    말로 지정한 종류 중 쓸 수 있는 것만 미리 선택한다."""
    if r.get("status") != "ok":
        return r
    co = chart_options(r)
    allowed = [o["key"] for o in co["options"]]
    pre = [k for k in (kinds or []) if k in allowed]
    r["report_intent"] = {"charts": pre or co["default"],
                          "requested": kinds, "unavailable": [k for k in (kinds or [])
                                                              if k not in allowed]}
    r["report_charts"] = co
    # 문서화 메시지의 범위 표시명 — 프런트의 현장명 목록 로딩 시점과 무관하게
    res = r.get("resolved") or {}
    dev = res.get("device_cd")
    fac = res.get("factory_cd") or res.get("device_factory_cd")
    if dev:
        name = cat().device_names.get(dev)
        co["scope_label"] = f"{name} ({dev})" if name else dev
    else:
        co["scope_label"] = r.get("scope_label") or (cat().factory_label(fac) if fac else "전체 현장")
    return r


def _answer(question: str, session_id: str | None, ctx: dict | None) -> dict:
    """일반 조회 — 세션 맥락(장소) 이어붙이기 + 템플릿/LLM 폴백 + 세션 갱신."""
    context_note = None
    if ctx and "전체" not in question and (_LOOKS_LIKE_QUERY_RE.search(question) or re.search(r"수신|현황|온도|배터리|화재|알람|경고|장애|통신", question)):
        ext = cat().extract(question)
        if (isinstance(ext, Resolved)
                and not (ext.factory_cd or ext.device_cd or ext.alias_used or ext.factory_cds is not None or ext.device_cds is not None)):
            label = ctx.get("scope_label")
            if ctx.get("device_cd"):
                label = _dev(ctx["device_cd"])
            elif ctx.get("factory_cd"):
                label = cat().factory_label(ctx["factory_cd"])
            if label:
                question = f"{label} {question}"
                context_note = f"'{label}' 기준으로 이어서 답변합니다 (이전 대화 맥락)"

    # 채팅 답변은 표만 — 차트는 문서화(보고서)에서 종류를 골라 그린다
    from query.dashboard import answer_device_detail
    r = answer_device_detail(question, now_used(), MARTS_DIR, cat())
    if r is None:
        r = q(question, make_chart=False)
    if not r.get("summary"):
        r["summary"] = summarize(r)
    from query.response_guidance import complete_answer
    r = complete_answer(question, r, now_used(), MARTS_DIR, cat(), ctx)
    if r.get("status") == "ok" and not r.get("summary"):
        r["summary"] = summarize(r)
    if context_note:
        r["caveats"] = [context_note] + list(r.get("caveats") or [])

    if session_id:
        actual = r.get("resolved") or {}
        if r.get("status") == "ok":
            _session_update(session_id, factory_cd=actual.get("factory_cd"), device_cd=actual.get("device_cd"),
                            factory_cds=actual.get("factory_cds"), device_cds=actual.get("device_cds"),
                            scope_label=r.get("scope_label"))
        rp = r.get("requested_period")
        if r.get("status") == "ok" and rp:
            s = datetime.fromisoformat(rp["start"])
            e = datetime.fromisoformat(rp["end"]) - timedelta(microseconds=1)
            # 실제로 실행된 질문(맥락 장소가 붙은 형태)을 기억 — '이 결과 보고서로'가
            # 같은 결과를 재현하도록
            _session_update(session_id, question=question,
                            period={"start": s.date().isoformat(),
                                    "end": e.date().isoformat()})
    return r


def _query_report(body) -> dict:
    """채팅 질문 결과 문서화 — 질문 재실행(결정적) + 선택 차트 + 서술(LLM 1회)."""
    provider = None
    if body.llm_narrative:
        from query.llm import get_provider
        provider = get_provider(purpose="narrative")
    r = query_report(body.question, now_used(), marts_dir=MARTS_DIR,
                     out_dir=REPORTS_DIR, charts=body.charts,
                     llm_narrative=body.llm_narrative, provider=provider)
    try:
        record_report_request(REPORTS_DIR, {
            "session_id": body.session_id, "kind": "query",
            "question": body.question, "shape": r.get("shape"),
            "charts": r.get("charts_requested"), "report_id": r.get("report_id"),
            "status": r.get("status"), "error": (r.get("error") or {}).get("code"),
            "narrative_source": r.get("narrative_source"),
            "llm_usage": (r.get("llm_usage") or {}).get("summary")})
    except OSError:
        pass
    return r


class ReportBody(BaseModel):
    factory: str | None = None   # None = 전체 현장 (기간 보고서에서만 허용)
    device: str | None = None   # 지정 시 현장 전체가 아니라 그 매장(장비) 하나로 범위 제한
    week: str = "last"       # "last" 또는 ISO 날짜(해당 주 월요일로 정규화)
    llm_narrative: bool = True
    # ---- 기간 보고서 (start 또는 days가 있으면 주간 대신 기간 보고서) ----
    start: str | None = None   # YYYY-MM-DD
    end: str | None = None     # YYYY-MM-DD (포함, 생략 시 start 하루)
    days: int | None = None    # 기준 시각 포함 최근 N일
    charts: list[str] | None = None   # 질의 보고서: 차트 종류(bar/line/hbar/…),
                                      # 기간 보고서: fire/outage/temp — None = 기본
    session_id: str | None = None     # 요청 기록용 (채팅에서 생성한 경우)
    source_question: str | None = None
    # ---- 질의 보고서 (채팅 질문 결과를 그대로 문서화) — 있으면 최우선 ----
    question: str | None = None


@app.post("/api/report")
def api_report(body: ReportBody):
    from query.report import period_report, weekly_report

    c = cat()
    if body.question:
        return _query_report(body)
    is_period = body.start is not None or body.days is not None
    if body.factory is None and body.device is not None:
        body.factory = c.device_factory.get(body.device)
    if body.factory is None and not is_period:
        return {"status": "error",
                "error": {"code": "unknown_factory",
                          "message": "주간 보고서는 현장을 지정해야 합니다"}}
    if body.factory is not None and body.factory not in c.factories:
        return {"status": "error",
                "error": {"code": "unknown_factory",
                          "message": f"알 수 없는 현장 코드: {body.factory}"}}
    if body.device is not None:
        if body.device not in c.devices:
            return {"status": "error",
                    "error": {"code": "unknown_device",
                              "message": f"알 수 없는 장비 코드: {body.device}"}}
        if c.device_factory.get(body.device) != body.factory:
            return {"status": "error",
                    "error": {"code": "device_factory_mismatch",
                              "message": "해당 장비는 지정한 현장에 속해 있지 않습니다"}}
    provider = None
    if body.llm_narrative:
        from query.llm import get_provider
        provider = get_provider(purpose="narrative")
    if is_period:
        try:
            s = date.fromisoformat(body.start) if body.start else None
            e = date.fromisoformat(body.end) if body.end else None
        except ValueError:
            return {"status": "error", "error": {
                "code": "invalid_period", "message": "날짜 형식은 YYYY-MM-DD입니다"}}
        r = period_report(now_used(), days=body.days, start=s, end=e,
                          marts_dir=MARTS_DIR, factory=body.factory,
                          device=body.device, out_dir=REPORTS_DIR,
                          charts=body.charts, make_charts=True,
                          llm_narrative=body.llm_narrative, provider=provider)
    else:
        week = "last" if body.week == "last" else date.fromisoformat(body.week)
        r = weekly_report(week, now_used(), marts_dir=MARTS_DIR, factory=body.factory,
                          device=body.device, out_dir=REPORTS_DIR, make_charts=True,
                          llm_narrative=body.llm_narrative, provider=provider)
    try:
        record_report_request(REPORTS_DIR, {
            "llm_usage": usage_summary(provider.usage_log) if provider else None,
            "session_id": body.session_id, "source_question": body.source_question,
            "kind": r.get("kind"), "factory_cd": body.factory,
            "device_cd": body.device, "period": r.get("period"),
            "charts": r.get("charts_requested"), "report_id": r.get("report_id"),
            "status": r.get("status"),
            "error": (r.get("error") or {}).get("code")})
    except OSError:
        pass   # 기록 실패가 보고서 생성을 막지 않게
    if r.get("status") == "ok":
        r["html"] = Path(r["paths"]["html"]).read_text(encoding="utf-8")
        r["factory_label"] = (c.factory_label(body.factory) if body.factory
                              else "전체 현장")
        if body.device is not None:
            r["device_label"] = c.device_names.get(body.device) or body.device
    return r


_REPORT_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,120}$")


def _report_html_path(report_id: str) -> Path:
    # 보고서 id는 서버가 만든 [영숫자_-] 형태만 허용 — 경로 조작 차단
    if not _REPORT_ID_RE.match(report_id):
        raise HTTPException(status_code=400, detail="잘못된 보고서 ID입니다")
    html_path = Path(REPORTS_DIR) / f"{report_id}.html"
    if not html_path.is_file():
        raise HTTPException(status_code=404, detail="해당 보고서를 찾을 수 없습니다")
    return html_path


@app.get("/api/report/{report_id}/html")
def api_report_html(report_id: str):
    """채팅에서 만든 보고서 미리보기·HTML 다운로드용 (자체 포함 HTML)."""
    return Response(content=_report_html_path(report_id).read_bytes(),
                    media_type="text/html; charset=utf-8")


@app.get("/api/report/{report_id}/pdf")
def api_report_pdf(report_id: str):
    html_path = _report_html_path(report_id)
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise HTTPException(status_code=501,
            detail="서버에 PDF 변환 엔진(playwright)이 설치되어 있지 않습니다")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(html_path.resolve().as_uri())
            pdf_bytes = page.pdf(format="A4", print_background=True,
                                 margin={"top": "14mm", "bottom": "14mm",
                                         "left": "10mm", "right": "10mm"})
        finally:
            browser.close()
    return Response(content=pdf_bytes, media_type="application/pdf",
                    headers={"Content-Disposition":
                             f'attachment; filename="{report_id}.pdf"'})
