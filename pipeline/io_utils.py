"""실행 기록, 스테이징 → 원자적 승격, 코드 버전 수집."""
from __future__ import annotations

import json
import os
import subprocess
import time
import uuid
from datetime import datetime
from pathlib import Path


def new_run_id() -> str:
    return time.strftime("%Y%m%dT%H%M%S") + "_" + uuid.uuid4().hex[:6]


def code_version() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, timeout=5,
                              cwd=Path(__file__).parent).stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def file_meta(paths) -> list[dict]:
    out = []
    for p in paths:
        p = Path(p)
        st = p.stat()
        out.append({"path": str(p), "size_bytes": st.st_size,
                    "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")})
    return out


class Staging:
    """실패한 실행이 기존 산출물을 훼손하지 않도록 스테이징 디렉터리에 먼저 쓴다."""

    def __init__(self, out_dir: str | Path, run_id: str):
        self.out_dir = Path(out_dir)
        self.dir = self.out_dir / f"_staging_{run_id}"
        self.dir.mkdir(parents=True, exist_ok=True)

    def path(self, name: str) -> Path:
        return self.dir / name

    def promote(self, names: list[str]) -> None:
        """검증을 통과한 산출물만 최종 경로로 교체한다.

        os.replace는 파일 단위로만 원자적이므로, 교체 전 기존 파일을 백업해 두고
        중간 실패 시 롤백해 부분 승격(혼합 상태)을 방지한다 (검증 B 지적 High-1).

        추가로 **불변 스냅샷**을 만든다 (3-A 버전 일관성):
        - staging 파일을 runs/<run_id>/ 에 하드링크(실패 시 복사)로 고정한 뒤
          flat 교체를 수행한다. 하드링크는 rename 후에도 유효하므로 스냅샷은
          어떤 교체 타이밍에도 완전한 한 버전이다.
        - flat 교체가 전부 성공한 뒤에만 CURRENT 포인터를 단일 os.replace로
          갱신한다. 읽기 측은 CURRENT → runs/<id> 만 열므로 여러 파일 교체의
          중간 상태를 볼 수 없다 (프로세스 간 안전 — 잠금 불필요).
        """
        for name in names:
            src = self.dir / name
            if not src.is_file():
                raise FileNotFoundError(f"스테이징 산출물 없음: {src}")

        # 1) 불변 스냅샷 구성: 승격 대상은 staging에서, 나머지 산출물은 현행
        #    flat에서 하드링크 (marts-only 실행 시 clean 계층 포함 완전한 버전 유지)
        run_id = self.dir.name.removeprefix("_staging_")
        snap = self.out_dir / "runs" / run_id
        snap.mkdir(parents=True, exist_ok=True)
        import shutil
        all_names = set(names) | {p.name for p in self.out_dir.glob("*.parquet")} \
            | ({n for n in ("quality_report.json",)
                if (self.out_dir / n).is_file() or n in names})
        for name in sorted(all_names):
            src = self.dir / name if (self.dir / name).is_file() else self.out_dir / name
            if not src.is_file():
                continue
            dst = snap / name
            try:
                os.link(src, dst)
            except OSError:
                shutil.copyfile(src, dst)
        backup = self.out_dir / f"_backup_{run_id}"
        backup.mkdir(parents=True, exist_ok=True)
        backed_up: list[str] = []
        promoted: list[str] = []
        try:
            for name in names:
                final = self.out_dir / name
                if final.is_file():
                    os.replace(final, backup / name)
                    backed_up.append(name)
            for name in names:
                os.replace(self.dir / name, self.out_dir / name)
                promoted.append(name)
        except Exception:
            # 롤백: 승격된 신규 파일을 스테이징으로 되돌리고 백업을 복원하며,
            # 스냅샷·포인터는 공개하지 않는다.
            for name in reversed(promoted):
                os.replace(self.out_dir / name, self.dir / name)
            for name in reversed(backed_up):
                os.replace(backup / name, self.out_dir / name)
            shutil.rmtree(snap, ignore_errors=True)
            raise
        shutil.rmtree(backup, ignore_errors=True)

        # 2) CURRENT 포인터 원자 갱신 (flat 승격 완료 후에만)
        import json as _json
        tmp = self.out_dir / f"_current_{run_id}.tmp"
        tmp.write_text(_json.dumps({"run_id": run_id,
                                    "path": f"runs/{run_id}"}), encoding="utf-8")
        os.replace(tmp, self.out_dir / "CURRENT")

        # 3) 오래된 스냅샷 정리 — 생성 시각(mtime) 기준 최근 2개 보존 (3-A F-2:
        #    이름 사전순은 같은 초 복수 run에서 보존 규칙이 깨진다), 현재 run 항상 보존
        runs = sorted((self.out_dir / "runs").iterdir(),
                      key=lambda p: p.stat().st_mtime)
        for old in runs[:-2]:
            if old.name != run_id:
                shutil.rmtree(old, ignore_errors=True)

        try:
            next(self.dir.iterdir())
        except StopIteration:
            self.dir.rmdir()

    def cleanup_stale(self) -> None:
        """성공 실행 후 과거 실패가 남긴 스테이징·백업 잔류물을 정리한다 (best-effort)."""
        import shutil
        for d in self.out_dir.glob("_staging_*"):
            if d != self.dir and d.is_dir():
                shutil.rmtree(d, ignore_errors=True)
        for d in self.out_dir.glob("_backup_*"):
            if d.is_dir():
                shutil.rmtree(d, ignore_errors=True)


def append_run_log(out_dir: str | Path, entry: dict) -> None:
    p = Path(out_dir) / "run_log.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
