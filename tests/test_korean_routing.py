"""Explicit Korean/humanities routing aliases, independent of rejected rank experiments."""
from types import SimpleNamespace

import pytest

from local_crawler.config import Settings
from local_crawler.scholarly import ScholarlySearch
from local_crawler.service import CrawlerService


@pytest.mark.parametrize("alias,resolved", [("역사학", "humanities"), ("history", "humanities"),
    ("컴퓨터 과학", "computer_science"), ("교육학", "education"), ("정치학", "social_sciences"),
    ("심리학", "psychology"), (" PHYSICS ", "physics"), ("computer science", "computer_science")])
def test_discipline_alias_keeps_original_input(alias, resolved):
    search = ScholarlySearch(None, SimpleNamespace(), providers={})
    route = search._routing(None, alias, "history")
    assert route["discipline"] == resolved
    assert route["requested_discipline"] == alias
    assert route["discipline_alias"] == {"input": alias, "resolved": resolved}
    if resolved == "humanities":
        assert route["related_tools"] == ["search_primary_sources"]


@pytest.mark.asyncio
async def test_default_compact_output_keeps_discipline_and_primary_tool_hint(tmp_path):
    service = CrawlerService(Settings(db_path=tmp_path / "a.db", document_root=tmp_path / "inbox"))
    async def search(*args, **kwargs):
        return {"results": [], "routing": {"discipline_alias": {"input": "역사학", "resolved": "humanities"},
                                            "related_tools": ["search_primary_sources"]}}
    service.scholarly.search = search
    try:
        result = await service.search_literature("historical documents", discipline="역사학")
        assert result["routing_details"]["related_tools"] == ["search_primary_sources"]
        assert result["routing_details"]["discipline_alias"]["resolved"] == "humanities"
    finally:
        await service.aclose()
