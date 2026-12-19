"""Exercise both public paths with synthetic provider rows and no target traffic."""

import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from local_crawler.discovery import WebDiscovery, _UnconfirmedEmpty
from test_universal_research import URL, make_service as make_service, response

QUERY = "바다 관측 기록"
SECRET = "private-marker"
RELATIVE = {"href": f"/go/v1/{SECRET}", "title": SECRET}
OUTSIDE = {"href": f"https://other.example.test/{SECRET}", "title": SECRET}
GOOD = {"href": URL, "title": QUERY}


@pytest.fixture
def service(make_service, monkeypatch):
    service = make_service({URL: response(text="# 해양 연구소\n\n" + QUERY + " 자료를 공개합니다. 정기 관측은 매년 여름, 겨울에 두 차례 실시합니다.")})
    service.discovery = WebDiscovery(service.fetcher)
    monkeypatch.setattr(service.discovery, "_health_identity", lambda name: "counts:" + name)
    return service


@pytest.mark.parametrize("tool", ["search_web", "research_web"])
@pytest.mark.parametrize("rows,outcome,examined,relative,invalid,filtered", [
    ([RELATIVE] * 15, "invalid_response", 15, 15, 0, 0),
    ([None, {"href": "http://127.0.0.1/", "title": SECRET}, {}], "invalid_response", 3, 0, 3, 0),
    ([OUTSIDE], "empty", 1, 0, 0, 1),
    ([], "empty", 0, 0, 0, 0),
    ({"error": SECRET}, "invalid_response", None, 0, 0, 0),
    (_UnconfirmedEmpty(SECRET), "ambiguous_empty_or_error", None, 0, 0, 0),
])
async def test_candidate_loss(service, tool, rows, outcome, examined, relative, invalid, filtered):
    engine = service.discovery._search_ddgs = AsyncMock(
        return_value=rows, side_effect=rows if isinstance(rows, Exception) else None
    )
    result = await getattr(service, tool)(QUERY, domains=["culture.example.test"])
    engine.assert_awaited_once()
    assert not service.fetcher.calls
    assert SECRET not in str(result)
    assert len(json.dumps(result, ensure_ascii=False).encode()) <= 48 * 1024
    research = tool == "research_web"
    discovery = result["discovery"] if research else result
    attempt, = discovery["attempts"]
    assert attempt["outcome"] == outcome and not attempt["result_count"]
    if examined is None:
        assert "candidate_counts" not in attempt
    else:
        assert attempt["candidate_counts"] == dict(
            examined=examined, relative_url=relative, invalid=invalid, domain_filtered=filtered, duplicate=0
        )
    if outcome == "empty":
        assert result["status"] == "no_results"
    elif research:
        assert result["status"] == "discovery_failed"
        handoff = result["intent_diagnostics"]["caller_handoff"]
        assert handoff["next_if_needed"] == "research_web"
        assert "research_web" in handoff["suggested_next_tools"]
        assert "scope_retry" not in handoff
        assert handoff["recovery"]["suggested_actions"][0] in handoff["action_hint"]
    else:
        assert result["status"] == "error"
    if outcome != "empty":
        recovery = result["intent_diagnostics"]["caller_handoff"] if research else result
        action = recovery["recovery"]["suggested_actions"][0]
        assert "once" in action and "urls=[" in action and "root_url=" in action
        assert "without repeating" in action


async def test_per_attempt_counts_keep_the_configured_fallback_readable(service):
    service.discovery.searxng_url = "https://search.example.test"
    service.discovery._search_ddgs = AsyncMock(return_value=[RELATIVE])
    service.discovery._search_searxng = AsyncMock(return_value=[RELATIVE, GOOD, {}, OUTSIDE, GOOD])
    result = await service.research_web(QUERY, domains=["culture.example.test"], save_to_archive=False)
    assert SECRET not in str(result)
    assert result["discovery"]["completeness"] == "partial"
    first, second = result["discovery"]["attempts"]
    assert first["candidate_counts"]["relative_url"] == 1
    assert second["candidate_counts"] == dict(
        examined=5, relative_url=1, invalid=1, domain_filtered=1, duplicate=1
    )
    assert second["result_count"] == 1
    assert [call[0] for call in service.fetcher.calls] == [URL]
    assert result["pages"] and result["pages"][0]["archive_saved"] is False


@pytest.mark.parametrize("rows", [{}, "", [RELATIVE] * 15])
async def test_ddgs_worker_preserves_invalid_envelope_and_relative_link_diagnostics(service, monkeypatch, rows):
    worker = SimpleNamespace(text=lambda *args, **kwargs: rows)
    monkeypatch.setitem(sys.modules, "ddgs", SimpleNamespace(DDGS=lambda **kwargs: worker))
    result = await service.search_web(QUERY, limit=5)
    receipt, = result["attempts"]
    assert receipt["request_dispatched"] and receipt["outcome"] == "invalid_response"
    if isinstance(rows, list):
        assert receipt["candidate_counts"]["relative_url"] == 15
    else:
        assert "candidate_counts" not in receipt
    assert not service.fetcher.calls and SECRET not in str(result)
