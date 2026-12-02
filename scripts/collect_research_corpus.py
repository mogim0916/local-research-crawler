"""Bounded multi-discipline capture using the production fetcher and service.

No policy overrides, network retries, credentials, media or archive downloads.
Seed entries define explicit scopes; discovered links cannot widen them.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit
from urllib.parse import urljoin

from lxml import html

from local_crawler.config import Settings
from local_crawler.network import SafeFetcher, normalize_url, url_in_scope
from local_crawler.service import CrawlerService

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data/quality-samples"
MANIFEST = ROOT / "docs/research/crawl-samples.json"


def infer_discipline(url):
    if any(x in url for x in ("18-", "calculus", "linear-algebra")):
        return "mathematics"
    if any(x in url for x in ("9-00", "psyc-", "psychology")):
        return "psychology"
    if any(x in url for x in ("phil-", "plato.stanford")):
        return "philosophy"
    if any(x in url for x in ("cmu.edu/teaching", "learning-how")):
        return "education"
    return "computer_science"


def kind(url, mime=""):
    if "pdf" in mime or urlsplit(url).path.lower().endswith(".pdf"):
        return "pdf"
    if mime.startswith("text/plain") or url.endswith((".txt", ".py")):
        return "code_text" if any(x in url for x in ("cs106", "cs229", "aiml", "python")) else "plain_text"
    if "transcript" in url.lower():
        return "transcript_html"
    if "/lecture-" in url and "yale.edu" in url:
        return "lecture_transcript"
    if "/resources/" in url:
        return "resource_page"
    if "/pages/" in url:
        return "course_content"
    return "html"


class CaptureFetcher:
    def __init__(self):
        self.inner = SafeFetcher(concurrency=6)
        self.responses = {}

    async def fetch(self, url, **kwargs):
        response = await self.inner.fetch(url, **kwargs)
        self.responses[asyncio.current_task()] = response
        return response

    async def aclose(self):
        await self.inner.aclose()


async def main():
    seed_path = Path(sys.argv[1])
    seeds = json.loads(seed_path.read_text(encoding="utf-8"))
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    rows = manifest["samples"]
    for row in rows:
        row.setdefault("discipline", infer_discipline(row["original_url"]))
        row.setdefault("content_kind", kind(row["original_url"], row.get("content_type", "")))
        row.setdefault("learner_alignment", "catalogue_or_baseline; see personalization evidence")
    existing = {normalize_url(r["original_url"]): r for r in rows}
    attempted = set(existing)
    queued = set()
    queue = []
    counts = Counter(r["discipline"] for r in rows if r["status"] == "success")
    success_urls = {r["final_url"] for r in rows if r["status"] == "success"}
    hosts = Counter(urlsplit(r["original_url"]).hostname for r in rows)
    per_seed = Counter()
    pdf_attempts = sum(r["content_kind"] == "pdf" for r in rows)
    byte_total = sum(r.get("fetched_bytes", 0) for r in rows)
    start = time.monotonic()
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    hashes = {}
    for name in ("service.py", "documents.py", "extraction.py"):
        path = ROOT / "src/local_crawler" / name
        if path.exists():
            hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest.setdefault("collection_runs", []).append({
        "id": run_id, "source_hashes": hashes,
        "limits": {"attempts_total": 850, "success_target": 700, "http_concurrency": 6,
                   "per_host_tasks": 2, "parse_concurrency": 1, "per_host_attempts": 350,
                   "pdf_attempts_total": 160, "max_raw_bytes_total": 1500000000,
                   "max_runtime_seconds": 1800},
        "seeds_path": str(seed_path.relative_to(ROOT) if seed_path.is_absolute() else seed_path),
    })

    def flush():
        temporary = MANIFEST.with_suffix(".tmp")
        temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(MANIFEST)

    def candidates(seed, urls, depth):
        for raw_url in urls:
            try:
                url = normalize_url(raw_url)
            except ValueError:
                continue
            if url in attempted or url in queued:
                continue
            scopes = seed.get("scopes", [seed["url"]])
            if not any(url_in_scope(url, p) for p in scopes):
                continue
            parts = urlsplit(url)
            path = parts.path.lower()
            if parts.query or any(x in path for x in ("/search", "/download", "/quicktabs/", "/wp-admin", "/feed", "/login")):
                continue
            suffix = Path(path).suffix
            if suffix and suffix not in {".pdf", ".html", ".htm", ".txt", ".php", ".py"}:
                continue
            if "instructor-insights" in url and seed["discipline"] != "education":
                continue
            if seed.get("link_contains") and not any(x in url for x in seed["link_contains"]):
                continue
            if depth > seed.get("max_depth", 3):
                continue
            queued.add(url)
            # Prefer actual text, lectures and PDFs over navigation and wrappers.
            score = 1 if suffix == ".pdf" else 2 if "transcript" in url or "/lecture-" in url else 3
            if "/resources/" in url:
                score = 4
            queue.append((score, depth, url, seed))

    registered = set()
    def register_seed(seed):
        if seed["url"] in registered:
            return
        registered.add(seed["url"])
        url = normalize_url(seed["url"])
        if url not in attempted:
            queued.add(url)
            queue.append((0, 0, url, seed))
        else:
            row = existing[url]
            if row.get("output_path"):
                page = json.loads((ROOT / row["output_path"]).read_text(encoding="utf-8"))
                candidates(seed, page.get("links", []), 1)
            elif row.get("raw_path") and row.get("content_type", "").startswith("text/html"):
                document = html.fromstring((ROOT / row["raw_path"]).read_bytes())
                candidates(seed, [urljoin(row.get("final_url", url), u)
                                  for u in document.xpath("//a/@href")], 1)

    for seed in seeds:
        register_seed(seed)

    fetcher = CaptureFetcher()
    service = CrawlerService(Settings(db_path=OUT / "archive.db"), fetcher=fetcher)
    active = {}
    active_hosts = Counter()
    idle_since = None

    async def collect(url, seed, depth):
        sample_id = "corpus-" + hashlib.sha256(url.encode()).hexdigest()[:14]
        row = {"id": sample_id, "original_url": url,
               "attempted_at": datetime.now(timezone.utc).isoformat(),
               "discipline": seed["discipline"], "content_kind": kind(url),
               "source_seed": seed["url"], "source_name": seed.get("name", ""),
               "learner_alignment": seed.get("learner_alignment", "robustness_test_only"),
               "discovery_depth": depth, "collector_run": run_id}
        page = None
        try:
            page = await service._scrape(url, "static", 0)
            path = OUT / f"{sample_id}.json"
            path.write_text(json.dumps(page, ensure_ascii=False, indent=2), encoding="utf-8")
            (OUT / f"{sample_id}.md").write_bytes(page["markdown"].encode("utf-8"))
            row.update(status="success", final_url=page["final_url"], fetched_at=page["fetched_at"],
                       title=page["title"], authors=page.get("authors", []), engine=page["engine"],
                       content_chars=len(page["markdown"]), link_count=len(page.get("links", [])),
                       warnings=page.get("warnings", []), output_path=path.relative_to(ROOT).as_posix())
        except Exception as exc:
            row.update(status="failed", error_type=type(exc).__name__, error=str(exc),
                       error_url=getattr(exc, "url", None), status_code=getattr(exc, "status_code", None))
        response = fetcher.responses.pop(asyncio.current_task(), None)
        if response is not None:
            row["content_kind"] = kind(response.url, response.content_type)
            suffix = ".pdf" if response.content.startswith(b"%PDF-") else ".txt" if response.content_type.startswith("text/plain") else ".html"
            raw = OUT / f"{sample_id}.raw{suffix}"
            raw.write_bytes(response.content)
            row.update(final_url=response.url, content_type=response.content_type,
                       fetched_bytes=len(response.content), status_code=response.status_code,
                       raw_sha256=hashlib.sha256(response.content).hexdigest(),
                       raw_path=raw.relative_to(ROOT).as_posix())
            if page is None and response.content_type.startswith("text/html"):
                # Discovery must not silently disappear when main-text extraction
                # fails. The failed row stays failed; only observed hrefs feed
                # the same explicit scopes and bounded candidate limits.
                document = html.fromstring(response.content)
                page = {"links": [urljoin(response.url, u) for u in document.xpath("//a/@href")]}
        return row, page, seed, depth

    flush()
    print(json.dumps({"run_id": run_id, "starting_rows": len(rows), "seeds": len(seeds), "queued": len(queue)}), flush=True)
    try:
        while queue or active:
            # The coordinating agent can append reviewed official seeds while
            # this single service keeps its robots cache and domain intervals.
            for seed in json.loads(seed_path.read_text(encoding="utf-8")):
                register_seed(seed)
            success_total = len(success_urls)
            stopping = (len(attempted) >= 850 or success_total >= 700 or byte_total >= 1500000000
                        or time.monotonic() - start >= 1800)
            while not stopping and len(active) < 6 and queue:
                queue.sort(key=lambda item: (counts[item[3]["discipline"]], per_seed[item[3]["url"]], item[0], item[1]))
                selected = None
                for index, (_, depth, url, seed) in enumerate(queue):
                    host = urlsplit(url).hostname
                    if active_hosts[host] >= 2:
                        continue
                    if hosts[host] >= 350 or per_seed[seed["url"]] >= seed.get("max_documents", 35):
                        continue
                    if counts[seed["discipline"]] >= 110:
                        continue
                    if kind(url) == "pdf" and pdf_attempts >= 160:
                        continue
                    selected = index
                    break
                if selected is None:
                    break
                _, depth, url, seed = queue.pop(selected)
                attempted.add(url)
                hosts[host] += 1
                active_hosts[host] += 1
                per_seed[seed["url"]] += 1
                pdf_attempts += kind(url) == "pdf"
                task = asyncio.create_task(collect(url, seed, depth))
                active[task] = host
                stopping = len(attempted) >= 850
            if not active:
                if stopping:
                    break
                # Give the coordinating source planner time to hot-load its
                # next explicit seeds without throwing away the shared policy
                # cache. This is an async idle wait, not a network retry.
                if idle_since is None:
                    idle_since = time.monotonic()
                    print(json.dumps({"waiting_for_seeds": True, "success": success_total}), flush=True)
                if time.monotonic() - idle_since > 120:
                    break
                await asyncio.sleep(1)
                continue
            idle_since = None
            done, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                host = active.pop(task)
                active_hosts[host] -= 1
                row, page, seed, depth = task.result()
                rows.append(row)
                byte_total += row.get("fetched_bytes", 0)
                if row["status"] == "success":
                    counts[row["discipline"]] += 1
                    success_urls.add(row["final_url"])
                if page:
                    candidates(seed, page.get("links", []), depth + 1)
                flush()
                if len(rows) % 20 == 0:
                    print(json.dumps({"attempts": len(rows), "success": sum(counts.values()),
                                      "disciplines": dict(counts), "pdf_attempts": pdf_attempts,
                                      "raw_mb": round(byte_total / 1000000, 1), "queue": len(queue),
                                      "elapsed_seconds": round(time.monotonic() - start)}), flush=True)
        print(json.dumps({"finished": True, "attempts": len(rows), "success": sum(counts.values()),
                          "disciplines": dict(counts), "queue": len(queue), "hosts": dict(hosts)}), flush=True)
    finally:
        flush()
        await service.aclose()
        (OUT / f"remaining-{run_id}.json").write_text(json.dumps([
            {"url": url, "depth": depth, "seed": seed} for _, depth, url, seed in queue
        ], ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
