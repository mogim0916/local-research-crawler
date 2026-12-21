"""Only suggest reading a specific table. The suggestion supplies no evidence."""

import pytest

from local_crawler import universal_research as research
from local_crawler._research_handoff import project_handoff
from local_crawler.network import FetchResult
from test_korean_institutional_reading import leads, service_with
from test_korean_table_lookup import INTRO, QUERY, TABLE
from test_research_handoff import handoff
from test_research_intent import archive_count, make as make


ARTICLE = "data.haesol.re.kr/food/north"
HOME = "www.haesol.re.kr/"
CHART = "data.haesol.re.kr/food/measures"
TITLE = "북부의 숙성 특성 | 북부 | 발효식품 | 농업연구 | 생활지식"
SUMMARY = "북부의 숙성 기간과 맛의 관계를 살펴보았다. 시료 중에는 단맛이 오래 남는 것도 있었다."


def source(make, request):
    rows = leads([
        (ARTICLE, TITLE, SUMMARY),
        (HOME, "HAESOL - 해솔연구원", "해솔연구원은 다양한 연구를 진행하고 있습니다."),
        (CHART, "시료들의 측정값 | 발효식품 | 농업연구", "발효식품 시료 표Ⅰ 발효식품 시료 표Ⅱ"),
    ])
    service = service_with(make, rows, request)
    for index, content in [(0, f"<p>{SUMMARY}</p>"), (2, INTRO + TABLE)]:
        url, title = rows[index]["url"], rows[index]["title"]
        raw = f"<html><head><title>{title}</title></head><body>{content}</body></html>".encode()
        service.fetcher.routes[url] = FetchResult(url, raw, "text/html;charset=UTF-8", 200)
    return service


@pytest.mark.parametrize("save", [False, True])
async def test_hint_changes_only_the_next_step_and_requires_an_explicit_second_call(make, request, save):
    service = source(make, request)
    result = await service.research_web(QUERY, max_pages=1, save_to_archive=save)
    info = handoff(result)
    assert [u for u, _ in service.fetcher.calls] == ["https://" + ARTICLE]
    assert result["limits"]["candidate_reads"] == 1
    assert info["evidence_counts"]["weak_sections"] == len(result["sections"]) == 1
    assert info["next_if_needed"] == "research_web"
    assert "urls=[candidates[2].url]" in info["action_hint"] and "max_pages=1" in info["action_hint"]
    assert "once" in info["action_hint"] and "metadata only" in info["action_hint"]
    assert ("save_to_archive=False" in info["action_hint"]) == (not save)
    assert all(value not in info["action_hint"] for value in (QUERY, CHART, TITLE, SUMMARY))
    row = result["candidates"][2]
    assert row["url"] == "https://" + CHART and not row["fetched"] and not row.get("read_attempted")
    followup = await service.research_web(QUERY, urls=[row["url"]], max_pages=1, save_to_archive=save)
    assert [item["text"] for item in followup["sections"] if item.get("table_evidence")] == ["<td>7.20</td>"]
    assert len(service.fetcher.calls) == 2 and service.discovery._search_ddgs.await_count == 1
    if not save:
        assert not archive_count(service)


@pytest.mark.parametrize("query, options", [
    (QUERY.replace("며칠인지", "어떤지"), {}),
    (QUERY.replace("며칠인지", "몇 개월인지"), {}),
    (QUERY.replace("며칠인지", "몇 명인지"), {}),
    (QUERY.replace("며칠인지", "몇 퍼센트인지"), {}),
    (QUERY.replace("해솔연구원 자료에서 ", ""), {}),
    (QUERY.replace("해솔연구원", "별빛연구원"), {}),
    (QUERY.replace("북부의", "북부의 평균"), {}),
    (QUERY.replace("북부의", "남부와 비교해 북부의"), {}),
    (QUERY.replace("북부의", "‘북부’의"), {}),
    (QUERY, {"must_include": ["숙성"]}),
    (QUERY, {"exclude_terms": ["단맛"]}),
    (QUERY, {"context": "시료"}),
    (QUERY, {"domains": ["haesol.re.kr"]}),
    (QUERY, {"category": "news"}),
    (QUERY, {"language": "en"}),
    (QUERY, {"include_candidates": False}),
])
async def test_no_table_override_for_another_request(make, request, query, options):
    service = source(make, request)
    result = await service.research_web(query, max_pages=1, save_to_archive=False, **options)
    assert "urls=[" not in handoff(result)["action_hint"]
    assert len(service.fetcher.calls) == 1 and not archive_count(service)


@pytest.mark.parametrize("step", ["clarify", "read_archive", "parse_document", "scrape_url"])
async def test_existing_priorities_and_supported_sections_take_precedence(make, request, step):
    result = await source(make, request).research_web(QUERY, max_pages=1)
    assert handoff(result)["next_if_needed"] == "research_web"
    page, section = result["pages"][0], result["sections"][0]
    if step == "clarify":
        result["intent_diagnostics"]["clarification_needed"] = True
    elif step == "read_archive":
        section["continue"] = {"reader": "read_archive", "url": section["url"], "offset": 10,
                               "expected_content_sha256": section["content_sha256"]}
    elif step == "parse_document":
        page["read_document_hint"] = {"url_or_path": page["url"]}
    else:
        section["intent_alignment"]["level"] = "medium"
    project_handoff(result)
    assert handoff(result)["next_if_needed"] == step and "urls=[" not in handoff(result)["action_hint"]


@pytest.mark.parametrize("where, change", [
    ("home", {"url": "https://www.haesol.re.kr.example.test/"}),
    ("home", {"title": "이웃해솔연구원"}),
    ("home", {"snippet": "가람연구원의 자료입니다."}),
    ("page", {"title": TITLE.replace("북부", "남부")}),
    ("page", {"title": TITLE + " | 가람연구원"}),
    ("page", {"final_url": "https://other.haesol.re.kr/food/north"}),
    ("section", {"text": SUMMARY.replace("숙성 기간", "배송 지점")}),
    ("section", {"text": SUMMARY.replace("시료", "원료")}),
    ("section", {"quote_omission_reason": "incomplete_sentence"}),
    ("section", {"unconfirmed_scope": True}),
    ("lead", {"url": "https://other.haesol.re.kr/food/measures"}),
    ("lead", {"url": "http://" + CHART}),
    ("lead", {"url": "https://" + CHART + "?url=https%3A%2F%2Fexample.test"}),
    ("lead", {"snippet": "발효식품 시료 표준"}),
    ("lead", {"snippet": "발효식품 시료 표1 재료 표2"}),
    ("lead", {"snippet": "발효식품 시료 표1 미제공"}),
    ("lead", {"snippet": "‘발효식품 시료 표1’"}),
    ("lead", {"title": "시료들의 측정값 | 식품 | 농업연구"}),
    ("lead", {"title": "시료들의 보관 위치 | 발효식품 | 농업연구"}),
    ("lead", {"title": "가람연구원 시료들의 측정값 | 발효식품 | 농업연구"}),
    ("lead", {"title_generated": True}),
    ("lead", {"read_attempted": True}),
    ("lead", {"fetched": True}),
    ("lead", {"followup_blocked_reason": "source_host_stopped"}),
    ("lead", {"snippet_omission_reason": "pdf_no_extracted_text"}),
    ("alignment", {"scope_fit": "mismatch"}),
    ("alignment", {"denied_only_terms": ["숙성"]}),
    ("attempt", {"retry_after_s": 60}),
    ("limits", {"limits_reached": ["page_selection_limit", "download_byte_limit"]}),
    ("limits", {"pages_total": 2}),
    ("result", {"failed_urls": [{"url": "https://" + CHART, "status": "http_429"}]}),
])
async def test_incomplete_or_conflicting_support_keeps_the_existing_hint(make, request, where, change):
    result = await source(make, request).research_web(QUERY, max_pages=1, save_to_archive=False)
    assert handoff(result)["next_if_needed"] == "research_web"
    _, home, lead = result["candidates"]
    targets = {"home": home, "page": result["pages"][0], "section": result["sections"][0],
               "lead": lead, "alignment": lead["intent_alignment"], "attempt": result["discovery"]["attempts"][0],
               "limits": result["limits"], "result": result}
    targets[where].update(change)
    if where == "result":
        result["limits"]["failed_urls_total"] = 1
    project_handoff(result)
    info = handoff(result)
    assert info["next_if_needed"] == "scrape_url" and "candidates[1].url" in info["action_hint"]


async def test_second_possible_table_or_byte_cap_withdraws_the_specific_lead(make, request, monkeypatch):
    result = await source(make, request).research_web(QUERY, max_pages=1, save_to_archive=False)
    assert "candidates[2].url" in handoff(result)["action_hint"]
    result["candidates"].append(dict(result["candidates"][2], url="https://" + CHART + "-other"))
    result["intent_diagnostics"]["candidate_filter"]["total"] += 1
    project_handoff(result)
    assert handoff(result)["next_if_needed"] == "scrape_url"
    monkeypatch.setattr(research, "RESPONSE_BYTES", research._size(result) - 1)
    trimmed = research._bounded(result)
    assert len(trimmed["candidates"]) == 3 and handoff(trimmed)["omitted"]["candidates"] == 1
    assert handoff(trimmed)["next_if_needed"] == "scrape_url"
    assert research._size(trimmed) <= research.RESPONSE_BYTES
