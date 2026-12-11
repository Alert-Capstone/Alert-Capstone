"""화재 사건 원장. 센서 상태/기동 플래그로 사건을 자동 생성하지 않는다.

data_out/fire_incidents.json은 검증된 사건과 확인 완료한 기간·범위를 담는다.
카운터는 제공 자료에서 확인된 사건 기록 수다. 기록 부재는 확인된 화재 0건이며,
실제 무화재를 보증하지 않는다. 검토 완료 여부는 verified로 별도 관리한다.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

FIRE_LABEL = "확인된 화재"
TEST_LABEL = "화재 테스트"
UNVERIFIED = ("화재 사건 기록 확인이 필요합니다. 센서 감지·기동 상태와 ON/OFF "
              "횟수는 화재 건수에 포함하지 않습니다.")
INCIDENT_TEMPLATES = {
    "fire_episode_count", "fire_episode_daily", "fire_episode_top",
    "fire_episode_list", "fire_zero_sites", "fire_test_count",
}


def _time(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is not None:
        raise ValueError("사건 시각은 원본과 같은 Asia/Seoul 로컬 시각이어야 합니다")
    return result


class FireLedger:
    def __init__(self, base: Path):
        self.path = base / "fire_incidents.json"
        self.version = None
        self.events = []
        self.coverage = []
        if not self.path.is_file():
            return
        raw = self.path.read_bytes()
        data = json.loads(raw)
        if data.get("schema_version") != 1:
            raise ValueError("fire_incidents.json schema_version은 1이어야 합니다")
        ids = set()
        for event in data["incidents"]:
            e = dict(event)
            for key in ("incident_id", "factory_cd", "classification", "source"):
                if not isinstance(e.get(key), str) or not e[key].strip():
                    raise ValueError(f"화재 사건 {key}가 필요합니다")
            if e["incident_id"] in ids:
                raise ValueError("화재 사건 incident_id 중복")
            ids.add(e["incident_id"])
            if e["classification"] not in ("confirmed_fire", "test", "false_alarm"):
                raise ValueError("화재 사건 분류가 올바르지 않습니다")
            if e.get("device_cd") is not None and not isinstance(e["device_cd"], str):
                raise ValueError("device_cd는 장비 코드 또는 null이어야 합니다")
            e["start_ts"] = _time(e["occurred_at"])
            self.events.append(e)
        for coverage in data["coverage"]:
            c = dict(coverage)
            c["start"], c["end"] = _time(c["start"]), _time(c["end"])
            if c["start"] >= c["end"] or not c.get("source"):
                raise ValueError("확인 완료 범위에는 유효한 기간과 확인 근거가 필요합니다")
            if c.get("device_cd") and not c.get("factory_cd"):
                raise ValueError("장비 범위에는 소속 현장이 필요합니다")
            self.coverage.append(c)
        self.version = hashlib.sha256(raw).hexdigest()[:16]

    def verified(self, start, end, factory=None, device=None):
        """요청 범위 전체가 검토 완료됐는지 반환. 확인된 사건 기록 수 집계와 독립."""
        ranges = sorted((c["start"], c["end"]) for c in self.coverage
                        if (not c.get("factory_cd") or c["factory_cd"] == factory)
                        and (not c.get("device_cd") or c["device_cd"] == device))
        cursor = start
        for lo, hi in ranges:
            if lo > cursor:
                break
            cursor = max(cursor, hi)
            if cursor >= end:
                return True
        return False

    def counts(self, start, end, factory=None, device=None):
        # 검토 범위가 미완료여도 근거가 있는 실제 사건은 집계한다.
        # 0은 제공 자료에 확인된 사건 기록이 없다는 의미다.
        events = [e for e in self.events if start <= e["start_ts"] < end
                  and (not factory or e["factory_cd"] == factory)
                  and (not device or e.get("device_cd") == device)]
        return {kind: sum(e["classification"] == kind for e in events)
                for kind in ("confirmed_fire", "test")}

    def register(self, con):
        con.execute("""CREATE TABLE fact_fire_incident (
            incident_id VARCHAR PRIMARY KEY, factory_cd VARCHAR, device_cd VARCHAR,
            start_ts TIMESTAMP, classification VARCHAR, source VARCHAR)""")
        if self.events:
            con.executemany("INSERT INTO fact_fire_incident VALUES (?, ?, ?, ?, ?, ?)",
                            [(e["incident_id"], e["factory_cd"], e.get("device_cd"),
                              e["start_ts"], e["classification"], e["source"])
                             for e in self.events])
