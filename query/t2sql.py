"""Optional structured LLM query fallback.

라우팅 원칙(D33): 템플릿으로 처리 가능한 질문은 여기 오지 않는다. 모호성은
폴백으로 우회할 수 없다(현장·장비·기간은 기존 해석기로 확정 후 진입).
LLM은 SQL '형태'만 제안하며, 범위 강제·검증·실행·수치는 전부 애플리케이션 몫.
"""
from __future__ import annotations

import json
import multiprocessing as mp
import re
import time
import uuid
from datetime import datetime, time as dtime, timedelta
from pathlib import Path

from .catalog import Catalog, Clarification, Resolved
from .executor import QueryError, resolve_marts_dir
from .llm import BaseProvider, LLMError
from .service import TZ_ASSUMPTION, _san
from .t2sql_validate import VIEW_SCHEMAS, validate_sql
from .llm_cache import JsonCache, cache_key, data_fingerprint, text_hash
from .timeparse import PeriodClarification, PeriodError, parse_period

ROW_CAP = 500
TIMEOUT_S = 20.0

# 폴백 진입 전 차단: 사고 판정·원인·예측·안전 여부 — LLM이 판정하게 두지
# 않는다 (D33). intent.py의 하드스톱과 같은 목적의 2차 방어선 — 여기까지
# 내려온 질문(장소명 등에 가려 intent.py 분류가 다르게 끝난 경우)도 막는다.
_DOMAIN_DENY = re.compile(
    r"진짜\s*화재|실제\s*(화재|사고)|사고\s*(여부|인지|판정)|원인(이|을|은| 분석)|"
    r"예측|전망|누구\s*책임|고장\s*원인|안전\s*(?:했|하나|한가|한지|합니까|해요|한거|했는지|했나)")

SQL_SCHEMA = {
    "type": "object",
    "properties": {
        "feasible": {"type": "boolean"},
        "reason": {"type": "string"},
        "sql": {"type": "string"},
        "general_answer": {"type": "string"},
        "metric": {
            "type": "object",
            "properties": {"name": {"type": "string"},
                           "unit": {"type": "string"},
                           "definition": {"type": "string"}},
            "required": ["name", "unit", "definition"],
            "additionalProperties": False,
        },
        "output_columns": {
            "type": "array",
            "items": {"type": "object",
                      "properties": {"name": {"type": "string"},
                                     "meaning": {"type": "string"}},
                      "required": ["name", "meaning"],
                      "additionalProperties": False}},
        "caveats": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["feasible", "reason", "sql", "general_answer", "metric",
                 "output_columns", "caveats"],
    "additionalProperties": False,
}


def _schema_text() -> str:
    lines = []
    for view, cols in VIEW_SCHEMAS.items():
        lines.append(f"\n## {view}")
        for c, m in cols.items():
            unit = f" [{m['unit']}]" if m["unit"] else ""
            lines.append(f"- {c} ({m['type']}){unit}: {m['desc']}")
    return "\n".join(lines)


SYSTEM_PROMPT = f"""너는 소화장치 IoT 데이터 분석용 SQL 제안기다. 아래 보안 뷰만 사용해
DuckDB SELECT 한 문장을 제안한다. 뷰에는 요청된 현장·장비·기간 필터가 이미 적용되어
있으므로 추가 기간/현장 필터를 넣을 필요 없다(넣어도 무해하나 범위를 넓힐 수 없다).

# 보안 뷰 스키마
{_schema_text()}

# 도메인 사전
- fire·ESystemFire는 감지·기동 상태다. 화재 사건이나 테스트 횟수로 집계하지 마라.
- v_event_episode는 상태 신호 구간, v_event_obs는 수신 기록이다.
  화재 사건·테스트 집계는 별도 확인 원장 전용 템플릿으로만 제공한다.
- 온도 채널: A1~A4, B1~B4. '기준 초과 분 수' = temp{{ch}}_max >= 임계값인 분 버킷 수
  (관측 수도 지속시간도 아님)
- 평균은 반드시 관측 수 가중: sum(x_avg*x_n)/nullif(sum(x_n),0)
- '일평균 N건'(건수·횟수의 하루 평균) = 기간 합계 ÷ 조회 기간의 달력 일수
  (date_diff('day', 시작, 끝)). 데이터가 없는 날은 0건으로 본다 —
  count(*)나 count(DISTINCT 날짜)로 나누지 마라
- 온도·전압 같은 측정값의 '일평균'은 기간 가중평균과 같다(위 공식)

# 규칙 (위반 시 실행 거부됨)
- 단일 SELECT(WITH 허용), v_* 뷰와 네가 정의한 CTE만 참조
- SELECT * 금지(count(*)만 예외), 윈도우 함수·UNION·재귀 CTE 금지
- 함수: count,sum,avg,min,max,coalesce,nullif,round,abs,greatest,least,
  date_trunc,date_diff,cast,case,if,ifnull,extract,date_part,strftime,
  year,month,day,hour,floor,ceil,power,sqrt,sign,lower,upper,length,
  trim,concat 만 — 이 목록 밖의 함수(예: iif, decode 등)는 전부 거부된다.
  조건별 개수가 필요하면 sum(CASE WHEN 조건 THEN 1 ELSE 0 END) 패턴을 써라
  (예: 전압이 임계값 미만인 분 수 =
  sum(CASE WHEN batt_mv_avg < 24000 THEN 1 ELSE 0 END)).
  시간대별 집계는 hour(ts) 또는 extract(hour FROM ts), 일별 문자열 포맷은
  strftime(ts, '%Y-%m-%d')를 써라. CASE/if 안에서도 이 함수 목록 밖의
  함수는 여전히 금지된다.
- JOIN 최대 1개, 등식 ON 필수
- avg(*_avg) 금지(가중평균 사용), 측정값 coalesce(…,0) 금지
- gap_seconds 합산 시 kind='gap_inferred' 필터 필수
- 단위가 다른 컬럼의 덧셈/뺄셈 금지

# 허용 예시
1) 현장별×일별 센서 상태 구간 수 (화재 사건 수 아님):
   SELECT factory_cd, cast(start_ts AS DATE) AS d, count(*) AS episode_start_n
   FROM v_event_episode WHERE item_cd_norm IN ('fire','ESystemFire')
   GROUP BY factory_cd, d ORDER BY factory_cd, d
2) 온도 100도 이상 분 버킷 수(장비별, A1 채널):
   SELECT device_cd, count(*) AS over_threshold_minutes
   FROM v_sensor_minute WHERE tempA1_max >= 100 GROUP BY device_cd
   ORDER BY over_threshold_minutes DESC
3) 기간 가중평균 전압이 24000mV 미만인 장비:
   SELECT device_cd,
          round(sum(batt_mv_avg*batt_mv_n)/nullif(sum(batt_mv_n),0),1) AS wavg_mv
   FROM v_sensor_minute GROUP BY device_cd
   HAVING sum(batt_mv_avg*batt_mv_n)/nullif(sum(batt_mv_n),0) < 24000
   ORDER BY wavg_mv

이 데이터마트로 SQL 조회가 안 되는 질문이면 feasible=false로 하고 sql은 빈
문자열로 둬라. 이때:
- 질문이 '측정값이 얼마인지'가 아니라 '원래/정상적으로 얼마여야 하는지'
  (기준치·스펙·용어 설명 등 일반 지식으로 답할 수 있는 것)라면, general_answer에
  너의 일반 지식으로 바로 답을 작성하라. 이 저장소의 실측 데이터를 분석한
  결과가 아니라 일반적인 참고 정보임을 반드시 밝혀라. 사고·고장·안전 여부를
  판정하거나 이 특정 장비·현장에 대한 결론을 내리지는 마라(일반론으로만 답하라).
- 센서 데이터와 무관한 일상 질문·잡담이어도 general_answer에 일반 지식으로
  짧게 답하라(답할 수 없는 것은 위의 사고·원인 판정뿐이다).
- general_answer에는 뷰·컬럼·SQL·데이터마트 같은 내부 구현을 언급하지 마라.
  자기소개를 요청받으면 '자동소화장치 IoT 데이터를 조회해 주는 도우미'라고
  소개하고, 현장·기간·지표(화재 신호·온도·배터리·통신 상태)로 물어볼 수 있다고 안내하라.
숫자를 직접 계산해서 '결과'인 것처럼 제시하거나(계산은 SQL이 하는 것), 이
특정 장비·현장에 대한 사고 여부를 판정하지 마라."""


# 프롬프트(스키마·사전·규칙)가 바뀌면 SQL 캐시가 자동으로 무효화된다
_PROMPT_HASH = text_hash(SYSTEM_PROMPT)


def _base(question: str, now: datetime) -> dict:
    return {"status": None, "question": question, "route": "t2sql",
            "template_id": None, "intent": "LLM 폴백 (제한된 text-to-SQL)",
            "resolved": None, "now_used": now.isoformat(sep=" "),
            "timezone_assumption": TZ_ASSUMPTION, "metric": None,
            "rows": [], "row_count": 0, "requested_period": None,
            "data_available_range": None, "partial_period": False,
            "caveats": [], "marts_used": [],
            "query_id": "t2sql_" + datetime.now().strftime("%Y%m%dT%H%M%S")
                        + "_" + uuid.uuid4().hex[:6],
            "elapsed_ms": None, "truncated": False, "downsampled": None,
            "chart_path": None, "mart_version": None, "mart_mode": None}


def _log(out_dir: Path, entry: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "t2sql_log.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(_san(entry), ensure_ascii=False, default=str) + "\n")


def t2sql_ask(question: str, now: datetime, provider: BaseProvider,
              marts_dir: str | Path = "data_out", dry_run: bool = False,
              timeout_s: float = TIMEOUT_S, row_cap: int = ROW_CAP,
              out_dir: str | Path = "query_out",
              catalog: Catalog | None = None) -> dict:
    r = _base(question, now)
    t0 = time.perf_counter()
    log = {"question": question, "dry_run": dry_run, "provider": provider.name,
           "query_id": r["query_id"]}

    # ① 범위 확정 (기존 해석기 — 폴백이 모호성 검사를 우회하지 않음)
    if _DOMAIN_DENY.search(question):
        r.update(status="unsupported", error={
            "code": "unsupported",
            "message": "실제 사고 여부·원인·예측 판정은 이 데이터로 제공하지 않습니다 "
                       "(신호 집계만 가능)"})
        return _san(r)
    # 도메인 관련성은 LLM 자신의 판단에 맡긴다(최대한 답하기 원칙) — 키워드
    # 사전 필터는 "불났어요?"처럼 정식 용어를 안 쓴 정당한 질문까지 LLM 호출
    # 전에 차단하는 사례가 많아 제거했다. 전혀 무관한 질문은 아래 LLM 응답에서
    # feasible=false로 걸러진다(허용 SQL 뷰 밖이라 어차피 안전).
    try:
        cat = catalog or Catalog.from_marts_dir(marts_dir)
    except (FileNotFoundError, QueryError) as e:
        r.update(status="error", error={"code": "config_error", "message": str(e)})
        return _san(r)
    # 직접 t2sql 진입·캐시·복합 질의도 상태 횟수를 화재 사건으로 되돌리지 못한다.
    from .intent import parse_question
    from .fire_incidents import INCIDENT_TEMPLATES, UNVERIFIED
    parsed = parse_question(question, now, cat)
    if parsed.template_id in INCIDENT_TEMPLATES:
        from .service import ask
        return ask(question, now, marts_dir=marts_dir, make_chart=False, catalog=cat)
    if (re.search(r"화재|\bfire\b|불[이가]?\s*(?:났|난|나|몇)", question, re.I)
            and not re.search(r"관측|레코드|로그|상태\s*(?:전환|기록)|수신\s*기록", question)
            and parsed.status == "unsupported"):
        r.update(status="unsupported", error={
            "code": "fire_incidents_unverified", "message": UNVERIFIED,
            "fallback_eligible": False})
        return _san(r)
    ext = cat.extract(question)
    # 장소가 모호해도(예: '자동소화장치'는 장비 종류명) 일반 지식 질문이면 장소가
    # 필요 없다 — 기간도 없을 때는 장소 되묻기를 미뤄 두고 LLM이 먼저 판단하게 한다.
    # LLM이 실제로 SQL이 필요하다고 하면 그때 미뤄 둔 장소 되묻기를 돌려준다.
    deferred_place = None
    if isinstance(ext, Clarification):
        deferred_place = ext.as_dict()
        ext = Resolved()
    try:
        period = parse_period(question, now)
    except PeriodError as e:
        r.update(status="error", error={"code": e.code, "message": str(e)})
        return _san(r)
    except PeriodClarification as e:
        r.update(status="needs_clarification", clarification={
            "reason": str(e), "choices": e.choices,
            "followups": [f"{c} {question}" for c in e.choices]})
        return _san(r)
    # 기간이 없다고 바로 되묻지 않는다 — '정상 전압이 얼마여야 하나' 같은
    # 일반 지식 질문은 기간 자체가 필요 없다. 기간 요구 여부는 LLM이
    # feasible 판단으로 결정하게 하고, SQL이 진짜 필요하다고 할 때만(아래
    # proposal.get("feasible") 확인 지점에서) 기간을 되묻는다.
    if deferred_place and period is not None:
        r.update(status="needs_clarification", clarification=deferred_place)
        return _san(r)
    day_aligned = bool(period and period.start.time() == dtime.min
                       and period.end.time() == dtime.min)
    if period is not None:
        r["requested_period"] = period.as_dict()
    r["resolved"] = {"factory_cd": ext.factory_cd, "device_cd": ext.device_cd,
                     "factory_cds": ext.factory_cds, "device_cds": ext.device_cds, "channels": ext.channels,
                     "period": period.as_dict() if period else None}

    snap_dir, version, mode = resolve_marts_dir(marts_dir)
    r["mart_version"], r["mart_mode"] = version, mode
    log.update(mart_version=version)

    # ② LLM 제안 (형식 오류에 한해 재요청 1회 — SQL 내용 재생성 아님)
    period_text = (
        f"[{period.start} ~ {period.end}) "
        f"{'(날짜 경계)' if day_aligned else '(시각 범위 — v_agg_daily 사용 금지)'}"
        if period is not None else
        "지정되지 않음 — 이 질문이 실제 데이터 조회(SQL)가 필요하다면 "
        "feasible=false, reason=\"PERIOD_REQUIRED\" 라고 정확히 그 문자열만 "
        "적어라(시스템이 이 정확한 문자열을 보면 사용자에게 기간을 되묻는"
        "절차로 자동 처리한다). 데이터 조회 없이 일반 지식으로 바로 답할 수 "
        "있는 질문이면 기간과 무관하게 general_answer로 답하라.")
    user_msg = (f"질문: {question}\n"
                f"확정 파라미터: 범위={ext.alias_used or '전체'}, 현장={ext.factory_cd or ext.factory_cds or '범위 내'}, "
                f"장비={ext.device_cd or '전체'}, "
                f"기간={period_text}")
    # SQL 검증 거부 시, 거부 사유를 LLM에 알려주고 수정 제안을 한 번 더
    # 받는다(막연한 재질문이 아니라 거부된 SQL과 정확한 사유를 그대로 전달 —
    # 형식 오류 재요청과는 별개로, 최대 1회만 재시도해 비용을 제한한다).
    # 검증·실행을 통과한 SQL 캐시 — 같은 질문·범위·기간·데이터·프롬프트면 LLM을
    # 다시 부르지 않는다(토큰 0, 같은 질문 = 같은 SQL = 같은 숫자). 기간이 없는
    # 질문(일반 지식·기간 되묻기)은 캐시하지 않는다.
    cache = JsonCache(Path(out_dir) / ".t2sql_cache" if period is not None else None)
    ckey = cache_key(
        q=" ".join(question.split()).lower(), factory=ext.factory_cd,
        device=ext.device_cd, channels=ext.channels, factory_cds=ext.factory_cds, device_cds=ext.device_cds,
        period=period.as_dict() if period else None, day_aligned=day_aligned,
        data=data_fingerprint(snap_dir, version), prompt=_PROMPT_HASH)
    cached = cache.get(ckey)
    from_cache = False
    for sql_attempt in (1, 2):
        proposal = None
        if sql_attempt == 1 and cached:
            proposal, from_cache = cached, True
            log.update(cache="hit")
        for attempt in (1, 2):
            if from_cache and sql_attempt == 1:
                break        # 캐시된 SQL로 첫 시도 — LLM 호출 없음
            try:
                proposal = provider.complete_structured(SYSTEM_PROMPT, user_msg, SQL_SCHEMA)
                missing = [k for k in SQL_SCHEMA["required"] if k not in proposal]
                if missing:
                    raise LLMError("bad_llm_output", f"필수 필드 누락: {missing}")
                break
            except LLMError as e:
                if e.code == "bad_llm_output" and attempt == 1:
                    continue
                r.update(status="error", error={"code": e.code, "message": str(e)})
                log.update(outcome=e.code)
                _log(Path(out_dir), log)
                return _san(r)
        log.update(proposal=proposal)

        if not proposal.get("feasible"):
            if period is None and proposal.get("reason") == "PERIOD_REQUIRED":
                # LLM이 "SQL은 필요한데 기간이 없다"고 신호를 준 경우 —
                # feasible=false로 왔더라도 실제로는 기간만 되물으면 되는
                # 질문이다(일반 지식 질문의 '분석 불가'와는 다른 신호).
                if deferred_place:
                    r.update(status="needs_clarification", clarification=deferred_place)
                    log.update(outcome="needs_place")
                    _log(Path(out_dir), log)
                    return _san(r)
                choices = ["어제", "최근 7일", "2030-01-01 ~ 2030-01-14"]
                r.update(status="needs_clarification", clarification={
                    "reason": "조회 기간이 없습니다. 기간을 지정해 주세요.",
                    "choices": choices,
                    "followups": [f"{c} {question}" for c in choices]})
                log.update(outcome="needs_period")
                _log(Path(out_dir), log)
                return _san(r)
            general = (proposal.get("general_answer") or "").strip()
            if general:
                r.update(status="unsupported", error={
                    "code": "general_reference",
                    "message": f"{general} (※ 측정 데이터 분석이 아닌 일반 "
                              "참고 답변입니다)",
                    "fallback_eligible": False})
                log.update(outcome="general_reference")
                _log(Path(out_dir), log)
                return _san(r)
            # 사용자에게는 LLM이 쓴 내부 사유(뷰·컬럼명 등 구현 세부사항이 섞여
            # 나올 수 있음)를 그대로 보여주지 않는다 — 상세 사유는 로그
            # (log.update 위 proposal)에만 남긴다.
            r.update(status="unsupported", error={
                "code": "unsupported",
                "message": "이 질문은 지금 방식으로는 답을 만들지 못했습니다 — 다른 "
                          "표현으로 다시 질문하거나, 더 구체적인 지표로 나눠서 "
                          "질문해 주세요."})
            log.update(outcome="infeasible")
            _log(Path(out_dir), log)
            return _san(r)

        if period is None:
            # LLM이 SQL(feasible=true)을 제안했는데 기간이 없다 — 이제야
            # 실제로 기간이 필요한 질문으로 확인됐으므로 되묻는다.
            if deferred_place:
                r.update(status="needs_clarification", clarification=deferred_place)
                log.update(outcome="needs_place")
                _log(Path(out_dir), log)
                return _san(r)
            choices = ["어제", "최근 7일", "2030-01-01 ~ 2030-01-14"]
            r.update(status="needs_clarification", clarification={
                "reason": "조회 기간이 없습니다. 기간을 지정해 주세요.",
                "choices": choices,
                "followups": [f"{c} {question}" for c in choices]})
            log.update(outcome="needs_period")
            _log(Path(out_dir), log)
            return _san(r)

        v = validate_sql(proposal["sql"], day_aligned_period=day_aligned)
        log.update(validation={"ok": v.ok, "reason": v.reason,
                               "used_views": v.used_views})
        if not v.ok:
            if from_cache:
                cache.delete(ckey)   # 검증 규칙이 바뀌어 더는 통과하지 않음 → 폐기
                from_cache = False
            if sql_attempt == 1:
                user_msg += (
                    "\n\n방금 제안한 아래 SQL이 검증에서 거부됐다 — 거부 사유를 "
                    "고쳐서 같은 질문에 대한 SQL을 다시 제안하라(규칙을 다시 지켜라):\n"
                    f"거부된 SQL: {proposal['sql']}\n거부 사유: {v.reason}")
                continue
            # 사용자에게는 SQL 내부 사유(함수명·허용 목록 등 구현 세부사항)를 그대로
            # 보여주지 않는다 — 상세 사유는 로그(log.update 위 validation)에만 남긴다.
            r.update(status="error", error={
                "code": "sql_rejected",
                "message": "이 질문은 지금 방식으로는 답을 만들지 못했습니다 — 다른 "
                          "표현으로 다시 질문하거나, 더 구체적인 지표로 나눠서 "
                          "질문해 주세요."})
            log.update(outcome="sql_rejected")
            _log(Path(out_dir), log)
            return _san(r)

        r["metric"] = proposal["metric"]
        r["marts_used"] = v.used_views
        r["llm"] = {"provider": provider.name, "proposal_sql": proposal["sql"],
                    "validation": "passed", "output_columns": proposal["output_columns"],
                    "cache": "hit" if from_cache else "miss"}
        r["caveats"] = list(proposal.get("caveats", [])) + [
            "LLM 폴백 질의 — 템플릿 수준의 의미 검증이 제한적입니다 (허용 부분집합만 보장)",
            "'화재 신호'는 확정 사고가 아닙니다"]
        if "v_event_obs" in v.used_views:
            r["caveats"].append("관측 레코드 수 기준입니다 (에피소드 수 아님)")
        if "v_event_episode" in v.used_views:
            r["caveats"].append("에피소드 '시작 시각' 기준입니다")
        if "v_sensor_minute" in v.used_views and "minute" in proposal["sql"].lower():
            pass
        if "over" in json.dumps(proposal.get("output_columns", [])).lower() \
                or ">=" in proposal["sql"]:
            r["caveats"].append("임계 초과 집계는 '분 버킷 수' 기준이며 관측 수·실제 "
                                "지속시간이 아닙니다 (분 해상도 근사)")

        if dry_run:
            r.update(status="ok", dry_run=True)
            r["caveats"].append("dry-run — SQL 검증까지만 수행, 데이터 조회는 하지 않았습니다")
            r["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            log.update(outcome="dry_run_ok")
            _log(Path(out_dir), log)
            return _san(r)

        # ④ 자식 프로세스에서 격리 실행 (타임아웃 → terminate)
        payload = {"marts_dir": Path(snap_dir).as_posix(), "views": v.used_views,
                   "start": period.start.isoformat(sep=" "),
                   "end": period.end.isoformat(sep=" "),
                   "dstart": period.start.date().isoformat(),
                   "dend": (period.end.date() if period.end.time() == dtime.min
                            else period.end.date() + timedelta(days=1)).isoformat(),
                   "factory": ext.factory_cd, "device": ext.device_cd, "factory_cds": ext.factory_cds, "device_cds": ext.device_cds,
                   "sql": proposal["sql"], "row_cap": row_cap,
                   "memory_limit": "1GB", "threads": 2}
        from .t2sql_worker import run_worker
        parent_conn, child_conn = mp.Pipe(duplex=False)
        proc = mp.Process(target=run_worker, args=(payload, child_conn), daemon=True)
        proc.start()
        child_conn.close()
        try:
            if parent_conn.poll(timeout_s):
                out = parent_conn.recv()
            else:
                proc.terminate()
                r.update(status="error", error={
                    "code": "timeout",
                    "message": f"폴백 질의가 {timeout_s}초를 초과해 프로세스를 종료했습니다"})
                log.update(outcome="timeout")
                _log(Path(out_dir), log)
                return _san(r)
        finally:
            proc.join(timeout=5)
            if proc.is_alive():
                proc.kill()
            parent_conn.close()

        log.update(outcome="executed" if out.get("ok") else out.get("code", "error"),
                   executed_sql=f"SELECT * FROM (...) LIMIT {row_cap + 1}",
                   row_count=len(out.get("rows", [])))
        if out.get("ok"):
            if not from_cache:
                cache.put(ckey, {k: proposal[k] for k in
                                 ("feasible", "sql", "metric", "output_columns", "caveats")
                                 if k in proposal})
            _log(Path(out_dir), log)
            break
        if from_cache:
            cache.delete(ckey)
            from_cache = False
        # 실행 오류도 검증 거부와 동일하게 1회 재시도한다 — 실제 DB 오류(바인더
        # 예외 등)를 그대로 LLM에 돌려주면 다음 시도에서 고칠 확률이 높다.
        # 사용자에게는 원본 DB 예외를 노출하지 않는다(내부 구현 누출 방지).
        if sql_attempt == 1:
            user_msg += (
                "\n\n방금 제안한 아래 SQL은 검증은 통과했지만 실제 실행 중 오류가 "
                "발생했다 — 오류 원인을 고쳐서 같은 질문에 대한 SQL을 다시 "
                "제안하라:\n"
                f"실패한 SQL: {proposal['sql']}\n실행 오류: {out.get('error', '(사유 없음)')}")
            continue
        _log(Path(out_dir), log)
        r.update(status="error", error={
            "code": out.get("code", "error"),
            "message": "생성된 SQL이 실행 중 오류가 발생했습니다 — 다른 표현으로 "
                      "다시 질문하거나, 더 구체적인 지표로 나눠서 질문해 주세요."})
        return _san(r)

    r["rows"] = [dict(zip(out["columns"], row)) for row in out["rows"]]
    r["row_count"] = len(r["rows"])
    r["truncated"] = out["truncated"]
    if out["truncated"]:
        r["caveats"].append(f"결과가 {row_cap}행으로 잘렸습니다")
    r["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    r["status"] = "ok"
    return _san(r)
