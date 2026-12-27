"""Synchronous, local-only commands. The server supplies its isolated registration probe."""

from __future__ import annotations

import json
import sys

from . import migration, usage_ledger as ledger

COMMANDS = ("migration-check", "usage-ledger")


def _invalid(_message):
    # argparse includes rejected values in diagnostics. They can contain private data.
    message = "명령 또는 입력 항목이 잘못되었습니다. --help에서 허용된 값과 필수 항목을 확인하세요."
    print(json.dumps({"ok": False, "error": message}, ensure_ascii=False), file=sys.stderr)
    raise SystemExit(2)


def local_command(subparsers, name, title):
    parser = subparsers.add_parser(name, help=title, description=title, allow_abbrev=False, add_help=False)
    parser.add_argument("-h", "--help", action="help", help="사용법을 표시하고 종료합니다.")
    parser.error = _invalid
    parse = parser.parse_known_args

    def strict(args=None, namespace=None):
        # Do not let unexpected arguments propagate to the parent parser's diagnostic.
        parsed, rest = parse(args, namespace)
        if rest:
            _invalid(None)
        return parsed, rest

    parser.parse_known_args = strict
    return parser


def _days(raw: str) -> int:
    if not 1 <= len(raw) <= 3 or not raw.isascii() or not raw.isdecimal():
        raise ValueError
    return int(raw)


def register(subparsers):
    local_command(subparsers, "migration-check", "서버에 접속하지 않고 설치된 도구·경로·설정을 확인합니다.")
    usage = local_command(subparsers, "usage-ledger", "이 PC에서 직접 적는 사용 기록을 관리합니다.")
    verbs = usage.add_subparsers(dest="operation", required=True)
    record = local_command(verbs, "record", "작업 시도 한 건을 기록합니다. 주소·내용·사용자 정보는 입력하지 마세요.")
    record.add_argument("--category", required=True, choices=ledger.CATEGORIES, help="작업 분류")
    record.add_argument("--tool", required=True, choices=ledger.TOOLS, help="시도한 로컬 도구")
    record.add_argument("--outcome", required=True, choices=ledger.OUTCOMES,
                        help="로컬 완료, Firecrawl 필요, 다른 도구 필요, 미해결 중 하나")
    record.add_argument("--reason", choices=ledger.REASONS, help="로컬 완료 외에는 필수인 사유")
    summary = local_command(verbs, "summary", "직접 기록한 시도만 집계합니다.")
    summary.add_argument("--days", type=_days, default=30, help="UTC 오늘을 포함한 최근 1~365일 (기본 30일)")


def run(args, settings, *, probe) -> int:
    try:
        if args.command == "migration-check":
            report = migration.check(settings, probe=probe)
        elif args.operation == "record":
            report = ledger.record(settings, category=args.category, tool=args.tool,
                                   outcome=args.outcome, reason=args.reason)
        else:
            report = ledger.summary(settings, days=args.days)
    except ledger.LedgerError as exc:
        report = {"ok": False, "error": str(exc)}
    except Exception:
        report = {"ok": False, "error": "설치 환경과 프로젝트의 파일 접근 권한을 확인하세요."}
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    return 0 if report["ok"] else 1
