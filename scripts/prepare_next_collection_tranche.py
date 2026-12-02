"""Create queue-external, bounded acquisition drafts from pinned source proposals.

No State construction, network requests, checkpoint mutation or activation.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from local_crawler.network import normalize_url, url_in_scope
from local_crawler.pmc_fulltext import pmc_fulltext_url
from local_crawler.providers.crossref import canonical_doi


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines() if line.strip()]


def main():
    proposals = ROOT / "docs/research/expansion/proposals"
    pool = proposals / "diverse-metadata-candidates-20261201.jsonl"
    writing = proposals / "writing-final-excelsior-uvu-primary-20261201.jsonl"
    assert sha(pool) == "2491527c245654bf45c899dea8f8f93d6a9eef547405f53d8f638cd484fbcef7"
    assert sha(writing) == "25adc6c9185e502825ecc36c4e1f947e2bde89c19129df68fb0f2303f3347502"
    out = proposals / "next-bounded-tranche262-DRAFT-20261201"
    out.mkdir(exist_ok=False)
    db = sqlite3.connect((ROOT / "data/research-expansion/checkpoint.sqlite").as_uri() + "?mode=ro", uri=True)
    tasks = {normalize_url(u): s for u, s in db.execute("SELECT url,status FROM tasks")}
    identities = {(k, v) for k, v in db.execute("SELECT kind,value FROM identities")}
    pilot20 = {x["url"] for x in read_lines(proposals / "writing195-initial20-DRAFT-20261201.jsonl")}
    probes = {
        "https://owl.excelsior.edu/writing-process/introductions-and-conclusions/introductions-strategies/",
        "https://www.uvu.edu/writingcenter/handouts/prewriting-and-outlining.html",
        "https://www.uvu.edu/writingcenter/handouts/incorporating-sources.html",
    }
    selected, excluded, seen = [], [], set()

    def add(candidate, origin):
        url = normalize_url(candidate["url"])
        reason = None
        if url in tasks:
            reason = "existing_task_any_status:" + tasks[url]
        elif url in seen:
            reason = "same_tranche_url"
        doi = candidate.get("doi")
        if doi:
            doi = canonical_doi(doi)
            candidate["doi"] = doi
            if ("doi", doi) in identities:
                reason = "existing_doi_identity"
        if reason:
            excluded.append({"url": url, "source": origin, "reason": reason})
            return
        candidate["url"] = url
        assert candidate.get("max_depth") == 0
        assert any(url_in_scope(url, s) for s in candidate["scopes"])
        assert any(url.startswith(s) for s in candidate["body_url_prefixes"])
        assert any(re.search(p, urlsplit(url).path) for p in candidate["allowed_body_url_patterns"])
        seen.add(url)
        selected.append(candidate)

    for record in read_lines(pool):
        urls = record["observed_body_urls"]
        if not urls:
            excluded.append({"metadata_id": record["id"], "reason": "no_confirmed_body_href_wrapper_or_metadata_only"})
            continue
        provider = record["discovery_provider"]
        observed_url = urls[0]
        url = observed_url
        identifiers = record.get("identifiers") or {}
        route = "literal_observed_body_href"
        if provider == "europepmc":
            url = pmc_fulltext_url(identifiers["pmcid"])
            route = "production_fixed_official_PMC_EFetch_from_observed_OA_PM CID; not_literal_deposited_API_href"
        document_type = "jats_xml" if provider == "europepmc" else "pdf" if urlsplit(url).path.lower().endswith(".pdf") or provider == "arxiv" else "html"
        c = {
            "url": url, "discipline": record["discipline_proposed"],
            "provider": provider, "discovery_provider": provider,
            "source_name": record["title"], "expected_title": record["title"],
            "source_channel": record["source_channel"], "publisher": record.get("publisher"),
            "candidate_kind": "fulltext", "document_type": document_type,
            "identifiers": identifiers, "doi": identifiers.get("doi"),
            "max_depth": 0, "max_documents": 40 if provider == "mit_ocw" else 1,
            "scopes": [url], "body_url_prefixes": [url],
            "allowed_body_url_patterns": ["^" + re.escape(urlsplit(url).path) + "$"],
            "discovery_only": False, "count_as_main_text": True,
            "metadata_path": record["source_record"]["path"],
            "source_proposal_record": {"path": str(pool.relative_to(ROOT)), "sha256": sha(pool), "record_id": record["id"], "source_record": record["source_record"]},
            "observed_body_urls": urls, "acquisition_route_provenance": route,
            "access_evidence": record["access_evidence"], "work_unit": record["work_unit"],
            "learner_alignment": "robustness_test_only", "personal_visit_or_enrollment_asserted": False,
            "quality_verified": False, "body_access_verified": False,
            "source_family_proposed": record.get("source_family"),
            "caps": record["caps"], "activation": "DRAFT_ONLY_ROOT_GO_REQUIRED",
        }
        if provider == "mit_ocw":
            c.update(course_id=record["course_id"], course_max_documents=40, seed_url=record["official_metadata_url"], work_id="mit_ocw:" + record["course_id"] + ":" + urlsplit(record["official_metadata_url"]).path.rstrip("/").split("/")[-1])
        elif provider == "arxiv":
            c.update(work_id="arxiv:" + identifiers["arxiv_base"], related_publication_doi=identifiers.get("related_publication_doi"), seed_url=observed_url)
        elif provider == "europepmc":
            c.update(work_id=identifiers["pmcid"], seed_url=url)
        else:
            c.update(work_id="sep:" + urlsplit(url).path, seed_url=url, source_total_budget_key="stanford_sep_selected_entries", source_total_max_documents=150)
        add(c, record["id"])

    for record in read_lines(writing):
        url = record["url"]
        if url in pilot20 or "/grammar-essentials/" in url or url in probes:
            excluded.append({"url": url, "source": "writing195", "reason": "pilot20_completed" if url in pilot20 else "grammar_print_UI_or_placeholder_risk" if "/grammar-essentials/" in url else "already_saved_access_probe_do_not_redownload"})
            continue
        candidate = dict(record)
        candidate.update(activation="DRAFT_ONLY_ROOT_GO_REQUIRED", source_proposal_record={"path": str(writing.relative_to(ROOT)), "sha256": sha(writing)}, quality_verified=False)
        add(candidate, "writing195_remaining_static")

    mapping = [{"capture_id": "exp-" + hashlib.sha256(x["url"].encode("utf8")).hexdigest()[:20], "url": x["url"], "discipline": x["discipline"], "provider": x["provider"], "work_id": x.get("work_id"), "course_id": x.get("course_id")} for x in selected]
    assert len(mapping) == len({x["capture_id"] for x in mapping})
    paths = {}
    for name, value, jsonl in (("incoming-DRAFT.jsonl", selected, True), ("capture-id-URL-mapping.json", mapping, False), ("run-allowlist-DRAFT.json", {"schema_version": "bounded-run-allowlist-1", "capture_ids": [x["capture_id"] for x in mapping]}, False), ("excluded-or-unresolved.json", excluded, False)):
        p = out / name
        p.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in value) if jsonl else json.dumps(value, ensure_ascii=False, indent=2), encoding="utf8")
        paths[name] = {"path": str(p.relative_to(ROOT)), "sha256": sha(p)}
    report = {"at": datetime.now(timezone.utc).isoformat(), "status": "DRAFT_ONLY_NO_QUEUE_OR_PROCESS_ACTIVATION", "selected_candidates": len(selected), "by_provider": dict(Counter(x["provider"] for x in selected)), "by_discipline": dict(Counter(x["discipline"] for x in selected)), "by_document_type": dict(Counter(x["document_type"] for x in selected)), "excluded_or_unresolved": len(excluded), "input_known_task_urls": len(tasks), "input_identity_keys": len(identities), "all_selected_URLs_not_existing_tasks": True, "all_failed_statuses_preserved": True, "max_depth": 0, "new_body_success_claims": 0, "old120_reused_or_reset": False, "queue_DB_writes": 0, "metadata_HTTP_or_body_HTTP": 0, "artifacts": paths, "runtime_requirements": ["Root final source freeze plus independently reviewed bounded-run allowlist patch applied", "After root authorizes intake, atomically ingest only this artifact and prove each allowed ID resolves to one task before launch", "Use --run-allowlist PATH SHA; disable expansion outside exact IDs even automatic government hold revalidation", "DATA20e9/minimumfree10e9 guards; current final pilot DATA13.998GB/free23.181GB; canonical restage peak separately reserved", "Fresh body robots/rate/size rights/quality/partiallesson checks required; no parser gates weakened", "Publisher/institution family aliases remain conservative and Stanford/MIT aggregate headroom verified before GO; no new family per record"], "command_DRAFT_not_executed": ".venv/Scripts/python.exe -X utf8 scripts/collect_expansion_corpus.py --run-seconds 5400 --idle-seconds 180 --run-allowlist " + paths["run-allowlist-DRAFT.json"]["path"] + " " + paths["run-allowlist-DRAFT.json"]["sha256"]}
    p = out / "report.json"
    p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    print(json.dumps({"report": str(p.relative_to(ROOT)), "sha256": sha(p), "selected": len(selected), "by_provider": report["by_provider"], "by_discipline": report["by_discipline"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
