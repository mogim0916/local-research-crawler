import unicodedata

import pytest

from local_crawler import query_intent
from local_crawler.query_intent import (
    build_query_plan,
    evaluate_document_alignment,
    first_query_match_position,
    intent_diagnostics,
    matched_query_terms,
    section_alignment,
)
from local_crawler.query_language import literal_variants, query_tokens
from local_crawler.query_polarity import MAX_CLAUSE_CHARS, MAX_DENIED_SPANS, denied_spans


def test_source_offsets_with_hangul_composition_and_casefold_expansion():
    plan = build_query_plan("하천 복원")
    subject = unicodedata.normalize("NFD", "하천복원")
    prefix = "Straße — "
    text = prefix + subject + "은 3.25부터 시작합니다."

    assert first_query_match_position(text, plan) == len(prefix)
    assert matched_query_terms(text, plan) == ["하천", "복원"]


def test_capped_spans_do_not_hide_positive_prose_after_heading_and_denial():
    plan = build_query_plan("하천 복원")
    body = "# 하천 복원\n" * 40 + "하천 복원을 다루지 않습니다.\n하천 복원은 물길을 되살립니다."
    page = {"title": "관찰", "markdown": body}
    alignment = evaluate_document_alignment(page, plan)

    assert alignment["positive_body_terms"] == ["하천", "복원"]
    assert alignment["denied_only_terms"] == []
    assert section_alignment(body, (), plan, alignment)["matched_terms"] == ["하천", "복원"]


@pytest.mark.parametrize("line, denied", [
    ("제곱근은 3.25 미만이 아닙니다.", ()),
    ("이 글은 하천 복원을 다루지 않습니다.", ("하천 복원을",)),
    ("이 글은 하천 복원을 다루는 문서가 아닙니다.", ("하천 복원을",)),
    ("하천 복원이 아니라 주민 교육이다.", ("하천 복원",)),
    ("it doesn’t discuss tidal marshes.", ("tidal marshes",)),
    ("not about tidal marshes.", ("tidal marshes",)),
    ("```\nnot about tidal marshes.\n```", ()),
])
def test_denial_prefilter_matches_clause_offsets_on_long_inputs(line, denied):
    prefix = "가" * MAX_CLAUSE_CHARS + "\n"
    spans = denied_spans(prefix + line)
    assert tuple((prefix + line)[start:end] for start, end, _ in spans) == denied
    assert spans == [(len(prefix) + start, len(prefix) + end, kind)
                     for start, end, kind in denied_spans(line)]


def test_denial_at_chunk_boundary_and_saturation():
    padding = "x" * MAX_CLAUSE_CHARS
    text = padding + "not about tidal marshes."
    assert denied_spans(text) == [(len(padding) + 10, len(text) - 1, "non_coverage")]
    line = "not about tidal marshes.\n"
    spans = denied_spans(line * (MAX_DENIED_SPANS + 1))
    assert len(spans) == MAX_DENIED_SPANS
    assert spans[-1][0] == (MAX_DENIED_SPANS - 1) * len(line) + 10


def test_existing_lexical_rules_cover_quoted_contractions_and_unicode():
    assert query_tokens('They aren’t cats; "won’t" C++ 1 Million -3.25 2024년도') == [
        "they", "are", "not", "cats", "won’t", "c", "1000000", "-3.25", "2024년도",
    ]
    assert literal_variants("2024년도") == ("2024년도", "2024")
    assert literal_variants("Artists") == ("artists",)
    assert literal_variants("하천에서만") == ("하천에서만", "하천")


def test_diagnostics_reuses_only_identical_title_and_snippet(monkeypatch):
    plan = build_query_plan("Mercury")
    candidates = [
        {"title": "Mercury planet", "snippet": "orbit sun"},
        {"title": "Mercury releases", "snippet": "studio song"},
        {"title": "Mercury planet", "snippet": "orbit sun", "url": "https://example.invalid/second"},
    ]
    final_rows = [
        {**candidates[1], "intent_alignment": {"eligible": False, "reason": "excluded_by_intent"}},
        {**candidates[0], "snippet": "chemical element"},
        candidates[2],
    ]
    alignments = {"example": {"entity_signal": {"observed_entity_types": ["music", "place"]}}}
    expected = [intent_diagnostics(plan, rows, data)
                for rows, data in ((candidates, []), (final_rows, alignments))]
    calls = []
    original_core = query_intent._core

    def count(tokens, maximum, **kwargs):
        calls.append(tuple(tokens))
        return original_core(tokens, maximum, **kwargs)

    monkeypatch.setattr(query_intent, "_core", count)
    request_terms = {}
    assert intent_diagnostics(plan, candidates, [], candidate_terms=request_terms) == expected[0]
    assert intent_diagnostics(plan, final_rows, alignments, candidate_terms=request_terms) == expected[1]
    assert len(calls) == len(request_terms) == 3
    assert ("Mercury planet", "chemical element") in request_terms
    assert expected[1]["candidate_filter"]["skipped_excluded_intent"] == 1


def test_diagnostics_title_term_retention_is_bounded():
    plan = build_query_plan("Mercury")
    request_terms = {}
    for letter in ("a", "b", "c"):
        rows = [{"title": f"Mercury {letter} {number}", "snippet": "x" * 600} for number in range(20)]
        assert intent_diagnostics(plan, rows, [], candidate_terms=request_terms) == intent_diagnostics(plan, rows, [])
    assert len(request_terms) == 30
    assert all(len(snippet) == 300 for _, snippet in request_terms)
