"""데이터 품질 검증: 불변식·마트 대조를 산출물과 독립 SQL로 확인한다.

promote 전에 호출되어 실패 시 예외 → 기존 산출물 보존.
"""
from __future__ import annotations

from pathlib import Path

import duckdb

from .config import Config
from . import registry
from .marts import _q


class ValidationError(Exception):
    pass


def _p(d: Path, name: str) -> str:
    return (d / name).as_posix()


def validate(con: duckdb.DuckDBPyConnection, cfg: Config, d: Path,
             counts: dict | None = None, raw_paths: list[Path] | None = None) -> list[dict]:
    """d: 산출물 디렉터리. counts: ingest 집계(없으면 생략 가능한 검사만).
    반환: [{check, passed, detail}]. 실패가 있으면 ValidationError."""
    checks: list[dict] = []

    def add(name: str, passed: bool, detail: str = "") -> None:
        checks.append({"check": name, "passed": bool(passed), "detail": detail})

    clean = _p(d, "clean_long.parquet")
    quarantine = _p(d, "quarantine.parquet")

    # 1) 행수 정합: 원본 = 중복제거 + clean + quarantine (원본 재집계로 독립 확인)
    if counts is not None and raw_paths:
        files = ", ".join(f"'{p.as_posix()}'" for p in raw_paths)
        raw_n = con.execute(
            f"SELECT count(*) FROM read_csv([{files}], header=true, all_varchar=true)"
        ).fetchone()[0]
        total = counts["duplicates_removed"] + counts["clean_rows"] + counts["quarantined_rows"]
        add("reconciliation_raw_rows", raw_n == counts["raw_rows"] == total,
            f"raw_recount={raw_n}, counts={counts}")

    # 2) value_state 분할 합 = clean 행수
    n_clean, n_states = con.execute(f"""
      SELECT (SELECT count(*) FROM '{clean}'),
             (SELECT count(*) FROM '{clean}'
              WHERE value_state IN ('numeric','empty','whitespace','non_numeric','null'))
    """).fetchone()
    add("value_state_partition", n_clean == n_states, f"clean={n_clean}, states={n_states}")

    # 3) 격리 사유 유효성
    bad_q = con.execute(f"""
      SELECT count(*) FROM '{quarantine}'
      WHERE reason NOT IN ('missing_identifier','bad_reg_dt')""").fetchone()[0]
    add("quarantine_reasons", bad_q == 0, f"invalid_reason_rows={bad_q}")

    mart_exists = (d / "fact_sensor_minute.parquet").is_file()
    if mart_exists:
        minute = _p(d, "fact_sensor_minute.parquet")
        episode = _p(d, "fact_event_episode.parquet")
        conn = _p(d, "fact_connectivity.parquet")
        agg = _p(d, "agg_daily.parquet")
        obs = _p(d, "fact_event_obs.parquet")

        # 4) 분 마트 grain 고유성
        dup = con.execute(f"""
          SELECT count(*) FROM (SELECT factory_cd, device_cd, minute FROM '{minute}'
                                GROUP BY 1,2,3 HAVING count(*)>1)""").fetchone()[0]
        add("minute_grain_unique", dup == 0, f"dup_keys={dup}")

        # 5) 분 마트 관측 수 = clean 원천 관측 수 (채널별 독립 대조)
        ch_checks = []
        for ch in ["A1", "B4"]:  # 대표 2채널 전수 대조 (나머지는 합계 대조)
            a, b = con.execute(f"""
              SELECT (SELECT coalesce(sum(temp{ch}_n),0) FROM '{minute}'),
                     (SELECT count(*) FROM '{clean}'
                      WHERE device_group='EF' AND item_cd_norm='cTemp{ch}'
                        AND value_state='numeric' AND NOT special_flag)""").fetchone()
            ch_checks.append((ch, a, b, a == b))
        tot_a, tot_b = con.execute(f"""
          SELECT (SELECT coalesce(sum({'+'.join(f'temp{c}_n' for c in registry.TEMP_CHANNELS)}
                         + batt_mv_n),0) FROM '{minute}'),
                 (SELECT count(*) FROM '{clean}'
                  WHERE device_group='EF' AND value_state='numeric'
                    AND ((item_cd_norm LIKE 'cTemp%' AND NOT special_flag)
                         OR item_cd_norm='BatteryVoltage'))""").fetchone()
        add("minute_obs_count_match",
            all(c[3] for c in ch_checks) and tot_a == tot_b,
            f"per_channel={ch_checks}, total=({tot_a},{tot_b})")

        # 5b) batt_zero_n 무결성: 0 ≤ zero ≤ n, 분 마트 합 = agg_daily 합 (스키마 v2)
        bad_zero, zsum_minute, zsum_daily = con.execute(f"""
          SELECT (SELECT count(*) FROM '{minute}'
                  WHERE batt_zero_n < 0 OR batt_zero_n > batt_mv_n),
                 (SELECT coalesce(sum(batt_zero_n), 0) FROM '{minute}'),
                 (SELECT coalesce(sum(batt_zero_n), 0) FROM '{agg}')""").fetchone()
        add("batt_zero_integrity", bad_zero == 0 and zsum_minute == zsum_daily,
            f"bad_rows={bad_zero}, minute_sum={zsum_minute}, daily_sum={zsum_daily}")

        # 5c) neterr_n 무결성 (스키마 v3): 음수 없음, 분 마트 합 = 정제 계층의
        #     EF 주기 항목 특수값(-99/-100, 네트워크 오류) 관측 수
        bad_ne, ne_minute, ne_clean = con.execute(f"""
          SELECT (SELECT count(*) FROM '{minute}' WHERE neterr_n < 0),
                 (SELECT coalesce(sum(neterr_n), 0) FROM '{minute}'),
                 (SELECT count(*) FROM '{clean}'
                  WHERE device_group = 'EF' AND value_state = 'numeric'
                    AND special_flag
                    AND item_cd_norm IN ({_q(registry.EF_PERIODIC)}))""").fetchone()
        add("neterr_integrity", bad_ne == 0 and ne_minute == ne_clean,
            f"bad_rows={bad_ne}, minute_sum={ne_minute}, clean_count={ne_clean}")

        # 6) 에피소드 무결성
        bad_ep = con.execute(f"""
          SELECT count(*) FROM '{episode}'
          WHERE obs_n < 1 OR start_ts > last_one_ts
             OR (end_zero_ts IS NOT NULL AND end_zero_ts <= last_one_ts)
             OR (end_observed AND end_zero_ts IS NULL)
             OR (NOT end_observed AND end_zero_ts IS NOT NULL)""").fetchone()[0]
        add("episode_integrity", bad_ep == 0, f"bad_rows={bad_ep}")

        # 7) 에피소드 1 관측 수 합 = 이벤트 플래그 1 관측 수 (독립 대조)
        ep_sum, flag_ones = con.execute(f"""
          SELECT (SELECT coalesce(sum(obs_n),0) FROM '{episode}'),
                 (SELECT count(*) FROM '{clean}'
                  WHERE item_cd_norm IN ({", ".join(f"'{i}'" for i in sorted(registry.EVENT_FLAG_ITEMS))})
                    AND value_state='numeric' AND value_num=1
                    AND device_group IN ('EF','RS'))""").fetchone()
        add("episode_obs_sum_match", ep_sum == flag_ones, f"({ep_sum},{flag_ones})")

        # 8) 단절 구간: 기준 초과·비음수·디바이스 내 비중첩
        bad_gap = con.execute(f"""
          SELECT count(*) FROM '{conn}'
          WHERE kind='gap_inferred'
            AND (gap_seconds <= {int(cfg.gap_seconds)} OR gap_seconds < 0
                 OR next_seen_ts <= last_seen_ts)""").fetchone()[0]
        overlap = con.execute(f"""
          SELECT count(*) FROM (
            SELECT next_seen_ts,
                   lead(last_seen_ts) OVER (PARTITION BY factory_cd, device_cd
                                            ORDER BY last_seen_ts) AS nxt
            FROM '{conn}' WHERE kind='gap_inferred')
          WHERE nxt IS NOT NULL AND nxt < next_seen_ts""").fetchone()[0]
        add("connectivity_intervals", bad_gap == 0 and overlap == 0,
            f"bad_gap={bad_gap}, overlaps={overlap}")

        # 9) agg_daily 키 고유성
        dup2 = con.execute(f"""
          SELECT count(*) FROM (SELECT factory_cd, device_cd, date FROM '{agg}'
                                GROUP BY 1,2,3 HAVING count(*)>1)""").fetchone()[0]
        add("agg_daily_key_unique", dup2 == 0, f"dup_keys={dup2}")

        # 10) agg_daily 교차 대조 (JOIN 부풀림·일 분할 오류 감지)
        fire_a, fire_b = con.execute(f"""
          SELECT (SELECT coalesce(sum(rs_fire_obs_n),0) FROM '{agg}'),
                 (SELECT count(*) FROM '{clean}'
                  WHERE device_group='RS' AND item_cd_norm='fire'
                    AND value_state='numeric' AND value_num=1)""").fetchone()
        kinds = "'gap_inferred','trailing_open_candidate'" \
            if cfg.include_trailing_outage else "'gap_inferred'"
        out_a, out_b = con.execute(f"""
          SELECT (SELECT coalesce(sum(outage_seconds_est),0) FROM '{agg}'),
                 (SELECT coalesce(sum(gap_seconds),0) FROM '{conn}'
                  WHERE kind IN ({kinds}))""").fetchone()
        tmax_a, tmax_b = con.execute(f"""
          SELECT (SELECT max(temp_max_c) FROM '{agg}'),
                 (SELECT max(value_num) FROM '{clean}'
                  WHERE device_group='EF' AND item_cd_norm LIKE 'cTemp%'
                    AND value_state='numeric' AND NOT special_flag)""").fetchone()
        wavg = con.execute(f"""
          SELECT abs(coalesce((SELECT sum(batt_mv_avg*batt_mv_n) FROM '{agg}'),0)
               - coalesce((SELECT sum(value_num) FROM '{clean}'
                           WHERE device_group='EF' AND item_cd_norm='BatteryVoltage'
                             AND value_state='numeric'),0))""").fetchone()[0]
        add("agg_cross_check",
            fire_a == fire_b and out_a == out_b
            and (tmax_a == tmax_b or (tmax_a is None and tmax_b is None))
            and wavg < 1e-3,
            f"fire=({fire_a},{fire_b}), outage=({out_a},{out_b}), "
            f"tmax=({tmax_a},{tmax_b}), batt_weighted_diff={wavg}")

        # 11) 이벤트 관측 대조
        ev_a, ev_b = con.execute(f"""
          SELECT (SELECT count(*) FROM '{obs}' WHERE event_kind='rs_fire'),
                 (SELECT count(*) FROM '{clean}'
                  WHERE device_group='RS' AND item_cd_norm='fire'
                    AND value_state='numeric' AND value_num=1)""").fetchone()
        add("event_obs_match", ev_a == ev_b, f"({ev_a},{ev_b})")

    failed = [c for c in checks if not c["passed"]]
    if failed:
        raise ValidationError(f"검증 실패 {len(failed)}건: {failed}")
    return checks


def quality_report(con: duckdb.DuckDBPyConnection, cfg: Config, d: Path,
                   counts: dict) -> dict:
    """품질 리포트: 상태 분포, 특수값, 미등록 ITEM_CD, 허용값 위반 등."""
    clean = _p(d, "clean_long.parquet")
    states = dict(con.execute(
        f"SELECT value_state, count(*) FROM '{clean}' GROUP BY 1").fetchall())
    recovered = con.execute(
        f"SELECT count(*) FROM '{clean}' WHERE recovered_neg").fetchone()[0]
    special = con.execute(f"""
        SELECT item_cd_norm, value_num, count(*) FROM '{clean}'
        WHERE special_flag GROUP BY 1,2 ORDER BY 3 DESC""").fetchall()
    batt_zero = con.execute(f"""
        SELECT count(*) FROM '{clean}'
        WHERE item_cd_norm='BatteryVoltage' AND value_num=0""").fetchone()[0]

    from .ingest import sql_quote
    known = registry.load_known_items(cfg.profile_csv)
    if known is not None:
        unknown = con.execute(f"""
          SELECT item_cd, count(*) FROM '{clean}'
          WHERE item_cd NOT IN ({", ".join(f"'{sql_quote(i)}'" for i in sorted(known))})
          GROUP BY 1 ORDER BY 2 DESC""").fetchall()
        unknown_items = [{"item_cd": i, "rows": n} for i, n in unknown]
    else:
        unknown_items = "registry_missing (sensor_profile.csv 없음 — 검사 생략)"

    violations = []
    for item, allowed in sorted(registry.ALLOWED_VALUES.items()):
        n = con.execute(f"""
          SELECT count(*) FROM '{clean}'
          WHERE item_cd_norm='{sql_quote(item)}' AND value_state='numeric'
            AND value_num NOT IN ({", ".join(str(v) for v in sorted(allowed))})
        """).fetchone()[0]
        if n:
            violations.append({"item_cd_norm": item, "rows": n})

    no_cast_failures = con.execute(
        f"SELECT count(*) FROM '{clean}' WHERE no IS NULL").fetchone()[0]

    return {
        "row_counts": counts,
        "value_states": states,
        "recovered_negatives": recovered,
        "special_values": [{"item": i, "value": v, "rows": n} for i, v, n in special],
        "batteryvoltage_zero_rows": batt_zero,
        "no_cast_failures": no_cast_failures,
        "unknown_item_cds": unknown_items,
        "allowed_value_violations": violations,
        "timezone_assumption": cfg.timezone_assumption,
        "notes": [
            "빈 값(empty)은 삭제하지 않고 보존 — 센서 집계에서만 제외",
            "special_flag(-99/-100)는 네트워크 이상·기기 단절 신호 — cTemp* 집계에서만 제외 (DECISIONS D8·D42, 기업 확인 완료)",
            "RS battery=0은 정상(0=Normal). BatteryVoltage=0은 의미 미확정 — 보존",
        ],
    }
