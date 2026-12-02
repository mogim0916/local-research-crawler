"""Replay captured bytes through production extraction, with no network access.

Original captures and outputs remain untouched. A separate manifest records the
before/after paths and verifies the raw SHA256 before replaying each document.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from local_crawler.config import Settings
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService

ROOT = Path(__file__).resolve().parents[1]


class OfflineCapture:
    row: dict

    async def fetch(self, url, **kwargs):
        row = self.row
        if url != row["original_url"] and url != row.get("normalized_url"):
            from local_crawler.network import normalize_url
            if url != normalize_url(row["original_url"]):
                raise ValueError("Offline replay URL differs from captured URL")
        content = (ROOT / row["raw_path"]).read_bytes()
        expected = row.get("raw_sha256")
        if expected and hashlib.sha256(content).hexdigest() != expected:
            raise ValueError("Captured raw SHA256 mismatch")
        return FetchResult(url=row.get("final_url", row["original_url"]), content=content,
                           content_type=row.get("content_type", "text/html"),
                           status_code=row.get("status_code", 200))

    async def aclose(self):
        pass


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=ROOT / "docs/research/crawl-samples.json")
    parser.add_argument("--output", type=Path, default=ROOT / "docs/research/reparsed-samples.json")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--import-archive", action="store_true",
                        help="Also import successful final outputs into the user-facing archive")
    args = parser.parse_args()
    args.manifest = args.manifest.resolve()
    args.output = args.output.resolve()
    original = json.loads(args.manifest.read_text(encoding="utf-8"))
    inputs = original["samples"][:args.limit or None]
    output_dir = ROOT / "data/quality-reparsed"
    output_dir.mkdir(parents=True, exist_ok=True)
    captured = OfflineCapture()
    service = CrawlerService(Settings(db_path=output_dir / "archive.db"), fetcher=captured)
    archive = None
    if args.import_archive:
        from local_crawler.archive import Archive
        archive = Archive(ROOT / "data/archive.db")
    revision = hashlib.sha256(b"".join((ROOT / "src/local_crawler" / name).read_bytes()
                              for name in ("service.py", "extraction.py", "documents.py"))).hexdigest()
    started = datetime.now(timezone.utc).isoformat()
    result = {"method": "Offline production-parser replay; no HTTP requests. Raw bytes and original outputs retained.",
              "source_manifest": str(args.manifest.relative_to(ROOT)) if args.manifest.is_relative_to(ROOT) else str(args.manifest),
              "reprocessed_at": started, "extraction_revision_sha256": revision, "samples": []}
    counts = Counter()
    for i, source in enumerate(inputs, 1):
        row = dict(source)
        row["original_status"] = source["status"]
        row["original_output_path"] = source.get("output_path")
        row["original_error"] = source.get("error")
        row["original_error_type"] = source.get("error_type")
        row["original_content_chars"] = source.get("content_chars")
        if not source.get("raw_path"):
            row["reparse_status"] = "unavailable_no_raw"
            counts["unavailable_no_raw"] += 1
        else:
            captured.row = source
            try:
                page = await service._scrape(source["original_url"], "static", 0)
                # Replay time is not a new acquisition time.
                page["fetched_at"] = source.get("fetched_at", source.get("attempted_at"))
                page["reprocessed_at"] = started
                page["extraction_revision_sha256"] = revision
                path = output_dir / (source["id"] + ".json")
                path.write_text(json.dumps(page, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                path.with_suffix(".md").write_bytes(page["markdown"].encode("utf-8"))
                service.archive.save(page)
                if archive:
                    archive.save(page)
                row.update(status="success", reparse_status="success", output_path=path.relative_to(ROOT).as_posix(),
                           title=page["title"], authors=page.get("authors", []), engine=page["engine"],
                           content_chars=len(page["markdown"]), link_count=len(page.get("links", [])),
                           warnings=page.get("warnings", []), error=None,
                           output_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
                row.pop("error_type", None)
                counts["success"] += 1
            except Exception as exc:
                row.update(status="failed", reparse_status="failed", output_path=None, content_chars=0,
                           error_type=type(exc).__name__, error=f"{type(exc).__name__}: {exc}")
                counts["failed"] += 1
        result["samples"].append(row)
        if i % 50 == 0:
            print(json.dumps({"processed": i, **counts}), flush=True)
    await service.aclose()
    result["summary"] = {"total": len(inputs), **counts,
                         "disciplines": dict(Counter(r.get("discipline", "unknown") for r in result["samples"]
                                                     if r["status"] == "success"))}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(args.output)
    print(json.dumps(result["summary"], ensure_ascii=False), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
