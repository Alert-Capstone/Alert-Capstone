"""질의 실행기 — 허용 마트만 등록된 DuckDB 인메모리 세션.

쓰기 방지의 실체: 영속 DB read_only 모드가 아니라, (1) 질의 계층이 등록된
SELECT 템플릿만 실행하고 (2) 초기 CREATE VIEW(마트 등록)만 쓰기성 작업이라는 것.
raw CSV·clean_long·obs_settings는 등록하지 않는다.

버전 일관성: 세션 시작 시 run_log.jsonl의 마지막 success run_id를 기록하고
각 실행 직후 재확인 — 달라지면 결과를 버리고 EtlConflict (서로 다른 ETL 실행의
마트를 섞어 읽는 것을 방지). 다중 질의 프로세스+ETL 동시 레이스까지는 보장하지
않음(1단계 D20과 동일 한계).
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import duckdb

ALLOWED_MARTS = ("fact_sensor_minute", "fact_event_obs", "fact_event_episode",
                 "fact_event_snapshot", "fact_connectivity", "agg_daily")


class QueryError(Exception):
    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code = code


def resolve_marts_dir(marts_dir: str | Path) -> tuple[Path, str | None, str]:
    """CURRENT 포인터가 있으면 불변 스냅샷(runs/<id>)을, 없으면 flat 디렉터리를
    반환한다. 반환: (실제 디렉터리, 버전 id, 'snapshot'|'flat').

    스냅샷은 승격 완료 후 절대 수정되지 않으므로, 한 세션의 모든 질의가
    같은 버전을 읽는다 (프로세스 간 ETL 승격과도 안전 — 3-A)."""
    base = Path(marts_dir)
    cur = base / "CURRENT"
    if cur.is_file():
        try:
            meta = json.loads(cur.read_text(encoding="utf-8"))
            snap = base / meta["path"]
        except (json.JSONDecodeError, KeyError) as e:
            raise QueryError("config_error", f"CURRENT 포인터 손상: {e}")
        if not snap.is_dir():
            raise QueryError("config_error", f"스냅샷 디렉터리 없음: {snap}")
        return snap, meta.get("run_id"), "snapshot"
    return base, None, "flat"


class Executor:
    def __init__(self, marts_dir: str | Path, timeout_s: float = 30,
                 row_limit: int = 2000, scope=None):
        self.base_dir = Path(marts_dir)
        self.marts_dir, snap_ver, self.mode = resolve_marts_dir(marts_dir)
        self.timeout_s = timeout_s
        self.row_limit = row_limit
        self.con = duckdb.connect()   # 인메모리 — 마트 파일 자체는 수정 불가 구조
        from .fire_incidents import FireLedger
        try:
            self.fire_ledger = FireLedger(self.base_dir)
            fs = getattr(scope, 'factory_cds', None)
            ds = getattr(scope, 'device_cds', None)
            if fs is not None or ds is not None:
                self.fire_ledger.events = [e for e in self.fire_ledger.events
                    if (fs is None or e['factory_cd'] in fs)
                    and (ds is None or e.get('device_cd') in ds)]
            self.fire_ledger.register(self.con)
        except (ValueError, KeyError, TypeError, OSError) as e:
            self.con.close()
            raise QueryError("config_error", f"화재 사건 원장 오류: {e}") from e
        for name in ALLOWED_MARTS:
            path = self.marts_dir / f"{name}.parquet"   # 신뢰된 설정 + 고정 파일명
            if not path.is_file():
                raise QueryError("config_error", f"마트 파일 없음: {path}")
            esc = path.as_posix().replace("'", "''")
            try:
                self.con.execute(
                    f"CREATE VIEW {name} AS SELECT * FROM read_parquet('{esc}')")
                self.con.execute(f"SELECT count(*) FROM {name} LIMIT 1")
                if name == "agg_daily":
                    cols = [c[0] for c in self.con.execute("DESCRIBE agg_daily").fetchall()]
                    if "fire_episode_start_n" in cols:
                        self.con.execute(
                            "CREATE OR REPLACE VIEW agg_daily AS SELECT * RENAME "
                            "(fire_episode_start_n AS signal_episode_start_n) "
                            f"FROM read_parquet('{esc}')")
            except duckdb.Error as e:
                raise QueryError("broken_mart", f"{name} 읽기 실패: {e}")
        # 스키마 v2 감지: 구버전 마트는 0 채움으로 가장하지 않고 재생성 안내
        cols = [r[0] for r in
                self.con.execute("DESCRIBE fact_sensor_minute").fetchall()]
        self.has_batt_zero = "batt_zero_n" in cols
        self.has_neterr = "neterr_n" in cols   # 스키마 v3 (D42)
        self.version = snap_ver if self.mode == "snapshot" else self._latest_run_id()
        self._available_range = self.con.execute('SELECT min(date), max(date) FROM agg_daily').fetchone()
        # 집계 뒤 행을 걸러내면 합계/순위가 이미 다른 지역을 포함한다.
        # 모든 마트의 입력 뷰부터 동일한 검증 범위로 제한한다.
        predicates = []
        for key, values in (('factory_cd', fs), ('device_cd', ds)):
            if values is not None:
                self.con.execute(f'CREATE TEMP TABLE allowed_{key} AS SELECT unnest(?::VARCHAR[]) AS code', [values])
                predicates.append(f'{key} IN (SELECT code FROM allowed_{key})')
        if predicates:
            where = ' AND '.join(predicates)
            for name in ALLOWED_MARTS:
                path = (self.marts_dir / f'{name}.parquet').as_posix().replace("'", "''")
                cols = self.con.execute(f"DESCRIBE SELECT * FROM read_parquet('{path}')").fetchall()
                rename = ' RENAME (fire_episode_start_n AS signal_episode_start_n)' if name=='agg_daily' and any(c[0]=='fire_episode_start_n' for c in cols) else ''
                self.con.execute(f"CREATE OR REPLACE VIEW {name} AS SELECT *{rename} FROM read_parquet('{path}') WHERE {where}")

    def close(self) -> None:
        try:
            self.con.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _latest_run_id(self) -> str | None:
        log = self.base_dir / "run_log.jsonl"
        if not log.is_file():
            return None
        last = None
        for line in log.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if e.get("status") == "success":
                last = e.get("run_id")
        return last

    def run(self, sql: str, binds: list) -> dict:
        """바인딩 실행. 반환: {columns, rows, row_count, truncated, elapsed_ms}."""
        t0 = time.perf_counter()
        done = threading.Event()

        def _interrupt():
            # 완료 직후 타이머가 발화해 '다음' 질의를 끊는 레이스 방지 (2-B 지적 6)
            if not done.is_set():
                self.con.interrupt()

        timer = threading.Timer(self.timeout_s, _interrupt)
        timer.start()
        try:
            cur = self.con.execute(sql, binds)
            rows = cur.fetchmany(self.row_limit + 1)
            cols = [d[0] for d in cur.description]
        except duckdb.Error as e:
            if "INTERRUPT" in type(e).__name__.upper() or "interrupt" in str(e).lower():
                raise QueryError(
                    "timeout", f"질의가 제한 시간 {self.timeout_s}초를 초과해 취소됨")
            raise QueryError("error", f"질의 실행 실패: {e}")
        finally:
            done.set()
            timer.cancel()
        truncated = len(rows) > self.row_limit
        if truncated:
            rows = rows[: self.row_limit]
        # 스냅샷 모드는 불변 디렉터리를 읽으므로 승격과 충돌하지 않는다.
        if self.mode == "flat" and self.version is not None:
            now_ver = self._latest_run_id()
            if now_ver != self.version:
                raise QueryError(
                    "etl_conflict",
                    f"질의 중 마트가 갱신됨 (세션 {self.version} → 현재 {now_ver}). "
                    "결과를 폐기했습니다 — 다시 실행하세요")
        return {"columns": cols, "rows": [list(r) for r in rows],
                "row_count": len(rows), "truncated": truncated,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1)}

    def data_available_range(self):
        """agg_daily 기준 데이터 가용 날짜 범위 [min, max+1) — 내부 공백은 보장 안 함."""
        return self._available_range
