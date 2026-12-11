"""text-to-SQL 실행 전용 자식 프로세스 워커 (3-B 실행 격리).

부모가 multiprocessing(spawn)으로 이 모듈의 run_worker를 실행한다.
타임아웃 시 부모가 프로세스를 terminate()하므로 확실한 종료 경로가 보장된다.

절차 (TEXT_TO_SQL_CONTRACT §7):
  1) 인메모리 duckdb + 자원 제한
  2) 스냅샷 parquet에서 '스코프 적용 서브셋'을 물리 테이블(v_*)로 구체화
     — 신뢰된 준비 작업 (경로·기간·현장·장비는 애플리케이션이 검증한 값)
  3) SET enable_external_access=false + lock_configuration=true
     → 이후 read_parquet/ATTACH/외부 접근은 엔진 수준에서 차단 (unset 불가)
  4) 검증된 SQL을 행 상한 래퍼로 감싸 실행

의존성을 최소화한다(duckdb·표준 라이브러리만) — spawn 재임포트 비용/부작용 방지.
"""
from __future__ import annotations

import json

# 뷰별 (원천 parquet 파일명, 시간 컬럼) — 고정 매핑 (신뢰 설정)
VIEW_SOURCES = {
    "v_sensor_minute": ("fact_sensor_minute.parquet", "minute"),
    "v_event_obs": ("fact_event_obs.parquet", "reg_dt"),
    "v_event_episode": ("fact_event_episode.parquet", "start_ts"),
    "v_connectivity": ("fact_connectivity.parquet", "last_seen_ts"),
    "v_agg_daily": ("agg_daily.parquet", "date"),
}

MAX_RESPONSE_BYTES = 1_000_000


def _esc(s: str) -> str:
    return str(s).replace("'", "''")


def run_worker(payload: dict, conn) -> None:
    """payload: {marts_dir, views: [...], start, end, dstart, dend,
    factory, device, sql, row_cap, memory_limit, threads}"""
    try:
        import duckdb
        con = duckdb.connect()
        con.execute(f"SET threads={int(payload.get('threads', 2))}")
        con.execute(f"SET memory_limit='{_esc(payload.get('memory_limit', '1GB'))}'")

        collection_filters = []
        for field, key in (('factory_cd', 'factory_cds'), ('device_cd', 'device_cds')):
            if payload.get(key) is not None:
                con.execute(f'CREATE TEMP TABLE allowed_{field} AS SELECT unnest(?::VARCHAR[]) AS code', [payload[key]])
                collection_filters.append(f'{field} IN (SELECT code FROM allowed_{field})')
        collection_where = ' AND '.join(collection_filters) or 'TRUE'

        for view in payload["views"]:
            fname, tcol = VIEW_SOURCES[view]   # 허용목록 밖 뷰는 KeyError → 오류
            path = _esc(payload["marts_dir"].rstrip("/\\") + "/" + fname)
            if view == "v_agg_daily":
                lo, hi = payload["dstart"], payload["dend"]
                tfilter = (f"{tcol} >= DATE '{_esc(lo)}' "
                           f"AND {tcol} < DATE '{_esc(hi)}'")
            elif view == "v_connectivity":
                # 기간과 '겹치는' 구간 포함 (기간 이전 시작 허용)
                tfilter = (f"(next_seen_ts IS NULL OR next_seen_ts > "
                           f"TIMESTAMP '{_esc(payload['start'])}') "
                           f"AND last_seen_ts < TIMESTAMP '{_esc(payload['end'])}'")
            else:
                tfilter = (f"{tcol} >= TIMESTAMP '{_esc(payload['start'])}' "
                           f"AND {tcol} < TIMESTAMP '{_esc(payload['end'])}'")
            scope = list(collection_filters)
            if payload.get("factory"):
                scope.append(f"factory_cd = '{_esc(payload['factory'])}'")
            if payload.get("device"):
                scope.append(f"device_cd = '{_esc(payload['device'])}'")
            where = " AND ".join([tfilter] + scope)
            extra = ""
            if view == "v_connectivity":
                # gap_seconds는 기간 밖 구간을 포함할 수 있어(겹침 포함 정책),
                # 기간 합산용으로 클립된 컬럼을 미리 계산해 제공한다 (최종 A F-3).
                s, en = _esc(payload["start"]), _esc(payload["end"])
                extra = (", CASE WHEN kind = 'gap_inferred' THEN "
                         f"date_diff('second', greatest(last_seen_ts, TIMESTAMP '{s}'), "
                         f"least(next_seen_ts, TIMESTAMP '{en}')) END AS gap_seconds_clipped")
            con.execute(f"CREATE TABLE {view} AS "
                        f"SELECT *{extra} FROM read_parquet('{path}') WHERE {where}")
            if view == "v_agg_daily":
                columns = [c[0] for c in con.execute("DESCRIBE v_agg_daily").fetchall()]
                if "fire_episode_start_n" in columns:
                    con.execute("ALTER TABLE v_agg_daily RENAME COLUMN "
                                "fire_episode_start_n TO signal_episode_start_n")

        # 이후 모든 외부 접근(파일·네트워크·확장 설치/로드) 엔진 차단 + 설정 잠금
        con.execute("SET enable_external_access = false")
        con.execute("SET lock_configuration = true")

        cap = int(payload["row_cap"])
        wrapped = f"SELECT * FROM ({payload['sql']}) __t2sql LIMIT {cap + 1}"
        cur = con.execute(wrapped)
        rows = cur.fetchmany(cap + 1)
        cols = [d[0] for d in cur.description]
        truncated = len(rows) > cap
        rows = [[_jsonable(v) for v in r] for r in rows[:cap]]
        out = {"ok": True, "columns": cols, "rows": rows, "truncated": truncated}
        if len(json.dumps(out, default=str)) > MAX_RESPONSE_BYTES:
            out = {"ok": False, "code": "error",
                   "error": f"응답 크기 상한({MAX_RESPONSE_BYTES}B) 초과 — "
                            "집계 수준을 높이거나 기간을 줄이세요"}
        conn.send(out)
    except Exception as e:   # noqa: BLE001 — 자식 경계에서 구조화해 부모로 전달
        try:
            conn.send({"ok": False, "code": "error",
                       "error": f"{type(e).__name__}: {e}"})
        except Exception:
            pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _jsonable(v):
    import datetime
    if isinstance(v, (datetime.datetime, datetime.date)):
        return v.isoformat(sep=" ") if isinstance(v, datetime.datetime) else v.isoformat()
    if isinstance(v, float):
        import math
        return None if (math.isnan(v) or math.isinf(v)) else v
    return v
