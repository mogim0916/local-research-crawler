"""Public MCP disclosures and the model-free scoped document query."""

import json

from fastmcp import Client
import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.network import FetchResult
from local_crawler.server import build_mcp
from local_crawler.service import CrawlerService

URL = "https://manual.example.test/orbit.md"
SOURCE = b"# Orbital period\n\nThe orbital period is the time required to complete one orbit.\n"
DUMMY_KEY = "synthetic-model-key-for-disclosure-check"
ENDPOINT = "https://decisions.example.test/v1"


class OfflineFetcher:
    async def fetch(self, url, **_kwargs):
        assert url == URL
        return FetchResult(url, SOURCE, "text/markdown", 200, {})

    async def aclose(self):
        pass


@pytest.fixture
async def configured_client(tmp_path):
    requests = []

    def record_request(request):
        requests.append((request.method, str(request.url)))
        return httpx.Response(429)

    settings = Settings(
        db_path=tmp_path / "archive.db",
        document_root=tmp_path / "inbox",
        decisions_api="on",
        decisions_base_url=ENDPOINT,
        openai_api_key=DUMMY_KEY,
    )
    service = CrawlerService(
        settings,
        fetcher=OfflineFetcher(),
        decision_transport=httpx.MockTransport(record_request),
    )
    assert service.decision_reranker.enabled
    async with Client(build_mcp(service)) as client:
        yield client, requests


@pytest.mark.asyncio
async def test_mcp_discloses_research_web_model_contract(configured_client):
    client, requests = configured_client
    tools = {tool.name: tool for tool in await client.list_tools()}
    research = " ".join(tools["research_web"].description.split())
    assert "No external model API is called" not in research
    for clause in (
        "keyword search providers", "no automatic query translation",
        "CRAWLER_DECISIONS_API", "auto (default)", "on", "OPENAI_API_KEY",
        "off or no key", "no model request", "configured OpenAI Decisions endpoint",
        "query and intent hints", "titles", "snippets", "URLs", "bounded previews",
        "bounded passage excerpts", "word sense", "hard constraints", "verify claims",
        "unread sources", "deterministic ranking", "decision_api",
    ):
        assert clause in research
    assert "No external model API is called" in tools["query_docs"].description
    assert "snippets for its confirmed candidate URLs are withheld" in research
    assert "withheld from automatic sections" in tools["query_docs"].description
    assert "Matching PDF links still appear" in tools["search_archive"].description
    assert "visually unverified extraction" in tools["parse_document"].description

    initialized = await client.initialize()
    instructions = initialized.instructions
    for clause in (
        "Only research_web", "auto (default)", "on", "OPENAI_API_KEY",
        "off or no key", "configured OpenAI Decisions endpoint", "query and intent hints",
        "titles", "snippets", "URLs", "bounded document previews", "passage excerpts",
        "search_archive returns matching PDF links without excerpts",
        "verify the rendered original before quoting",
    ):
        assert clause in instructions
    visible = json.dumps([initialized.model_dump(), *[tool.model_dump() for tool in tools.values()]])
    assert DUMMY_KEY not in visible
    assert "authorization" not in visible.lower()
    assert not requests


@pytest.mark.asyncio
async def test_query_docs_uses_no_model_when_configured_on(configured_client):
    client, requests = configured_client
    args = {"query": "orbital period", "urls": [URL]}
    docs = (await client.call_tool("query_docs", {**args, "root_url": "https://manual.example.test/"})).data
    assert docs["sections"][0]["url"] == URL
    assert "complete one orbit" in docs["sections"][0]["text"]
    assert not requests

    research = (await client.call_tool("research_web", {**args, "save_to_archive": False})).data
    assert requests == [("POST", f"{ENDPOINT}/decisions")]
    assert "http_429" in research["decision_api"]["fallback_reasons"]
    assert research["sections"][0]["url"] == URL
    visible = json.dumps(research)
    assert DUMMY_KEY not in visible
    assert "authorization" not in visible.lower()
