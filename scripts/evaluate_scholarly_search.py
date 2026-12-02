"""Run frozen reviewer queries centrally; save evidence, not automatic relevance grades.

One service owns provider pacing. Identifier lookups are a separate benchmark;
known-item identifiers are never added to topical queries. Re-running a run ID
resumes identical requests and refuses to overwrite changed requests or code.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import time

from local_crawler.config import Settings
from local_crawler.service import CrawlerService

ROOT = Path(__file__).resolve().parents[1]
REVIEWS = ROOT / "docs/research/expansion/reviews"
OUTPUT = ROOT / "docs/research/expansion/search-evaluation"
DISCIPLINES = ("psychology", "mathematics", "computer_science", "philosophy", "education",
               "natural_sciences", "social_sciences", "writing_language")


def sha(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def save(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def safe_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", value):
        raise ValueError("Benchmark IDs must be short filename-safe identifiers.")
    return value


def requests(plan, mode):
    if mode in {"topic", "both"}:
        for query in plan.get("queries", []):
            if not query.get("search_query"):
                raise ValueError("Each frozen topic query needs search_query.")
            params = {"query": query["search_query"], "limit": 10,
                      "discipline": query.get("discipline", "auto")}
            for field in ("sources", "year_from", "year_to", "open_access_only"):
                if field in query:
                    params[field] = query[field]
            yield "topic", safe_id(query["id"]), params, query
    if mode in {"lookup", "both"}:
        # One exact request per anchor, even when the plan lists several aliases.
        for item in plan.get("known_items", []):
            identifier = item.get("identifier")
            if not identifier:
                for kind in ("doi", "arxiv", "pmid", "pmcid"):
                    if item.get(kind):
                        identifier = f"{kind}:{item[kind]}"
                        break
            if identifier:
                yield "lookup", safe_id(item["id"]), {"identifier": identifier}, item


async def run(args):
    run_dir = OUTPUT / safe_id(args.run_id)
    source_files = [ROOT / "src/local_crawler" / name for name in
                    ("research.py", "scholarly.py", "metadata_cache.py", "network.py", "providers/pubmed.py",
                     "providers/crossref.py", "providers/openalex.py")]
    code_sha = sha(b"".join(p.relative_to(ROOT).as_posix().encode() + b"\0" + p.read_bytes()
                            for p in source_files))
    frozen_path = run_dir / "run.json"
    if frozen_path.exists():
        frozen = json.loads(frozen_path.read_text(encoding="utf-8"))
        if frozen["search_code_sha256"] != code_sha:
            raise ValueError("Search code changed; use a new --run-id to preserve earlier evidence.")
    else:
        save(frozen_path, {"run_id": args.run_id, "search_code_sha256": code_sha,
                          "started_at": datetime.now(timezone.utc).isoformat(),
                          "execution": "Centralized product service, no known-item query injection",
                          "model_relevance_reviewed": False})
    settings = Settings.from_env()
    service = CrawlerService(settings)
    completed = 0
    try:
        for discipline in args.disciplines or DISCIPLINES:
            plan_path = REVIEWS / f"{discipline}-plan.json"
            if not plan_path.exists():
                print(json.dumps({"discipline": discipline, "status": "plan_not_ready"}), flush=True)
                continue
            plan_bytes = plan_path.read_bytes()
            plan = json.loads(plan_bytes.decode("utf-8-sig"))
            snapshot = run_dir / discipline / "plan.json"
            if snapshot.exists():
                # Evaluation uses the saved frozen plan even if the author later
                # adds notes or a separate public-document benchmark arm.
                plan = json.loads(snapshot.read_text(encoding="utf-8"))
            else:
                save(snapshot, plan)
            plan_sha = sha(snapshot.read_bytes())
            for mode, item_id, params, case in requests(plan, args.mode):
                destination = run_dir / discipline / mode / f"{item_id}.json"
                if destination.exists():
                    prior = json.loads(destination.read_text(encoding="utf-8"))
                    if prior["request"] != params:
                        raise ValueError("A frozen request changed; create a new run ID.")
                    continue
                started = time.monotonic()
                captured_at = datetime.now(timezone.utc).isoformat()
                try:
                    value = (await service.search_literature(**params) if mode == "topic"
                             else await service.resolve_paper(**params))
                except Exception as exc:
                    value = {"status": "runner_error", "error_type": type(exc).__name__,
                             "error": str(exc), "results": []}
                record = {"run_id": args.run_id, "discipline": discipline, "mode": mode,
                          "id": item_id, "captured_at": captured_at,
                          "elapsed_seconds": round(time.monotonic() - started, 3),
                          "search_code_sha256": code_sha, "plan_sha256": plan_sha,
                          "request": params, "case": case, "response": value,
                          "full_text_read": False, "model_relevance_reviewed": False}
                save(destination, record)
                completed += 1
                print(json.dumps({"discipline": discipline, "mode": mode, "id": item_id,
                                  "status": value.get("status"), "results": len(value.get("results", [])),
                                  "elapsed_seconds": record["elapsed_seconds"]}), flush=True)
                if args.max_requests and completed >= args.max_requests:
                    return
    finally:
        await service.aclose()
        index = []
        for path in sorted(run_dir.glob("*/*/*.json")):
            value = json.loads(path.read_text(encoding="utf-8"))
            index.append({k: value[k] for k in ("discipline", "mode", "id", "captured_at")}
                         | {"path": str(path.relative_to(ROOT)), "sha256": sha(path.read_bytes()),
                            "status": value["response"].get("status"),
                            "result_count": len(value["response"].get("results", []))})
        save(run_dir / "manifest.json", {"run_id": args.run_id, "records": index,
                                         "full_text_read": False, "model_relevance_reviewed": False})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--mode", choices=["topic", "lookup", "both"], default="topic")
    parser.add_argument("--disciplines", nargs="+", choices=DISCIPLINES)
    parser.add_argument("--max-requests", type=int, default=0)
    asyncio.run(run(parser.parse_args()))
