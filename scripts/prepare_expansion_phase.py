"""Queue verified official alternative body URLs and collection-only queries.

Run only while the collector is stopped. No network requests or v1 writes.
"""
import json

from collect_expansion_corpus import DATA, DOCS, State, now
from local_crawler.pmc_fulltext import pmc_fulltext_url

state = State()
alternatives = []
for task in state.db.execute("SELECT * FROM tasks WHERE url LIKE 'https://www.ebi.ac.uk/europepmc/webservices/rest/PMC%/fullTextXML'").fetchall():
    if task["raw_meta"]:
        continue  # complete raw has priority for an offline replay
    candidate = json.loads(task["payload"])
    pmcid = candidate.get("identifiers", {}).get("pmcid") or task["url"].split("/")[-2]
    candidate.update(url=pmc_fulltext_url(pmcid), document_type="jats_xml", alternative_of=task["url"],
                     work_id="pmcid:" + pmcid.upper(),
                     policy_note="Verified official single-article PMC EFetch API; production endpoint helper and shared NCBI gate; original EuropePMC failures preserved")
    state.enqueue(candidate)
    alternatives.append({"original_url": task["url"], "alternative_url": candidate["url"], "work_id": candidate["work_id"]})
    if task["status"] == "queued":
        state.db.execute("UPDATE tasks SET status='alternative_queued' WHERE url=?", (task["url"],))
state.db.commit()
plan = json.loads((DOCS / "source-plan.json").read_text(encoding="utf-8"))
queries = []
for query in plan.get("queries", []):
    for provider_name in ("hal", "europe_pmc", "arxiv", "openalex", "crossref"):
        parameters = query.get("provider_queries", {}).get(provider_name)
        if not parameters:
            continue
        provider_query = (parameters.get("q") or parameters.get("query") or parameters.get("search_query")
                          or parameters.get("search") or parameters.get("query.bibliographic")
                          or query.get("search_text", query["english_reformulation"]))
        queries.append({"url": "https://api.archives-ouvertes.fr/search/", "provider": provider_name,
                        "candidate_kind": "metadata_only", "discipline": query["discipline"],
                        "query_id": query["id"], "search_query": provider_query,
                        "original_collection_query": query.get("search_text"),
                        "execution_stage": "reviewed_official_api_v1" if provider_name == "hal" else "expanded_collection_v1",
                        "api_params": parameters, "metadata_max_results": query.get("metadata_record_limit", 250),
                        "source_channel": "academic", "source_name": "Approved academic collection metadata",
                        "test_mode": "collection_topic_discovery_not_frozen_benchmark",
                        "policy_note": "Verified fixed API helper only; file URLs separately fetched with ordinary robots; metadata/access candidates do not count as full text"})
government_topics = [
    ("education", "learning education evaluation"), ("social_sciences", "poverty inequality labor"),
    ("natural_sciences", "climate energy environment"), ("computer_science", "digital technology artificial intelligence"),
    ("education", "school access student outcomes"), ("social_sciences", "public health infrastructure development"),
    ("natural_sciences", "water agriculture biodiversity"), ("social_sciences", "risk governance public policy"),
]
for provider_name in ("worldbank", "federalregister"):
    for index, (discipline, terms) in enumerate(government_topics, 1):
        queries.append({"url": "https://search.worldbank.org/", "provider": provider_name,
                        "candidate_kind": "metadata_only", "discipline": discipline,
                        "query_id": f"collection-government-{provider_name}-{index:02}",
                        "search_query": terms, "metadata_max_results": 200, "source_channel": "government",
                        "source_name": "Official public-document metadata collection",
                        "test_mode": "public_document_collection_not_frozen_academic_benchmark",
                        "execution_stage": "official_public_api_v1",
                        "policy_note": "Official fixed metadata API; only full report/notice bodies count after separate ordinary acquisition; no peer-review implication"})
path = DATA / "incoming/generated-reviewed-official-api-queries.jsonl"
path.write_bytes(("\n".join(json.dumps(q, ensure_ascii=False) for q in queries) + "\n").encode())
state.ingest()
state.export()
notice = {"prepared_at": now(), "alternative_count": len(alternatives), "alternatives": alternatives,
          "collection_query_count": len(queries), "network_requests": 0,
          "note": "Original attempts are preserved; no DOI/work identity is reserved until an eligible body exists."}
(DOCS / "official-api-alternative-phase-v2.json").write_text(json.dumps(notice, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"alternatives": len(alternatives), "collection_queries": len(queries)}))
