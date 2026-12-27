"""Check replay restrictions, attribution and independent answers to related questions."""

import asyncio
import hashlib
import threading
import time

import pytest

from local_crawler.response_projection import project_archive_response
from test_deep_research import A, B, BOTH, NEVER, assert_citations, html, public_web as public_web


@pytest.mark.parametrize("flags", [
    {"metadata": {"quote_eligible": False}}, {"source_limits": {"quote_hold": True}},
    {"crawl_read": {"metadata": {"restricted": True}}},
    {"metadata": {"paywalled": True}}, {"quality": {"login_required": True}},
    {"metadata": {"full_text": False}}, {"metadata": {"metadata_only": True}},
    {"quality": {"quote_eligible": False}}, {"crawl_read": {"robots_directives": ["nosnippet"]}},
    {"source_limits": {"quote_omission_reason": "no automatic use"}},
    {"crawl_read": {"robots": ["NoSnippet"]}},
    {"metadata": {"robots": "max-snippet: 200"}},
    {"metadata": {"robots_directives": ["max-snippet:0"]}},
    {"metadata": {"robots_directives": True}},
    {"metadata": {"robots_directives": "x" * 2000}},
    {"quality": {"robots": ["follow"] * 33}},
    {"crawl_read": {"robots": ["follow", 0]}},
    {"crawl_read": {"robots": " ".join(f"rule{i}" for i in range(33))}},
])
def test_archive_view_keeps_nested_holds_even_when_text_and_digest_are_unchanged(flags):
    page = {"url": A, "engine": "static", "title": "안내", "markdown": "한글 문서",
            "quote_eligible": True, "extra": "x" * 8000}
    digest = hashlib.sha256(page["markdown"].encode()).hexdigest()
    assert project_archive_response(page, expected_content_sha256=digest)["quote_eligible"] is True
    held = project_archive_response(page | flags, expected_content_sha256=digest)
    assert held["quote_eligible"] is False and held["quote_omission_reason"]
    assert held["content_sha256"] == digest
    assert "no automatic use" not in str(held)


@pytest.mark.parametrize("flags", [
    {"crawl_read": {"robots": ["noindex", "nofollow"]}},
    {"crawl_read": {"robots": ["none"]}},
    {"crawl_read": {"robots": ["noindex"], "metadata": {"robots": "nofollow"}}},
    {"metadata": {"robots_directives": ["noarchive, follow"]}},
    {"crawl_read": {"robots": "noindex nofollow"}},
    {"crawl_read": {"robots": ["nofollow"]}}, {"crawl_read": {"robots": ["noindex"]}},
    {"crawl_read": {"robots": "index, follow"}}, {"crawl_read": {"robots": ["max-snippet: -1"]}},
])
def test_permitted_archive_uses_remain_quotable(flags):
    page = {"url": A, "engine": "static", "title": "안내", "markdown": "한글 문서",
            "quote_eligible": True, **flags}
    assert project_archive_response(page)["quote_eligible"] is True


@pytest.mark.parametrize("problem", ["missing", "replaced", "range", "text", "hold", "stale"])
async def test_quote_must_pass_a_final_exact_archive_read(web, monkeypatch, problem):
    web.pages = {A: html("Study overview.", BOTH)}
    read, checks = web.service.read_archive, []

    def archive(**hint):
        checks.append(hint)
        if len(checks) == 1:
            return read(**hint)
        if problem == "missing":
            raise ValueError(NEVER)
        if problem == "replaced":
            page = web.service.archive.get_stored(A, 3600)
            web.service.archive.save_capture(page | {"markdown": NEVER + BOTH}, fetched_at=time.time() + 1)
        view = read(**hint)
        return view | {"range": {"offset": 0}, "text": {"markdown": BOTH[:-1] + "!"},
                       "hold": {"quote_eligible": False}, "stale": {"fetched_at": "2020-01-01"}}.get(problem, {})

    monkeypatch.setattr(web.service, "read_archive", archive)
    result = await web.run(urls=[A])
    assert checks and checks[-1]["offset"] > 0 and len(checks[-1]["expected_content_sha256"]) == 64
    assert result["status"] == "evidence" and not result["sources"] and result["warnings"]



async def test_lost_copy_does_not_prevent_reading_a_remaining_candidate(web, monkeypatch):
    web.pages = {A: html(BOTH), B: html(BOTH)}
    read = web.service.read_archive

    def archive(**hint):
        if hint["url"] == A:
            raise ValueError(NEVER)
        return read(**hint)

    monkeypatch.setattr(web.service, "read_archive", archive)
    result = await web.run(urls=[A, B])
    assert web.reads == [A, B] and result["sources"][0]["url"] == B
    assert_citations(web, result)


async def test_stalled_final_archive_read_cannot_release_an_unverified_quote(web, monkeypatch):
    web.pages = {A: html(BOTH)}
    read, checks = web.service.read_archive, []
    release = threading.Event()

    def archive(**hint):
        checks.append(hint)
        if len(checks) > 1:
            release.wait(16)
        return read(**hint)

    monkeypatch.setattr(web.service, "read_archive", archive)
    try:
        result = await asyncio.wait_for(web.run(urls=[A], timeout_seconds=10), 14)
    finally:
        release.set()
    assert len(checks) == 2 and result["stop_reason"] == "timeout" and not result["passages"]
