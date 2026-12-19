"""Check single-passage evidence on fixed, synthetic, direct-URL tasks, without providers."""

import argparse
import asyncio
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from pydantic_core import to_json

from local_crawler.config import Settings
from local_crawler.network import SafeFetcher
from local_crawler.service import CrawlerService

BENCHMARKS = Path(__file__).resolve().parents[1] / "docs/benchmarks"
HOST = "read-only.example.org"
FINGERPRINTS = {
    "v1": "f3c4b9ca8d24a80ce886ec85e7d509d0c0ea2ce2ba8db5e4a951bee6dbd46a21",
    "v2": "cab5af157620bfde4e37a6ff29cdc4545d830acbd8ef86de7093b4955055dc9e",
}


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def table_delivery(need, full, section):
    """Additional check for the fixtures' single, simple pipe tables only.

    Each need lists the row name, then column names, then their respective values.
    Check positions independently of the original substring score.
    """
    n = len(need) // 2
    require(n and len(need) == 2*n + 1, "unexpected table expectation")
    label, columns, values = need[0], need[1:n+1], need[n+1:]
    lines = []
    offset = 0
    for raw in full.splitlines(keepends=True):
        line = raw.rstrip()
        if line.startswith("|") and line.endswith("|"):
            cells = [s.strip() for s in line[1:-1].split("|")]
            lines.append((offset, line, cells))
        offset += len(raw)
    if not lines or any(lines[0][2].count(col) != 1 for col in columns):
        return None
    head, header, names = lines[0]
    rows = [(pos, line, cells) for pos, line, cells in lines[2:] if cells[0] == label]
    if len(rows) != 1:
        return None
    start, row, cells = rows[0]
    indices = [names.index(col) for col in columns]
    if len(names) != len(cells) or [cells[i] for i in indices] != values:
        return None
    a, b = section["char_range"]
    if a <= head and b >= start + len(row):
        return "table"
    evidence = section.get("table_evidence", {})
    if n != 1 or section["text"] != values[0] or not start <= a < b <= start + len(row):
        return None
    if row[:a-start].count("|") != indices[0] + 1:
        return None
    labels = evidence.get("context", [])

    def attached(kind, text, base, line, index):
        for item in labels:
            x, y = item["char_range"]
            if (item["kind"] == kind and item.get("text") == text and base <= x < y <= base + len(line)
                    and line[:x-base].count("|") == index + 1):
                return True
        return False

    if (attached("row_label_cell", label, start, row, 0)
            and attached("header_cell", columns[0], head, header, indices[0])):
        return "cell"
    return None


def check_result(svc, case, cap, url, result):
    """Score only text delivered at one source location, including exact table labels."""
    ident = case["id"]
    compact = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    require(max(len(compact.encode()), len(to_json(result))) <= 48 * 1024, f"{ident}: over budget")
    pages = result["pages"]
    scores = {"id": ident, "kind": case["kind"], "cap": cap, "status": result["status"]}
    if not pages:
        return scores | {"read": False, "matched": False, "first_clean": False, "reopened": 0,
                         "eligible": 0, "deferred": False}
    require(len(pages) == 1 and pages[0]["url"] == url, f"{ident}: unexpected source")
    page = pages[0]
    full = svc.read_archive(**page["read_archive_hint"])["markdown"]
    require(page["raw_sha256"] == digest(case["html"]), f"{ident}: source changed")
    require(page["content_sha256"] == digest(full), f"{ident}: extraction changed")
    hits, clean, eligible, deferred = [], [], 0, 0
    for row in result["sections"]:
        a, b = row["char_range"]
        require(0 <= a < b <= len(full) and b - a <= cap, f"{ident}: bad range")
        require(row["url"] == url and row["text"] == full[a:b], f"{ident}: wrong passage")
        hint = row["read_archive_hint"]
        reread = svc.read_archive(**hint)
        require(hint["expected_content_sha256"] == page["content_sha256"] == row["content_sha256"]
                and reread["offset"] == a and reread["markdown"][:b-a] == row["text"],
                f"{ident}: reread mismatch")
        fragments = [row["text"]]
        for label in row.get("table_evidence", {}).get("context", []):
            p, q = label["char_range"]
            require(0 <= p < q <= len(full) and digest(full[p:q]) == label["text_sha256"],
                    f"{ident}: context changed")
            if "text" in label:
                require(label["text"] == full[p:q], f"{ident}: wrong context")
                fragments.append(label["text"])
        excerpt = "\n".join(fragments)
        allowed = row.get("quote_eligible", True) and not row.get("navigation_only")
        eligible += int(allowed)
        if allowed and case["kind"] == "table" and not scores.get("table_delivery"):
            scores["table_delivery"] = table_delivery(case["need"], full, row)
        if not allowed and row.get("quote_omission_reason") == "incomplete_sentence":
            i, j = row["sentence_char_range"]
            require(0 <= i < j <= len(full) and i < b and j > a, f"{ident}: wrong sentence")
            window = svc.read_archive(url=url, offset=i, max_chars=max(100, j-i),
                                      expected_content_sha256=row["content_sha256"])
            require(window["markdown"][:j-i] == full[i:j], f"{ident}: wrong context window")
            deferred += int(all(term in full[i:j] for term in case["need"]))
        hit = allowed and bool(case["need"]) and all(term in excerpt for term in case["need"])
        hits.append(hit)
        clean.append(hit and not any(term in excerpt for term in case["avoid"]))
    negative = case["kind"] == "negative"
    return scores | {
        "read": True, "eligible": eligible, "reopened": len(hits), "deferred": bool(deferred),
        "matched": not eligible if negative else any(hits),
        "first_clean": not eligible if negative else bool(clean and clean[0]),
    }


async def evaluate(folder, cases, cap):
    routes = {"/" + case["id"]: case["html"].encode() for case in cases}

    async def resolve(host, _port):
        require(host == HOST, "unexpected host")
        return ["93.184.216.34"]

    def respond(request):
        require(request.headers["Host"] == HOST, "unexpected request")
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, content=routes[request.url.path],
                              headers={"content-type": "text/html; charset=utf-8"})

    cfg = Settings(db_path=folder / f"read-{cap}.db", document_root=folder / "inbox",
                   decisions_api="off", openai_web_search="off", ddgs_search="off")
    rows = []
    async with httpx.MockTransport(respond) as transport:
        fetcher = SafeFetcher(interval=0, transport=transport, resolver=resolve)
        service = CrawlerService(cfg, fetcher=fetcher, allow_local_files=False)
        try:
            for case in cases:
                url = f"https://{HOST}/{case['id']}"
                require(set(case["options"]) <= {"exclude_terms"}, "unexpected options")
                result = await service.research_web(case["query"], urls=[url],
                                                    max_chars_per_section=cap, **case["options"])
                rows.append(check_result(service, case, cap, url, result))
        finally:
            await service.aclose()
    return rows


async def run(suite="v1"):
    raw = (BENCHMARKS / f"public-reading-{suite}/cases.json").read_bytes().replace(b"\r\n", b"\n")
    fingerprint = sha256(raw).hexdigest()
    require(fingerprint == FINGERPRINTS[suite], "case file changed")
    cases = json.loads(raw)
    require(len({case["id"] for case in cases}) == len(cases) == 24, "case roster")
    rows = []
    with TemporaryDirectory(prefix="read-eval-") as tmp:
        for cap in (500, 3500):
            part = await evaluate(Path(tmp), cases, cap)
            totals = Counter(r["kind"] for r in part)
            hits = Counter(r["kind"] for r in part if r["matched"])
            print(cap, " ".join(f"{k}={hits[k]}/{v}" for k, v in totals.items()),
                  "first_clean", sum(r["first_clean"] for r in part),
                  "deferred", sum(r["deferred"] for r in part),
                  "aligned_tables", sum(bool(r.get("table_delivery")) for r in part),
                  "reopened", sum(r["reopened"] for r in part))
            rows.extend(part)
    return {"suite": suite, "fixture_sha256": fingerprint, "rows": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=tuple(FINGERPRINTS), default="v1")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = asyncio.run(run(args.suite))
    if args.output:
        with args.output.open("x", encoding="utf-8") as out:
            json.dump(report, out, indent=2, ensure_ascii=False)
            out.write("\n")
