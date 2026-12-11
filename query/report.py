"""Deterministic report generation from a data snapshot.

수치는 전부 결정적 SQL(단일 스냅샷 버전)로 집계된 facts에서 나오고,
MD/HTML/JSON/차트는 같은 facts를 렌더링한다. LLM 서술은 선택이며
fact_id 참조만 허용 — 임의 숫자는 보고서에 들어가지 않는다.
"""
from __future__ import annotations

import base64
import html as html_mod
import json
import os
import re
import tempfile
import uuid
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

from .catalog import Catalog
from .executor import Executor, QueryError
from .llm import BaseProvider, LLMError
from .llm_cache import JsonCache, cache_key, text_hash
from .service import TZ_ASSUMPTION, _san
from .templates import CAVEAT_OUTAGE
from .fire_incidents import UNVERIFIED
from .catalog import CHANNELS

NARRATIVE_SCHEMA = {
    "type": "object",
    "properties": {"sentences": {
        "type": "array",
        "items": {"type": "object", "properties": {
            "sentence_type": {"type": "string",
                              "enum": ["summary", "highlight", "quality_note"]},
            "sentence": {"type": "string"}},
            "required": ["sentence_type", "sentence"],
            "additionalProperties": False}}},
    "required": ["sentences"], "additionalProperties": False,
}

_BANNED_NARRATIVE = re.compile(r"확정|원인|보장|예방\s*성공|덕분|안전함|문제\s*없")
# 가짜 수치 차단: 아라비아 숫자 + 한글 수사(+단위) 우회 (3-C 검증 지적 1)
_NUMERIC_LIKE = re.compile(
    r"\d|[일이삼사오육칠팔구십백천만억]{1,}\s*(건|개|대|회|번|시간|분|초|일|주|"
    r"mV|℃|도|퍼센트|%)")
# 서술 문장 안의 수치 자리표시자 — {{fact_id}} 형태만 허용(수치는 앱이 채움)
_PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\}\}")


def _fact(fid, name, unit, definition, value, display, scope, period, source,
          version, flags=None):
    return {"fact_id": fid,
            "metric": {"name": name, "unit": unit, "definition": definition},
            "value": value, "display": display, "scope": scope,
            "period": period, "source": source, "mart_version": version,
            "flags": flags or {}}


def _fmt_h(seconds) -> str:
    s = int(seconds or 0)
    return f"{s // 3600}시간 {s % 3600 // 60}분"


def _dev_label(device_names: dict, device_cd: str) -> str:
    """장비 코드를 기업 매핑표(설치 위치명)와 함께 — 센서 코드만으로는
    어떤 장비인지 알 수 없어, 실제 설치 위치명을 항상 같이 보여준다."""
    name = device_names.get(device_cd)
    return f"{name} ({device_cd})" if name else device_cd


# 핵심 지표를 주제별로 묶어 보여준다(실제 보고서 양식 — 뜻 모를 fact_id
# 나열 대신 '가동 현황/화재·경고/온도·배터리/통신 단절'로 구분)
_FACT_CATEGORIES = [
    ("가동 현황", ["coverage_days", "devices_observed"]),
    ("확인된 화재 및 상태 기록", ["fire_episode_total", "fire_obs_total",
                    "warning_obs_total", "manual_obs_total"]),
    ("온도·배터리", ["temp_max", "battery_wavg", "battery_zero"]),
    ("통신 단절", ["outage_device_cum", "outage_intervals",
                "outage_devices", "error7_total"]),
]


def _scope_sql(prefix=""):
    return (f"(? IS NULL OR {prefix}factory_cd = ?) "
            f"AND (? IS NULL OR {prefix}device_cd = ?)")


# 보고서에 넣을 수 있는 추이 차트 (None = 전부)
REPORT_CHARTS = ("fire", "outage", "temp")
REPORT_CHART_LABELS = {"fire": "확인된 화재", "outage": "통신 단절", "temp": "최고온도"}
MAX_REPORT_DAYS = 92

_WEEKLY_LABELS = {"kind": "weekly", "title": "주간 보고서", "unit": "주간",
                  "cur": "금주", "prev": "전주",
                  "definition": "월요일 00:00 ~ 다음 월요일 00:00 [start,end)"}


def _period_labels(n_days: int) -> dict:
    return {"kind": "period",
            "title": "일간 보고서" if n_days == 1 else f"{n_days}일 기간 보고서",
            "unit": "기간", "cur": "이번 기간", "prev": "직전 기간",
            "definition": f"{n_days}개 달력일 00:00 ~ 종료일 다음날 00:00 [start,end)"}


def _hourly_series(ex: Executor, start: datetime, end: datetime, sb) -> list[dict]:
    """하루 이하 기간의 시간대별 시리즈 — 질의 템플릿(T09 등)과 같은 버킷 규칙.
    단절은 구간을 시간 버킷과의 겹침 초로 쪼개 합산, 최고온도는 분 마트 채널 최댓값."""
    greatest = ", ".join(f"temp{c}_max" for c in CHANNELS)
    r = ex.run(f"""
      WITH hours AS (SELECT unnest(generate_series(CAST(? AS TIMESTAMP),
                       CAST(? AS TIMESTAMP) - INTERVAL 1 HOUR, INTERVAL 1 HOUR))
                       AS bucket),
      ep AS (SELECT date_trunc('hour', start_ts) AS bucket, count(*) AS ep_n
             FROM fact_fire_incident
             WHERE classification = 'confirmed_fire'
               AND start_ts >= ? AND start_ts < ? AND {_scope_sql()}
             GROUP BY 1),
      og AS (SELECT h.bucket,
                    coalesce(sum(CASE WHEN c.last_seen_ts IS NOT NULL THEN
                      date_diff('second', greatest(c.last_seen_ts, h.bucket),
                                least(c.next_seen_ts, h.bucket + INTERVAL 1 HOUR))
                      END), 0) AS outage_s
             FROM hours h LEFT JOIN fact_connectivity c
               ON c.kind = 'gap_inferred'
              AND c.next_seen_ts > h.bucket
              AND c.last_seen_ts < h.bucket + INTERVAL 1 HOUR
              AND {_scope_sql('c.')}
             GROUP BY 1),
      tm AS (SELECT date_trunc('hour', minute) AS bucket,
                    max(greatest({greatest})) AS temp_max_c
             FROM fact_sensor_minute
             WHERE minute >= ? AND minute < ? AND {_scope_sql()}
             GROUP BY 1)
      SELECT h.bucket, coalesce(ep.ep_n, 0) AS episode_start_n,
             coalesce(og.outage_s, 0) AS outage_seconds_est, tm.temp_max_c
      FROM hours h LEFT JOIN ep USING (bucket) LEFT JOIN og USING (bucket)
                   LEFT JOIN tm USING (bucket)
      ORDER BY h.bucket""",
      [start, end, start, end] + sb + sb + [start, end] + sb)
    return [dict(zip(r["columns"], row)) for row in r["rows"]]


def _collect_week(ex: Executor, start: datetime, end: datetime,
                  factory, device, hourly: bool = False) -> dict:
    """한 기간의 핵심 수치를 결정적 SQL로 수집 (전부 같은 Executor=같은 버전).
    hourly=True(하루 이하 기간)면 추이 시리즈를 일별 대신 시간대별로 만든다."""
    sb = [factory, factory, device, device]
    d = {}
    ds, de = start.date().isoformat(), end.date().isoformat()

    cov = ex.run(f"""
      SELECT count(DISTINCT date) FILTER (WHERE rx_n > 0) AS days_with_rx,
             count(DISTINCT device_cd) FILTER (WHERE rx_n > 0) AS devices_observed,
             coalesce(sum(rx_n), 0) AS rx_total
      FROM agg_daily WHERE date >= ? AND date < ? AND {_scope_sql()}""",
      [ds, de] + sb)
    d["coverage"] = dict(zip(cov["columns"], cov["rows"][0]))

    d["fire_counts"] = ex.fire_ledger.counts(start, end, factory, device)
    d["fire_registry_version"] = ex.fire_ledger.version
    d["fire_review_complete"] = ex.fire_ledger.verified(start, end, factory, device)
    d["episodes"] = {"fire_episode_n": d["fire_counts"]["confirmed_fire"],
                     "censored_n": 0, "split_n": 0, "open_n": 0}

    ob = ex.run(f"""
      SELECT count(*) FILTER (WHERE item_cd_norm IN ('fire','ESystemFire'))
               AS fire_obs_n,
             count(*) FILTER (WHERE item_cd_norm = 'eSystemWarning') AS warn_obs_n,
             count(*) FILTER (WHERE item_cd_norm IN
                              ('eSystemManualA','eSystemManualB')) AS manual_obs_n
      FROM fact_event_obs
      WHERE reg_dt >= ? AND reg_dt < ? AND {_scope_sql()}""",
      [start, end] + sb)
    d["obs"] = dict(zip(ob["columns"], ob["rows"][0]))

    manual = ex.run(f"""
      SELECT m.device_cd, m.reg_dt, m.item_cd_norm,
             EXISTS (SELECT 1 FROM fact_event_obs f
                     WHERE f.device_cd = m.device_cd AND f.reg_dt = m.reg_dt
                       AND f.item_cd_norm = 'ESystemFire') AS with_fire_mode
      FROM fact_event_obs m
      WHERE m.item_cd_norm IN ('eSystemManualA','eSystemManualB')
        AND m.reg_dt >= ? AND m.reg_dt < ? AND {_scope_sql('m.')}
      ORDER BY m.reg_dt""", [start, end] + sb)
    d["manual_list"] = [dict(zip(manual["columns"], r)) for r in manual["rows"]]

    # 최고온도 + 장비·채널 (분 마트 — 채널 식별, 동률 시 최소 분)
    parts, binds = [], []
    for c in CHANNELS:
        parts.append(f"""
          SELECT m.factory_cd, m.device_cd, '{c}' AS channel, m.max_c,
                 (SELECT min(s.minute) FROM fact_sensor_minute s
                  WHERE s.device_cd = m.device_cd AND s.temp{c}_max = m.max_c
                    AND s.minute >= ? AND s.minute < ?) AS at_minute
          FROM (SELECT factory_cd, device_cd, max(temp{c}_max) AS max_c
                FROM fact_sensor_minute
                WHERE minute >= ? AND minute < ? AND {_scope_sql()}
                GROUP BY 1, 2) m""")
        binds += [start, end, start, end] + sb
    tm = ex.run("SELECT * FROM (" + " UNION ALL ".join(parts) + ") t "
                "WHERE max_c IS NOT NULL "
                "ORDER BY max_c DESC, device_cd, channel LIMIT 5", binds)
    d["temp_top"] = [dict(zip(tm["columns"], r)) for r in tm["rows"]]

    bt = ex.run(f"""
      SELECT round(sum(batt_mv_avg * batt_mv_n)
                   / nullif(sum(batt_mv_n), 0), 1) AS wavg_mv,
             coalesce(sum(batt_mv_n), 0) AS batt_obs_n,
             coalesce(sum(batt_zero_n), 0) AS batt_zero_n
      FROM fact_sensor_minute
      WHERE minute >= ? AND minute < ? AND {_scope_sql()}""",
      [start, end] + sb)
    d["battery"] = dict(zip(bt["columns"], bt["rows"][0]))

    og = ex.run(f"""
      SELECT coalesce(sum(date_diff('second', greatest(last_seen_ts, ?),
                                    least(next_seen_ts, ?))), 0)
               AS outage_device_cum_seconds,
             count(*) AS interval_n,
             count(DISTINCT device_cd) AS affected_devices
      FROM fact_connectivity
      WHERE kind = 'gap_inferred' AND next_seen_ts > ? AND last_seen_ts < ?
        AND {_scope_sql()}""",
      [start, end, start, end] + sb)
    d["outage"] = dict(zip(og["columns"], og["rows"][0]))
    e7 = ex.run(f"""
      SELECT count(*) FROM fact_connectivity
      WHERE kind = 'error_code7' AND last_seen_ts >= ? AND last_seen_ts < ?
        AND {_scope_sql()}""", [start, end] + sb)
    d["error7_n"] = e7["rows"][0][0]

    if hourly:
        d["daily"] = _hourly_series(ex, start, end, sb)
        if d["fire_counts"]["confirmed_fire"] is None:
            for row in d["daily"]:
                row["episode_start_n"] = None
        return d
    daily = ex.run(f"""
      WITH days AS (SELECT CAST(unnest(generate_series(CAST(? AS DATE),
                     CAST(? AS DATE) - INTERVAL 1 DAY, INTERVAL 1 DAY)) AS DATE)
                     AS date)
      SELECT d.date,
             coalesce(e.ep_n, 0) AS episode_start_n,
             coalesce(a.outage_s, 0) AS outage_seconds_est,
             a.temp_max_c
      FROM days d
      LEFT JOIN (SELECT CAST(start_ts AS DATE) AS date, count(*) AS ep_n
                 FROM fact_fire_incident
                 WHERE classification = 'confirmed_fire'
                   AND start_ts >= ? AND start_ts < ? AND {_scope_sql()}
                 GROUP BY 1) e USING (date)
      LEFT JOIN (SELECT date, sum(outage_seconds_est) AS outage_s,
                        max(temp_max_c) AS temp_max_c
                 FROM agg_daily WHERE date >= ? AND date < ? AND {_scope_sql()}
                 GROUP BY 1) a USING (date)
      ORDER BY d.date""",
      [ds, de, start, end] + sb + [ds, de] + sb)
    d["daily"] = [dict(zip(daily["columns"], r)) for r in daily["rows"]]
    if d["fire_counts"]["confirmed_fire"] is None:
        for row in d["daily"]:
            row["episode_start_n"] = None
    return d


def _comparison(cur: dict, prev: dict, cur_partial, prev_partial,
                prev_word: str = "전주") -> list[dict]:
    """이전 기간 비교 — 같은 지표끼리, 커버리지 병기, 0/부분 기간 처리."""
    device_change = (cur["coverage"]["devices_observed"]
                     != prev["coverage"]["devices_observed"])
    out = []
    pairs = [
        ("fire_episode_n", "확인된 화재", "건",
         cur["episodes"]["fire_episode_n"], prev["episodes"]["fire_episode_n"]),
        ("fire_obs_n", "감지·기동 상태 수신", "건",
         cur["obs"]["fire_obs_n"], prev["obs"]["fire_obs_n"]),
        ("outage_device_cum_seconds", "장비 누적 추정 단절", "초",
         cur["outage"]["outage_device_cum_seconds"],
         prev["outage"]["outage_device_cum_seconds"]),
        ("batt_wavg_mv", "배터리 가중평균", "mV",
         cur["battery"]["wavg_mv"], prev["battery"]["wavg_mv"]),
    ]
    for fid, name, unit, c, p in pairs:
        item = {"metric": name, "unit": unit, "current": c, "previous": p,
                "current_coverage_days": cur["coverage"]["days_with_rx"],
                "previous_coverage_days": prev["coverage"]["days_with_rx"],
                "comparable": True, "abs_diff": None, "pct_change": None,
                "notes": []}
        # 계약 §4: 한쪽이 부분 기간이거나 커버리지 0이면 비교 불가(증감률 생략)
        if prev_partial or cur_partial:
            item["comparable"] = False
            item["notes"].append("부분 기간 포함 — 비교 불가(증감률 생략, "
                                 "값·절대 차이만 병기)")
        if device_change:
            item["notes"].append("관측 장비 구성 변화 — 증감을 성능 변화로 "
                                 "단정하지 않음")
        if prev["coverage"]["days_with_rx"] == 0 or c is None or p is None:
            item["comparable"] = False
            item["notes"].append("화재 사건 기록 확인 필요 — 비교 불가" if fid == "fire_episode_n"
                                 and (c is None or p is None)
                                 else f"{prev_word} 데이터 없음 — 비교 불가")
        else:
            item["abs_diff"] = round(c - p, 1)
            if p == 0:
                item["notes"].append(f"증감률 계산 불가({prev_word} 0) — 절대 차이만 표시")
            elif item["comparable"]:
                item["pct_change"] = round((c - p) / p * 100, 1)
        out.append(item)
    return out


def _deterministic_sentences(F: dict) -> list[str]:
    g = lambda fid: F[fid]["display"]
    s = [f"확인된 화재 {g('fire_episode_total')}.",
         f"수동격발 신호 {g('manual_obs_total')}, 경고알람 관측 {g('warning_obs_total')}.",
         f"장비 누적 추정 단절 시간 {g('outage_device_cum')}, 구간 {g('outage_intervals')}, "
         f"영향 장비 {g('outage_devices')}.",
         f"기간 최고온도 {g('temp_max')}.",
         f"EF 배터리 관측 가중평균 {g('battery_wavg')}, BatteryVoltage=0 관측 "
         f"{g('battery_zero')}."]
    return s


# ---- 서술 프롬프트 (고정 문자열 = 매 호출 동일한 앞부분) ----
_NARRATIVE_RULES = (
    "숫자는 절대 직접 쓰지 말고 그 자리에 반드시 {{fact_id}} 자리표시자를 써라 "
    "(예: '확인된 화재는 {{fire_episode_total}}입니다') — 수치는 애플리케이션이 "
    "그대로 채워 넣는다. 자리표시자의 fact_id는 반드시 주어진 facts 목록에 있는 것만 "
    "쓴다. 자리표시자 바로 뒤에 '입니다'·'였습니다'·조사를 붙일 때는 띄어 쓰지 마라. "
    "사고 확정·원인·안전 보장·예방 성공 주장을 하지 마라. 괄호를 이용한 부연 설명·단서·"
    "배경 설명을 덧붙이지 말고, 한 문장당 하나의 핵심만 전달한다.")
PERIOD_NARRATIVE_MAX = 6
NARRATIVE_SYSTEM_PERIOD = (
    "너는 기업 정기(주간·기간) 보고서의 요약 문단을 작성한다. 아래 facts만 근거로 "
    "완결된 한국어 문장 5개를 만든다. facts를 하나씩 나열하지 말고 아래 다섯 주제를 "
    "빠짐없이 주제마다 한 문장으로 묶어라: ① 수신 현황(관측일·장비) ② 화재 신호·"
    "경고알람·수동격발 ③ 최고 온도와 배터리 평균 전압 ④ 추정 통신 단절(누적 시간·"
    "구간·영향 장비) ⑤ 통신장애 관측과 배터리 무전압 관측. ④와 ⑤는 서로 다른 지표이니 "
    "단절을 '통신장애'라고 부르지 마라. "
    "값이 0인 항목들은 '없었습니다'처럼 한데 묶어 짧게 말한다. 문장은 띄어쓰기를 지키고 "
    "마침표로 끝낸다. 지표 이름은 definition의 영문 코드(fire, ESystemFire, "
    "batt_zero, error_code 등)를 쓰지 말고 '화재 신호', '경고알람', '수동격발', "
    "'배터리 무전압 관측', '통신장애' 같은 일반 용어로 써라. " + _NARRATIVE_RULES)
# 서술에 내부 식별자가 섞이면 그 문장은 버린다 (채운 값은 검사하지 않음)
_INTERNAL_NAME_RE = re.compile(r"[A-Za-z]+_[A-Za-z_]+|[eE]System|\bfire\b|error_?code")

# ---- 자리표시자 채움 + 조사 교정 ----
# LLM은 값을 모른 채 조사를 고르므로('{{n}}였습니다' → '1039건였습니다') 앱이 채운
# 값의 마지막 글자 받침으로 조사를 다시 고른다. 판단할 수 없는 끝 글자는 그대로 둔다.
_JOSA_RE = re.compile(r"(이었|였|으로|로(?=\s|[.,]|$|서|는|도|의)|"
                      r"[은는이가을를과와](?=\s|[.,]|$))")
_JOSA_PAIRS = {"이었": ("이었", "였"), "였": ("이었", "였"), "으로": ("으로", "로"),
               "로": ("으로", "로"), "은": ("은", "는"), "는": ("은", "는"),
               "이": ("이", "가"), "가": ("이", "가"), "을": ("을", "를"),
               "를": ("을", "를"), "과": ("과", "와"), "와": ("과", "와")}
_COPULA_SPACE_RE = re.compile(r"(\{\{\w+\}\})\s+(입니다|이었|였|이며|이고|였고|였으며)")


_UNIT_SUFFIXES = ("시간", "mV", "건", "개", "대", "일", "분", "초", "회", "℃", "%")
# 값 바로 뒤에 붙여 쓰는 말 (조사·서술어·단위) — 이 밖의 말이면 값 뒤를 띄운다
_ATTACHED_AFTER_VALUE = (
    r"(?:입니|이었|였|이며|이고|이므|이나|이라|이다|에서|에게|에|의|만|씩|까지|부터|보다|"
    r"도|으로|로|은|는|이|가|을|를|과|와|나|간|째|가량|및|"
    r"시간|건|개|대|일|분|초|회)")


def _strip_trailing_paren(t: str) -> str:
    """끝의 괄호 묶음을 중첩까지 맞춰 떼어낸다 ('24.0℃ (예시 매장 (EF_…) A2)' → '24.0℃')."""
    t = t.rstrip()
    if not t or t[-1] not in ")）":
        return t
    depth = 0
    for i in range(len(t) - 1, -1, -1):
        if t[i] in ")）":
            depth += 1
        elif t[i] in "(（":
            depth -= 1
            if depth == 0:
                return t[:i].rstrip()
    return t


def _final_sound(text: str):
    """마지막으로 읽히는 소리의 받침: None(받침 없음)·"ㄹ"·"other"(그 외 받침)·
    "?"(판단 불가). 숫자·단위 기호는 한국어 읽기로 판단한다."""
    t = _strip_trailing_paren(str(text)).rstrip(" .")
    if not t:
        return "?"
    ch = t[-1]
    if "가" <= ch <= "힣":
        jong = (ord(ch) - 0xAC00) % 28
        return None if jong == 0 else ("ㄹ" if jong == 8 else "other")
    if ch.isdigit():
        # 0으로 끝나면 십·백·천·만(모두 받침), 그 외 일의 자리 읽기
        return {"1": "ㄹ", "7": "ㄹ", "8": "ㄹ", "3": "other", "6": "other",
                "0": "other"}.get(ch)
    return {"%": None, "℃": None, "V": None}.get(ch, "?")   # 퍼센트·도·(밀리)볼트


def fill_placeholders(raw: str, F: dict) -> str:
    """{{fact_id}}를 display 값으로 채우고 바로 뒤 조사를 받침에 맞게 고친다."""
    raw = _COPULA_SPACE_RE.sub(r"\1\2", raw)
    out, pos = [], 0
    for m in _PLACEHOLDER_RE.finditer(raw):
        out.append(raw[pos:m.start()])
        val = str(F[m.group(1)]["display"])
        out.append(val)
        pos = m.end()
        # LLM이 값 뒤에 단위를 또 붙인 경우('{{n}}개' → '141개개') 중복 단위를 버린다
        for unit in _UNIT_SUFFIXES:
            # 붙여 쓴 경우('{{n}}개')와 띄어 쓴 경우('{{n}} 건으로') 모두 — 단, 뒤가
            # 다른 낱말로 이어지면('{{n}} 건수') 단위가 아니라 낱말이라 두고 간다
            d = (re.compile(r"\s*" + re.escape(unit) + r"(?=$|[^가-힣]|"
                            + _ATTACHED_AFTER_VALUE + ")").match(raw, pos)
                 if val.endswith(unit) else None)
            if d:
                pos = d.end()
                break
        j = _JOSA_RE.match(raw, pos)
        snd = _final_sound(val)
        if j and snd != "?":
            with_b, without_b = _JOSA_PAIRS[j.group(1)]
            if j.group(1) in ("으로", "로"):
                pick = without_b if snd in (None, "ㄹ") else with_b
            else:
                pick = without_b if snd is None else with_b
            out.append(pick)
            pos = j.end()
    out.append(raw[pos:])
    return "".join(out)


def _llm_sentences(provider: BaseProvider, F: dict, fallback=None, *,
                   system: str | None = None,
                   max_sentences: int | None = None,
                   cache_dir=None) -> tuple[list[str], str]:
    """LLM 서술 — 완결된 한국어 문장을 받되, 모든 수치는 {{fact_id}} 자리표시자로만
    쓰게 하고 실제 값은 앱이 채워 넣는다(임의 숫자·없는 근거·금지 주장은 폐기).
    system: 용도별 프롬프트(기본 = 정기 보고서). max_sentences: 초과분은 버린다.
    cache_dir: 주면 같은 facts·프롬프트·모델의 LLM 응답을 재사용(차트만 바꿔
    다시 만들 때 토큰 0). 검증·채움은 캐시 적중 때도 매번 다시 한다."""
    # 입력 최소화: 빈 flags는 보내지 않는다
    facts_brief = []
    for k, v in F.items():
        item = {"fact_id": k, "display": v["display"],
                "definition": v["metric"]["definition"]}
        if v.get("flags"):
            item["flags"] = v["flags"]
        facts_brief.append(item)
    system = system or NARRATIVE_SYSTEM_PERIOD
    user = json.dumps(facts_brief, ensure_ascii=False)
    cache = JsonCache(Path(cache_dir) / ".narrative_cache" if cache_dir else None)
    ckey = cache_key(system=text_hash(system), user=user, provider=provider.name,
                     model=provider.model,
                     effort=getattr(provider, "reasoning_effort", None))
    out = cache.get(ckey)
    cached = out is not None
    if not cached:
        try:
            out = provider.complete_structured(system, user, NARRATIVE_SCHEMA)
        except LLMError:
            return (fallback or _deterministic_sentences)(F), "llm_failed_fallback"
    order = {"summary": 0, "highlight": 1, "quality_note": 2}
    sents = []
    for s in sorted(out.get("sentences", []),
                     key=lambda s: order.get(s.get("sentence_type"), 9)):
        raw = s.get("sentence", "")
        # MD에서도 마크업 주입이 불가능하도록 먼저 꺾쇠 치환 (지적 2)
        raw = raw.replace("<", "〈").replace(">", "〉")
        ids = _PLACEHOLDER_RE.findall(raw)
        if not ids or any(i not in F for i in ids):
            continue   # 자리표시자 없음(무근거) 또는 없는 fact 참조 → 폐기
        residual = _PLACEHOLDER_RE.sub("", raw)
        if (_NUMERIC_LIKE.search(residual) or _BANNED_NARRATIVE.search(residual)
                or _INTERNAL_NAME_RE.search(residual)):
            continue   # 자리표시자 밖 임의 숫자(한글 수사 포함)·금지 주장 → 폐기
        # 괄호 부연 설명 제거는 LLM이 쓴 부분에만 — 채운 값 안의 괄호(장비명 등)는 보존
        raw = re.sub(r"[\(（][^)）{}]*[\)）]", "", raw)
        # 띄어쓰기가 빠진 응답 보정: 수치 앞은 항상 띄우고('화재 신호는{{n}}' →
        # '화재 신호는 {{n}}'), 수치 뒤는 조사·서술어가 아닌 말이면 띄운다('{{n}}발생')
        raw = re.sub(r"([가-힣,])\{\{", r"\1 {{", raw)
        raw = re.sub(r"\}\}(?!" + _ATTACHED_AFTER_VALUE + r")(?=[가-힣])", "}} ", raw)
        filled = fill_placeholders(raw, F)
        filled = re.sub(r"\s{2,}", " ", filled).strip()
        # 괄호를 뗀 자리에 남는 '1일 .'·'3건 ,' 같은 문장부호 앞 공백 제거
        filled = re.sub(r"\s+([.,!?])", r"\1", filled)
        if filled and filled[-1] not in ".!?":
            filled += "."
        sents.append(filled)
        if max_sentences and len(sents) >= max_sentences:
            break
    if not sents:
        return (fallback or _deterministic_sentences)(F), "llm_failed_fallback"
    if not cached:
        cache.put(ckey, out)   # 쓸 만한 문장이 나온 응답만 저장
    return sents, ("llm_cached" if cached else "llm")


def weekly_report(week_start, now: datetime, marts_dir="data_out",
                  factory: str | None = None, device: str | None = None,
                  out_dir="query_out/reports", make_charts: bool = True,
                  llm_narrative: bool = False, provider: BaseProvider | None = None,
                  ) -> dict:
    report_id = (f"wk_{week_start.isoformat() if isinstance(week_start, date) else 'last'}"
                 f"_{datetime.now().strftime('%Y%m%dT%H%M%S')}_{uuid.uuid4().hex[:6]}")
    meta = {"status": None, "report_id": report_id, "kind": "weekly",
            "now_used": now.isoformat(sep=" "),
            "timezone_assumption": TZ_ASSUMPTION, "scope": {
                "factory_cd": factory, "device_cd": device},
            "caveats": [], "paths": {}, "narrative_source": "deterministic"}
    # 기간 확정: 월요일 00:00 ~ +7일 [start, end)
    if week_start == "last":
        from .timeparse import parse_period
        p = parse_period("지난주", now)
        start, end = p.start, p.end
    else:
        ws = week_start
        if ws.weekday() != 0:
            adj = ws - timedelta(days=ws.weekday())
            meta["caveats"].append(
                f"--week {ws}는 월요일이 아니라 해당 주 월요일({adj})로 정규화했습니다")
            ws = adj
        start = datetime.combine(ws, dtime.min)
        end = start + timedelta(days=7)
    return _build_report(meta, start, end, _WEEKLY_LABELS, marts_dir, factory,
                         device, out_dir, make_charts, None, llm_narrative,
                         provider)


def resolve_report_period(now: datetime, days: int | None = None,
                          start: date | None = None,
                          end: date | None = None) -> tuple[datetime, datetime]:
    """보고서 기간 확정 → [start, end) datetime.
    - days=N: 기준 시각(now)의 날짜를 포함한 최근 N개 달력일 ('최근 N일' 질의와 동일)
    - start/end: 명시 날짜 (양끝 포함, end 생략 시 start 하루)"""
    if (days is None) == (start is None):
        raise QueryError("invalid_period",
                         "기간은 days(최근 N일) 또는 start(시작일) 중 하나만 지정하세요")
    if days is not None:
        if days < 1:
            raise QueryError("invalid_period", f"최근 {days}일은 해석할 수 없습니다")
        today = datetime.combine(now.date(), dtime.min)
        s, e = today - timedelta(days=days - 1), today + timedelta(days=1)
    else:
        last = end or start
        if last < start:
            raise QueryError("invalid_period",
                             f"종료일({last})이 시작일({start})보다 앞섭니다")
        s = datetime.combine(start, dtime.min)
        e = datetime.combine(last, dtime.min) + timedelta(days=1)
    if (e - s).days > MAX_REPORT_DAYS:
        raise QueryError("invalid_period",
                         f"보고서 기간은 최대 {MAX_REPORT_DAYS}일입니다")
    return s, e


def period_report(now: datetime, *, days: int | None = None,
                  start: date | None = None, end: date | None = None,
                  marts_dir="data_out", factory: str | None = None,
                  device: str | None = None, out_dir="query_out/reports",
                  charts: list[str] | None = None, make_charts: bool = True,
                  llm_narrative: bool = False,
                  provider: BaseProvider | None = None) -> dict:
    """임의 기간 보고서 — 최근 N일(1·7·14 등) 또는 명시 날짜 범위.
    직전 같은 길이 기간과 비교하고, 하루 이하면 추이 차트를 시간대별로 그린다.
    charts: REPORT_CHARTS의 부분집합 (None = 전부, [] = 차트 없음)."""
    tag = f"d{days}" if days is not None else (start.isoformat() if start else "x")
    report_id = (f"pr_{tag}_{datetime.now().strftime('%Y%m%dT%H%M%S')}"
                 f"_{uuid.uuid4().hex[:6]}")
    meta = {"status": None, "report_id": report_id, "kind": "period",
            "now_used": now.isoformat(sep=" "),
            "timezone_assumption": TZ_ASSUMPTION, "scope": {
                "factory_cd": factory, "device_cd": device},
            "caveats": [], "paths": {}, "narrative_source": "deterministic"}
    try:
        s, e = resolve_report_period(now, days, start, end)
        if charts is not None:
            bad = [c for c in charts if c not in REPORT_CHARTS]
            if bad:
                raise QueryError("invalid_param",
                                 f"알 수 없는 차트: {', '.join(bad)} "
                                 f"(가능: {', '.join(REPORT_CHARTS)})")
            charts = [c for c in REPORT_CHARTS if c in charts]   # 순서 고정·중복 제거
    except QueryError as ex_:
        meta.update(status="error", error={"code": ex_.code, "message": str(ex_)})
        return _san(meta)
    return _build_report(meta, s, e, _period_labels((e - s).days), marts_dir,
                         factory, device, out_dir, make_charts, charts,
                         llm_narrative, provider)


def build_facts(cur: dict, cat: Catalog, start: datetime, end: datetime,
                avail_s: datetime, avail_e: datetime, partial: bool,
                factory, device, version, unit: str) -> dict:
    """한 기간의 핵심 수치(_collect_week 결과) → facts. 기간 보고서와 채팅 종합
    현황이 같은 함수를 써서 숫자가 항상 일치한다."""
    # ---- facts 조립 ----
    period_d = {"start": str(start), "end": str(end)}
    scope_d = {"factory_cd": factory, "device_cd": device, "channel": None}
    v = version
    F = {}

    def add(fid, name, unit, definition, value, display, source,
            flags=None):
        F[fid] = _fact(fid, name, unit, definition, value, display,
                       scope_d, period_d, source, v, flags)

    wd = max(0, (min(end, avail_e) - max(start, avail_s)).days)
    silent = max(0, wd - cur["coverage"]["days_with_rx"])
    add("coverage_days", "관측일수", "일",
        f"{unit} 중 수신이 1건 이상 있던 날 수",
        cur["coverage"]["days_with_rx"],
        f"{cur['coverage']['days_with_rx']}일 (가용 {wd}일 중, 무수신 {silent}일)",
        {"query_ref": "agg_daily/coverage", "params": {}},
        {"partial_period": partial})
    add("devices_observed", "관측 장비 수", "대", f"{unit} 중 수신이 있던 장비 수",
        cur["coverage"]["devices_observed"],
        f"{cur['coverage']['devices_observed']}대",
        {"query_ref": "agg_daily/coverage", "params": {}})
    for fid, kind, label in (("fire_episode_total", "confirmed_fire", "확인된 화재"),):
        value = cur["fire_counts"][kind]
        add(fid, label, "건", "확인된 사건 ID당 1건. 센서 상태 전환과 반복 전송은 제외",
            value, "없음 (0건)" if value == 0 else f"{value}건",
            {"query_ref": "fire_incidents.json", "params": {},
             "version": cur["fire_registry_version"]},
            {"review_complete": cur["fire_review_complete"],
             "uncertainty": ["제공 자료에서 확인된 사건 기록 수입니다. 센서 상태·테스트는 제외합니다."]})
    add("fire_obs_total", "감지·기동 상태 수신 기록", "건",
        "fire·ESystemFire=1 수신 기록 수 (화재 사건 수 아님, 반복 전송 포함)",
        cur["obs"]["fire_obs_n"], f"{cur['obs']['fire_obs_n']}건",
        {"query_ref": "fact_event_obs", "params": {}})
    add("warning_obs_total", "경고알람 관측", "건", "eSystemWarning=1 관측 수",
        cur["obs"]["warn_obs_n"], f"{cur['obs']['warn_obs_n']}건",
        {"query_ref": "fact_event_obs", "params": {}})
    add("manual_obs_total", "수동격발 신호 관측", "건",
        "eSystemManualA/B=1 관측 수 (동시 화재모드는 별개 사고 2건 아님)",
        cur["obs"]["manual_obs_n"], f"{cur['obs']['manual_obs_n']}건",
        {"query_ref": "fact_event_obs", "params": {}})
    top = cur["temp_top"][0] if cur["temp_top"] else None
    add("temp_max", "기간 최고온도", "℃",
        "분 마트 채널별 최댓값 기준 (동률 시 최초 발생 분)",
        top and top["max_c"],
        (f"{top['max_c']}℃ ({_dev_label(cat.device_names, top['device_cd'])} "
         f"{top['channel']} 채널, {top['at_minute']})") if top else "관측 없음",
        {"query_ref": "fact_sensor_minute/channel-max", "params": {}})
    bt = cur["battery"]
    add("battery_wavg", "배터리 관측 가중평균", "mV",
        "Σ(분평균×관측수)/Σ관측수 — 분 평균의 단순 평균 아님",
        bt["wavg_mv"], f"{bt['wavg_mv']}mV" if bt["wavg_mv"] is not None
        else "관측 없음",
        {"query_ref": "fact_sensor_minute/weighted", "params": {}})
    add("battery_zero", "BatteryVoltage=0 관측", "건",
        "분 마트 batt_zero_n 합 — 의미 미확정(기업 확인 대기)",
        bt["batt_zero_n"], f"{bt['batt_zero_n']}건",
        {"query_ref": "fact_sensor_minute/batt_zero_n", "params": {}})
    og = cur["outage"]
    add("outage_device_cum", "장비 누적 추정 단절 시간", "초",
        "장비별 추정 단절(클립)의 합 — 현장 전체 중단시간이 아님, 상한 추정",
        og["outage_device_cum_seconds"],
        _fmt_h(og["outage_device_cum_seconds"]),
        {"query_ref": "fact_connectivity/clip-sum", "params": {}})
    add("outage_intervals", "추정 단절 구간 수", "개", f"{unit}과 겹친 구간 수",
        og["interval_n"], f"{og['interval_n']}개",
        {"query_ref": "fact_connectivity", "params": {}})
    add("outage_devices", "단절 영향 장비 수", "대",
        "구간 수와 별개 지표", og["affected_devices"],
        f"{og['affected_devices']}대",
        {"query_ref": "fact_connectivity", "params": {}})
    add("error7_total", "통신장애(error_code=7) 관측", "건",
        "시점 관측 — 지속시간 불명", cur["error7_n"], f"{cur['error7_n']}건",
        {"query_ref": "fact_connectivity/error_code7", "params": {}})
    return F


def _build_report(meta: dict, start: datetime, end: datetime, L: dict,
                  marts_dir, factory, device, out_dir, make_charts: bool,
                  charts: list[str] | None, llm_narrative: bool,
                  provider: BaseProvider | None) -> dict:
    """주간·기간 보고서 공통 본체. L = 라벨(제목·이번/이전 기간 명칭)."""
    span = end - start
    hourly = span <= timedelta(days=1)
    prev_start, prev_end = start - span, start
    unit, prev_word = L["unit"], L["prev"]
    meta["labels"] = {k: L[k] for k in ("title", "unit", "cur", "prev")}
    meta["granularity"] = "hour" if hourly else "day"
    meta["charts_requested"] = list(REPORT_CHARTS) if charts is None else charts
    meta["period"] = {"start": start.isoformat(sep=" "),
                      "end": end.isoformat(sep=" "), "end_exclusive": True,
                      "definition": L["definition"]}

    report_id = meta["report_id"]
    ex = None
    try:
        cat = Catalog.from_marts_dir(marts_dir)
        if factory and factory not in cat.factories:
            raise QueryError("invalid_param", f"알 수 없는 현장 코드: {factory}")
        if device and device not in cat.devices:
            raise QueryError("invalid_param", f"알 수 없는 장비 코드: {device}")
        if device and factory and cat.device_factory[device] != factory:
            raise QueryError("invalid_param",
                             f"{device}의 소속({cat.device_factory[device]})과 "
                             f"--factory {factory}가 다릅니다")
        meta["scope"]["label"] = (
            _dev_label(cat.device_names, device) if device
            else cat.factory_label(factory) if factory else "전체 현장")
        ex = Executor(marts_dir)
        meta["mart_version"], meta["mart_mode"] = ex.version, ex.mode
        mn, mx = ex.data_available_range()
        avail_s = datetime.combine(mn, dtime.min)
        avail_e = datetime.combine(mx, dtime.min) + timedelta(days=1)
        meta["data_available_range"] = {"start": str(avail_s), "end": str(avail_e)}
        if end <= avail_s or start >= avail_e:
            meta.update(status="no_data")
            meta["caveats"].append(f"요청 {unit}이 데이터 가용 범위와 겹치지 않습니다")
            return _san(meta)
        partial = start < avail_s or end > avail_e
        prev_partial = prev_start < avail_s or prev_end > avail_e
        prev_nodata = prev_end <= avail_s or prev_start >= avail_e
        if partial:
            meta["caveats"].append(f"요청 {unit} 일부만 데이터가 있습니다 (부분 기간)")
        meta["partial_period"] = partial
        cur = _collect_week(ex, start, end, factory, device, hourly)
        meta["caveats"] += [
            "데이터 가용 범위의 min/max 사이 전 기간 관측을 보장하지 않습니다",
            "수신 기록이 없는 날과 '이벤트 0건'은 다른 상태입니다",
            CAVEAT_OUTAGE,
            UNVERIFIED if cur["fire_counts"]["confirmed_fire"] is None else "확인 근거가 있는 실제 화재 사건만 집계하며, 테스트와 감지·기동 상태 횟수는 제외합니다"]

        prev = None if prev_nodata else _collect_week(
            ex, prev_start, prev_end, factory, device, hourly)

        F = build_facts(cur, cat, start, end, avail_s, avail_e, partial,
                        factory, device, meta["mart_version"], unit)

        comparisons = [] if prev is None else _comparison(
            cur, prev, partial, prev_partial, prev_word)
        if prev is None:
            meta["caveats"].append(
                f"{prev_word} 데이터가 가용 범위 밖 — {prev_word} 비교 생략")

        if llm_narrative and provider is not None:
            sentences, src = _llm_sentences(provider, F, cache_dir=out_dir,
                                            max_sentences=PERIOD_NARRATIVE_MAX)
        else:
            sentences, src = _deterministic_sentences(F), "deterministic"
        meta["narrative_source"] = src

        # ---- 렌더링 (임시 디렉터리 → 이동: 실패 시 기존 보고서 무손상) ----
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        payload = {**meta, "facts": F, "comparisons": comparisons,
                   "daily": cur["daily"], "manual_list": cur["manual_list"],
                   "temp_top": cur["temp_top"], "narrative": sentences,
                   "status": "ok"}
        with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
            tmpd = Path(tmp)
            chart_paths = {}
            if make_charts and cur["daily"] and (charts is None or charts):
                chart_paths = _render_report_charts(payload, tmpd, charts)
            md = _render_md(payload, chart_paths, cat.device_names)
            html = _render_html(payload, chart_paths, tmpd, cat.device_names)
            (tmpd / f"{report_id}.json").write_text(
                json.dumps(_san(payload), ensure_ascii=False, indent=2,
                           allow_nan=False), encoding="utf-8")
            (tmpd / f"{report_id}.md").write_text(md, encoding="utf-8")
            (tmpd / f"{report_id}.html").write_text(html, encoding="utf-8")
            for name in list(tmpd.iterdir()):
                os.replace(name, out_dir / name.name)
        meta["paths"] = {"json": str(out_dir / f"{report_id}.json"),
                         "md": str(out_dir / f"{report_id}.md"),
                         "html": str(out_dir / f"{report_id}.html"),
                         "charts": {k: str(out_dir / Path(p).name)
                                    for k, p in chart_paths.items()}}
        meta["status"] = "ok"
        meta["facts"] = F
        meta["comparisons"] = comparisons
        meta["narrative"] = sentences
        return _san(meta)
    except QueryError as e:
        meta.update(status="error", error={"code": e.code, "message": str(e)})
        return _san(meta)
    except Exception as e:   # 렌더링 등 예기치 못한 실패 — 기존 보고서 무손상
        meta.update(status="error", error={
            "code": "error", "message": f"{type(e).__name__}: {e} "
            "(생성 실패 — 기존 보고서는 보존됨)"})
        return _san(meta)
    finally:
        if ex is not None:
            ex.close()


def _render_report_charts(payload: dict, tmpd: Path,
                          selected: list[str] | None = None) -> dict:
    """기존 charts 모듈 재사용 — 입력은 facts와 같은 추이 시리즈.
    selected: 그릴 차트(REPORT_CHARTS 부분집합, None = 전부).
    하루 이하 기간(granularity=hour)이면 시간대별 버킷으로 그린다."""
    from . import charts as ch
    rid = payload["report_id"]
    hourly = payload.get("granularity") == "hour"
    lb = payload.get("labels") or {}
    base = {"timezone_assumption": payload["timezone_assumption"],
            "requested_period": {"label": f"{payload['period']['start'][:10]} "
                                          f"{lb.get('unit', '주간')}",
                                 "start": payload["period"]["start"],
                                 "end": payload["period"]["end"]},
            "resolved": {"factory_cd": payload["scope"]["factory_cd"],
                         "device_cd": payload["scope"]["device_cd"],
                         "channels": []},
            "truncated": False, "downsampled": None}
    if hourly:
        base["resolution"] = "hour"
    unit_word = "시간대별" if hourly else "일별"
    specs = {
        "fire": ("fire_daily", "bar", "fire_episode_daily",
                 f"{unit_word} 확인된 화재", "fire"),
        "outage": ("outage_daily", "bar", "outage_daily",
                   f"{unit_word} 추정 단절 시간", "outage"),
        "temp": ("temp_daily", "line", "temp_max_daily",
                 f"{unit_word} 최고온도", "temp"),
    }
    out = {}
    rows = payload["daily"]
    for key in REPORT_CHARTS:
        if key == "fire" and payload["facts"]["fire_episode_total"]["value"] is None:
            continue
        if selected is not None and key not in selected:
            continue
        out_key, kind, tid, intent, suffix = specs[key]
        path = tmpd / f"{rid}_{suffix}.png"
        ch.render(kind, tid, {**base, "intent": intent, "rows": rows}, path)
        out[out_key] = str(path)
    return out


def _period_days(period: dict) -> str:
    """[start, end) → '2030-01-08 ~ 2030-01-14' (끝 = 마지막 포함일)."""
    s = datetime.fromisoformat(str(period["start"])[:19])
    e = datetime.fromisoformat(str(period["end"])[:19]) - timedelta(microseconds=1)
    return (f"{s.date()}" if s.date() == e.date() else f"{s.date()} ~ {e.date()}")


def _render_md(p: dict, charts: dict, device_names: dict) -> str:
    F = p["facts"]
    lb = p.get("labels") or {"title": "주간 보고서", "unit": "주간",
                             "cur": "금주", "prev": "전주"}
    L = [f"# {lb['title']} ({_period_days(p['period'])})",
         f"- 범위: {p['scope'].get('label') or p['scope']['factory_cd'] or '전체 현장'}"
         + (f" / {p['scope']['device_cd']}" if p['scope']['device_cd']
            and not p['scope'].get('label') else ""),
         f"- 마트 버전: {p['mart_version']} ({p['mart_mode']})",
         f"- 기준 시각: {p['now_used']} / {p['timezone_assumption']}", ""]
    if p.get("partial_period"):
        L.append(f"> ⚠ **부분 기간** — 요청 {lb['unit']} 일부만 데이터가 있습니다.\n")
    L.append("## 요약")
    for s in p["narrative"]:
        L.append(f"- {s}")
    L.append("\n## 지표 (근거 fact_id 포함)")
    L.append("| fact_id | 지표 | 값 | 정의 |")
    L.append("|---|---|---|---|")
    for fid, f in F.items():
        unc = "; ".join(f["flags"].get("uncertainty", []))
        L.append(f"| {fid} | {f['metric']['name']} | {f['display']}"
                 f"{(' (' + unc + ')') if unc else ''} | "
                 f"{f['metric']['definition']} |")
    if p["comparisons"]:
        cw, pw = lb["cur"], lb["prev"]
        L.append(f"\n## {pw} 비교")
        L.append(f"| 지표 | {cw} | {pw} | {cw} 관측일 | {pw} 관측일 | 절대차 | 증감률 | 비고 |")
        L.append("|---|---|---|---|---|---|---|---|")
        for c in p["comparisons"]:
            pct = f"{c['pct_change']}%" if c["pct_change"] is not None else "—"
            L.append(f"| {c['metric']} ({c['unit']}) | {c['current']} | "
                     f"{c['previous']} | {c['current_coverage_days']} | "
                     f"{c['previous_coverage_days']} | "
                     f"{c['abs_diff'] if c['abs_diff'] is not None else '—'}"
                     f" | {pct if c['comparable'] else '비교 불가'} | "
                     f"{'; '.join(c['notes']) or '-'} |")
    if p["manual_list"]:
        L.append("\n## 수동격발 신호 목록")
        for m in p["manual_list"]:
            L.append(f"- {m['reg_dt']} {_dev_label(device_names, m['device_cd'])} "
                     f"{m['item_cd_norm']}"
                     + (" (동시 화재모드 신호 — 별개 사고 2건 아님)"
                        if m["with_fire_mode"] else ""))
    if p["temp_top"]:
        L.append("\n## 최고온도 상위")
        for t in p["temp_top"]:
            L.append(f"- {_dev_label(device_names, t['device_cd'])} {t['channel']}: "
                     f"{t['max_c']}℃ ({t['at_minute']})")
    L.append("\n## 데이터 품질·불확실성")
    for c in p["caveats"]:
        L.append(f"- {c}")
    L.append("- 기업 확인 대기: BatteryVoltage=0 의미, 시간대(KST 가정), "
             "단절 기준 (DECISIONS D8~D11)")
    if charts:
        L.append("\n## 차트")
        for k, path in charts.items():
            L.append(f"- {k}: {Path(path).name}")
    return "\n".join(L)


# 보고서 공통 스타일 — 주간·기간 보고서와 질의 보고서(query_report)가 같은 양식을 쓴다
REPORT_CSS = """:root {
  --line:#c7ccd1; --line-strong:#8a9099;
  --navy:#1f3a5f; --head-bg:#eef1f4; --zebra:#f7f8fa; --note-bg:#f4f6f8;
}
* { box-sizing:border-box; }
body {
  font-family:'Malgun Gothic','Noto Sans CJK KR',sans-serif; color:#000; max-width:880px;
  margin:0 auto; padding:0 28px 40px; line-height:1.65; font-size:10pt;
}
header.doc { border-bottom:3px solid var(--navy); padding:34px 0 18px; margin-bottom:26px; }
header.doc .eyebrow {
  font-size:10pt; font-weight:700; letter-spacing:.08em; color:#000;
  text-transform:uppercase; margin:0 0 8px;
}
header.doc h1 { font-size:25px; margin:0 0 16px; letter-spacing:-0.01em; color:#000; }
.meta-grid {
  display:grid; grid-template-columns:auto 1fr; gap:4px 14px;
  font-size:10pt; color:#000; max-width:560px;
}
.meta-grid dt { font-weight:700; color:#000; }
.meta-grid dd { margin:0; }
.notice {
  border:1px solid var(--line-strong);
  background:var(--note-bg); padding:10px 14px; font-size:10pt; margin:18px 0 0;
}
section { margin-bottom:30px; }
h2 {
  font-size:17px; border-bottom:1px solid var(--line); padding-bottom:8px;
  margin:0 0 14px; color:#000;
}
h3 {
  font-size:10pt; font-weight:700; color:#000; margin:18px 0 8px;
}
h3:first-child { margin-top:0; }
ul.narrative { margin:0; padding-left:1.3em; }
ul.narrative li { margin-bottom:7px; font-size:10pt; }
.twrap { overflow-x:auto; }
table { border-collapse:collapse; width:100%; font-size:10pt; }
table caption { caption-side:bottom; }
td, th {
  border:1px solid var(--line-strong); padding:7px 10px; text-align:left;
  vertical-align:top; color:#000;
}
th { background:var(--head-bg); font-weight:700; }
td.num, th.num { text-align:right; font-variant-numeric:tabular-nums; }
tbody tr:nth-child(even) { background:var(--zebra); }
table.compare { font-size:10pt; table-layout:fixed; }
table.compare th { white-space:nowrap; padding:7px 5px; }
table.compare td { padding:7px 5px; }
table.compare th:last-child, table.compare td:last-child { width:30%; white-space:normal; }
figure { margin:0 0 20px; border:1px solid var(--line); padding:8px; }
figure img { display:block; max-width:100%; }
ul.plain { margin:0; padding-left:1.3em; font-size:10pt; color:#000; }
ul.plain li { margin-bottom:5px; }
footer.doc {
  border-top:1px solid var(--line); margin-top:36px; padding-top:12px;
  font-size:10pt; color:#000;
}
@page { size:A4; margin:16mm; }
@media print {
  body { max-width:none; padding:0; }
  tr, figure { break-inside:avoid; }
  h2 { break-after:avoid; }
}
@media (max-width:480px) {
  body { padding:0 14px 28px; font-size:9.5pt; }
  header.doc { padding:22px 0 14px; margin-bottom:18px; }
  header.doc h1 { font-size:19px; }
  .meta-grid { grid-template-columns:1fr; gap:2px 0; font-size:9pt; }
  h2 { font-size:15px; }
  table, table.compare { font-size:9pt; }
  td, th { padding:5px 7px; }
  table.compare th, table.compare td { padding:5px 4px; white-space:normal; }
  table.compare th:last-child, table.compare td:last-child { width:auto; }
}
"""


def _render_html(p: dict, charts: dict, tmpd: Path, device_names: dict) -> str:
    """자체 포함 HTML — 외부 CDN·스크립트 없음, 텍스트 전부 escape.
    표·차트는 셀/격자선이 또렷하게, 색은 단색(그라데이션 없음)만 쓴다.
    장비는 기업 매핑표 설치 위치명을 병기해 코드만으로 남지 않게 한다."""
    e = html_mod.escape
    F = p["facts"]
    lb = p.get("labels") or {"title": "주간 보고서", "unit": "주간",
                             "cur": "금주", "prev": "전주"}
    sec_no = 3   # 1=요약, 2=핵심 지표는 고정 — 그 뒤부터는 실제 렌더되는 섹션만 센다

    def next_no():
        nonlocal sec_no
        n = sec_no
        sec_no += 1
        return n

    cat_tables = ""
    for cat_name, fids in _FACT_CATEGORIES:
        present = [fid for fid in fids if fid in F]
        if not present:
            continue
        body = "".join(
            f"<tr><td>{e(F[fid]['metric']['name'])}</td>"
            f"<td class=\"num\">{e(str(F[fid]['display']))}</td>"
            f"<td>{e(F[fid]['metric']['definition'])}</td></tr>"
            for fid in present)
        cat_tables += (
            f'<h3>{e(cat_name)}</h3><div class="twrap"><table>'
            f'<tr><th>지표</th><th class="num">값</th><th>설명</th></tr>'
            f"{body}</table></div>")

    narrative = "".join(f"<li>{e(s)}</li>" for s in p["narrative"])
    caveats = "".join(f"<li>{e(c)}</li>" for c in p["caveats"])

    top_section = ""
    if p["temp_top"]:
        top_rows = "".join(
            f"<tr><td>{e(_dev_label(device_names, t['device_cd']))}</td>"
            f"<td>{e(t['channel'])}</td>"
            f"<td class=\"num\">{e(str(t['max_c']))}℃</td>"
            f"<td>{e(str(t['at_minute']))}</td></tr>"
            for t in p["temp_top"])
        top_section = (
            f'<section><h2>{next_no()}. 최고온도 상위 장비</h2>'
            f'<div class="twrap"><table>'
            f"<tr><th>장비(설치 위치)</th><th>채널</th><th class=\"num\">최고온도</th>"
            f"<th>발생 시각</th></tr>{top_rows}</table></div></section>")

    manual_section = ""
    if p["manual_list"]:
        manual_rows = "".join(
            f"<tr><td>{e(str(m['reg_dt']))}</td>"
            f"<td>{e(_dev_label(device_names, m['device_cd']))}</td>"
            f"<td>{e(m['item_cd_norm'])}</td>"
            f"<td>{'동시 화재모드 신호 — 별개 사고 2건 아님' if m['with_fire_mode'] else '—'}</td>"
            f"</tr>" for m in p["manual_list"])
        manual_section = (
            f'<section><h2>{next_no()}. 수동격발 신호 목록</h2>'
            f'<div class="twrap"><table>'
            f"<tr><th>관측 시각</th><th>장비(설치 위치)</th><th>신호</th>"
            f"<th>비고</th></tr>{manual_rows}</table></div></section>")

    comp = ""
    if p["comparisons"]:
        comp_rows = ""
        for c in p["comparisons"]:
            if not c["comparable"]:
                pct = "비교 불가"
            elif c["pct_change"] is not None:
                pct = f"{c['pct_change']}%"
            else:
                pct = "—"
            comp_rows += (
                f"<tr><td>{e(c['metric'])} ({e(c['unit'])})</td>"
                f"<td class=\"num\">{e(str(c['current']))}</td>"
                f"<td class=\"num\">{e(str(c['previous']))}</td>"
                f"<td class=\"num\">{e(str(c['current_coverage_days']))}</td>"
                f"<td class=\"num\">{e(str(c['previous_coverage_days']))}</td>"
                f"<td class=\"num\">"
                f"{e(str(c['abs_diff']) if c['abs_diff'] is not None else '—')}</td>"
                f"<td class=\"num\">{e(pct)}</td>"
                f"<td>{e('; '.join(c['notes']) or '-')}</td></tr>")
        cw, pw = e(lb["cur"]), e(lb["prev"])
        comp = (f'<section><h2>{next_no()}. {pw} 비교</h2><div class="twrap">'
                f'<table class="compare">'
                f"<tr><th>지표</th><th>{cw}</th>"
                f"<th>{pw}</th><th>{cw} 일수</th><th>{pw} 일수</th>"
                f"<th>절대차</th><th>증감률</th><th>비고</th></tr>{comp_rows}"
                f"</table></div></section>")

    imgs = ""
    for k, path in charts.items():
        b64 = base64.b64encode(Path(path).read_bytes()).decode()
        imgs += (f'<figure><img alt="{e(k)}" '
                 f'src="data:image/png;base64,{b64}"></figure>')
    scope = p['scope'].get('label') or (
        (p['scope']['factory_cd'] or '전체 현장')
        + (' / ' + p['scope']['device_cd'] if p['scope']['device_cd'] else ''))
    chart_section = (f'<section><h2>{next_no()}. 추이 차트</h2>{imgs}</section>'
                      if imgs else "")
    qual_no = next_no()
    return f"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(lb['title'])} {e(p['report_id'])}</title>
<style>
{REPORT_CSS}</style></head><body>
<header class="doc">
  <p class="eyebrow">자동소화장치 IoT 안전 모니터링 · {e(lb['title'])}</p>
  <h1>{e(scope)} {e(lb['title'])}</h1>
  <dl class="meta-grid">
    <dt>보고 기간</dt><dd>{e(_period_days(p['period']))}</dd>
    <dt>작성 기준 시각</dt><dd>{e(p['now_used'])} ({e(p['timezone_assumption'])})</dd>
    <dt>데이터 버전</dt><dd>{e(str(p['mart_version']))} ({e(p['mart_mode'])})</dd>
  </dl>
  {('<p class="notice">이번 보고 기간 중 일부는 아직 데이터가 집계되지 않아 '
    '부분 기간 기준으로 작성되었습니다.</p>' if p.get('partial_period') else '')}
</header>

<section>
  <h2>1. 요약</h2>
  <ul class="narrative">{narrative}</ul>
</section>

<section>
  <h2>2. 핵심 지표</h2>
  {cat_tables}
</section>

{top_section}
{manual_section}
{comp}
{chart_section}

<section>
  <h2>{qual_no}. 데이터 품질 및 참고 사항</h2>
  <ul class="plain">{caveats}
    <li>기업 확인 대기 항목: BatteryVoltage=0의 의미, 시간대(한국표준시 가정), 단절 판정 기준</li>
  </ul>
</section>

<footer class="doc">본 보고서는 등록된 센서의 실측 신호를 집계한 자료이며, 화재 등
실제 사고 발생 여부를 확정하지 않습니다 · 보고서 ID {e(p['report_id'])}</footer>
</body></html>"""
