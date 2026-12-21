"""Offline / opt-in-Decisions multi-genre intent scale evaluation harness.

Runs strictly offline by default using NetworkGuard against local synthetic
fixtures and isolated temporary SQLite archives. When ``--decisions-api`` is
passed, allows ONLY ``api.openai.com`` (plus configured proxy host if set)
through NetworkGuard while blocking all web hosts. The estimated cost ceiling
stops new cases when a request reaches it or has unknown usage. In-flight
cases can overshoot. Check execution.complete before interpreting counts.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
from contextlib import ExitStack, closing, nullcontext
import contextvars
import copy
from datetime import datetime, timezone
from functools import wraps
import hashlib
from html import escape as html_escape
import json
import math
import os
from pathlib import Path
import platform
import socket
import sqlite3
import sys
import tempfile
from unittest.mock import patch
from urllib.parse import parse_qsl, unquote, urlsplit

if __package__:
    from . import _intent_scale_archive as archives
    from . import _intent_scale_audit as audit
else:  # Also support importlib loading this script by absolute path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import _intent_scale_archive as archives
        import _intent_scale_audit as audit
    finally:
        sys.path.pop(0)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SPEC = ROOT / "docs/benchmarks/universal-intent-scale-v1/spec.json"
CAPTURES: contextvars.ContextVar[list[dict] | None] = contextvars.ContextVar(
    "scale_eval_captures",
    default=None,
)
MOCK_PROVIDERS: contextvars.ContextVar[dict[str, list[dict]] | None] = contextvars.ContextVar(
    "scale_eval_mock_providers",
    default=None,
)
SECONDARY_ENGINES = frozenset(("met", "loc", "internetarchive"))
ERROR_FIELDS = ("offset_sha_errors", "section_excerpt_overlap_errors",
                "archive_truthfulness_errors", "hard_constraint_leak_errors")
PROXY_ENV_KEYS = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")
SECTION_PRESENCE = (
    ("relevant_doc_condition_section_presence", "relevant_in_sections", "section_recall", "relevant_total"),
    ("irrelevant_doc_condition_section_presence", "irrelevant_in_sections", "off_sense_intrusion_rate", "irrelevant_total"),
)


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".new")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def url_key(url: str) -> tuple:
    """Original routing key retained only to reject ambiguous historical fixtures."""
    parts = urlsplit(url)
    return (
        parts.scheme.lower(),
        parts.netloc.lower(),
        unquote(parts.path),
        tuple(sorted(parse_qsl(parts.query, keep_blank_values=True))),
    )


def validate_fixture_urls(candidates: list[dict], *, case_id: str = "<fixtures>") -> None:
    from local_crawler.network import CrawlerNetworkError, normalize_url

    normalized: dict[str, int] = {}
    historical: dict[tuple, int] = {}
    for index, candidate in enumerate(candidates, start=1):
        url = candidate.get("url")
        if not isinstance(url, str):
            raise ValueError(f"{case_id}: invalid fixture URL at candidate {index}")
        try:
            key = normalize_url(url)
        except CrawlerNetworkError:
            # Avoid reproducing a malformed URL that may contain credentials.
            raise ValueError(f"{case_id}: invalid fixture URL at candidate {index}") from None
        legacy_key = url_key(url)
        for routes, route_key, name in (
            (normalized, key, "normalized URL"), (historical, legacy_key, "legacy url_key routing"),
        ):
            previous = routes.setdefault(route_key, index)
            if previous != index:
                raise ValueError(f"{case_id}: {name} collision between candidates {previous} and {index}")


def source_identity(pkg_dir: Path) -> dict:
    rows = []
    for path in sorted(pkg_dir.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix not in {".pyc", ".pyo"}:
            rows.append({"path": path.relative_to(pkg_dir).as_posix(), "sha256": sha256_bytes(path.read_bytes())})
    return {
        "package_dir": str(pkg_dir),
        "files": rows,
        "bundle_sha256": sha256_bytes(json.dumps(rows, sort_keys=True).encode("utf-8")),
    }


def _configured_proxy_hosts() -> set[str]:
    hosts: set[str] = set()
    for key in PROXY_ENV_KEYS:
        raw = os.environ.get(key, "").strip()
        if not raw:
            continue
        parsed = urlsplit(raw if "://" in raw else f"http://{raw}")
        if parsed.hostname:
            hosts.add(parsed.hostname.lower())
    return hosts


class NetworkGuard:
    def __init__(self, *, allowed_hosts: set[str] | None = None) -> None:
        self.attempts: list[dict] = []
        self._patches = ExitStack()
        self._allowed_hosts = {h.lower() for h in (allowed_hosts or set()) if h}
        self._allowed_ips: set[str] = set()
        if self._allowed_hosts & {"127.0.0.1", "localhost"}:
            self._allowed_ips.update({"127.0.0.1", "::1"})

    def _is_allowed_host(self, host: object) -> bool:
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if not isinstance(host, str) or not host:
            return False
        norm = host.lower().strip("[]")
        return norm in self._allowed_hosts or norm in self._allowed_ips

    def __enter__(self) -> NetworkGuard:
        orig_getaddrinfo = socket.getaddrinfo
        orig_create_connection = socket.create_connection
        orig_connect = socket.socket.connect
        orig_connect_ex = socket.socket.connect_ex

        def record_denied(op: str, arg: object) -> None:
            self.attempts.append(
                {
                    "operation": op,
                    "argument_type": type(arg).__name__ if arg is not None else None,
                }
            )
            raise RuntimeError("Offline evaluation prohibits arbitrary network access")

        def guarded_getaddrinfo(host, port, *args, **kwargs):
            if self._is_allowed_host(host):
                res = orig_getaddrinfo(host, port, *args, **kwargs)
                for row in res:
                    sockaddr = row[4]
                    if isinstance(sockaddr, tuple) and sockaddr:
                        self._allowed_ips.add(str(sockaddr[0]).lower())
                return res
            record_denied("getaddrinfo", host)

        def guarded_create_connection(address, *args, **kwargs):
            host = address[0] if isinstance(address, tuple) and address else None
            if self._is_allowed_host(host):
                return orig_create_connection(address, *args, **kwargs)
            record_denied("create_connection", address)

        def guarded_connect(sock, address):
            host = address[0] if isinstance(address, tuple) and address else None
            if self._is_allowed_host(host):
                return orig_connect(sock, address)
            record_denied("socket.connect", address)

        def guarded_connect_ex(sock, address):
            host = address[0] if isinstance(address, tuple) and address else None
            if self._is_allowed_host(host):
                return orig_connect_ex(sock, address)
            record_denied("socket.connect_ex", address)

        with ExitStack() as stack:
            for owner, name, replacement in (
                (socket, "create_connection", guarded_create_connection),
                (socket, "getaddrinfo", guarded_getaddrinfo),
                (socket.socket, "connect", guarded_connect),
                (socket.socket, "connect_ex", guarded_connect_ex),
            ):
                stack.enter_context(patch.object(owner, name, replacement))
            self._patches = stack.pop_all()
        return self

    def __exit__(self, *_args) -> None:
        self._patches.close()


def build_html_fixture(candidate: dict) -> str:
    title = html_escape(str(candidate.get("title") or ""))
    meta = candidate.get("structured_metadata") or {}
    head_parts = ['<meta charset="utf-8">', f"<title>{title}</title>"]
    if any(key in meta for key in ("@type", "type", "types")):
        ld_payload = {"@context": "https://schema.org", **meta}
        ld_payload.setdefault("name", str(candidate.get("title") or ""))
        head_parts.append(
            '<script type="application/ld+json">'
            + json.dumps(ld_payload, ensure_ascii=False)
            + "</script>"
        )
    if "og:type" in meta:
        og_value = meta["og:type"]
        values = og_value if isinstance(og_value, list) else [og_value]
        for item in values:
            head_parts.append(f'<meta property="og:type" content="{html_escape(str(item), quote=True)}">')
    body_blocks = []
    for block in str(candidate.get("markdown") or "").split("\n\n"):
        stripped = block.strip()
        if not stripped:
            continue
        if stripped.startswith("# "):
            body_blocks.append(f"<h1>{html_escape(stripped[2:].strip())}</h1>")
        elif stripped.startswith("## "):
            body_blocks.append(f"<h2>{html_escape(stripped[3:].strip())}</h2>")
        else:
            body_blocks.append(f"<p>{html_escape(stripped)}</p>")
    return (
        "<!DOCTYPE html>\n<html><head>"
        + "".join(head_parts)
        + "</head><body><article>"
        + "".join(body_blocks)
        + "</article></body></html>\n"
    )


class FixtureFetcher:
    def __init__(self, candidates: list[dict], *, case_id: str = "<fixtures>") -> None:
        from local_crawler.network import FetchResult, normalize_url

        self._fetch_result_cls = FetchResult
        self._identity = normalize_url
        self.routes: dict[str, tuple[bytes, str, str]] = {}
        self.raw_hashes: dict[str, str] = {}
        self.calls: list[str] = []
        validate_fixture_urls(candidates, case_id=case_id)
        for item in candidates:
            url = item["url"]
            if "json_record" in item:
                raw = json.dumps(item["json_record"], ensure_ascii=False).encode("utf-8")
                mime = "application/json"
            elif "structured_metadata" in item:
                raw = build_html_fixture(item).encode("utf-8")
                mime = "text/html; charset=utf-8"
            else:
                raw = str(item.get("markdown") or "").encode("utf-8")
                mime = "text/markdown; charset=utf-8"
            # The product requests IDNA hosts. Route on the same key used for scoring.
            key = normalize_url(url)
            self.routes[key] = (raw, mime, key)
            self.raw_hashes[key] = sha256_bytes(raw)

    async def fetch(self, url: str, **_options):
        self.calls.append(url)
        found = self.routes.get(self._identity(url))
        if found is None:
            raise RuntimeError(f"Missing offline fixture for URL: {url}")
        raw, mime, final_url = found
        return self._fetch_result_cls(final_url, raw, mime, 200, {}, len(raw), len(raw))

    def cached_sitemaps(self, _url: str) -> list[str]:
        return []

    async def aclose(self) -> None:
        pass


def hard_constraint_for(candidate: dict, condition: str) -> bool:
    key = f"hard_constraint_{condition}"
    if key in candidate:
        return bool(candidate[key])
    return bool(candidate.get("hard_constraint", False))


def empty_bucket() -> dict:
    return {
        "queries_evaluated": 0,
        "docs_total": 0,
        "relevant_total": 0,
        "relevant_in_sections": 0,
        "relevant_in_unverified_only": 0,
        "relevant_read": 0,
        "irrelevant_total": 0,
        "irrelevant_in_sections": 0,
        "irrelevant_in_unverified": 0,
        "irrelevant_auto_archived": 0,
        "ambiguous_total": 0,
        "ambiguous_in_sections": 0,
        "ambiguous_auto_archived": 0,
        "multi_provider_queries": 0,
        "multi_provider_secondary_read": 0,
        "offset_sha_errors": 0,
        "section_excerpt_overlap_errors": 0,
        "archive_truthfulness_errors": 0,
        "hard_constraint_leak_errors": 0,
    }


def finalize_bucket(bucket: dict) -> dict:
    out = dict(bucket)
    for name, count_key, rate_key, total_key in SECTION_PRESENCE:
        out[name] = out[count_key]
        total = out[total_key]
        out[rate_key] = out[f"{name}_rate"] = round(out[count_key] / total, 4) if total else 0.0
    mp_total = out["multi_provider_queries"]
    out["multi_provider_secondary_read_rate"] = (
        round(out["multi_provider_secondary_read"] / mp_total, 4) if mp_total else None
    )
    return out


def accumulate(bucket: dict, case_metrics: dict) -> None:
    for key in bucket:
        bucket[key] += case_metrics[key]


async def evaluate_case(
    query_spec: dict,
    condition: str,
    call_args: dict,
    *,
    decisions_api: bool = False,
    decisions_model: str = "gpt-6-luna",
    openai_api_key: str = "",
    decisions_base_url: str = "https://api.openai.com/v1",
    decision_transport=None,
    observer: audit.DecisionObserver | None = None,
    keep_case_dirs: Path | None = None,
    emit_sections: bool = False,
) -> dict:
    from local_crawler.config import Settings
    from local_crawler.service import CrawlerService

    candidates = query_spec["candidates"]
    fetcher = FixtureFetcher(candidates, case_id=query_spec["id"])
    captures: list[dict] = []
    if keep_case_dirs is None:
        case_dir = tempfile.TemporaryDirectory(prefix="lrc-scale-")
    else:
        keep_case_dirs.mkdir(parents=True, exist_ok=True)
        case_dir = nullcontext(tempfile.mkdtemp(prefix="lrc-scale-", dir=keep_case_dirs))
    with case_dir as tmp_dir:
        folder = Path(tmp_dir)
        settings_kwargs: dict = {
            "db_path": folder / "isolated.db",
            "document_root": folder / "inbox",
            "app_mcp": "off",
            "browser": False,
        }
        settings_fields = getattr(Settings, "__dataclass_fields__", {})
        if "decisions_api" in settings_fields:
            settings_kwargs["decisions_api"] = "off"
        if "openai_api_key" in settings_fields:
            settings_kwargs["openai_api_key"] = ""
        if decisions_api:
            settings_kwargs.update(
                decisions_api="on",
                decisions_model=decisions_model,
                openai_api_key=openai_api_key,
                decisions_base_url=decisions_base_url,
            )
        service_kwargs: dict = {
            "fetcher": fetcher,
            "allow_local_files": False,
        }
        if decision_transport is not None:
            service_kwargs["decision_transport"] = decision_transport
        service = CrawlerService(Settings(**settings_kwargs), **service_kwargs)

        web_rows = [
            {"url": item["url"], "title": item["title"], "snippet": item.get("snippet", "")}
            for item in candidates
            if item.get("source_engine", "web") == "web"
        ]
        met_rows = [
            {
                "url": item["url"],
                "title": item["title"],
                "object_id": item["json_record"]["objectID"],
                "source_engine": "met",
            }
            for item in candidates
            if item.get("source_engine") == "met"
        ]
        loc_rows = [
            {
                "landing_url": item["url"],
                "url": item["url"],
                "title": item["title"],
                "snippet": item.get("snippet", ""),
                "source_engine": "loc",
            }
            for item in candidates
            if item.get("source_engine") == "loc"
        ]
        ia_rows = [
            {
                "landing_url": item["url"],
                "url": item["url"],
                "title": item["title"],
                "snippet": item.get("snippet", ""),
                "source_engine": "internetarchive",
            }
            for item in candidates
            if item.get("source_engine") == "internetarchive"
        ]

        async def web_search(query: str, **_kwargs) -> dict:
            return {"status": "ok", "effective_query": query, "results": copy.deepcopy(web_rows)}

        service.discovery.search = web_search
        prov_token = MOCK_PROVIDERS.set({"met": met_rows, "loc": loc_rows, "internetarchive": ia_rows})
        token = CAPTURES.set(captures)

        try:
            kwargs = {
                "max_pages": call_args.get("max_pages", 4),
                "sources": call_args.get("sources", ["web"]),
                "save_to_archive": True,
            }
            kwargs.update({opt: call_args[opt] for opt in audit.OPTIONS if opt in call_args})
            if observer is not None:
                observer.attach(service.decision_reranker, service=service)
            result = await service.research_web(query_spec["query"], **kwargs)

            def score_open_archive():
                with closing(sqlite3.connect(service.settings.db_path)) as conn:
                    archive_versions = archives.versions(conn)
                return score_response(
                    query_spec, condition, call_args, result, captures, fetcher, archive_versions,
                    case_dir=folder if keep_case_dirs is not None else None, emit_sections=emit_sections,
                    service=service, revisions=observer.revisions if observer else None,
                )

            # Synchronous hint reads must not run down a different model
            # request's deadline. Keep the disposable database alive until done.
            worker = asyncio.create_task(asyncio.to_thread(score_open_archive))
            try:
                return await asyncio.shield(worker)
            except asyncio.CancelledError:
                await asyncio.gather(worker, return_exceptions=True)
                raise
        finally:
            MOCK_PROVIDERS.reset(prov_token)
            CAPTURES.reset(token)
            await service.aclose()
            if keep_case_dirs is not None:
                write_json_atomic(folder / "captures.json", {
                    "id": query_spec["id"], "condition": condition, "pages": captures,
                })


def score_response(query_spec, condition, call_args, result, captures, fetcher, archive_versions,
                   *, case_dir=None, emit_sections=False, service=None, revisions=None):
    from local_crawler.network import normalize_url

    candidates = query_spec["candidates"]
    archived_urls = set(archive_versions)
    sections = result.get("sections", [])
    excerpts = result.get("unverified_excerpts", [])
    pages = result.get("pages", [])
    docs, errors = audit.inspect_documents(
        candidates, condition, call_args, captures, sections, excerpts, pages, archived_urls,
        raw_hashes=fetcher.raw_hashes, archive_versions=archive_versions,
    )
    checks = archives.check_links(service, result, captures) if service is not None else {}
    archive = archives.inspect(service, result, captures, docs, checks)
    for doc in docs:
        if doc["normalized_url"] in (revisions or {}):
            doc["revision"] = revisions[doc["normalized_url"]]
    errors["archive_truthfulness_errors"] += archive["additional_false_claims"] + archive["cursor_errors"]
    problems, evidence = audit.check_response(query_spec["query"], call_args, result, docs, fetcher.calls)
    if archive["cursor_errors"]:
        problems.append("archive_cursor")

    # Freeze the receipts before scoring. A scoring bug must not be able to
    # validate its own answer by calling the same counting function twice.
    invalid_reads = {d["normalized_url"] for d in docs if "missing_duplicate_or_invalid_read" in d["problems"]}
    observed_urls = {
        "section_urls": sorted({row["url"] for row in sections}),
        "unverified_excerpt_urls": sorted({row["url"] for row in excerpts}),
        "read_urls": sorted({row["url"] for row in pages if row.get("status") in {"read", "record_read"}
                             and normalize_url(row["url"]) not in invalid_reads}),
        "archived_urls": sorted(archived_urls),
    }
    observed_errors = {k: errors[k] for k in ERROR_FIELDS}
    legacy_exact = finalize_bucket(_score_documents(candidates, call_args, docs, errors, "legacy_exact"))
    normalized = finalize_bucket(_score_documents(candidates, call_args, docs, errors, "normalized"))
    out_case = {
        "id": query_spec["id"],
        "genre": query_spec["genre"],
        "stratum": query_spec["stratum"],
        "condition": condition,
        "query": query_spec["query"],
        "call_args": call_args,
        "input_sha256": audit.fingerprint([query_spec, condition, call_args]),
        "documents": docs,
        "observed_errors": observed_errors,
        "evidence": evidence,
        "archive_integrity": dict(archive),
        "problems": problems,
        "failed_urls": result.get("failed_urls", []),
        "limits_reached": result["limits"]["limits_reached"],
        "no_relevant_labels": normalized["relevant_total"] == 0,
        "expected_stages": [],
        "status": result.get("status"),
        "metrics": normalized,
        "legacy_exact": legacy_exact,
        "normalized": normalized,
        **observed_urls,
    }
    differences = []
    for field, urls in observed_urls.items():
        norm_urls = {normalize_url(url): url for url in urls}
        for candidate in candidates:
            expected = candidate["url"]
            key = normalize_url(expected)
            if expected not in urls and key in norm_urls:
                differences.append({
                    "id": query_spec["id"],
                    "condition": condition,
                    "field": field,
                    "expected_url": expected,
                    "observed_url": norm_urls[key],
                    "normalized_url": key,
                })
    if differences:
        out_case["url_identity_differences"] = differences
    if query_spec.get("v1_id"):
        out_case["v1_id"] = query_spec["v1_id"]
    if "handoff_counts" in problems:
        counts = result["intent_diagnostics"]["caller_handoff"]["evidence_counts"]
        out_case["reported_evidence_counts"] = {k: v for k, v in counts.items() if type(v) is int}
    if result.get("warnings"):
        out_case["warnings"] = list(result["warnings"])
    archive_issues = {
        page["url"]: page["archive_issue"]
        for page in pages
        if page.get("archive_issue")
    }
    if archive_issues:
        out_case["archive_issues"] = archive_issues
    if "decision_api" in result:
        out_case["decision_api"] = result["decision_api"]
    if case_dir is not None:
        out_case["case_dir"] = str(case_dir.resolve())
    if emit_sections:
        out_case["section_observations"] = [
            {
                "url": item["url"],
                "char_range": item.get("char_range"),
                "content_sha256": item.get("content_sha256"),
                "text_sha256": sha256_text(item["text"]) if isinstance(item.get("text"), str) else None,
                "heading_path": item.get("heading_path", []),
                "level": item.get("intent_alignment", {}).get("level"),
                **audit.section_probability(item),
            }
            for item in sections
        ]
    return out_case


def score_case(candidates, condition, call_args, captures, sections, excerpts, pages, archived_urls, *, url_identity):
    """Score only traceable evidence. Unlike URL presence, an invalid passage earns no credit."""
    from local_crawler.network import normalize_url

    docs, errors = audit.inspect_documents(
        candidates, condition, call_args, captures, sections, excerpts, pages, archived_urls,
    )
    mode = "normalized" if url_identity is normalize_url else "legacy_exact"
    return _score_documents(candidates, call_args, docs, errors, mode)


def _score_documents(candidates, call_args, docs, errors, mode):
    bucket = empty_bucket()
    bucket.update(queries_evaluated=1, docs_total=len(docs))
    bucket.update(errors)
    multi = len(set(call_args.get("sources", ["web"]))) > 1
    bucket["multi_provider_queries"] = int(multi)
    for candidate, doc in zip(candidates, docs, strict=True):
        label, flags = doc["label"], doc[mode]
        bucket[label + "_total"] += 1
        bucket[label + "_in_sections"] += int(flags["section"])
        if label == "relevant":
            bucket["relevant_read"] += int(flags["read"])
            bucket["relevant_in_unverified_only"] += int(flags["unverified_excerpt"])
        else:
            bucket[label + "_auto_archived"] += int(flags["archived"])
            if label == "irrelevant":
                bucket["irrelevant_in_unverified"] += int(flags["unverified_excerpt"])
        if multi and flags["read"] and candidate.get("source_engine") in SECONDARY_ENGINES:
            bucket["multi_provider_secondary_read"] = 1
    return bucket

def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    idx = (len(sorted_vals) - 1) * pct
    lo = math.floor(idx)
    hi = math.ceil(idx)
    if lo == hi:
        return round(sorted_vals[lo], 2)
    frac = idx - lo
    return round(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac, 2)


def summarize_scores(cases: list[dict], mode: str) -> dict:
    if len({(case["id"], case["condition"]) for case in cases}) != len(cases):
        raise ValueError("duplicate query and condition")
    overall = empty_bucket()
    groups = {field: defaultdict(empty_bucket) for field in ("condition", "genre", "stratum")}
    by_condition_genre = defaultdict(lambda: defaultdict(empty_bucket))
    by_condition_stratum = defaultdict(lambda: defaultdict(empty_bucket))
    for case in cases:
        score = case[mode]
        accumulate(overall, score)
        for field, buckets in groups.items():
            accumulate(buckets[case[field]], score)
        accumulate(by_condition_genre[case["condition"]][case["genre"]], score)
        accumulate(by_condition_stratum[case["condition"]][case["stratum"]], score)

    def finalize_groups(buckets):
        return {key: finalize_bucket(bucket) for key, bucket in sorted(buckets.items())}

    return {
        "overall": finalize_bucket(overall),
        **{f"by_{field}": finalize_groups(buckets) for field, buckets in groups.items()},
        "by_condition_genre": {cond: finalize_groups(b) for cond, b in sorted(by_condition_genre.items())},
        "by_condition_stratum": {cond: finalize_groups(b) for cond, b in sorted(by_condition_stratum.items())},
    }


def _reconcile(bucket, observed, discrepancies, scope):
    """Publish the recount on disagreement, preserve the rejected figures, and fail the run."""
    checked = audit.checked_rates(observed)
    differences = {
        key: {"reported": bucket.get(key), "observed": value}
        for key, value in checked.items()
        if key not in bucket or type(bucket[key]) is not type(value) or bucket[key] != value
    }
    if differences:
        discrepancies[scope] = differences
        bucket.update(checked)


def _checked_summary(cases, mode, discrepancies, scope):
    # Sum verified integers independently of accumulate(), group routing and
    # finalize_bucket(). Only the two main summaries expose nested groups.
    groups = defaultdict(list)
    groups[("overall",)] = cases
    if scope == mode:
        for case in cases:
            for field in ("condition", "genre", "stratum"):
                groups["by_" + field, case[field]].append(case)
                if field != "condition":
                    groups["by_condition_" + field, case["condition"], case[field]].append(case)
    observed = {path: {key: sum(c[mode][key] for c in rows) for key in empty_bucket()}
                for path, rows in groups.items()}
    summary = summarize_scores(cases, mode)
    for path, counts in observed.items():
        bucket = summary
        for part in path:
            bucket = bucket.setdefault(part, {})
        _reconcile(bucket, counts, discrepancies, ".".join((scope, *path)))
    return summary


def _expected_case(query, condition, args):
    labels = Counter(c["label"] for c in query["candidates"])
    return {
        "id": query["id"], "condition": condition,
        "input_sha256": audit.fingerprint([query, condition, args]),
        "docs_total": len(query["candidates"]),
        **{label + "_total": labels[label] for label in audit.LABELS},
        "excluded_docs": sum(hard_constraint_for(c, condition) for c in query["candidates"]),
        "outcome": "not_started",
    }


def _case_problems(query, expected, case):
    from local_crawler.network import normalize_url

    if (any(case.get(k) != expected[k] for k in ("id", "condition", "input_sha256"))
            or any(case.get(k) != query[k] for k in ("genre", "stratum", "query"))
            or case.get("call_args") != query[expected["condition"] + "_args"]):
        return ["wrong_case_or_condition"]
    if "wrong_query_or_condition" in case["problems"]:
        return ["wrong_query_or_condition"]
    docs = case.get("documents", [])
    candidates = query["candidates"]
    fetcher = FixtureFetcher(candidates)
    if (len(docs) != len(candidates)
            or any(d["url"] != c["url"] or d["label"] != c["label"]
                   or d["normalized_url"] != normalize_url(c["url"])
                   or d["hard_constraint"] != hard_constraint_for(c, expected["condition"])
                   or d["raw_sha256"] != fetcher.raw_hashes[d["normalized_url"]]
                   for d, c in zip(docs, candidates))):
        return ["wrong_document_set"]
    if case.get("metrics") != case["normalized"]:
        return ["inconsistent_alias"]
    if not case["problems"] and not audit.evidence_matches(case):
        return ["inconsistent_evidence_counts"]
    discrepancies = {}
    for mode in ("normalized", "legacy_exact"):
        score = case[mode]
        if any(type(score[k]) is not int or score[k] < 0 for k in empty_bucket()):
            return ["invalid_counts"]
        if any(score[k] != expected[k] for k in (
            "docs_total", "relevant_total", "irrelevant_total", "ambiguous_total",
        )):
            return ["inconsistent_counts"]
        observed = audit.receipt_counts(candidates, case, mode)
        if observed is None:
            return ["inconsistent_document_presence"]
        _reconcile(score, observed, discrepancies, mode)
    if discrepancies:
        case["count_discrepancies"] = discrepancies
        case["problems"].append("inconsistent_counts")
        case["metrics"] = case["normalized"]
    return []


def _attach_questions(case, usage):
    audit.decisions.check_projections(case["documents"], usage)
    usage["problems"] = list(dict.fromkeys(usage["problems"]))
    if usage["problems"] and usage["mode"] == "model":
        usage["mode"] = "api_error"
    case["expected_stages"] = usage["expected_stages"]
    case["decision_observations"] = {k: v for k, v in usage.items() if k != "trace"}


def _counts(plan):
    return {"cases": len(plan),
            **{k: sum(p[k] for p in plan) for k in (
                "docs_total", "relevant_total", "irrelevant_total", "ambiguous_total", "excluded_docs")}}


def _execution(plan, cases, errors, declared, selected):
    skipped = {"not_started", "cost_limit", "unknown_cost"}
    failed = [p for p in plan if p["outcome"] not in skipped and p["outcome"] != "ok"]
    missing = [p for p in plan if p["outcome"] not in {"ok", "invalid"}]
    success = sum(p["outcome"] == "ok" for p in plan)
    received = Counter(tuple(p["received_as"]) for p in plan if "received_as" in p)
    return {
        "complete": bool(plan) and not errors and success == len(plan) == len(cases),
        "errors": errors,
        "input_queries": declared["query_count"], "input_documents": declared["document_count"],
        "selected_queries": len(selected), "filtered_out_queries": declared["query_count"] - len(selected),
        "filtered_out_cases": declared["query_count"] + declared["host_hint_query_count"] - len(plan),
        "expected": len(plan),
        "attempted": sum(p["outcome"] not in skipped for p in plan),
        "received": sum(p["outcome"] in {"ok", "invalid", "invalid_result"} for p in plan),
        "scored": len(cases), "valid": success,
        "outcomes": dict(Counter(p["outcome"] for p in plan)),
        "planned": _counts(plan),
        "planned_by_condition": {
            name: _counts([p for p in plan if p["condition"] == name]) for name in audit.CONDITIONS
        },
        "missing": [[p["id"], p["condition"]] for p in missing],
        "duplicate_results": [list(key) for key, count in received.items() if count > 1],
        "not_started": [[p["id"], p["condition"]] for p in plan if p["outcome"] in skipped],
        "failures": [{k: p[k] for k in ("id", "condition", "outcome", "problems", "error_type", "api")
                      if k in p and (k != "api" or p["outcome"] != "invalid")} for p in failed],
        "no_relevant_labels": [[p["id"], p["condition"]] for p in plan if not p["relevant_total"]],
        "plan": [{k: v for k, v in p.items() if k != "api" and (
            k != "received_as" or v != [p["id"], p["condition"]])} for p in plan],
    }


def _decision_summary(plan, model, concurrency, max_cost, tripped):
    usage = [p["api"] for p in plan if "api" in p]
    stages = [s for entry in usage for s in entry["stages"]]
    traces = [u["trace"] for u in usage]
    latencies = sorted(t["latency_ms"] for t in traces if t["calls"])
    reasons = Counter(reason for t in traces for reason in t["fallback_reasons"])
    by_question = defaultdict(Counter)
    for entry in usage:
        for stage in entry["stages"]:
            for question in stage["questions"]:
                by_question[question["name"].rstrip("_0123456789")][question["state"]] += 1
    return {
        "enabled": True, "model": model, "concurrency": concurrency, "max_cost_usd": max_cost,
        "cost_circuit_breaker_tripped": tripped,
        "total_calls": sum(t["calls"] for t in traces),
        "total_input_tokens": sum(t["input_tokens"] for t in traces),
        "total_cached_tokens": sum(t["cached_tokens"] for t in traces),
        "estimated_cost_usd": round(sum(t["estimated_cost_usd"] for t in traces), 6),
        "known_estimated_cost_usd": round(sum(u["known_estimated_cost_usd"] for u in usage), 8),
        "fully_metered_dispatches": sum(s["attempts"] and not s["usage_issue"] for s in stages),
        "failed_with_known_usage": sum(not s["response"] and s["input_tokens"] > 0 for s in stages),
        "planned_questions": sum(len(q) for u in usage for q in u["planned_questions"].values()),
        "sent_questions": sum(s["sent_questions"] for s in stages),
        "usage_issue_counts": dict(Counter(reason for u in usage for reason in u["usage_issues"].values())),
        "answer_issue_counts": dict(sum((Counter(counts) for u in usage
                                          for counts in u["answer_issues"].values()), Counter())),
        "p50_latency_ms": _percentile(latencies, 0.50),
        "p95_latency_ms": _percentile(latencies, 0.95),
        "refusals": sum(t["refusals"] for t in traces),
        "refused_cases": sum(bool(t["refusals"]) for t in traces),
        "fallbacks": sum(bool(t["fallback_reasons"]) for t in traces),
        "fallback_reason_counts": dict(sorted(reasons.items())),
        "fallback_reasons_returned": reasons.total(),
        "fallback_events_observed": sum(u["fallback_events"] or 0 for u in usage),
        "transport_attempts": sum(u["dispatches"] for u in usage),
        "failed_dispatches": sum(u["failed_dispatches"] for u in usage),
        "skipped_stages": sum(u["skipped_stages"] for u in usage),
        "stage_outcomes": {name: dict(Counter(u["stage_status"][name] for u in usage))
                           for name in audit.STAGES},
        "by_question": {key: dict(by_question[key]) for key in (
            "cand", "doc_choice", "doc_score", "req_dir", "doc_stance", "sec",
        )},
        "estimated_cost_incomplete": any(u["estimated_cost_incomplete"] for u in usage),
        "questions": dict(sum((Counter(u["question_counts"]) for u in usage), Counter())),
        "case_outcomes": dict(Counter(u["mode"] for u in usage)),
        "problems": dict(Counter(p for u in usage for p in u["problems"])),
    }


def _exclusive_run(function):
    """The socket and provider guards are process-wide, even across import aliases."""
    @wraps(function)
    async def guarded(**kwargs):
        # Claim the shared namespace in one operation, before changing sys.path
        # or touching credentials. Concurrency inside this one run is unaffected.
        token = object()
        key = "_local_crawler_intent_scale_session"
        if vars(socket).setdefault(key, token) is not token:
            raise RuntimeError("Another scale evaluation is active in this process")
        with ExitStack() as stack:
            stack.callback(delattr, socket, key)
            src = str((kwargs.get("src_dir") or ROOT / "src").resolve())
            if src not in sys.path:
                sys.path.insert(0, src)
                stack.callback(sys.path.remove, src)
            return await function(**kwargs)

    return guarded


@_exclusive_run
async def run_evaluation(
    *,
    spec_path: Path = DEFAULT_SPEC,
    src_dir: Path | None = None,
    genre: str | None = None,
    stratum: str | None = None,
    decisions_api: bool = False,
    decisions_model: str = "gpt-6-luna",
    concurrency: int = 4,
    max_cost_usd: float = 2.0,
    decision_transport=None,
    keep_case_dirs: Path | None = None,
    emit_sections: bool = False,
) -> dict:
    if type(concurrency) is not int or not 1 <= concurrency <= 8:
        raise ValueError("concurrency must be between 1 and 8.")
    if not audit.number(max_cost_usd) or max_cost_usd <= 0:
        raise ValueError("max_cost_usd must be positive.")

    import local_crawler
    from local_crawler.devdocs import DevDocs

    spec_bytes = spec_path.read_bytes()
    spec = json.loads(spec_bytes.decode("utf-8-sig"))
    spec_sha = sha256_bytes(spec_bytes)
    queries = spec["queries"]
    audit.validate_queries(queries, validate_fixture_urls)
    evaluation_errors = []
    declared = {
        "query_count": len(queries),
        "document_count": sum(len(q["candidates"]) for q in queries),
        "host_hint_query_count": sum("host_hint_args" in q for q in queries),
        "genres": dict(Counter(q["genre"] for q in queries)),
        "strata": dict(Counter(q["stratum"] for q in queries)),
    }
    for field, value in declared.items():
        if field in spec and spec[field] != value:
            evaluation_errors.append("mismatched_" + field)
    if genre is not None:
        queries = [q for q in queries if q["genre"] == genre]
    if stratum is not None:
        queries = [q for q in queries if q["stratum"] == stratum]
    if not queries:
        evaluation_errors.append("empty_selection")

    openai_api_key = ""
    decisions_base_url = "https://api.openai.com/v1"
    if decisions_api and decision_transport is not None:
        openai_api_key = "sk-mock-eval"
    elif decisions_api and not evaluation_errors:
        from local_crawler.config import Settings

        try:
            env_settings = Settings.from_env()
            openai_api_key = env_settings.openai_api_key or os.getenv("OPENAI_API_KEY", "").strip()
            decisions_base_url = env_settings.decisions_base_url
            if not openai_api_key:
                evaluation_errors.append("missing_api_key")
        except Exception as exc:
            evaluation_errors.append("settings_" + type(exc).__name__)

    pkg_dir = Path(local_crawler.__file__).resolve().parent
    src_id = source_identity(pkg_dir)
    if src_dir is not None and not pkg_dir.is_relative_to(src_dir.resolve()):
        evaluation_errors.append("unexpected_source_package")

    from local_crawler.heritage_api import MetCollection
    from local_crawler.primary_archive import InternetArchive
    from local_crawler.primary_sources import LibraryOfCongress

    original_page = DevDocs._page

    async def observed_page(instance, *values, **options):
        result = await original_page(instance, *values, **options)
        current = CAPTURES.get()
        if current is not None:
            current.append(copy.deepcopy(result[0]))
        return result

    async def mocked_met(_self, _query: str, **_kwargs) -> dict:
        rows = (MOCK_PROVIDERS.get() or {}).get("met", [])
        return {"status": "ok", "results": copy.deepcopy(rows)}

    async def mocked_loc(_self, _query: str, **_kwargs) -> dict:
        rows = (MOCK_PROVIDERS.get() or {}).get("loc", [])
        return {"status": "ok", "results": copy.deepcopy(rows)}

    async def mocked_ia(_self, _query: str, **_kwargs) -> dict:
        rows = (MOCK_PROVIDERS.get() or {}).get("internetarchive", [])
        return {"status": "ok", "results": copy.deepcopy(rows)}

    allowed_hosts: set[str] | None = None
    if decisions_api and decision_transport is None and not evaluation_errors:
        base_host = (urlsplit(decisions_base_url).hostname or "").lower()
        allowed_hosts = {"api.openai.com", *_configured_proxy_hosts()}
        if base_host in {"127.0.0.1", "localhost"}:
            allowed_hosts.add(base_host)

    tasks_spec = [(q, cond, q[cond + "_args"]) for q in queries for cond in audit.CONDITIONS
                  if cond + "_args" in q]
    plan = [_expected_case(*args) for args in tasks_spec]
    ordered = [None] * len(plan)
    total_cost_usd = 0.0
    cost_breaker_tripped = False
    cost_unknown = False
    interrupted = False
    sem = asyncio.Semaphore(concurrency if decisions_api else 1)

    def record_charge(cost, issue):
        nonlocal total_cost_usd, cost_breaker_tripped, cost_unknown
        # Close admission as soon as this request settles. Another in-flight
        # case can otherwise finish and admit its successor before this one ends.
        total_cost_usd = round(total_cost_usd + cost, 8)
        cost_breaker_tripped |= total_cost_usd >= max_cost_usd
        cost_unknown |= issue is not None

    async def run_one(idx, query, condition, call_args):
        nonlocal interrupted, cost_unknown
        expected = plan[idx]
        async with sem:
            if interrupted:
                return
            if cost_breaker_tripped or cost_unknown:
                expected["outcome"] = "cost_limit" if cost_breaker_tripped else "unknown_cost"
                return
            expected["outcome"] = "started"
            observer = audit.DecisionObserver() if decisions_api else None
            if observer is not None:
                observer.on_usage = record_charge
            case = {}
            try:
                case = await evaluate_case(
                    copy.deepcopy(query), condition, copy.deepcopy(call_args),
                    decisions_api=decisions_api, decisions_model=decisions_model,
                    openai_api_key=openai_api_key, decisions_base_url=decisions_base_url,
                    decision_transport=decision_transport, observer=observer,
                    keep_case_dirs=keep_case_dirs, emit_sections=emit_sections,
                )
                if not isinstance(case, dict):
                    case = {}
                    raise ValueError("invalid case result")
                if all(isinstance(case.get(k), str) for k in ("id", "condition")):
                    expected["received_as"] = [case["id"], case["condition"]]
                expected["archive_link_unavailable"] = (
                    "archive_link_unavailable" in (case.get("warnings") or ())
                    or "archive_link_unavailable" in (case.get("archive_issues") or {}).values()
                )
                problems = _case_problems(query, expected, case)
                if problems:
                    expected.update(outcome="invalid_result", problems=problems)
                else:
                    json.dumps(case, allow_nan=False)
                    expected.update(outcome="received", problems=list(case["problems"]))
                    if not decisions_api and (case.get("decision_api") or any(
                        "candidate_score" in doc or "decision" in doc or "previous_decision" in doc
                        or any(s["decision_probability"] is not None or s.get("invalid_probability")
                               for s in doc["section_decisions"])
                        for doc in case["documents"]
                    )):
                        expected["problems"].append("unexpected_api_usage")
            except (KeyboardInterrupt, asyncio.CancelledError):
                # Close admission before the semaphore wakes another paid case.
                interrupted = True
                expected["outcome"] = "interrupted"
                raise asyncio.CancelledError from None
            except Exception as exc:
                expected.update(outcome="exception", error_type=type(exc).__name__)
            finally:
                if observer is not None:
                    usage = observer.assess(case, decisions_model)
                    expected["api"] = usage
                    cost_unknown |= usage["estimated_cost_incomplete"]
                    if expected["outcome"] == "received":
                        _attach_questions(case, usage)
                    expected.setdefault("problems", []).extend(usage["problems"])
                if expected["outcome"] == "received":
                    case["mode"] = expected["api"]["mode"] if decisions_api else "offline"
                    if any(case["normalized"][field] for field in ERROR_FIELDS):
                        expected["problems"].append("invariant_violation")
                    expected["outcome"] = "invalid" if expected["problems"] else "ok"
                    ordered[idx] = case

    with (
        NetworkGuard(allowed_hosts=allowed_hosts) as guard,
        patch.object(DevDocs, "_page", observed_page),
        patch.object(MetCollection, "search", mocked_met),
        patch.object(LibraryOfCongress, "search", mocked_loc),
        patch.object(InternetArchive, "search", mocked_ia),
    ):
        if not evaluation_errors:
            tasks = [asyncio.create_task(run_one(i, *args)) for i, args in enumerate(tasks_spec)]
            try:
                await asyncio.gather(*tasks)
            except (KeyboardInterrupt, asyncio.CancelledError, Exception) as exc:
                evaluation_errors.append("interrupted" if isinstance(exc, (KeyboardInterrupt, asyncio.CancelledError))
                                         else "runner_" + type(exc).__name__)
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    case_records = [case for case in ordered if case is not None]
    if cost_breaker_tripped:
        evaluation_errors.append("cost_limit")
    if cost_unknown:
        evaluation_errors.append("unknown_cost")
    if guard.attempts:
        evaluation_errors.append("network_attempt")
    if decisions_api and not any(p.get("api", {}).get("trace", {}).get("calls") for p in plan):
        evaluation_errors.append("no_successful_decision_calls")

    discrepancies = {}
    normalized = _checked_summary(case_records, "normalized", discrepancies, "normalized")
    exact = _checked_summary(case_records, "legacy_exact", discrepancies, "legacy_exact")
    by_mode = {
        mode: _checked_summary([c for c in case_records if c["mode"] == mode], "normalized",
                               discrepancies, "by_mode." + mode)["overall"]
        for mode in sorted({c["mode"] for c in case_records})
    }
    clean = [case for case, p in zip(ordered, plan) if p["outcome"] == "ok"]
    without_issues = _checked_summary(clean, "normalized", discrepancies, "without_issues")["overall"]
    if discrepancies:
        evaluation_errors.append("inconsistent_summary")
    overall = normalized["overall"]
    network_attempts = len(guard.attempts)
    archive_link_unavailable_cases = sum(bool(p.get("archive_link_unavailable")) for p in plan)
    execution = _execution(plan, case_records, evaluation_errors, declared, queries)
    execution["summary_discrepancies"] = discrepancies
    archive = Counter()
    evidence = Counter()
    for case in case_records:
        archive.update(case["archive_integrity"])
        evidence.update(case["evidence"])
    execution["rates"] = {
        rate: overall[rate] if execution["complete"] and overall[denominator] else None
        for _, _, rate, denominator in SECTION_PRESENCE
    }
    invariants = {
        "network_attempts": network_attempts,
        "offset_sha_errors": overall["offset_sha_errors"],
        "section_excerpt_overlap_errors": overall["section_excerpt_overlap_errors"],
        "archive_truthfulness_errors": overall["archive_truthfulness_errors"],
        "hard_constraint_leak_errors": overall["hard_constraint_leak_errors"],
    }
    report = {
        "benchmark": spec.get("name", "universal-intent-scale-v1"),
        "benchmark_kind": spec.get("benchmark_kind", "synthetic_offline_development_scale"),
        "blind": bool(spec.get("blind", False)),
        "semantic_truth_certification": bool(spec.get("semantic_truth_certification", False)),
        "disclaimers": [
            "Synthetic development-authored offline benchmark; NOT blind or preregistered.",
            "NOT live-web semantic truth certification and NOT Firecrawl preference proof.",
            "unverified_excerpts are tracked strictly separately from relevant_in_sections.",
        ],
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "spec_path": str(spec_path),
        "spec_sha256": spec_sha,
        "source_package_dir": src_id["package_dir"],
        "source_bundle_sha256": src_id["bundle_sha256"],
        "evaluator_sha256": {path.name: sha256_bytes(path.read_bytes())
                             for path in (Path(__file__), Path(audit.__file__), Path(audit.decisions.__file__),
                                          Path(archives.__file__))},
        "filters": {"genre": genre, "stratum": stratum},
        "execution": execution,
        "response_status_counts": dict(Counter(c["status"] for c in case_records)),
        "failed_url_counts": dict(Counter(x["status"] for c in case_records for x in c["failed_urls"])),
        "invariants": invariants,
        "archive_link_unavailable_cases": archive_link_unavailable_cases,
        "archive_integrity": dict(archive),
        "evidence": dict(evidence),
        "source_checks": dict(Counter(d["source_check"] for c in case_records for d in c["documents"])),
        **normalized,
        "legacy_exact": exact,
        "normalized": normalized,
        "by_mode": by_mode,
        "without_issues": without_issues,
        "url_identity_differences": [row for case in case_records for row in case.get("url_identity_differences", [])],
        "metric_definitions": {
            "unit": "One labeled fixture document URL per evaluation condition.",
            "relevant_doc_condition_section_presence": "Relevant document-condition URLs with at least one section.",
            "relevant_doc_condition_section_presence_rate": "Relevant URLs with a section divided by relevant URLs.",
            "irrelevant_doc_condition_section_presence": "Irrelevant document-condition URLs with at least one section.",
            "irrelevant_doc_condition_section_presence_rate": "Irrelevant URLs with a section divided by irrelevant URLs.",
            "scope": "Document presence only. Does not score passage relevance, citation correctness, or precision.",
            "evidence": (
                "Count visible sections by audited role, restricted sections as a subset, and unverified excerpts "
                "separately. Source documents count once per label and condition."
            ),
            "recount": (
                "Disagreements fail execution. Counts use observed URLs and checked sums. "
                "Rejected figures remain in count_discrepancies or summary_discrepancies."
            ),
            "integrity": "Only traceable, nonempty, unique passages earn section or excerpt credit.",
            "archive": "A withdrawn link after a confirmed write fails availability, not truthfulness. The visible passage can still count.",
            "denominators": "Overall covers scored cases including fallbacks. See execution.planned for the full selection.",
            "no_relevant_labels": "No recall denominator. Historical 0.0 is a placeholder. Ambiguous labels stay unscored.",
            "model": "total_calls counts parsed responses. transport_attempts counts HTTPX dispatches.",
            "fallbacks": "Cases with a fallback. Returned reasons are deduplicated per case, not failed call counts.",
            "cost": "Use observed input usage including billed failures. Unknown usage stops admission. In-flight cases may overshoot.",
            "known_estimated_cost_usd": "Unrounded input total at configured prices. estimated_cost_usd preserves per-case rounding.",
            "latency": "Percentiles of per-case summed successful-call latency, in milliseconds.",
            "url_identity": "normalized uses product normalize_url; legacy_exact uses raw string equality.",
            "compatibility_aliases": {
                alias: canonical
                for name, count, rate, _ in SECTION_PRESENCE
                for alias, canonical in ((count, name), (rate, f"{name}_rate"))
            },
        },
        "cases": case_records,
    }
    if decisions_api:
        report["decision_api"] = _decision_summary(plan, decisions_model, concurrency,
                                                   max_cost_usd, cost_breaker_tripped)
    # Older standalone observers do not load the shared input validator.
    inputs = getattr(audit.decisions, "inputs", None)
    if inputs is not None:
        path = Path(inputs.__file__)
        report["evaluator_sha256"][path.name] = sha256_bytes(path.read_bytes())
    return report


def _print_summary(report: dict, *, quiet: bool = False) -> None:
    def rate(bucket, name="section_recall"):
        total = "relevant_total" if name == "section_recall" else "irrelevant_total"
        return f"{bucket[name]:.3f}" if bucket[total] else "n/a"

    ov = report["overall"]
    inv = report["invariants"]
    state = report["execution"]
    print(f"Complete={state['complete']} valid={state['valid']}/{state['expected']} "
          f"scored={state['scored']} planned_docs={state['planned']['docs_total']} "
          f"outcomes={state['outcomes']} errors={state['errors']}")
    print(
        f"[{report['benchmark']}] source={report['source_bundle_sha256'][:12]} "
        f"cases={ov['queries_evaluated']} docs={ov['docs_total']} "
        f"relevant_doc_with_section={ov['relevant_in_sections']}/{ov['relevant_total']} ({rate(ov)}) "
        f"unverified_only_rel={ov['relevant_in_unverified_only']} "
        f"irrelevant_doc_with_section={ov['irrelevant_in_sections']}/{ov['irrelevant_total']} "
        f"({rate(ov, 'off_sense_intrusion_rate')}) "
        f"irr_archived={ov['irrelevant_auto_archived']} "
        f"mp_secondary={ov['multi_provider_secondary_read']}/{ov['multi_provider_queries']}"
    )
    print(f"Invariants: {json.dumps(inv, ensure_ascii=False)}")
    if report["evidence"]:
        e = report["evidence"]
        print(f"Visible sections={e['visible_sections']} source_passages={e['source_passages']} "
              f"weak_sections={e['weak_sections']} restricted_sections={e['restricted_sections']} "
              f"unverified_excerpts={e['unverified_excerpts']}")
    if "decision_api" in report:
        print(f"Decision API: {json.dumps(report['decision_api'], ensure_ascii=False)}")
    if quiet:
        return
    print("\nBy Condition:")
    for cond, b in report["by_condition"].items():
        print(
            f"  {cond:10s} cases={b['queries_evaluated']:2d} "
            f"rel_doc_sec={b['relevant_in_sections']:3d}/{b['relevant_total']:3d} ({rate(b)}) "
            f"unv_rel={b['relevant_in_unverified_only']:2d} "
            f"irr_doc_sec={b['irrelevant_in_sections']:2d}/{b['irrelevant_total']:3d} ({rate(b, 'off_sense_intrusion_rate')}) "
            f"irr_arch={b['irrelevant_auto_archived']:2d}"
        )
    print("\nBy Stratum (combined):")
    for stratum, b in report["by_stratum"].items():
        print(
            f"  {stratum:34s} cases={b['queries_evaluated']:2d} "
            f"rel_doc_sec={b['relevant_in_sections']:2d}/{b['relevant_total']:2d} ({rate(b)}) "
            f"unv_rel={b['relevant_in_unverified_only']:2d} "
            f"irr_doc_sec={b['irrelevant_in_sections']:2d}/{b['irrelevant_total']:2d} ({rate(b, 'off_sense_intrusion_rate')}) "
            f"irr_arch={b['irrelevant_auto_archived']:2d}"
        )
    print("\nBy Genre (combined):")
    for genre, b in report["by_genre"].items():
        print(
            f"  {genre:20s} cases={b['queries_evaluated']:2d} "
            f"rel_doc_sec={b['relevant_in_sections']:2d}/{b['relevant_total']:2d} ({rate(b)}) "
            f"unv_rel={b['relevant_in_unverified_only']:2d} "
            f"irr_doc_sec={b['irrelevant_in_sections']:2d}/{b['irrelevant_total']:2d} ({rate(b, 'off_sense_intrusion_rate')}) "
            f"irr_arch={b['irrelevant_auto_archived']:2d}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, default=DEFAULT_SPEC)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--src-dir", type=Path, default=None)
    parser.add_argument("--genre", type=str, default=None)
    parser.add_argument("--stratum", type=str, default=None)
    parser.add_argument("--decisions-api", action="store_true")
    parser.add_argument("--decisions-model", type=str, default="gpt-6-luna")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--max-cost-usd", type=float, default=2.0)
    parser.add_argument("--keep-case-dirs", type=Path, metavar="DIR",
                        help="Retain isolated SQLite databases and captured Markdown under DIR.")
    parser.add_argument("--emit-sections", action="store_true",
                        help="Include section observation rows in the JSON report.")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    if args.out is not None and args.out.resolve() == args.spec.resolve():
        parser.error("--out must not overwrite the input spec")
    try:
        report = asyncio.run(
            run_evaluation(
                spec_path=args.spec,
                src_dir=args.src_dir,
                genre=args.genre,
                stratum=args.stratum,
                decisions_api=args.decisions_api,
                decisions_model=args.decisions_model,
                concurrency=args.concurrency,
                max_cost_usd=args.max_cost_usd,
                keep_case_dirs=args.keep_case_dirs,
                emit_sections=args.emit_sections,
            )
        )
    except (Exception, KeyboardInterrupt) as exc:
        # Configuration and malformed inputs may fail before a plan is known.
        # Never serialize arbitrary exception text (credentials, payloads).
        reason = str(exc) if isinstance(exc, audit.InvalidFixture) else type(exc).__name__
        if args.out is not None:
            write_json_atomic(args.out, {"execution": {"complete": False, "errors": [reason]},
                                         "spec_path": str(args.spec), "cases": []})
        print(f"Evaluation failed ({reason})", file=sys.stderr)
        return 130 if isinstance(exc, KeyboardInterrupt) else 1
    if args.out is not None:
        write_json_atomic(args.out, report)
    _print_summary(report, quiet=args.quiet)
    if "interrupted" in report["execution"]["errors"]:
        return 130
    return int(not report["execution"]["complete"] or any(report["invariants"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
