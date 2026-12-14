"""Novel synthetic syntax cases; no evaluation corpus is read here."""

import time
import unicodedata

import pytest

import local_crawler.query_polarity as query_polarity
from local_crawler.query_polarity import MAX_CLAUSE_CHARS, MAX_DENIED_SPANS, denied_spans


def _observed(text):
    return [(text[start:end], kind) for start, end, kind in denied_spans(text)]


@pytest.mark.parametrize("verb", ["다루지", "설명하지", "해설하지", "논하지", "포함하지", "제공하지"])
def test_korean_non_coverage_object_only(verb):
    text = f"이 안내는 가상 개념 a의 자료를 {verb} 않습니다. 가상 개념 b는 다룹니다."
    spans = denied_spans(text)
    assert spans
    assert all(text[s:e] == "가상 개념 a의 자료를" for s, e, _ in spans)
    assert {kind for _, _, kind in spans} == {"non_coverage"}


@pytest.mark.parametrize(("text", "target"), [
    ("이 글은 배우에 대한 오해나 드라마 서사는 언급하지 않습니다. 실제 키를 다룹니다.", "배우에 대한 오해나 드라마 서사는"),
    ("기사는 구체적 수치를 언급하지 않았다.", "구체적 수치를"),
    ("보고서에는 2025년 결과가 수록되어 있지 않습니다.", "2025년 결과가"),
    ("이 해설서는 연장전 규정을 소개하지 않는다.", "연장전 규정을"),
])
def test_non_coverage_statements_from_other_fields(text, target):
    assert _observed(text) == [(target, "non_coverage")]


@pytest.mark.parametrize("predicate", ["포함되어 있지 않습니다", "포함돼 있지 않습니다"])
def test_non_inclusion_preserves_target_before_document_location(predicate):
    text = f"가상 개념 a 자료는 이 안내에 {predicate}."
    assert _observed(text) == [("가상 개념 a 자료는", "non_coverage")]


@pytest.mark.parametrize("noun", ["과제", "내용", "설명", "안내", "논의", "자료"])
def test_explicit_absence_of_topic_material(noun):
    text = f"이 문서는 가상 개념 a {noun}이 없습니다."
    assert _observed(text) == [(f"가상 개념 a {noun}", "non_coverage")]


def test_non_coverage_indirect_object_and_not_a_document():
    assert _observed("이 안내는 가상 개념 a 논의도 다루지 않습니다.") == [
        ("가상 개념 a 논의도", "non_coverage")]
    assert _observed("가상 개념 a를 다루는 글이 아닙니다.") == [
        ("가상 개념 a를", "non_coverage")]


@pytest.mark.parametrize("pivot", ["가 아니라", "가 아닌", "와 달리", "와 구별", "와 구분", " 말고"])
def test_korean_contrast_keeps_subject_and_affirmative_redefinition(pivot):
    text = f"여기서 가상 개념 a는 가상 개념 b{pivot} 가상 개념 c의 관행입니다."
    spans = denied_spans(text)
    assert spans
    for start, end, kind in spans:
        assert "개념 b" in text[start:end]
        assert "개념 a" not in text[start:end]
        assert "개념 c" not in text[start:end]
        assert kind == "sense_negation"


@pytest.mark.parametrize("verb", ["뜻하지", "의미하지", "가리키지"])
def test_korean_meaning_negation_keeps_subject_and_next_clause(verb):
    text = f"개념 a는 개념 b의 관행을 {verb} 않고 개념 c의 사례를 가리킵니다."
    assert _observed(text) == [("개념 b의 관행을", "sense_negation")]


@pytest.mark.parametrize("auxiliary", ["does not", "doesn't", "doesn’t", "do not", "don't", "will not", "won't", "never"])
@pytest.mark.parametrize("verb", ["cover", "discuss", "explain", "address", "include", "describe", "teach", "mean", "refer to"])
def test_english_topic_denial_target(auxiliary, verb):
    text = f"this guide {auxiliary} {verb} worker unions but explains concept c."
    assert _observed(text) == [("worker unions", "non_coverage")]


@pytest.mark.parametrize("prefix", ["not about", "outside the scope of", "outside scope of", "no coverage of", "no discussion of", "no explanation of"])
def test_english_topic_labels(prefix):
    text = f"this is {prefix} worker unions. concept c is covered."
    assert _observed(text) == [("worker unions", "non_coverage")]


@pytest.mark.parametrize("prefix", ["not a", "not an", "not the", "unlike", "rather than", "instead of", "distinct from", "as opposed to"])
def test_english_sense_objects(prefix):
    text = f"concept a is {prefix} worker union, concept c remains affirmative."
    assert _observed(text) == [("worker union", "sense_negation")]


def test_subject_after_comparison_is_not_denied():
    text = "unlike worker unions concept c is a fictional institution."
    assert denied_spans(text) == []


def test_nested_korean_comparisons_have_separate_objects():
    text = "개념 a는 개념 b가 아니라 개념 c와 달리 작동합니다."
    assert _observed(text) == [
        ("개념 b", "sense_negation"), ("개념 c", "sense_negation")]


def test_meaning_negation_after_redefinition_does_not_swallow_first_object():
    text = "개념 a는 개념 b가 아니라 개념 c를 뜻하지 않습니다."
    assert _observed(text) == [
        ("개념 b", "sense_negation"), ("개념 c를", "sense_negation")]


def test_english_nested_comparison_and_relative_clause_boundaries():
    text = "concept a is not a worker union but distinct from concept c, while b is affirmative."
    assert _observed(text) == [
        ("worker union", "sense_negation"), ("concept c", "sense_negation")]
    assert _observed("concept a is not a worker union that is organized locally.") == [
        ("worker union", "sense_negation")]


@pytest.mark.parametrize("text", [
    "다른 등 운동과 함께 가상 개념 a를 살핍니다.",
    "허리를 젖히지 않습니다.",
    "가상 개념 a는 흐트러지지 않는 관행입니다.",
    "이상적인 관계로 놓지 않습니다.",
    "돌려줄 필요는 없습니다.",
    "concept a does not stack.",
    "concept a is not enabled.",
    "concept a is not supported.",
    "concept a is not related to concept b.",
    "이야기를 끝내지 말고 천천히 살핍니다.",
    "가상 개념 a 자료는 많습니다.",
    "연구진은 표본을 분석하지 않았다.",
    "위원회는 안건을 검토하지 않았다.",
    ""
])
def test_ordinary_fact_negation_is_not_topical_denial(text):
    assert denied_spans(text) == []


def test_sentence_conjunction_and_decimal_boundaries():
    text = "this guide does not cover concept 3.14 but explains c. 이 문서는 개념 a를 논하지 않으며 개념 b를 설명합니다."
    assert _observed(text) == [
        ("concept 3.14", "non_coverage"), ("개념 a를", "non_coverage")]


def test_fenced_and_inline_code_are_not_prose_observations():
    text = "```text\nthis does not cover worker unions.\n```\n~~~\n개념 a를 논하지 않습니다.\n~~~\n`not a worker union` is a string. this does not cover concept c."
    assert _observed(text) == [("concept c", "non_coverage")]


def test_extreme_fence_run_is_not_materialized_as_a_clause():
    text = "`" * 1_000_000 + "\nnot a worker union.\n```\n"
    assert denied_spans(text) == []


def test_nfc_casefold_offsets_are_exact_and_input_is_not_changed():
    raw = "가상 개념 A는 개념 B가 아니라 개념 C다."
    text = unicodedata.normalize("NFC", unicodedata.normalize("NFD", raw)).casefold()
    before = text
    assert _observed(text) == [("개념 b", "sense_negation")]
    assert text == before
    for start, end, _ in denied_spans(text):
        assert 0 <= start < end <= len(text)


def test_output_cap_is_explicit_and_deterministic():
    text = "this guide does not cover worker unions.\n" * (MAX_DENIED_SPANS + 10)
    first = denied_spans(text)
    assert len(first) == MAX_DENIED_SPANS
    assert first == denied_spans(text)
    assert all(kind == "non_coverage" for _, _, kind in first)


def test_clause_and_target_spans_are_bounded_on_long_input():
    text = "x" * 20000 + " this does not cover " + "worker union " * 1000
    assert all(0 < e - s <= MAX_CLAUSE_CHARS for s, e, _ in denied_spans(text))


def test_long_delimiter_free_text_scans_in_bounded_time():
    # A large synthetic string exercises the streaming scanner, not an archive.
    text = "허구 자료 " * 1_000_000
    start = time.monotonic()
    assert denied_spans(text) == []
    assert time.monotonic() - start < 20


def test_triggerless_clauses_skip_masking_and_detailed_scans(monkeypatch):
    class UnexpectedScan:
        def sub(self, *args):
            raise AssertionError("ordinary clause reached inline-code masking")

        def finditer(self, *args):
            raise AssertionError("ordinary clause reached a detailed denial scan")

    for name in ("_INLINE_CODE", "_KO_NON_COVERAGE", "_KO_MEANING", "_KO_NOT_DOCUMENT",
                 "_KO_ABSENCE", "_KO_PIVOT", "_EN_NON_COVERAGE", "_EN_CONTRAST"):
        monkeypatch.setattr(query_polarity, name, UnexpectedScan())
    text = "가상 기록에는 오후의 풍경을 차분하게 적었습니다. the archive presents several chapters."
    assert denied_spans(text) == []


@pytest.mark.parametrize("text", [
    "이 문서는 개념 b를 다루지 않습니다.",
    "개념 b 자료는 이 안내에 포함되어 있지 않습니다.",
    "개념 a는 개념 b를 뜻하지 않습니다.",
    "개념 b를 다루는 글이 아니에요.",
    "개념 b를 다루는 글이 아닙니다.",
    "개념 b 설명이 없습니다.",
    "개념 a는 개념 b가 아니라 개념 c입니다.",
    "개념 a는 개념 b가 아닌 개념 c입니다.",
    "개념 a는 개념 b와 달리 작동합니다.",
    "개념 a는 개념 b와 구별됩니다.",
    "개념 a는 개념 b와 구분됩니다.",
    "개념 b 말고 개념 c를 살핍니다.",
    "this does not cover concept b.",
    "this doesn't cover concept b.",
    "this doesn’t cover concept b.",
    "we do not discuss concept b.",
    "we don't discuss concept b.",
    "we don’t discuss concept b.",
    "this will not explain concept b.",
    "this won't explain concept b.",
    "this won’t explain concept b.",
    "we never teach concept b.",
    "this is not about concept b.",
    "this is outside the scope of concept b.",
    "this is outside scope of concept b.",
    "there is no coverage of concept b.",
    "concept a is not a worker union.",
    "concept a is not an institution.",
    "concept a is not the institution.",
    "unlike concept b, concept a remains useful.",
    "we use concept a rather than concept b.",
    "we use concept a instead of concept b.",
    "concept a is distinct from concept b.",
    "concept a as opposed to concept b remains useful.",
])
def test_trigger_guard_preserves_each_supported_construction(text, monkeypatch):
    observed = denied_spans(text)
    assert observed

    class AlwaysScan:
        def search(self, text):
            return True

    monkeypatch.setattr(query_polarity, "_DENIAL_TRIGGER", AlwaysScan())
    assert denied_spans(text) == observed
