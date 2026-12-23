"""Crawl the test site with the product in a child process, kill it at random, and check what is stored.

The adapter is a function `module:function` (plain or async) called in the child with one dict:

    start_url    where to begin, e.g. http://crawl.test:5123/
    hosts        {"crawl.test": "127.0.0.1", ...}; the adapter must resolve these names itself and go on
                 refusing every other non-public address (the site links to 127.0.0.1 on purpose)
    port         the port of all those hosts
    request      CrawlRequest.to_json()
    data_dir     the same directory on every start: create the job there, or resume the one that exists
    results_path when the job has ended, write one JSON object per line here:
                 {"url", "final_url", "markdown"} for a document, {"error": {"url", "code"}} for a failure

It returns when the job has ended. A nonzero exit that the checker did not cause counts as a crash.

    python scripts/smoke_crawl.py --pages 500 --kills 3
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import inspect
import json
import os
import random
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ADAPTER = "tests.crawl_site.adapter:main"
MAX_CRASHES = 3
SHOWN = 20


def own_peak_memory() -> int | None:
    """Peak resident bytes of this process (not of browsers it starts), or None if unknown."""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                    (name, ctypes.c_size_t) for name in ("peak", "working", "qpp", "qp", "qpnp", "qnp", "pf", "ppf")]

            counters = Counters(cb=ctypes.sizeof(Counters))
            current = ctypes.windll.kernel32.GetCurrentProcess
            current.restype = wintypes.HANDLE
            query = ctypes.windll.psapi.GetProcessMemoryInfo
            query.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
            return int(counters.peak) if query(current(), ctypes.byref(counters), counters.cb) else None
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, AttributeError):
        return None
    return None


def run_child(adapter: str, spec_path: str) -> int:
    # The child measures itself: on Windows the process we start may be only the venv's launcher.
    peak_path = Path(spec_path).with_name("peak.txt")
    ended = threading.Event()

    def sample() -> None:
        best = 0
        while True:
            last = ended.wait(0.2)
            peak = own_peak_memory() or 0
            if peak > best:
                best = peak
                with peak_path.open("a", encoding="ascii") as handle:
                    handle.write(f"{peak}\n")
            if last:
                return

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    try:
        module, _, name = adapter.partition(":")
        function = getattr(importlib.import_module(module), name or "main")
        result = function(json.loads(Path(spec_path).read_text(encoding="utf-8")))
        if inspect.isawaitable(result):
            async def wait():
                return await result
            result = asyncio.run(wait())
        return result if isinstance(result, int) else 0
    finally:
        ended.set()
        sampler.join(5)


def recorded_peak(path: Path) -> int | None:
    try:
        words = path.read_text(encoding="ascii").split()
    except OSError:
        return None
    return max((int(word) for word in words if word.isdigit()), default=None)


def child_output() -> int:
    """The child's prints go to stderr, so stdout stays one JSON report."""
    try:
        return sys.stderr.fileno()
    except (AttributeError, OSError, ValueError):     # captured or missing stderr
        return subprocess.DEVNULL


def kill_tree(process: subprocess.Popen) -> None:
    """Kill the child and what it started, as a power cut would."""
    if process.poll() is None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, check=False)
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.kill()
    process.wait(30)


def read_lines(path: Path, *, errors: bool):
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                value = json.loads(line)
                if ("error" in value) == errors:
                    yield value["error"] if errors else value


def run(args: argparse.Namespace) -> dict:
    sys.path[:0] = [str(ROOT), str(ROOT / "src")]
    from local_crawler.crawl_contract import CrawlRequest, ReadOptions
    from tests.crawl_site.site import HOSTS, CrawlSite
    from tests.crawl_site.truth import audit, compare, expected

    rng = random.Random(args.kill_seed if args.kill_seed is not None else args.seed)
    report: dict = {"seed": args.seed, "pages": args.pages, "kills_asked": args.kills, "kills_done": 0,
                    "crashes": 0, "completed": False, "peak_memory_bytes": None}
    with tempfile.TemporaryDirectory(prefix="smoke-crawl-", ignore_cleanup_errors=True) as temp, \
            CrawlSite(args.seed, args.pages) as site:
        request = CrawlRequest(
            "crawl", (site.url("/"),), limit=args.limit or min(args.pages * 2, 100_000),
            sitemap=args.sitemap, allow_subdomains=args.allow_subdomains, max_concurrency=args.max_concurrency,
            delay_seconds=args.delay, read=ReadOptions(mode=args.mode))
        truth = expected(site, request)
        results_path = Path(temp) / "results.jsonl"
        spec_path = Path(temp) / "spec.json"
        spec_path.write_text(json.dumps({
            "start_url": site.url("/"), "hosts": {host: "127.0.0.1" for host in HOSTS}, "port": site.port,
            "request": request.to_json(), "data_dir": str(Path(temp) / "data"),
            "results_path": str(results_path)}, ensure_ascii=False), encoding="utf-8")
        env = {**os.environ, "PYTHONUTF8": "1",
               "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT), os.environ.get("PYTHONPATH", "")])}
        env.pop("OPENAI_API_KEY", None)
        command = [sys.executable, str(Path(__file__).resolve()), "--child", str(spec_path),
                   "--adapter", args.adapter]
        # Kill after random amounts of progress, so the moments fall all over the job.
        span = max(args.kills + 1, int(len(truth.groups) * 0.9))
        marks = sorted(rng.sample(range(1, span + 1), args.kills))
        started = time.monotonic()
        while True:
            results_path.unlink(missing_ok=True)
            process = subprocess.Popen(command, env=env, stdout=child_output(), start_new_session=os.name != "nt")
            killed = False
            try:
                while process.poll() is None:
                    if time.monotonic() - started > args.timeout:
                        report["timed_out"] = True
                        break
                    if marks and len(site.records) >= marks[0]:
                        time.sleep(rng.random() * 0.2)
                        if process.poll() is None:
                            marks.pop(0)
                            killed = True
                            report["kills_done"] += 1
                        break
                    time.sleep(0.02)
            finally:
                if killed or process.poll() is None:
                    kill_tree(process)
            if report.get("timed_out"):
                break
            if killed:
                site.new_generation()
                continue
            if process.returncode == 0:
                report["completed"] = True
                break
            report["crashes"] += 1
            site.new_generation()
            if report["crashes"] >= MAX_CRASHES:
                break
        report["elapsed_seconds"] = round(time.monotonic() - started, 2)
        report["peak_memory_bytes"] = recorded_peak(Path(temp) / "peak.txt")
        report["requests"] = len(site.records)
        if results_path.exists():
            outcome = compare(truth, read_lines(results_path, errors=False), read_lines(results_path, errors=True))
        else:
            outcome = compare(truth, ())
            report["completed"] = False
        violations = audit(list(site.records), request, crawl_delay=site.crawl_delay)
        report["forbidden_requests"] = len(site.forbidden_hits)
    # Long lists are cut in the report; the counts stay exact.
    for name, value in outcome.items():
        if isinstance(value, list):
            report[name] = {"count": len(value), "first": value[:SHOWN]}
        else:
            report[name] = value
    report["violations"] = {"count": len(violations), "by_rule": dict(Counter(v["rule"] for v in violations)),
                            "first": violations[:SHOWN]}
    report["ok"] = (report["completed"] and not violations and not report["forbidden_requests"]
                    and not outcome["over_limit"]
                    and not any(outcome[name] for name in ("missing", "repeated", "wrong_text", "unexpected",
                                                           "missing_errors")))
    return report


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--adapter", default=DEFAULT_ADAPTER, help="module:function run in the child")
    parser.add_argument("--pages", type=int, default=10_000)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--kills", type=int, default=0)
    parser.add_argument("--kill-seed", type=int)
    parser.add_argument("--timeout", type=float, default=3600.0, help="seconds for the whole run")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--sitemap", choices=("include", "skip", "only"), default="include")
    parser.add_argument("--allow-subdomains", action="store_true")
    parser.add_argument("--max-concurrency", type=int)
    parser.add_argument("--delay", type=float)
    parser.add_argument("--mode", choices=("auto", "static", "dynamic"), default="auto")
    parser.add_argument("--output", type=Path, help="also write the report to this file")
    parser.add_argument("--child", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if not 0 <= args.kills <= 1000:
        parser.error("--kills must be between 0 and 1000")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    if args.child:
        return run_child(args.adapter, args.child)
    report = run(args)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
