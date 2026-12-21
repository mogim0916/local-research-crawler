"""Research evidence is what the caller receives, including after trimming."""

from copy import deepcopy
import hashlib
import json

from fastmcp import Client
import pytest

from local_crawler import universal_research as research
from local_crawler.server import build_mcp
from test_research_intent import SOCIAL, archive_count, make as make, response, url
from test_research_intent_r6 import WEAK
from pdf_factory import make_text_pdf


QUERY = "사회 운동"
LONG = "# 사회 운동\n\n" + "사회 운동에 참여한 시민은 7명이 아니었다. 서울 8개 구에서 6명이 참가했다.\n\n" * 30


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def handoff(result):
    assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) <= 48 * 1024
    info = result["intent_diagnostics"]["caller_handoff"]
    assert info["version"] == 2 and not info["semantic_truth_verified"] and info["verification_required"]
    counts = info["evidence_counts"]
    kinds = ("source_passages", "limited_text", "structured_record", "metadata_observation", "weak_sections")
    assert sum(counts[k] for k in kinds) == result["limits"]["sections_returned"] == len(result["sections"])
    assert counts["unverified_excerpts"] == len(result["unverified_excerpts"])
    assert counts["candidate_metadata"] == len(result["candidates"])
    assert counts["failed_urls"] == len(result["failed_urls"])
    return info


def check_reopen(service, result, row):
    page, = [p for p in result["pages"] if p["url"] == row["url"]]
    assert row["retrieved_at"] == page["retrieved_at"] and row["final_url"] == page["final_url"]
    stored = service.archive.get_stored(row["url"], 10**12)["markdown"]
    assert sha(stored) == row["content_sha256"] == page["content_sha256"]
    assert page["read_archive_hint"] == {"url": row["url"], "offset": 0, "expected_content_sha256": sha(stored)}
    start, end = row["char_range"]
    assert stored[start:end] == row["text"] and start < end
    hint = row["read_archive_hint"]
    assert hint == {"url": row["url"], "offset": start, "max_chars": max(100, end - start),
                    "expected_content_sha256": sha(stored)}
    # Compare text and digest independently of the read-time version guard.
    reread = service.read_archive(row["url"], offset=hint["offset"], max_chars=hint["max_chars"])
    assert reread["offset"] == start and reread["markdown"][:end - start] == row["text"]


async def test_reopen_middle_is_not_page_start_or_next_section(make):
    text = "# 첫 문단\n\n" + ("🍀 か\u3099 Ge\u0301nève. " * 120) + "\n\n" + SOCIAL + "\n\n# 끝\n\n마지막입니다. " * 8
    service = make([("middle", QUERY, text)])
    result = await service.research_web(QUERY, urls=[url("middle")], max_chars_per_section=500)
    row, = result["sections"]
    check_reopen(service, result, row)
    assert row["char_range"][0] == text.index(SOCIAL) and len(row["text"]) < 100
    assert row["continue"] is None
    assert service.read_archive(**result["pages"][0]["read_archive_hint"])["markdown"] == text
    info = handoff(result)
    assert info["evidence_counts"]["source_passages"] == 1
    assert "cite their URLs and stop" in info["action_hint"]
    assert info["next_if_needed"] == "disclose_limits"


async def test_mcp_page_section_and_continuation_reject_a_new_edition(make):
    address = url("schedule")
    body = "# 안내\n\n" + "🍀 방문 안내입니다. " * 80 + "\n\n" + LONG
    service = make([("schedule", QUERY, body)])
    args = {"query": QUERY, "urls": [address], "max_chars_per_section": 500, "ttl_hours": 0}
    async with Client(build_mcp(service)) as client:
        result = (await client.call_tool("research_web", args)).structured_content
        page, = result["pages"]
        section, = result["sections"]
        start, end = section["char_range"]
        assert 0 < start < end < len(body)
        assert section["continue"]["reader"] == "read_archive"
        continuation = {k: v for k, v in section["continue"].items() if k != "reader"}
        hints = [page["read_archive_hint"], section["read_archive_hint"], continuation]
        for hint, offset, expected in zip(hints, [0, start, end], [body, section["text"], body[end:]], strict=True):
            assert hint["expected_content_sha256"] == sha(body)
            read = (await client.call_tool("read_archive", hint)).structured_content
            assert read["offset"] == offset and read["markdown"] == expected

        updated = body.replace("7명", "9명")
        service.fetcher.routes[address] = response("schedule", updated)
        fresh = (await client.call_tool("research_web", args)).structured_content
        assert fresh["pages"][0]["read_archive_hint"]["expected_content_sha256"] == sha(updated)
        for hint in hints:
            failed = await client.call_tool("read_archive", hint, raise_on_error=False)
            assert failed.is_error and not failed.structured_content
            assert "content_sha256" in str(failed.content) and "9명" not in str(failed.content)
        legacy = await client.call_tool("read_archive", {"url": address, "offset": 0})
        assert legacy.structured_content["markdown"] == updated
        assert len(service.fetcher.calls) == 2


@pytest.mark.parametrize("saved", [False, True])
async def test_partial_section_continues_at_end_only_when_stored(make, saved):
    service = make([("long", QUERY, LONG)])
    result = await service.research_web(QUERY, urls=[url("long")], save_to_archive=saved,
                                        max_chars_per_section=500, ttl_hours=0)
    row, = result["sections"]
    start, end = row["char_range"]
    assert start < end < len(LONG) and LONG[start:end] == row["text"]
    cursor = row["continue"]
    assert cursor["offset"] == end and cursor["url"] == row["url"]
    info = handoff(result)
    if saved:
        check_reopen(service, result, row)
        assert cursor["reader"] == info["next_if_needed"] == "read_archive"
        assert cursor["expected_content_sha256"] == sha(LONG)
        assert service.read_archive(row["url"], offset=end)["markdown"] == LONG[end:]
    else:
        assert cursor["reader"] == "source_url" and "expected_content_sha256" not in cursor
        assert not row["archive_saved"] and "read_archive_hint" not in row
        assert "read_archive" not in str(info)
        assert not archive_count(service) and not service.originals.root.exists()


@pytest.mark.parametrize("extra", ["", "\n\n추가 문장입니다." * 200])
async def test_stored_unverified_excerpt_and_eof_are_distinct_from_evidence(make, extra):
    service = make([("body", QUERY, SOCIAL), ("weak", QUERY, WEAK + extra)])
    result = await service.research_web(QUERY, urls=[url("body"), url("weak")])
    row, = result["sections"]
    weak, = result["unverified_excerpts"]
    check_reopen(service, result, row)
    check_reopen(service, result, weak)
    assert not row.get("continue") and row["char_range"][1] == len(SOCIAL)
    assert not weak["semantic_truth_verified"] and weak["support_level"] == "weak_unverified"
    if extra:
        assert weak["continue"]["offset"] == weak["char_range"][1] < len(WEAK + extra)
        assert weak["continue"]["expected_content_sha256"] == sha(WEAK + extra)
    else:
        assert not weak.get("continue")
    info = handoff(result)
    assert info["evidence_counts"]["source_passages"] == info["evidence_counts"]["unverified_excerpts"] == 1
    assert "leads only" in info["action_hint"]
    assert info["next_if_needed"] == ("read_archive" if extra else "disclose_limits")


async def test_weak_section_alone_does_not_trigger_citation(make):
    service = make([("weak", QUERY, WEAK)])
    info = handoff(await service.research_web(QUERY, urls=[url("weak")]))
    assert info["evidence_counts"]["source_passages"] == 0
    assert info["evidence_counts"]["weak_sections"] == 1 and "cite" not in info["action_hint"]


async def test_held_pdf_and_failure_do_not_count_as_delivered_text(make):
    service = make([("pdf", "Museum schedule", ""), ("empty", "", "")])
    pdf = make_text_pdf(1, lambda _: "Museum schedule for the winter visit.")
    service.fetcher.routes[url("pdf")] = response("pdf", pdf, "application/pdf")
    result = await service.research_web("Museum schedule", urls=[url("pdf"), url("empty")])
    info = handoff(result)
    assert info["evidence_counts"]["held_pages"] == info["evidence_counts"]["failed_urls"] == 1
    assert not result["sections"] and not result["unverified_excerpts"]
    assert "rendered original" in info["action_hint"] and info["next_if_needed"] == "parse_document"
    assert "read_archive" not in info["action_hint"]


@pytest.mark.parametrize("visible", [True, False])
async def test_only_follow_a_visible_unattempted_address(make, visible):
    service = make([(str(i), QUERY, SOCIAL) for i in range(3)])
    result = await service.research_web(QUERY, max_pages=1, include_candidates=visible)
    info = handoff(result)
    assert info["unread_candidates_count"] == 2
    assert info["evidence_counts"]["unread_candidates"] == (2 if visible else 0)
    if visible:
        assert info["next_if_needed"] == "scrape_url"
        assert "candidates[1].url" in info["action_hint"] and not result["candidates"][1].get("read_attempted")
    else:
        assert info["omitted"]["candidates"] == 3
        assert info["next_if_needed"] == "disclose_limits" and "scrape_url" not in info["action_hint"]


async def test_conflicting_conditions_take_priority_over_unread_sources(make):
    service = make([(str(i), QUERY, SOCIAL) for i in range(2)])
    result = await service.research_web("동굴 게임 v2.5 보상", context="v2.4", max_pages=1)
    info = handoff(result)
    assert "version" in result["intent_diagnostics"]["scope_conflicts"]
    assert info["next_if_needed"] == "clarify" and "scrape_url" not in info["action_hint"]


async def test_skip_blocked_lead_before_visible_direct_followup(make):
    service = make([("body", QUERY, SOCIAL)])
    urls = [url("body"), "https://docs.nvidia.com/cuda/", url("other")]
    result = await service.research_web(QUERY, urls=urls, max_pages=1, max_read_attempts=1)
    assert result["candidates"][1]["followup_blocked_reason"] == "metadata_only"
    info = handoff(result)
    assert info["followup_candidates_count"] == 1 and info["unread_candidates_count"] == 2
    assert info["next_if_needed"] == "scrape_url" and "candidates[2].url" in info["action_hint"]
    assert [row[0] for row in service.fetcher.calls] == [url("body")]


async def test_refinement_advice_survives_projection(make):
    service = make([])
    info = handoff(await service.research_web("preserve intent " * 50))
    assert info["next_if_needed"] == "refine_query"
    assert "500" in info["action_hint"] and "No query was sent" in info["action_hint"]
    assert not service.fetcher.calls


async def test_concurrent_replacement_withdraws_hints_without_substituting_text(make, monkeypatch):
    service = make([("long", QUERY, LONG)])
    bounded = research._bounded

    def replace(result):
        output = bounded(result)
        assert handoff(output)["next_if_needed"] == "read_archive"
        stored = service.archive.get_stored(url("long"), 10**12)
        stored["markdown"] = "A different capture."
        stored["devdocs"]["content_sha256"] = sha(stored["markdown"])
        service.archive.save(stored)
        return output

    monkeypatch.setattr(research, "_bounded", replace)
    result = await service.research_web(QUERY, urls=[url("long")], max_chars_per_section=500)
    info = handoff(result)
    assert "archive_link_unavailable" in result["warnings"]
    assert "read_archive" not in str(info) and not result["sections"][0]["continue"]
    for row in result["pages"] + result["sections"]:
        assert "read_archive_hint" not in row and not row["archive_saved"]
        assert row["content_sha256"] == sha(LONG)
    assert LONG.startswith(result["sections"][0]["text"])
    assert service.read_archive(url("long"))["markdown"] == "A different capture."


@pytest.mark.parametrize("missing", [False, True])
async def test_page_without_passages_also_requires_the_same_stored_markdown(make, monkeypatch, missing):
    service = make([("pdf", "Museum schedule", "")])
    pdf = make_text_pdf(1, lambda _: "Museum schedule for the winter visit.")
    service.fetcher.routes[url("pdf")] = response("pdf", pdf, "application/pdf")
    save = service._save_capture

    def race(page, *, fetched_at):
        if not missing:
            page = save(page, fetched_at=fetched_at)
            # Retain the previously recorded digest but replace the Markdown.
            service.archive.save(dict(page, markdown="A different capture."))
        return page

    monkeypatch.setattr(service, "_save_capture", race)
    result = await service.research_web("Museum schedule", urls=[url("pdf")])
    assert not result["sections"] and not result["unverified_excerpts"]
    page, = result["pages"]
    assert "archive_link_unavailable" in result["warnings"]
    assert "read_archive_hint" not in page and not page["archive_saved"]
    assert page["section_omission_reason"] == "pdf_visual_fidelity_unverified"
    assert page["read_document_hint"] == {"url_or_path": url("pdf")}
    assert "read_archive" not in str(handoff(result))


@pytest.mark.parametrize("replaced", [False, True])
async def test_trimmed_page_cursor_is_bound_to_the_omitted_extraction(make, monkeypatch, replaced):
    service = make([("body", QUERY, SOCIAL)])
    bounded = research._bounded

    def trim(result):
        output = bounded(result)
        assert not output["pages"] and not output["sections"]
        if replaced:
            stored = service.archive.get_stored(url("body"), 10**12)
            stored["markdown"] = "A different capture."
            service.archive.save(stored)
        return output

    monkeypatch.setattr(research, "_bounded", trim)
    monkeypatch.setattr(research, "RESPONSE_BYTES", 4250)
    result = await service.research_web(QUERY, urls=[url("body")], ttl_hours=0)
    info = handoff(result)
    assert info["omitted"]["sections"] == info["omitted"]["pages"] == 1
    assert info["evidence_counts"]["source_passages"] == 0 and "cite" not in info["action_hint"]
    if replaced:
        assert not result["continue"] and "continue_content_sha256" not in info
        assert "read_archive" not in str(info)
    else:
        assert result["continue"] == {"url": url("body"), "offset": 0, "reader": "read_archive"}
        assert info["continue_content_sha256"] == sha(SOCIAL)
        assert info["next_if_needed"] == "read_archive"


async def test_near_limit_retains_both_linked_sections_and_all_citation_fields(make):
    spec = [(str(i), QUERY, ("# 사회 운동 " + str(i) + "\n\n"
            + ("사회 운동에 참여했던 시민들은 매년 기록을 남겼다. " + str(i) + " ") * 300)[:8610])
            for i in range(2)]
    service = make(spec)
    result = await service.research_web(QUERY, urls=[url(name) for name, _, _ in spec],
                                        max_chars_per_section=10000)
    info = handoff(result)
    assert info["evidence_counts"]["source_passages"] == result["limits"]["sections_total"] == 2
    assert result["truncated"] and "response_byte_limit" in result["warnings"]
    for row in result["sections"]:
        check_reopen(service, result, row)


async def test_matching_extractions_warn_only_while_both_urls_are_visible(make, monkeypatch):
    spec = [(name, QUERY, SOCIAL) for name in ("first", "second")]
    service = make(spec)
    full = await service.research_web(QUERY, urls=[url(name) for name, _, _ in spec])
    info = handoff(full)
    assert info["evidence_counts"]["source_passages"] == 2
    for row in full["sections"]:
        check_reopen(service, full, row)
    assert "independent sources" in info["action_hint"]
    monkeypatch.setattr(research, "RESPONSE_BYTES", research._size(full) - 2500)
    shorter = research._bounded(deepcopy(full))
    assert research._size(shorter) <= research.RESPONSE_BYTES
    assert len(shorter["sections"]) == 1
    assert "independent sources" not in handoff(shorter)["action_hint"]


@pytest.mark.parametrize("count,headroom", [(2, 0), (3, 0), (4, 50), (5, 150)])
async def test_pinned_hints_share_the_budget_with_source_passages(make, monkeypatch, count, headroom):
    # Measure the same response with and without page-level pins. The input
    # includes quotes, a negation and a multi-byte character on every page.
    spec = [(str(i), QUERY, f"# 사회 운동 {i}\n\n" + f'사회 운동 기록 {i}에는 "의무가 아니다"라고 적었다. 🍀 ' * 25)
            for i in range(count)]
    service = make(spec)
    full = await service.research_web(QUERY, urls=[url(name) for name, _, _ in spec], max_pages=count)
    assert len(full["sections"]) == count and not full["truncated"]
    comparison = deepcopy(full)
    comparison.update(candidates=[], status="partial", truncated=True)
    comparison["warnings"].append("response_byte_limit")
    for page in comparison["pages"]:
        del page["read_archive_hint"]["expected_content_sha256"]
    budget = research._size(research._bounded(comparison)) + headroom
    monkeypatch.setattr(research, "RESPONSE_BYTES", budget)
    result = research._bounded(deepcopy(full))
    assert research._size(result) <= budget
    assert result["pages"] == full["pages"] and result["sections"] == full["sections"]
    assert handoff(result)["omitted"] == {"candidates": count}
    assert handoff(result)["next_if_needed"] == "disclose_limits"
    assert result["warnings"] == ["response_byte_limit"]
    assert "instructions" in result["trust_notice"] and "meaning" in result["intent_diagnostics"]["note"]
    assert "heuristic" in result["routing"]["ranking"]
    assert "robots" in result["discovery"]["note"] and "overrun" in result["limits"]["timeout_scope"]
    assert "URLs" in handoff(result)["action_hint"] and "gaps" in handoff(result)["action_hint"]
    for row in result["sections"]:
        check_reopen(service, result, row)
        assert '"의무가 아니다"' in row["text"]
    # The next smaller budget must drop a whole passage and link its exact start.
    monkeypatch.setattr(research, "RESPONSE_BYTES", research._size(result) - 1)
    shorter = research._bounded(deepcopy(full))
    omitted = full["sections"][-1]
    assert shorter["sections"] == full["sections"][:-1]
    assert handoff(shorter)["omitted"] == {"candidates": count, "sections": 1}
    assert handoff(shorter)["next_if_needed"] == "read_archive"
    assert handoff(shorter)["continue_content_sha256"] == omitted["content_sha256"]
    assert shorter["continue"] == {"reader": "read_archive", "url": omitted["url"],
                                   "offset": omitted["char_range"][0]}
    assert research._size(shorter) <= research.RESPONSE_BYTES


async def test_compact_notices_leave_provider_disclosure_and_recovery_intact(make, monkeypatch):
    service = make([("body", QUERY, LONG)])
    full = await service.research_web(QUERY, urls=[url("body")], max_read_attempts=1,
                                      max_pages=1, max_chars_per_section=500)
    full["routing"]["ranking"] = "Configured provider. Check decision_api for actual use."
    assert handoff(full)["next_if_needed"] == "read_archive"
    monkeypatch.setattr(research, "RESPONSE_BYTES", research._size(full) - 1)
    compact = research._bounded(deepcopy(full))
    assert research._size(compact) <= research.RESPONSE_BYTES
    assert handoff(compact) == handoff(full)
    assert "Heuristic" in compact["intent_diagnostics"]["note"]
    for key in ("routing", "pages", "sections", "read_recovery", "warnings"):
        assert compact[key] == full[key]


async def test_shorter_notices_can_fit_without_omitting_any_evidence(make, monkeypatch):
    service = make([("body", QUERY, SOCIAL)])
    original = await service.research_web(QUERY, urls=[url("body")])
    assert not original["truncated"]
    monkeypatch.setattr(research, "RESPONSE_BYTES", research._size(original) - 1)
    compact = research._bounded(deepcopy(original))
    assert research._size(compact) <= research.RESPONSE_BYTES
    assert not compact["truncated"] and "response_byte_limit" not in compact["warnings"]
    assert handoff(compact) == handoff(original)
    assert "instructions" in compact["trust_notice"]
    for key in ("pages", "sections", "candidates", "unverified_excerpts", "failed_urls", "rejected_pages"):
        assert compact[key] == original[key]


@pytest.mark.parametrize("saved", [False, True])
async def test_cap_keeps_first_omitted_start_and_counts_only_displayed_sections(make, saved):
    spec = [(str(i), QUERY, "# 사회 운동 " + str(i) + "\n\n"
            + ("사회 운동에 참여했던 시민들은 매년 기록을 남겼다. " + str(i) + " ") * 300)
            for i in range(4)] + [("weak", QUERY, WEAK)]
    service = make(spec)
    result = await service.research_web(QUERY, urls=[url(name) for name, _, _ in spec], max_pages=5,
                                        max_chars_per_section=10000, save_to_archive=saved)
    info = handoff(result)
    assert info["evidence_counts"]["source_passages"] == len(result["sections"]) == 1
    assert info["omitted"]["sections"] == 3 and info["omitted"]["pages"] == 5 - len(result["pages"])
    assert info["unverified_excerpts_omitted_count"] == 1 and not result["unverified_excerpts"]
    cursor = result["continue"]
    assert cursor["url"] == url("1") and cursor["offset"] == 0
    for page in result["pages"]:
        if saved:
            stored = service.archive.get_stored(page["url"], 10**12)["markdown"]
            assert page["read_archive_hint"] == {"url": page["url"], "offset": 0, "expected_content_sha256": sha(stored)}
        else:
            assert "read_archive_hint" not in page
    if saved:
        assert cursor["reader"] == info["next_if_needed"] == "read_archive"
        assert info["continue_content_sha256"] == sha(spec[1][2])
        assert service.read_archive(cursor["url"], offset=cursor["offset"])["markdown"] == spec[1][2]
    else:
        assert cursor["reader"] == "source_url" and "continue_content_sha256" not in info
        assert info["next_if_needed"] == "disclose_limits" and not archive_count(service)


async def test_passage_kind_is_exclusive_even_with_strong_matching_words(make):
    service = make([("body", QUERY, SOCIAL)])
    base = await service.research_web(QUERY, urls=[url("body")])
    for kind in ("limited_text", "metadata_observation", "structured_record"):
        data = deepcopy(base)
        data["sections"][0]["evidence_kind"] = data["pages"][0]["evidence_kind"] = kind
        counts = handoff(research._bounded(data))["evidence_counts"]
        assert counts[kind] == 1 and counts["source_passages"] == 0
    for field in ("document_level", "level"):
        data = deepcopy(base)
        data["sections"][0]["intent_alignment"][field] = "weak"
        assert handoff(research._bounded(data))["evidence_counts"]["weak_sections"] == 1
    data = deepcopy(base)
    data["sections"][0]["unconfirmed_scope"] = ["academic_year"]
    assert handoff(research._bounded(data))["evidence_counts"]["weak_sections"] == 1
