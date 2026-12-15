"""Synthetic scope constraints, from validated inputs to selection and persistence."""

from copy import deepcopy
import hashlib
import unicodedata

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.decision_rerank import HARD_REJECT_REASONS
from local_crawler.devdocs import DevDocs
from local_crawler.network import SafeFetcher
from local_crawler.query_intent import (
    build_query_plan,
    can_excerpt_unverified,
    evaluate_document_alignment,
    intent_diagnostics,
    rank_web_candidates,
    requested_section_scope,
    scope_labels,
    select_candidates_for_read,
)
from local_crawler.service import CrawlerService
from local_crawler.universal_research import _apply_document_decision


TOPIC = "면접 대상 서류"
SCOPE = "하늘대학교 2029학년도 수시 기회균형전형"
SCOPES = {
    "institution": {"하늘대"},
    "academic_year": {"2029"},
    "admission_round": {"수시"},
    "program": {"기회균형전형"},
}
OTHER = "푸른대학교 2028학년도 정시 일반전형"
URL = "https://intent.example.test/guide.md"
FORCE = {
    "choice": "same_sense_relevant",
    "choice_confidence": 1.0,
    "score": 3.0,
    "score_confidence": 1.0,
}


def page(markdown, title="입학 안내"):
    return {
        "markdown": markdown,
        "title": title,
        "url": URL,
        "final_url": URL,
        "devdocs": {"content_sha256": hashlib.sha256(markdown.encode()).hexdigest()},
    }


def article(label, text):
    return f"## {label}\n\n면접 대상 서류는 {text}입니다.\n\n"


def chosen(body, query=TOPIC, **hints):
    document = page(body)
    results = DevDocs(None).select_sections(
        [document],
        query,
        plan=build_query_plan(query, **hints),
        max_sections=6,
    )["sections"]
    for sec in results:
        assert sec["text"] == body[slice(*sec["char_range"])]
        assert sec["content_sha256"] == document["devdocs"]["content_sha256"]
    return results


@pytest.mark.parametrize(
    "query,hints",
    [
        (f"{SCOPE} {TOPIC}", {}),
        (TOPIC, {"context": SCOPE}),
        (
            TOPIC,
            {
                "context": "재학생 선발 관련 자료의 본문에 있는 자격 증빙 정보를 읽고 있습니다. "
                + SCOPE
            },
        ),
        (TOPIC, {"must_include": SCOPE.split()}),
        (
            f"하늘대에서는 {TOPIC}",
            {"context": "2029학년도 수시에서", "must_include": ["기회균형전형"]},
        ),
        (TOPIC, {"context": unicodedata.normalize("NFD", SCOPE)}),
    ],
)
def test_scope_survives_field_boundaries_without_rewriting_input(query, hints):
    body = "# 입학 일정\n\n" + article(OTHER, "신청서") + article(SCOPE, "확인서")
    plan = build_query_plan(query, **hints)
    assert requested_section_scope(plan) == SCOPES
    assert plan.raw_query == query and len(plan.context_terms) <= 8
    sections = chosen(body, query, **hints)
    assert len(sections) == 1 and "확인서" in sections[0]["text"]
    assert not sections[0]["unconfirmed_scope"]
    assert {s["kind"] for s in sections[0]["scope_evidence"]} == SCOPES.keys()


@pytest.mark.parametrize(
    "label",
    [
        "푸른대학교 2029학년도 수시 기회균형전형",
        "하늘대학교 2028학년도 수시 기회균형전형",
        "하늘대학교 2029학년도 정시 기회균형전형",
        "하늘대학교 2029학년도 수시 일반전형",
    ],
)
def test_single_contradictory_scope_is_neither_rescued_nor_quoted(label):
    plan = build_query_plan(TOPIC, context=SCOPE)
    document = page(article(label, "신청서"), title=SCOPE)
    result = evaluate_document_alignment(document, plan)
    assert not result["eligible"] and not can_excerpt_unverified(result)
    assert result["reason"] == "scope_mismatch" and result["reason"] in HARD_REJECT_REASONS
    assert _apply_document_decision(deepcopy(result), FORCE, document, plan) == result


def test_mixed_unknown_and_untrusted_labels_do_not_become_single_mismatch():
    plan = build_query_plan(TOPIC, context=SCOPE)
    for body in (
        article(OTHER, "신청서") + article(SCOPE, "확인서"),
        "# 면접 대상 서류\n\n2028년 1월 2일 발표. 면접 대상 서류는 확인서입니다.",
        "# 면접 대상 서류\n\n[업무 안내](https://example.test/v3.2/2028학년도) 면접 대상 서류 확인.",
        "# 면접 대상 서류\n\n면접 대상 서류를 확인하세요.\n\n"
        + chr(96) * 3
        + "\n"
        + OTHER
        + "\n"
        + chr(96) * 3,
        "# 면접 대상 서류\n\n면접 대상 서류 확인.\n\n<div hidden>2028학년도 수시</div>",
        "# 면접 대상 서류\n\n면접 대상 서류 안내입니다. 이 문서는 2028학년도를 다루지 않습니다.",
    ):
        assert evaluate_document_alignment(page(body, title=OTHER), plan)["eligible"]
    [unknown] = chosen("# 안내\n\n2029년 게시. 면접 대상 서류 안내입니다.", context=SCOPE)
    assert set(unknown["unconfirmed_scope"]) == SCOPES.keys() and not unknown["scope_evidence"]


@pytest.mark.parametrize(
    "query,options,axis",
    [
        (f"{SCOPE} {TOPIC}", {"context": "2028학년도"}, "academic_year"),
        (f"{SCOPE} {TOPIC}", {"must_include": ["푸른대학교"]}, "institution"),
        (f"{SCOPE} {TOPIC}", {"exclude_terms": ["하늘대"]}, "institution"),
        (TOPIC, {"context": "수시", "must_include": ["정시"]}, "admission_round"),
        (TOPIC, {"must_include": ["2029학년도"], "exclude_terms": ["2029학년도"]}, "academic_year"),
        ("동굴 게임 v2.5 보상", {"context": "v2.4"}, "version"),
        ("지역 기록", {"must_include": ["현장 일지"], "exclude_terms": ["현장 일지"]}, "terms"),
    ],
)
def test_conflicting_inputs_require_clarification_without_automatic_alignment(query, options, axis):
    plan = build_query_plan(query, **options)
    doc = page(article(OTHER, "신청서") + article(SCOPE, "확인서"))
    result = evaluate_document_alignment(doc, plan)
    assert not result["eligible"] and not can_excerpt_unverified(result)
    assert _apply_document_decision(deepcopy(result), FORCE, doc, plan) == result
    for observed in ([], [result]):
        diagnostics = intent_diagnostics(plan, [], observed)
        assert diagnostics["clarification_needed"] and axis in diagnostics["scope_conflicts"]
        assert "conflicting_scope" in diagnostics["caller_handoff"]["reasons"]
        assert diagnostics["alignment_confidence"] == "low"


@pytest.mark.parametrize(
    "label",
    [
        "조선시대 사료",
        "근현대 사회운동",
        "청동기시대 도구",
        "소방구조대 기록",
        "전문대학 면접",
        "해당대학 서류",
        "우리대학 학과",
        "수도권대학 지원",
        "3.14 근삿값",
        "게시일 2029년 1월 2일",
        "2029년에 열렸나요?",
        "면접 2회 참여",
        "행사 발표일 2029년 9월 1일",
        "수시로 변경하는 규정",
        "2029년 공고된 여울 축제",
        "철도 정시 도착",
        "영웅 원정대 기록",
        "Figure 3.14",
    ],
)
def test_scope_labels_do_not_turn_ordinary_words_or_dates_into_constraints(label):
    assert not requested_section_scope(build_query_plan(label))
    assert not requested_section_scope(build_query_plan("기록 열람", context=label))


def test_negated_values_are_not_additional_positive_targets():
    for query in ("푸른대학교 말고 하늘대학교 수시", "푸른대학교가 아니라 하늘대학교 수시"):
        plan = build_query_plan(query, exclude_terms=["2028학년도"])
        assert requested_section_scope(plan) == {
            "institution": {"하늘대"},
            "admission_round": {"수시"},
        }
    plan = build_query_plan("수시에서 제출하지 않아도 되는 서류는?", context="2029학년도")
    assert requested_section_scope(plan) == {"academic_year": {"2029"}, "admission_round": {"수시"}}
    assert requested_section_scope(build_query_plan(TOPIC, exclude_terms=["2028학년도"])) == {}
    assert requested_section_scope(build_query_plan("v2.0 제외")) == {}
    assert requested_section_scope(build_query_plan("Tool v1.2, not v2.0")) == {"version": {"1.2"}}


def test_omitted_particles_and_negated_facts_are_distinct_from_negated_targets():
    assert requested_section_scope(build_query_plan("수시에서 제출하지 않아도 된다")) == {
        "admission_round": {"수시"}
    }
    assert requested_section_scope(build_query_plan("2028학년도 아닌 2029학년도")) == {
        "academic_year": {"2029"}
    }
    assert requested_section_scope(build_query_plan("새지대 지원")) == {"institution": {"새지대"}}
    assert requested_section_scope(build_query_plan("v1.2에서 v2.0으로 바뀐 규칙")) == {
        "version": {"1.2", "2.0"}
    }


def test_side_by_side_targets_and_scoped_abbreviations_are_distinct_from_stale_context():
    plan = build_query_plan("새지대 및 푸른대 2029학년도 수시와 정시 등록")
    assert requested_section_scope(plan) == {
        "institution": {"새지대", "푸른대"},
        "academic_year": {"2029"},
        "admission_round": {"수시", "정시"},
    }
    assert not intent_diagnostics(plan, [], [])["clarification_needed"]
    mixed = build_query_plan("v1.2와 v2.0 게임 보상 비교", context="v3.5")
    assert intent_diagnostics(mixed, [], [])["clarification_needed"]
    assert requested_section_scope(mixed) == {"version": {"1.2", "2.0"}}
    english = build_query_plan(
        "Compare Alder University 2027 admissions and Birch University 2028 admissions"
    )
    assert requested_section_scope(english)["institution"] == {
        "alder university",
        "birch university",
    }


@pytest.mark.parametrize(
    "query", ["수시 등록 포기 시 정시 지원 조건", "수시 발표 후 정시 지원", "수시·정시 지원 기준"]
)
def test_conditions_can_relate_two_rounds_without_an_explicit_comparison(query):
    plan = build_query_plan(query)
    assert requested_section_scope(plan) == {"admission_round": {"수시", "정시"}}
    assert not intent_diagnostics(plan, [], [])["clarification_needed"]


def test_untranslated_names_are_unconfirmed_at_document_and_candidate_stages():
    plan = build_query_plan(TOPIC, context="하늘대")
    body = article("Sky University", "수료증")
    result = evaluate_document_alignment(page(body), plan)
    assert result["eligible"] and "scope_mismatches" not in result
    [row], _ = rank_web_candidates([{"url": URL, "title": "Sky University"}], plan)
    assert "scope_fit" not in row["intent_alignment"]


def test_nfd_source_labels_keep_original_coordinates():
    prefix = "앞 "
    nfd = unicodedata.normalize("NFD", "Straße " + SCOPE)
    original = prefix + nfd
    labels = list(scope_labels(nfd, offset=len(prefix)))
    assert {kind for kind, _, _ in labels} == SCOPES.keys()
    for kind, value, span in labels:
        raw = unicodedata.normalize("NFC", original[slice(*span)])
        assert raw == ("하늘대학교" if kind == "institution" else value)
    src = unicodedata.normalize("NFD", article(OTHER, "신청서") + article(SCOPE, "확인서"))
    [correct] = chosen(src, context=SCOPE)
    assert "확인서" in unicodedata.normalize("NFC", correct["text"])


@pytest.mark.parametrize("query", ["v1.2와 v2.0 비교", "v1.2와 2.0 비교", "버전 1.2와 2.0 비교"])
def test_version_comparison_preserves_each_side(query):
    plan = build_query_plan("게임 보상 " + query)
    assert requested_section_scope(plan)["version"] == {"1.2", "2.0"}
    sections = chosen(
        "## v2.0\n\n게임 보상: 금화 열 개.\n\n## v1.2\n\n게임 보상: 금화 두 개.\n",
        "게임 보상 " + query,
    )
    assert {e["value"] for s in sections for e in s["scope_evidence"]} == {"1.2", "2.0"}


@pytest.mark.parametrize("version", ["v1.2에서", "1.2 버전", "버전 1.2", "v1.2."])
def test_single_version_with_particle_or_period(version):
    assert requested_section_scope(build_query_plan("게임 보상", context=version)) == {
        "version": {"1.2"}
    }


def test_comparison_does_not_form_unrequested_cross_product():
    query = "하늘대학교 2029학년도와 푸른대학교 2028학년도 면접 대상 서류 비교"
    body = (
        article("하늘대학교 2028학년도", "신청서")
        + article("푸른대학교 2029학년도", "상장")
        + article("푸른대학교 2028학년도", "확인서")
        + article("하늘대학교 2029학년도", "추천서")
    )
    sections = chosen(body, query)
    assert len(sections) == 2
    assert any("확인서" in s["text"] for s in sections)
    assert any("추천서" in s["text"] for s in sections)
    assert not any("상장" in s["text"] or "신청서" in s["text"] for s in sections)


@pytest.mark.parametrize(
    "desired,wrong",
    [
        ("제12회 여울 축제", "제11회 여울 축제"),
        ("여울 축제 2회차", "여울 축제 1회차"),
        ("2029년 여울 축제", "2028년 여울 축제"),
        ("2029년 시행", "2028년 시행"),
        ("제3판", "제2판"),
        ("v1.2", "v2.0"),
    ],
)
def test_time_and_edition_scope_selects_the_correct_sibling(desired, wrong):
    document = article(wrong, "신청서") + article(desired, "확인서")
    [selected] = chosen(document, context=desired)
    assert "확인서" in selected["text"] and selected["scope_evidence"]
    assert not evaluate_document_alignment(
        page(article(wrong, "신청서")), build_query_plan(TOPIC, context=desired)
    )["eligible"]


@pytest.mark.parametrize(
    "topic,hint,other",
    [
        ("항구 읍지 조항", "원전", "후대 해설"),
        ("여울 마지막 장면", "원작 소설", "영화판"),
        ("여울 마지막 장면", "영화판", "원작 소설"),
    ],
)
def test_explicit_role_and_adaptation_are_local_to_the_right_section(topic, hint, other):
    body = f"# 자료집\n\n## {other}\n\n{topic} 다른 구절입니다.\n\n## {hint}\n\n{topic} 찾는 구절입니다.\n"
    [found] = chosen(body, topic, context=hint)
    assert "찾는 구절" in found["text"]
    both = chosen(body, f"{topic} {hint} {other} 비교")
    assert len(both) == 2


@pytest.mark.parametrize("target,other", [("사회 운동", "신체 운동"), ("어촌 협약", "항만 협약")])
def test_distinct_qualified_sibling_topics_need_explicit_support(target, other):
    noun = target.split()[1]
    content = (
        f"## {other}\n\n{noun} 확산 경로는 별도 모임입니다.\n\n"
        f"## {target}\n\n{noun} 확산 경로는 지역 연합입니다.\n"
    )
    body = "# 조사 기록\n\n" + content
    for query, hints in (
        (target.replace(" ", "") + " 확산", {}),
        (f"{noun} 확산", {"context": target}),
    ):
        [result] = chosen(body, query, **hints)
        assert "지역 연합" in result["text"]
    assert len(chosen(body, f"{noun} 확산")) == 2
    assert len(chosen(body, f"{noun} 확산 {target} {other} 비교")) == 2
    # Other headings, and paragraphs actually discussing the intended subject, stay eligible.
    includes_both = body.replace("별도 모임", f"{target} 참여 모임")
    assert len(chosen(includes_both, f"{noun} 확산", context=target)) == 2
    separate_parents = body.replace("## " + target, "# 새 단원\n\n## " + target)
    assert len(chosen(separate_parents, f"{noun} 확산", context=target)) == 2


def test_unread_metadata_is_a_preference_even_when_scope_clashes():
    wrong, good = {"url": URL, "title": OTHER}, {"url": URL + "/next", "title": SCOPE}
    plan = build_query_plan(TOPIC, context=SCOPE)
    ranked, summary = rank_web_candidates([wrong, good], plan)
    assert summary["eligible"] == 2 and ranked[0]["url"] == good["url"]
    assert select_candidates_for_read(ranked, 1)[0]["url"] == good["url"]
    [only], _ = rank_web_candidates([wrong], plan)
    assert select_candidates_for_read([only], 1)[0]["url"] == wrong["url"]
    assert not only["intent_alignment"]["metadata_is_body_evidence"]


def test_explicit_metadata_breaks_a_tie_without_changing_a_sparse_provider_order():
    entries = [
        {"url": URL + str(i), "title": title} for i, title in enumerate(("입학 안내", SCOPE))
    ]
    plan = build_query_plan(TOPIC, context=SCOPE)
    ranked, _ = rank_web_candidates(entries, plan)
    assert select_candidates_for_read(ranked, 1)[0]["url"] == entries[1]["url"]
    entries[1]["title"] = "입학 안내"
    ranked, _ = rank_web_candidates(entries, plan)
    assert select_candidates_for_read(ranked, 1)[0]["url"] == entries[0]["url"]


@pytest.mark.parametrize("direct", [False, True])
async def test_discovered_mismatch_does_not_save_and_user_requested_url_still_can(tmp_path, direct):
    raw = article(OTHER, "신청서").encode()

    async def resolve(host, port):
        return ["93.184.216.34"]

    def transport(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        return httpx.Response(200, headers={"content-type": "text/markdown"}, content=raw)

    async def search(query, **kwargs):
        assert not direct
        return {"status": "ok", "results": [{"url": URL, "title": SCOPE}]}

    service = CrawlerService(
        Settings(
            db_path=tmp_path / "db.sqlite",
            document_root=tmp_path / "inbox",
            decisions_api="off",
            app_mcp="off",
        ),
        allow_local_files=False,
        fetcher=SafeFetcher(interval=0, resolver=resolve, transport=httpx.MockTransport(transport)),
    )
    service.discovery.search = search
    try:
        result = await service.research_web(TOPIC, context=SCOPE, urls=[URL] if direct else None)
        [loaded] = result["pages"]
        assert loaded["intent_alignment"]["reason"] == "scope_mismatch"
        assert not result["sections"] and not result["unverified_excerpts"]
        assert loaded["archive_saved"] is direct and loaded["raw_original_stored"] is direct
        stored = service.archive.get_stored(URL, 10**12)
        if direct:
            assert service.originals.read(stored["original"]) == raw
        else:
            assert stored is None and not service.originals.root.exists()
    finally:
        await service.aclose()
