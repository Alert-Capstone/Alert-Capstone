"""CLI: inspect / preprocess / marts / validate / run

예:
  python -m pipeline inspect
  python -m pipeline run --csv-dir data_in --mode merged
  python -m pipeline validate
"""
from __future__ import annotations

import argparse
import json
import sys
import traceback
from datetime import datetime
from pathlib import Path

from . import ingest as ing, marts, quality
from .config import Config, load_config, discover_inputs, RAW_COLUMNS
from .io_utils import Staging, append_run_log, code_version, file_meta, new_run_id

CLEAN_FILES = ["clean_long.parquet", "quarantine.parquet",
               "cast_failures.parquet", "obs_settings.parquet"]


def _build_cfg(args) -> Config:
    return load_config(
        getattr(args, "config", None),
        csv_dir=args.csv_dir, input_mode=args.mode, out_dir=args.out_dir,
        memory_limit=args.memory_limit, threads=args.threads,
        temp_dir=args.temp_dir, gap_seconds=args.gap_seconds,
        episode_gap_seconds=args.episode_gap_seconds,
        snapshot_min_items=args.snapshot_min_items,
        profile_csv=args.profile_csv,
    )


def cmd_inspect(args) -> int:
    cfg = _build_cfg(args)
    paths = discover_inputs(cfg, args.files)
    con = ing.connect(cfg)
    cols = ing.check_schema(con, paths)
    files = ", ".join(f"'{p.as_posix()}'" for p in paths)
    n = con.execute(f"SELECT count(*) FROM read_csv([{files}], header=true, "
                    f"all_varchar=true)").fetchone()[0]
    sample = con.execute(f"SELECT * FROM read_csv([{files}], header=true, "
                         f"all_varchar=true) LIMIT 3").fetchall()
    print(json.dumps({
        "input_mode": cfg.input_mode,
        "files": file_meta(paths),
        "columns": cols,
        "required_columns_ok": all(c in cols for c in RAW_COLUMNS),
        "row_count": n,
        "sample": sample,
    }, ensure_ascii=False, indent=2, default=str))
    return 0


def _run(args, do_ingest: bool, do_marts: bool) -> int:
    cfg = _build_cfg(args)
    run_id = new_run_id()
    out_dir = Path(cfg.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    entry = {"run_id": run_id, "started": datetime.now().isoformat(timespec="seconds"),
             "stages": {"ingest": do_ingest, "marts": do_marts},
             "config": cfg.to_json(), "code_version": code_version()}
    con = ing.connect(cfg)
    staging = Staging(out_dir, run_id)
    try:
        counts = None
        raw_paths = None
        if do_ingest:
            raw_paths = discover_inputs(cfg, args.files)
            entry["inputs"] = file_meta(raw_paths)
            counts = ing.ingest(con, cfg, raw_paths, staging.dir)
            entry["row_counts"] = counts
        clean_path = (staging.dir if do_ingest else out_dir) / "clean_long.parquet"
        if do_marts:
            if not clean_path.is_file():
                raise FileNotFoundError(
                    f"clean_long.parquet 없음: {clean_path} — 먼저 preprocess를 실행하세요")
            marts.build_all(con, cfg, clean_path, staging.dir)

        # 검증: 통과한 산출물만 승격
        check_dir = staging.dir if do_ingest else out_dir
        if not do_ingest and do_marts:
            # 마트만 재생성: 승격된 clean을 스테이징으로 복사해 검증 경로를 통일
            import shutil
            for f in CLEAN_FILES:
                srcf = out_dir / f
                if srcf.is_file():
                    shutil.copyfile(srcf, staging.dir / f)
            check_dir = staging.dir
        checks = quality.validate(con, cfg, check_dir, counts=counts,
                                  raw_paths=raw_paths)
        entry["validation"] = checks

        if do_ingest and counts is not None:
            report = quality.quality_report(con, cfg, check_dir, counts)
            (staging.dir / "quality_report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8")

        promote = []
        if do_ingest:
            promote += CLEAN_FILES + ["quality_report.json"]
        if do_marts:
            promote += marts.MART_FILES
        if not do_ingest and do_marts:
            for f in CLEAN_FILES:  # 복사본 정리 (승격 대상 아님)
                (staging.dir / f).unlink(missing_ok=True)
        staging.promote(promote)
        staging.cleanup_stale()
        entry.update(status="success",
                     finished=datetime.now().isoformat(timespec="seconds"),
                     promoted=promote)
        append_run_log(out_dir, entry)
        result = {"run_id": run_id, "status": "success", "row_counts": counts,
                  "validation_passed": len(entry["validation"])}
        if do_ingest and not do_marts and any(
                (out_dir / f).is_file() for f in marts.MART_FILES):
            result["warning"] = ("clean이 갱신됨 — 기존 마트는 구버전이므로 "
                                 "'pipeline marts'로 재생성 필요")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as e:
        entry.update(status="failed", error=f"{type(e).__name__}: {e}",
                     finished=datetime.now().isoformat(timespec="seconds"),
                     staging_dir=str(staging.dir))
        append_run_log(out_dir, entry)
        traceback.print_exc()
        print(f"\n실패 — 기존 산출물은 보존됨(승격 중 오류는 자동 롤백). "
              f"스테이징: {staging.dir}", file=sys.stderr)
        return 1


def cmd_validate(args) -> int:
    cfg = _build_cfg(args)
    out_dir = Path(cfg.out_dir)
    con = ing.connect(cfg)
    counts = None
    raw_paths = None
    report_path = out_dir / "quality_report.json"
    if report_path.is_file() and not args.skip_raw_recount:
        counts = json.loads(report_path.read_text(encoding="utf-8")).get("row_counts")
        try:
            raw_paths = discover_inputs(cfg, args.files)
        except (FileNotFoundError, ValueError):
            raw_paths = None
    try:
        checks = quality.validate(con, cfg, out_dir, counts=counts, raw_paths=raw_paths)
        print(json.dumps({"status": "pass", "checks": checks},
                         ensure_ascii=False, indent=2))
        return 0
    except quality.ValidationError as e:
        print(json.dumps({"status": "fail", "error": str(e)}, ensure_ascii=False))
        return 1
    except Exception as e:
        # 산출물 부재 등 — 스택트레이스 대신 구조화된 실패로 보고 (검증 B Medium-4)
        print(json.dumps({"status": "fail",
                          "error": f"{type(e).__name__}: {e}"}, ensure_ascii=False))
        return 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="pipeline",
                                description="자동소화장치 IoT 데이터 1단계 ETL")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = Config()
    for name, help_ in [("inspect", "입력 파일·스키마 검사"),
                        ("preprocess", "전처리 및 Parquet 생성"),
                        ("marts", "마트 4개 생성 (승격된 clean_long 사용)"),
                        ("validate", "산출물 품질 검증"),
                        ("run", "전체 파이프라인 (전처리+마트)")]:
        sp = sub.add_parser(name, help=help_)
        # 우선순위 'CLI > JSON 설정 > 기본값'을 지키기 위해 argparse 기본값은
        # 전부 None — 사용자가 명시한 플래그만 overrides로 전달된다 (검증 B High-2).
        sp.add_argument("--csv-dir", default=None, help=f"기본: {d.csv_dir}")
        sp.add_argument("--mode", dest="mode", default=None,
                        choices=["merged", "split"], help=f"기본: {d.input_mode}")
        sp.add_argument("--files", nargs="*", default=None,
                        help="명시적 입력 파일 목록 (통합·분할 혼합/중복 금지)")
        sp.add_argument("--out-dir", default=None, help=f"기본: {d.out_dir}")
        sp.add_argument("--memory-limit", default=None, help=f"기본: {d.memory_limit}")
        sp.add_argument("--threads", type=int, default=None, help=f"기본: {d.threads}")
        sp.add_argument("--temp-dir", default=None)
        sp.add_argument("--gap-seconds", type=int, default=None,
                        help=f"기본: {d.gap_seconds}")
        sp.add_argument("--episode-gap-seconds", type=int, default=None,
                        help=f"기본: {d.episode_gap_seconds}")
        sp.add_argument("--snapshot-min-items", type=int, default=None,
                        help=f"기본: {d.snapshot_min_items}")
        sp.add_argument("--profile-csv", default=None, help=f"기본: {d.profile_csv}")
        sp.add_argument("--config", default=None, help="JSON 설정 파일 경로")
        if name == "validate":
            sp.add_argument("--skip-raw-recount", action="store_true",
                            help="원본 CSV 재집계 생략 (빠른 검증)")
    args = p.parse_args(argv)
    if args.cmd == "inspect":
        return cmd_inspect(args)
    if args.cmd == "preprocess":
        return _run(args, do_ingest=True, do_marts=False)
    if args.cmd == "marts":
        return _run(args, do_ingest=False, do_marts=True)
    if args.cmd == "run":
        return _run(args, do_ingest=True, do_marts=True)
    if args.cmd == "validate":
        return cmd_validate(args)
    return 2
