"""파이프라인 설정. CLI 인자 > JSON 설정 파일 > 기본값 순으로 적용된다."""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path

RAW_COLUMNS = ["NO", "COMPANY_CD", "FACTORY_CD", "DEVICE_CD", "ITEM_CD",
               "ITEM_VALUE", "REG_DT", "REG_ID"]

MERGED_NAME_TOKEN = "통합"


@dataclass
class Config:
    # 입력
    csv_dir: str = "data_in"
    input_mode: str = "merged"            # merged | split
    profile_csv: str = "data_in/sensor_profile.csv"  # 없으면 미등록 검사 생략
    # 출력
    out_dir: str = "data_out"
    # DuckDB 실행 자원
    memory_limit: str = "4GB"
    threads: int = 4
    temp_dir: str = ""                    # 빈 값이면 out_dir/_duckdb_tmp
    # 도메인 파라미터
    gap_seconds: int = 180                # 단절 추정: 수신 공백 '초과' 기준
    episode_gap_seconds: int = 600        # 에피소드 분리 간격
    snapshot_min_items: int = 30          # 풀 스냅샷 후보: 같은 초 distinct 항목 수
    special_values: tuple = (-99.0, -100.0)
    gap_groups: tuple = ("EF",)           # 공백 기반 단절을 추정할 그룹
    include_trailing_outage: bool = False
    # 시간대: 변환하지 않으며 가정만 기록한다 (UTC 해석 금지)
    timezone_assumption: str = "Asia/Seoul (unconfirmed)"
    # item_cd 정규화 매핑 (원본 보존, 전체 소문자 변환 금지)
    item_norm_map: dict = field(default_factory=lambda: {"cEnableb4": "cEnableB4"})

    def resolve_temp_dir(self) -> str:
        return self.temp_dir or str(Path(self.out_dir) / "_duckdb_tmp")

    def to_json(self) -> dict:
        d = asdict(self)
        d["special_values"] = list(self.special_values)
        d["gap_groups"] = list(self.gap_groups)
        return d


def load_config(config_path: str | None = None, **overrides) -> Config:
    data = {}
    if config_path:
        data = json.loads(Path(config_path).read_text(encoding="utf-8"))
    data.update({k: v for k, v in overrides.items() if v is not None})
    for key in ("special_values", "gap_groups"):
        if key in data and isinstance(data[key], list):
            data[key] = tuple(data[key])
    cfg = Config(**data)
    # special_values는 숫자·유한값만 — 문자열이 SQL에 섞이는 것을 차단 (D29)
    import math
    for v in cfg.special_values:
        if isinstance(v, bool) or not isinstance(v, (int, float)) \
                or not math.isfinite(v):
            raise ValueError(f"special_values는 유한한 숫자여야 합니다: {v!r}")
    return cfg


def discover_inputs(cfg: Config, files: list[str] | None = None) -> list[Path]:
    """입력 모드에 맞는 CSV 목록을 반환. 통합/분할 혼합은 오류."""
    if cfg.input_mode not in ("merged", "split"):
        raise ValueError(f"input_mode는 merged|split 이어야 합니다: {cfg.input_mode}")
    if files:
        paths = [Path(f) for f in files]
        resolved = [p.resolve() for p in paths]
        if len(set(resolved)) != len(resolved):
            raise ValueError(f"입력 파일 목록에 중복 경로가 있습니다: {files}")
    else:
        d = Path(cfg.csv_dir)
        if not d.is_dir():
            raise FileNotFoundError(f"csv_dir가 없습니다: {d}")
        paths = sorted(d.glob("*.csv"))
    merged = [p for p in paths if MERGED_NAME_TOKEN in p.name]
    split = [p for p in paths if MERGED_NAME_TOKEN not in p.name]
    if files and merged and split:
        raise ValueError(
            "통합 CSV와 분할 CSV는 같은 데이터이므로 동시에 적재할 수 없습니다: "
            f"merged={[p.name for p in merged]}, split={[p.name for p in split]}")
    chosen = merged if cfg.input_mode == "merged" else split
    if not chosen:
        raise FileNotFoundError(f"입력 모드 '{cfg.input_mode}'에 해당하는 CSV가 없습니다")
    missing = [p for p in chosen if not p.is_file()]
    if missing:
        raise FileNotFoundError(f"입력 파일 없음: {missing}")
    return chosen
