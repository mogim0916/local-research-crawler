import hashlib

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.decision_rerank import DecisionReranker
from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import build_query_plan, evaluate_document_alignment


def _page(markdown, *, url="https://scope.example.test/guide", title="Admissions handbook"):
    return {"markdown": markdown, "url": url, "final_url": url, "title": title,
            "devdocs": {"content_sha256": hashlib.sha256(markdown.encode()).hexdigest()}}


def _select(markdown, query, *, size=500, limit=1, title="Admissions handbook", **hints):
    page = _page(markdown, title=title)
    return DevDocs(None).select_sections(
        [page], query, plan=build_query_plan(query, **hints),
        max_chars_per_section=size, max_sections=limit,
    )["sections"]


@pytest.mark.parametrize("size", [500, 1200, 4000])
@pytest.mark.parametrize("wrong_first", [True, False])
def test_long_slide_competes_with_short_sibling_using_exact_source_scope(size, wrong_first):
    right = ("[2027학년도 한별대학교 대학 입학 안내](https://scope.example.test/slides/1)\n"
             "            " + "대학 생활에 관한 보충 설명입니다. " * 250
             + "수시모집 지역균형전형은 고등학교 졸업예정자의 학교장 추천을 받습니다. "
             "고교별 추천 정원은 2명입니다. "
             "수시모집 일반전형은 고교별 추천 정원 6명에 관한 별도 예시를 제공합니다. "
             "정시모집 지역균형전형은 별도의 정원 규칙을 따릅니다. "
             "수시모집 지역균형전형과 달리 졸업자 12명도 추천받을 수 있습니다. "
             + "대학 생활에 관한 후속 설명입니다. " * 250)
    wrong = ("[2028학년도 두별대학교 수시 일반전형](https://scope.example.test/slides/2)\n"
             "            수시모집 일반전형은 고교별 추천 정원이 9명입니다.")
    slides = (wrong, right) if wrong_first else (right, wrong)
    body = "# 입학 영상\n\n" + "\n\n".join(slides)
    query = "한별대학교 2027학년도 수시 지역균형전형 고교별 추천 정원과 졸업예정자"
    [result] = _select(body, query, size=size, must_include=["2027학년도", "지역균형전형"])
    start, end = result["char_range"]
    assert body[start:end] == result["text"]
    assert end - start <= size
    assert "고교별 추천 정원은 2명" in result["text"]
    assert all(number not in result["text"] for number in ("9명", "6명", "12명"))
    assert result["academic_years"] == []
    assert "2027학년도" not in result["matched_terms"]
    evidence = {row["kind"]: row for row in result["scope_evidence"]}
    assert body[slice(*evidence["academic_year"]["char_range"])] == "2027"
    assert evidence["academic_year"]["char_range"][1] < start
    assert body[slice(*evidence["institution"]["char_range"])] == "한별대학교"
    assert body[slice(*evidence["program"]["char_range"])] == "지역균형전형"
    assert not result["unconfirmed_scope"]


def test_wrong_identity_in_prose_and_footer_cannot_inherit_parent_label():
    body = (
        "# 2027 admissions — Alder University\n\n"
        "Alder University requires the signed recommendation by 8 May.\n\n"
        "Birch University requires the signed recommendation by 12 August.\n\n"
        "<footer>Alder University 2027 admissions recommendation 36 October.</footer>\n"
    )
    [result] = _select(body, "Alder University 2027 admissions signed recommendation deadline")
    assert "8 May" in result["text"]
    assert "12 August" not in result["text"]
    assert "36 October" not in result["text"]


def test_unidentified_scope_stays_unknown_and_different_event_date_can_refute():
    body = "# Opera Hall opening\n\nThe Opera Hall opened on 12 June 2006 after restoration.\n"
    [result] = _select(body, "Did the Opera Hall open on 10 May 2005?")
    assert "12 June 2006" in result["text"]
    assert "scope_evidence" not in result
    [result] = _select(body, "Opera Hall opening during 2025 academic year")
    assert result["unconfirmed_scope"] == ["academic_year"]
    assert result["scope_evidence"] == []


@pytest.mark.parametrize("comparison", ["version 3.1 and version 3.2", "version 3.1 vs 3.2"])
def test_two_versions_get_separate_source_windows_even_when_one_scores_higher(comparison):
    body = (
        "# Tool release notes\n\n"
        "## Version 3.2\n\n"
        "The Tool upload queue has a retry limit of five attempts per file.\n\n"
        "## Version 3.2 upload queue\n\n"
        "The upload queue retry limit and upload queue behavior are described again.\n\n"
        "## Version 3.1\n\n"
        "The Tool upload queue has a retry limit of two attempts per file.\n"
    )
    results = _select(body, f"Compare Tool {comparison} upload queue retry limit", limit=2)
    assert {item["value"] for section in results for item in section["scope_evidence"]
            if item["kind"] == "version"} == {"3.1", "3.2"}
    for result in results:
        assert body[slice(*result["char_range"])] == result["text"]
        assert ("two attempts" in result["text"]) != ("five attempts" in result["text"] or "again" in result["text"])
        assert len(result["scope_evidence"]) == 1


@pytest.mark.parametrize("paragraph,eligible", [
    ("The wrapper raises a {ref} after collecting all child failures.", True),
    ("This page does not cover {ref} as a supported exception mechanism.", False),
    ("{ref}", False),
    ("# {ref}\n\nThe wrapper reports several child failures in one call.", False),
    ("The wrapper raises a `GroupedError` after collecting all child failures.", False),
    ("<div hidden><p>The wrapper raises a {ref} after collecting all child failures.</p></div>", False),
    ("<table><tr><td data-type='GroupedError'>child failure</td></tr></table>", False),
    ("The example uses $GroupedError$ only as a placeholder name in math.", False),
    ("The example calls {wrong_anchor} after collecting all child failures.", False),
    ("The example calls {wrong_version} after collecting all child failures.", False),
])
def test_documented_inline_reference_is_narrow_positive_body_evidence(paragraph, eligible):
    source_url = "https://scope.example.test/tool/3.1/library/child.html"
    ref_url = "https://scope.example.test/tool/3.1/errors.html#GroupedError"
    body = "The wrapper handles child failures.\n\n" + paragraph.format(
        ref=f"[`GroupedError`]({ref_url})",
        wrong_anchor=f"[`GroupedError`]({ref_url.replace('#GroupedError', '#unrelated')})",
        wrong_version=f"[`GroupedError`]({ref_url.replace('/3.1/', '/3.2/')})",
    )
    alignment = evaluate_document_alignment(_page(body, url=source_url),
        build_query_plan("Tool 3.1 child failures GroupedError", must_include=["GroupedError"]))
    assert alignment["eligible"] is eligible
    assert alignment.get("inline_api_references") == ({"GroupedError": ref_url} if eligible else None)


@pytest.mark.parametrize("outcome,expected", [
    (-0.2, {}), (101, {}), (False, {}), (0, {("https://scope.example.test/guide", 0, 5): 0.0}),
    ("transport_failure", {}),
])
async def test_model_explicit_zero_stays_distinct_from_errors(outcome, expected):
    def transport(_request):
        if outcome == "transport_failure":
            raise httpx.ReadError("offline mock")
        return httpx.Response(200, json={"answers": [
            {"name": "sec_0", "type": "predicate", "probability": outcome}
        ]})

    reranker = DecisionReranker(Settings(decisions_api="on", openai_api_key="mock"), transport=transport)
    trace = reranker.new_trace()
    try:
        assert await reranker.rerank_sections(
            [{"url": "https://scope.example.test/guide", "char_range": [0, 5], "text": "topic"}],
            build_query_plan("topic"), trace=trace,
        ) == expected
        assert trace.used is (outcome != "transport_failure")
    finally:
        await reranker.aclose()
