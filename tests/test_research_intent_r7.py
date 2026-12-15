"""R7 verification: Korean boundaries, precision/recall recovery, multi-provider fusion, deadlines & UI."""

import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time

import pytest

from local_crawler import server, universal_research as research
from local_crawler.devdocs import DevDocs
from local_crawler.heritage_api import MetCollection
from local_crawler.network import FetchResult
from local_crawler.primary_archive import InternetArchive
from local_crawler.primary_sources import LibraryOfCongress
from local_crawler.query_intent import (
    build_query_plan,
    evaluate_document_alignment,
    rank_web_candidates,
    select_candidates_for_read,
)
from local_crawler.query_language import literal_variants
from test_research_intent import SOCIAL, archive_count, make as make, url


@pytest.mark.parametrize("noun", [
    "경기도", "해상도", "정확도", "난이도", "그리스도", "오스만", "게르만", "페르시아만",
])
def test_hangul_nouns_ending_in_do_or_man_are_not_stripped(noun):
    assert literal_variants(noun) == (noun,)


@pytest.mark.parametrize("token,expected_stem", [
    ("서울에서도", "서울"), ("정책으로도", "정책"), ("시민에게도", "시민"),
    ("처음부터도", "처음"), ("시작까지도", "시작"),
    ("국내에서만", "국내"), ("수단으로만", "수단"), ("학생에게만", "학생"),
    ("기초부터만", "기초"), ("오늘까지만", "오늘"), ("시민들도", "시민"), ("학생들만", "학생"),
    ("Python도", "python"), ("OpenAI만", "openai"), ("FF14도", "ff14"),
])
def test_compound_do_man_and_latin_bare_do_man_expose_clean_stems(token, expected_stem):
    assert expected_stem in literal_variants(token)


def test_two_syllable_compound_do_man_stems():
    for token, stem in [("한국에서도", "한국"), ("방법으로만", "방법"), ("지역들도", "지역"), ("학생들만", "학생")]:
        assert stem in literal_variants(token)


@pytest.mark.parametrize("inflection", [
    "사회에서의", "사회와의", "사회로의", "사회에의", "사회까지의", "사회부터의",
    "사회만의", "사회로서의", "사회으로서의", "사회들의",
    "사회이며", "사회이나", "사회이든", "사회인지", "사회인가",
])
def test_source_particle_and_predicate_chains_keep_strength(inflection):
    plan = build_query_plan("사회 운동")
    result = evaluate_document_alignment(
        {"title": "기록", "markdown": f"{inflection} 운동과 집합행동의 관계를 설명합니다."}, plan
    )
    assert result["eligible"] and not result["weak_short_terms"]
    assert result["support_level"] != "weak_unverified"


def test_movement_with_gwa_ui_chain_keeps_strength():
    plan = build_query_plan("사회 운동")
    result = evaluate_document_alignment(
        {"title": "기록", "markdown": "사회와 운동과의 관련성을 분석한 문서입니다."}, plan
    )
    assert result["eligible"] and not result["weak_short_terms"]
    assert result["support_level"] != "weak_unverified"


@pytest.mark.parametrize("derivational", [
    "사회인", "사회적", "사회생활",
])
def test_derivational_boundary_invariants_remain_weak_short_terms(derivational):
    plan = build_query_plan("사회 운동")
    result = evaluate_document_alignment(
        {"title": "안내", "markdown": f"{derivational}은 건강 운동을 꾸준히 실천합니다."}, plan
    )
    assert result["eligible"] and result["support_level"] == "weak_unverified"
    assert "사회" in result["weak_short_terms"]


@pytest.mark.parametrize("derivational", ["운동장", "운동화"])
def test_exercise_derivations_remain_weak_short_terms(derivational):
    plan = build_query_plan("사회 운동")
    result = evaluate_document_alignment(
        {"title": "안내", "markdown": f"시민 사회와 {derivational} 이용 정보를 안내합니다."}, plan
    )
    assert result["eligible"] and result["support_level"] == "weak_unverified"
    assert "운동" in result["weak_short_terms"]


@pytest.mark.parametrize("query,expected_core", [
    ("도시 생태의 정의는 무엇인가", ("도시", "생태의")),
    ("사회 운동의 정의", ("사회", "운동의")),
    ("양자역학 정의 알려줘", ("양자역학",)),
    ("정의란 무엇인가", ("정의란",)),
    ("사회적 정의", ("사회적", "정의")),
    ("롤스의 정의", ("롤스의", "정의")),
    ("정의의 여신", ("정의의", "여신")),
    ("정의", ("정의",)),
    ('"정의" 알려줘', ("정의",)),
    ("is", ("is",)),
    ("and or", ("and", "or")),
    ("is 알려줘", ("is",)),
])
def test_contextual_jeongui_filtering_and_empty_core_fallback(query, expected_core):
    assert build_query_plan(query).core_terms == expected_core


async def test_spaced_short_hangul_overconfidence_is_closed_without_hurting_valid_recall(make):
    plan = build_query_plan("사회 운동")
    false_title = evaluate_document_alignment({
        "title": "직장인 사회 생활을 위한 아침 건강 운동 루틴",
        "markdown": "아침에 스트레칭과 근력 운동으로 체력을 관리합니다.",
    }, plan)
    assert false_title["eligible"] and false_title["level"] == "weak"
    assert false_title["reason"] == "weak_nonadjacent_context"

    spaced_body = evaluate_document_alignment({
        "title": "건강 안내",
        "markdown": "현대 사회에서 일하는 직장인을 위한 하루 10분 홈트레이닝 스트레칭과 근력 운동으로 체력을 유지합니다.",
    }, plan)
    assert spaced_body["eligible"] and spaced_body["level"] == "weak"
    assert spaced_body["reason"] == "weak_nonadjacent_context"

    legit_title = evaluate_document_alignment({
        "title": "한국 사회 운동사",
        "markdown": "이 운동은 전국으로 확산되었다.",
    }, plan)
    assert legit_title["eligible"] and legit_title["level"] == "strong"
    assert legit_title["reason"] == "title_context"

    legit_body = evaluate_document_alignment({
        "title": "자료",
        "markdown": "사회" + "기록 " * 100 + "운동" + "설명 " * 100 + "사회와 운동을 함께 논의한다.",
    }, plan)
    assert legit_body["eligible"] and legit_body["level"] == "medium"

    service = make([
        ("routine", "직장인 사회 생활을 위한 아침 건강 운동 루틴", "아침에 스트레칭과 근력 운동으로 체력을 관리합니다."),
        ("spaced", "건강 안내", "현대 사회에서 일하는 직장인을 위한 하루 10분 홈트레이닝 스트레칭과 근력 운동으로 체력을 유지합니다."),
    ])
    result = await service.research_web("사회 운동", max_pages=2)
    assert all(not page["archive_saved"] for page in result["pages"])
    assert archive_count(service) == 0


def test_three_plus_concept_rich_snippet_one_term_demotion_and_sparse_protection():
    plan = build_query_plan("엘든 링 신화", context="세계관", must_include=["게임"])
    rows = [
        {"url": "https://ex.test/strong", "title": "엘든 링 신화", "snippet": "엘든 링 신화와 세계관 게임 분석입니다."},
        {"url": "https://ex.test/rich1", "title": "신화 모음", "snippet": "신화 이야기를 길게 풀어낸 일반적인 문화 기사입니다. " * 3},
        {"url": "https://ex.test/sparse1", "title": "신화 메모", "snippet": "짧은 신화 메모"},
        {"url": "https://ex.test/hint1", "title": "신화 세계관 게임", "snippet": "신화와 세계관, 그리고 게임 설정을 함께 다룬 긴 설명입니다. " * 2},
    ]
    ordered, _ = rank_web_candidates(rows, plan)
    by_url = {row["url"]: row for row in ordered}
    assert by_url["https://ex.test/strong"]["meta_tier"] == "strong_meta"
    assert by_url["https://ex.test/rich1"]["meta_tier"] == "demoted_meta"
    assert by_url["https://ex.test/sparse1"]["meta_tier"] == "neutral_meta"
    assert by_url["https://ex.test/hint1"]["meta_tier"] != "demoted_meta"


def test_corroborated_three_concept_recall_and_uncorroborated_preservation():
    bare_plan = build_query_plan("악기 조율 역사")
    bare_doc = {"title": "작업 기록", "markdown": "악기 조율은 현의 장력을 조절하는 절차입니다."}
    bare_eval = evaluate_document_alignment(bare_doc, bare_plan)
    assert bare_eval["support_level"] == "weak_unverified"
    assert bare_eval["reason"] == "partial_meaning_support"

    body = "엘든 링은 북유럽 신화의 영향을 받아 제작된 게임입니다."
    for plan, page in [
        (build_query_plan("엘든 링 세계관", context="신화"), {"title": "게임 분석", "markdown": body}),
        (build_query_plan("엘든 링 세계관", must_include=["신화"]), {"title": "게임 분석", "markdown": body}),
        (build_query_plan("엘든 링 세계관", entity_type="game"),
         {"title": "게임 분석", "markdown": "엘든 링은 판타지 게임입니다.", "structured_metadata": {"@type": "VideoGame"}}),
    ]:
        aligned = evaluate_document_alignment(page, plan)
        assert aligned["eligible"]
        assert aligned["level"] == "medium"
        assert aligned["support_level"] == "moderate"
        assert aligned["reason"] == "positive_lexical_support"

    reader = DevDocs(None)
    plan = build_query_plan("엘든 링 세계관", context="신화")
    strong_page = {
        "url": "https://ex.test/full", "title": "엘든 링 세계관",
        "markdown": "# 엘든 링 세계관\n\n엘든 링 세계관과 신화의 구조를 설명합니다.",
        "devdocs": {"content_sha256": hashlib.sha256("# 엘든 링 세계관\n\n엘든 링 세계관과 신화의 구조를 설명합니다.".encode()).hexdigest(),
                    "retrieved_at": "2026-12-08T00:00:00+00:00", "representation": "markdown"},
    }
    corroborated_page = {
        "url": "https://ex.test/corroborated", "title": "게임 신화",
        "markdown": f"# 게임 신화\n\n{body}",
        "devdocs": {"content_sha256": hashlib.sha256(f"# 게임 신화\n\n{body}".encode()).hexdigest(),
                    "retrieved_at": "2026-12-08T00:00:00+00:00", "representation": "markdown"},
    }
    selected = reader.select_sections([strong_page, corroborated_page], "엘든 링 세계관", plan=plan, max_sections=6)
    assert {row["url"] for row in selected["sections"]} == {"https://ex.test/full", "https://ex.test/corroborated"}


def test_paragraph_spread_and_multi_concept_body_terms_keep_moderate_support():
    two_plan = build_query_plan("양자역학 엔트로피")
    two_body = "양자역학의 상태 공간은 " + "실험 데이터를 기록하는 보조 문장입니다. " * 4 + "엔트로피 증가와 연결됩니다."
    two_eval = evaluate_document_alignment({"title": "물리 노트", "markdown": two_body}, two_plan)
    assert two_eval["eligible"] and two_eval["level"] == "medium"
    assert two_eval["reason"] != "weak_nonadjacent_context"

    four_plan = build_query_plan("엘든 링 북유럽 신화")
    four_body = (
        "엘든은 첫 번째 장에서 등장합니다.\n\n" + "배경 서술입니다. " * 25
        + "\n\n북유럽 전승의 모티프를 포함합니다.\n\n" + "작품 해설입니다. " * 25
        + "\n\n신화 구조가 핵심입니다."
    )
    four_eval = evaluate_document_alignment({"title": "작품 해설", "markdown": four_body}, four_plan)
    assert four_eval["eligible"] and four_eval["level"] == "medium"
    assert four_eval["reason"] != "weak_nonadjacent_context"


def test_select_sections_gentle_015_floor_for_first_verified_section_only():
    plan = build_query_plan("사회 운동 역사")

    def make_page(page_url, title, markdown):
        return {
            "url": page_url, "title": title, "markdown": markdown,
            "devdocs": {
                "content_sha256": hashlib.sha256(markdown.encode()).hexdigest(),
                "retrieved_at": "2026-12-08T00:00:00+00:00", "representation": "markdown",
            },
        }

    filler = "일반적인 배경 서술 문단입니다. " * 260
    page_a = make_page(
        "https://ex.test/a", "사회 운동 역사",
        "# 사회 운동 역사\n\n"
        + ("사회 운동 역사 기록입니다. " * 10)
        + f"\n\n## 부록 메모\n\n{filler} 역사 단상."
    )
    page_b = make_page(
        "https://ex.test/b", "기록",
        f"# 시민 연대\n\n{filler} 사회의 전개와 운동의 흐름 및 역사를 간략히 적습니다."
    )
    assert evaluate_document_alignment(page_a, plan)["support_level"] == "strong"
    assert evaluate_document_alignment(page_b, plan)["support_level"] == "moderate"
    reader = DevDocs(None)
    # Check individual scores so we know page_b is strictly inside [0.15*best, 0.25*best)
    best_a = reader.select_sections([page_a], "사회 운동 역사", plan=plan, max_sections=6)["sections"]
    best_b = reader.select_sections([page_b], "사회 운동 역사", plan=plan, max_sections=6)["sections"]
    assert len(best_a) == 1 and len(best_b) == 1
    assert best_a[0]["score"] * 0.15 <= best_b[0]["score"] < best_a[0]["score"] * 0.25
    selected = reader.select_sections([page_a, page_b], "사회 운동 역사", plan=plan, max_sections=6)
    urls = [row["url"] for row in selected["sections"]]
    assert urls == ["https://ex.test/a", "https://ex.test/b"]
    best_combined = selected["sections"][0]["score"]
    assert best_combined * 0.15 <= selected["sections"][1]["score"] < best_combined * 0.25


async def test_multi_provider_rank_fusion_and_fair_slot_selection(make, monkeypatch):
    web_rows = [
        {"url": f"https://web.example.test/{i}.md", "title": "Van Gogh painting", "snippet": "Van Gogh painting notes."}
        for i in range(6)
    ]
    met_url = "https://collectionapi.metmuseum.org/public/collection/v1/objects/436532"
    service = make([("unused", "unused", "unused")])
    for i in range(6):
        service.fetcher.routes[f"https://web.example.test/{i}.md"] = FetchResult(
            f"https://web.example.test/{i}.md",
            b"# Van Gogh painting\n\nVan Gogh painting notes and brushwork.",
            "text/markdown", 200, {}, 64, 64,
        )
    record = {"objectID": 436532, "title": "Self-Portrait", "artistDisplayName": "Vincent van Gogh",
              "objectDate": "1887", "department": "European Paintings", "isPublicDomain": True}
    service.fetcher.routes[met_url] = FetchResult(met_url, json.dumps(record).encode(), "application/json", 200, {}, 128, 128)

    async def web_search(query, **kwargs):
        return {"status": "ok", "effective_query": query, "results": web_rows}

    async def met_search(self, query, **kwargs):
        return {"status": "ok", "results": [
            {"url": met_url, "title": "Met object 436532", "object_id": 436532, "source_engine": "met"}
        ]}

    service.discovery.search = web_search
    monkeypatch.setattr(MetCollection, "search", met_search)
    result = await service.research_web("Van Gogh painting", sources=["web", "met"], max_pages=2)
    met_candidate = next(row for row in result["candidates"] if row["source_engine"] == "met")
    assert met_candidate["provider_local_rank"] == 0
    assert met_candidate["intent_alignment"]["provider_prior"] == 0.8
    assert {page["url"] for page in result["pages"]} == {"https://web.example.test/0.md", met_url}


async def test_multi_provider_web_and_primary_sources_fair_three_slots(make, monkeypatch):
    service = make([])
    web_rows = [
        {"url": f"https://web.example.test/{i}.md", "title": "1776 declaration history", "snippet": "1776 declaration history text."}
        for i in range(4)
    ]
    loc_url = "https://www.loc.gov/item/1776001/"
    ia_url = "https://archive.org/details/decl1776"
    for target, body in [
        *[(f"https://web.example.test/{i}.md", "# 1776 declaration history\n\n1776 declaration history notes.") for i in range(4)],
        (loc_url, "# 1776 declaration history\n\nLibrary of Congress 1776 declaration history item."),
        (ia_url, "# 1776 declaration history\n\nInternet Archive 1776 declaration history text."),
    ]:
        service.fetcher.routes[target] = FetchResult(target, body.encode(), "text/markdown", 200, {}, len(body), len(body))

    async def web_search(query, **kwargs):
        return {"status": "ok", "effective_query": query, "results": web_rows}

    async def loc_search(self, query, **kwargs):
        return {"status": "ok", "results": [
            {"url": loc_url, "title": "1776 declaration", "snippet": "1776 declaration", "source_engine": "loc"}
        ]}

    async def ia_search(self, query, **kwargs):
        return {"status": "ok", "results": [
            {"url": ia_url, "title": "1776 declaration", "snippet": "1776 declaration", "source_engine": "internetarchive"}
        ]}

    service.discovery.search = web_search
    monkeypatch.setattr(LibraryOfCongress, "search", loc_search)
    monkeypatch.setattr(InternetArchive, "search", ia_search)
    result = await service.research_web("1776 declaration history", sources=["web", "primary_sources"], max_pages=3)
    assert {page["url"] for page in result["pages"]} == {"https://web.example.test/0.md", loc_url, ia_url}


def test_single_provider_selection_behavior_matches_r6():
    plan = build_query_plan("사회 운동")
    entries = [
        {"url": "https://ex.test/0", "title": "원자료 목록", "snippet": "짧은 목록", "source_engine": "web"},
        {"url": "https://ex.test/1", "title": "사회 운동", "snippet": "사회 운동은 시민의 집합행동입니다.", "source_engine": "web"},
        {"url": "https://ex.test/2", "title": "보조 목록", "snippet": "짧은 보조 목록", "source_engine": "web"},
    ]
    ordered, _ = rank_web_candidates(entries, plan)
    selected = select_candidates_for_read(ordered, 2)
    assert [row["url"] for row in selected] == ["https://ex.test/1", "https://ex.test/0"]
    assert selected[0]["selection_reason"] == "selected_intent_top"
    assert selected[1]["selection_reason"] == "selected_provider_guard"

    close_entries = [
        {"url": "https://ex.test/0", "title": "사회와 운동", "snippet": "짧은 목록", "source_engine": "web"},
        {"url": "https://ex.test/1", "title": "사회 운동", "snippet": "사회 운동은 시민의 집합행동입니다.", "source_engine": "web"},
    ]
    close_ordered, _ = rank_web_candidates(close_entries, plan)
    close_selected = select_candidates_for_read(close_ordered, 2)
    assert [row["url"] for row in close_selected] == ["https://ex.test/0", "https://ex.test/1"]
    assert close_selected[0]["selection_reason"] == "selected_provider_guard"
    assert close_selected[1]["selection_reason"] == "selected_intent_top"


async def test_extreme_deadline_merged_alignment_timeout_projects_truthful_saved_page(make, monkeypatch):
    service = make([("social", "사회 운동", SOCIAL)])
    original_save = service._save_capture
    original_eval = research.evaluate_document_alignment
    merged_markdown = SOCIAL + "\n\n병합된 후속 창 본문입니다."
    merged_digest = hashlib.sha256(merged_markdown.encode()).hexdigest()
    eval_calls = 0

    def merging_save(page, *, fetched_at):
        # The merged window returned by the real save is also persisted.
        merged = dict(page, markdown=merged_markdown, devdocs=dict(page["devdocs"], content_sha256=merged_digest))
        return original_save(merged, fetched_at=fetched_at)

    def timed_out_on_second_eval(page, plan):
        nonlocal eval_calls
        eval_calls += 1
        if eval_calls >= 2:
            raise TimeoutError
        return original_eval(page, plan)

    monkeypatch.setattr(service, "_save_capture", merging_save)
    monkeypatch.setattr(research, "evaluate_document_alignment", timed_out_on_second_eval)
    result = await service.research_web("사회 운동")
    assert eval_calls == 2
    assert archive_count(service) == 1
    assert result["status"] == "partial"
    assert not result["sections"] and not result["unverified_excerpts"]
    assert len(result["pages"]) == 1
    page = result["pages"][0]
    assert page["archive_saved"] is True
    assert page["merged_alignment_timed_out"] is True
    assert page["content_sha256"] == merged_digest
    assert page["read_archive_hint"] == {"url": url("social"), "offset": 0, "expected_content_sha256": merged_digest}
    assert service.read_archive(**page["read_archive_hint"])["markdown"] == merged_markdown
    assert page["intent_alignment"]["reason"] == "merged_alignment_timeout"
    assert not page["intent_alignment"]["eligible"]
    failure = next(row for row in result["failed_urls"] if row.get("stage") == "merged_alignment")
    assert failure["status"] == "total_timeout"
    assert failure["archive_saved"] is True


async def test_deadline_before_originals_save_and_before_capture_save(make, monkeypatch):
    # Case 1: deadline expires right before originals.save -> no orphaned original saved
    service1 = make([("social", "사회 운동", SOCIAL)])
    orig_suffix = research.document_suffix
    t_now = time.monotonic()

    def fake_suffix(*args, **kwargs):
        monkeypatch.setattr(time, "monotonic", lambda: t_now + 120.0)
        return orig_suffix(*args, **kwargs)

    # Start with plenty of time, then expire inside document_suffix before originals.save
    monkeypatch.setattr(research, "TOTAL_SECONDS", 60.0)
    monkeypatch.setattr(research, "document_suffix", fake_suffix)
    monkeypatch.setattr(time, "monotonic", lambda: t_now)
    res1 = await service1.research_web("사회 운동")
    assert archive_count(service1) == 0
    assert not service1.originals.root.exists()
    assert any(row["stage"] == "before_save" for row in res1["failed_urls"])

    # Case 2: originals.save succeeds, then deadline expires before _save_capture -> raw_original_stored=True
    service2 = make([("social", "사회 운동", SOCIAL)])
    monkeypatch.setattr(research, "document_suffix", orig_suffix)
    orig_save_orig = service2.originals.save

    def expiring_orig_save(*args, **kwargs):
        stored = orig_save_orig(*args, **kwargs)
        monkeypatch.setattr(time, "monotonic", lambda: t_now + 120.0)
        return stored

    monkeypatch.setattr(time, "monotonic", lambda: t_now)
    monkeypatch.setattr(service2.originals, "save", expiring_orig_save)
    res2 = await service2.research_web("사회 운동")
    assert archive_count(service2) == 0
    failure2 = next(row for row in res2["failed_urls"] if row["stage"] == "before_capture_save")
    assert failure2["raw_original_stored"] is True


def test_desktop_ui_notices_for_truncation_metadata_only_and_reason_labels(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required for frontend UI contract")
    script_path = Path(server.__file__).parent / "desktop/static/app.js"
    harness = tmp_path / "r7-ui.cjs"
    harness.write_text(r'''
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
class Element {
  constructor(tag="div") { this.tag=tag;this.children=[];this.value="";this.checked=false;this.handlers={};this.classList={toggle(){}}; }
  append(...children){this.children.push(...children);}
  replaceChildren(){this.children=[];}
  addEventListener(event,fn){this.handlers[event]=fn;}
  querySelectorAll(){return [];}
  setAttribute(){}
  focus(){}
  scrollIntoView(){}
  set innerHTML(_){throw Error("unsafe HTML sink");}
  set outerHTML(_){throw Error("unsafe HTML sink");}
}
const ids={};const el=id=>ids[id]??=(new Element());
const document={getElementById:el,createElement:tag=>new Element(tag),createTextNode:text=>({textContent:text}),querySelectorAll:()=>[]};
const context={document,URL,Blob,console,setTimeout,clearTimeout,location:{href:"http://127.0.0.1:8766/"},history:{replaceState(){}},
 sessionStorage:{getItem:()=>"synthetic-session",setItem(){},removeItem(){}},fetch:async()=>({ok:true,json:async()=>({status:"ready"})})};
vm.createContext(context);vm.runInContext(fs.readFileSync(process.argv[2],"utf8"),context);
const flatten=e=>[e,...(e.children||[]).flatMap(flatten)];

context.render({status:"partial",truncated:true,warnings:["response_byte_limit"],sections:[{text:"ok",url:"https://ex.test/1"}]},"research_web",{});
let nodes=flatten(el("results"));
let notices=nodes.filter(e=>e.className==="notice").map(e=>e.textContent||"").join("\n");
assert.ok(notices.includes("48 KiB"));
assert.ok(notices.includes("continue")&&notices.includes("read_archive")&&notices.includes("scrape_url"));
assert.ok(!notices.includes("response_byte_limit"));

context.render({status:"metadata_only",sections:[]},"research_web",{});
nodes=flatten(el("results"));
notices=nodes.filter(e=>e.className==="notice").map(e=>e.textContent||"").join("\n");
assert.ok(notices.includes("메타데이터만"));
assert.ok(!notices.includes("metadata_only"));

const expectedLabels = {
  short_compound_only: "짧은 어휘 접두·복합어만 일치",
  bare_meaning_unverified: "단독 키워드 문맥 미확인",
  partial_meaning_support: "질문 개념 일부만 확인됨",
  weak_nonadjacent_context: "질문 어휘가 떨어져 있음",
  partial_term_only: "일부 검색어만 본문에 존재",
  metadata_only_match: "제목·메타데이터만 일치",
};
const gapReasons = ["partial_term_only", "metadata_only_match"];
for (const [reason, label] of Object.entries(expectedLabels)) {
  context.render({
    status:"partial",
    sections:[],
    unverified_excerpts:[{
      url:"https://ex.test/u",title:"Source",text:"Fragment",char_range:[0,8],
      content_sha256:"a".repeat(64),archive_saved:false,reason,
      support_level:gapReasons.includes(reason)?"unverified_lexical_gap":"weak_unverified",
      semantic_truth_verified:false,
    }],
  },"research_web",{});
  const box=flatten(el("results")).find(e=>e.className==="unverified-excerpts");
  const smallText=flatten(box).filter(e=>e.className==="small").map(e=>e.textContent||"").join("\n");
  assert.ok(smallText.includes(label), "Missing Korean label for " + reason);
}
console.log("R7_UI_OK");
''', encoding="utf-8")
    result = subprocess.run([node, str(harness), str(script_path)], capture_output=True, text=True, encoding="utf-8", check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "R7_UI_OK" in result.stdout


def test_malformed_provider_local_rank_and_section_short_pair_window_are_guarded():
    from local_crawler.query_intent import section_alignment

    plan = build_query_plan("사회 운동")
    ordered, _ = rank_web_candidates([
        {"url": "https://ex.test/neg", "title": "사회 운동", "snippet": "사회 운동", "provider_local_rank": -2},
        {"url": "https://ex.test/bool", "title": "사회 운동", "snippet": "사회 운동", "provider_local_rank": False},
        {"url": "https://ex.test/str", "title": "사회 운동", "snippet": "사회 운동", "provider_local_rank": "bad"},
    ], plan)
    assert [row["provider_local_rank"] for row in ordered] == [0, 1, 2]

    spaced = "현대 사회에서 일하는 직장인을 위한 하루 10분 홈트레이닝 스트레칭과 근력 운동으로 체력을 유지합니다."
    doc_eval = evaluate_document_alignment({"title": "건강 안내", "markdown": spaced}, plan)
    sec_eval = section_alignment(spaced, ["안내"], plan, doc_eval)
    assert doc_eval["level"] == "weak" and sec_eval["score_bonus"] == 0.0


async def test_synthetic_multigenre_r7_recall_and_off_sense_precision(make):
    """Deterministic multi-genre benchmark (game, subculture, pop culture, art, history, tech, admissions)."""
    cases = [
        # (genre, query, kwargs, relevant_title, relevant_body, off_sense_title, off_sense_body)
        ("game", "엘든 링 세계관", {"context": "신화", "entity_type": "game"},
         "엘든 링 세계관 분석", "엘든 링은 북유럽 신화와 켈트 신화의 영향을 받은 게임입니다.",
         "금반지 링 공예", "전통 링 장식과 금속 공예를 안내합니다."),
        ("subculture", "동인 행사 부스", {},
         "동인 행사 부스 안내", "동인 행사 부스 배치도와 참가 규정을 안내합니다.",
         "부스 인테리어", "사무실 부스 시공과 방음 자재를 소개합니다."),
        ("pop_culture", "곡성", {"context": "2016 영화", "entity_type": "film_tv"},
         "곡성 (2016 영화)", "2016 영화 곡성의 서사와 연출을 설명합니다.",
         "곡성군 관광", "전남 곡성군 여행 코스와 숙박을 안내합니다."),
        ("art", "르네상스 회화 원근법", {},
         "르네상스 회화", "르네상스 회화에서는 선 원근법으로 공간감을 표현했습니다.",
         "현대 건축 회화전", "건축 박람회 안내 문구입니다. 회화 원근법은 다루지 않습니다."),
        ("history", "사회 운동의 정의", {},
         "사회 운동의 정의", "사회 운동은 시민의 집합행동이며 제도 변화를 추구합니다.",
         "직장인 사회 생활을 위한 아침 건강 운동 루틴", "아침에 스트레칭과 근력 운동으로 체력을 관리합니다."),
        ("tech", "양자역학 엔트로피 정의 알려줘", {},
         "양자역학 엔트로피", "양자역학의 상태 밀도 행렬은 " + "보조 수식 서술입니다. " * 3 + "엔트로피 계산에 쓰입니다.",
         "양자역학 개론", "이 문서는 양자역학 엔트로피를 설명하지 않습니다."),
        ("admissions", "2027학년도 수시 전형", {},
         "2027학년도 수시 전형 안내", "2027 수시 전형 지원 자격과 제출 서류를 안내합니다.",
         "정시 모집 안내", "2027 정시 모집 일정과 군별 배치를 안내합니다."),
    ]
    recalled = 0
    off_sense_blocked_or_weak = 0
    for genre, query, kwargs, rel_title, rel_body, off_title, off_body in cases:
        extra_meta = {"structured_metadata": {"@type": "VideoGame"}} if genre == "game" else (
            {"structured_metadata": {"@type": "Movie"}} if genre == "pop_culture" else {}
        )
        off_meta = {"structured_metadata": {"@type": "Place"}} if genre == "pop_culture" else {}
        plan = build_query_plan(query, **kwargs)
        rel = evaluate_document_alignment({"title": rel_title, "markdown": rel_body, **extra_meta}, plan)
        off = evaluate_document_alignment({"title": off_title, "markdown": off_body, **off_meta}, plan)
        if rel["eligible"] and rel["support_level"] in {"strong", "moderate"}:
            recalled += 1
        if (not off["eligible"]) or off["support_level"] == "weak_unverified":
            off_sense_blocked_or_weak += 1

    assert recalled == len(cases), f"Expected full recall across {len(cases)} genres, got {recalled}"
    assert off_sense_blocked_or_weak == len(cases), (
        f"Expected all {len(cases)} off-sense docs blocked or weak, got {off_sense_blocked_or_weak}"
    )

    # Also verify end-to-end research_web returns only the relevant doc for the history justice/social case.
    service = make([
        ("off", "직장인 사회 생활을 위한 아침 건강 운동 루틴", "아침에 스트레칭과 근력 운동으로 체력을 관리합니다."),
        ("rel", "사회 운동의 정의", SOCIAL),
    ])
    res = await service.research_web("사회 운동의 정의", max_pages=2)
    assert [row["url"] for row in res["sections"]] == [url("rel")]
    with sqlite3.connect(service.settings.db_path) as db:
        assert db.execute("SELECT count(*) FROM archive_pages").fetchone()[0] == 1
