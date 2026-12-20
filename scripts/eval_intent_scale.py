"""Offline / opt-in-Decisions multi-genre intent scale evaluation harness.

Runs strictly offline by default using NetworkGuard against local synthetic
fixtures and isolated temporary SQLite archives. When ``--decisions-api`` is
passed, allows ONLY ``api.openai.com`` (plus configured proxy host if set)
through NetworkGuard while blocking all web hosts.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
from contextlib import closing, nullcontext
import contextvars
import copy
from datetime import datetime, timezone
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
from urllib.parse import parse_qsl, unquote, urlsplit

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
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def url_key(url: str) -> tuple:
    """Fixture routing key. Score URL identity is defined separately by the product."""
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
        self._originals: list[tuple[object, str, object]] = []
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

        for owner, name, replacement in (
            (socket, "create_connection", guarded_create_connection),
            (socket, "getaddrinfo", guarded_getaddrinfo),
            (socket.socket, "connect", guarded_connect),
            (socket.socket, "connect_ex", guarded_connect_ex),
        ):
            self._originals.append((owner, name, getattr(owner, name)))
            setattr(owner, name, replacement)
        return self

    def __exit__(self, *_args) -> None:
        for owner, name, original in reversed(self._originals):
            setattr(owner, name, original)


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
        from local_crawler.network import FetchResult

        self._fetch_result_cls = FetchResult
        self.routes: dict[tuple, tuple[bytes, str, str]] = {}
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
            self.routes[url_key(url)] = (raw, mime, url)

    async def fetch(self, url: str, **_options):
        self.calls.append(url)
        found = self.routes.get(url_key(url))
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
            for opt in ("context", "must_include", "exclude_terms", "entity_type", "max_sections", "language"):
                if opt in call_args:
                    kwargs[opt] = call_args[opt]
            result = await service.research_web(query_spec["query"], **kwargs)
            with closing(sqlite3.connect(service.settings.db_path)) as conn:
                archived_urls = {row[0] for row in conn.execute("SELECT url FROM archive_pages").fetchall()}
        finally:
            MOCK_PROVIDERS.reset(prov_token)
            CAPTURES.reset(token)
            await service.aclose()
            if keep_case_dirs is not None:
                write_json_atomic(folder / "captures.json", {
                    "id": query_spec["id"], "condition": condition, "pages": captures,
                })

    from local_crawler.network import normalize_url

    sections = result.get("sections", [])
    excerpts = result.get("unverified_excerpts", [])
    pages = result.get("pages", [])
    score_args = (candidates, condition, call_args, captures, sections, excerpts, pages, archived_urls)
    legacy_exact = finalize_bucket(score_case(*score_args, url_identity=lambda url: url))
    normalized = finalize_bucket(score_case(*score_args, url_identity=normalize_url))

    observed_urls = {
        "section_urls": sorted({row["url"] for row in sections}),
        "unverified_excerpt_urls": sorted({row["url"] for row in excerpts}),
        "read_urls": sorted({row["url"] for row in pages}),
        "archived_urls": sorted(archived_urls),
    }
    out_case = {
        "id": query_spec["id"],
        "genre": query_spec["genre"],
        "stratum": query_spec["stratum"],
        "condition": condition,
        "query": query_spec["query"],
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
    if keep_case_dirs is not None:
        out_case["case_dir"] = str(folder.resolve())
    if emit_sections:
        out_case["section_observations"] = [
            {
                "url": item["url"],
                "char_range": item["char_range"],
                "content_sha256": item["content_sha256"],
                "text_sha256": sha256_text(item["text"]),
                "heading_path": item.get("heading_path", []),
                "level": item.get("intent_alignment", {}).get("level"),
                "decision_probability": item.get("intent_alignment", {}).get("decision_probability"),
            }
            for item in sections
        ]
    return out_case


def score_case(candidates, condition, call_args, captures, sections, excerpts, pages, archived_urls, *, url_identity):
    captured_by_url_sha = {
        (url_identity(page["url"]), sha256_text(page["markdown"])): page for page in captures
    }
    captured_by_url = {url_identity(page["url"]): page for page in captures}

    section_urls = {url_identity(row["url"]) for row in sections}
    excerpt_urls = {url_identity(row["url"]) for row in excerpts}
    read_urls = {url_identity(row["url"]) for row in pages}

    archived_urls = set(map(url_identity, archived_urls))

    offset_sha_errors = 0
    for item in [*sections, *excerpts]:
        url = url_identity(item["url"])
        c_sha = item.get("content_sha256")
        page = captured_by_url_sha.get((url, c_sha)) or captured_by_url.get(url)
        start, end = item.get("char_range", [-1, -1])
        ok = (
            page is not None
            and sha256_text(page["markdown"]) == c_sha
            and 0 <= start <= end <= len(page["markdown"])
            and page["markdown"][start:end] == item.get("text")
        )
        if not ok:
            offset_sha_errors += 1

    section_excerpt_overlap_errors = len(section_urls & excerpt_urls)

    archive_truthfulness_errors = 0
    for page in pages:
        if bool(page.get("archive_saved")) != (url_identity(page["url"]) in archived_urls):
            archive_truthfulness_errors += 1
    for item in [*sections, *excerpts]:
        if bool(item.get("archive_saved")) != (url_identity(item["url"]) in archived_urls):
            archive_truthfulness_errors += 1

    hard_constraint_leak_errors = 0
    for cand in candidates:
        if hard_constraint_for(cand, condition) and url_identity(cand["url"]) in (section_urls | excerpt_urls):
            hard_constraint_leak_errors += 1

    sources_requested = call_args.get("sources", ["web"])
    is_multi_provider = len(set(sources_requested)) > 1
    secondary_urls = {
        url_identity(cand["url"]) for cand in candidates if cand.get("source_engine", "web") in SECONDARY_ENGINES
    }
    secondary_read = int(is_multi_provider and bool(read_urls & secondary_urls))

    relevant_docs = [c for c in candidates if c["label"] == "relevant"]
    irrelevant_docs = [c for c in candidates if c["label"] == "irrelevant"]
    ambiguous_docs = [c for c in candidates if c["label"] == "ambiguous"]

    rel_in_sec = sum(url_identity(c["url"]) in section_urls for c in relevant_docs)
    rel_in_unv_only = sum(url_identity(c["url"]) not in section_urls and url_identity(c["url"]) in excerpt_urls for c in relevant_docs)
    rel_read = sum(url_identity(c["url"]) in read_urls for c in relevant_docs)

    irr_in_sec = sum(url_identity(c["url"]) in section_urls for c in irrelevant_docs)
    irr_in_unv = sum(url_identity(c["url"]) not in section_urls and url_identity(c["url"]) in excerpt_urls for c in irrelevant_docs)
    irr_archived = sum(url_identity(c["url"]) in archived_urls for c in irrelevant_docs)

    amb_in_sec = sum(url_identity(c["url"]) in section_urls for c in ambiguous_docs)
    amb_archived = sum(url_identity(c["url"]) in archived_urls for c in ambiguous_docs)

    return {
        "queries_evaluated": 1,
        "docs_total": len(candidates),
        "relevant_total": len(relevant_docs),
        "relevant_in_sections": rel_in_sec,
        "relevant_in_unverified_only": rel_in_unv_only,
        "relevant_read": rel_read,
        "irrelevant_total": len(irrelevant_docs),
        "irrelevant_in_sections": irr_in_sec,
        "irrelevant_in_unverified": irr_in_unv,
        "irrelevant_auto_archived": irr_archived,
        "ambiguous_total": len(ambiguous_docs),
        "ambiguous_in_sections": amb_in_sec,
        "ambiguous_auto_archived": amb_archived,
        "multi_provider_queries": int(is_multi_provider),
        "multi_provider_secondary_read": secondary_read,
        "offset_sha_errors": offset_sha_errors,
        "section_excerpt_overlap_errors": section_excerpt_overlap_errors,
        "archive_truthfulness_errors": archive_truthfulness_errors,
        "hard_constraint_leak_errors": hard_constraint_leak_errors,
    }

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
    if not 1 <= concurrency <= 8:
        raise ValueError("concurrency must be between 1 and 8.")
    if max_cost_usd <= 0:
        raise ValueError("max_cost_usd must be positive.")

    if src_dir is not None:
        resolved_src = str(src_dir.resolve())
        if resolved_src not in sys.path:
            sys.path.insert(0, resolved_src)
    else:
        default_src = str((ROOT / "src").resolve())
        if default_src not in sys.path:
            sys.path.insert(0, default_src)

    import local_crawler
    from local_crawler.devdocs import DevDocs

    spec_bytes = spec_path.read_bytes()
    spec = json.loads(spec_bytes.decode("utf-8-sig"))
    spec_sha = sha256_bytes(spec_bytes)
    queries = spec["queries"]
    for query in queries:
        validate_fixture_urls(query["candidates"], case_id=query["id"])

    openai_api_key = ""
    decisions_base_url = "https://api.openai.com/v1"
    if decisions_api:
        from local_crawler.config import Settings

        env_settings = Settings.from_env()
        openai_api_key = env_settings.openai_api_key or os.getenv("OPENAI_API_KEY", "").strip()
        decisions_base_url = env_settings.decisions_base_url
        if not openai_api_key:
            if decision_transport is not None:
                openai_api_key = "sk-mock-eval"
            else:
                raise ValueError("--decisions-api requires OPENAI_API_KEY to be configured.")

    pkg_dir = Path(local_crawler.__file__).resolve().parent
    src_id = source_identity(pkg_dir)
    if genre:
        queries = [q for q in queries if q["genre"] == genre]
    if stratum:
        queries = [q for q in queries if q["stratum"] == stratum]

    from local_crawler.heritage_api import MetCollection
    from local_crawler.primary_archive import InternetArchive
    from local_crawler.primary_sources import LibraryOfCongress

    original_page = DevDocs._page
    original_met = MetCollection.search
    original_loc = LibraryOfCongress.search
    original_ia = InternetArchive.search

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

    case_records: list[dict] = []

    allowed_hosts: set[str] | None = None
    if decisions_api:
        base_host = (urlsplit(decisions_base_url).hostname or "").lower()
        allowed_hosts = {"api.openai.com", *_configured_proxy_hosts()}
        if base_host in {"127.0.0.1", "localhost"}:
            allowed_hosts.add(base_host)

    eval_tasks_spec = []
    for q in queries:
        conditions = [("default", q["default_args"])]
        if "host_hint_args" in q:
            conditions.append(("host_hint", q["host_hint_args"]))
        for cond, call_args in conditions:
            eval_tasks_spec.append((q, cond, call_args))

    total_cost_usd = 0.0
    cost_breaker_tripped = False

    DevDocs._page = observed_page
    MetCollection.search = mocked_met
    LibraryOfCongress.search = mocked_loc
    InternetArchive.search = mocked_ia
    try:
        with NetworkGuard(allowed_hosts=allowed_hosts) as guard:
            if not decisions_api:
                for q, cond, call_args in eval_tasks_spec:
                    case = await evaluate_case(q, cond, call_args, keep_case_dirs=keep_case_dirs,
                                               emit_sections=emit_sections)
                    case_records.append(case)
            else:
                sem = asyncio.Semaphore(concurrency)
                ordered_results: list[dict | None] = [None] * len(eval_tasks_spec)

                async def run_one(idx: int, q: dict, cond: str, call_args: dict) -> None:
                    nonlocal total_cost_usd, cost_breaker_tripped
                    async with sem:
                        if cost_breaker_tripped:
                            return
                        case = await evaluate_case(
                            q,
                            cond,
                            call_args,
                            decisions_api=True,
                            decisions_model=decisions_model,
                            openai_api_key=openai_api_key,
                            decisions_base_url=decisions_base_url,
                            decision_transport=decision_transport,
                            keep_case_dirs=keep_case_dirs,
                            emit_sections=emit_sections,
                        )
                        ordered_results[idx] = case
                        dtrace = case.get("decision_api") or {}
                        total_cost_usd += float(dtrace.get("estimated_cost_usd") or 0.0)
                        if total_cost_usd >= max_cost_usd:
                            cost_breaker_tripped = True

                tasks = [
                    asyncio.create_task(run_one(idx, q, cond, call_args))
                    for idx, (q, cond, call_args) in enumerate(eval_tasks_spec)
                ]
                try:
                    await asyncio.gather(*tasks)
                except BaseException:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    raise
                case_records = [row for row in ordered_results if row is not None]
    finally:
        DevDocs._page = original_page
        MetCollection.search = original_met
        LibraryOfCongress.search = original_loc
        InternetArchive.search = original_ia

    normalized = summarize_scores(case_records, "normalized")
    overall = normalized["overall"]
    network_attempts = len(guard.attempts)
    archive_link_unavailable_cases = sum(
        1 for row in case_records if "archive_link_unavailable" in (row.get("warnings") or ())
    )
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
        "filters": {"genre": genre, "stratum": stratum},
        "invariants": invariants,
        "archive_link_unavailable_cases": archive_link_unavailable_cases,
        **normalized,
        "legacy_exact": summarize_scores(case_records, "legacy_exact"),
        "normalized": normalized,
        "url_identity_differences": [row for case in case_records for row in case.get("url_identity_differences", [])],
        "metric_definitions": {
            "unit": "One labeled fixture document URL per evaluation condition.",
            "relevant_doc_condition_section_presence": "Relevant document-condition URLs with at least one section.",
            "relevant_doc_condition_section_presence_rate": "Relevant URLs with a section divided by relevant URLs.",
            "irrelevant_doc_condition_section_presence": "Irrelevant document-condition URLs with at least one section.",
            "irrelevant_doc_condition_section_presence_rate": "Irrelevant URLs with a section divided by irrelevant URLs.",
            "scope": "Document presence only. Does not score passage relevance, citation correctness, or precision.",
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
        latencies = sorted(
            float(c["decision_api"]["latency_ms"])
            for c in case_records
            if c.get("decision_api", {}).get("calls", 0) > 0
        )
        fallback_counts: Counter[str] = Counter()
        fallback_cases = 0
        for c in case_records:
            reasons = c.get("decision_api", {}).get("fallback_reasons") or []
            if reasons:
                fallback_cases += 1
                fallback_counts.update(reasons)
        report["decision_api"] = {
            "enabled": True,
            "model": decisions_model,
            "concurrency": concurrency,
            "max_cost_usd": max_cost_usd,
            "cost_circuit_breaker_tripped": cost_breaker_tripped,
            "total_calls": sum(int(c.get("decision_api", {}).get("calls") or 0) for c in case_records),
            "total_input_tokens": sum(int(c.get("decision_api", {}).get("input_tokens") or 0) for c in case_records),
            "total_cached_tokens": sum(int(c.get("decision_api", {}).get("cached_tokens") or 0) for c in case_records),
            "estimated_cost_usd": round(
                sum(float(c.get("decision_api", {}).get("estimated_cost_usd") or 0.0) for c in case_records), 6
            ),
            "p50_latency_ms": _percentile(latencies, 0.50),
            "p95_latency_ms": _percentile(latencies, 0.95),
            "refusals": sum(int(c.get("decision_api", {}).get("refusals") or 0) for c in case_records),
            "fallbacks": fallback_cases,
            "fallback_reason_counts": dict(sorted(fallback_counts.items())),
        }
    return report


def _print_summary(report: dict, *, quiet: bool = False) -> None:
    ov = report["overall"]
    inv = report["invariants"]
    print(
        f"[{report['benchmark']}] source={report['source_bundle_sha256'][:12]} "
        f"cases={ov['queries_evaluated']} docs={ov['docs_total']} "
        f"relevant_doc_with_section={ov['relevant_in_sections']}/{ov['relevant_total']} ({ov['section_recall']:.3f}) "
        f"unverified_only_rel={ov['relevant_in_unverified_only']} "
        f"irrelevant_doc_with_section={ov['irrelevant_in_sections']}/{ov['irrelevant_total']} "
        f"({ov['off_sense_intrusion_rate']:.3f}) "
        f"irr_archived={ov['irrelevant_auto_archived']} "
        f"mp_secondary={ov['multi_provider_secondary_read']}/{ov['multi_provider_queries']}"
    )
    print(f"Invariants: {json.dumps(inv, ensure_ascii=False)}")
    if "decision_api" in report:
        print(f"Decision API: {json.dumps(report['decision_api'], ensure_ascii=False)}")
    if quiet:
        return
    print("\nBy Condition:")
    for cond, b in report["by_condition"].items():
        print(
            f"  {cond:10s} cases={b['queries_evaluated']:2d} "
            f"rel_doc_sec={b['relevant_in_sections']:3d}/{b['relevant_total']:3d} ({b['section_recall']:.3f}) "
            f"unv_rel={b['relevant_in_unverified_only']:2d} "
            f"irr_doc_sec={b['irrelevant_in_sections']:2d}/{b['irrelevant_total']:3d} ({b['off_sense_intrusion_rate']:.3f}) "
            f"irr_arch={b['irrelevant_auto_archived']:2d}"
        )
    print("\nBy Stratum (combined):")
    for stratum, b in report["by_stratum"].items():
        print(
            f"  {stratum:34s} cases={b['queries_evaluated']:2d} "
            f"rel_doc_sec={b['relevant_in_sections']:2d}/{b['relevant_total']:2d} ({b['section_recall']:.3f}) "
            f"unv_rel={b['relevant_in_unverified_only']:2d} "
            f"irr_doc_sec={b['irrelevant_in_sections']:2d}/{b['irrelevant_total']:2d} ({b['off_sense_intrusion_rate']:.3f}) "
            f"irr_arch={b['irrelevant_auto_archived']:2d}"
        )
    print("\nBy Genre (combined):")
    for genre, b in report["by_genre"].items():
        print(
            f"  {genre:20s} cases={b['queries_evaluated']:2d} "
            f"rel_doc_sec={b['relevant_in_sections']:2d}/{b['relevant_total']:2d} ({b['section_recall']:.3f}) "
            f"unv_rel={b['relevant_in_unverified_only']:2d} "
            f"irr_doc_sec={b['irrelevant_in_sections']:2d}/{b['irrelevant_total']:2d} ({b['off_sense_intrusion_rate']:.3f}) "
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
    _print_summary(report, quiet=args.quiet)
    if args.out is not None:
        write_json_atomic(args.out, report)
    inv = report["invariants"]
    return int(any(value != 0 for value in inv.values()))


if __name__ == "__main__":
    raise SystemExit(main())
