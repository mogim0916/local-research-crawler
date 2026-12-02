"""Capture bounded, robots-respecting real crawler samples (one fetch per URL).

Usage: python scripts/collect_quality_samples.py sample-id=https://example.org/
Raw bytes and full parser results stay in gitignored data/quality-samples.
The compact manifest records failures as well as successes; existing IDs skip.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys

from local_crawler.config import Settings
from local_crawler.network import SafeFetcher
from local_crawler.service import CrawlerService

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data/quality-samples"
MANIFEST = ROOT / "docs/research/crawl-samples.json"


class CaptureFetcher:
    def __init__(self):
        self.inner = SafeFetcher(concurrency=3)
        self.responses = {}

    async def fetch(self, url, **kwargs):
        response = await self.inner.fetch(url, **kwargs)
        self.responses[asyncio.current_task()] = response
        return response

    async def aclose(self):
        await self.inner.aclose()


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else {
        "scope": "Bounded public research/study samples; no personal-course alignment confirmed.",
        "method": "CrawlerService._scrape via default SafeFetcher; robots/DNS/redirect/size limits retained. Each URL fetched once, raw bytes saved before parsing output is inspected.",
        "samples": [],
    }
    fetcher = CaptureFetcher()
    service = CrawlerService(Settings(db_path=OUT / "archive.db"), fetcher=fetcher)
    sem = asyncio.Semaphore(3)
    async def collect(arg):
        async with sem:
            sample_id, url = arg.split("=", 1)
            if not re.fullmatch(r"[a-z0-9-]+", sample_id):
                raise ValueError("Sample ID must use lowercase ASCII letters, digits and hyphens")
            if any(s["id"] == sample_id or s["original_url"] == url for s in manifest["samples"]):
                print(json.dumps({"id": sample_id, "status": "skipped_existing"}))
                return
            row = {"id": sample_id, "original_url": url,
                   "attempted_at": datetime.now(timezone.utc).isoformat()}
            try:
                page = await service._scrape(url, "static", 0)
                output = OUT / f"{sample_id}.json"
                output.write_text(json.dumps(page, ensure_ascii=False, indent=2), encoding="utf-8")
                (OUT / f"{sample_id}.md").write_bytes(page["markdown"].encode("utf-8"))
                row.update(status="success", final_url=page["final_url"],
                           fetched_at=page["fetched_at"], title=page["title"],
                           authors=page.get("authors", []), engine=page["engine"],
                           content_chars=len(page["markdown"]), link_count=len(page.get("links", [])),
                           warnings=page.get("warnings", []), output_path=output.relative_to(ROOT).as_posix())
            except Exception as exc:
                row.update(status="failed", error_type=type(exc).__name__, error=str(exc),
                           error_url=getattr(exc, "url", None), status_code=getattr(exc, "status_code", None))
            response = fetcher.responses.pop(asyncio.current_task(), None)
            if response is not None:
                suffix = (".pdf" if response.content.startswith(b"%PDF-") else
                          ".txt" if response.content_type.startswith("text/plain") else ".html")
                raw = OUT / f"{sample_id}.raw{suffix}"
                raw.write_bytes(response.content)
                row.update(final_url=response.url, content_type=response.content_type,
                           fetched_bytes=len(response.content), status_code=response.status_code,
                           raw_sha256=hashlib.sha256(response.content).hexdigest(),
                           raw_path=raw.relative_to(ROOT).as_posix())
            manifest["samples"].append(row)
            MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(row, ensure_ascii=False), flush=True)
    args = sys.argv[1:]
    if args and args[0] == "--input":
        args = [f"{r['id']}={r['url']}" for r in json.loads(Path(args[1]).read_text(encoding="utf-8"))]
    # Deduplicate the batch before tasks start; completed rows are appended without
    # await points, so concurrent requests cannot race manifest writes.
    seen = {r["original_url"] for r in manifest["samples"]}
    unique = []
    for arg in args:
        url = arg.split("=", 1)[1]
        if url not in seen:
            seen.add(url)
            unique.append(arg)
    try:
        await asyncio.gather(*(collect(arg) for arg in unique))
    finally:
        await service.aclose()


if __name__ == "__main__":
    asyncio.run(main())
