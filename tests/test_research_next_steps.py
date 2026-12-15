"""The single proposed next step leads somewhere the caller can actually go."""

import pytest

from local_crawler.network import CrawlerNetworkError
from test_research_handoff import handoff
from test_research_intent import SOCIAL, make as make, response, url
from pdf_factory import make_text_pdf


QUERY = "사회 운동"


async def test_a_held_pdf_is_read_with_its_own_hint(make):
    service = make([("pdf", "Museum schedule", "")])
    data = make_text_pdf(1, lambda _: "Museum schedule for the winter visit.")
    service.fetcher.routes[url("pdf")] = response("pdf", data, "application/pdf")
    result = await service.research_web("Museum schedule", urls=[url("pdf")])
    info = handoff(result)
    assert not result["sections"] and result["pages"][0]["read_document_hint"]["url_or_path"] == url("pdf")
    assert info["next_if_needed"] == "parse_document"
    assert "parse_document once with pages[0].read_document_hint" in info["action_hint"]
    assert "parse_document" in info["suggested_next_tools"]
    # The hint names a field, never source-supplied text.
    assert url("pdf") not in info["action_hint"]


async def test_returned_sections_still_come_first_over_a_held_pdf(make):
    service = make([("social", QUERY, SOCIAL), ("pdf", QUERY, "")])
    service.fetcher.routes[url("pdf")] = response("pdf", make_text_pdf(1, lambda _: "사회 운동 자료"),
                                                  "application/pdf")
    info = handoff(await service.research_web(QUERY, urls=[url("social"), url("pdf")]))
    assert info["action_hint"].index("cite their URLs and stop") < info["action_hint"].index("parse_document")


@pytest.mark.parametrize("scope", [{"category": "admissions"}, {"domains": ["example.org"]}])
async def test_an_empty_scoped_search_proposes_one_unscoped_retry(make, scope):
    service = make([])
    result = await service.research_web("Sample State University transfer application fee", **scope)
    info = handoff(result)
    assert result["status"] == "no_results" and not result["candidates"]
    assert info["next_if_needed"] == "research_web" and "research_web" in info["suggested_next_tools"]
    assert "stop without repeating" not in info["action_hint"]
    assert "category='all'" in info["action_hint"] and "without domains" in info["action_hint"]


async def test_an_empty_unscoped_search_still_stops(make):
    info = handoff(await make([]).research_web("Sample State University transfer application fee"))
    assert info["next_if_needed"] == "disclose_limits"


async def test_a_refused_read_is_reported_once(make):
    service = make([("blocked", QUERY, SOCIAL), ("social", QUERY, SOCIAL)])
    service.fetcher.routes[url("blocked")] = CrawlerNetworkError("denied", url=url("blocked"), status_code=403)
    result = await service.research_web(QUERY, urls=[url("blocked"), url("social")])
    rows = [row for row in result["failed_urls"] if row["url"] == url("blocked")]
    assert [row["status"] for row in rows] == ["http_403"]
    # The other address on the refusing host is stopped, not fetched, and reported once too.
    assert len({row["url"] for row in result["failed_urls"]}) == len(result["failed_urls"])
    assert handoff(result)["evidence_counts"]["failed_urls"] == len(result["failed_urls"])
