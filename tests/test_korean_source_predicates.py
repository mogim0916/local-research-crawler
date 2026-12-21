"""Synthetic Korean predicate evidence in the source, independent of candidate ranking."""

from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import (
    build_query_plan,
    evaluate_document_alignment,
    section_alignment,
)


QUERY = "공유 자료 이름 변경 후 전달 예외"
BODY = "공유 자료의 이름을 변경할 수 있습니다. 그 후 전달 절차의 예외를 확인하세요."


def page(body, name="guide"):
    return {"url": f"https://example.test/{name}", "title": "도움말", "markdown": body,
            "devdocs": {"content_sha256": sha256(body.encode()).hexdigest()}}


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_a_source_predicate_survives_another_pages_literal_match(form):
    body = normalize(form, BODY)
    other = page("공유 자료 이름 변경 후 전달 예외 목록을 확인하세요.", "other")
    source = page(body)
    result = DevDocs(None, registry=[]).select_sections([other, source], QUERY)
    assert {row["url"] for row in result["sections"]} == {source["url"], other["url"]}
    row = next(row for row in result["sections"] if row["url"] == source["url"])
    assert row["text"] == body[slice(*row["char_range"])] == body
    assert row["content_sha256"] == sha256(body.encode()).hexdigest()
    assert row["intent_alignment"] == {"level": "strong", "document_level": "strong"}
    assert not result["alignments"][1]["semantic_truth_verified"]


@pytest.mark.parametrize(("query", "text"), [
    ("이름 변경", "이름이 변경됩니다."),
    ("이름 변경을", "이름을 변경한 뒤 저장하세요."),
    ("서류 제출해야", "서류를 제출하면 접수가 끝납니다."),
    ("주소 등록", "주소를 등록합니다."),
    ("신청 처리", "신청이 처리될 예정입니다."),
    ("이름 변경?", "# 사용 방법\n\n**이름을** 변경할 수 있습니다."),
])
def test_whole_source_predicate_supports_the_original_concept(query, text):
    plan = build_query_plan(query)
    doc = evaluate_document_alignment(page(text), plan)
    assert plan.raw_query == plan.provider_query == query
    assert doc["matched_terms"] == list(plan.core_terms)
    assert not doc["weak_short_terms"] and doc["support_level"] in {"strong", "moderate"}
    assert section_alignment(text, [], plan, doc)["level"] == "strong"


@pytest.mark.parametrize(("term", "word"), [
    ("일", "일할"), ("변경", "재변경할"), ("변경", "변경할인"), ("변경", "변경된사항"),
    ("변경", "ID변경할"), ("변경", "ID.변경할"), ("변경", "_변경할"),
    ("변경", "변경할_코드"), ("변경", "변경할2"), ("변경", "변경할-id"),
    ("변경", "변경할.exe"), ("운동", "운동장"), ("사회", "사회적"),
])
def test_short_hangul_or_part_of_a_longer_word_stays_weak(term, word):
    plan = build_query_plan(f"이름 {term}")
    body = f"이름을 {word} 수 있습니다."
    doc = evaluate_document_alignment(page(body), plan)
    assert doc["reason"] == "short_compound_only" and doc["weak_short_terms"] == [term]
    assert section_alignment(body, [], plan, doc)["weak_short_terms"] == [term]


@pytest.mark.parametrize("text", [
    "이름을 변경할 수 없습니다.", "이름을 변경하지 않습니다.", "이름을 변경하지 마세요.",
    "이름을 변경할\n수 없습니다.", "이름을 변경하면 안됩니다.",
    "“절차 안내. 이름을 변경할 수 있습니다. 인용 끝.”",
    "『절차 안내. 이름을 변경할 수 있습니다. 인용 끝.』",
    "| 이름을 변경할 수 있습니다. |",
    "# 이름을 변경할 수 있나요?\n\n고객센터로 문의하세요.",
    "이름을 `직접 변경할 수` 있습니다.", "```\n이름을 변경할 수 있습니다.\n```",
    "인용문은 “이름을 변경할 수 있습니다.”입니다.", "> 이름을 변경할 수 있습니다.",
    "이름을 <code>직접 변경할 수</code> 있습니다.",
])
def test_negative_or_protected_text_cannot_lift_a_hold(text):
    plan = build_query_plan("이름 변경")
    doc = evaluate_document_alignment(page(text), plan)
    assert doc["reason"] == "short_compound_only"
    assert section_alignment(text, [], plan, doc)["level"] == "weak"


@pytest.mark.parametrize(("query", "hints", "extra", "reason"), [
    ('이름 "변경"', {}, "", "short_compound_only"),
    ("이름 `변경`", {}, "", "short_compound_only"),
    ("이름 변경", {"must_include": ["변경"]}, "", "short_compound_only"),
    ("이름 변경", {"must_include": ["본인 인증"]}, "", "missing_must_include"),
    ("이름", {"context": "변경"}, "", "unverified_bare_context"),
    ("이름 변경", {"exclude_terms": ["외부"]}, "외부 접속과 외부 전송.", "excluded_by_intent"),
    ("이름 변경 2026학년도", {}, "2025학년도 안내.", "scope_mismatch"),
    ("공유 자료 이름 변경 2026년", {}, "2025년 안내.", "short_compound_only"),
    ("공유 자료 이름 변경 XR2", {}, "XR20 안내.", "short_compound_only"),
])
def test_predicates_do_not_replace_other_requirements(query, hints, extra, reason):
    doc = evaluate_document_alignment(page(BODY + " " + extra), build_query_plan(query, **hints))
    assert doc["reason"] == reason


@pytest.mark.parametrize(("query", "body"), [
    ("변경 변경할", "변경할 수 있습니다."),
    ("등 변경", "가로등 색을 변경할 수 있습니다."),
    ("이름 변경", "코드이름을 변경할 수 있습니다."),
    ("이름 변경", "이름.exe 변경할 수 있습니다."),
    ("이름 변경", "이름-항목 변경할 수 있습니다."),
    ("이름 변경", "이름의.메타 변경할 수 있습니다."),
    ("이름 변경", "이름만 따로 기록하세요. 숫자를 변경할 수 있습니다."),
])
def test_the_predicate_needs_a_distinct_nearby_concept(query, body):
    doc = evaluate_document_alignment(page(body), build_query_plan(query))
    assert doc["reason"] == "short_compound_only"


@pytest.mark.parametrize("kind", ["metadata_observation", "collection_record"])
def test_metadata_cannot_supply_a_body_predicate(kind):
    plan = build_query_plan("이름 변경")
    record = dict(page("이름을 변경할 수 있습니다."), content_kind=kind)
    doc = evaluate_document_alignment(record, plan)
    assert doc["reason"] == "short_compound_only"
    assert section_alignment(record["markdown"], [], plan, doc)["level"] == "weak"


def test_topical_denial_is_still_a_rejection():
    doc = evaluate_document_alignment(
        page("이 문서는 이름을 변경할 수 있는 조건을 다루지 않습니다."), build_query_plan("이름 변경")
    )
    assert not doc["eligible"] and doc["reason"] == "topical_denial_conflict"
    assert doc["denied_only_terms"] == ["이름", "변경"]
