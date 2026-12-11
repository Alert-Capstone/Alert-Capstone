"""정제 계층(clean_long) → 마트 4개.

"""
from __future__ import annotations

from pathlib import Path

import duckdb

from .config import Config
from . import registry

SENTINEL = "TIMESTAMP '9999-12-31 00:00:00'"


def _q(items) -> str:
    from .ingest import sql_quote
    return ", ".join(f"'{sql_quote(i)}'" for i in sorted(items))


def _clean_view(con: duckdb.DuckDBPyConnection, clean_path: Path) -> None:
    con.execute(f"""
    CREATE OR REPLACE TEMP VIEW clean AS
    SELECT * FROM '{clean_path.as_posix()}'
    """)


def build_sensor_minute(con, cfg: Config, clean_path: Path, out: Path) -> None:
    """① EF 디바이스×분. 채널별 avg/max/n 보존 (일 최댓값 계산은 max 기반)."""
    _clean_view(con, clean_path)
    ch_cols = []
    for ch in registry.TEMP_CHANNELS:
        f = f"(item_cd_norm = 'cTemp{ch}' AND NOT special_flag)"
        ch_cols.append(f"avg(value_num)  FILTER ({f}) AS temp{ch}_avg")
        ch_cols.append(f"max(value_num)  FILTER ({f}) AS temp{ch}_max")
        ch_cols.append(f"count(*)        FILTER ({f}) AS temp{ch}_n")
    b = "(item_cd_norm = 'BatteryVoltage')"
    ch_cols += [f"avg(value_num) FILTER ({b}) AS batt_mv_avg",
                f"max(value_num) FILTER ({b}) AS batt_mv_max",
                f"count(*)       FILTER ({b}) AS batt_mv_n",
                # 스키마 v2: =0 관측 수를 분 단위로 보존 — 시각 범위 질의에서
                # 일 단위 근사 없이 정확 집계 (의미는 여전히 미확정, D9)
                f"count(*)       FILTER ({b} AND value_num = 0) AS batt_zero_n",
                # 스키마 v3: 네트워크 오류값(-99/-100, 기업 확인) 관측 수 (D42)
                "count(*)       FILTER (special_flag) AS neterr_n"]
    con.execute(f"""
    COPY (
      SELECT factory_cd, device_cd, date_trunc('minute', reg_dt) AS minute,
             {", ".join(ch_cols)}
      FROM clean
      WHERE device_group = 'EF' AND value_state = 'numeric'
        AND item_cd_norm IN ({_q(registry.EF_PERIODIC)})
      GROUP BY 1, 2, 3
    ) TO '{out.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
    """)


def build_event(con, cfg: Config, clean_path: Path,
                out_obs: Path, out_episode: Path, out_snapshot: Path) -> None:
    """② 이벤트: 관측 / 에피소드 / 풀 스냅샷 후보. 관측 반복 ≠ 발생 횟수."""
    _clean_view(con, clean_path)
    ef_flags = _q(registry.EF_EVENT_FLAGS)
    all_flags = _q(registry.EVENT_FLAG_ITEMS)

    con.execute(f"""
    COPY (
      SELECT factory_cd, device_cd, device_group, item_cd_norm, reg_dt, value_num,
             CASE WHEN item_cd_norm = 'fire'       THEN 'rs_fire'
                  WHEN item_cd_norm = 'error_code' THEN 'error_code'
                  ELSE 'ef_flag' END AS event_kind
      FROM clean
      WHERE value_state = 'numeric' AND (
            (device_group = 'EF' AND item_cd_norm IN ({ef_flags}) AND value_num = 1)
         OR (device_group = 'RS' AND item_cd_norm = 'fire'        AND value_num = 1)
         OR (item_cd_norm = 'error_code' AND value_num <> 0))
    ) TO '{out_obs.as_posix()}' (FORMAT PARQUET)
    """)

    # 에피소드: 1 관측의 연속 구간. 0 관측으로 종료, gap 초과 시 분리(불확실성 보존).
    gap = int(cfg.episode_gap_seconds)
    con.execute(f"""
    COPY (
    WITH f AS (
      SELECT factory_cd, device_cd, item_cd_norm, reg_dt, value_num
      FROM clean
      WHERE item_cd_norm IN ({all_flags}) AND value_state = 'numeric'
        AND value_num IN (0, 1) AND device_group IN ('EF', 'RS')
    ), sec AS (
      -- 초 해상도 접기: 같은 초에 0과 1이 공존하면(실데이터 확인됨) '활성'으로
      -- 간주하고 mixed 표시. 순수 0초만 에피소드를 종료할 수 있다 (DECISIONS D19).
      -- date_trunc로 밀리초가 있어도 초 단위로 접는다 (검증 B 지적 Medium-2).
      SELECT factory_cd, device_cd, item_cd_norm,
             date_trunc('second', reg_dt) AS reg_dt,
             max(value_num) AS sv,
             count(*) FILTER (WHERE value_num = 1) AS ones_n,
             (min(value_num) = 0 AND max(value_num) = 1) AS mixed
      FROM f GROUP BY 1, 2, 3, 4
    ), s AS (
      SELECT *,
        lag(sv)     OVER w AS prev_v,
        lag(reg_dt) OVER w AS prev_ts,
        min(reg_dt) OVER (PARTITION BY factory_cd, device_cd, item_cd_norm) AS first_ts,
        min(CASE WHEN sv = 0 THEN reg_dt END) OVER
            (PARTITION BY factory_cd, device_cd, item_cd_norm ORDER BY reg_dt
             ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) AS next_zero_ts
      FROM sec
      WINDOW w AS (PARTITION BY factory_cd, device_cd, item_cd_norm ORDER BY reg_dt)
    ), m AS (
      SELECT *,
        CASE WHEN sv = 1 AND (prev_v IS NULL OR prev_v = 0
             OR date_diff('second', prev_ts, reg_dt) > {gap}) THEN 1 ELSE 0 END AS is_start,
        (sv = 1 AND prev_v = 1
             AND date_diff('second', prev_ts, reg_dt) > {gap}) AS by_gap
      FROM s
    ), o AS (
      SELECT *, sum(is_start) OVER (PARTITION BY factory_cd, device_cd, item_cd_norm
                                    ORDER BY reg_dt ROWS UNBOUNDED PRECEDING) AS ep_id
      FROM m
    ), eps AS (
      SELECT factory_cd, device_cd, item_cd_norm, ep_id AS episode_id,
             min(reg_dt) AS start_ts,
             max(reg_dt) AS last_one_ts,
             sum(ones_n) AS obs_n,
             coalesce(bool_or(mixed), FALSE) AS has_mixed_second,
             coalesce(bool_or(by_gap), FALSE)            AS split_by_gap,
             bool_or(is_start = 1 AND reg_dt = first_ts) AS start_censored,
             nullif(arg_max(coalesce(next_zero_ts, {SENTINEL}), reg_dt),
                    {SENTINEL})                          AS end_zero_raw
      FROM o WHERE sv = 1
      GROUP BY 1, 2, 3, 4
    ), eps2 AS (
      -- gap으로 분리된 선행 에피소드의 '다음 0'이 후속 에피소드 너머를 가리키면
      -- 그 0은 이 에피소드의 종료가 아니다 → 종료 미관측 처리 (검증 A 지적 A-2)
      SELECT *, lead(start_ts) OVER (PARTITION BY factory_cd, device_cd, item_cd_norm
                                     ORDER BY start_ts) AS next_start_ts
      FROM eps
    )
    SELECT factory_cd, device_cd, item_cd_norm, episode_id, start_ts, last_one_ts,
           obs_n, has_mixed_second, split_by_gap, start_censored,
           CASE WHEN end_zero_raw IS NOT NULL AND next_start_ts IS NOT NULL
                     AND end_zero_raw > next_start_ts THEN NULL
                ELSE end_zero_raw END AS end_zero_ts,
           (CASE WHEN end_zero_raw IS NOT NULL AND next_start_ts IS NOT NULL
                      AND end_zero_raw > next_start_ts THEN NULL
                 ELSE end_zero_raw END) IS NOT NULL AS end_observed
    FROM eps2
    ) TO '{out_episode.as_posix()}' (FORMAT PARQUET)
    """)

    # 풀 스냅샷 후보: 같은 초에 distinct 항목 수 ≥ 기준 (패킷 ID 부재 — 후보일 뿐)
    con.execute(f"""
    COPY (
      SELECT factory_cd, device_cd, reg_dt,
             count(DISTINCT item_cd_norm) AS n_items,
             coalesce(bool_or(item_cd_norm = 'ESystemFire' AND value_num = 1), FALSE)
               AS fire_flag
      FROM clean WHERE device_group = 'EF'
      GROUP BY 1, 2, 3
      HAVING count(DISTINCT item_cd_norm) >= {int(cfg.snapshot_min_items)}
    ) TO '{out_snapshot.as_posix()}' (FORMAT PARQUET)
    """)


def build_connectivity(con, cfg: Config, clean_path: Path, out: Path) -> None:
    """③ 수신 공백 기반 '추정' 단절 + error_code=7 명시 장애 (구분 저장)."""
    _clean_view(con, clean_path)
    groups = _q(cfg.gap_groups)
    gap = int(cfg.gap_seconds)
    con.execute(f"""
    COPY (
    WITH rx AS (
      SELECT DISTINCT factory_cd, device_cd, reg_dt
      FROM clean WHERE device_group IN ({groups})
    ), g AS (
      SELECT factory_cd, device_cd, reg_dt AS last_seen,
             lead(reg_dt) OVER (PARTITION BY factory_cd, device_cd ORDER BY reg_dt)
               AS next_seen
      FROM rx
    ), dataset_end AS (SELECT max(reg_dt) AS ts FROM clean)
    SELECT factory_cd, device_cd, 'gap_inferred' AS kind,
           last_seen AS last_seen_ts, next_seen AS next_seen_ts,
           date_diff('second', last_seen, next_seen) AS gap_seconds,
           FALSE AS is_open, TRUE AS is_estimated
    FROM g
    WHERE next_seen IS NOT NULL
      AND date_diff('second', last_seen, next_seen) > {gap}
    UNION ALL
    -- 최종 관측 후: 후보로만 표시 (기본 집계 제외, 무조건 단절로 취급하지 않음)
    SELECT factory_cd, device_cd, 'trailing_open_candidate',
           max(reg_dt), NULL,
           date_diff('second', max(reg_dt), (SELECT ts FROM dataset_end)),
           TRUE, TRUE
    FROM rx GROUP BY 1, 2
    HAVING date_diff('second', max(reg_dt), (SELECT ts FROM dataset_end)) > {gap}
    UNION ALL
    SELECT factory_cd, device_cd, 'error_code7',
           reg_dt, NULL, NULL, NULL, FALSE
    FROM clean
    WHERE item_cd_norm = 'error_code' AND value_state = 'numeric' AND value_num = 7
    ) TO '{out.as_posix()}' (FORMAT PARQUET)
    """)


def build_agg_daily(con, cfg: Config, clean_path: Path, obs_path: Path,
                    episode_path: Path, snapshot_path: Path, conn_path: Path,
                    out: Path) -> None:
    """④ 디바이스×일. 하위 집계를 각각 만든 뒤 결합(다대다 JOIN 부풀림 방지)."""
    _clean_view(con, clean_path)
    fire_items = _q(registry.DETECTION_STATE_ITEMS)
    trailing_sql = ""
    if cfg.include_trailing_outage:
        trailing_sql = """
        UNION ALL
        SELECT factory_cd, device_cd, last_seen_ts,
               last_seen_ts + gap_seconds * INTERVAL 1 SECOND AS next_seen_ts
        FROM conn WHERE kind = 'trailing_open_candidate'
        """
    con.execute(f"""
    COPY (
    WITH
    conn AS (SELECT * FROM '{conn_path.as_posix()}'),
    cov AS (
      SELECT factory_cd, device_cd,
             split_part(device_cd, '_', 1) AS device_group,
             CAST(reg_dt AS DATE) AS date,
             count(DISTINCT reg_dt) AS rx_n,
             min(reg_dt) AS first_rx, max(reg_dt) AS last_rx,
             date_diff('second', min(reg_dt), max(reg_dt)) AS coverage_seconds
      FROM clean GROUP BY 1, 2, 3, 4
    ),
    sensor AS (
      SELECT factory_cd, device_cd, CAST(reg_dt AS DATE) AS date,
             max(value_num)  FILTER (item_cd_norm LIKE 'cTemp%' AND NOT special_flag)
               AS temp_max_c,
             count(*)        FILTER (item_cd_norm LIKE 'cTemp%' AND NOT special_flag)
               AS temp_obs_n,
             avg(value_num)  FILTER (item_cd_norm = 'BatteryVoltage') AS batt_mv_avg,
             count(*)        FILTER (item_cd_norm = 'BatteryVoltage') AS batt_mv_n,
             count(*)        FILTER (item_cd_norm = 'BatteryVoltage' AND value_num = 0)
               AS batt_zero_n
      FROM clean
      WHERE device_group = 'EF' AND value_state = 'numeric'
      GROUP BY 1, 2, 3
    ),
    ev AS (
      SELECT factory_cd, device_cd, CAST(reg_dt AS DATE) AS date,
             count(*) FILTER (event_kind = 'rs_fire')                       AS rs_fire_obs_n,
             count(*) FILTER (item_cd_norm = 'ESystemFire')                 AS ef_fire_obs_n,
             count(*) FILTER (item_cd_norm = 'eSystemWarning')              AS warn_obs_n,
             count(*) FILTER (item_cd_norm IN ('eSystemManualA','eSystemManualB'))
               AS manual_obs_n,
             count(*) FILTER (event_kind = 'error_code')                    AS error_obs_n,
             count(*) FILTER (event_kind = 'error_code' AND value_num = 7)  AS error7_obs_n
      FROM '{obs_path.as_posix()}' GROUP BY 1, 2, 3
    ),
    ep AS (
      SELECT factory_cd, device_cd, CAST(start_ts AS DATE) AS date,
             count(*) FILTER (item_cd_norm IN ({fire_items}))     AS signal_episode_start_n,
             count(*) FILTER (item_cd_norm NOT IN ({fire_items})) AS other_episode_start_n
      FROM '{episode_path.as_posix()}' GROUP BY 1, 2, 3
    ),
    snap AS (
      SELECT factory_cd, device_cd, CAST(reg_dt AS DATE) AS date,
             count(*) AS snapshot_n
      FROM '{snapshot_path.as_posix()}' GROUP BY 1, 2, 3
    ),
    gaps AS (
      SELECT factory_cd, device_cd, last_seen_ts, next_seen_ts
      FROM conn WHERE kind = 'gap_inferred'
      {trailing_sql}
    ),
    gap_days AS (
      SELECT factory_cd, device_cd, last_seen_ts, next_seen_ts,
             unnest(generate_series(CAST(CAST(last_seen_ts AS DATE) AS TIMESTAMP),
                                    CAST(CAST(next_seen_ts AS DATE) AS TIMESTAMP),
                                    INTERVAL 1 DAY)) AS day_ts
      FROM gaps
    ),
    outage AS (
      SELECT factory_cd, device_cd, CAST(day_ts AS DATE) AS date,
             sum(portion) AS outage_seconds_est,
             count(*)     AS outage_n
      FROM (
        SELECT *, date_diff('second',
                    greatest(last_seen_ts, day_ts),
                    least(next_seen_ts, day_ts + INTERVAL 1 DAY)) AS portion
        FROM gap_days) t
      WHERE portion > 0
      GROUP BY 1, 2, 3
    )
    , base AS (
      -- 수신이 전혀 없는 날에도 단절 시간이 유실되지 않도록 키 합집합 사용
      SELECT factory_cd, device_cd, date FROM cov
      UNION
      SELECT factory_cd, device_cd, date FROM outage
    )
    SELECT base.factory_cd, base.device_cd,
           split_part(base.device_cd, '_', 1) AS device_group, base.date,
           coalesce(cov.rx_n, 0) AS rx_n,
           cov.first_rx, cov.last_rx, cov.coverage_seconds,
           sensor.temp_max_c, sensor.temp_obs_n,
           sensor.batt_mv_avg, sensor.batt_mv_n, sensor.batt_zero_n,
           coalesce(ev.rs_fire_obs_n, 0)  AS rs_fire_obs_n,
           coalesce(ev.ef_fire_obs_n, 0)  AS ef_fire_obs_n,
           coalesce(ev.warn_obs_n, 0)     AS warn_obs_n,
           coalesce(ev.manual_obs_n, 0)   AS manual_obs_n,
           coalesce(ev.error_obs_n, 0)    AS error_obs_n,
           coalesce(ev.error7_obs_n, 0)   AS error7_obs_n,
           coalesce(ep.signal_episode_start_n, 0)  AS signal_episode_start_n,
           coalesce(ep.other_episode_start_n, 0) AS other_episode_start_n,
           coalesce(snap.snapshot_n, 0)   AS snapshot_n,
           coalesce(outage.outage_seconds_est, 0) AS outage_seconds_est,
           coalesce(outage.outage_n, 0)   AS outage_n
    FROM base
    LEFT JOIN cov    USING (factory_cd, device_cd, date)
    LEFT JOIN sensor USING (factory_cd, device_cd, date)
    LEFT JOIN ev     USING (factory_cd, device_cd, date)
    LEFT JOIN ep     USING (factory_cd, device_cd, date)
    LEFT JOIN snap   USING (factory_cd, device_cd, date)
    LEFT JOIN outage USING (factory_cd, device_cd, date)
    ) TO '{out.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
    """)


MART_FILES = ["fact_sensor_minute.parquet", "fact_event_obs.parquet",
              "fact_event_episode.parquet", "fact_event_snapshot.parquet",
              "fact_connectivity.parquet", "agg_daily.parquet"]


def build_all(con, cfg: Config, clean_path: Path, staging_dir: Path) -> None:
    p = {n: staging_dir / n for n in MART_FILES}
    build_sensor_minute(con, cfg, clean_path, p["fact_sensor_minute.parquet"])
    build_event(con, cfg, clean_path, p["fact_event_obs.parquet"],
                p["fact_event_episode.parquet"], p["fact_event_snapshot.parquet"])
    build_connectivity(con, cfg, clean_path, p["fact_connectivity.parquet"])
    build_agg_daily(con, cfg, clean_path, p["fact_event_obs.parquet"],
                    p["fact_event_episode.parquet"], p["fact_event_snapshot.parquet"],
                    p["fact_connectivity.parquet"], p["agg_daily.parquet"])
