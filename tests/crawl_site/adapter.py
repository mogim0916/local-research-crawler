"""Run one crawl of CrawlSite with the real product, for scripts/smoke_crawl.py. Never part of the package.

Only the four test names reach 127.0.0.1, on the test port; everything else keeps the product's checks.
"""

from __future__ import annotations

import json
from pathlib import Path

from local_crawler import network
from local_crawler.config import Settings
from local_crawler.crawl_contract import ACTIVE, CrawlRequest
from local_crawler.crawl_manager import create_manager
from local_crawler.service import CrawlerService


def open_test_hosts(service: CrawlerService, hosts: dict[str, str], port: int) -> None:
    fetcher = service.fetcher
    ordinary = fetcher._public_ip

    async def public_ip(url: str) -> str:
        parts = network.urlsplit(url)
        if parts.hostname in hosts and parts.port == port:
            return hosts[parts.hostname]
        return await ordinary(url)

    fetcher._public_ip = public_ip


async def main(spec: dict) -> None:
    data = Path(spec["data_dir"])
    data.mkdir(parents=True, exist_ok=True)
    settings = Settings(db_path=data / "archive.db", document_root=data / "inbox", browser_mode=spec.get("browser", "off"),
                        crawl_interval_ms=1)      # the test site is our own: only its Crawl-delay slows us
    service = CrawlerService(settings, allow_local_files=False)
    open_test_hosts(service, spec["hosts"], spec["port"])
    manager = create_manager(settings, service)
    try:
        await manager.resume_interrupted()
        jobs = await manager.recent(10)
        job = jobs[0] if jobs else await manager.start(CrawlRequest.from_json(spec["request"]))
        while job.status in ACTIVE:
            job = await manager.wait(job.id, 5)
        print(json.dumps({"status": job.status, "error": job.error, "notes": dict(job.notes)}, ensure_ascii=False))
        with Path(spec["results_path"]).open("w", encoding="utf-8") as out:
            after: int | None = 0
            while after is not None:
                page = await manager.results(job.id, after=after, limit=100)
                for doc in page.documents:
                    meta = doc["metadata"]
                    out.write(json.dumps({"url": meta["sourceURL"], "final_url": meta["url"],
                                          "markdown": doc["markdown"]}, ensure_ascii=False) + "\n")
                after = page.next_after
            for error in await manager.errors(job.id):
                out.write(json.dumps({"error": {"url": error.url, "code": error.code}}, ensure_ascii=False) + "\n")
    finally:
        await manager.aclose()
        await service.aclose()
