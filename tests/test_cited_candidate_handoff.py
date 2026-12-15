"""Structured search provenance at the public research_web boundary."""

import asyncio
import json

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.network import SafeFetcher
from local_crawler.openai_search import _parse_results
from local_crawler.service import CrawlerService
from local_crawler.universal_research import RESPONSE_BYTES, _candidate, _size

HOST = "research.example.com"
ARCHIVE = f"https://{HOST}/archive"
WORKSHOP = f"https://{HOST}/workshop"
UNKNOWN = f"https://{HOST}/untitled"
PROSE = "generated narration must stay out of research candidates"
QUERY = "astronomy workshop schedule"


def cited(url, title):
    return {"type": "url_citation", "url": url, "title": title, "arbitrary_provider_field": PROSE}


def envelope(sources, annotations, *, status="completed"):
    return {
        "status": status,
        "output": [
            {
                "type": "web_search_call", "status": "completed",
                "action": {"type": "search", "sources": [{"type": "url", "url": url} for url in sources]},
            },
            {
                "type": "message", "status": "completed",
                "content": [{"type": "output_text", "text": PROSE, "annotations": annotations}],
            },
        ],
    }


class _LateTerminalBody(httpx.AsyncByteStream):
    def __init__(self, payload):
        self.payload = payload

    async def __aiter__(self):
        yield b'{"output":' + json.dumps(self.payload["output"]).encode("utf-8")
        await asyncio.sleep(0)
        yield b',"status":"incomplete"}'


async def research(tmp_path, payload):
    search_wires, target_wires = [], []

    async def api(request):
        assert str(request.url) == "https://api.openai.com/v1/responses"
        search_wires.append(json.loads(request.content))
        # The wire response arrives after an async boundary.
        await asyncio.sleep(0)
        if payload["status"] == "incomplete":
            return httpx.Response(200, stream=_LateTerminalBody(payload))
        return httpx.Response(200, json=payload)

    def site(request):
        assert request.headers["Host"] == HOST
        target_wires.append(str(request.url.copy_with(host=HOST)))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        paragraph = "The astronomy workshop schedule lists public telescope sessions every Tuesday. "
        return httpx.Response(
            200, headers={"content-type": "text/html; charset=utf-8"},
            text=f"<html><title>{QUERY}</title><main><h1>{QUERY}</h1><p>{paragraph * 12}</p></main></html>",
        )

    async def resolver(host, _port):
        assert host == HOST
        return ["93.184.216.34"]

    settings = Settings(
        db_path=tmp_path / "db.sqlite", document_root=tmp_path / "inbox", decisions_api="off",
        openai_web_search="on", ddgs_search="off", openai_api_key=f"synthetic-{tmp_path.name}",
    )
    async with httpx.MockTransport(api) as api_transport, httpx.MockTransport(site) as site_transport:
        service = CrawlerService(
            settings, fetcher=SafeFetcher(transport=site_transport, resolver=resolver, interval=0),
            web_search_transport=api_transport,
        )
        try:
            result = await service.research_web(
                QUERY, domains=[HOST], max_pages=1, sources=["web"], include_candidates=True,
                save_to_archive=False,
            )
        finally:
            await service.aclose()
    return result, search_wires, target_wires


async def test_cited_candidate_handoff_through_actual_crawler(tmp_path):
    source_alias = WORKSHOP + "?utm_source=fixture"
    citation_alias = WORKSHOP + "#schedule"
    outside = "https://other.example.net/off-scope"
    private = "http://127.0.0.1/private"
    # Source inventory is larger than the returned pool. Lexical order should
    # bring the more relevant fourth typed citation ahead of the first.
    sources = [UNKNOWN, *(f"https://other.example.net/source-{index}" for index in range(65)), source_alias]
    annotations = [
        cited(ARCHIVE, "Stamp collection history"), cited(outside, QUERY),
        cited(private, QUERY), cited(citation_alias, QUERY), cited(WORKSHOP, "Later duplicate title"),
    ]
    payload = envelope(sources, annotations)
    # The provider joins structured source and citation aliases before the
    # crawler filters by domain and public address. No narration is evidence.
    provider = _parse_results(payload, limit=100, api_key="synthetic-key", model="fixture")
    assert provider.outcome == "ok"
    inventory = {row["url"]: row for row in provider.results}
    assert len(inventory) == len(provider.results)
    assert inventory[WORKSHOP]["title"] == QUERY
    assert inventory[WORKSHOP]["provider_source_url"] == source_alias
    assert inventory[WORKSHOP]["provider_citation_url"] == citation_alias
    assert inventory[UNKNOWN]["title"] == "" and private in inventory and outside in inventory
    assert PROSE not in json.dumps(provider.results)

    result, requests, fetches = await research(tmp_path, payload)
    assert len(requests) == 1 and requests[0].get("stream", False) is False
    assert len(fetches) == 2 and fetches[0] == f"https://{HOST}/robots.txt" and fetches[1] == WORKSHOP
    assert result["discovery"]["completeness"] == "complete"
    attempt, = result["discovery"]["attempts"]
    assert (attempt["provider"], attempt["outcome"], attempt["request_dispatched"], attempt["result_count"]) == (
        "openai_web_search", "ok", True, 3,
    )
    assert attempt["provider_metadata"]["completed_search_count"] == 1
    assert result["limits"]["candidate_reads"] == result["limits"]["pages_read"] == 1
    assert result["sections"][0]["url"] == result["pages"][0]["url"] == WORKSHOP
    assert result["sections"][0]["content_sha256"] == result["pages"][0]["content_sha256"]
    assert PROSE not in json.dumps(result)
    assert _size(result) <= RESPONSE_BYTES

    first, *rest = result["candidates"]
    rows = {item["url"]: item for item in rest}
    assert set(rows) == {ARCHIVE, UNKNOWN}
    assert first["url"] == WORKSHOP and first["fetched"] is True
    assert first["title"] == QUERY and first["title_available"] is True
    assert first["title_generated"] is False and first["snippet"] == ""
    assert first["provider_source_origin"] == "search_and_citation"
    assert first["provider_selection_reason"] == "typed_url_citation"
    assert first["provider_source_url"] == source_alias and first["provider_citation_url"] == citation_alias
    assert (first["provider_return_order"], first["provider_citation_order"], first["provider_local_rank"]) == (67, 4, 4)
    assert rows[ARCHIVE]["provider_source_origin"] == "citation"
    assert rows[ARCHIVE]["provider_local_rank"] == 1
    assert "provider_source_url" not in rows[ARCHIVE]
    assert rows[UNKNOWN]["provider_source_origin"] == "search"
    assert (rows[UNKNOWN]["provider_return_order"], rows[UNKNOWN]["provider_local_rank"]) == (1, 5)
    assert rows[UNKNOWN]["provider_selection_reason"] == "search_source_order"
    assert rows[UNKNOWN]["title"] == rows[UNKNOWN]["snippet"] == ""
    assert rows[UNKNOWN]["title_available"] is rows[UNKNOWN]["title_generated"] is False
    assert "provider_citation_url" not in rows[UNKNOWN] and "provider_citation_order" not in rows[UNKNOWN]


async def test_incomplete_wire_cannot_publish_typed_candidates(tmp_path):
    payload = envelope([WORKSHOP], [cited(WORKSHOP, QUERY)], status="incomplete")

    result, requests, fetches = await research(tmp_path, payload)

    assert len(requests) == 1 and not fetches
    assert result["status"] == "discovery_failed"
    assert result["routing"]["provider_queries"]
    assert result["candidates"] == result["pages"] == result["sections"] == []
    attempt, = result["discovery"]["attempts"]
    assert attempt["request_dispatched"] is True
    assert attempt["outcome"] == "invalid_response" and attempt["result_count"] == 0
    assert attempt["error_class"] == "response_not_completed"
    assert attempt["provider_metadata"]["response_status"] == "incomplete"


async def test_candidate_provenance_respects_response_budget(tmp_path):
    urls = [f"https://{HOST}/schedule/{index}" for index in range(10)]
    source_aliases = [url + "?utm_source=" + "x" * 4000 for url in urls]
    citation_aliases = [url + "#" + "y" * 4000 for url in urls]

    result, requests, fetches = await research(
        tmp_path, envelope(source_aliases, [cited(url, QUERY) for url in citation_aliases]),
    )

    assert len(requests) == 1 and len(fetches) == 2
    assert 0 < len(result["candidates"]) < len(urls)
    assert result["truncated"] and "response_byte_limit" in result["warnings"]
    assert result["limits"]["candidate_reads"] == result["limits"]["pages_read"] == 1
    attempt, = result["discovery"]["attempts"]
    assert attempt["request_dispatched"] is True and attempt["result_count"] == len(urls)
    assert _size(result) <= RESPONSE_BYTES
    for row in result["candidates"]:
        index = urls.index(row["url"])
        assert row["provider_source_url"] == source_aliases[index]
        assert row["provider_citation_url"] == citation_aliases[index]


@pytest.mark.parametrize("order", [True, -1, 0, 3.5, "1", 2**21 + 1])
def test_malformed_provenance_is_not_copied(order):
    row = _candidate({
        "url": WORKSHOP, "structured_source": True, "provider_return_order": order,
        "provider_citation_order": order, "provider_source_origin": {"value": "search"},
        "provider_selection_reason": [PROSE], "provider_source_url": ARCHIVE,
        "provider_citation_url": WORKSHOP + "#" + "x" * 8192, "provider_arbitrary": PROSE,
    }, "openai_web_search")
    assert not any(key.startswith("provider_") for key in row)
    assert row["url"] == WORKSHOP


def test_provenance_is_reserved_for_structured_openai_candidates():
    row = _candidate({
        "url": WORKSHOP, "structured_source": True, "provider_return_order": 1,
        "provider_citation_order": 1, "provider_source_origin": "search_and_citation",
        "provider_selection_reason": "typed_url_citation", "provider_source_url": WORKSHOP,
        "provider_citation_url": WORKSHOP,
    }, "ddgs")
    assert not any(key.startswith("provider_") for key in row)
