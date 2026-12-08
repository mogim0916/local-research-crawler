"""Replay captured institutional sources, optionally acquire only new public URLs.

No original acquisition is repeated. New requests retain all SafeFetcher guards
and are separately recorded with a 40-call/20-MiB budget. No .env is loaded.
"""
from __future__ import annotations
import argparse
import asyncio
import hashlib
import json
import re
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from local_crawler.config import Settings  # noqa: E402
from local_crawler.network import CrawlerNetworkError, FetchResult, SafeFetcher, url_in_scope  # noqa: E402
from local_crawler.service import CrawlerService  # noqa: E402
from verify_institutional_coverage import RecordingFetcher, inspect_sources, source_hashes, write_json, now  # noqa: E402


class ReplayFetcher:
    def __init__(self, captured, new_fetcher=None):
        self.new_fetcher = new_fetcher
        self.rows, self.failures = {}, {}
        self.replayed = 0
        for directory in captured if isinstance(captured, list) else [captured]:
            for line in (directory / "requests.jsonl").read_text(encoding="utf-8").splitlines():
                row = json.loads(line)
                if row.get("raw") and not row.get("error_code"):
                    self.rows.setdefault(row["requested_url"], (row, directory))
                elif row.get("network_call") and row.get("error_code"):
                    self.failures.setdefault(row["requested_url"], row)

    async def fetch(self, url, *, scope_prefix=None, respect_robots=True, max_bytes=None):
        if not respect_robots:
            raise AssertionError("Replay must not bypass public fetch policy")
        captured_row = self.rows.get(url)
        if captured_row:
            row, directory = captured_row
            self.replayed += 1
            if not scope_prefix or not url_in_scope(row["final_url"], scope_prefix):
                raise CrawlerNetworkError("Captured redirect outside scope", url=row["final_url"])
            raw_path = (directory / row["raw"]).resolve()
            if not raw_path.is_relative_to(directory.resolve()):
                raise ValueError("Invalid captured raw path")
            raw = raw_path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != row["sha256"]:
                raise ValueError("Captured original hash mismatch")
            if max_bytes is not None and len(raw) > max_bytes:
                raise CrawlerNetworkError("Captured response exceeds size limit", url=url)
            return FetchResult(row["final_url"], raw, row.get("content_type", ""),
                               row["status_code"], row["public_headers"], len(raw), len(raw))
        failed = self.failures.get(url)
        if failed:
            self.replayed += 1
            message = "Captured redirect outside scope" if failed["error_code"] == "out_of_scope" else (
                "robots disallowed in captured run" if "robots" in failed["error_code"] else "Captured HTTP failure")
            raise CrawlerNetworkError(message, url=failed.get("final_url") or url,
                                      status_code=failed.get("status_code"))
        if self.new_fetcher:
            return await self.new_fetcher.fetch(url, scope_prefix=scope_prefix,
                                                respect_robots=True, max_bytes=max_bytes)
        raise CrawlerNetworkError("No captured response; offline replay made no new request", url=url)

    async def aclose(self):
        if self.new_fetcher:
            await self.new_fetcher.aclose()


async def run(args):
    output = args.output.resolve()
    if not output.is_relative_to((ROOT / "tmp").resolve()) or output.exists():
        raise ValueError("Choose a new output directory below this checkout's tmp/")
    output.mkdir(parents=True)
    spec_bytes = args.spec.read_bytes()
    spec = json.loads(spec_bytes)
    native = RecordingFetcher(SafeFetcher(), output, {
        "logical_fetch_calls": 40, "calls_per_host": 10,
        "download_charge_bytes": 20 * 1024 * 1024, "individual_bytes": 10 * 1024 * 1024,
    }) if args.allow_new_native else None
    fetcher = ReplayFetcher(args.captured, native)
    before = source_hashes()
    before["scripts/replay_institutional_coverage.py"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    write_json(output / "start.json", {"at": now(), "source_sha256": before,
               "captured": [str(path) for path in args.captured], "allow_new_native": args.allow_new_native,
               "spec_sha256": hashlib.sha256(spec_bytes).hexdigest()})
    service = CrawlerService(Settings(db_path=output / "isolated" / "replay.db",
                                      document_root=output / "synthetic-inbox", app_mcp="off"),
                             fetcher=fetcher, allow_local_files=False)
    results = []
    try:
        for case in spec["known_urls"] + spec["profiles"]:
            if not re.fullmatch(r"[a-z0-9-]+", case["id"]):
                raise ValueError("Invalid case ID")
            if native:
                native.context = case["id"]
            path = output / "results" / case["id"]
            path.mkdir(parents=True)
            kwargs = {"site": case["site"]} if case.get("site") else {"root_url": case["root_url"]}
            if case["kind"] == "profile":
                mapped = await service.map_docs(**kwargs, filter=case["query"], limit=500)
                write_json(path / "map.json", mapped)
            if case["kind"] == "known_url":
                kwargs["urls"] = [case["url"]]
            result = await service.query_docs(case["query"], **kwargs, max_pages=2, max_sections=2,
                                               max_chars_per_section=4000)
            write_json(path / "query.json", result)
            summary = {"id": case["id"], **inspect_sources(service, result, output)}
            results.append(summary)
            write_json(path / "summary.json", summary)
            print(json.dumps({"case": case["id"], "outcome": summary["outcome"],
                              "sections": summary["relevant_sections"]}), flush=True)
    finally:
        await service.aclose()
        after = source_hashes()
        after["scripts/replay_institutional_coverage.py"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        write_json(output / "receipt.json", {"at": now(), "results": results,
            "source_sha256_before": before, "source_sha256_after": after,
            "source_unchanged_during_run": before == after,
            "captured_source_reuses": fetcher.replayed,
            "new_native": native.snapshot() if native else {"logical_fetch_calls": 0},
            "operating_archive_accessed": False, "semantic_source_comparison": "separate QA required"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", required=True, type=Path)
    parser.add_argument("--captured", required=True, type=Path, action="append")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--allow-new-native", action="store_true")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
