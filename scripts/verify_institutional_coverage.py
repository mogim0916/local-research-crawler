"""Explicit bounded native validation; never reads .env or the operating archive.

This is a fixed representative validation sample informed by reconnaissance,
not a blind or preregistered experiment. Run only with an explicit new output
directory below this checkout's tmp/. Logical SafeFetcher calls exclude its
internal robots/redirect HTTP hops; they are not an HTTP request counter.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from local_crawler.config import Settings  # noqa: E402
from local_crawler.document_types import document_suffix  # noqa: E402
from local_crawler.network import (  # noqa: E402
    CrawlerNetworkError, FetchResult, SafeFetcher, normalize_url, url_in_scope,
)
from local_crawler.service import CrawlerService  # noqa: E402

PUBLIC_HEADERS = {"content-type", "content-length", "etag", "last-modified",
                  "content-disposition", "content-language", "link"}
HARD_LIMITS = {"logical_fetch_calls": 220, "calls_per_host": 25,
               "download_charge_bytes": 60 * 1024 * 1024,
               "individual_bytes": 10 * 1024 * 1024}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def write_json(path: Path, value) -> None:
    """Exclusive durable evidence publication; never replace a prior result."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
    with path.open("xb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def error_code(exc: Exception) -> str:
    message = str(exc).lower()
    status = getattr(exc, "status_code", None)
    if status in {403, 429}:
        return f"http_{status}"
    for token, code in (("robots", "robots_blocked"), ("challenge", "challenge"),
                        ("scope", "out_of_scope"), ("large", "too_large"),
                        ("budget", "budget_exhausted"), ("host_stopped", "host_stopped"),
                        ("already_failed", "already_failed"), ("timeout", "timeout"),
                        ("time limit", "timeout")):
        if token in message:
            return code
    return f"http_{status}" if status else type(exc).__name__


class RecordingFetcher:
    """No retries, public headers only, positive cache with scope/size rechecks."""

    def __init__(self, inner, output: Path, limits: dict):
        self.inner, self.output = inner, output
        self.limits = {key: min(HARD_LIMITS[key], limits[key]) for key in HARD_LIMITS}
        self.positive, self.failed, self.stopped = {}, set(), {}
        self.host_calls, self.logical_calls = Counter(), 0
        self.invocations, self.cache_hits = 0, 0
        self.received_bytes, self.charge_bytes = 0, 0
        self.events, self.context = [], "initialization"

    def snapshot(self):
        return {"wrapper_invocations": self.invocations, "logical_fetch_calls": self.logical_calls,
                "positive_cache_hits": self.cache_hits, "received_bytes": self.received_bytes,
                "download_charge_bytes": self.charge_bytes,
                "requested_host_calls": dict(self.host_calls), "stopped_hosts": dict(self.stopped)}

    def _record(self, row):
        self.events.append(row)
        data = (json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        with (self.output / "requests.jsonl").open("ab") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())

    async def fetch(self, url, *, respect_robots=True, scope_prefix=None, max_bytes=None):
        self.invocations += 1
        row = {"invocation": self.invocations, "context": self.context, "requested_url": url,
               "scope_prefix": scope_prefix, "at": now(), "network_call": False,
               "cache_hit": False, "raw": None, "sha256": None, "public_headers": {},
               "status_code": None, "final_url": None, "error_code": None}
        host = urlsplit(url).hostname or ""
        try:
            url = normalize_url(url)
            if respect_robots is not True:
                raise CrawlerNetworkError("robots bypass is not permitted", url=url)
            if not scope_prefix or not url_in_scope(url, scope_prefix):
                raise CrawlerNetworkError("URL outside explicit scope", url=url)
            if max_bytes is not None and (type(max_bytes) is not int or max_bytes < 1):
                raise CrawlerNetworkError("Invalid byte budget", url=url)
            cap = min(self.limits["individual_bytes"], max_bytes or self.limits["individual_bytes"])
            if host in self.stopped:
                raise CrawlerNetworkError("host_stopped: " + self.stopped[host], url=url)
            cached = self.positive.get(url)
            if cached is not None:
                if not url_in_scope(cached.url, scope_prefix):
                    raise CrawlerNetworkError("Cached redirect outside scope", url=cached.url)
                if len(cached.content) > cap:
                    raise CrawlerNetworkError("Cached response too large", url=url)
                self.cache_hits += 1
                row.update(cache_hit=True, final_url=cached.url, status_code=cached.status_code,
                           sha256=sha(cached.content), raw="raw/" + sha(url.encode()) + ".bin",
                           public_headers=cached.headers)
                return FetchResult(cached.url, cached.content, cached.content_type,
                                   cached.status_code, cached.headers, 0, 0)
            if url in self.failed:
                raise CrawlerNetworkError("already_failed; retries disabled", url=url)
            remaining = self.limits["download_charge_bytes"] - self.charge_bytes
            if (self.logical_calls >= self.limits["logical_fetch_calls"]
                    or self.host_calls[host] >= self.limits["calls_per_host"] or remaining <= 0):
                raise CrawlerNetworkError("Validation fetch budget exhausted", url=url)
            cap = min(cap, remaining)
            self.logical_calls += 1
            self.host_calls[host] += 1
            row.update(network_call=True, logical_fetch_call=self.logical_calls, max_bytes=cap)
            try:
                result = await self.inner.fetch(url, respect_robots=True,
                                                scope_prefix=scope_prefix, max_bytes=cap)
            except Exception as exc:
                received = max(0, getattr(exc, "downloaded_bytes", None) or 0)
                charge = max(received, getattr(exc, "download_charge_bytes", None) or 0)
                self.received_bytes += received
                self.charge_bytes += charge
                row.update(downloaded_bytes=received, download_charge_bytes=charge)
                self.failed.add(url)
                raise
            received = max(len(result.content), result.downloaded_bytes or 0)
            charge = max(received, result.download_charge_bytes or 0)
            self.received_bytes += received
            self.charge_bytes += charge
            headers = {str(key).lower(): str(value) for key, value in result.headers.items()
                       if str(key).lower() in PUBLIC_HEADERS}
            row.update(final_url=result.url, status_code=result.status_code, public_headers=headers,
                       content_type=result.content_type, downloaded_bytes=received,
                       download_charge_bytes=charge, size=len(result.content), sha256=sha(result.content))
            # SafeFetcher enforces streaming limits and scope before returning;
            # injected transports still must pass the wrapper's reuse contract.
            if len(result.content) > cap or charge > cap:
                raise CrawlerNetworkError("Response too large for validation budget", url=url)
            raw = "raw/" + sha(url.encode()) + ".bin"
            raw_path = self.output / raw
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            with raw_path.open("xb") as handle:
                handle.write(result.content)
                handle.flush()
                os.fsync(handle.fileno())
            row["raw"] = raw
            if not url_in_scope(result.url, scope_prefix):
                raise CrawlerNetworkError("Redirect outside scope", url=result.url)
            sample = result.content[:256 * 1024].lower()
            challenge = ("html" in result.content_type.lower() and any(marker in sample for marker in
                         (b"cf-chl-", b"just a moment...", b"verify you are human",
                          b"captcha-container", b"incapsula incident id", b"challenge-platform")))
            if challenge:
                raise CrawlerNetworkError("challenge page; stop host", url=result.url)
            if not 200 <= result.status_code < 300:
                raise CrawlerNetworkError("HTTP failure", url=result.url, status_code=result.status_code)
            clean = FetchResult(result.url, result.content, result.content_type, result.status_code,
                                headers, received, charge)
            self.positive[url] = clean
            return clean
        except Exception as exc:
            code = error_code(exc)
            row.update(error_code=code, error_type=type(exc).__name__,
                       status_code=getattr(exc, "status_code", None) or row["status_code"],
                       final_url=getattr(exc, "url", "") or row["final_url"])
            if row["network_call"]:
                self.failed.add(url)
            if code in {"http_403", "http_429", "robots_blocked", "challenge"}:
                self.stopped[host] = code
                target_host = urlsplit(row["final_url"] or "").hostname
                if target_host:
                    self.stopped[target_host] = code
            raise
        finally:
            self._record(row)

    async def aclose(self):
        await self.inner.aclose()


def source_hashes():
    paths = [Path(__file__)] + sorted(path for path in (ROOT / "src/local_crawler").rglob("*")
              if path.is_file() and path.suffix in {".py", ".json", ".html", ".js", ".css"})
    return {str(path.relative_to(ROOT)): sha(path.read_bytes()) for path in paths}


def inspect_sources(service, result, output):
    records = []
    for row in result.get("pages", []):
        if row.get("status") not in {"read", "cached"}:
            continue
        page = service.archive.get(row["url"], 10**12)
        if not page:
            records.append({"url": row["url"], "archive_present": False})
            continue
        text = page.get("markdown", "")
        text_sha = sha(text.encode())
        metadata = page.get("devdocs", {})
        original = page.get("original")
        original_bytes = service.originals.read(original) if original else None
        record = {"url": row["url"], "archive_present": True, "chars": len(text),
                  "content_extracted": bool(text.strip()), "content_sha256": text_sha,
                  "raw_sha256": metadata.get("raw_sha256"),
                  "content_hash_matches": text_sha == metadata.get("content_sha256"),
                  "original": original,
                  "original_bytes_verified": (original_bytes is not None and
                                              sha(original_bytes) == original["sha256"]) if original else None,
                  "representation": metadata.get("representation"),
                  "format": document_suffix(row["url"], "", original_bytes) if original_bytes else None}
        capture = output / "extracted" / (sha(row["url"].encode()) + "-" + text_sha + ".json")
        if not capture.exists():
            write_json(capture, page)
        record["capture"] = str(capture.relative_to(output))
        records.append(record)
    exact = []
    for section in result.get("sections", []):
        page = service.archive.get(section["url"], 10**12)
        text = page.get("markdown", "") if page else ""
        exact.append(bool(page) and text[slice(*section["char_range"])] == section["text"]
                     and sha(text.encode()) == section["content_sha256"])
    return {"sources": records, "content_extracted": any(row.get("content_extracted") for row in records),
            "relevant_sections": len(result.get("sections", [])),
            "section_offsets_and_hashes_match": all(exact) if exact else None,
            "native_status": result.get("status"),
            "outcome": "metadata_only" if result.get("status") == "metadata_only" else
                       "content_extracted" if any(row.get("content_extracted") for row in records) else
                       "blocked" if result.get("status") == "blocked" else "no_content_extracted"}


async def run(spec_path: Path, output: Path):
    spec_bytes = spec_path.read_bytes()
    spec = json.loads(spec_bytes)
    limits = spec["limits"]
    if any(type(limits.get(key)) is not int or limits[key] < 1 or limits[key] > bound
           for key, bound in HARD_LIMITS.items()):
        raise ValueError("Specification limits exceed hard validation limits")
    output = output.resolve()
    if not output.is_relative_to((ROOT / "tmp").resolve()):
        raise ValueError("Output must be a new directory below this checkout's tmp/")
    if output.exists():
        raise ValueError("Output already exists; evidence must never be overwritten")
    registry = json.loads((ROOT / "src/local_crawler/devdocs_sites.json").read_text(encoding="utf-8"))["sites"]
    registry_ids = {row["id"] for row in registry}
    new_ids = {row["id"] for row in registry if row.get("kind")}
    if {row["site"] for row in spec["profiles"]} != new_ids:
        raise ValueError("Frozen profile sample does not match current new institutional registry IDs")
    if len(registry_ids) != 23 or len(new_ids) != 21:
        raise ValueError("Expected 23 registry profiles, including 21 new institutional profiles")
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "spec.json", spec)
    before = source_hashes()
    write_json(output / "start.json", {"started_at": now(), "spec_sha256": sha(spec_bytes),
                                      "source_sha256": before, "registry_count": len(registry),
                                      "new_profile_count": len(new_ids),
                                      "operating_archive_accessed": False,
                                      "network_count_unit": "logical SafeFetcher.fetch calls; internal robots/redirect HTTP hops excluded"})
    fetcher = RecordingFetcher(SafeFetcher(max_bytes=limits["individual_bytes"], concurrency=1,
                                           interval=1.0, timeout=20.0), output, limits)
    isolated = output / "isolated-archive"
    isolated.mkdir()
    settings = Settings(db_path=isolated / "validation.db", document_root=isolated / "synthetic-inbox",
                        max_download_bytes=limits["individual_bytes"], browser=False, app_mcp="off")
    service = CrawlerService(settings, fetcher=fetcher, allow_local_files=False)
    summaries = []
    try:
        for case in spec["known_urls"] + spec["profiles"]:
            name = case["id"]
            if not re.fullmatch(r"[a-z0-9-]+", name):
                raise ValueError("Invalid case ID")
            fetcher.context = name
            start = fetcher.snapshot()
            kwargs = {"site": case["site"]} if case.get("site") else {"root_url": case["root_url"]}
            result_path = output / "results" / name
            result_path.mkdir(parents=True, exist_ok=False)
            summary = {"id": name, "query": case["query"], "kind": case["kind"],
                       "before": start, "semantic_source_comparison": "not_assessed"}
            try:
                if case["kind"] == "profile":
                    mapped = await service.map_docs(**kwargs, filter=case["query"], limit=500, ttl_hours=24)
                    write_json(result_path / "map.json", mapped)
                    summary.update(mapped_entries=len(mapped.get("entries", [])), map_status=mapped.get("status"),
                                   map_truncated=mapped.get("truncated", False))
                query_kwargs = {**kwargs, "max_pages": 2, "max_sections": 2,
                                "max_chars_per_section": 4000, "ttl_hours": 24}
                if case["kind"] == "known_url":
                    query_kwargs["urls"] = [case["url"]]
                result = await service.query_docs(case["query"], **query_kwargs)
                write_json(result_path / "query.json", result)
                summary.update(inspect_sources(service, result, output))
            except Exception as exc:
                summary.update(outcome="case_error", error_code=error_code(exc), error_type=type(exc).__name__)
            summary["after"] = fetcher.snapshot()
            summary["logical_fetch_calls"] = fetcher.logical_calls - start["logical_fetch_calls"]
            summary["positive_cache_hits"] = fetcher.cache_hits - start["positive_cache_hits"]
            if case.get("metadata_only"):
                summary["zero_fetch_verified"] = fetcher.invocations == start["wrapper_invocations"]
            write_json(result_path / "summary.json", summary)
            summaries.append(summary)
            print(json.dumps({"case": name, "outcome": summary["outcome"],
                              "logical_fetch_calls": summary["logical_fetch_calls"]}), flush=True)
    finally:
        await service.aclose()
        after = source_hashes()
        write_json(output / "receipt.json", {"finished_at": now(), "spec_sha256": sha(spec_bytes),
            "source_sha256_before": before, "source_sha256_after": after,
            "source_unchanged_during_run": before == after, "limits": limits, "fetches": fetcher.snapshot(),
            "results": summaries, "scientific_validity_assessed": False,
            "semantic_source_comparison": "not_assessed; requires separate raw-source comparison",
            "experiment_design": spec["design"],
            "tools": "development source has22tools; operating installed server21tools is a separate state",
            "network_count_unit": "logical SafeFetcher.fetch calls; internal robots/redirect HTTP hops excluded",
            "raw_error_response_limit": "SafeFetcher exceptions do not expose raw response bodies or public headers; null means unavailable, not empty",
            "operating_archive_accessed": False})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(run(args.spec, args.output))


if __name__ == "__main__":
    main()
