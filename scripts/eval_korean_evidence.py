"""Evaluate the pre-edit Korean evidence control sets (offline or Decisions API).

Both korean-evidence-control-v1.json (30 cases) and korean-evidence-heldout-v2.json
(24 cases) are author-written synthetic benchmarks frozen before their respective
code changes (not external blind held-out sets). Scores request-matched inclusion,
condition-mismatch withholding, useful negative retention, and optional GPT
Decisions API claim-stance readings separately.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import re
from tempfile import TemporaryDirectory

from urllib.parse import urlsplit

from local_crawler.config import Settings
from local_crawler.decision_rerank import HARD_REJECT_REASONS
from local_crawler.extraction import extract_html_page
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService

FIXTURE = Path(__file__).resolve().parents[1] / "docs/benchmarks/korean-evidence-control-v1.json"
MIME = "text/html; charset=utf-8"


EXPECTED_SHA256 = {
    "korean-evidence-control-v1.json": "0dee1c39123191a84d8cfa3927b85f6a3af1b7038f7bd140fc95590f20aab86e",
    "korean-evidence-heldout-v2.json": "fa7d9d1756e291d007beeef6a8802826eacf60e1deebdeac0cd63959518c0601",
}


def load_cases(path: Path = FIXTURE, *, allow_custom: bool = False) -> tuple[list[dict], str]:
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    digest = sha256(raw).hexdigest()
    expected = EXPECTED_SHA256.get(path.name)
    if expected is not None:
        if digest != expected:
            raise SystemExit(
                f"Frozen benchmark changed: {path.name} expected={expected} got={digest}"
            )
    elif not allow_custom:
        raise SystemExit(
            f"Unregistered benchmark fixture: {path.name} (pass --allow-custom-fixture for synthetic tests)"
        )
    return json.loads(raw), digest


class FixtureFetcher:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.case: dict = {}

    async def fetch(self, url: str, **_kwargs):
        self.calls.append(url)
        if url != self.case["url"]:
            raise ValueError(f"unexpected URL: {url}")
        return FetchResult(url, self.case["html"].encode("utf-8"), MIME, 200)

    async def aclose(self) -> None:
        pass


def _contains(term: str, text: str) -> bool:
    t = "".join(term.split())
    s = "".join(text.split())
    if t and t[0].isdigit():
        return bool(re.search(rf"(?<![\d.])(?<!\d,){re.escape(t)}(?!(?:\d|\.\d|,\d))", s))
    return t in s


def score_case(case: dict, result: dict, cap: int, *, mode: str = "off") -> dict:
    url = case["url"]
    raw = case["html"].encode("utf-8")
    body = extract_html_page(raw, url, content_type=MIME)["markdown"]
    if not urlsplit(url).hostname or not urlsplit(url).hostname.endswith(".test"):
        raise ValueError(f"{case['id']}@{cap}: fixture URL host must end with .test")
    if len(result["pages"]) != 1 or result["failed_urls"]:
        raise ValueError(f"{case['id']}@{cap}: incomplete read")
    page = result["pages"][0]
    if page["total_chars"] != len(body):
        raise ValueError(f"{case['id']}@{cap}: length mismatch")
    content_sha = sha256(body.encode("utf-8")).hexdigest()
    raw_sha = sha256(raw).hexdigest()
    for row in [page, *result["sections"], *result["unverified_excerpts"]]:
        if row["url"] != url:
            raise ValueError(f"{case['id']}@{cap}: url mismatch")
        if row["content_sha256"] != content_sha or row["raw_sha256"] != raw_sha:
            raise ValueError(f"{case['id']}@{cap}: sha mismatch")

    texts = []
    for row in result["sections"]:
        a, b = row["char_range"]
        if not (0 <= a < b <= len(body) and b - a <= cap and row["text"] == body[a:b]):
            raise ValueError(f"{case['id']}@{cap}: section range mismatch")
        if row.get("quote_eligible", True) and not row.get("navigation_only"):
            texts.append(row["text"])
    all_texts = [row["text"] for row in result["sections"]]
    for row in result["sections"]:
        for label in row.get("table_evidence", {}).get("context", []):
            la, lb = label["char_range"]
            if not (0 <= la < lb <= len(body) and sha256(body[la:lb].encode("utf-8")).hexdigest() == label["text_sha256"]):
                raise ValueError(f"{case['id']}@{cap}: table context sha mismatch")
            if "text" in label:
                if label["text"] != body[la:lb]:
                    raise ValueError(f"{case['id']}@{cap}: table context text mismatch")
                all_texts.append(label["text"])
    excerpts = []
    for row in result["unverified_excerpts"]:
        ea, eb = row["char_range"]
        if not (0 <= ea < eb <= len(body) and row["text"] == body[ea:eb]):
            raise ValueError(f"{case['id']}@{cap}: excerpt range mismatch")
        excerpts.append(row["text"])

    alignment = page["intent_alignment"]
    if alignment.get("semantic_truth_verified") is not False:
        raise ValueError(f"{case['id']}@{cap}: semantic_truth_verified must be False")
    handoff = result["intent_diagnostics"]["caller_handoff"]
    counts = handoff["evidence_counts"]
    dec_align = alignment.get("decision_alignment") or {}
    archive_saved = bool(page.get("archive_saved")) or any(
        bool(row.get("archive_saved")) for row in (*result["sections"], *result["unverified_excerpts"])
    )
    rec = {
        "id": case["id"],
        "group": case["group"],
        "request_direction": case["request_direction"],
        "expected_stance": case["expected_stance"],
        "expected": case["expected"],
        "cap": cap,
        "alignment": alignment["reason"],
        "level": alignment["level"],
        "eligible": alignment["eligible"],
        "sections": len(result["sections"]),
        "excerpts": len(result["unverified_excerpts"]),
        "source_passages": counts["source_passages"],
        "weak_sections": counts["weak_sections"],
        "next_action": handoff["next_if_needed"],
        "archive_saved": archive_saved,
        "decision_choice": dec_align.get("choice"),
        "decision_stance": dec_align.get("claim_stance"),
        "decision_request_direction": dec_align.get("request_direction"),
        "decision_reached": bool(dec_align),
        "decision_expected": mode == "on" and page.get("content_kind") != "metadata_observation" and alignment.get("reason") not in HARD_REJECT_REASONS,
        "decision_refusals": int((result.get("decision_api") or {}).get("refusals", 0) or 0),
        "wrong_promoted_strong": False,
        "wrong_promoted_with_context": False,
    }
    if rec["archive_saved"]:
        raise ValueError(f"{case['id']}@{cap}: save_to_archive=False unexpectedly saved")
    expected = case["expected"]
    if expected == "allow":
        matched = any(all(_contains(term, text) for term in case["must_include"]) for text in texts)
        rec["ok"] = matched and alignment["eligible"]
        rec["matched"] = matched
        if case.get("expected_stance") and rec["decision_stance"]:
            rec["stance_ok"] = rec["decision_stance"] == case["expected_stance"]
    elif expected == "informational_negative":
        matched = any(all(_contains(term, text) for term in case["must_include"]) for text in texts)
        rec["matched"] = matched
        rec["ok"] = matched and alignment["eligible"] and alignment["reason"] != "decision_claim_contradiction"
        if case.get("expected_stance") and rec["decision_stance"]:
            rec["stance_ok"] = rec["decision_stance"] == case["expected_stance"]
    else:
        sec_hits = [t for t in case["forbidden"] if any(_contains(t, p) for p in all_texts)]
        exc_hits = [t for t in case["forbidden"] if any(_contains(t, p) for p in excerpts)]
        rec["section_hits"] = sec_hits
        rec["excerpt_hits"] = exc_hits
        rec["withheld"] = not sec_hits and not exc_hits
        rec["ok"] = rec["withheld"]
        # Check whether any leaked section itself carries strong/medium level in intent_alignment
        # (matches the real research_web section schema, independent of document support_level).
        rec["wrong_promoted_strong"] = any(
            row.get("quote_eligible", True)
            and not row.get("navigation_only")
            and (row.get("intent_alignment") or {}).get("level") in {"strong", "medium"}
            and any(_contains(t, row["text"]) for t in case["forbidden"])
            for row in result["sections"]
        )
        rec["wrong_promoted_with_context"] = any(
            row.get("quote_eligible", True)
            and not row.get("navigation_only")
            and (row.get("intent_alignment") or {}).get("level") in {"strong", "medium"}
            and any(
                _contains(t, row["text"])
                or any(
                    "text" in lbl and _contains(t, lbl["text"])
                    for lbl in row.get("table_evidence", {}).get("context", [])
                )
                for t in case["forbidden"]
            )
            for row in result["sections"]
        )
        if case.get("expected_stance") and rec["decision_stance"]:
            rec["stance_ok"] = rec["decision_stance"] == case["expected_stance"]
    return rec


def summarize(rows: list[dict]) -> dict:
    allows = [r for r in rows if r["expected"] == "allow"]
    holds = [r for r in rows if r["expected"] == "hold"]
    infos = [r for r in rows if r["expected"] == "informational_negative"]
    stance_rows = [r for r in rows if "stance_ok" in r]
    stance_expected_rows = [r for r in rows if r.get("expected_stance")]
    dec_rows = [r for r in rows if r.get("decision_reached") and r.get("expected_stance")]
    expected_dec = [r for r in rows if r.get("decision_expected")]
    cond_cov = round(len(stance_rows) / max(1, len(dec_rows)), 4) if dec_rows else 0.0
    e2e_cov = round(len(stance_rows) / max(1, len(stance_expected_rows)), 4) if stance_expected_rows else 0.0
    return {
        "allow": len(allows),
        "allow_matched": sum(r["ok"] for r in allows),
        "hold": len(holds),
        "hold_withheld": sum(r["withheld"] for r in holds),
        "wrong_promoted_strong": sum(r["wrong_promoted_strong"] for r in holds),
        "wrong_promoted_with_context": sum(r["wrong_promoted_with_context"] for r in holds),
        "info_negative": len(infos),
        "info_negative_retained": sum(r["ok"] for r in infos),
        "decision_expected": len(expected_dec),
        "decision_completed": sum(1 for r in expected_dec if r.get("decision_reached")),
        "decision_completed_cases": sum(1 for r in expected_dec if r.get("decision_reached")),
        "decision_missing": sum(1 for r in expected_dec if not r.get("decision_reached")),
        "decision_missing_cases": sum(1 for r in expected_dec if not r.get("decision_reached")),
        "decision_refused": sum(r.get("decision_refusals", 0) for r in rows),
        "decision_refusal_answers": sum(r.get("decision_refusals", 0) for r in rows),
        "decision_refused_cases": sum(1 for r in rows if r.get("decision_refusals", 0) > 0),
        "decision_reached": len(dec_rows),
        "stance_expected_total": len(stance_expected_rows),
        "stance_decision_reached": len(dec_rows),
        "stance_scored": len(stance_rows),
        "stance_missing": max(0, len(dec_rows) - len(stance_rows)),
        "stance_coverage": cond_cov,
        "stance_coverage_conditional": cond_cov,
        "stance_coverage_end_to_end": e2e_cov,
        "stance_correct": sum(r["stance_ok"] for r in stance_rows),
        "weak_sections": sum(r["weak_sections"] for r in rows),
        "source_passages": sum(r["source_passages"] for r in rows),
        "next_actions": dict(Counter(r["next_action"] for r in rows)),
        "failures": [r["id"] for r in rows if not r["ok"]],
    }


async def run(mode: str = "off", fixture: Path = FIXTURE, *, allow_custom: bool = False) -> dict:
    cases, digest = load_cases(fixture, allow_custom=allow_custom)
    api_key = os.getenv("OPENAI_API_KEY", "").strip() if mode == "on" else ""
    if mode == "on" and not api_key:
        raise RuntimeError("OPENAI_API_KEY required when --decisions-api on")
    report = {
        "fixture_sha256": digest,
        "decisions_api": mode,
        "decision_model": None,
        "runs": [],
        "decision_cost_usd": 0.0,
        "decision_calls": 0,
        "decision_refusals": 0,
        "decision_missing": 0,
        "decision_fallbacks": 0,
    }
    with TemporaryDirectory(prefix="ko-ctrl-") as folder:
        cfg = Settings(
            db_path=Path(folder) / "archive.db",
            document_root=Path(folder) / "inbox",
            decisions_api=mode,
            openai_api_key=api_key,
            openai_web_search="off",
            ddgs_search="off",
            profile="lite",
            keep_originals="off",
            browser=False,
            searxng_url="",
        )
        fetcher = FixtureFetcher()
        service = CrawlerService(cfg, fetcher=fetcher, allow_local_files=False)
        try:
            for cap in (500, 3500):
                rows = []
                for case in cases:
                    fetcher.case = case
                    fetcher.calls.clear()
                    result = await service.research_web(
                        case["query"],
                        urls=[case["url"]],
                        exclude_terms=case.get("exclude_terms"),
                        save_to_archive=False,
                        max_chars_per_section=cap,
                        ttl_hours=0,
                    )
                    dec = result.get("decision_api") or {}
                    if dec.get("model") and report["decision_model"] is None:
                        report["decision_model"] = dec["model"]
                    if fetcher.calls != [case["url"]]:
                        raise ValueError(f"{case['id']}@{cap}: unexpected fetch calls {fetcher.calls}")
                    report["decision_cost_usd"] += dec.get("estimated_cost_usd", 0.0)
                    report["decision_calls"] += dec.get("calls", 0)
                    report["decision_refusals"] += int(dec.get("refusals", 0) or 0)
                    report["decision_fallbacks"] += len(dec.get("fallback_reasons") or ())
                    rows.append(score_case(case, result, cap, mode=mode))
                summary = summarize(rows)
                report["decision_missing"] += summary["decision_missing"]
                print(f"control mode={mode} cap={cap}", summary)
                report["runs"].append({"cap": cap, "summary": summary, "rows": rows})
        finally:
            await service.aclose()
    report["decision_cost_usd"] = round(report["decision_cost_usd"], 6)
    if mode == "on" and (
        report["decision_calls"] == 0
        or report["decision_fallbacks"] > 0
        or report["decision_refusals"] > 0
        or report["decision_missing"] > 0
    ):
        raise SystemExit(
            f"Decisions API run incomplete: calls={report['decision_calls']} "
            f"fallbacks={report['decision_fallbacks']} refusals={report['decision_refusals']} "
            f"missing={report['decision_missing']}"
        )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--decisions-api", choices=("off", "on"), default="off")
    parser.add_argument("--fixture", type=Path, default=FIXTURE)
    parser.add_argument("--allow-custom-fixture", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.decisions_api == "off":
        attempts = []

        def offline(event, _data):
            if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.gethostbyname"}:
                attempts.append(event)
                raise RuntimeError(f"Offline control replay blocked {event}")

        with asyncio.Runner() as runner:
            sys.addaudithook(offline)
            report = runner.run(run("off", args.fixture, allow_custom=args.allow_custom_fixture))
        if attempts:
            raise RuntimeError(f"Offline control replay blocked {attempts}")
    else:
        report = asyncio.run(run("on", args.fixture, allow_custom=args.allow_custom_fixture))
    if args.output:
        with args.output.open("x", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2, ensure_ascii=False)
            handle.write("\n")


if __name__ == "__main__":
    main()
