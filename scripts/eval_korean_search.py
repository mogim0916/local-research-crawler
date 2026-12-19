"""Score local Lite search snapshots from DIR (one <id>.json per call).

Reports host matches only. The benchmark is pinned, responses are checked for
consistency but their provenance and the relevance of pages are not verified.
"""

import argparse
import asyncio
import hashlib
import ipaddress
import json
import re
import stat
from collections import Counter
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path
from urllib.parse import urlsplit

from local_crawler.discovery import _PROVIDER_OUTCOMES, WebDiscovery, normalize_domains
from local_crawler.network import _is_public, normalize_url

BENCHMARKS = Path(__file__).resolve().parents[1] / "docs" / "benchmarks"
HASHES = {
    "v1": "bbaefcaec4bac8fae947158aa32c0e7c7af2ec6ad311739b55c321c632a6c9da",
    "v2": "2ac821ed812aaf7ddd70751815b4c2b8410e8ee33c7a2f8dd5ea2ea4415cd733",
    "v3": "03906d9d9d84a1c25a4782f8ef42f434ed2ee0aa6c8527fea6ecd11ebabecc0b",
    "v4": "412fcf14f04f82097560dcff15cf877709dcacb0acaea023aa7515bfe8568b9b",
}
LOSSES = ("invalid", "relative_url", "domain_filtered", "duplicate")


def require(condition):
    if not condition:
        raise ValueError("Inconsistent snapshot")


def unique_keys(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def checked_path(path, directory=False):
    info = path.lstat()
    require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    if directory:
        require(stat.S_ISDIR(info.st_mode))
    else:
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 2**20)


def check_directory(path):
    require(".." not in path.parts and not path.drive.startswith("\\\\"))
    absolute = path.absolute()
    for parent in [*reversed(absolute.parents), absolute]:
        checked_path(parent, directory=True)


def load_suite(suite):
    expected = HASHES[suite]
    check_directory(BENCHMARKS)
    path = BENCHMARKS / f"korean-search-{suite}.json"
    checked_path(path)
    data = path.read_bytes().replace(b"\r\n", b"\n")
    require(hashlib.sha256(data).hexdigest() == expected)
    cases = json.loads(data, object_pairs_hook=unique_keys)
    require(len({case["id"].lower() for case in cases}) == len(cases))
    require(len({case["query"] for case in cases}) == len(cases))
    for case in cases:
        require(re.fullmatch(r"[A-Za-z0-9_-]+", case["id"]))
        require(case["domains"] and normalize_domains(case["domains"]) == case["domains"])
    return cases


async def collect(suite, directory):
    """Opt-in, one pass of the pinned public queries. No .env, API keys, DB or page fetches."""
    cases = load_suite(suite)
    check_directory(directory.parent)
    directory.mkdir(mode=0o700, exist_ok=False)
    check_directory(directory)
    discovery = WebDiscovery(None, profile="lite", ddgs_search="on", searxng_url="", openai_provider=None)
    try:
        require(discovery._providers() == ["ddgs"])
        for index, case in enumerate(cases):
            if index:
                await asyncio.sleep(4)
            started = datetime.now(timezone.utc).isoformat()
            result = await discovery.search(case["query"], limit=5)
            snapshot = {"started_utc": started, "ddgs_version": version("ddgs"),
                        "limit": 5, "result": result}
            with (directory / (case["id"] + ".json")).open("x", encoding="utf-8") as stream:
                json.dump(snapshot, stream, ensure_ascii=False, indent=2)
            # DDGS may fold an upstream refusal into "No results found".
            # Only a successful lookup or a confirmed empty response can continue.
            if (not result["attempts"] or any(row["outcome"] not in {"ok", "empty"}
                                             for row in result["attempts"])):
                break
    finally:
        await discovery.aclose()


def candidate_host(value, seen):
    require(isinstance(value, str) and not re.search(r"[\s\\]", value))
    url = normalize_url(value)
    require(url not in seen)
    seen.add(url)
    host = urlsplit(url).hostname
    require(not host.endswith(".."))
    host = host.removesuffix(".")
    require(not host.endswith((".localhost", ".local", ".internal", ".home.arpa")))
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return normalize_domains([host])[0]
    require(_is_public(str(address)))
    return str(address)


def score_case(case, snapshot):
    query = case["query"]
    require(snapshot.get("query", query) == query and snapshot.get("limit", 5) == 5)
    result = snapshot.get("result", snapshot)
    require(result["query"] == result["effective_query"] == query)
    require(result["requested_domains"] == [] and result["category"] == "all")
    require(result["metadata_only"] is True and result.get("limit", 5) == 5)
    results = result["results"]
    attempts = result["attempts"]
    require(isinstance(results, list) and len(results) <= 5)
    require(isinstance(attempts, list) and len(attempts) <= 2)
    outcomes = []
    losses = Counter(dict.fromkeys(LOSSES, 0))
    accepted = 0
    for attempt in attempts:
        require(not outcomes or outcomes == ["network_error"])
        require(attempt["provider"] == "ddgs" and attempt["effective_query"] == query)
        outcome = attempt["outcome"]
        require(outcome in _PROVIDER_OUTCOMES)
        outcomes.append(outcome)
        count = attempt["result_count"]
        require(type(count) is int and 0 <= count <= 60 and (count > 0) == (outcome == "ok"))
        accepted += count
        if outcome in ("ok", "empty"):
            require(attempt["request_dispatched"] is True and "candidate_counts" in attempt)
        if "candidate_counts" in attempt:
            counts = attempt["candidate_counts"]
            require(
                all(type(counts[k]) is int and 0 <= counts[k] <= 60 for k in (*LOSSES, "examined"))
            )
            require(count + sum(counts[k] for k in LOSSES) == counts["examined"])
            losses.update({k: counts[k] for k in LOSSES})

    require(len(results) == min(accepted, 5))
    status = result["status"]
    if results:
        require(status == "ok" and result["source_engine"] == "ddgs")
        require(result["completeness"] == ("complete" if outcomes == ["ok"] else "partial"))
    elif outcomes == ["empty"]:
        require(status == "no_results")
    else:
        require(status == "error" or (not outcomes and status == "unconfigured"))

    seen = set()
    first = None
    for rank, row in enumerate(results, 1):
        require(row["source_engine"] == "ddgs" and row["content_read"] is False)
        host = candidate_host(row["url"], seen)
        if first is None and any(host == d or host.endswith("." + d) for d in case["domains"]):
            first = rank
    return dict(
        status=status, outcomes=outcomes, candidates=len(results), first_rank=first, **losses
    )


def evaluate(suite, directory):
    cases = load_suite(suite)
    check_directory(directory)
    rows = []
    for case in cases:
        path = directory / (case["id"] + ".json")
        try:
            checked_path(path)
            snapshot = json.loads(
                path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys
            )
            row = score_case(case, snapshot)
        except FileNotFoundError:
            row = {"status": "missing"}
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            row = {"status": "invalid_snapshot"}
        rows.append(dict(id=case["id"], **row))
    return {
        "suite": suite,
        "sha256": HASHES[suite],
        "total": len(rows),
        "statuses": Counter(row["status"] for row in rows),
        "with_candidates": sum(bool(row.get("candidates")) for row in rows),
        "target_hits": sum(bool(row.get("first_rank")) for row in rows),
        "rows": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=HASHES, required=True)
    parser.add_argument("--live", action="store_true", help=(
        "Send this suite's fixed public queries to DDGS, saving untrusted search metadata "
        "in a new local directory. Without this switch no requests are made."
    ))
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        if args.live:
            asyncio.run(collect(args.suite, args.directory))
        report = evaluate(args.suite, args.directory)
    except FileExistsError:
        parser.error("--live requires a new output directory.")
    except (ValueError, OSError):
        parser.error("Check the pinned suite and local snapshot directory.")
    print(json.dumps(report, indent=2))
    if report["statuses"]["invalid_snapshot"] or report["statuses"]["missing"]:
        raise SystemExit(1)
