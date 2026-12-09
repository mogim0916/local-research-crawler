"""Offline multi-genre intent scale evaluation harness (60 queries / 240 docs).

Runs strictly offline using NetworkGuard against local synthetic fixtures and
isolated temporary SQLite archives. Designed to run identically across commits
via ``--src-dir`` (e.g. R6 3749614 vs R7 9a863ee) without conflating verified
``sections`` with ``unverified_excerpts``.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
import contextvars
import copy
from datetime import datetime, timezone
import hashlib
from html import escape as html_escape
import json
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
SECONDARY_ENGINES = frozenset(("met", "loc", "internetarchive"))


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
    parts = urlsplit(url)
    return (
        parts.scheme.lower(),
        parts.netloc.lower(),
        unquote(parts.path),
        tuple(sorted(parse_qsl(parts.query, keep_blank_values=True))),
    )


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


class NetworkGuard:
    def __init__(self) -> None:
        self.attempts: list[dict] = []
        self._originals: list[tuple[object, str, object]] = []

    def __enter__(self) -> NetworkGuard:
        def denied(*args, **kwargs):
            self.attempts.append(
                {
                    "operation": "socket_or_DNS",
                    "argument_type": type(args[0]).__name__ if args else None,
                }
            )
            raise RuntimeError("Offline evaluation prohibits network access")

        for owner, name in (
            (socket, "create_connection"),
            (socket, "getaddrinfo"),
            (socket.socket, "connect"),
            (socket.socket, "connect_ex"),
        ):
            self._originals.append((owner, name, getattr(owner, name)))
            setattr(owner, name, denied)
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
    def __init__(self, candidates: list[dict]) -> None:
        from local_crawler.network import FetchResult

        self._fetch_result_cls = FetchResult
        self.routes: dict[tuple, tuple[bytes, str, str]] = {}
        self.calls: list[str] = []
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
    rel_total = out["relevant_total"]
    irr_total = out["irrelevant_total"]
    mp_total = out["multi_provider_queries"]
    out["section_recall"] = round(out["relevant_in_sections"] / rel_total, 4) if rel_total else 0.0
    out["off_sense_intrusion_rate"] = round(out["irrelevant_in_sections"] / irr_total, 4) if irr_total else 0.0
    out["multi_provider_secondary_read_rate"] = (
        round(out["multi_provider_secondary_read"] / mp_total, 4) if mp_total else None
    )
    return out


def accumulate(bucket: dict, case_metrics: dict) -> None:
    for key in bucket:
        bucket[key] += case_metrics[key]


async def evaluate_case(query_spec: dict, condition: str, call_args: dict) -> dict:
    from local_crawler.config import Settings
    from local_crawler.heritage_api import MetCollection
    from local_crawler.primary_archive import InternetArchive
    from local_crawler.primary_sources import LibraryOfCongress
    from local_crawler.service import CrawlerService

    candidates = query_spec["candidates"]
    fetcher = FixtureFetcher(candidates)
    captures: list[dict] = []
    token = CAPTURES.set(captures)

    with tempfile.TemporaryDirectory(prefix="lrc-scale-") as tmp_dir:
        folder = Path(tmp_dir)
        service = CrawlerService(
            Settings(db_path=folder / "isolated.db", document_root=folder / "inbox", app_mcp="off", browser=False),
            fetcher=fetcher,
            allow_local_files=False,
        )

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

        async def met_search(_self, _query: str, **_kwargs) -> dict:
            return {"status": "ok", "results": copy.deepcopy(met_rows)}

        async def loc_search(_self, _query: str, **_kwargs) -> dict:
            return {"status": "ok", "results": copy.deepcopy(loc_rows)}

        async def ia_search(_self, _query: str, **_kwargs) -> dict:
            return {"status": "ok", "results": copy.deepcopy(ia_rows)}

        service.discovery.search = web_search
        orig_met = MetCollection.search
        orig_loc = LibraryOfCongress.search
        orig_ia = InternetArchive.search
        MetCollection.search = met_search
        LibraryOfCongress.search = loc_search
        InternetArchive.search = ia_search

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
            with sqlite3.connect(service.settings.db_path) as conn:
                archived_urls = {row[0] for row in conn.execute("SELECT url FROM archive_pages").fetchall()}
        finally:
            MetCollection.search = orig_met
            LibraryOfCongress.search = orig_loc
            InternetArchive.search = orig_ia
            CAPTURES.reset(token)
            await service.aclose()

    captured_by_url_sha = {
        (page["url"], sha256_text(page["markdown"])): page for page in captures
    }
    captured_by_url = {page["url"]: page for page in captures}

    sections = result.get("sections", [])
    excerpts = result.get("unverified_excerpts", [])
    pages = result.get("pages", [])

    section_urls = {row["url"] for row in sections}
    excerpt_urls = {row["url"] for row in excerpts}
    read_urls = {row["url"] for row in pages}

    offset_sha_errors = 0
    for item in [*sections, *excerpts]:
        url = item.get("url")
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
        if bool(page.get("archive_saved")) != (page.get("url") in archived_urls):
            archive_truthfulness_errors += 1
    for item in [*sections, *excerpts]:
        if bool(item.get("archive_saved")) != (item.get("url") in archived_urls):
            archive_truthfulness_errors += 1

    hard_constraint_leak_errors = 0
    for cand in candidates:
        if hard_constraint_for(cand, condition) and cand["url"] in (section_urls | excerpt_urls):
            hard_constraint_leak_errors += 1

    sources_requested = call_args.get("sources", ["web"])
    is_multi_provider = len(set(sources_requested)) > 1
    secondary_urls = {
        cand["url"] for cand in candidates if cand.get("source_engine", "web") in SECONDARY_ENGINES
    }
    secondary_read = int(is_multi_provider and bool(read_urls & secondary_urls))

    relevant_docs = [c for c in candidates if c["label"] == "relevant"]
    irrelevant_docs = [c for c in candidates if c["label"] == "irrelevant"]
    ambiguous_docs = [c for c in candidates if c["label"] == "ambiguous"]

    rel_in_sec = sum(c["url"] in section_urls for c in relevant_docs)
    rel_in_unv_only = sum(c["url"] not in section_urls and c["url"] in excerpt_urls for c in relevant_docs)
    rel_read = sum(c["url"] in read_urls for c in relevant_docs)

    irr_in_sec = sum(c["url"] in section_urls for c in irrelevant_docs)
    irr_in_unv = sum(c["url"] not in section_urls and c["url"] in excerpt_urls for c in irrelevant_docs)
    irr_archived = sum(c["url"] in archived_urls for c in irrelevant_docs)

    amb_in_sec = sum(c["url"] in section_urls for c in ambiguous_docs)
    amb_archived = sum(c["url"] in archived_urls for c in ambiguous_docs)

    metrics = {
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
    return {
        "id": query_spec["id"],
        "genre": query_spec["genre"],
        "stratum": query_spec["stratum"],
        "condition": condition,
        "query": query_spec["query"],
        "status": result.get("status"),
        "metrics": metrics,
        "section_urls": sorted(section_urls),
        "unverified_excerpt_urls": sorted(excerpt_urls),
        "read_urls": sorted(read_urls),
        "archived_urls": sorted(archived_urls),
    }


async def run_evaluation(
    *,
    spec_path: Path = DEFAULT_SPEC,
    src_dir: Path | None = None,
    genre: str | None = None,
    stratum: str | None = None,
) -> dict:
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

    pkg_dir = Path(local_crawler.__file__).resolve().parent
    src_id = source_identity(pkg_dir)
    spec = read_json(spec_path)
    spec_sha = sha256_bytes(spec_path.read_bytes())

    queries = spec["queries"]
    if genre:
        queries = [q for q in queries if q["genre"] == genre]
    if stratum:
        queries = [q for q in queries if q["stratum"] == stratum]

    original_page = DevDocs._page

    async def observed_page(instance, *values, **options):
        result = await original_page(instance, *values, **options)
        current = CAPTURES.get()
        if current is not None:
            current.append(copy.deepcopy(result[0]))
        return result

    overall = empty_bucket()
    by_condition: dict[str, dict] = defaultdict(empty_bucket)
    by_genre: dict[str, dict] = defaultdict(empty_bucket)
    by_stratum: dict[str, dict] = defaultdict(empty_bucket)
    by_condition_genre: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(empty_bucket))
    by_condition_stratum: dict[str, dict[str, dict]] = defaultdict(lambda: defaultdict(empty_bucket))
    case_records: list[dict] = []

    DevDocs._page = observed_page
    try:
        with NetworkGuard() as guard:
            for q in queries:
                conditions = [("default", q["default_args"])]
                if "host_hint_args" in q:
                    conditions.append(("host_hint", q["host_hint_args"]))
                for cond, call_args in conditions:
                    case = await evaluate_case(q, cond, call_args)
                    case_records.append(case)
                    m = case["metrics"]
                    accumulate(overall, m)
                    accumulate(by_condition[cond], m)
                    accumulate(by_genre[q["genre"]], m)
                    accumulate(by_stratum[q["stratum"]], m)
                    accumulate(by_condition_genre[cond][q["genre"]], m)
                    accumulate(by_condition_stratum[cond][q["stratum"]], m)
    finally:
        DevDocs._page = original_page

    network_attempts = len(guard.attempts)
    invariants = {
        "network_attempts": network_attempts,
        "offset_sha_errors": overall["offset_sha_errors"],
        "section_excerpt_overlap_errors": overall["section_excerpt_overlap_errors"],
        "archive_truthfulness_errors": overall["archive_truthfulness_errors"],
        "hard_constraint_leak_errors": overall["hard_constraint_leak_errors"],
    }
    return {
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
        "overall": finalize_bucket(overall),
        "by_condition": {k: finalize_bucket(v) for k, v in sorted(by_condition.items())},
        "by_genre": {k: finalize_bucket(v) for k, v in sorted(by_genre.items())},
        "by_stratum": {k: finalize_bucket(v) for k, v in sorted(by_stratum.items())},
        "by_condition_genre": {
            cond: {g: finalize_bucket(b) for g, b in sorted(groups.items())}
            for cond, groups in sorted(by_condition_genre.items())
        },
        "by_condition_stratum": {
            cond: {s: finalize_bucket(b) for s, b in sorted(groups.items())}
            for cond, groups in sorted(by_condition_stratum.items())
        },
        "cases": case_records,
    }


def _print_summary(report: dict, *, quiet: bool = False) -> None:
    ov = report["overall"]
    inv = report["invariants"]
    print(
        f"[{report['benchmark']}] source={report['source_bundle_sha256'][:12]} "
        f"cases={ov['queries_evaluated']} docs={ov['docs_total']} "
        f"section_recall={ov['relevant_in_sections']}/{ov['relevant_total']} ({ov['section_recall']:.3f}) "
        f"unverified_only_rel={ov['relevant_in_unverified_only']} "
        f"off_sense_intrusion={ov['irrelevant_in_sections']}/{ov['irrelevant_total']} ({ov['off_sense_intrusion_rate']:.3f}) "
        f"irr_archived={ov['irrelevant_auto_archived']} "
        f"mp_secondary={ov['multi_provider_secondary_read']}/{ov['multi_provider_queries']}"
    )
    print(f"Invariants: {json.dumps(inv, ensure_ascii=False)}")
    if quiet:
        return
    print("\nBy Condition:")
    for cond, b in report["by_condition"].items():
        print(
            f"  {cond:10s} cases={b['queries_evaluated']:2d} "
            f"recall={b['relevant_in_sections']:3d}/{b['relevant_total']:3d} ({b['section_recall']:.3f}) "
            f"unv_rel={b['relevant_in_unverified_only']:2d} "
            f"intrusion={b['irrelevant_in_sections']:2d}/{b['irrelevant_total']:3d} ({b['off_sense_intrusion_rate']:.3f}) "
            f"irr_arch={b['irrelevant_auto_archived']:2d}"
        )
    print("\nBy Stratum (combined):")
    for stratum, b in report["by_stratum"].items():
        print(
            f"  {stratum:34s} cases={b['queries_evaluated']:2d} "
            f"recall={b['relevant_in_sections']:2d}/{b['relevant_total']:2d} ({b['section_recall']:.3f}) "
            f"unv_rel={b['relevant_in_unverified_only']:2d} "
            f"intrusion={b['irrelevant_in_sections']:2d}/{b['irrelevant_total']:2d} ({b['off_sense_intrusion_rate']:.3f}) "
            f"irr_arch={b['irrelevant_auto_archived']:2d}"
        )
    print("\nBy Genre (combined):")
    for genre, b in report["by_genre"].items():
        print(
            f"  {genre:20s} cases={b['queries_evaluated']:2d} "
            f"recall={b['relevant_in_sections']:2d}/{b['relevant_total']:2d} ({b['section_recall']:.3f}) "
            f"unv_rel={b['relevant_in_unverified_only']:2d} "
            f"intrusion={b['irrelevant_in_sections']:2d}/{b['irrelevant_total']:2d} ({b['off_sense_intrusion_rate']:.3f}) "
            f"irr_arch={b['irrelevant_auto_archived']:2d}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, default=DEFAULT_SPEC)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--src-dir", type=Path, default=None)
    parser.add_argument("--genre", type=str, default=None)
    parser.add_argument("--stratum", type=str, default=None)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    report = asyncio.run(
        run_evaluation(
            spec_path=args.spec,
            src_dir=args.src_dir,
            genre=args.genre,
            stratum=args.stratum,
        )
    )
    _print_summary(report, quiet=args.quiet)
    if args.out is not None:
        write_json_atomic(args.out, report)
    inv = report["invariants"]
    return int(any(value != 0 for value in inv.values()))


if __name__ == "__main__":
    raise SystemExit(main())
