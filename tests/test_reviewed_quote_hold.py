"""Exact review decisions withhold automatic evidence without deleting a source."""

from hashlib import sha256
from unittest.mock import AsyncMock

import pytest

from local_crawler import review_registry
from local_crawler.devdocs import DevDocs
from test_corpus_review_overlay import captured, decision, evidence
from test_html_encoding import source
from test_research_intent import SOCIAL, archive_count, make as make, response, url
from test_research_intent_r6 import WEAK


QUERY = "사회 운동"
ROOT = "https://intent.example.test/"
HOLD = "reviewed_extraction_hold"
REASON = "The original contradicts the extracted text."


def review(monkeypatch, body=SOCIAL, *, action="hold_extraction", raw_sha256=None):
    digest = sha256(body.encode()).hexdigest()
    finding = decision(captured("fixture", raw_sha256=raw_sha256 or digest), action,
                       applies_to="literal_markdown", markdown_sha256=digest,
                       evidence={"source_url": url("held")}, reason=REASON)
    monkeypatch.setattr(review_registry, "_evidence", lambda: evidence(finding))
    return digest


async def test_review_applies_before_save_and_on_reuse_but_preserves_manual_access(make, monkeypatch):
    digest = review(monkeypatch)
    service = make([("held", QUERY, SOCIAL)])
    for save, cached in ((False, False), (True, False), (True, True)):
        result = await service.research_web(QUERY, urls=[url("held")], save_to_archive=save)
        assert result["sections"] == result["unverified_excerpts"] == []
        assert result["status"] == "partial" and HOLD in result["warnings"]
        assert "continue" not in result and not result["rejected_pages"]
        assert result["limits"]["pages_accepted"] == 0 and result["limits"]["pages_read"] == 1
        page, = result["pages"]
        assert page["cached"] is cached and page["archive_saved"] is save
        assert page["content_sha256"] == page["raw_sha256"] == digest
        assert page["quality"]["body_usable"] is False and REASON in page["warnings"]
        assert page["evidence_kind"] == "limited_text" and page["quote_eligible"] is False
        assert page["section_omission_reason"] == page["intent_alignment"]["reason"] == HOLD
        assert page["intent_alignment"]["eligible"] is False
        handoff = result["intent_diagnostics"]["caller_handoff"]
        assert HOLD in handoff["reasons"] and handoff["evidence_counts"]["held_pages"] == 1
        assert handoff["evidence_counts"]["source_passages"] == 0
        assert "cite their URLs" not in handoff["action_hint"]
        if not save:
            assert "read_archive_hint" not in page and not archive_count(service)
            assert not service.originals.root.exists()
        else:
            assert page["read_archive_hint"]["expected_content_sha256"] == digest
            reopened = service.read_archive(**page["read_archive_hint"])
            assert reopened["markdown"] == SOCIAL and reopened["content_sha256"] == digest
            assert reopened["quote_eligible"] is False and reopened["quote_omission_reason"] == HOLD
            assert REASON in reopened["warnings"]
            assert service.originals.read(service.archive.get_stored(url("held"), 3600)["original"]) == SOCIAL.encode()
    assert len(service.fetcher.calls) == 2


async def test_discovery_does_not_auto_save_a_held_match_or_cite_its_snippet(make, monkeypatch):
    review(monkeypatch)
    service = make([("held", QUERY, SOCIAL)])
    result = await service.research_web(QUERY)
    page, = result["pages"]
    assert not page["archive_saved"] and "read_archive_hint" not in page
    assert not result["sections"] and HOLD in result["warnings"]
    assert not result["candidates"][0]["snippet"]
    assert not archive_count(service) and not service.originals.root.exists()
    batch, = (await service.batch_scrape([url("held")], save_to_archive=False))["pages"]
    assert batch["status"] == "held" and batch["quote_omission_reason"] == HOLD
    assert "markdown" not in batch


async def test_held_text_does_not_reach_document_or_section_reranking(make, monkeypatch):
    review(monkeypatch)
    service = make([("held", QUERY, SOCIAL), ("ok", QUERY, SOCIAL + " 새 판입니다.")])
    reranker = service.decision_reranker
    monkeypatch.setattr(reranker, "enabled", True)
    documents, sections = AsyncMock(return_value={}), AsyncMock(return_value={})
    monkeypatch.setattr(reranker, "evaluate_documents", documents)
    monkeypatch.setattr(reranker, "rerank_sections", sections)
    result = await service.research_web(QUERY, urls=[url("held"), url("ok")], save_to_archive=False)
    assert [page["url"] for page in documents.await_args.args[0]] == [url("ok")]
    assert list(documents.await_args.args[1]) == [url("ok")]
    assert {row["url"] for row in sections.await_args.args[0]} == {url("ok")}
    assert {row["url"] for row in result["sections"]} == {url("ok")}


async def test_held_weak_text_cannot_return_as_a_fallback_or_candidate_snippet(make, monkeypatch):
    review(monkeypatch, WEAK)
    service = make([("held", "사회적 운동", WEAK), ("ok", QUERY, SOCIAL)])
    result = await service.research_web(QUERY, max_pages=2, save_to_archive=False)
    assert result["limits"]["pages_read"] == 2
    assert {row["url"] for row in result["sections"]} == {url("ok")}
    assert not result["unverified_excerpts"] and result["limits"]["unverified_excerpts_total"] == 0
    candidates = {row["url"]: row for row in result["candidates"]}
    assert candidates[url("held")]["snippet"] == ""
    assert candidates[url("held")]["snippet_omission_reason"] == HOLD
    assert candidates[url("ok")]["snippet"] == SOCIAL


@pytest.mark.parametrize("late_review", [False, True])
async def test_automatic_previews_respect_review_even_for_an_older_archive(make, monkeypatch, late_review):
    service = make([("held", QUERY, SOCIAL)])
    if late_review:
        initial = await service.query_docs(QUERY, root_url=ROOT, urls=[url("held")])
        assert initial["sections"] and service.search_archive("시민의")[0]["excerpt"]
    digest = review(monkeypatch)
    docs = await service.query_docs(QUERY, root_url=ROOT, urls=[url("held")])
    assert docs["status"] == "partial" and not docs["sections"] and HOLD in docs["warnings"]
    page, = docs["pages"]
    assert page["section_omission_reason"] == HOLD and page["quote_eligible"] is False
    assert page["content_sha256"] == digest and REASON in page["warnings"]
    hit, = service.search_archive("시민의")
    crawl, = (await service.crawl_docs(url("held"), max_depth=0))["results"]
    for row in (hit, crawl):
        assert row["url"] == url("held") and row["excerpt"] is None
        assert not row["quote_eligible"] and row["excerpt_omission_reason"] == HOLD
    direct = await service.scrape_url(url("held"))
    assert direct["markdown"] == SOCIAL and REASON in direct["warnings"]
    assert not direct["quote_eligible"] and direct["quote_omission_reason"] == HOLD
    assert len(service.fetcher.calls) == 1


async def test_replaying_stale_html_rechecks_the_new_extraction_before_a_crawl_preview(make, monkeypatch):
    service = make([("held", QUERY, "")])
    address = url("held")
    service.fetcher.routes[address] = response("held", source(), "text/html; charset=utf-8")
    await service.research_web("Survey report", urls=[address])
    saved = service.archive.get_stored(address, 3600)
    saved["quality"]["html_visibility_revision"] = "old"
    service.archive.save(saved)
    review(monkeypatch, saved["markdown"], raw_sha256=saved["devdocs"]["raw_sha256"])
    crawl, = (await service.crawl_docs(address, max_depth=0))["results"]
    assert crawl["excerpt"] is None and crawl["excerpt_omission_reason"] == HOLD
    direct = await service.scrape_url(address)
    assert direct["markdown"] == saved["markdown"] and direct["quote_omission_reason"] == HOLD
    assert service.read_archive(address)["extraction_status"] == "visibility_unknown"
    assert len(service.fetcher.calls) == 1


async def test_changed_edition_releases_hold_without_reusing_old_offsets(make, monkeypatch):
    review(monkeypatch)
    service = make([("held", QUERY, SOCIAL)])
    result = await service.research_web(QUERY, urls=[url("held")])
    old_hint = result["pages"][0]["read_archive_hint"]
    original = service.archive.get_stored(url("held"), 3600)["original"]
    revised = SOCIAL + " 정정합니다."
    service.fetcher.routes[url("held")] = response("held", revised)
    fresh = await service.research_web(QUERY, urls=[url("held")], ttl_hours=0)
    assert fresh["sections"][0]["text"] == revised and HOLD not in fresh["warnings"]
    assert service.search_archive("시민의")[0]["excerpt"]
    with pytest.raises(ValueError, match="content_sha256"):
        service.read_archive(**old_hint)
    assert service.originals.read(original) == SOCIAL.encode()


@pytest.mark.parametrize("case", ["changed_text", "other_url", "annotation"])
async def test_exact_scope_and_warning_only_decisions_do_not_suppress_text(make, monkeypatch, case):
    name = "other" if case == "other_url" else "held"
    body = SOCIAL + (" 새 판입니다." if case == "changed_text" else "")
    review(monkeypatch, action="annotate_extraction" if case == "annotation" else "hold_extraction")
    service = make([(name, QUERY, body)])
    result = await service.research_web(QUERY, urls=[url(name)])
    assert result["sections"][0]["text"] == body and HOLD not in result["warnings"]
    assert (REASON in result["pages"][0]["warnings"]) is (case == "annotation")
    assert service.search_archive("시민의")[0]["excerpt"]
    assert (await service.query_docs(QUERY, root_url=ROOT, urls=[url(name)]))["sections"]


async def test_redirect_uses_reviewed_final_address_and_preserves_requested_address(make, monkeypatch):
    service = make([("alias", QUERY, SOCIAL)])
    service.fetcher.routes[url("alias")] = response("held", SOCIAL)
    initial = await service.research_web(QUERY, urls=[url("alias")])
    assert initial["sections"]
    review(monkeypatch)
    result = await service.research_web(QUERY, urls=[url("alias")])
    page, = result["pages"]
    assert page["section_omission_reason"] == HOLD and not result["sections"]
    assert page["url"] == page["read_archive_hint"]["url"] == url("alias")
    assert page["final_url"] == url("held")
    assert service.search_archive("시민의")[0]["excerpt_omission_reason"] == HOLD
    assert len(service.fetcher.calls) == 1


async def test_query_docs_without_an_archive_rechecks_an_in_memory_page(make, monkeypatch):
    service = make([("held", QUERY, SOCIAL)])
    reader = DevDocs(service.fetcher)
    initial = await reader.query_docs(QUERY, root_url=ROOT, urls=[url("held")])
    assert initial["sections"]
    review(monkeypatch)
    for ttl in (24, 0):
        result = await reader.query_docs(QUERY, root_url=ROOT, urls=[url("held")], ttl_hours=ttl)
        assert not result["sections"] and HOLD in result["warnings"]
    assert len(service.fetcher.calls) == 2 and not archive_count(service)
