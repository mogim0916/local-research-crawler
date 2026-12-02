"""Urgent known-item author-repository acquisitions, separate from topic recall.

Does not touch the active checkpoint writer. These finite artifacts are counted
only after explicit later import/review; no arbitrary PMC website scraping.
"""
import asyncio
from datetime import datetime, timezone
import hashlib
import json

from collect_expansion_corpus import DATA, DOCS, ROOT
from local_crawler.config import Settings
from local_crawler.network import SafeFetcher
from local_crawler.service import CrawlerService

CASES = [
    {"doi": "10.1038/nature05631", "pmcid": "PMC2244801", "name": "Koenigs2007 author-deposited Harvard PDF",
     "url": "https://bpb-us-e1.wpmucdn.com/websites.harvard.edu/dist/0/59/files/2022/03/koenigsetal_2007.pdf"},
    {"doi": "10.1093/scan/nsm001", "pmcid": "PMC2555449", "name": "Ciaramelli2007 Bologna official open repository PDF",
     "url": "https://cris.unibo.it/bitstream/11585/49817/1/Selective%20deficit%20in%20personal%20moral%20judgment%20following%20damage%20to%20ventromedial%20prefrontal%20cortex.pdf"},
]


class Capture:
    def __init__(self):
        self.inner = SafeFetcher(concurrency=2)
        self.results = {}

    async def fetch(self, url, **kwargs):
        response = await self.inner.fetch(url, **kwargs)
        self.results[url] = response
        return response

    async def aclose(self):
        await self.inner.aclose()


async def main():
    out = DATA / "known-item-artifacts"
    out.mkdir(exist_ok=True)
    manifest = DOCS / "known-patient-case-acquisitions.jsonl"
    existing = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()] if manifest.exists() else []
    seen = {row["original_url"] for row in existing}
    fetcher = Capture()
    service = CrawlerService(Settings(db_path=out / "archive.db"), fetcher=fetcher)
    try:
        for case in CASES:
            if case["url"] in seen:
                continue
            capture_id = "known-" + hashlib.sha256(case["url"].encode()).hexdigest()[:20]
            row = {"id": capture_id, "original_url": case["url"], "doi": case["doi"],
                   "identifiers": {"pmcid": case["pmcid"], "doi": case["doi"]},
                   "discipline": "psychology", "source_channel": "academic",
                   "source_name": case["name"], "test_mode": "explicit_known_item_acquisition_not_topic_recall",
                   "captured_at": datetime.now(timezone.utc).isoformat(), "included_in_main_corpus_counts": False}
            try:
                page = await service._scrape(case["url"], "static", 0)
                page_path = out / f"{capture_id}.json"
                page_path.write_text(json.dumps(page, ensure_ascii=False, indent=2), encoding="utf-8")
                text = out / f"{capture_id}.md"
                text.write_bytes(page["markdown"].encode())
                row.update(status="success", title=page.get("title"), chars=len(page["markdown"]),
                           page_count=page.get("page_count"), page_path=page_path.relative_to(ROOT).as_posix(),
                           page_sha256=hashlib.sha256(page_path.read_bytes()).hexdigest(),
                           text_path=text.relative_to(ROOT).as_posix(), text_sha256=hashlib.sha256(text.read_bytes()).hexdigest())
            except Exception as exc:
                row.update(status="failed", error_type=type(exc).__name__, error=str(exc))
            response = fetcher.results.get(case["url"])
            if response:
                raw = out / f"{capture_id}.raw.pdf"
                raw.write_bytes(response.content)
                row.update(raw_path=raw.relative_to(ROOT).as_posix(), raw_sha256=hashlib.sha256(response.content).hexdigest(),
                           final_url=response.url, content_type=response.content_type, fetched_bytes=len(response.content))
            with manifest.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(json.dumps(row, ensure_ascii=True), flush=True)
    finally:
        await service.aclose()


if __name__ == "__main__":
    asyncio.run(main())
