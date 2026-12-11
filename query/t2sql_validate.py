"""제한된 text-to-SQL의 AST 검증기.

sqlglot(duckdb 방언)으로 파싱한 AST를 검사한다 — 정규식·금칙어 탐지가 아니라
실제 참조 대상(테이블·컬럼·함수) 기준이며, 문자열·별칭·주석·CTE 이름으로
허용목록을 우회할 수 없다. 검증 실패 시 SQL을 고쳐 재실행하지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

# ---- 보안 뷰 스키마 (정적 계약 — 마트 스키마와 일치해야 함) ----
_CH = [f"{s}{i}" for s in ("A", "B") for i in range(1, 5)]

VIEW_SCHEMAS: dict[str, dict[str, dict]] = {
    "v_sensor_minute": {
        "factory_cd": {"type": "VARCHAR", "unit": None, "desc": "현장 코드"},
        "device_cd": {"type": "VARCHAR", "unit": None, "desc": "장비 코드"},
        "minute": {"type": "TIMESTAMP", "unit": None, "desc": "분 버킷 (naive)"},
        **{f"temp{c}_avg": {"type": "DOUBLE", "unit": "C",
                            "desc": f"{c} 채널 분 평균 온도 — NULL=미관측(0 아님)"}
           for c in _CH},
        **{f"temp{c}_max": {"type": "DOUBLE", "unit": "C",
                            "desc": f"{c} 채널 분 최고 온도"} for c in _CH},
        **{f"temp{c}_n": {"type": "BIGINT", "unit": "count",
                          "desc": f"{c} 채널 분 관측 수 (0=미관측)"} for c in _CH},
        "batt_mv_avg": {"type": "DOUBLE", "unit": "mV", "desc": "배터리 분 평균 전압"},
        "batt_mv_max": {"type": "DOUBLE", "unit": "mV", "desc": "배터리 분 최고 전압"},
        "batt_mv_n": {"type": "BIGINT", "unit": "count", "desc": "배터리 분 관측 수"},
        "batt_zero_n": {"type": "BIGINT", "unit": "count",
                        "desc": "BatteryVoltage=0 관측 수 (의미 미확정)"},
    },
    "v_event_obs": {
        "factory_cd": {"type": "VARCHAR", "unit": None, "desc": "현장 코드"},
        "device_cd": {"type": "VARCHAR", "unit": None, "desc": "장비 코드"},
        "device_group": {"type": "VARCHAR", "unit": None, "desc": "EF/RS/GM 등"},
        "item_cd_norm": {"type": "VARCHAR", "unit": None,
                         "desc": "신호 코드 (fire, ESystemFire, eSystemWarning, "
                                 "eSystemManualA/B, error_code)"},
        "reg_dt": {"type": "TIMESTAMP", "unit": None, "desc": "관측 시각"},
        "value_num": {"type": "DOUBLE", "unit": None, "desc": "관측값"},
        "event_kind": {"type": "VARCHAR", "unit": None,
                       "desc": "rs_fire | ef_flag | error_code"},
    },
    "v_event_episode": {
        "factory_cd": {"type": "VARCHAR", "unit": None, "desc": "현장 코드"},
        "device_cd": {"type": "VARCHAR", "unit": None, "desc": "장비 코드"},
        "item_cd_norm": {"type": "VARCHAR", "unit": None, "desc": "신호 코드"},
        "episode_id": {"type": "DOUBLE", "unit": None, "desc": "에피소드 번호"},
        "start_ts": {"type": "TIMESTAMP", "unit": None, "desc": "시작 시각 (횟수 기준)"},
        "last_one_ts": {"type": "TIMESTAMP", "unit": None, "desc": "마지막 1 관측"},
        "end_zero_ts": {"type": "TIMESTAMP", "unit": None, "desc": "종료 0 (NULL=미관측)"},
        "end_observed": {"type": "BOOLEAN", "unit": None, "desc": "종료 관측 여부"},
        "start_censored": {"type": "BOOLEAN", "unit": None, "desc": "시작 불확실"},
        "split_by_gap": {"type": "BOOLEAN", "unit": None, "desc": "공백 분리"},
        "has_mixed_second": {"type": "BOOLEAN", "unit": None, "desc": "혼합 초 포함"},
        "obs_n": {"type": "BIGINT", "unit": "count", "desc": "에피소드 내 1 관측 수"},
    },
    "v_connectivity": {
        "factory_cd": {"type": "VARCHAR", "unit": None, "desc": "현장 코드"},
        "device_cd": {"type": "VARCHAR", "unit": None, "desc": "장비 코드"},
        "kind": {"type": "VARCHAR", "unit": None,
                 "desc": "gap_inferred(추정 구간) | error_code7(시점 관측) | "
                         "trailing_open_candidate(후보 — 합산 금지)"},
        "last_seen_ts": {"type": "TIMESTAMP", "unit": None, "desc": "마지막 수신"},
        "next_seen_ts": {"type": "TIMESTAMP", "unit": None, "desc": "다음 수신(NULL=열림)"},
        "gap_seconds": {"type": "BIGINT", "unit": "s",
                        "desc": "공백 전체 길이(상한 추정·요청 기간 밖 구간 포함 가능) — "
                                "기간 내 합산에는 gap_seconds_clipped를 사용, 합산 시 "
                                "kind='gap_inferred' 필터 필수"},
        "gap_seconds_clipped": {"type": "BIGINT", "unit": "s",
                        "desc": "요청 기간으로 클립된 공백 길이 — gap_inferred만 값이 "
                                "있고 그 외 NULL. 기간 내 단절 시간 합산은 이 컬럼 사용"},
        "is_open": {"type": "BOOLEAN", "unit": None, "desc": "열린 구간"},
        "is_estimated": {"type": "BOOLEAN", "unit": None, "desc": "추정 여부"},
    },
    "v_agg_daily": {
        "factory_cd": {"type": "VARCHAR", "unit": None, "desc": "현장 코드"},
        "device_cd": {"type": "VARCHAR", "unit": None, "desc": "장비 코드"},
        "device_group": {"type": "VARCHAR", "unit": None, "desc": "장비 그룹"},
        "date": {"type": "DATE", "unit": None, "desc": "날짜"},
        "rx_n": {"type": "BIGINT", "unit": "count", "desc": "수신 시각 수 (0=무수신일)"},
        "first_rx": {"type": "TIMESTAMP", "unit": None, "desc": "첫 수신"},
        "last_rx": {"type": "TIMESTAMP", "unit": None, "desc": "마지막 수신"},
        "coverage_seconds": {"type": "BIGINT", "unit": "s", "desc": "관측 범위"},
        "temp_max_c": {"type": "DOUBLE", "unit": "C",
                       "desc": "일 최고온도 — NULL=미관측(0 아님)"},
        "temp_obs_n": {"type": "BIGINT", "unit": "count", "desc": "온도 관측 수"},
        "batt_mv_avg": {"type": "DOUBLE", "unit": "mV", "desc": "일 배터리 가중평균"},
        "batt_mv_n": {"type": "BIGINT", "unit": "count", "desc": "배터리 관측 수"},
        "batt_zero_n": {"type": "BIGINT", "unit": "count", "desc": "=0 관측 수"},
        "rs_fire_obs_n": {"type": "BIGINT", "unit": "count", "desc": "RS fire=1 관측"},
        "ef_fire_obs_n": {"type": "BIGINT", "unit": "count", "desc": "ESystemFire 관측"},
        "warn_obs_n": {"type": "BIGINT", "unit": "count", "desc": "경고알람 관측"},
        "manual_obs_n": {"type": "BIGINT", "unit": "count", "desc": "수동격발 관측"},
        "error_obs_n": {"type": "BIGINT", "unit": "count", "desc": "error_code≠0 관측"},
        "error7_obs_n": {"type": "BIGINT", "unit": "count", "desc": "error_code=7 관측"},
        "signal_episode_start_n": {"type": "BIGINT", "unit": "count",
                                 "desc": "감지·기동 상태 구간 수 (화재 건수 아님)"},
        "other_episode_start_n": {"type": "BIGINT", "unit": "count",
                                  "desc": "기타 에피소드 시작 수"},
        "snapshot_n": {"type": "BIGINT", "unit": "count", "desc": "풀 스냅샷 후보 수"},
        "outage_seconds_est": {"type": "BIGINT", "unit": "s",
                               "desc": "추정 단절 시간(일 분할, 상한)"},
        "outage_n": {"type": "BIGINT", "unit": "count", "desc": "그날 걸친 구간 수"},
    },
}

ALLOWED_FUNCS = {"count", "sum", "avg", "min", "max", "coalesce", "nullif",
                 "round", "abs", "greatest", "least", "date_trunc", "datediff",
                 "date_diff", "cast", "case", "if", "ifnull",
                 # 날짜/시간 분해 (일별·시간대별 집계에 필요) — sqlglot이 함수
                 # 호출을 전용 노드로 파싱하는 경우 sql_name()이 원문과 다를 수
                 # 있다: strftime(...) → "time_to_str", date_part(...) →
                 # "date_part"(Anonymous.name) 로 일치한다.
                 "extract", "date_part", "time_to_str", "year", "month", "day", "hour",
                 # 안전한 수치/문자열 함수
                 "floor", "ceil", "power", "sqrt", "sign",
                 "lower", "upper", "length", "trim", "concat"}

# NULL→0으로 가장하면 안 되는 측정값 컬럼 (카운트류는 coalesce 0 허용)
# 비교는 전부 소문자 정규화 기준 (sqlglot 식별자 대소문자 무관)
_MEASURE_COLS = ({f"temp{c}_avg".lower() for c in _CH}
                 | {f"temp{c}_max".lower() for c in _CH}
                 | {"batt_mv_avg", "batt_mv_max", "temp_max_c"})

_UNIT = {c.lower(): m["unit"] for cols in VIEW_SCHEMAS.values()
         for c, m in cols.items()}
# 뷰별 컬럼명 소문자 집합 (VIEW_SCHEMAS 키는 tempA1_max처럼 대소문자가 섞여
# 있지만 sqlglot 식별자 비교는 전부 소문자 정규화 기준이라 뷰별 체크에도 반드시
# 소문자로 맞춰야 한다 — 안 그러면 정상 컬럼까지 "알 수 없는 컬럼"으로 오거부됨.
_VIEW_COLS_LOWER = {v: {c.lower() for c in cols} for v, cols in VIEW_SCHEMAS.items()}


@dataclass
class Validation:
    ok: bool
    reason: str = ""
    used_views: list = field(default_factory=list)


def _reject(reason: str) -> Validation:
    return Validation(False, reason)


def validate_sql(sql: str, day_aligned_period: bool = True) -> Validation:
    try:
        statements = sqlglot.parse(sql, read="duckdb")
    except sqlglot.errors.ParseError as e:
        return _reject(f"SQL 파싱 실패: {e}")
    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        return _reject(f"단일 문장만 허용 (발견: {len(statements)}개)")
    stmt = statements[0]
    if not isinstance(stmt, exp.Select):
        return _reject(f"SELECT 계열만 허용 (발견: {type(stmt).__name__})")

    # 집합 연산·재귀 CTE·윈도우 함수·표본/피벗 거부
    # TABLESAMPLE은 표본 기반 수치를 정확 수치처럼 반환(비결정), PIVOT은
    # 컬럼 생성이 검증 불가 (최종 B #2)
    for bad_t, label in ((exp.SetOperation, "집합 연산(UNION 등)"),
                         (exp.Window, "윈도우 함수"),
                         (exp.TableSample, "TABLESAMPLE(표본 추출)"),
                         (exp.Pivot, "PIVOT/UNPIVOT")):
        if list(stmt.find_all(bad_t)):
            return _reject(f"{label}은 허용되지 않습니다")
    for w in stmt.find_all(exp.With):
        if w.args.get("recursive"):
            return _reject("재귀 CTE는 허용되지 않습니다")

    cte_names = {cte.alias.lower() for cte in stmt.find_all(exp.CTE)}
    table_aliases = set()
    alias_to_view: dict[str, str] = {}   # 별칭 -> 실제 뷰 (컬럼을 그 뷰 기준으로 검사)
    used_views: set[str] = set()

    # 테이블 참조: v_* 뷰 + CTE만. 스키마/카탈로그 한정·함수형 FROM 거부
    for t in stmt.find_all(exp.Table):
        if t.args.get("db") or t.args.get("catalog"):
            return _reject(f"스키마 한정 참조 금지: {t.sql()}")
        if isinstance(t.this, exp.Func) or not isinstance(t.this, exp.Identifier):
            return _reject(f"함수형/비식별자 FROM 금지: {t.sql()}")
        name = t.name.lower()
        if name in VIEW_SCHEMAS:
            used_views.add(name)
        elif name in cte_names:
            pass
        else:
            return _reject(f"허용되지 않은 테이블: {t.name} "
                           f"(허용: {sorted(VIEW_SCHEMAS)})")
        if t.alias:
            table_aliases.add(t.alias.lower())
            if name in VIEW_SCHEMAS:
                alias_to_view[t.alias.lower()] = name

    # SELECT * 금지 (count(*)의 *만 허용)
    for star in stmt.find_all(exp.Star):
        parent = star.parent
        if not isinstance(parent, exp.Count):
            return _reject("SELECT * 는 허용되지 않습니다 (count(*)만 예외)")

    # 함수 허용목록 (AST 기준 — 주석/별칭 우회 불가).
    # sqlglot은 AND/OR(exp.Connector)를 exp.Func의 하위클래스로 모델링한다 —
    # 이는 호출 가능한 함수가 아닌 불린 결합자이므로 허용목록 대상에서 제외한다
    # (제외하지 않으면 WHERE에 조건 2개 이상을 AND로 묶기만 해도 거부된다).
    for f in stmt.find_all(exp.Func):
        if isinstance(f, exp.Connector):
            continue
        name = (f.name if isinstance(f, exp.Anonymous) else f.sql_name()).lower()
        if name not in ALLOWED_FUNCS:
            return _reject(f"허용되지 않은 함수: {name} (허용: {sorted(ALLOWED_FUNCS)})")

    # 컬럼: 한정자가 특정 뷰(또는 그 별칭)를 가리키면 '그 뷰의 스키마만'으로
    # 검사한다 — 전체 뷰 통합 집합으로 느슨하게 검사하면 "v_sensor_minute에
    # item_cd_norm(다른 뷰의 컬럼)" 같은 실수가 검증은 통과하고 실행 단계에서야
    # DB 에러로 실패한다(LLM 피드백 루프 밖이라 재수정도 안 됨). CTE 한정
    # 컬럼은 CTE 정의 자체가 이미 허용 뷰에서 파생되므로 신뢰한다.
    defined_aliases = {a.alias.lower() for a in stmt.find_all(exp.Alias) if a.alias}
    query_cols: set[str] = set()
    for v in used_views:
        query_cols |= _VIEW_COLS_LOWER[v]
    for c in stmt.find_all(exp.Column):
        tbl = c.table.lower() if c.table else None
        if tbl and tbl not in (set(VIEW_SCHEMAS) | cte_names | table_aliases):
            return _reject(f"알 수 없는 테이블 한정자: {c.table}")
        view_for_tbl = alias_to_view.get(tbl) or (tbl if tbl in VIEW_SCHEMAS else None)
        if view_for_tbl:
            if (c.name.lower() not in _VIEW_COLS_LOWER[view_for_tbl]
                    and c.name.lower() not in defined_aliases):
                return _reject(f"'{view_for_tbl}' 뷰에 없는 컬럼: {c.name} "
                               f"(해당 뷰 컬럼: {sorted(_VIEW_COLS_LOWER[view_for_tbl])})")
        elif tbl and tbl in cte_names:
            pass
        elif c.name.lower() not in query_cols | defined_aliases:
            return _reject(f"알 수 없는 컬럼: {c.name} "
                           f"(사용된 뷰 {sorted(used_views)}의 컬럼: {sorted(query_cols)})")

    # JOIN: 최대 1개, INNER/LEFT + 등식 ON만 (카테시안 곱 차단)
    joins = list(stmt.find_all(exp.Join))
    if len(joins) > 1:
        return _reject(f"JOIN은 최대 1개 (발견: {len(joins)})")
    for j in joins:
        if (j.kind or "").upper() == "CROSS":
            return _reject("CROSS JOIN 금지")
        side = (j.side or "").upper()
        if side not in ("", "LEFT", "INNER"):
            return _reject(f"허용되지 않은 JOIN 종류: {side}")
        on = j.args.get("on")
        if on is None or not list(on.find_all(exp.EQ)):
            return _reject("JOIN에는 등식 ON 조건이 필요합니다 (카테시안 곱 금지)")

    # ---- 의미 규칙 (§4) ----
    # 평균의 단순 평균 금지
    for a in stmt.find_all(exp.Avg):
        for col in a.find_all(exp.Column):
            if col.name.lower().endswith("_avg"):
                return _reject(
                    f"avg({col.name})는 '평균의 단순 평균'입니다 — "
                    "sum(x_avg*x_n)/nullif(sum(x_n),0) 형태를 사용하세요")

    # 측정값 NULL→0 가장 금지
    for co in stmt.find_all(exp.Coalesce):
        cols = [c.name.lower() for c in co.find_all(exp.Column)]
        lits = [l for l in co.find_all(exp.Literal) if l.is_number]
        if any(c in _MEASURE_COLS for c in cols) and any(
                float(l.this) == 0 for l in lits):
            return _reject("측정값 컬럼의 coalesce(…, 0)은 미관측을 0으로 "
                           "가장하므로 금지입니다 (NULL 유지)")

    # 일 마트로 시간 정밀도 가장 금지
    if "v_agg_daily" in used_views and not day_aligned_period:
        return _reject("요청 기간이 날짜 경계가 아닙니다 — v_agg_daily(일 단위) 대신 "
                       "v_sensor_minute/v_event_obs를 사용하세요")

    # 단절 합산 규칙: gap_seconds 합산은 kind='gap_inferred' 필터 필수
    sum_cols = {c.name.lower() for s in stmt.find_all(exp.Sum)
                for c in s.find_all(exp.Column)}
    if "gap_seconds" in sum_cols:
        has_gap_filter = any(
            isinstance(eq.this, exp.Column) and eq.this.name.lower() == "kind"
            and isinstance(eq.expression, exp.Literal)
            and eq.expression.this == "gap_inferred"
            for eq in stmt.find_all(exp.EQ))
        if not has_gap_filter:
            return _reject("gap_seconds 합산에는 kind = 'gap_inferred' 필터가 "
                           "필요합니다 (trailing 후보·error7 혼합 합산 금지)")

    # 단위 혼합 금지 (℃ ± mV 등). 곱/나눗셈은 가중평균용으로 허용
    for node in list(stmt.find_all(exp.Add)) + list(stmt.find_all(exp.Sub)):
        units = {_UNIT.get(c.name.lower()) for c in
                 (node.this.find_all(exp.Column) if node.this else [])} | \
                {_UNIT.get(c.name.lower()) for c in
                 (node.expression.find_all(exp.Column) if node.expression else [])}
        units.discard(None)
        units.discard("count")
        if len(units) > 1:
            return _reject(f"서로 다른 단위의 산술 결합 금지: {sorted(units)}")

    # 관측/에피소드 라벨 혼동 방지
    aliases_l = {a.alias.lower() for a in stmt.find_all(exp.Alias) if a.alias}
    if "v_event_obs" in used_views and any("episode" in a for a in aliases_l):
        return _reject("v_event_obs의 집계를 'episode'로 명명할 수 없습니다 "
                       "(관측 수 ≠ 에피소드 수 — v_event_episode 사용)")
    if "v_event_episode" in used_views and any(a.endswith("_obs") or "_obs_" in a
                                               for a in aliases_l):
        return _reject("v_event_episode의 집계를 '_obs'로 명명할 수 없습니다")

    if not used_views:
        return _reject("허용 뷰를 하나도 참조하지 않습니다")
    return Validation(True, used_views=sorted(used_views))
