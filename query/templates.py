"""템플릿 레지스트리 — 등록된 SQL만 실행되며 값은 전부 `?` 바인딩.

컬럼·채널·정렬은 이 파일의 허용목록 상수에서만 나온다.
사용자 문자열은 SQL 문자열에 삽입되지 않는다.
템플릿 목록은 기업 확정 빈출 질문이 없어 '개발용 초안(DRAFT)'이다.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .catalog import CHANNELS

_SIGNAL_IN = "item_cd_norm IN ('fire', 'ESystemFire')"
_FIRE_IN = "classification = 'confirmed_fire'"

CAVEAT_FIRE = "확인된 화재 사건만 집계합니다. 센서 ON/OFF·기동 상태·테스트는 제외합니다"
CAVEAT_SIGNAL = "센서 감지·기동 상태의 수신 기록입니다. 화재 발생 건수가 아닙니다"
CAVEAT_EPISODE = "사건 ID당 1건이며, 확인된 사건의 발생 시각을 기준으로 집계합니다"
CAVEAT_OUTAGE = ("추정 단절 시간은 '마지막 수신~다음 수신'의 상한 추정이며, "
                 "실제 단절 시작은 마지막 수신 직후~전송 주기 사이입니다")
CAVEAT_AVAIL = "데이터 가용 범위의 min/max 사이 전 기간이 관측됐다고 보장하지 않습니다"


@dataclass
class Template:
    id: str
    title: str
    metric: dict                     # {name, unit, definition}
    marts: list
    example: str
    chart: str | None = None         # line | bar | timeline
    day_level: bool = False
    fixed_caveats: list = field(default_factory=list)
    build: callable = None           # params -> [(name, sql, binds), ...] 첫 번째가 본 질의


def _scope_filter(col_prefix=""):
    f = col_prefix + "factory_cd"
    d = col_prefix + "device_cd"
    return f"(? IS NULL OR {f} = ?) AND (? IS NULL OR {d} = ?)"


def _scope_binds(p):
    return [p.get("factory"), p.get("factory"), p.get("device"), p.get("device")]


def _days_cte():
    # [dstart, dend) 날짜 축 — 0건 날짜도 행 생성
    return ("WITH days AS (SELECT CAST(unnest(generate_series("
            "CAST(? AS DATE), CAST(? AS DATE) - INTERVAL 1 DAY, INTERVAL 1 DAY)) "
            "AS DATE) AS date)")


def _day_binds(p):
    return [p["dstart"].isoformat(), p["dend"].isoformat()]


# ---------- T01 ----------
def _t01(p):
    sql = f"""
    SELECT factory_cd, classification AS signal, count(*) AS episode_start_n
    FROM fact_fire_incident
    WHERE {_FIRE_IN} AND start_ts >= ? AND start_ts < ? AND {_scope_filter()}
    GROUP BY 1, 2 ORDER BY episode_start_n DESC, factory_cd, signal"""
    binds = [p["start"], p["end"]] + _scope_binds(p)
    return [("main", sql, binds)]


# ---------- T02 ----------
def _t02(p):
    sql = f"""
    SELECT factory_cd, item_cd_norm AS signal, count(*) AS obs_n
    FROM fact_event_obs
    WHERE {_SIGNAL_IN} AND reg_dt >= ? AND reg_dt < ? AND {_scope_filter()}
    GROUP BY 1, 2 ORDER BY obs_n DESC, factory_cd, signal"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p))]


def _t_fire_tests(p):
    sql = f"""SELECT factory_cd, count(*) AS test_n
    FROM fact_fire_incident WHERE classification = 'test'
      AND start_ts >= ? AND start_ts < ? AND {_scope_filter()}
    GROUP BY factory_cd ORDER BY factory_cd"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p))]


# ---------- T03 ----------
def _t03(p):
    # 하루 이하 조회에 '일별' 막대 1개는 정보가 없다 → 시간대별로 쪼갠다
    if p["end"] - p["start"] <= timedelta(days=1):
        p["_bucket"] = "hour"
        sql = f"""
        WITH hours AS (SELECT unnest(generate_series(
          date_trunc('hour', CAST(? AS TIMESTAMP)),
          CAST(? AS TIMESTAMP) - INTERVAL 1 HOUR, INTERVAL 1 HOUR)) AS bucket)
        SELECT h.bucket, coalesce(e.n, 0) AS episode_start_n
        FROM hours h LEFT JOIN (
          SELECT date_trunc('hour', start_ts) AS bucket, count(*) AS n
          FROM fact_fire_incident
          WHERE {_FIRE_IN} AND start_ts >= ? AND start_ts < ? AND {_scope_filter()}
          GROUP BY 1) e USING (bucket)
        ORDER BY h.bucket"""
        return [("main", sql, [p["start"], p["end"], p["start"], p["end"]]
                 + _scope_binds(p))]
    p["_bucket"] = "day"
    sql = f"""
    {_days_cte()}
    SELECT d.date, coalesce(e.n, 0) AS episode_start_n
    FROM days d LEFT JOIN (
      SELECT CAST(start_ts AS DATE) AS date, count(*) AS n
      FROM fact_fire_incident
      WHERE {_FIRE_IN} AND start_ts >= ? AND start_ts < ? AND {_scope_filter()}
      GROUP BY 1) e USING (date)
    ORDER BY d.date"""
    return [("main", sql, _day_binds(p) + [p["start"], p["end"]] + _scope_binds(p))]


# ---------- T04 ----------
def _t04(p):
    sql = f"""
    SELECT factory_cd, device_cd, count(*) AS episode_start_n
    FROM fact_fire_incident
    WHERE {_FIRE_IN} AND start_ts >= ? AND start_ts < ? AND {_scope_filter()}
    GROUP BY 1, 2 ORDER BY episode_start_n DESC, device_cd LIMIT ?"""
    return [("main", sql,
             [p["start"], p["end"]] + _scope_binds(p) + [p["top_n"]])]


# ---------- T05 ----------
def _t05(p):
    sql = f"""
    SELECT factory_cd, device_cd, count(*) AS obs_n
    FROM fact_event_obs
    WHERE item_cd_norm = 'eSystemWarning' AND reg_dt >= ? AND reg_dt < ?
      AND {_scope_filter()}
    GROUP BY 1, 2 ORDER BY obs_n DESC, device_cd"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p))]


# ---------- T06 ----------
def _t06(p):
    # EXISTS: 같은 초에 ESystemFire 관측이 복수여도 행이 중복되지 않는다 (2-B 지적 4)
    sql = f"""
    SELECT m.factory_cd, m.device_cd, m.reg_dt, m.item_cd_norm AS manual_item,
           EXISTS (SELECT 1 FROM fact_event_obs f
                   WHERE f.device_cd = m.device_cd AND f.reg_dt = m.reg_dt
                     AND f.item_cd_norm = 'ESystemFire') AS with_fire_mode_same_ts
    FROM fact_event_obs m
    WHERE m.item_cd_norm IN ('eSystemManualA', 'eSystemManualB')
      AND m.reg_dt >= ? AND m.reg_dt < ? AND {_scope_filter("m.")}
    ORDER BY m.reg_dt, m.device_cd"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p))]


# ---------- T07 ----------
def _t07(p):
    sql = f"""
    SELECT factory_cd, device_cd, last_seen_ts, next_seen_ts, gap_seconds,
           greatest(last_seen_ts, ?) AS clip_start,
           least(next_seen_ts, ?)    AS clip_end,
           date_diff('second', greatest(last_seen_ts, ?), least(next_seen_ts, ?))
             AS overlap_seconds
    FROM fact_connectivity
    WHERE kind = 'gap_inferred' AND next_seen_ts > ? AND last_seen_ts < ?
      AND {_scope_filter()}
    ORDER BY overlap_seconds DESC, device_cd, last_seen_ts"""
    b = [p["start"], p["end"], p["start"], p["end"], p["start"], p["end"]] \
        + _scope_binds(p)
    err7 = f"""
    SELECT factory_cd, device_cd, last_seen_ts AS obs_ts
    FROM fact_connectivity
    WHERE kind = 'error_code7' AND last_seen_ts >= ? AND last_seen_ts < ?
      AND {_scope_filter()}
    ORDER BY obs_ts"""
    return [("main", sql, b),
            ("error7", err7, [p["start"], p["end"]] + _scope_binds(p))]


# ---------- T08 ----------
def _t08(p):
    sql = f"""
    SELECT factory_cd, device_cd,
           sum(date_diff('second', greatest(last_seen_ts, ?),
                         least(next_seen_ts, ?))) AS outage_seconds_in_period,
           count(*) AS interval_n
    FROM fact_connectivity
    WHERE kind = 'gap_inferred' AND next_seen_ts > ? AND last_seen_ts < ?
      AND {_scope_filter()}
    GROUP BY 1, 2 ORDER BY outage_seconds_in_period DESC, device_cd LIMIT ?"""
    b = [p["start"], p["end"], p["start"], p["end"]] + _scope_binds(p) + [p["top_n"]]
    return [("main", sql, b)]


# ---------- T09 (일 단위 / 하루 이하는 시간대) ----------
def _t09(p):
    # 하루 이하 조회 → 단절 구간을 시간 버킷과의 '겹침 초'로 쪼개 시간대별 합산
    if p["end"] - p["start"] <= timedelta(days=1):
        p["_bucket"] = "hour"
        sql = f"""
        WITH hours AS (SELECT unnest(generate_series(
          date_trunc('hour', CAST(? AS TIMESTAMP)),
          CAST(? AS TIMESTAMP) - INTERVAL 1 HOUR, INTERVAL 1 HOUR)) AS bucket)
        SELECT h.bucket,
               -- LEFT JOIN 미매칭 행 가드: DuckDB greatest/least는 NULL을
               -- 무시하므로 CASE 없이는 빈 시간대가 3600초로 계산된다
               coalesce(sum(CASE WHEN c.last_seen_ts IS NOT NULL THEN
                 date_diff('second',
                   greatest(c.last_seen_ts, h.bucket),
                   least(c.next_seen_ts, h.bucket + INTERVAL 1 HOUR)) END), 0)
                 AS outage_seconds_est,
               count(c.last_seen_ts) AS outage_n
        FROM hours h LEFT JOIN fact_connectivity c
          ON c.kind = 'gap_inferred'
         AND c.next_seen_ts > h.bucket
         AND c.last_seen_ts < h.bucket + INTERVAL 1 HOUR
         AND {_scope_filter("c.")}
        GROUP BY 1 ORDER BY 1"""
        return [("main", sql, [p["start"], p["end"]] + _scope_binds(p))]
    p["_bucket"] = "day"
    sql = f"""
    {_days_cte()}
    SELECT d.date, coalesce(a.outage_seconds, 0) AS outage_seconds_est,
           coalesce(a.outage_n, 0) AS outage_day_n
    FROM days d LEFT JOIN (
      SELECT date, sum(outage_seconds_est) AS outage_seconds, sum(outage_n) AS outage_n
      FROM agg_daily WHERE date >= ? AND date < ? AND {_scope_filter()}
      GROUP BY 1) a USING (date)
    ORDER BY d.date"""
    return [("main", sql, _day_binds(p) + _day_binds(p) + _scope_binds(p))]


# ---------- T10 ----------
def _t10(p):
    sql = f"""
    SELECT factory_cd, device_cd, last_seen_ts AS obs_ts
    FROM fact_connectivity
    WHERE kind = 'error_code7' AND last_seen_ts >= ? AND last_seen_ts < ?
      AND {_scope_filter()}
    ORDER BY obs_ts, device_cd"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p))]


def _series_bucket(p) -> str:
    """시계열 버킷: 점수가 2,000을 넘지 않게 minute→hour→day 단계 확장.
    기간 상한 400일에서 day 버킷 최대 400점 — 행 상한 내 보장 (2-B 지적 1)."""
    span_min = (p["end"] - p["start"]).total_seconds() / 60
    if span_min <= 2000:
        return "minute"
    if span_min / 60 <= 2000:
        return "hour"
    return "day"


# ---------- T11 (분/시간/일 버킷) ----------
def _t11(p):
    chs = p.get("channels") or list(CHANNELS)
    chs = [c for c in chs if c in CHANNELS]          # 허용목록 강제
    bucket = _series_bucket(p)
    if bucket != "minute":
        cols = ", ".join(
            f"sum(temp{c}_avg * temp{c}_n) / nullif(sum(temp{c}_n), 0) AS temp{c}_avg, "
            f"max(temp{c}_max) AS temp{c}_max, coalesce(sum(temp{c}_n),0) AS temp{c}_n"
            for c in chs)
        sql = f"""
        SELECT date_trunc('{bucket}', minute) AS bucket, {cols}
        FROM fact_sensor_minute
        WHERE device_cd = ? AND minute >= ? AND minute < ?
        GROUP BY 1 ORDER BY 1"""
    else:
        cols = ", ".join(f"temp{c}_avg, temp{c}_max, temp{c}_n" for c in chs)
        sql = f"""
        SELECT minute AS bucket, {cols}
        FROM fact_sensor_minute
        WHERE device_cd = ? AND minute >= ? AND minute < ?
        ORDER BY 1"""
    p["_bucket"] = bucket
    p["_channels"] = chs
    return [("main", sql, [p["device"], p["start"], p["end"]])]


# ---------- T12 ----------
def _t12(p):
    """채널별 최고온도. 동률 시 대표 시각은 '가장 이른 분'으로 결정적 처리 (3-A)."""
    parts = []
    binds = []
    for c in CHANNELS:    # 허용목록 상수에서만 식별자 생성
        parts.append(f"""
        SELECT m.factory_cd, m.device_cd, '{c}' AS channel, m.max_c,
               (SELECT min(s.minute) FROM fact_sensor_minute s
                WHERE s.device_cd = m.device_cd AND s.temp{c}_max = m.max_c
                  AND s.minute >= ? AND s.minute < ?) AS at_minute
        FROM (SELECT factory_cd, device_cd, max(temp{c}_max) AS max_c
              FROM fact_sensor_minute
              WHERE minute >= ? AND minute < ? AND {_scope_filter()}
              GROUP BY 1, 2) m""")
        binds += [p["start"], p["end"], p["start"], p["end"]] + _scope_binds(p)
    sql = ("SELECT * FROM (" + " UNION ALL ".join(parts) + ") t "
           "WHERE max_c IS NOT NULL "
           "ORDER BY max_c DESC, device_cd, channel LIMIT ?")
    return [("main", sql, binds + [p["top_n"]])]


# ---------- T13 (일 단위) ----------
def _t13(p):
    sql = f"""
    {_days_cte()}
    SELECT d.date, a.temp_max_c
    FROM days d LEFT JOIN (
      SELECT date, max(temp_max_c) AS temp_max_c
      FROM agg_daily WHERE date >= ? AND date < ? AND {_scope_filter()}
        AND device_group = 'EF'
      GROUP BY 1) a USING (date)
    ORDER BY d.date"""
    return [("main", sql, _day_binds(p) + _day_binds(p) + _scope_binds(p))]


# ---------- T14 ----------
def _t14(p):
    """배터리 추이. =0 관측 수는 스키마 v2의 분 마트 batt_zero_n에서 — 요청
    시각 범위와 정확히 같은 버킷으로 집계한다 (다운샘플 시에도 합산 보존)."""
    bucket = _series_bucket(p)
    p["_bucket"] = bucket
    if bucket != "minute":
        sql = f"""
        SELECT date_trunc('{bucket}', minute) AS bucket,
               sum(batt_mv_avg * batt_mv_n) / nullif(sum(batt_mv_n), 0) AS batt_mv_avg,
               max(batt_mv_max) AS batt_mv_max, coalesce(sum(batt_mv_n),0) AS batt_mv_n,
               coalesce(sum(batt_zero_n), 0) AS batt_zero_n
        FROM fact_sensor_minute
        WHERE device_cd = ? AND minute >= ? AND minute < ?
        GROUP BY 1 ORDER BY 1"""
    else:
        sql = """
        SELECT minute AS bucket, batt_mv_avg, batt_mv_max, batt_mv_n, batt_zero_n
        FROM fact_sensor_minute
        WHERE device_cd = ? AND minute >= ? AND minute < ?
        ORDER BY 1"""
    zero = """
    SELECT coalesce(sum(batt_zero_n), 0) FROM fact_sensor_minute
    WHERE device_cd = ? AND minute >= ? AND minute < ?"""
    return [("main", sql, [p["device"], p["start"], p["end"]]),
            ("zero_obs", zero, [p["device"], p["start"], p["end"]])]


# ---------- T15 (일 단위) ----------
def _t15(p):
    sql = f"""
    SELECT factory_cd, device_cd, any_value(device_group) AS device_group,
           count(*) FILTER (WHERE rx_n > 0) AS days_with_rx,
           sum(rx_n) AS rx_total,
           min(first_rx) AS first_rx, max(last_rx) AS last_rx,
           sum(outage_seconds_est) AS outage_seconds_est
    FROM agg_daily
    WHERE date >= ? AND date < ? AND {_scope_filter()}
    GROUP BY 1, 2 ORDER BY factory_cd, device_cd"""
    return [("main", sql, _day_binds(p) + _scope_binds(p))]


# ---------- T16~T21 (수용 폭 확대 — D41, 팀 질문 60건 실측 반영) ----------
# 임계 비교 연산자: 사용자 단어 → SQL 기호 (허용목록 — 사용자 문자열 비삽입)
_THRESHOLD_OPS = {"이상": ">=", "초과": ">", "넘": ">", "이하": "<=", "미만": "<"}

# 전 채널 가중평균용 분자/분모 (허용목록 상수 CHANNELS에서만 생성)
_T_NUM = " + ".join(f"coalesce(temp{c}_avg * temp{c}_n, 0)" for c in CHANNELS)
_T_DEN = " + ".join(f"coalesce(temp{c}_n, 0)" for c in CHANNELS)
_T_MAXALL = "greatest(" + ", ".join(
    f"coalesce(temp{c}_max, -1e9)" for c in CHANNELS) + ")"


def _t16(p):
    """장비별 평균 온도 상위 N (전 채널 관측 수 가중평균)."""
    num = " + ".join(f"coalesce(temp{c}_avg_x_n, 0)" for c in CHANNELS)
    den = " + ".join(f"coalesce(temp{c}_n, 0)" for c in CHANNELS)
    sql = f"""
    SELECT factory_cd, device_cd,
           round(({num}) * 1.0 / nullif(({den}), 0), 1) AS temp_wavg_c,
           ({den}) AS obs_n
    FROM (SELECT factory_cd, device_cd,
                 {", ".join(f"sum(temp{c}_avg * temp{c}_n) AS temp{c}_avg_x_n, "
                            f"sum(temp{c}_n) AS temp{c}_n" for c in CHANNELS)}
          FROM fact_sensor_minute
          WHERE minute >= ? AND minute < ? AND {_scope_filter()}
          GROUP BY 1, 2) a
    WHERE ({den}) > 0
    ORDER BY temp_wavg_c DESC, device_cd LIMIT ?"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p) + [p["top_n"]])]


def _t17(p):
    """기간 내 최저 온도(분 평균 기준) 장비·채널. 동률 시 가장 이른 분."""
    parts, binds = [], []
    for c in CHANNELS:
        parts.append(f"""
        SELECT m.factory_cd, m.device_cd, '{c}' AS channel, m.min_avg_c,
               (SELECT min(s.minute) FROM fact_sensor_minute s
                WHERE s.device_cd = m.device_cd AND s.temp{c}_avg = m.min_avg_c
                  AND s.minute >= ? AND s.minute < ?) AS at_minute
        FROM (SELECT factory_cd, device_cd, min(temp{c}_avg) AS min_avg_c
              FROM fact_sensor_minute
              WHERE minute >= ? AND minute < ? AND {_scope_filter()}
              GROUP BY 1, 2) m""")
        binds += [p["start"], p["end"], p["start"], p["end"]] + _scope_binds(p)
    sql = ("SELECT * FROM (" + " UNION ALL ".join(parts) + ") t "
           "WHERE min_avg_c IS NOT NULL "
           "ORDER BY min_avg_c ASC, device_cd, channel LIMIT ?")
    return [("main", sql, binds + [p["top_n"]])]


def _t18(p):
    """화재 신호 관측 목록 (시간순)."""
    sql = f"""
    SELECT factory_cd, device_cd, item_cd_norm AS signal, reg_dt
    FROM fact_event_obs
    WHERE {_SIGNAL_IN} AND reg_dt >= ? AND reg_dt < ? AND {_scope_filter()}
    ORDER BY reg_dt, device_cd"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p))]


def _t19(p):
    """일별 평균 온도 (전 채널 가중평균, 0건 날짜 포함)."""
    num = " + ".join(f"coalesce(sum(temp{c}_avg * temp{c}_n), 0)" for c in CHANNELS)
    den = " + ".join(f"coalesce(sum(temp{c}_n), 0)" for c in CHANNELS)
    sql = f"""
    {_days_cte()}
    SELECT d.date, a.temp_avg_c, coalesce(a.obs_n, 0) AS obs_n
    FROM days d LEFT JOIN (
      SELECT CAST(minute AS DATE) AS date,
             round(({num}) * 1.0 / nullif(({den}), 0), 1) AS temp_avg_c,
             ({den}) AS obs_n
      FROM fact_sensor_minute
      WHERE minute >= ? AND minute < ? AND {_scope_filter()}
      GROUP BY 1) a USING (date)
    ORDER BY d.date"""
    return [("main", sql, _day_binds(p) + [p["start"], p["end"]] + _scope_binds(p))]


def _t20(p):
    """장비별 가장 최근 수신 온도와 그 시각 (기간 내)."""
    sql = f"""
    WITH last AS (
      SELECT factory_cd, device_cd, max(minute) AS last_minute
      FROM fact_sensor_minute
      WHERE ({_T_DEN}) > 0 AND minute >= ? AND minute < ? AND {_scope_filter()}
      GROUP BY 1, 2)
    SELECT l.factory_cd, l.device_cd, l.last_minute,
           round(({_T_NUM}) * 1.0 / nullif(({_T_DEN}), 0), 1) AS temp_avg_c
    FROM last l JOIN fact_sensor_minute s
      ON s.device_cd = l.device_cd AND s.minute = l.last_minute
    ORDER BY l.factory_cd, l.device_cd"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p))]


def _t21(p):
    """온도 임계 조건을 만족한 분 버킷 수 (장비별, 채널 최고값 기준)."""
    op = _THRESHOLD_OPS[p["threshold_op"]]       # 허용목록 밖이면 KeyError → 오류
    thr = float(p["threshold"])                  # 숫자 강제 (문자열 삽입 불가)
    sql = f"""
    SELECT factory_cd, device_cd, count(*) AS over_minutes
    FROM fact_sensor_minute
    WHERE minute >= ? AND minute < ? AND {_scope_filter()}
      AND {_T_MAXALL} {op} ?
    GROUP BY 1, 2
    ORDER BY over_minutes DESC, device_cd LIMIT ?"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p)
             + [thr, p["top_n"]])]


# ---------- T22~T23: 네트워크 이상 신호(-99/-100 = 기기 단절) 조회 (v3 · D42·D46) ----------
def _t22(p):
    """장비별 네트워크 이상 신호 관측 횟수 상위 (반복 발생 파악)."""
    sql = f"""
    SELECT factory_cd, device_cd,
           sum(neterr_n) AS neterr_obs_n,
           count(*) FILTER (neterr_n > 0) AS neterr_minutes,
           min(minute) FILTER (neterr_n > 0) AS first_seen,
           max(minute) FILTER (neterr_n > 0) AS last_seen
    FROM fact_sensor_minute
    WHERE minute >= ? AND minute < ? AND {_scope_filter()}
    GROUP BY 1, 2
    HAVING sum(neterr_n) > 0
    ORDER BY neterr_obs_n DESC, device_cd LIMIT ?"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p) + [p["top_n"]])]


def _t23(p):
    """일별(하루 이하는 시간대별) 네트워크 이상 신호 관측 추이."""
    if p["end"] - p["start"] <= timedelta(days=1):
        p["_bucket"] = "hour"
        sql = f"""
        WITH hours AS (SELECT unnest(generate_series(
          date_trunc('hour', CAST(? AS TIMESTAMP)),
          CAST(? AS TIMESTAMP) - INTERVAL 1 HOUR, INTERVAL 1 HOUR)) AS bucket)
        SELECT h.bucket, coalesce(a.n, 0) AS neterr_obs_n
        FROM hours h LEFT JOIN (
          SELECT date_trunc('hour', minute) AS bucket, sum(neterr_n) AS n
          FROM fact_sensor_minute
          WHERE minute >= ? AND minute < ? AND {_scope_filter()}
          GROUP BY 1) a USING (bucket)
        ORDER BY h.bucket"""
        return [("main", sql, [p["start"], p["end"], p["start"], p["end"]]
                 + _scope_binds(p))]
    p["_bucket"] = "day"
    sql = f"""
    {_days_cte()}
    SELECT d.date, coalesce(a.n, 0) AS neterr_obs_n
    FROM days d LEFT JOIN (
      SELECT CAST(minute AS DATE) AS date, sum(neterr_n) AS n
      FROM fact_sensor_minute
      WHERE minute >= ? AND minute < ? AND {_scope_filter()}
      GROUP BY 1) a USING (date)
    ORDER BY d.date"""
    return [("main", sql, _day_binds(p) + [p["start"], p["end"]] + _scope_binds(p))]


# ---------- T25~T31: 수용 폭 2차 확대 (D47 — LLM 없이 직접 조회 범위 확대) ----------
_T_MINALL = "least(" + ", ".join(
    f"coalesce(temp{c}_avg, 1e9)" for c in CHANNELS) + ")"


def _t25(p):
    """확인된 화재 사건 목록 (사건 ID·발생 시각·근거)."""
    sql = f"""
    SELECT incident_id, factory_cd, device_cd, classification AS signal, start_ts, source
    FROM fact_fire_incident
    WHERE {_FIRE_IN} AND start_ts >= ? AND start_ts < ? AND {_scope_filter()}
    ORDER BY start_ts, device_cd"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p))]


def _t26(p):
    """일별 최저 온도 (분 평균 기준, 0건 날짜 포함)."""
    sql = f"""
    {_days_cte()}
    SELECT d.date, a.temp_min_c, coalesce(a.obs_n, 0) AS obs_n
    FROM days d LEFT JOIN (
      SELECT CAST(minute AS DATE) AS date,
             nullif(min({_T_MINALL}), 1e9) AS temp_min_c,
             sum({_T_DEN}) AS obs_n
      FROM fact_sensor_minute
      WHERE minute >= ? AND minute < ? AND ({_T_DEN}) > 0 AND {_scope_filter()}
      GROUP BY 1) a USING (date)
    ORDER BY d.date"""
    return [("main", sql, _day_binds(p) + [p["start"], p["end"]] + _scope_binds(p))]


def _t27(p):
    """배터리 전압 낮은 장비 순위 (분 평균 최저 기준, 오름차순)."""
    sql = f"""
    SELECT factory_cd, device_cd,
           round(min(batt_mv_avg), 1) AS batt_mv_min_avg,
           max(batt_mv_max) AS batt_mv_max,
           coalesce(sum(batt_zero_n), 0) AS batt_zero_n,
           max(minute) AS last_minute
    FROM fact_sensor_minute
    WHERE minute >= ? AND minute < ? AND batt_mv_n > 0 AND {_scope_filter()}
    GROUP BY 1, 2
    ORDER BY batt_mv_min_avg ASC, device_cd LIMIT ?"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p) + [p["top_n"]])]


def _t28(p):
    """장비별 가장 최근 배터리 전압과 그 시각 (기간 내)."""
    sql = f"""
    WITH last AS (
      SELECT factory_cd, device_cd, max(minute) AS last_minute
      FROM fact_sensor_minute
      WHERE batt_mv_n > 0 AND minute >= ? AND minute < ? AND {_scope_filter()}
      GROUP BY 1, 2)
    SELECT l.factory_cd, l.device_cd, l.last_minute,
           round(s.batt_mv_avg, 1) AS batt_mv_avg, s.batt_zero_n
    FROM last l JOIN fact_sensor_minute s
      ON s.device_cd = l.device_cd AND s.minute = l.last_minute
    ORDER BY l.factory_cd, l.device_cd"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p))]


def _t29(p):
    """기간 내 수신이 오래 끊긴(조용한) 장비 — 마지막 수신이 이른 순."""
    sql = f"""
    SELECT factory_cd, device_cd, any_value(device_group) AS device_group,
           count(*) FILTER (WHERE rx_n > 0) AS days_with_rx,
           max(last_rx) AS last_rx
    FROM agg_daily
    WHERE date >= ? AND date < ? AND {_scope_filter()}
    GROUP BY 1, 2
    ORDER BY last_rx ASC NULLS FIRST, device_cd LIMIT ?"""
    return [("main", sql, _day_binds(p) + _scope_binds(p) + [p["top_n"]])]


def _t30(p):
    """현장별 현황 요약 — 장비 수·수신량·마지막 수신."""
    sql = f"""
    SELECT factory_cd, count(DISTINCT device_cd) AS device_n,
           sum(rx_n) AS rx_total, max(last_rx) AS last_rx
    FROM agg_daily
    WHERE date >= ? AND date < ? AND {_scope_filter()}
    GROUP BY 1 ORDER BY factory_cd"""
    return [("main", sql, _day_binds(p) + _scope_binds(p))]


def _t31(p):
    """일별 통신장애(error_code=7) 관측 추이 (0건 날짜 포함)."""
    sql = f"""
    {_days_cte()}
    SELECT d.date, coalesce(a.n, 0) AS error7_n
    FROM days d LEFT JOIN (
      SELECT CAST(last_seen_ts AS DATE) AS date, count(*) AS n
      FROM fact_connectivity
      WHERE kind = 'error_code7' AND last_seen_ts >= ? AND last_seen_ts < ?
        AND {_scope_filter()}
      GROUP BY 1) a USING (date)
    ORDER BY d.date"""
    return [("main", sql, _day_binds(p) + [p["start"], p["end"]] + _scope_binds(p))]


# ---------- T24: 신호 유형별 발생 요약 ('이상 알림' 질문 대응 — 판정 아님) ----------
def _t24(p):
    s, e = p["start"], p["end"]
    sc = _scope_filter()
    sql = f"""
    SELECT * FROM (
      SELECT 1 AS ord, '확인된 화재' AS signal_type, count(*) AS count_n
      FROM fact_fire_incident
      WHERE {_FIRE_IN} AND start_ts >= ? AND start_ts < ? AND {sc}
      UNION ALL
      SELECT 2, '경고알람 (관측)', count(*)
      FROM fact_event_obs
      WHERE item_cd_norm = 'eSystemWarning' AND reg_dt >= ? AND reg_dt < ? AND {sc}
      UNION ALL
      SELECT 3, '수동격발 (관측)', count(*)
      FROM fact_event_obs
      WHERE item_cd_norm IN ('eSystemManualA', 'eSystemManualB')
        AND reg_dt >= ? AND reg_dt < ? AND {sc}
      UNION ALL
      SELECT 4, '통신장애 보고 (error_code=7)', count(*)
      FROM fact_connectivity
      WHERE kind = 'error_code7' AND last_seen_ts >= ? AND last_seen_ts < ? AND {sc}
      UNION ALL
      SELECT 5, '네트워크 이상 (기기 단절)', coalesce(sum(neterr_n), 0)
      FROM fact_sensor_minute
      WHERE minute >= ? AND minute < ? AND {sc}
      UNION ALL
      SELECT 6, '통신 끊김 구간 (추정)', count(*)
      FROM fact_connectivity
      WHERE kind = 'gap_inferred' AND next_seen_ts > ? AND last_seen_ts < ? AND {sc}
    ) t ORDER BY ord"""
    binds = []
    for _ in range(6):
        binds += [s, e] + _scope_binds(p)
    return [("main", sql, binds)]


def _t_fire_zero(p):
    """현장별 확인된 화재 사건 수 — service.py가 등록 현장 전체와 차집합을
    구해 '0건인 현장(없었던 곳)'만 걸러낸다 (SQL은 집계만 담당)."""
    sql = f"""
    SELECT factory_cd, count(*) AS episode_start_n
    FROM fact_fire_incident
    WHERE {_FIRE_IN} AND start_ts >= ? AND start_ts < ? AND {_scope_filter()}
    GROUP BY factory_cd"""
    binds = [p["start"], p["end"]] + _scope_binds(p)
    return [("main", sql, binds)]


def _t_warning_zero(p):
    sql = f"""
    SELECT factory_cd, count(*) AS obs_n FROM fact_event_obs
    WHERE item_cd_norm = 'eSystemWarning' AND reg_dt >= ? AND reg_dt < ?
      AND {_scope_filter()}
    GROUP BY factory_cd"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p))]


def _t_manual_zero(p):
    sql = f"""
    SELECT factory_cd, count(*) AS obs_n FROM fact_event_obs
    WHERE item_cd_norm IN ('eSystemManualA', 'eSystemManualB')
      AND reg_dt >= ? AND reg_dt < ? AND {_scope_filter()}
    GROUP BY factory_cd"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p))]


def _t_error7_zero(p):
    sql = f"""
    SELECT factory_cd, count(*) AS error7_n FROM fact_connectivity
    WHERE kind = 'error_code7' AND last_seen_ts >= ? AND last_seen_ts < ?
      AND {_scope_filter()}
    GROUP BY factory_cd"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p))]


def _t_neterr_zero(p):
    sql = f"""
    SELECT factory_cd, coalesce(sum(neterr_n), 0) AS neterr_n
    FROM fact_sensor_minute
    WHERE minute >= ? AND minute < ? AND {_scope_filter()}
    GROUP BY factory_cd
    HAVING coalesce(sum(neterr_n), 0) > 0"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p))]


def _t_outage_zero(p):
    sql = f"""
    SELECT factory_cd, count(*) AS gap_n FROM fact_connectivity
    WHERE kind = 'gap_inferred' AND next_seen_ts > ? AND last_seen_ts < ?
      AND {_scope_filter()}
    GROUP BY factory_cd"""
    return [("main", sql, [p["start"], p["end"]] + _scope_binds(p))]


TEMPLATES: dict[str, Template] = {t.id: t for t in [
    Template("fire_zero_sites", "확인된 화재가 없는 현장 목록",
             {"name": "factory_cd", "unit": "현장",
              "definition": "사건 확인이 완료된 범위에서 화재 사건이 0건인 현장 목록"},
             ["fact_fire_incident"], "어제 화재알림 없었던 곳만 보여줘",
             fixed_caveats=[CAVEAT_FIRE], build=_t_fire_zero),
    Template("warning_zero_sites", "경고알람 없었던 현장 목록",
             {"name": "factory_cd", "unit": "현장",
              "definition": "기간 내 경고알람 관측이 0건인 등록 현장 목록"},
             ["fact_event_obs"], "어제 경고알람 없었던 곳만 보여줘",
             build=_t_warning_zero),
    Template("manual_zero_sites", "수동격발 없었던 현장 목록",
             {"name": "factory_cd", "unit": "현장",
              "definition": "기간 내 수동격발 관측이 0건인 등록 현장 목록"},
             ["fact_event_obs"], "어제 수동격발 없었던 곳만 보여줘",
             build=_t_manual_zero),
    Template("error7_zero_sites", "통신장애 없었던 현장 목록",
             {"name": "factory_cd", "unit": "현장",
              "definition": "기간 내 통신장애(error_code=7) 관측이 0건인 등록 현장 목록"},
             ["fact_connectivity"], "어제 통신장애 없었던 곳만 보여줘",
             build=_t_error7_zero),
    Template("neterr_zero_sites", "네트워크 이상 없었던 현장 목록",
             {"name": "factory_cd", "unit": "현장",
              "definition": "기간 내 네트워크 이상(기기 단절) 신호가 0건인 등록 현장 목록"},
             ["fact_sensor_minute"], "어제 네트워크 이상 없었던 곳만 보여줘",
             build=_t_neterr_zero),
    Template("outage_zero_sites", "통신 끊김 없었던 현장 목록",
             {"name": "factory_cd", "unit": "현장",
              "definition": "기간 내 추정 단절 구간이 0건인 등록 현장 목록"},
             ["fact_connectivity"], "어제 단절 없었던 곳만 보여줘",
             fixed_caveats=[CAVEAT_OUTAGE], build=_t_outage_zero),
    Template("fire_test_count", "화재 테스트 건수",
             {"name": "test_n", "unit": "건", "definition": "테스트로 확인된 사건 ID 수"},
             ["fact_fire_incident"], "지난주 화재 테스트 건수",
             fixed_caveats=["테스트 사건은 실제 화재 카운터에 포함하지 않습니다"],
             build=_t_fire_tests),
    Template("fire_episode_count", "확인된 화재 건수",
             {"name": "episode_start_n", "unit": "건",
              "definition": "기간 내 발생한 확인된 화재 사건 ID 수 (센서 상태·테스트 제외)"},
             ["fact_fire_incident"], "지난주 예시 현장 화재 알림 건수",
             fixed_caveats=[CAVEAT_FIRE, CAVEAT_EPISODE], build=_t01),
    Template("fire_obs_count", "감지·기동 상태 수신 기록 수",
             {"name": "obs_n", "unit": "건",
              "definition": "센서 감지·기동 상태(값=1) 수신 기록 수 (화재 건수 아님)"},
             ["fact_event_obs"], "지난주 화재 신호 관측 레코드 수",
             fixed_caveats=[CAVEAT_SIGNAL, "반복 전송이 모두 집계됩니다 — 발생 횟수가 아님"],
             build=_t02),
    Template("fire_episode_daily", "일별 확인된 화재 건수",
             {"name": "episode_start_n", "unit": "건/일",
              "definition": "날짜별 확인된 화재 사건 기록 수 (센서 상태·테스트 제외)"},
             ["fact_fire_incident"], "10월 일별 화재 추이", chart="bar",
             fixed_caveats=[CAVEAT_FIRE, CAVEAT_EPISODE], build=_t03),
    Template("fire_episode_top", "확인된 화재 사건 상위 장비",
             {"name": "episode_start_n", "unit": "건",
              "definition": "기간 내 확인된 화재 사건 수 상위 장비"},
             ["fact_fire_incident"], "이번 주 화재 많은 장비 상위 10개",
             fixed_caveats=[CAVEAT_FIRE, CAVEAT_EPISODE], build=_t04),
    Template("ef_warning_obs", "EF 경고알람 관측 수",
             {"name": "obs_n", "unit": "건",
              "definition": "eSystemWarning=1 관측 레코드 수"},
             ["fact_event_obs"], "어제 경고알람 몇 건?", build=_t05),
    Template("ef_manual_list", "EF 수동격발 관측 목록",
             {"name": "manual_obs", "unit": "건",
              "definition": "eSystemManualA/B=1 관측 목록"},
             ["fact_event_obs"], "10월 수동격발 기록 보여줘",
             fixed_caveats=["같은 시각의 수동격발과 화재모드(ESystemFire)는 "
                            "별개 사고 2건이 아니라 한 상황의 두 신호일 수 있습니다"],
             build=_t06),
    Template("outage_list", "추정 단절 구간 목록",
             {"name": "overlap_seconds", "unit": "초",
              "definition": "기간과 겹치는 수신 공백(>기준값) 구간, 기간 경계로 클립"},
             ["fact_connectivity"], "어제 단절 목록", chart="timeline",
             fixed_caveats=[CAVEAT_OUTAGE], build=_t07),
    Template("outage_top", "장비별 추정 단절 누적 시간 순위",
             {"name": "outage_seconds_in_period", "unit": "초",
              "definition": "기간과 겹친 추정 단절 시간의 클립 합산"},
             ["fact_connectivity"], "이번 주 단절 많은 장비 상위 10개",
             fixed_caveats=[CAVEAT_OUTAGE], build=_t08),
    Template("outage_daily", "일별 추정 단절 시간 추이",
             {"name": "outage_seconds_est", "unit": "초/일",
              "definition": "agg_daily의 일별 추정 단절 시간 합"},
             ["agg_daily"], "10월 일별 단절 시간 추이", chart="bar", day_level=True,
             fixed_caveats=[CAVEAT_OUTAGE,
                            "outage_day_n은 '그날에 걸친 구간 수'의 합 — 원 구간 수와 다릅니다"],
             build=_t09),
    Template("error7_list", "통신장애(error_code=7) 관측 목록",
             {"name": "obs", "unit": "건",
              "definition": "명시적 통신장애 코드 관측 (시점 — 지속시간 불명)"},
             ["fact_connectivity"], "지난주 통신장애 기록",
             fixed_caveats=["error_code=7은 시점 관측이며 지속시간을 알 수 없습니다"],
             build=_t10),
    Template("temp_series", "EF 장비·채널 온도 추이",
             {"name": "temp_avg/max", "unit": "℃",
              "definition": "분(또는 시간 버킷)별 채널 온도 — 평균은 관측 수 가중"},
             ["fact_sensor_minute"],
             "EF_DEMO_A_001 10월 1일 온도 추이", chart="line",
             fixed_caveats=["빈 버킷(미수신 분)은 보간하지 않습니다"], build=_t11),
    Template("temp_max", "기간 내 최고온도와 장비·채널",
             {"name": "max_c", "unit": "℃",
              "definition": "분 마트 채널별 최댓값 기준 (일 평균 아님)"},
             ["fact_sensor_minute"], "이번 주 최고 온도 어디?",
             build=_t12),
    Template("temp_max_daily", "일별 최고온도 추이",
             {"name": "temp_max_c", "unit": "℃",
              "definition": "일별 최고온도 (분별 최댓값의 일 최대 — 분 평균의 최대 아님)"},
             ["agg_daily"], "10월 일별 최고 온도 추이", chart="line", day_level=True,
             fixed_caveats=["미관측일은 0이 아니라 빈 값(NULL)으로 표시됩니다"],
             build=_t13),
    Template("battery_series", "EF 배터리 전압 추이",
             {"name": "batt_mv_avg", "unit": "mV",
              "definition": "분(또는 시간 버킷)별 배터리 전압 — 평균은 관측 수 가중"},
             ["fact_sensor_minute", "agg_daily"],
             "EF_DEMO_A_001 최근 7일 배터리 전압", chart="line",
             fixed_caveats=["BatteryVoltage=0 관측은 의미 미확정(기업 확인 대기)으로 "
                            "보존되어 집계에 포함됩니다 — 0 관측 수를 함께 표시"],
             build=_t14),
    Template("coverage", "현장·장비별 수신 현황과 데이터 가용 범위",
             {"name": "rx_total", "unit": "수신 시각 수",
              "definition": "일별 distinct 수신 시각 수의 합과 관측일수"},
             ["agg_daily"], "지난주 예시 현장 수신 현황", day_level=True,
             fixed_caveats=["수신이 있다는 것이 '정상 운영'을 뜻하지 않으며, "
                            "이벤트가 없다는 것도 마찬가지입니다", CAVEAT_AVAIL],
             build=_t15),
    Template("temp_avg_top", "장비별 평균 온도 상위",
             {"name": "temp_wavg_c", "unit": "℃",
              "definition": "기간 내 전 채널 관측 수 가중평균 온도 상위 장비"},
             ["fact_sensor_minute"], "지난주 평균 온도 높은 장비 상위 3개",
             fixed_caveats=["평균은 관측 수 가중(분 평균×관측 수) 기준입니다"],
             build=_t16),
    Template("temp_min", "기간 내 최저 온도와 장비·채널",
             {"name": "min_avg_c", "unit": "℃",
              "definition": "기간 내 분 평균의 최저값 (분 안의 순간 최저가 아님)"},
             ["fact_sensor_minute"], "어제 온도가 가장 낮았던 장비 알려줘",
             fixed_caveats=["최저는 '분 평균' 기준입니다 — 분 단위 순간 최저값은 "
                            "별도 저장되지 않습니다"],
             build=_t17),
    Template("fire_obs_list", "감지·기동 상태 수신 기록 목록",
             {"name": "fire_obs", "unit": "건",
              "definition": "센서 감지·기동 상태 수신 기록을 시간순 나열 (화재 사건 목록 아님)"},
             ["fact_event_obs"], "어제 화재 알람 로그 좀 보여줘",
             fixed_caveats=[CAVEAT_SIGNAL,
                            "반복 전송이 모두 나열됩니다 — 발생 횟수가 아님"],
             build=_t18),
    Template("temp_avg_daily", "일별 평균 온도",
             {"name": "temp_avg_c", "unit": "℃/일",
              "definition": "날짜별 전 채널 가중평균 온도 (관측 없는 날 NULL)"},
             ["fact_sensor_minute"], "최근 7일 하루하루 평균 온도 알려줘",
             day_level=True,
             fixed_caveats=["평균은 관측 수 가중 기준이며, 장비 구성이 다른 날끼리의 "
                            "단순 비교는 주의가 필요합니다"],
             build=_t19),
    Template("temp_latest", "장비별 최근 수신 온도",
             {"name": "temp_avg_c", "unit": "℃",
              "definition": "기간 내 장비별 마지막 온도 수신 분과 그 분의 가중평균 온도"},
             ["fact_sensor_minute"], "최근 장비마다 마지막으로 들어온 온도 보여줘",
             fixed_caveats=["마지막 '수신' 기준 — 이후 미수신이 정상/장애인지는 "
                            "판정하지 않습니다"],
             build=_t20),
    Template("temp_over", "온도 임계 조건 분 버킷 수",
             {"name": "over_minutes", "unit": "분 버킷",
              "definition": "채널 최고값이 임계 조건을 만족한 분 버킷 수 (장비별)"},
             ["fact_sensor_minute"], "지난주 온도 45도 이상 찍힌 분 수 알려줘",
             fixed_caveats=["'분 버킷 수'입니다 — 관측 수·지속시간이 아니며 분 단위 "
                            "상한 추정입니다", "채널 8개 중 최고값 기준입니다"],
             build=_t21),
    Template("neterr_count", "네트워크 이상 신호 장비별 발생 횟수",
             {"name": "neterr_obs_n", "unit": "건",
              "definition": "네트워크 이상(기기 단절) 신호 관측 수 상위 장비 "
                            "(첫/마지막 발생 분 포함)"},
             ["fact_sensor_minute"], "지난주 네트워크 이상 있었던 장비 알려줘",
             fixed_caveats=["네트워크 이상·기기 단절 시 기록되는 신호값(-99/-100)의 "
                            "집계입니다 (기업 확인) — 센서 측정값이 아닙니다"],
             build=_t22),
    Template("neterr_daily", "네트워크 이상 신호 일별 추이",
             {"name": "neterr_obs_n", "unit": "건/일",
              "definition": "날짜별(하루 이하는 시간대별) 네트워크 이상(기기 단절) "
                            "신호 관측 수"},
             ["fact_sensor_minute"], "최근 7일 네트워크 이상 추이 보여줘", chart="bar",
             fixed_caveats=["네트워크 이상·기기 단절 시 기록되는 신호값(-99/-100)의 "
                            "집계입니다 (기업 확인) — 센서 측정값이 아닙니다"],
             build=_t23),
    Template("fire_episode_list", "확인된 화재 사건 목록",
             {"name": "episode", "unit": "건",
              "definition": "확인된 화재 사건 ID·발생 시각·확인 근거 목록"},
             ["fact_fire_incident"], "지난주 화재 알림 언제 있었는지 보여줘",
             fixed_caveats=[CAVEAT_FIRE, CAVEAT_EPISODE,
                            "end_observed=false는 종료 신호(0)가 관측되지 않은 에피소드입니다"],
             build=_t25),
    Template("temp_min_daily", "일별 최저 온도",
             {"name": "temp_min_c", "unit": "℃/일",
              "definition": "날짜별 최저 온도 (분 평균 기준, 0건 날짜 포함)"},
             ["fact_sensor_minute"], "지난주 일별 최저 온도 추이 보여줘",
             day_level=True,
             fixed_caveats=["분 단위 평균값 기준 최저입니다 (순간 최저와 다를 수 있음)"],
             build=_t26),
    Template("battery_low_top", "배터리 전압 낮은 장비 순위",
             {"name": "batt_mv_min_avg", "unit": "mV",
              "definition": "기간 내 분 평균 전압의 최저값이 낮은 장비 순 (오름차순)"},
             ["fact_sensor_minute"], "지난주 배터리 전압 낮은 장비 알려줘",
             fixed_caveats=["전압 0 관측(batt_zero_n)이 포함될 수 있습니다 — "
                            "0의 의미(방전/미장착)는 기업 확인 대기(D9)"],
             build=_t27),
    Template("battery_latest", "장비별 최근 배터리 전압",
             {"name": "batt_mv_avg", "unit": "mV",
              "definition": "기간 내 장비별 마지막 전압 수신 분과 그 평균값"},
             ["fact_sensor_minute"], "장비마다 마지막 배터리 전압 알려줘",
             build=_t28),
    Template("silent_devices", "수신이 오래 끊긴 장비",
             {"name": "last_rx", "unit": "시각",
              "definition": "기간 내 마지막 수신이 이른(오래 조용한) 장비 순 목록"},
             ["agg_daily"], "지난주에 수신 안 되는 장비 있어?", day_level=True,
             fixed_caveats=[CAVEAT_AVAIL,
                            "기간 내 수신 기준이며 장비 철거·교체 여부는 데이터로 알 수 없습니다"],
             build=_t29),
    Template("factory_overview", "현장별 현황 요약",
             {"name": "device_n", "unit": "대",
              "definition": "현장별 장비 수·수신 레코드 합·마지막 수신 시각"},
             ["agg_daily"], "이번 주 현장 목록이랑 현황 알려줘", day_level=True,
             build=_t30),
    Template("error7_daily", "일별 통신장애 추이",
             {"name": "error7_n", "unit": "건/일",
              "definition": "날짜별 error_code=7 관측 수 (0건 날짜 포함)"},
             ["fact_connectivity"], "지난주 통신장애 일별 추이 보여줘",
             build=_t31),
    Template("signals_summary", "신호 유형별 발생 요약",
             {"name": "count_n", "unit": "건",
              "definition": "기간 내 확인된 화재 사건 및 신호별 집계 (확인된 화재·"
                            "경고알람·수동격발·통신장애·네트워크 이상·끊김 구간)"},
             ["fact_fire_incident", "fact_event_obs", "fact_connectivity",
              "fact_sensor_minute"],
             "오늘 이상 알림 있었는지 요약해줘",
             fixed_caveats=["'이상' 판정 기준이 정의되기 전까지의 신호 유형별 발생 "
                            "집계입니다 — 사고·고장 판정이 아닙니다",
                            "에피소드/관측/구간은 단위가 서로 다릅니다 (행별 표기)"],
             build=_t24),
    Template("overview", "종합 현황",
             {"name": "value", "unit": "",
              "definition": "기간 보고서와 같은 계산으로 수신·화재 신호·경고알람·"
                            "수동격발·온도·배터리·단절·통신장애를 한 표로 요약"},
             ["agg_daily", "fact_event_episode", "fact_event_obs",
              "fact_connectivity", "fact_sensor_minute"],
             "예시 현장 어제 종합 현황",
             fixed_caveats=["지표마다 단위와 집계 기준이 다릅니다 (행별 표기)",
                            "'화재 신호'는 확정 사고가 아닙니다"]),
]}

DEFAULT_TOP_N = 10

from . import disruptions  # noqa: E402,F401
