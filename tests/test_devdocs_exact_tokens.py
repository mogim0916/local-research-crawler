"""One NFC token scan per match, retaining exact versus expanded evidence."""

import unicodedata

import pytest

from local_crawler import doc_terms as d
from local_crawler.query_intent import build_query_plan


def test_matching_scans_nfc_once_without_sharing_between_sources(monkeypatch):
    calls = []
    original = d.tokenize

    def record(text):
        calls.append(text)
        return original(text)

    monkeypatch.setattr(d, "tokenize", record)
    term = "학교장"
    variant = "학교장추천 학교 장"
    exact = variant + " 학교장"
    for source, expected in [(variant, 0.65), (exact, 1), (variant, 0.65)]:
        tokens, weights = d._matching_tokens(
            unicodedata.normalize("NFD", source), {term}, d.auxiliary_terms(term)
        )
        assert term in tokens and weights.get(term, 1) == expected
    assert calls == [variant, exact, variant]


@pytest.mark.parametrize(
    ("term", "source", "weight"),
    [
        ("memory", "--memory-cache", 0.65),
        ("memory", "--memory-cache Memory", 1),
        ("1000000", "1 million 1M -10% v1.16 1,000,000", 1),
        ("is", "is and the", 1),
        ("ff14", "FF 14", 0.65),
        ("ff14", "FF 14 FF14", 1),
    ],
)
def test_exact_weights_precede_identifier_expansion_and_grammar(term, source, weight):
    plan = build_query_plan(term)
    tokens, weights = d._matching_tokens(source, {term}, d.auxiliary_terms(term), plan=plan)
    assert term in tokens and weights.get(term, 1) == weight
