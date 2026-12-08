"""Already-read weak sources remain visible without certifying their meaning."""

import hashlib
import json
import asyncio
import time

import pytest

from local_crawler import universal_research as research
from local_crawler.devdocs import DevDocs
from test_research_intent import archive_count, make as make, url


STRONG = "# 사회 운동\n\n사회 운동은 시민의 집합행동과 제도 변화를 다룹니다. 권리와 조직화를 설명합니다."
WEAK = "# 사회적 운동\n\n사회적 운동은 시민의 집합행동과 제도 변화를 기록합니다. 이 문서의 뜻은 원문에서 확인해야 합니다."
GAP = "# 운동 기록\n\n운동 기록을 소개하는 합성 자료입니다."


async def test_read_weak_source_omitted_from_sections_gets_a_separate_excerpt(make):
    service = make([("weak", "사회적 운동", WEAK), ("strong", "사회 운동", STRONG)])
    result = await service.research_web("사회 운동", max_pages=2, save_to_archive=False)
    assert {row["url"] for row in result["sections"]} == {url("strong")}
    assert len(result["unverified_excerpts"]) == 1
    excerpt = result["unverified_excerpts"][0]
    assert excerpt["url"] == url("weak") and excerpt["support_level"] == "weak_unverified"
    assert excerpt["reason"] == "short_compound_only"
    assert excerpt["omission_reason"] == "suppressed_by_verified_pool"
    assert not excerpt["semantic_truth_verified"] and not excerpt["archive_saved"]
    start, end = excerpt["char_range"]
    assert WEAK[start:end] == excerpt["text"] and end - start <= 1200
    assert hashlib.sha256(WEAK.encode()).hexdigest() == excerpt["content_sha256"] == excerpt["raw_sha256"]
    page = next(row for row in result["pages"] if row["url"] == excerpt["url"])
    assert page["sections_returned"] == 0 and page["unverified_excerpt_included"]
    assert excerpt["quality"] == page["quality"] and excerpt["evidence_kind"] == page["evidence_kind"]
    assert result["limits"]["weak_eligible_without_excerpt_count"] == 0
    assert archive_count(service) == 0


async def test_weak_source_already_selected_is_not_duplicated(make):
    service = make([("weak", "사회적 운동", WEAK)])
    result = await service.research_web("사회 운동", save_to_archive=False)
    assert result["sections"] and not result["unverified_excerpts"]
    assert result["limits"]["unverified_excerpts_total"] == 0
    assert result["pages"][0]["sections_returned"] > 0


async def test_weak_sources_have_priority_over_rejected_gaps_and_caps_are_explicit(make):
    spec = [("strong", "사회 운동", STRONG), *[(f"weak{i}", "사회적 운동", WEAK) for i in range(3)],
            ("gap", "운동 기록", GAP)]
    service = make(spec)
    result = await service.research_web("사회 운동", max_pages=5, save_to_archive=False)
    assert len(result["unverified_excerpts"]) == 2
    assert all(row["support_level"] == "weak_unverified" for row in result["unverified_excerpts"])
    expected = {"unverified_excerpts_total": 4, "unverified_excerpts_returned": 2,
        "unverified_excerpts_omitted_count": 2, "weak_eligible_omitted_from_sections_count": 3,
        "weak_eligible_without_excerpt_count": 1}
    for key, value in expected.items():
        assert result["limits"][key] == value
        assert result["intent_diagnostics"]["caller_handoff"][key] == value
    assert "unverified_excerpt_limit" in result["limits"]["limits_reached"]
    assert sum(row["unverified_excerpt_included"] for row in result["pages"]) == 2


@pytest.mark.parametrize("saved", [False, True])
async def test_explicit_url_weak_excerpt_reports_actual_save_and_has_no_duplicate(make, saved):
    service = make([("strong", "사회 운동", STRONG), ("weak", "사회적 운동", WEAK)])
    result = await service.research_web("사회 운동", urls=[url("strong"), url("weak")], save_to_archive=saved)
    assert len(result["unverified_excerpts"]) == 1
    excerpt = result["unverified_excerpts"][0]
    assert excerpt["archive_saved"] is saved
    assert ("read_archive_hint" in excerpt) is saved
    assert not ({row["url"] for row in result["sections"]} & {excerpt["url"]})
    assert archive_count(service) == (2 if saved else 0)


async def test_response_trimming_updates_weak_omission_counts_without_dropping_sections_first(make, monkeypatch):
    service = make([("strong", "사회 운동", STRONG), ("weak", "사회적 운동", WEAK)])
    original = research._bounded

    def bounded(result):
        # A controlled response ceiling drops the separate fragment alone.
        without = dict(result, unverified_excerpts=[])
        monkeypatch.setattr(research, "RESPONSE_BYTES", len(json.dumps(without, ensure_ascii=False).encode()) + 60)
        return original(result)

    monkeypatch.setattr(research, "_bounded", bounded)
    result = await service.research_web("사회 운동", save_to_archive=False)
    assert result["sections"] and not result["unverified_excerpts"]
    for block in (result["limits"], result["intent_diagnostics"]["caller_handoff"]):
        assert block["unverified_excerpts_total"] == 1 and block["unverified_excerpts_returned"] == 0
        assert block["unverified_excerpts_omitted_count"] == block["weak_eligible_without_excerpt_count"] == 1
    weak = next(page for page in result["pages"] if page["url"] == url("weak"))
    assert not weak["unverified_excerpt_included"]
    assert "scrape_url" in result["intent_diagnostics"]["caller_handoff"]["suggested_next_tools"]


async def test_post_selection_deadline_reports_missing_excerpt_and_no_late_save(make, monkeypatch):
    service = make([("strong", "사회 운동", STRONG), ("weak", "사회적 운동", WEAK)])
    original = DevDocs.select_sections

    def slow(self, *args, **kwargs):
        time.sleep(1.2)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(DevDocs, "select_sections", slow)
    monkeypatch.setattr(research, "TOTAL_SECONDS", 1)
    result = await service.research_web("사회 운동", save_to_archive=False)
    assert not result["sections"] and not result["unverified_excerpts"]
    assert "total_timeout" in result["limits"]["limits_reached"]
    assert result["limits"]["unverified_excerpts_total"] == 1
    assert result["limits"]["weak_eligible_without_excerpt_count"] == 1
    await asyncio.sleep(.3)
    assert archive_count(service) == 0
