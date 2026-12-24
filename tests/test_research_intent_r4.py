"""R4 outcomes on isolated synthetic captures; no live or evaluation inputs."""

import copy
from datetime import datetime, timezone
import hashlib
import json

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import build_query_plan, evaluate_document_alignment
from test_research_intent import make as _make_fixture, archive_count, url, response, SOCIAL, GYM

make = _make_fixture  # Reuse only the existing isolated synthetic-service fixture.


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def search_rows(service, rows):
    async def search(query, **kwargs):
        return {"status": "ok", "effective_query": query, "results": copy.deepcopy(rows)}
    service.discovery.search = search


async def test_one_slot_rescues_the_specific_two_concept_source_behind_provider_noise(make):
    service = make([("head", "운동 안내", GYM), ("answer", "사회 운동", SOCIAL), ("unused", "운동 안내", GYM)])
    result = await service.research_web("사회 운동", max_pages=1)
    assert [target for target, _ in service.fetcher.calls] == [url("answer")]
    assert result["sections"] and {row["url"] for row in result["sections"]} == {url("answer")}
    assert result["limits"]["candidate_reads"] == 1
    selected = next(row for row in result["candidates"] if row["url"] == url("answer"))
    unread = [row for row in result["candidates"] if row["url"] != url("answer")]
    assert selected["read_attempted"] and selected["selection_reason"].startswith("selected_")
    assert all(not row.get("read_attempted", False) and row["selection_reason"].startswith("not_read_") for row in unread)


async def test_two_slots_preserve_provider_lead_and_specific_intent_lead(make):
    service = make([("provider", "자료 목록", SOCIAL), ("specific", "사회 운동", SOCIAL), ("later", "다른 자료", GYM)])
    search_rows(service, [{"url": url("provider"), "title": "원자료 목록", "snippet": "새로 분류한 자료입니다."},
                          {"url": url("specific"), "title": "사회 운동", "snippet": SOCIAL},
                          {"url": url("later"), "title": "자료 목록", "snippet": "후속 목록입니다."}])
    result = await service.research_web("사회 운동", max_pages=2)
    assert {target for target, _ in service.fetcher.calls} == {url("provider"), url("specific")}
    assert result["limits"]["candidate_reads"] == 2
    rows = {row["url"]: row for row in result["candidates"]}
    assert rows[url("provider")]["read_attempted"] and rows[url("specific")]["read_attempted"]
    assert all(rows[url(name)]["selection_reason"].startswith("selected_") for name in ("provider", "specific"))
    assert not rows[url("later")].get("read_attempted", False)
    assert rows[url("later")]["selection_reason"].startswith("not_read_")


async def test_candidate_read_slots_and_actual_logical_fetches_are_reported_separately(make):
    service = make([("landing", "사회 운동", SOCIAL), ("alternate", "사회 운동", SOCIAL)])
    html = ('<html><head><link rel="alternate" type="text/markdown" href="alternate.md"></head>'
            '<body><main><h1>사회 운동</h1><p>' + "사회 운동은 시민의 참여와 제도 변화를 다룹니다. " * 10 + '</p></main></body></html>')
    service.fetcher.routes[url("landing")] = response("landing", html, "text/html")
    search_rows(service, [{"url": url("landing"), "title": "사회 운동", "snippet": SOCIAL}])
    result = await service.research_web("사회 운동", max_pages=1, save_to_archive=False)
    assert result["sections"]
    assert result["limits"]["candidate_reads"] == result["limits"]["pages_read"] == 1
    assert result["limits"]["logical_fetch_calls"] == len(service.fetcher.calls) == 2
    assert archive_count(service) == 0


async def test_unverified_partial_and_metadata_only_gaps_stay_separate_from_aligned_sections(make, monkeypatch):
    capture = "# 포장 정보\n\n상자 색상과 포장재 규격만 기록한 합성 문서입니다."
    for name, expected in (("partial", GYM), ("metadata", capture)):
        service = make([(name, "사회 운동", GYM)])
        with monkeypatch.context() as patch:
            if name == "metadata":
                import local_crawler.universal_research as universal
                service.fetcher.routes[url(name)] = response(name, "<html><body>synthetic extraction boundary</body></html>", "text/html")
                patch.setattr(universal, "_extract_research_html", lambda *_: {
                    "title": "사회 운동", "markdown": capture, "engine": "synthetic-capture"})
            result = await service.research_web("사회 운동", max_pages=1)
        assert not result["sections"] and len(result["unverified_excerpts"]) == 1
        item = result["unverified_excerpts"][0]
        assert expected[slice(*item["char_range"])] == item["text"]
        assert item["content_sha256"] == digest(expected)
        assert item["raw_sha256"] == hashlib.sha256(service.fetcher.routes[url(name)].content).hexdigest()
        assert item["support_level"] == "unverified_lexical_gap" and item["semantic_truth_verified"] is False
        assert item["verification_warning"] and item["escalation_hint"]["tool"] == "scrape_url"
        assert not item["archive_saved"] and archive_count(service) == 0
        assert not service.originals.root.exists()


async def test_explicit_direct_capture_reports_actual_saved_state_for_unverified_excerpt(make):
    service = make([("direct", "운동 안내", GYM)])
    result = await service.research_web("사회 운동", urls=[url("direct")])
    assert not result["sections"] and len(result["unverified_excerpts"]) == 1
    item = result["unverified_excerpts"][0]
    saved = service.archive.get(url("direct"), 3600)
    assert item["archive_saved"] and result["pages"][0]["archive_saved"]
    assert archive_count(service) == 1 and saved["markdown"][slice(*item["char_range"])] == item["text"]
    assert item["content_sha256"] == digest(saved["markdown"])
    raw = service.originals.read(saved["original"])
    assert raw == GYM.encode() and item["raw_sha256"] == hashlib.sha256(raw).hexdigest()


async def test_nonpersistent_unverified_capture_never_calls_archive_or_original_writers(make, monkeypatch):
    service = make([("direct", "운동 안내", GYM)])
    def forbidden(*args, **kwargs):
        raise AssertionError("A nonpersistent request invoked a writer")
    monkeypatch.setattr(service, "_save_capture", forbidden)
    monkeypatch.setattr(service.originals, "save", forbidden)
    result = await service.research_web("사회 운동", urls=[url("direct")], save_to_archive=False)
    assert result["unverified_excerpts"] and not result["sections"]
    assert all(not row["archive_saved"] for row in result["unverified_excerpts"])
    assert archive_count(service) == 0 and not service.originals.root.exists()


@pytest.mark.parametrize("body,options", [
    (SOCIAL, {"must_include": ["존재하지않는필수어"]}),
    ("# 근력 운동\n\n헬스 운동 훈련과 헬스 운동 자세만 반복합니다.", {"exclude_terms": ["헬스"]}),
    ("# 사회 운동\n\n이 문서는 사회 운동을 다루지 않습니다. 포장재 규격만 설명합니다.", {}),
    ("# 곡성군\n\n곡성군 관광과 여행 숙박 정보를 안내합니다.", {"context": "영화 연출", "entity_type": "film_tv"}),
])
async def test_unverified_producer_does_not_expose_hard_constraint_or_denial_rejections(make, body, options):
    query = "곡성" if "context" in options else "사회 운동"
    service = make([("hard", "자료 안내", body)])
    result = await service.research_web(query, max_pages=1, **options)
    assert not result["sections"] and not result["unverified_excerpts"]
    assert result["rejected_pages"] and archive_count(service) == 0


async def test_response_budget_discards_unverified_excerpts_before_damaging_aligned_passages(make):
    good = "# 사회 운동\n\n" + "사회 운동은 시민의 참여와 제도 변화를 다룹니다. " * 300
    spec = [("good", "사회 운동", good)] + [(f"gap{n}", "운동 안내", GYM) for n in range(9)]
    service = make(spec)
    rows = [{"url": url("good"), "title": "사회 운동", "snippet": SOCIAL}]
    rows.extend({"url": url(f"gap{n}"), "title": "운동" * 300, "snippet": "운동" * 600} for n in range(9))
    search_rows(service, rows)
    result = await service.research_web("사회 운동", max_pages=2, max_sections=1,
        max_chars_per_section=10000, save_to_archive=False)
    assert result["truncated"] and "response_byte_limit" in result["warnings"]
    assert result["limits"]["unverified_excerpts_total"] == 1
    assert result["limits"]["unverified_excerpts_returned"] == 0 and not result["unverified_excerpts"]
    assert len(result["sections"]) == 1 and result["sections"][0]["url"] == url("good")
    section = result["sections"][0]
    assert good[slice(*section["char_range"])] == section["text"]
    assert section["content_sha256"] == digest(good)
    assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) <= 48 * 1024


def test_precomputed_alignment_reuses_exact_body_but_rechecks_a_changed_capture(monkeypatch):
    from local_crawler import doc_selection
    plan = build_query_plan("사회 운동")
    page = {"url": url("cache"), "title": "사회 운동", "markdown": SOCIAL,
            "devdocs": {"content_sha256": digest(SOCIAL), "retrieved_at": datetime.now(timezone.utc).isoformat(),
                        "representation": "markdown-source"}}
    cached = {page["url"]: {"content_sha256": digest(SOCIAL), "alignment": evaluate_document_alignment(page, plan)}}
    actual = doc_selection.evaluate_document_alignment
    calls = []
    def counted(*args, **kwargs):
        calls.append(args[0]["markdown"])
        return actual(*args, **kwargs)
    monkeypatch.setattr(doc_selection, "evaluate_document_alignment", counted)
    reader = DevDocs(None)
    first = reader.select_sections([page], "사회 운동", plan=plan, precomputed_alignments=cached)
    assert first["sections"] and not calls
    changed = copy.deepcopy(page)
    changed.update(title="랫풀다운 운동", markdown=GYM)
    changed["devdocs"]["content_sha256"] = digest(GYM)
    second = reader.select_sections([changed], "사회 운동", plan=plan, precomputed_alignments=cached)
    assert calls == [GYM] and not second["sections"] and second["rejected_pages"]
