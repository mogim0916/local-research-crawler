"""Account for both compact JSON and FastMCP's text without splitting a citation."""
from copy import deepcopy
import json

from fastmcp import Client
import httpx
from pydantic_core import to_json
import pytest

from local_crawler import universal_research as research
from local_crawler.server import build_mcp
from test_decision_rerank import _make_service
from test_research_intent import SOCIAL, make as make, url


@pytest.mark.parametrize("stage", ["full", "compact", "trimmed"])
async def test_small_decimal_fits_both_encodings(make, monkeypatch, stage):
    service = make([(str(i), "사회 운동", SOCIAL + str(i)) for i in range(3)])
    full = await service.research_web("사회 운동", urls=[url(str(i)) for i in range(3)])
    full["decision_api"] = {"estimated_cost_usd": 0.00007}
    # Each possible exit must fit. A float may take more bytes as 0.00007 than as 7e-05.
    target = full
    for _ in range(("full", "compact", "trimmed").index(stage)):
        monkeypatch.setattr(research, "RESPONSE_BYTES", research._size(target) - 1)
        target = research._bounded(deepcopy(full))
    monkeypatch.setattr(research, "RESPONSE_BYTES", research._size(target))
    result = research._bounded(deepcopy(full))
    assert research._size(result) <= research.RESPONSE_BYTES
    assert len(to_json(result)) <= research.RESPONSE_BYTES
    assert result["decision_api"] == full["decision_api"]


async def test_pinned_six_passages_fit_the_previous_budget_over_mcp(tmp_path, monkeypatch):
    def decisions(_request):
        return httpx.Response(200, json={"answers": [], "usage": {"input_tokens": 350}})

    pages = {url(str(i)): {"title": "사회 운동", "markdown": "\n\n".join(
        f"# 사회 운동 {i}-{j}\n\n" + '사회 운동 기록의 “x ≤ 3.5”는 의무가 아니다. 🌙 ' * 25
        for j in range(2))} for i in range(3)}
    service = _make_service(tmp_path, pages, decision_transport=decisions)
    bounded = research._bounded
    full = {}

    def limit(data):
        full.update(bounded(deepcopy(data)))
        # Compare like-for-like at the candidate-free boundary, without changing the saved pages.
        previous = deepcopy(full)
        previous.update(candidates=[], truncated=True, status="partial")
        previous["warnings"].append("response_byte_limit")
        # The caller rewrites the elapsed time afterwards; 0.05 becoming 0.049 must not cost a passage.
        previous["limits"]["elapsed_seconds"] = 10.001
        for page in previous["pages"]:
            del page["read_archive_hint"]["expected_content_sha256"]
        monkeypatch.setattr(research, "RESPONSE_BYTES", research._size(bounded(previous)))
        return bounded(data)

    monkeypatch.setattr(research, "_bounded", limit)
    async with Client(build_mcp(service)) as client:
        call = await client.call_tool("research_web", {"query": "사회 운동", "urls": list(pages)})
        result = call.structured_content
        text = call.content[0].text.encode()
        assert json.loads(text) == result and len(full["sections"]) == 6
        assert max(len(text), research._size(result)) <= research.RESPONSE_BYTES
        for key in ("pages", "sections", "routing", "decision_api"):
            assert result[key] == full[key]
        full["limits"]["elapsed_seconds"] = result["limits"]["elapsed_seconds"]
        monkeypatch.setattr(research, "RESPONSE_BYTES", max(len(text), research._size(result)) - 1)
        smaller = bounded(deepcopy(full))
        assert smaller["sections"] == full["sections"][:-1]
        lost = full["sections"][-1]
        assert smaller["continue"] == {"url": lost["url"], "reader": "read_archive",
                                       "offset": lost["char_range"][0]}
        pin = smaller["intent_diagnostics"]["caller_handoff"]["continue_content_sha256"]
        assert pin == lost["content_sha256"]
        reopened = await client.call_tool("read_archive", lost["read_archive_hint"])
        assert reopened.structured_content["markdown"] == lost["text"]
        assert "의무가 아니다" in lost["text"] and "x ≤ 3.5" in lost["text"]
