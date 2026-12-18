"""Check published tool guidance and the local-only search status projection."""

import json

import pytest
from fastmcp import Client

from local_crawler import server
from local_crawler.config import Settings
from local_crawler.service import CrawlerService


async def test_published_mcp_guidance_covers_tool_selection_and_search_disclosure(tmp_path):
    settings = Settings(db_path=tmp_path / "archive.sqlite3", document_root=tmp_path)
    async with Client(server.build_mcp(CrawlerService(settings))) as client:
        instructions = (await client.initialize()).instructions
        tools = {tool.name: tool for tool in await client.list_tools()}

    assert set(tools) == set(server.TOOL_NAMES)
    guidance = " ".join(tools["research_web"].description.split())
    assert "Default one-call tool for open-ended public-web research" in guidance
    assert "Default to one research_web call for an open-ended public-web question" in instructions
    for text in (instructions, guidance):
        for term in (
            "scrape_url", "search_literature", "must_include", "exclude_terms", "entity_type",
            "DDGS and SearXNG are keyword search providers",
            "Hangul", "language=ko", "region or language hint",
            "configured SearXNG /search endpoint", "a separate discovery path can send",
            "CRAWLER_OPENAI_WEB_SEARCH=on", "OPENAI_API_KEY", "https://api.openai.com/v1/responses",
            "paid OpenAI web_search", "off by default even with a key",
            "CRAWLER_DECISIONS_API", "auto (default)", "/decisions", "decision_api", "metadata",
            "discovery.attempts", "discovery_failed", "completed empty search",
            "unverified_excerpts", "caller_handoff.recovery",
        ):
            assert term in text, term


@pytest.mark.parametrize(
    ("mode", "key_present", "decisions", "expected_decisions", "expected_search"),
    [
        (None, True, "auto", True, False),
        ("on", False, "auto", False, False),
        ("on", True, "off", False, True),
    ],
)
def test_doctor_projects_search_modes_without_model_or_secrets(
    monkeypatch, capsys, tmp_path, mode, key_present, decisions, expected_decisions, expected_search,
):
    def fail_network():
        pytest.fail("plain doctor must not probe the network")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["local-crawler", "doctor"])
    monkeypatch.setattr(server, "network_report", fail_network)
    monkeypatch.setenv("CRAWLER_DECISIONS_API", decisions)
    monkeypatch.setenv("CRAWLER_DDGS_SEARCH", "off")
    monkeypatch.setenv("CRAWLER_WEB_SEARCH_POLICY", "fallback")
    monkeypatch.setenv("CRAWLER_OPENAI_WEB_SEARCH_MODEL", "fixture-model-status-marker")
    if mode is None:
        monkeypatch.delenv("CRAWLER_OPENAI_WEB_SEARCH", raising=False)
    else:
        monkeypatch.setenv("CRAWLER_OPENAI_WEB_SEARCH", mode)
    if key_present:
        monkeypatch.setenv("OPENAI_API_KEY", "fixture-key-status-marker")
    else:
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    server.main()
    output = capsys.readouterr().out
    assert "fixture-key-status-marker" not in output
    assert "fixture-model-status-marker" not in output
    report = json.loads(output)
    assert report["openai_key_configured"] is key_present
    assert report["openai_web_search_mode"] == (mode or "off")
    assert report["openai_web_search_enabled"] is expected_search
    assert report["decisions_api_mode"] == decisions
    assert report["decisions_api_enabled"] is expected_decisions
    assert report["ddgs_search_mode"] == "off"
    assert report["ddgs_search_enabled"] is False
    assert report["web_search_policy"] == "fallback"
