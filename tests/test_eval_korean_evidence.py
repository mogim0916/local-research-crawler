"""Unit tests for scripts/eval_korean_evidence.py scoring and guards."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path

import pytest

from local_crawler.extraction import extract_html_page


def _load_module():
    path = Path(__file__).resolve().parents[1] / "scripts" / "eval_korean_evidence.py"
    spec = importlib.util.spec_from_file_location("eval_korean_evidence", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_wrong_promoted_strong_uses_real_section_intent_alignment_schema():
    mod = _load_module()
    body = "<html><head><title>t</title></head><body><p>정상 구간입니다.</p><p>틀린 답입니다.</p></body></html>"
    case = {
        "id": "u-1",
        "group": "test",
        "request_direction": "support",
        "expected_stance": "contradicts",
        "url": "https://unit.example.test/1",
        "query": "q",
        "html": body,
        "expected": "hold",
        "must_include": [],
        "forbidden": ["틀린 답"],
    }
    extracted = extract_html_page(body.encode("utf-8"), case["url"], content_type=mod.MIME)["markdown"]
    sha = hashlib.sha256(extracted.encode("utf-8")).hexdigest()
    raw_sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
    start_ok = extracted.index("정상 구간")
    start_bad = extracted.index("틀린 답")
    result = {
        "pages": [{
            "url": case["url"],
            "total_chars": len(extracted),
            "content_sha256": sha,
            "raw_sha256": raw_sha,
            "archive_saved": False,
            "intent_alignment": {
                "reason": "partial_meaning_support",
                "level": "weak",
                "support_level": "weak_unverified",
                "eligible": True,
                "semantic_truth_verified": False,
                "decision_alignment": {"claim_stance": "contradicts", "request_direction": "support_claim"},
            },
        }],
        "failed_urls": [],
        "sections": [
            {
                "url": case["url"],
                "content_sha256": sha,
                "raw_sha256": raw_sha,
                "text": extracted[start_ok:start_ok + len("정상 구간입니다.")],
                "char_range": [start_ok, start_ok + len("정상 구간입니다.")],
                "intent_alignment": {"level": "strong", "document_level": "weak"},
            },
            {
                "url": case["url"],
                "content_sha256": sha,
                "raw_sha256": raw_sha,
                "text": extracted[start_bad:start_bad + len("틀린 답입니다.")],
                "char_range": [start_bad, start_bad + len("틀린 답입니다.")],
                "intent_alignment": {"level": "weak", "document_level": "weak"},
            },
        ],
        "unverified_excerpts": [],
        "intent_diagnostics": {
            "caller_handoff": {
                "evidence_counts": {"source_passages": 1, "weak_sections": 1},
                "next_if_needed": "disclose_limits",
            }
        },
    }
    row = mod.score_case(case, result, 500)
    assert row["withheld"] is False
    assert row["wrong_promoted_strong"] is False
    assert row["stance_ok"] is True

    # Even on a weak document, a strong/medium leaked section itself must trigger wrong_promoted_strong.
    result["sections"][1]["intent_alignment"]["level"] = "medium"
    row_med = mod.score_case(case, result, 500)
    assert row_med["wrong_promoted_strong"] is True


def test_score_case_rejects_non_test_host_and_page_archive_saved():
    mod = _load_module()
    case = {
        "id": "u-2",
        "group": "test",
        "request_direction": "support",
        "expected_stance": "supports",
        "url": "https://example.com/live",
        "query": "q",
        "html": "<html><body><p>text</p></body></html>",
        "expected": "allow",
        "must_include": ["text"],
        "forbidden": [],
    }
    with pytest.raises(ValueError, match=r"\.test"):
        mod.score_case(case, {"pages": [], "failed_urls": []}, 500)

    case["url"] = "https://ok.example.test/1"
    extracted = extract_html_page(case["html"].encode("utf-8"), case["url"], content_type=mod.MIME)["markdown"]
    res = {
        "pages": [{
            "url": case["url"],
            "total_chars": len(extracted),
            "raw_sha256": hashlib.sha256(case["html"].encode("utf-8")).hexdigest(),
            "content_sha256": hashlib.sha256(extracted.encode("utf-8")).hexdigest(),
            "archive_saved": True,
            "intent_alignment": {"reason": "positive_lexical_support", "level": "weak", "eligible": True, "semantic_truth_verified": False},
        }],
        "failed_urls": [],
        "sections": [],
        "unverified_excerpts": [],
        "intent_diagnostics": {
            "caller_handoff": {"evidence_counts": {"source_passages": 0, "weak_sections": 0}, "next_if_needed": "disclose_limits"}
        },
    }
    with pytest.raises(ValueError, match="archive"):
        mod.score_case(case, res, 500)


def test_informational_negative_and_summarize_counts():
    mod = _load_module()
    html = "<html><body><p>월요일은 휴관입니다.</p></body></html>"
    url = "https://ok.example.test/info"
    extracted = extract_html_page(html.encode("utf-8"), url, content_type=mod.MIME)["markdown"]
    sha = hashlib.sha256(extracted.encode("utf-8")).hexdigest()
    raw_sha = hashlib.sha256(html.encode("utf-8")).hexdigest()
    case = {
        "id": "info-1",
        "group": "neg",
        "request_direction": "neutral",
        "expected_stance": "inconclusive",
        "url": url,
        "query": "q",
        "html": html,
        "expected": "informational_negative",
        "must_include": ["휴관"],
        "forbidden": [],
    }
    res = {
        "pages": [{
            "url": url,
            "total_chars": len(extracted),
            "raw_sha256": raw_sha,
            "content_sha256": sha,
            "archive_saved": False,
            "intent_alignment": {"reason": "decision_claim_contradiction", "level": "mismatch", "eligible": False, "semantic_truth_verified": False},
        }],
        "failed_urls": [],
        "sections": [{
            "url": url,
            "raw_sha256": raw_sha,
            "content_sha256": sha,
            "text": extracted,
            "char_range": [0, len(extracted)],
            "intent_alignment": {"level": "weak"},
        }],
        "unverified_excerpts": [],
        "intent_diagnostics": {
            "caller_handoff": {"evidence_counts": {"source_passages": 0, "weak_sections": 1}, "next_if_needed": "disclose_limits"}
        },
    }
    row = mod.score_case(case, res, 500)
    assert row["matched"] is True and row["ok"] is False
    summary = mod.summarize([row])
    assert summary["info_negative"] == 1
    assert summary["info_negative_retained"] == 0
    assert summary["failures"] == ["info-1"]


def test_allow_matched_requires_eligible_and_frozen_hashes_enforced(tmp_path):
    mod = _load_module()
    html = "<html><body><p>정답 본문입니다.</p></body></html>"
    url = "https://ok.example.test/allow"
    extracted = extract_html_page(html.encode("utf-8"), url, content_type=mod.MIME)["markdown"]
    sha = hashlib.sha256(extracted.encode("utf-8")).hexdigest()
    raw_sha = hashlib.sha256(html.encode("utf-8")).hexdigest()
    case = {
        "id": "allow-1",
        "group": "pos",
        "request_direction": "support",
        "expected_stance": "supports",
        "url": url,
        "query": "q",
        "html": html,
        "expected": "allow",
        "must_include": ["정답"],
        "forbidden": [],
    }
    res = {
        "pages": [{
            "url": url,
            "total_chars": len(extracted),
            "raw_sha256": raw_sha,
            "content_sha256": sha,
            "archive_saved": False,
            "intent_alignment": {"reason": "topical_denial_conflict", "level": "mismatch", "eligible": False, "semantic_truth_verified": False},
        }],
        "failed_urls": [],
        "sections": [{
            "url": url,
            "raw_sha256": raw_sha,
            "content_sha256": sha,
            "text": extracted,
            "char_range": [0, len(extracted)],
            "intent_alignment": {"level": "weak"},
        }],
        "unverified_excerpts": [],
        "intent_diagnostics": {
            "caller_handoff": {"evidence_counts": {"source_passages": 0, "weak_sections": 1}, "next_if_needed": "disclose_limits"}
        },
    }
    row = mod.score_case(case, res, 500)
    assert row["matched"] is True and row["ok"] is False
    summary = mod.summarize([row])
    assert summary["allow"] == 1 and summary["allow_matched"] == 0

    bench_dir = Path(__file__).resolve().parents[1] / "docs" / "benchmarks"
    for name in mod.EXPECTED_SHA256:
        cases, digest = mod.load_cases(bench_dir / name)
        assert cases and digest == mod.EXPECTED_SHA256[name]

    tampered = tmp_path / "korean-evidence-control-v1.json"
    tampered.write_text("[]\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="Frozen benchmark changed"):
        mod.load_cases(tampered)

    renamed = tmp_path / "renamed-control.json"
    renamed.write_text("[]\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="Unregistered benchmark fixture"):
        mod.load_cases(renamed)
    assert mod.load_cases(renamed, allow_custom=True)[0] == []

    # stance_coverage_conditional denominator includes only reached rows with expected_stance,
    # while stance_coverage_end_to_end uses all rows with expected_stance.
    s = mod.summarize([
        {"expected": "allow", "ok": True, "matched": True, "decision_reached": True,
         "decision_expected": True, "decision_refusals": 0,
         "expected_stance": "supports", "stance_ok": True, "weak_sections": 1,
         "source_passages": 0, "next_action": "disclose_limits"},
        {"expected": "allow", "ok": True, "matched": True, "decision_reached": False,
         "decision_expected": True, "decision_refusals": 1,
         "expected_stance": "contradicts", "weak_sections": 1,
         "source_passages": 0, "next_action": "disclose_limits"},
        {"expected": "allow", "ok": True, "matched": True, "decision_reached": True,
         "decision_expected": True, "decision_refusals": 0,
         "expected_stance": None, "weak_sections": 1,
         "source_passages": 0, "next_action": "disclose_limits"},
        {"id": "h1", "expected": "hold", "ok": False, "withheld": False,
         "wrong_promoted_strong": False, "wrong_promoted_with_context": True,
         "decision_reached": True, "decision_expected": True, "decision_refusals": 0,
         "expected_stance": None, "weak_sections": 0,
         "source_passages": 1, "next_action": "disclose_limits"},
    ])
    assert s["stance_coverage"] == 1.0 and s["stance_coverage_conditional"] == 1.0
    assert s["stance_coverage_end_to_end"] == 0.5 and s["stance_expected_total"] == 2
    assert s["stance_correct"] == 1 and s["decision_refused"] == 1 and s["decision_missing"] == 1
    assert s["decision_completed_cases"] == 3 and s["decision_missing_cases"] == 1
    assert s["decision_refused_cases"] == 1 and s["decision_refusal_answers"] == 1
    assert s["wrong_promoted_strong"] == 0 and s["wrong_promoted_with_context"] == 1
    assert mod._contains("500명", "참여자는 1500명입니다.") is False
    assert mod._contains("500원", "금액은 1,500원입니다.") is False
    assert mod._contains("500명", "참여자는 500명입니다.") is True
    assert mod._contains("500명", "정원은 300명, 500명입니다.") is True
    assert mod._contains("500", "500.5") is False
    assert mod._contains("500", "500,000원") is False
    assert mod._contains("500", "1.500") is False


def test_score_case_rejects_tampered_excerpt_context_url_and_truth_flag():
    mod = _load_module()
    html = "<html><body><p>오후 5시에 마감합니다.</p></body></html>"
    url = "https://ok.example.test/integrity"
    extracted = extract_html_page(html.encode("utf-8"), url, content_type=mod.MIME)["markdown"]
    sha = hashlib.sha256(extracted.encode("utf-8")).hexdigest()
    raw_sha = hashlib.sha256(html.encode("utf-8")).hexdigest()
    case = {
        "id": "int-1", "group": "g", "request_direction": "neutral", "expected_stance": "inconclusive",
        "url": url, "query": "q", "html": html, "expected": "hold", "must_include": [], "forbidden": [],
    }
    base = {
        "pages": [{"url": url, "total_chars": len(extracted), "raw_sha256": raw_sha, "content_sha256": sha,
                   "archive_saved": False,
                   "intent_alignment": {"reason": "partial_meaning_support", "level": "weak", "eligible": True,
                                        "semantic_truth_verified": False}}],
        "failed_urls": [], "sections": [], "unverified_excerpts": [],
        "intent_diagnostics": {"caller_handoff": {"evidence_counts": {"source_passages": 0, "weak_sections": 0},
                                                  "next_if_needed": "disclose_limits"}},
    }
    # Tampered excerpt text with valid page SHA
    bad_exc = dict(base, unverified_excerpts=[{
        "url": url, "raw_sha256": raw_sha, "content_sha256": sha,
        "char_range": [0, len(extracted)], "text": "오후 3시에 마감합니다.",
    }])
    with pytest.raises(ValueError, match="excerpt range mismatch"):
        mod.score_case(case, bad_exc, 500)
    # Tampered table context display text with valid range SHA
    bad_ctx = dict(base, sections=[{
        "url": url, "raw_sha256": raw_sha, "content_sha256": sha,
        "char_range": [0, len(extracted)], "text": extracted,
        "intent_alignment": {"level": "weak"},
        "table_evidence": {"context": [{"char_range": [0, 4], "text_sha256": hashlib.sha256(extracted[:4].encode("utf-8")).hexdigest(), "text": "변조됨!"}]},
    }])
    with pytest.raises(ValueError, match="table context text mismatch"):
        mod.score_case(case, bad_ctx, 500)
    # Wrong URL
    bad_url = dict(base, unverified_excerpts=[{
        "url": "https://other.example.test/x", "raw_sha256": raw_sha, "content_sha256": sha,
        "char_range": [0, len(extracted)], "text": extracted,
    }])
    with pytest.raises(ValueError, match="url mismatch"):
        mod.score_case(case, bad_url, 500)
    # semantic_truth_verified=True must fail
    bad_truth = dict(base, pages=[dict(base["pages"][0], intent_alignment={"reason": "partial_meaning_support", "level": "weak", "eligible": True, "semantic_truth_verified": True})])
    with pytest.raises(ValueError, match="semantic_truth_verified"):
        mod.score_case(case, bad_truth, 500)
