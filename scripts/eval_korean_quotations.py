"""Replay published Korean development examples offline. Scores are not fresh blind results.

"summary" uses historical lexical rules on complete reads. "audit" checks the
same responses for source integrity, scope, exposure and actual delivery.
A bound phrase is not a certification of semantic truth. Only cases with an
independent label can receive positive support credit.
"""

import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

from local_crawler.extraction import extract_html_page
from local_crawler.service import CrawlerService

if __package__:
    from . import _korean_replay as replay
else:  # Also support importlib loading this script by absolute path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import _korean_replay as replay
    finally:
        sys.path.pop(0)

FixtureFetcher = replay.FixtureFetcher

FIXTURE = Path(__file__).resolve().parents[1] / "docs/benchmarks/korean-quotations-v1.json"
SHA = "516e736ae05fe68cc10bff049aa62519589522c1ff0270096be30e3969809d12"
V2_DIR = FIXTURE.with_name("korean-quotations-v2")
V2_SHA = {
    "D": "8688f4bd133e97cb5182195af09a1aa274c9d44b638be62e8a6c0fff4475c391",
    "E": "a913ad710f0e4200fd89a1c84701eeb135ced62bc9842e8957bf4c1e5d517c23",
    "F": "3badc6fcf9fca19512435f84aaef76a0b67a47146abc9c3915189b5949c6b6e8",
    "G": "df5a1188efa71e3c7ad682d9bdd440ffe201cc4e963601d8789b3b8197237b80",
}
# The original F.json ended with CRLF. Git stores every JSON file with LF.
V2_LF_SHA = V2_SHA | {"F": "5d926ec602be73a2d34791c7d969092420136fb0142e3025cce166cd9f5bd480"}
MIME = replay.MIME


def load_fixture(path, digest):
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    if sha256(raw).hexdigest() != digest:
        raise ValueError(f"Korean quotation fixture changed: {path.name}")
    return json.loads(raw)


def load_cases(suite="v1"):
    if suite == "v1":
        return load_fixture(FIXTURE, SHA)
    if suite != "v2":
        raise ValueError(f"Unknown suite: {suite}")
    groups = {}
    for name, digest in V2_LF_SHA.items():
        cases = load_fixture(V2_DIR / f"{name}.json", digest)
        if not all((urlsplit(c["url"]).hostname or "").endswith(".test") for c in cases):
            raise ValueError(f"Non-fixture host in {name}")
        groups[name] = cases
    return groups


def score(case, result, cap, *, suite="v1", rubric_path=None):
    def require(condition, message):
        if not condition:
            raise ValueError(f"{case['id']} at {cap}: {message}")

    def contains(term, text):
        # Only the v2 scoring rule ignores whitespace. Source checks stay exact.
        if suite == "v2":
            return "".join(term.split()) in "".join(text.split())
        return term in text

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
    details = replay.attach(details, case, result, body, cap, rubric_path=rubric_path)
    if suite == "v2":
        handoff = result["intent_diagnostics"]["caller_handoff"]
        details.update(counts=handoff["evidence_counts"], next_action=handoff["next_if_needed"])
    if case["expected"] == "allow":
        missing = [[term for term in case["must_include"] if not contains(term, row["text"])]
                   for row in sections
                   if row.get("quote_eligible", True) and not row.get("navigation_only")]
        return details | dict(matched=[] in missing, missing_by_eligible_section=missing)

    def exposed(parts):
        return [term for term in case["forbidden"] if any(contains(term, part) for part in parts)]

    section_hits, weak_hits = exposed(texts), exposed(excerpts)
    reason = details["alignment"] if page["intent_alignment"]["eligible"] is False else None
    return details | dict(section_hits=section_hits, excerpt_hits=weak_hits,
                          withheld=not section_hits and not weak_hits, hold_reason=reason,
                          omission=page.get("section_omission_reason"))


def summarize(rows):
    rows = list(replay.guarded(rows))
    positives = [r for r in rows if r["expected"] == "allow"]
    negatives = [r for r in rows if r["expected"] == "hold"]
    return dict(allow=len(positives), matched=sum(r["matched"] for r in positives),
                hold=len(negatives), withheld=sum(r["withheld"] for r in negatives),
                section_leaks=sum(bool(r["section_hits"]) for r in negatives),
                excerpt_leaks=sum(bool(r["excerpt_hits"]) for r in negatives),
                explained_holds=sum(bool(r["withheld"] and r["hold_reason"]) for r in negatives))


async def run(suite="v1", *, observed=None, timeout_seconds=90.0, rubric=None, strict_observed_sha=False):
    suites = load_cases(suite)
    rubric_path = None if rubric is None else rubric
    report = dict(fixture_sha256=SHA, evaluation="development_replay")
    if suite == "v2":
        report.update(fixture_sha256=V2_SHA, fixture_lf_sha256=V2_LF_SHA, evaluation="synthetic_replay")
    return await replay.run(
        report, suites, service_type=CrawlerService, quotes=suite,
        scorer=lambda case, result, cap: (
            score(case, result, cap, suite=suite)
            if rubric_path is None or str(rubric_path) == "v1"
            else score(case, result, cap, suite=suite, rubric_path=rubric_path)
        ),
        summarize=summarize, observed=observed, timeout_seconds=timeout_seconds,
        rubric=rubric_path, strict_observed_sha=strict_observed_sha,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("v1", "v2"), default="v1",
                        help="v1 uses exact matches (default). v2 replays D-G ignoring whitespace.")
    parser.add_argument("--rubric", help="Rubric selector ('v1', 'v2', or TSV path). Defaults to v1.")
    parser.add_argument("--strict-observed-sha", action="store_true",
                        help="Require case_sha256 on every --observed entry.")
    parser.add_argument("--observed", type=Path, help="Score saved id/cap/url/result rows offline.")
    parser.add_argument("--timeout-seconds", type=float, default=90.0)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    replay.cli(run(args.suite, observed=args.observed, timeout_seconds=args.timeout_seconds,
                   rubric=args.rubric, strict_observed_sha=args.strict_observed_sha),
               args.output, offline=True)


if __name__ == "__main__":
    main()
