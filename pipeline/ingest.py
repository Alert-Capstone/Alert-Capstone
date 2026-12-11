"""원본 CSV → 정제 계층 (clean_long / quarantine / cast_failures / obs_settings).

원본은 수정하지 않는다. ITEM_VALUE는 all_varchar로 읽어 타입 추론 손상을 막는다.
불변식: 원본 행수 = duplicates_removed + clean 행수 + quarantine 행수.
"""
from __future__ import annotations

import re
from pathlib import Path

import duckdb

from .config import Config, RAW_COLUMNS
from . import registry


def sql_quote(s: str) -> str:
    """SQL 문자열 리터럴용 이스케이프 — 외부 유래 값(profile CSV, 설정)은
    반드시 이것을 거쳐 삽입한다 (검증 B 지적 Medium-1)."""
    return str(s).replace("'", "''")


_MEMORY_LIMIT_RE = re.compile(r"^\d+(\.\d+)?\s*[KMGT]i?B$", re.IGNORECASE)


def connect(cfg: Config) -> duckdb.DuckDBPyConnection:
    if not _MEMORY_LIMIT_RE.match(cfg.memory_limit.strip()):
        raise ValueError(f"memory_limit 형식 오류: {cfg.memory_limit!r} (예: '4GB')")
    con = duckdb.connect()
    tmp = Path(cfg.resolve_temp_dir())
    tmp.mkdir(parents=True, exist_ok=True)
    con.execute(f"SET threads={int(cfg.threads)}")
    con.execute(f"SET memory_limit='{cfg.memory_limit.strip()}'")
    con.execute(f"SET temp_directory='{sql_quote(tmp.as_posix())}'")
    return con


def _csv_source(paths: list[Path]) -> str:
    files = ", ".join(f"'{p.as_posix()}'" for p in paths)
    # allow_quoted_nulls=false: 실데이터의 "" (따옴표 빈 값)을 NULL이 아닌
    # 빈 문자열로 보존해 empty/null을 구분한다.
    return (f"read_csv([{files}], header=true, all_varchar=true, "
            f"sep=',', filename=true, allow_quoted_nulls=false)")


def check_schema(con: duckdb.DuckDBPyConnection, paths: list[Path]) -> list[str]:
    cols = [r[0] for r in con.execute(
        f"DESCRIBE SELECT * FROM {_csv_source(paths)}").fetchall()]
    missing = [c for c in RAW_COLUMNS if c not in cols]
    if missing:
        raise ValueError(f"필수 컬럼 누락: {missing} (발견된 컬럼: {cols})")
    return cols


def _norm_case_sql(cfg: Config) -> str:
    whens = " ".join(f"WHEN ITEM_CD = '{sql_quote(k)}' THEN '{sql_quote(v)}'"
                     for k, v in cfg.item_norm_map.items())
    return f"CASE {whens} ELSE ITEM_CD END" if whens else "ITEM_CD"


def ingest(con: duckdb.DuckDBPyConnection, cfg: Config, paths: list[Path],
           staging_dir: Path) -> dict:
    """정제 계층 parquet 생성. 행수 집계 dict 반환."""
    check_schema(con, paths)
    src = _csv_source(paths)
    specials = ", ".join(str(v) for v in cfg.special_values)
    norm_sql = _norm_case_sql(cfg)

    con.execute(f"""
    CREATE OR REPLACE TEMP VIEW raw_rows AS
    SELECT NO, COMPANY_CD, FACTORY_CD, DEVICE_CD, ITEM_CD, ITEM_VALUE, REG_DT, REG_ID,
           parse_filename(filename) AS source_file
    FROM {src}
    """)
    raw_n = con.execute("SELECT count(*) FROM raw_rows").fetchone()[0]

    # 중복 제거: NO 제외 7컬럼 완전 일치 → min(NO) 행 보존 (DECISIONS D3)
    con.execute("""
    CREATE OR REPLACE TEMP TABLE deduped AS
    SELECT * EXCLUDE (rn) FROM (
      SELECT *, row_number() OVER (
        PARTITION BY COMPANY_CD, FACTORY_CD, DEVICE_CD, ITEM_CD, ITEM_VALUE, REG_DT, REG_ID
        ORDER BY TRY_CAST(NO AS BIGINT) NULLS LAST, NO) AS rn
      FROM raw_rows)
    WHERE rn = 1
    """)
    dedup_n = con.execute("SELECT count(*) FROM deduped").fetchone()[0]

    # 행 단위 격리: 식별자 누락 / REG_DT 파싱 실패
    con.execute("""
    CREATE OR REPLACE TEMP TABLE flagged AS
    SELECT *,
      CASE
        WHEN FACTORY_CD IS NULL OR trim(FACTORY_CD) = ''
          OR DEVICE_CD IS NULL OR trim(DEVICE_CD) = ''
          OR ITEM_CD   IS NULL OR trim(ITEM_CD)   = '' THEN 'missing_identifier'
        WHEN TRY_CAST(REG_DT AS TIMESTAMP) IS NULL        THEN 'bad_reg_dt'
      END AS quarantine_reason
    FROM deduped
    """)
    con.execute(f"""
    COPY (SELECT NO, COMPANY_CD, FACTORY_CD, DEVICE_CD, ITEM_CD, ITEM_VALUE,
                 REG_DT, REG_ID, source_file, quarantine_reason AS reason
          FROM flagged WHERE quarantine_reason IS NOT NULL)
    TO '{(staging_dir / "quarantine.parquet").as_posix()}' (FORMAT PARQUET)
    """)

    con.execute(f"""
    CREATE OR REPLACE TEMP VIEW clean_v AS
    WITH parsed AS (
      SELECT *,
        CASE WHEN starts_with(ITEM_VALUE, '''')
             THEN TRY_CAST(trim(ltrim(ITEM_VALUE, '''')) AS DOUBLE)
             ELSE TRY_CAST(trim(ITEM_VALUE) AS DOUBLE) END AS v_num
      FROM flagged WHERE quarantine_reason IS NULL)
    SELECT
      TRY_CAST(NO AS BIGINT)            AS no,
      source_file,
      COMPANY_CD                        AS company_cd,
      FACTORY_CD                        AS factory_cd,
      DEVICE_CD                         AS device_cd,
      split_part(DEVICE_CD, '_', 1)     AS device_group,
      ITEM_CD                           AS item_cd,
      {norm_sql}                        AS item_cd_norm,
      ITEM_VALUE                        AS value_raw,
      v_num                             AS value_num,
      CASE WHEN ITEM_VALUE IS NULL      THEN 'null'
           WHEN ITEM_VALUE = ''         THEN 'empty'
           WHEN trim(ITEM_VALUE) = ''   THEN 'whitespace'
           WHEN v_num IS NOT NULL       THEN 'numeric'
           ELSE 'non_numeric' END       AS value_state,
      (v_num IS NOT NULL AND starts_with(ITEM_VALUE, '''')) AS recovered_neg,
      coalesce(v_num IN ({specials}), FALSE)                AS special_flag,
      CAST(REG_DT AS TIMESTAMP)         AS reg_dt,
      REG_ID                            AS reg_id
    FROM parsed
    """)
    con.execute(f"""
    COPY (SELECT * FROM clean_v)
    TO '{(staging_dir / "clean_long.parquet").as_posix()}'
    (FORMAT PARQUET, COMPRESSION ZSTD)
    """)

    # 형변환 실패 격리 기록 (행은 clean_long에 보존, 내역만 별도 보고)
    con.execute(f"""
    COPY (SELECT no, source_file, factory_cd, device_cd, item_cd, value_raw,
                 reg_dt, 'non_numeric' AS reason
          FROM clean_v WHERE value_state = 'non_numeric')
    TO '{(staging_dir / "cast_failures.parquet").as_posix()}' (FORMAT PARQUET)
    """)

    # 설정·상태 관측 이력 (EF 주기 9항목 외 전부; 역채움 금지 — 관측 그대로)
    periodic = ", ".join(f"'{i}'" for i in sorted(registry.EF_PERIODIC))
    con.execute(f"""
    COPY (SELECT factory_cd, device_cd, item_cd, item_cd_norm, value_raw,
                 value_num, value_state, reg_dt, source_file
          FROM clean_v
          WHERE device_group = 'EF' AND item_cd_norm NOT IN ({periodic}))
    TO '{(staging_dir / "obs_settings.parquet").as_posix()}' (FORMAT PARQUET)
    """)

    clean_n, quarantine_n = con.execute(f"""
      SELECT
        (SELECT count(*) FROM '{(staging_dir / "clean_long.parquet").as_posix()}'),
        (SELECT count(*) FROM '{(staging_dir / "quarantine.parquet").as_posix()}')
    """).fetchone()

    counts = {
        "raw_rows": raw_n,
        "duplicates_removed": raw_n - dedup_n,
        "clean_rows": clean_n,
        "quarantined_rows": quarantine_n,
    }
    if raw_n != counts["duplicates_removed"] + clean_n + quarantine_n:
        raise AssertionError(f"행수 정합 불일치: {counts}")
    return counts
