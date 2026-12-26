"""Prepare an isolated real-browser scenario, with no external network access.

Run this, then exercise the browser through native Windows automation or by hand.
The real UI, proxy, backend, parsers and archive run normally; only public fetches
are replaced by one exact synthetic Markdown resource. Shut down from the UI.
This is a browser fixture, not an assertion that manual steps have been performed.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import runpy
import secrets

from local_crawler.archive import Archive
from local_crawler.config import Settings
from local_crawler.desktop.host import DesktopHost
from local_crawler.desktop.instance import write_control_key
from local_crawler.desktop.instance_lock import InstanceLock
from local_crawler.desktop.logs import configure_logging
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService

DOC_URL = "https://docs.example.test/guide.md"
DOC = ("# Window configuration\n\nSet `window_limit=4`. Preserve 1.25, NOT 12.5.\n\n"
       "<script>window.untrusted_source_executed=true</script>\n")


class SyntheticFetcher:
    def __init__(self):
        self.attempts = []

    async def fetch(self, url, **kwargs):
        self.attempts.append({"url": url, "fixture_match": url == DOC_URL})
        if url != DOC_URL:
            raise ValueError("External network is disabled for the browser fixture.")
        return FetchResult(url, DOC.encode(), "text/markdown; charset=utf-8", 200,
                           headers={"etag": '"synthetic-ui-doc"'})

    async def aclose(self):
        pass


async def run(root, open_mode):
    if root.exists() and any(root.iterdir()):
        raise ValueError("Use a new evidence directory; existing browser evidence is preserved.")
    root.mkdir(parents=True, exist_ok=True)
    project = root / "한글 browser project"
    inbox = project / "inbox"
    inbox.mkdir(parents=True)
    source_root = Path(__file__).resolve().parents[1]
    pdf = runpy.run_path(str(source_root / "tests/pdf_factory.py"))["make_text_pdf"]
    epub = runpy.run_path(str(source_root / "scripts/generate_synthetic_epub.py"))["make_epub"]
    (inbox / "sample.pdf").write_bytes(pdf(4, lambda n: f"UI page {n}: value 1.25 NOT 12.5. " * 50))
    (inbox / "sample.epub").write_bytes(epub(chapters=3))
    settings = Settings(db_path=project / "data/archive.db", document_root=inbox,
                        bearer_token=secrets.token_urlsafe(48), app_mcp="off", ui_port=0)
    archive = Archive(settings.db_path)
    archive.save({"url": "https://example.org/ui-sentinel", "title": "합성 UI 검사 자료",
                  "engine": "text", "markdown": "sentinel original 1.25 NOT 12.5. " * 50
                  + "\n<script>window.untrusted_source_executed=true</script>",
                  "authors": [], "published_at": None, "warnings": [], "links": []})
    archive.close()  # the folder is deleted at the end
    runtime = root / "runtime"
    lock = InstanceLock(runtime)
    if not lock.acquire():
        raise ValueError("Fixture runtime is already running.")
    logger, redactor = configure_logging(runtime / "logs", settings)
    fetcher = SyntheticFetcher()
    host = DesktopHost(settings, runtime, write_control_key(runtime), logger, redactor,
                       open_mode=open_mode, bootstrap_out=root / "bootstrap.json",
                       service_factory=lambda value: CrawlerService(value, allow_local_files=False,
                                                                    fetcher=fetcher))
    instructions = {"mode": "real browser / synthetic isolated sources", "external_wire_requests": 0,
                    "steps": ["Inspect ready state and bootstrap removed from address bar",
                              "Archive: sentinel -> read -> literal script displayed -> citation export",
                              "Docs: custom root https://docs.example.test/, known URL " + DOC_URL
                              + ", query window_limit",
                              "Documents: refresh inbox, sample.pdf pages2-3, then remaining page",
                              "Documents: clear pages, sample.epub chapters2-3",
                              "Inspect status and responsive layout; stop from App shutdown"],
                    "manual_steps_asserted_by_script": False}
    (root / "instructions.json").write_text(json.dumps(instructions, indent=2), encoding="utf-8")
    try:
        await host.run()
    finally:
        lock.release()
        report = {"state": host.state["state"], "manual_steps_asserted_by_script": False,
                  "external_wire_requests": 0, "synthetic_fetch_attempts": fetcher.attempts,
                  "operating_settings_or_db_modified": False,
                  "finished_at": datetime.now(timezone.utc).isoformat()}
        (root / "server-receipt.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--open", choices=("default", "none"), default="default")
    args = parser.parse_args()
    asyncio.run(run(args.evidence_dir.resolve(), args.open))


if __name__ == "__main__":
    main()
