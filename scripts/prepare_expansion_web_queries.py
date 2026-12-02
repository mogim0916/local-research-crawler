"""Emit bounded single-domain collection queries from the approved source plan."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
plan = json.loads((ROOT / "docs/research/expansion/source-plan.json").read_text(encoding="utf-8"))
disciplines = {"university-01": "mathematics", "university-02": "computer_science",
               "university-03": "natural_sciences", "university-04": "education",
               "government-01": "social_sciences", "government-02": "computer_science",
               "government-03": "natural_sciences", "government-04": "education",
               "news-01": "natural_sciences", "news-02": "education",
               "news-03": "writing_language", "news-04": "computer_science"}
rows = []
for query in plan.get("channel_queries", []):
    key = query["id"].removeprefix("channel-").rsplit("-", 1)[0]
    for domain in query.get("preferred_domains", []):
        if domain in {"www.sec.gov", "data.sec.gov"}:
            continue  # SEC contact is configured separately, not guessed or reused.
        rows.append({"url": "https://" + domain + "/", "provider": "web",
                     "candidate_kind": "metadata_only", "source_channel": query["source_channel"],
                     "source_name": "Approved public-document collection topic query",
                     "query_id": query["id"] + ":" + domain,
                     "search_query": query["query"], "domains": [domain],
                     "category": query["source_channel"], "discipline": disciplines[key],
                     "metadata_max_results": 20, "discipline_assignment": "query_intent_pending_subject_review",
                     "test_mode": "public_document_collection_not_frozen_academic_benchmark",
                     "policy_note": query.get("body_policy", "Separate public-body acquisition obeys robots/access/size policies")})
path = ROOT / "data/research-expansion/incoming/generated-web-collection-queries.jsonl"
temporary = path.with_suffix(".tmp")
temporary.write_bytes(("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n").encode("utf-8"))
temporary.replace(path)
print(json.dumps({"queries": len(rows), "sec_queries_deferred_for_contact": True}))
