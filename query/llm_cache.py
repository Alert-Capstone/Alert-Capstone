"""LLM 결과 캐시 — 같은 입력이면 LLM을 다시 부르지 않는다 (토큰 0 + 결과 일관성).

- 키: 입력 구성요소를 정렬 JSON으로 직렬화한 sha256. 키에 들어가지 않은 것은
  캐시 적중에 영향을 주지 않으므로, 결과를 바꿀 수 있는 입력(프롬프트 본문·
  모델·데이터 버전)은 호출 측이 반드시 키에 넣는다.
- 저장: <dir>/<키 앞 2자>/<키>.json, 임시 파일 → 원자적 교체(동시 요청 안전).
- 캐시는 성능 최적화일 뿐이라 읽기·쓰기 실패는 조용히 무시한다(본 기능 불변).
- LLM_CACHE=off 이면 전부 끈다 (테스트·토큰 측정은 실제 호출이 필요).
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path


def cache_key(**parts) -> str:
    blob = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def data_fingerprint(marts_dir: str | Path, version: str | None) -> str:
    """마트 버전이 있으면 그 값, 없으면(flat 모드) parquet 파일 크기·수정 시각."""
    if version:
        return f"v:{version}"
    d = Path(marts_dir)
    items = sorted((p.name, p.stat().st_size, int(p.stat().st_mtime))
                   for p in d.glob("*.parquet")) if d.is_dir() else []
    return "f:" + cache_key(files=items)[:16]


class JsonCache:
    def __init__(self, directory: str | Path | None):
        off = os.environ.get("LLM_CACHE", "").lower() in ("off", "0", "false")
        self.dir = Path(directory) if directory and not off else None

    def _path(self, key: str) -> Path:
        return self.dir / key[:2] / f"{key}.json"

    def get(self, key: str):
        if self.dir is None:
            return None
        try:
            return json.loads(self._path(key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def put(self, key: str, value) -> None:
        if self.dir is None:
            return
        try:
            p = self._path(key)
            p.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(value, f, ensure_ascii=False)
            os.replace(tmp, p)
        except OSError:
            pass

    def delete(self, key: str) -> None:
        if self.dir is None:
            return
        try:
            self._path(key).unlink()
        except OSError:
            pass
