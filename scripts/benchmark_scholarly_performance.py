"""Benchmark fixed, captured scholarly metadata and PMC XML without networking."""

from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import importlib.util
import json
import math
import statistics
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from local_crawler import jats, metadata_cache, pmc_fulltext, scholarly
from local_crawler.pmc_fulltext import extract_pmc_efetch, pmc_fulltext_url
from local_crawler.providers.pubmed import PubMedProviderError


ROOT = Path(__file__).resolve().parents[1]
EXPANSION = ROOT / "docs/research/expansion"
TOPIC_RUN = EXPANSION / "search-evaluation/topic-initial-20261130"
FROZEN_MODULE = ROOT / "data/research-expansion/run-code/20261130T114849Z/src/local_crawler/scholarly.py"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def timed_ms(operation, repetitions, count):
    wall, cpu = [], []
    for _ in range(repetitions):
        cpu_begin, wall_begin = time.process_time_ns(), time.perf_counter_ns()
        for _ in range(count):
            operation()
        wall.append((time.perf_counter_ns() - wall_begin) / (count * 1e6))
        cpu.append((time.process_time_ns() - cpu_begin) / (count * 1e6))
    return {"wall_ms_median": round(statistics.median(wall), 3),
            "cpu_ms_median": round(statistics.median(cpu), 3),
            "wall_ms_samples": [round(ms, 3) for ms in wall]}


def historical_latency(rows):
    latencies = sorted(row["elapsed_seconds"] for row in rows)
    provider_rows = [row for row in rows if "sources" in row["response"]]
    provider_latencies = sorted(row["elapsed_seconds"] for row in provider_rows)
    tail = [row for row in rows if row["elapsed_seconds"] >= 19]
    epmc_faults_in_tail = sum(any(source["source"] == "europepmc"
                                  and source.get("details", {}).get("code") == "network_error"
                                  for source in row["response"].get("sources", [])) for row in tail)
    return {"path": TOPIC_RUN.relative_to(ROOT).as_posix(), "cases": len(rows),
            "median_seconds": statistics.median(latencies),
            "cases_with_provider_status": len(provider_latencies),
            "provider_status_case_outcomes": dict(Counter(row["response"]["status"] for row in provider_rows)),
            "median_seconds_with_provider_status": statistics.median(provider_latencies),
            "runner_errors_before_provider_search": len(rows) - len(provider_latencies),
            "p95_seconds_nearest_rank": latencies[math.ceil(len(rows) * .95) - 1],
            "max_seconds": max(latencies), "cases_at_least_19_seconds": len(tail),
            "cases_at_least_19_seconds_with_europepmc_network_error": epmc_faults_in_tail}


def benchmark_related_work(rows, baseline):
    workload = [
        [{key: value for key, value in record.items() if key != "related_work"}
         for record in row["response"].get("results", []) if "identifier_aliases" in record]
        for row in rows
    ]
    workload = [records for records in workload if records]

    def output(annotate):
        records = copy.deepcopy(workload)
        pairs = [annotate(batch) for batch in records]
        return records, pairs

    before, after = output(baseline.annotate_related_work), output(scholarly.annotate_related_work)
    if before != after:
        raise RuntimeError("Related-work annotations or order changed on the fixed capture.")

    def measure(function):
        # Shallow per-record copies prevent mutation across rounds. The annotator
        # only writes a new related_work list to each top-level record.
        def once():
            for batch in workload:
                function([dict(record) for record in batch])
        return timed_ms(once, repetitions=5, count=20)

    old, new = measure(baseline.annotate_related_work), measure(scholarly.annotate_related_work)
    return {"batches": len(workload), "records": sum(map(len, workload)),
            "pair_count": sum(map(len, after[1])), "exact_record_and_pair_agreement": True,
            "before": old, "after": new,
            "wall_time_reduction_percent": round(100 * (1 - new["wall_ms_median"] / old["wall_ms_median"]), 1)}


def benchmark_parse():
    manifest = EXPANSION / "pmc-efetch-smoke.json"
    evidence_keys = ("title", "authors", "identifiers", "pmcid", "raw_sha256",
                     "full_text", "body_hash", "body_prose_hash", "markdown")
    results = []
    for row in read_json(manifest)["results"]:
        raw = (ROOT / row["raw_path"]).read_bytes()
        captured_page = ROOT / row["page_path"]
        if sha256(raw) != row["raw_sha256"] or sha256(captured_page.read_bytes()) != row["page_sha256"]:
            raise RuntimeError("PMC input or original page hash does not match its reference manifest.")
        url = pmc_fulltext_url(row["pmcid"])
        previous, current = read_json(captured_page), extract_pmc_efetch(raw, url)
        if not current.get("full_text") or current["pmcid"] != row["pmcid"]:
            raise RuntimeError("PMC replay lost the expected article identity or full-text body.")
        results.append({"pmcid": row["pmcid"], "raw_bytes": len(raw), "raw_sha256": sha256(raw),
                        "body_text_chars": current["body_text_chars"],
                        "captured_body_text_chars": previous["body_text_chars"],
                        "captured_field_equality": {key: previous.get(key) == current.get(key)
                                                    for key in evidence_keys},
                        **timed_ms(lambda: extract_pmc_efetch(raw, url), repetitions=5, count=50)})
    return {"scope": "In-memory raw XML replay through the current PMC parser. Excludes HTTP, archive I/O, and startup.",
            "input_manifest": manifest.relative_to(ROOT).as_posix(),
            "module_hashes": {Path(module.__file__).name: sha256(Path(module.__file__).read_bytes())
                              for module in (jats, pmc_fulltext)},
            "cases": results}


class ReplayProvider:
    def __init__(self, records, delay, error=None):
        self.records, self.delay, self.error = records, delay, error
        self.calls = 0

    async def search(self, query, **options):
        self.calls += 1
        await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return {"results": self.records, "warnings": []}


def comparable_response(result):
    timing_fields = {"cache_state", "cache_age_seconds", "elapsed_seconds", "attempted"}
    return {**result, "sources": [{key: value for key, value in source.items() if key not in timing_fields}
                                 for source in result["sources"]]}


async def benchmark_cache(rows, baseline):
    async def run(engine_type, case, sources, partial):
        records = case["response"]["results"]
        providers = {source: ReplayProvider([record for record in records if record["source_engine"] == source],
                                            .03) for source in sources}
        if partial:
            failure = next(source["details"] for source in case["response"]["sources"]
                           if source["source"] == "europepmc")
            # Replay the recorded failure at 1/100 of the historical 20s HTTP
            # timeout. This benchmark is never a live network timing claim.
            providers["europepmc"] = ReplayProvider([], .2, PubMedProviderError(
                "europepmc", failure["code"], status_code=failure["status_code"],
            ))
        search = engine_type(None, SimpleNamespace(), providers=providers)
        timings, calls, responses = [], [], []
        try:
            for _ in range(4):
                old_count = sum(provider.calls for provider in providers.values())
                begin = time.perf_counter_ns()
                result = await search.search(case["request"]["query"], sources=list(providers), limit=10)
                timings.append((time.perf_counter_ns() - begin) / 1e6)
                calls.append(sum(provider.calls for provider in providers.values()) - old_count)
                responses.append(result)
        finally:
            if callable(getattr(search, "aclose", None)):
                await search.aclose()
        return {"cold_ms": round(timings[0], 3),
                "repeat_ms_median": round(statistics.median(timings[1:]), 3),
                "provider_calls_per_request": calls,
                "source_history": [[{key: status[key] for key in ("source", "status", "cache_state") if key in status}
                                    for status in response["sources"]] for response in responses]}, responses

    by_id = {row["id"]: row for row in rows}
    results = []
    for query_id, partial in (("PSY-T01", False), ("MATH-Q11", True)):
        case = by_id[query_id]
        old, old_responses = await run(baseline.ScholarlySearch, case, ("crossref", "openalex"), partial)
        new, new_responses = await run(scholarly.ScholarlySearch, case, ("crossref", "openalex"), partial)
        if list(map(comparable_response, old_responses)) != list(map(comparable_response, new_responses)):
            raise RuntimeError("Cache benchmark changed search evidence or provider outcomes.")
        results.append({"case": query_id, "workload": "partial_failure" if partial else "all_success",
                        "equal_results_and_source_outcomes": True, "before": old, "after": new})
    return {"scope": "Offline replay of captured returned metadata and one recorded Europe PMC failure. "
                     "Provider delays are controlled at 30ms/200ms to exercise the fast/slow paths. "
                     "Reported timing is local and excludes real network conditions.", "cases": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path,
                        default=EXPANSION / "optimization/performance-results.json")
    args = parser.parse_args()
    spec = importlib.util.spec_from_file_location("local_crawler._frozen_scholarly_benchmark", FROZEN_MODULE)
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    rows = [read_json(path) for path in sorted(TOPIC_RUN.glob("*/topic/*.json"))]
    results = {"measured_at": datetime.now(timezone.utc).isoformat(),
               "baseline_module_sha256": sha256(FROZEN_MODULE.read_bytes()),
               "candidate_module_sha256": sha256(Path(scholarly.__file__).read_bytes()),
               "metadata_cache_sha256": sha256(Path(metadata_cache.__file__).read_bytes()),
               "historical_live_latency": historical_latency(rows),
               "related_work_assembly": benchmark_related_work(rows, baseline),
               "pmc_parse_replay": benchmark_parse(),
               "repeated_search_replay": asyncio.run(benchmark_cache(rows, baseline))}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
