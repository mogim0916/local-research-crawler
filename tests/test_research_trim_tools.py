"""Every suggested research tool must still have a delivered target."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from local_crawler import universal_research as research
from local_crawler.documents import PDF_QUOTE_HOLD
from pdf_factory import make_text_pdf
from test_research_handoff import QUERY, handoff, sha
from test_research_intent import SOCIAL, archive_count, make as make, response, url
from test_research_intent_r6 import WEAK


def with_pdf(make, spec):
    service = make([*spec, ("pdf", "Museum schedule", "")])
    raw = make_text_pdf(1, lambda _: "Museum schedule for the winter visit.")
    service.fetcher.routes[url("pdf")] = response("pdf", raw, "application/pdf")
    return service


@pytest.mark.parametrize("saved", [True, False])
@pytest.mark.parametrize("lead", ["pdf", "unread", "weak"])
async def test_cap_removes_tools_for_hidden_leads_but_keeps_limits_and_cursor(make, monkeypatch, lead, saved):
    # Compare identical projection inputs before and after the final archive check.
    now = research.time.monotonic()
    monkeypatch.setattr(research, "time", SimpleNamespace(monotonic=lambda: now))
    spec = [(str(i), QUERY, f"# 사회 운동 {i}\n\n" + f"사회 운동에 참여했던 시민들은 매년 기록을 남겼다. {i} " * 300)
            for i in range(4)]
    if lead == "pdf":
        service = with_pdf(make, spec)
    else:
        service = make([*spec, (lead, QUERY, WEAK if lead == "weak" else SOCIAL)])
    count = 4 if lead == "unread" else 5
    addresses = [url(name) for name, _, _ in spec] + [url(lead)]
    bounded = research._bounded
    inputs = []

    def capture(data):
        inputs.append(deepcopy(data))
        return bounded(data)

    monkeypatch.setattr(research, "_bounded", capture)
    result = await service.research_web(QUERY, urls=addresses, max_pages=count,
                                        max_chars_per_section=10000, save_to_archive=saved)
    info = handoff(result)
    assert result["truncated"] and result["status"] == "partial" and "response_byte_limit" in result["warnings"]
    assert info["evidence_counts"]["source_passages"] == len(result["sections"]) == 1
    assert not result["candidates"] and info["omitted"]["candidates"] == 5
    assert info["omitted"]["sections"] == 3 and info["omitted"]["pages"] == count - len(result["pages"])
    assert url(lead) not in [p["url"] for p in result["pages"]]
    assert not result["unverified_excerpts"] and info["evidence_counts"]["held_pages"] == 0
    if lead == "pdf":
        assert PDF_QUOTE_HOLD in result["warnings"] and PDF_QUOTE_HOLD in info["reasons"]
        assert result["limits"]["pdf_extractions_withheld"] == 1 and "rendered original" in info["action_hint"]
    elif lead == "unread":
        assert info["unread_candidates_count"] == result["limits"]["followup_candidates_count"] == 1
        assert info["evidence_counts"]["unread_candidates"] == 0
    else:
        assert info["omitted"]["unverified_excerpts"] == 1
        assert info["weak_eligible_without_excerpt_count"] == info["weak_eligible_omitted_from_sections_count"] == 1
    cursor = result["continue"]
    assert (cursor["url"], cursor["offset"]) == (url("1"), 0)
    if saved:
        assert cursor["reader"] == info["next_if_needed"] == "read_archive"
        digest = info["continue_content_sha256"]
        assert digest == sha(spec[1][2])
        reopened = service.read_archive(cursor["url"], offset=cursor["offset"], expected_content_sha256=digest)
        assert reopened["markdown"] == spec[1][2]
    else:
        assert cursor["reader"] == "source_url" and "continue_content_sha256" not in info
        assert info["next_if_needed"] == "disclose_limits"
        assert not any(row.get("read_archive_hint") for row in result["pages"] + result["sections"])
        assert not service.originals.root.exists()
    assert archive_count(service) == (count if saved else 0)
    assert [call[0] for call in service.fetcher.calls] == addresses[:count]
    assert result["limits"]["logical_fetch_calls"] == count
    assert info["suggested_next_tools"] == (["read_archive"] if saved else [])
    original, = inputs
    assert bounded(original) == result


@pytest.mark.parametrize("visible", [True, False])
async def test_visible_pdf_and_only_visible_followup_suggestions(make, visible):
    service = with_pdf(make, [])
    addresses = [url("pdf"), url("later")]
    result = await service.research_web("Museum schedule", urls=addresses, max_pages=1,
                                        include_candidates=visible, save_to_archive=False)
    info = handoff(result)
    assert info["evidence_counts"]["held_pages"] == 1 and info["unread_candidates_count"] == 1
    assert result["pages"][0]["read_document_hint"] == {"url_or_path": addresses[0]}
    # The captured but withheld PDF comes before a lower-ranked unread lead.
    assert info["next_if_needed"] == "parse_document"
    assert "pages[0].read_document_hint" in info["action_hint"]
    assert info["suggested_next_tools"] == (["scrape_url", "research_web"] if visible else []) + ["parse_document"]
    assert [call[0] for call in service.fetcher.calls] == addresses[:1]
    assert not archive_count(service)


@pytest.mark.parametrize("pdf", [False, True])
async def test_hidden_saved_page_requires_an_addressable_cursor(make, monkeypatch, pdf):
    service = with_pdf(make, [("body", QUERY, SOCIAL)])
    address = url("pdf" if pdf else "body")
    monkeypatch.setattr(research, "RESPONSE_BYTES", 4250)
    result = await service.research_web(QUERY, urls=[address])
    info = handoff(result)
    assert not result["pages"] and not result["sections"] and info["omitted"]["pages"] == 1
    assert archive_count(service) == len(service.fetcher.calls) == 1
    if pdf:
        assert not result.get("continue") and "continue_content_sha256" not in info
        assert info["next_if_needed"] == "disclose_limits" and not info["suggested_next_tools"]
        assert PDF_QUOTE_HOLD in result["warnings"] and info["evidence_counts"]["held_pages"] == 0
    else:
        assert info["suggested_next_tools"] == ["read_archive"] and info["next_if_needed"] == "read_archive"
        assert result["continue"] == {"reader": "read_archive", "url": address, "offset": 0}
        assert info["continue_content_sha256"] == sha(SOCIAL)
