"""Small windowed bootstrap: catch missing packaged imports into a local report."""
import argparse
import json
import os
from pathlib import Path
import sys


def main():
    for stream in ("stdout", "stderr"):
        if getattr(sys, stream) is None:
            setattr(sys, stream, open(os.devnull, "w", encoding="utf-8"))
    if len(sys.argv) > 1 and sys.argv[1] == "self-test":
        parser = argparse.ArgumentParser()
        parser.add_argument("action")
        parser.add_argument("--report", type=Path, required=True)
        args = parser.parse_args()
        if args.report.exists():
            return 1
        try:
            from local_crawler.desktop.installation import verify_bundle
            verify_bundle(Path(sys.executable).parent)
            from local_crawler.desktop.selftest import run_self_test
            result = run_self_test()
        except Exception as error:
            result = {"status": "failed", "error_type": type(error).__name__, "message": str(error)[:500]}
        with args.report.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
        return 0 if result["status"] == "passed" else 1
    # Fail closed until the managed startup is implemented and reviewed.
    from local_crawler.desktop.winapi import message
    message("로컬 연구 크롤러", "이 검사본은 아직 설치·연결 준비 중입니다.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
