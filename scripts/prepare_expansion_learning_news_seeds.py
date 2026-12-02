"""Reuse already captured approved bodies as bounded one-hop collection seeds.

Run after the collector stops; originals are not fetched again or modified.
"""
import json

from collect_expansion_corpus import DATA, State

state = State()
rows = []
for path in sorted((DATA / "incoming").glob("source-plan-*.jsonl")):
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        candidate = json.loads(line)
        url = candidate.get("url", "")
        spec = None
        if url.startswith("https://www.propublica.org/article/"):
            spec = (["https://www.propublica.org/article/"], r"https://www\.propublica\.org/article/[^/?#]+/?$", 120)
        elif url.startswith("https://theconversation.com/"):
            spec = (["https://theconversation.com/"], r"https://theconversation\.com/[^/?#]+-\d{4,}/?$", 120)
        elif url.startswith("https://www.sapiens.org/"):
            spec = (["https://www.sapiens.org/"], r"https://www\.sapiens\.org/(?:archaeology|biology|culture|language|anthropology)/[^/?#]+/?$", 100)
        elif url.startswith("https://cs50.harvard.edu/x/2026/notes/"):
            spec = (["https://cs50.harvard.edu/x/2026/notes/"], r"https://cs50\.harvard\.edu/x/2026/notes/\d+/?$", 20)
        elif url.startswith("https://online.stat.psu.edu/stat501/"):
            spec = (["https://online.stat.psu.edu/stat501/"], r"https://online\.stat\.psu\.edu/stat501/Lesson\d+\.html", 20)
        if spec:
            scopes, pattern, limit = spec
            seed = dict(candidate, candidate_kind="seed", scopes=scopes, url_pattern=pattern,
                        max_documents=limit, max_depth=1, seed_url=url,
                        policy_note=candidate.get("policy_note", "") + " Bounded one-hop observed-link expansion; no original re-fetch, index/body distinction retained.")
            state.enqueue(seed)
            rows.append(seed)
state.db.commit()
path = DATA / "incoming/generated-bounded-learning-news-seeds.jsonl"
path.write_bytes(("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n").encode("utf-8"))
state.export()
print(json.dumps({"seed_specs": len(rows), "network_requests": 0,
                  "queue": dict(state.db.execute("SELECT status,count(*) FROM tasks GROUP BY status").fetchall())}))
