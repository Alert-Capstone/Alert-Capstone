"""도메인 레지스트리: EF/RS 항목 분류, 허용값, 이벤트 플래그 목록.

원본 표기 `cEnableb4`(B4만 소문자)는 보존하고 item_cd_norm에서만 cEnableB4로 매핑한다.
"""
from __future__ import annotations
import csv
from pathlib import Path

_CH = [f"{s}{i}" for s in ("A", "B") for i in range(1, 5)]  # A1..A4, B1..B4
TEMP_CHANNELS = _CH

# EF 주기 전송 9항목 (평시 매분)
EF_PERIODIC = {f"cTemp{c}" for c in _CH} | {"BatteryVoltage"}

# EF 수치형 항목 (나머지 EF 항목은 Boolean 플래그)
EF_NUMERIC = EF_PERIODIC | {f"sTemp{c}" for c in _CH}

_DEV = ["Valve", "GasDetector", "Solenoid", "Damper"]
EF_BOOLEAN = (
    {"sExtInput", "sSolenoidOperation", "AdapterStatus", "BatteryStatus",
     "SolenoidAStatus", "SolenoidBStatus",
     "eExtInput", "eGasLeakageA", "eGasLeakageB",
     "eSystemPeripheral", "eSystemWarning", "ESystemFire",
     "eSystemManualA", "eSystemManualB"}
    | {f"sEnable{c}" for c in _CH}
    | {f"cEnable{c}" for c in _CH}          # 정규화 기준 (cEnableB4 포함)
    | {f"eTemp{c}" for c in _CH}
    | {f"s{d}{ab}" for d in _DEV for ab in "AB"}
    | {f"c{d}{ab}" for d in _DEV for ab in "AB"}
    | {f"e{d}{ab}" for d in _DEV for ab in "AB"}
)

# 이벤트 에피소드 대상 플래그 (item_cd_norm 기준): EF의 e-계열 + RS fire
EF_EVENT_FLAGS = {i for i in EF_BOOLEAN
                  if i.startswith("e") or i == "ESystemFire"}
EVENT_FLAG_ITEMS = EF_EVENT_FLAGS | {"fire"}

# 감지·기동 상태 구간. 화재 사건 카운터로 사용 금지.
DETECTION_STATE_ITEMS = {"fire", "ESystemFire"}

# Boolean/상태 허용값 (item_cd_norm 기준). 위반은 제거하지 않고 보고만 한다.
ALLOWED_VALUES = {i: {0.0, 1.0} for i in EF_BOOLEAN}
ALLOWED_VALUES["fire"] = {0.0, 1.0}
ALLOWED_VALUES["error_code"] = {float(x) for x in range(8)}   # 0=정상, 7=통신장애
ALLOWED_VALUES["battery"] = {float(x) for x in range(7)}      # 0=Normal, 4=Low (Range 0~6)


def load_known_items(profile_csv: str | Path) -> set[str] | None:
    """sensor_profile.csv에서 등록된 ITEM_CD 집합을 읽는다. 파일이 없으면 None."""
    p = Path(profile_csv)
    if not p.is_file():
        return None
    known: set[str] = set()
    with p.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            ic = (row.get("ITEM_CD") or "").strip()
            if ic:
                known.add(ic)
    return known
