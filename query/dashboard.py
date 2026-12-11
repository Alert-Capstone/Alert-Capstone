"""마지막 데이터 시각 기준 현장·매장/설치 지점 상태. 화재 ON/OFF는 제외."""
from collections import Counter
from functools import lru_cache
from pathlib import Path
from datetime import datetime
import json
import re
from time import perf_counter

import duckdb

from .catalog import Catalog
from .executor import resolve_marts_dir

LABELS = {"abnormal": "이상", "normal": "정상", "disconnected": "끊김"}


def _duration(seconds):
    hours, rest = divmod(int(seconds), 3600)
    minutes, seconds = divmod(rest, 60)
    return " ".join(part for part in (f"{hours}시간" if hours else "",
                                      f"{minutes}분" if minutes else "",
                                      f"{seconds}초" if seconds or not (hours or minutes) else "") if part)


def answer_device_detail(question, now, marts_dir="data_out", catalog=None):
    """대시보드가 생성하는 정확한 상세 요청은 같은 상태 자료로 즉시 답한다.

    자유 질문이나 추가 조건은 기존 자연어 라우터에 맡긴다. 과거 구간 집계와
    데이터 마지막 시점의 수신 공백은 별개이며 합산하거나 서로 대체하지 않는다.
    """
    match = re.fullmatch(r"([A-Za-z0-9_]+)\s+최근\s+7일\s+종합\s+현황", question.strip())
    if not match:
        return None
    cat = catalog or Catalog.from_marts_dir(marts_dir)
    device = match[1]
    if device not in cat.devices:
        return None
    started = perf_counter()
    snapshot = dashboard(marts_dir)
    state = next((d for site in snapshot["sites"] for point in site["stores"]
                  for d in point["devices"] if d["device"] == device), None)
    if state is None:
        return None
    from .service import ask
    r = ask(question, now, marts_dir=marts_dir, catalog=cat, make_chart=False, llm=False)
    if r.get("status") != "ok":
        return r
    as_of = datetime.fromisoformat(snapshot["as_of"])
    last = datetime.fromisoformat(state["last_rx"]) if state["last_rx"] else None
    age = int((as_of - last).total_seconds()) if last else None
    label = LABELS[state["status"]]
    name = cat.device_names.get(device, device)
    r["connection_status"] = dict(state, as_of=snapshot["as_of"],
                                  status_label=label, seconds_since_last_rx=age)
    rows = [
        {"item": "데이터 기준 연결 상태", "value": label, "fact_id": "connection_status"},
        {"item": "상태 기준 시각", "value": snapshot["as_of"], "fact_id": "status_as_of"},
        {"item": "마지막 수신 시각", "value": state["last_rx"] or "수신 기록 없음", "fact_id": "last_rx"},
        {"item": "마지막 수신 이후 공백", "value": _duration(age) if age is not None else "확인 불가", "fact_id": "trailing_silence"},
        {"item": "끊김 판정 기준", "value": _duration(state["stale_after_seconds"]) + " 초과", "fact_id": "stale_threshold"},
    ]
    # 해당 스냅샷의 실제 ETL 설정으로 과거 구간 집계의 적용 대상을 확인한다.
    config = None
    log = Path(marts_dir) / "run_log.jsonl"
    if log.is_file():
        for line in reversed(log.read_text(encoding="utf-8").splitlines()):
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            if entry.get("status") == "success" and (not snapshot["mart_version"] or entry.get("run_id") == snapshot["mart_version"]):
                config = entry.get("config", {})
                break
    gap_groups = config.get("gap_groups") if config is not None else None
    for row in r["rows"]:
        if row["fact_id"] in ("outage_device_cum", "outage_intervals"):
            row["item"] = "기간 중 수신 사이 공백 " + ("누적 시간" if row["fact_id"] == "outage_device_cum" else "구간 수")
            if gap_groups is None or state["group"] not in gap_groups:
                row["value"] = ("집계 대상 아님 (" + ", ".join(gap_groups) + " 장비만 집계)"
                                if gap_groups is not None else "집계 적용 범위 확인 불가")
                row["followup"] = None
                fact = r.get("facts", {}).get(row["fact_id"])
                if fact:
                    fact.update(value=None, display=row["value"])
    r["rows"] = rows + r["rows"]
    r["row_count"] = len(r["rows"])
    r["route"] = "dashboard_detail"
    r["summary"] = (f"{name}의 연결 상태는 데이터 기준 시각 {snapshot['as_of']}에 '{label}'입니다. "
                    f"마지막 수신은 {state['last_rx'] or '기록 없음'}입니다. ")
    if state["status"] == "disconnected" and age is not None:
        r["summary"] += (f"이후 {_duration(age)} 동안 수신이 없어 판정 기준 "
                         f"({_duration(state['stale_after_seconds'])})보다 깁니다. ")
    else:
        r["summary"] += state["reason"] + ". "
    r["summary"] += "최근 7일의 관측 기록은 아래와 같습니다."
    r["interpretation_note"] = ("마지막 수신 이후 공백과 기간 중 수신 사이의 공백 구간은 서로 다른 지표입니다. "
                                "과거 구간이 0개이거나 집계 대상이 아니어도 기준 시각에는 끊김일 수 있습니다.")
    r["caveats"].append("연결 상태는 보유 데이터 마지막 시각 기준입니다. 수신 공백만으로 실제 장비 고장이나 카메라 영상 작동 여부를 확정하지 않습니다.")
    r["elapsed_ms"] = r["total_elapsed_ms"] = round((perf_counter() - started) * 1000, 1)
    return r


def rollup(states):
    states = set(states)
    return "abnormal" if "abnormal" in states else "disconnected" if "disconnected" in states else "normal"


def dashboard(marts_dir="data_out"):
    base = Path(marts_dir)
    directory, version, _ = resolve_marts_dir(base)
    path = directory / "clean_long.parquet"
    return _collect(str(base.resolve()), str(directory.resolve()), version,
                    path.stat().st_mtime_ns)


@lru_cache(maxsize=4)
def _collect(base, directory, version, stamp):
    cat = Catalog.from_marts_dir(base)
    con = duckdb.connect()
    try:
        def view(name, filename):
            path = (Path(directory) / filename).as_posix().replace("'", "''")
            con.execute(f"CREATE VIEW {name} AS SELECT * FROM read_parquet('{path}')")
        view("daily", "agg_daily.parquet")
        view("clean", "clean_long.parquet")
        as_of = con.execute("SELECT max(last_rx) FROM daily").fetchone()[0]
        rows = con.execute("""SELECT factory_cd, device_cd, device_group, max(last_rx),
            median(coverage_seconds * 1.0 / nullif(rx_n - 1, 0)) FILTER (WHERE rx_n > 2)
            FROM daily GROUP BY 1,2,3 ORDER BY 1,2""").fetchall()
        # 가장 최근의 실제 상태값을 사용. 과거에 한번 나타난 오류를 현재 오류로 세지 않는다.
        flags = con.execute("""SELECT device_cd, item_cd_norm, arg_max(value_num, reg_dt), max(reg_dt)
            FROM clean WHERE value_state='numeric' AND (
                item_cd_norm='error_code' OR item_cd_norm='eSystemWarning'
                OR (item_cd_norm LIKE 'e%' AND item_cd_norm NOT IN
                    ('eSystemManualA','eSystemManualB','eSystemFire','energy'))
                OR item_cd_norm LIKE 'cTemp%')
            GROUP BY 1,2""").fetchall()
        latest = {}
        for device, item, value, ts in flags:
            issue = (value != 0 if item == "error_code" else
                     value in (-99, -100) if item.startswith("cTemp") else value == 1)
            if issue:
                latest.setdefault(device, []).append((item, ts))
        entities = {}
        for factory, device, group, last_rx, interval in rows:
            threshold = 180 if group == "EF" else max(180, min(86400, int((interval or 8640) * 10)))
            stale = last_rx is None or (as_of - last_rx).total_seconds() > threshold
            issues = [i for i, ts in latest.get(device, [])]
            status = "disconnected" if stale else "abnormal" if issues else "normal"
            reason = (f"마지막 수신 후 {int((as_of-last_rx).total_seconds())}초 경과 (기준 {threshold}초)"
                      if stale and last_rx else "수신 기록 없음" if stale else
                      "명시적 장비 오류·네트워크 이상 신호" if issues else "최근 수신 있음 · 최신 오류 신호 없음")
            name = cat.device_names.get(device, device)
            entity = entities.setdefault((factory, name), {
                "id": factory + ":" + name, "name": name, "factory": factory, "devices": []})
            entity["devices"].append({"device": device, "group": group, "status": status,
                "last_rx": str(last_rx) if last_rx else None, "reason": reason,
                "stale_after_seconds": threshold})
        sites = {}
        for entity in entities.values():
            entity["status"] = rollup(d["status"] for d in entity["devices"])
            entity["status_label"] = LABELS[entity["status"]]
            site = sites.setdefault(entity["factory"], {
                "factory": entity["factory"], "name": cat.factory_label(entity["factory"]), "stores": []})
            site["stores"].append(entity)
        for site in sites.values():
            site["status"] = rollup(s["status"] for s in site["stores"])
            site["status_label"] = LABELS[site["status"]]
            site["counts"] = dict(Counter(s["status"] for s in site["stores"]))
        counts = Counter(e["status"] for e in entities.values())
        return {"as_of": str(as_of), "mart_version": version,
                "counts": {s: counts[s] for s in LABELS}, "store_count": len(entities),
                "device_count": len(rows), "factory_count": len(sites),
                "sites": sorted(sites.values(), key=lambda s: s["name"]),
                "definition": "매장·설치 지점은 현장과 등록 이름 기준입니다. 정상은 수신·오류 신호 기준이며 안전 판정이 아닙니다.",
                "rules": "끊김: EF 수신 공백 180초 초과, 그 외 장비는 관측 전송 간격의 10배(최소 180초). 현장 상태는 이상, 끊김, 정상 순으로 우선합니다. 화재 감지 ON/OFF는 제외합니다."}
    finally:
        con.close()
