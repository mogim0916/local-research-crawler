"""Concrete R5 review reproductions; all network and data are synthetic."""

import asyncio

import pytest

from local_crawler import universal_research as research
from local_crawler.devdocs import DevDocs
from test_research_intent import make as make, url


@pytest.mark.parametrize("direct", [False, True])
async def test_first_read_timeout_is_fetch_failure_and_counts_the_attempt(make, monkeypatch, direct):
    service = make([("slow", "사회 운동", "unused")])

    async def slow_fetch(target, **kwargs):
        await asyncio.sleep(1)
        raise AssertionError("The read should have been cancelled")

    monkeypatch.setattr(service.fetcher, "fetch", slow_fetch)
    monkeypatch.setattr(research, "TOTAL_SECONDS", .1)
    result = await service.research_web("사회 운동", **({"urls": [url("slow")]} if direct else {}))
    assert result["status"] == "fetch_failed"
    assert result["limits"]["candidate_reads"] == 1 and not result["pages"]
    assert any(row["status"] == "total_timeout" for row in result["failed_urls"])


async def test_sitemap_order_prior_cannot_outweigh_a_matching_path(make, monkeypatch):
    entries = [(f"page-{index}", "", "# Privacy\n\nUnrelated site navigation information.") for index in range(10)]
    entries.append(("boss", "", "# Elden Ring Boss\n\nThis fictional Elden Ring boss guide describes a game encounter."))
    service = make(entries)

    async def mapping(*args, **kwargs):
        return {"entries": [{"url": url(name), "title": "", "description": ""} for name, _, _ in entries],
            "truncated": False, "discovery": {"requests": 0, "errors": [], "limits_reached": []}}

    monkeypatch.setattr(DevDocs, "_mapping", mapping)
    result = await service.research_web("elden ring boss", root_url="https://intent.example.test/", max_pages=1)
    assert service.fetcher.calls[0][0] == url("boss")
    assert result["sections"] and result["limits"]["candidate_reads"] == 1
