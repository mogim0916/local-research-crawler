"""Replay published Korean development examples offline. Scores are not fresh blind results."""

import argparse
import asyncio
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from local_crawler.config import Settings
from local_crawler.extraction import extract_html_page
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService

FIXTURE = Path(__file__).resolve().parents[1] / "docs/benchmarks/korean-quotations-v1.json"
SHA = "516e736ae05fe68cc10bff049aa62519589522c1ff0270096be30e3969809d12"
MIME = "text/html; charset=utf-8"


def load_cases():
    raw = FIXTURE.read_bytes().replace(b"\r\n", b"\n")
    if sha256(raw).hexdigest() != SHA:
        raise ValueError("Korean quotation fixture changed")
    return json.loads(raw)


class FixtureFetcher:
    def __init__(self):
        self.calls = []

    async def fetch(self, url, **kwargs):
        self.calls.append(url)
        if url != self.case["url"]:
            raise ValueError("unexpected URL")
        return FetchResult(url, self.case["html"].encode(), MIME, 200)

    async def aclose(self):
        pass


def score(case, result, cap):
    def require(condition, message):
        if not condition:
            raise ValueError(f"{case['id']} at {cap}: {message}")

    url = case["url"]
    raw = case["html"].encode()
    body = extract_html_page(raw, url, content_type=MIME)["markdown"]
    require(len(result["pages"]) == 1 and not result["failed_urls"]
            and result["status"] in {"ok", "no_relevant_sections"}, "incomplete read")
    page = result["pages"][0]
    require(page["status"] == "read" and page["final_url"] == url and not page["raw_original_stored"]
            and body.strip() and page["total_chars"] == len(body), "invalid page")
    stamp = page["retrieved_at"]
    require(datetime.fromisoformat(stamp).tzinfo is not None, "missing timezone")
    source = dict(url=url, retrieved_at=stamp, raw_sha256=sha256(raw).hexdigest(),
                  content_sha256=sha256(body.encode()).hexdigest(), archive_saved=False)
    sections, weak = result["sections"], result["unverified_excerpts"]
    for row in [page, *sections, *weak]:
        require(all(row[key] == value for key, value in source.items()), "source mismatch")

    def passage(row, limit):
        start, end = row["char_range"]
        require(0 <= start < end <= len(body) and end - start <= limit
                and row["text"] == body[start:end], "passage mismatch")
        parts = [row["text"]]
        for label in row.get("table_evidence", {}).get("context", []):
            a, b = label["char_range"]
            require(0 <= a < b <= len(body) and sha256(body[a:b].encode()).hexdigest()
                    == label["text_sha256"], "table context mismatch")
            if "text" in label:
                require(label["text"] == body[a:b], "table label mismatch")
                parts.append(label["text"])
        return "\n".join(parts)

    texts = [passage(row, cap) for row in sections]
    excerpts = [passage(row, 1200) for row in weak]
    details = dict(id=case["id"], expected=case["expected"], cap=cap, **source,
                   sections=len(texts), excerpts=len(excerpts), alignment=page["intent_alignment"]["reason"])
    if case["expected"] == "allow":
        missing = [[term for term in case["must_include"] if term not in row["text"]]
                   for row in sections
                   if row.get("quote_eligible", True) and not row.get("navigation_only")]
        return details | dict(matched=[] in missing, missing_by_eligible_section=missing)

    def exposed(parts):
        return [term for term in case["forbidden"] if any(term in part for part in parts)]

    section_hits, weak_hits = exposed(texts), exposed(excerpts)
    reason = details["alignment"] if page["intent_alignment"]["eligible"] is False else None
    return details | dict(section_hits=section_hits, excerpt_hits=weak_hits,
                          withheld=not section_hits and not weak_hits, hold_reason=reason,
                          omission=page.get("section_omission_reason"))


def summarize(rows):
    positives = [r for r in rows if r["expected"] == "allow"]
    negatives = [r for r in rows if r["expected"] == "hold"]
    return dict(allow=len(positives), matched=sum(r["matched"] for r in positives),
                hold=len(negatives), withheld=sum(r["withheld"] for r in negatives),
                section_leaks=sum(bool(r["section_hits"]) for r in negatives),
                excerpt_leaks=sum(bool(r["excerpt_hits"]) for r in negatives),
                explained_holds=sum(bool(r["withheld"] and r["hold_reason"]) for r in negatives))


async def run():
    suites = load_cases()
    report = dict(fixture_sha256=SHA, evaluation="development_replay", runs=[])
    with TemporaryDirectory(prefix="ko-quote-") as folder:
        cfg = Settings(db_path=Path(folder) / "archive.db", document_root=Path(folder) / "inbox",
                       decisions_api="off", openai_web_search="off", ddgs_search="off")
        fetcher = FixtureFetcher()
        service = CrawlerService(cfg, fetcher=fetcher, allow_local_files=False)
        try:
            for cap in (500, 3500):
                for name, cases in suites.items():
                    rows = []
                    for case in cases:
                        fetcher.case = case
                        fetcher.calls.clear()
                        result = await service.research_web(case["query"], urls=[case["url"]],
                                                           save_to_archive=False, max_chars_per_section=cap)
                        if fetcher.calls != [case["url"]]:
                            raise ValueError(f"{case['id']}: unexpected fetch sequence")
                        rows.append(score(case, result, cap))
                    summary = summarize(rows)
                    failures = [r["id"] for r in rows if not r.get("matched", r.get("withheld"))]
                    print(name, cap, summary, "misses", failures)
                    report["runs"].append(dict(suite=name, cap=cap, summary=summary, rows=rows))
        finally:
            await service.aclose()
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = asyncio.run(run())
    if args.output:
        with args.output.open("x", encoding="utf-8") as out:
            json.dump(report, out, indent=2, ensure_ascii=False)
            out.write("\n")
