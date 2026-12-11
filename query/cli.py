"""질의 CLI (python -m query) — pipeline CLI와 분리된 진입점.

구조화 출력(--json)은 stdout, 로그·오류 안내는 stderr.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from .catalog import Catalog
from .intent import parse_question
from .service import ask, format_human
from .templates import TEMPLATES


def _now(args) -> datetime:
    return args.now if args.now else datetime.now()


def cmd_templates(args) -> int:
    out = [{"template_id": t.id, "title": t.title, "example": t.example,
            "metric": t.metric, "marts": t.marts, "chart": t.chart,
            "status": "DRAFT(개발용 초안 — 기업 빈출 질문 확정 시 교체)"}
           for t in TEMPLATES.values()]
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        for t in out:
            print(f"{t['template_id']:20} {t['title']}")
            print(f"{'':20} 예) {t['example']}")
    return 0


def cmd_catalog(args) -> int:
    cat = Catalog.from_marts_dir(args.marts_dir)
    out = {"factories": sorted(cat.factories),
           "device_count": len(cat.devices),
           "devices_by_factory": {}}
    for d, f in sorted(cat.device_factory.items()):
        out["devices_by_factory"].setdefault(f, []).append(d)
    if args.aliases:
        out["aliases"] = cat.aliases
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        for f in out["factories"]:
            devs = out["devices_by_factory"].get(f, [])
            print(f"{f} ({len(devs)}대): {', '.join(devs[:8])}"
                  + (" …" if len(devs) > 8 else ""))
        if args.aliases:
            for a, spec in cat.aliases.items():
                print(f"별칭 {a} -> {spec['targets']} [{spec.get('kind')}]")
    return 0


def cmd_parse(args) -> int:
    cat = Catalog.from_marts_dir(args.marts_dir)
    p = parse_question(args.question, _now(args), cat)
    out = {"status": p.status, "template_id": p.template_id, "intent": p.intent,
           "now_used": _now(args).isoformat(sep=" "),
           "resolved": ({"factory_cd": p.resolved.factory_cd,
                         "device_cd": p.resolved.device_cd,
                         "channels": p.resolved.channels}
                        if p.resolved else None),
           "period": p.period.as_dict() if p.period else None,
           "top_n": p.top_n, "clarification": p.clarification,
           "error": p.error, "caveats": p.caveats}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _provider(args, purpose: str):
    from .llm import get_provider
    return get_provider(getattr(args, "llm_provider", None), purpose=purpose)


def cmd_llm_status(args) -> int:
    from .llm import llm_status
    print(json.dumps(llm_status(), ensure_ascii=False, indent=2))
    return 0


def cmd_t2sql(args) -> int:
    from .t2sql import t2sql_ask
    r = t2sql_ask(args.question, _now(args), _provider(args, "sql"),
                  marts_dir=args.marts_dir, dry_run=args.dry_run,
                  out_dir=args.out_dir)
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        print(format_human(r))
        if r.get("llm"):
            print(f"  [t2sql] 제안 SQL:\n{r['llm']['proposal_sql']}")
    return 0 if r["status"] in ("ok", "no_data", "needs_clarification",
                                "unsupported") else 1


def cmd_report(args) -> int:
    from datetime import date as _date
    from .report import period_report, weekly_report
    provider = _provider(args, "narrative") if args.llm_narrative else None
    now = args.now or datetime.now()
    common = dict(marts_dir=args.marts_dir, factory=args.factory,
                  device=args.device, out_dir=args.out_dir,
                  make_charts=not args.no_charts,
                  llm_narrative=args.llm_narrative, provider=provider)
    if args.kind == "weekly":
        if not args.week:
            print("weekly 보고서에는 --week가 필요합니다", file=sys.stderr)
            return 2
        week = "last" if args.week == "last" else _date.fromisoformat(args.week)
        r = weekly_report(week, now, **common)
    else:
        charts = (None if args.charts is None else
                  [c.strip() for c in args.charts.split(",") if c.strip()])
        r = period_report(
            now, days=args.days,
            start=_date.fromisoformat(args.start) if args.start else None,
            end=_date.fromisoformat(args.end) if args.end else None,
            charts=charts, **common)
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        title = (r.get("labels") or {}).get("title", "보고서")
        print(f"[{r['status']}] {title} {r['report_id']}")
        for k, v in (r.get("paths") or {}).items():
            print(f"  {k}: {v}")
        for c in r.get("caveats", []):
            print(f"  ⚠ {c}")
        if r.get("error"):
            print(f"  {r['error']['code']}: {r['error']['message']}")
    return 0 if r["status"] in ("ok", "no_data") else 1


def cmd_event_list(args) -> int:
    from .events import list_events
    r = list_events(args.start, args.end, marts_dir=args.marts_dir,
                    factory=args.factory)
    print(json.dumps(r, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if r["status"] == "ok" else 1


def cmd_event_analyze(args) -> int:
    from .events import analyze_event
    r = analyze_event(args.device, args.at, hours=args.hours,
                      rs_device=args.rs_device, marts_dir=args.marts_dir,
                      out_dir=args.out_dir)
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        print(f"[{r['status']}] 이벤트 전후 분석")
        if r.get("chart_path"):
            print(f"  차트: {r['chart_path']}")
        for c in r.get("caveats", []):
            print(f"  ⚠ {c}")
        if r.get("error"):
            print(f"  {r['error']['code']}: {r['error']['message']}")
    return 0 if r["status"] in ("ok", "no_data", "needs_clarification",
                                "unsupported") else 1


def cmd_ask(args) -> int:
    provider = _provider(args, "sql") if args.llm else None
    r = ask(args.question, _now(args), marts_dir=args.marts_dir,
            make_chart=not args.no_chart, out_dir=args.out_dir,
            timeout_s=args.timeout, row_limit=args.row_limit,
            llm=args.llm, llm_provider=provider)
    r.pop("_chart_plotted", None)
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        print(format_human(r))
    return 0 if r["status"] in ("ok", "no_data", "needs_clarification",
                                "unsupported") else 1


def main(argv=None) -> int:
    # Windows 콘솔(cp949)에서 한국어·특수문자 출력이 깨지지 않게 UTF-8 강제
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    p = argparse.ArgumentParser(
        prog="query", description="자동소화장치 IoT 데이터 자연어 질의 (2단계, 규칙 기반)")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp, question=False):
        if question:
            sp.add_argument("question", help="한국어 질문")
            sp.add_argument("--now", default=None, type=datetime.fromisoformat,
                            metavar="ISO",
                            help="상대 날짜 기준 시각 (예: 2030-01-15T00:00). "
                                 "기본: 실제 실행 시각")
        sp.add_argument("--marts-dir", default="data_out",
                        help="1단계 마트 디렉터리 (기본: data_out)")
        sp.add_argument("--json", action="store_true", help="구조화 JSON 출력")

    sp = sub.add_parser("templates", help="지원 템플릿·예시 질문")
    sp.add_argument("--json", action="store_true")
    sp = sub.add_parser("catalog", help="현장·장비·별칭 목록")
    common(sp)
    sp.add_argument("--aliases", action="store_true")
    sp = sub.add_parser("parse", help="질문 해석 결과만 (실행 안 함)")
    common(sp, question=True)
    sp = sub.add_parser("ask", help="질문 실행 (+차트)")
    common(sp, question=True)
    sp.add_argument("--no-chart", action="store_true")
    sp.add_argument("--out-dir", default="query_out", help="차트 출력 디렉터리")
    sp.add_argument("--timeout", type=float, default=30)
    sp.add_argument("--row-limit", type=int, default=2000)
    sp.add_argument("--llm", action="store_true",
                    help="템플릿 밖 질문을 제한된 text-to-SQL 폴백으로 처리 (명시 옵션)")
    sp.add_argument("--llm-provider", default=None,
                    choices=["anthropic", "gemini", "openai", "fake"],
                    help="LLM 공급자 (기본: 환경변수 LLM_PROVIDER 또는 anthropic)")

    sp = sub.add_parser("report", help="주간/기간 보고서 생성 (MD+JSON+HTML+차트)")
    sp.add_argument("kind", choices=["weekly", "period"])
    sp.add_argument("--week", default=None,
                    help="[weekly] 주 시작일(월요일, YYYY-MM-DD) 또는 'last'")
    sp.add_argument("--days", default=None, type=int,
                    help="[period] 기준 시각 포함 최근 N일 (예: 1, 7, 14)")
    sp.add_argument("--start", default=None, help="[period] 시작일 YYYY-MM-DD")
    sp.add_argument("--end", default=None,
                    help="[period] 종료일 YYYY-MM-DD (포함, 생략 시 시작일 하루)")
    sp.add_argument("--charts", default=None,
                    help="[period] 넣을 차트 쉼표 목록: fire,outage,temp (생략 시 전부)")
    sp.add_argument("--now", default=None, type=datetime.fromisoformat,
                    metavar="ISO")
    sp.add_argument("--factory", default=None)
    sp.add_argument("--device", default=None)
    sp.add_argument("--marts-dir", default="data_out")
    sp.add_argument("--out-dir", default="query_out/reports")
    sp.add_argument("--no-charts", action="store_true")
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--llm-narrative", action="store_true",
                    help="LLM 서술 사용 (실패 시 결정적 문장으로 대체)")
    sp.add_argument("--llm-provider", default=None,
                    choices=["anthropic", "gemini", "openai", "fake"])

    sp = sub.add_parser("event-list", help="이벤트(에피소드·수동격발) 목록")
    common(sp, question=False)
    sp.add_argument("--start", required=True, help="YYYY-MM-DD")
    sp.add_argument("--end", required=True, help="YYYY-MM-DD (배타)")
    sp.add_argument("--factory", default=None)

    sp = sub.add_parser("event-analyze", help="이벤트 전후 분석 (차트+JSON)")
    common(sp, question=False)
    sp.add_argument("--device", required=True, help="기준 시각 주변을 볼 EF 장비")
    sp.add_argument("--at", required=True, help="기준 시각 (YYYY-MM-DD HH:MM:SS)")
    sp.add_argument("--hours", type=float, default=3.0, help="전후 N시간 (기본 3)")
    sp.add_argument("--rs-device", default=None,
                    help="발보 마커를 함께 표시할 RS 장비 (명시 선택 — 자동 연결 없음)")
    sp.add_argument("--out-dir", default="query_out/events")

    sp = sub.add_parser("llm-status", help="LLM 공급자 설정 상태 (키 값 미출력)")
    sp = sub.add_parser("t2sql", help="제한된 text-to-SQL 폴백 직접 실행")
    common(sp, question=True)
    sp.add_argument("--dry-run", action="store_true",
                    help="SQL 제안·검증만 수행 (데이터 조회 없음)")
    sp.add_argument("--out-dir", default="query_out")
    sp.add_argument("--llm-provider", default=None,
                    choices=["anthropic", "gemini", "openai", "fake"])

    args = p.parse_args(argv)
    try:
        return {"templates": cmd_templates, "catalog": cmd_catalog,
                "parse": cmd_parse, "ask": cmd_ask,
                "llm-status": cmd_llm_status, "t2sql": cmd_t2sql,
                "report": cmd_report, "event-list": cmd_event_list,
                "event-analyze": cmd_event_analyze}[args.cmd](args)
    except Exception as e:
        print(f"오류: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
