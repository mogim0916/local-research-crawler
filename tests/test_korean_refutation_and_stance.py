"""Regression tests for Korean refutation recovery, eligibility/credit/table guards, and Decisions stance."""
from __future__ import annotations

import hashlib
import json

import httpx
import pytest

from local_crawler._korean_claim import eligibility_conflict
from local_crawler._korean_work_credit import work_evidence
from local_crawler._korean_year_table import year_table_conflict
from local_crawler.decision_rerank import HARD_REJECT_REASONS
from local_crawler.query_intent import (
    QUOTATION_CONFLICTS,
    build_query_plan,
    evaluate_document_alignment,
    section_alignment,
)
from local_crawler.universal_research import _apply_document_decision
from test_decision_rerank import _make_service


def _page(body: str, url: str = "https://dev.example.test/doc", title: str = "안내") -> dict:
    return {
        "url": url,
        "title": title,
        "markdown": body,
        "devdocs": {"content_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest()},
    }


def test_refutation_recovers_correction_while_support_rejects_same_source():
    body = (
        "# 들꽃문고 정정 안내\n\n"
        "앞서 배포한 신간 자료의 분류 표기를 바로잡습니다.\n\n"
        "『안개 편지』는 장편소설이 아니라 수필 아홉 편을 묶은 산문집입니다."
    )
    refute_plan = build_query_plan("들꽃문고의 『안개 편지』가 장편이라는 글을 반박할 만한 설명이 있을까?")
    refute_al = evaluate_document_alignment(_page(body), refute_plan)
    assert refute_al["eligible"] is True
    assert refute_al["level"] == "weak"
    assert refute_al["refutation_sense_negation"] is True
    sec_al = section_alignment(body, [], refute_plan, refute_al)
    assert sec_al["eligible"] is True and sec_al["level"] == "weak"

    neutral_plan = build_query_plan("들꽃문고의 『안개 편지』가 장편인지 확인하고 싶어. 원문을 보여 줘.")
    neutral_al = evaluate_document_alignment(_page(body), neutral_plan)
    assert neutral_al["eligible"] is True and neutral_al["level"] == "weak"
    assert neutral_al["refutation_sense_negation"] is True

    support_plan = build_query_plan("들꽃문고의 『안개 편지』가 장편이라는 근거 문장을 그대로 인용해 줘.")
    support_al = evaluate_document_alignment(_page(body), support_plan)
    assert support_al["eligible"] is False
    assert support_al["reason"] == "topical_denial_conflict"


def test_refutation_rejects_wrong_subject_noncoverage_and_exclusions():
    refute_plan = build_query_plan("들꽃문고의 『안개 편지』가 장편이라는 주장을 반박할 설명을 찾아 줘.")

    other_work = "『노을 편지』는 장편소설이 아니라 수필 아홉 편을 묶은 산문집입니다."
    assert not evaluate_document_alignment(_page(other_work), refute_plan)["eligible"]

    mixed_work = (
        "『안개 편지』는 2024년에 출간되었습니다. "
        "『노을 편지』는 장편소설이 아니라 수필 아홉 편을 묶은 산문집입니다."
    )
    mixed_al = evaluate_document_alignment(_page(mixed_work), refute_plan)
    assert not mixed_al.get("refutation_sense_negation")

    non_cov = "이 글에서는 『안개 편지』의 장편 여부를 다루지 않습니다."
    non_cov_al = evaluate_document_alignment(_page(non_cov), refute_plan)
    assert non_cov_al["eligible"] is False and non_cov_al["reason"] == "topical_denial_conflict"

    non_cov_partial = "이 글에서는 『안개 편지』를 설명하지 않습니다. 장편 출간 계획은 별도 공지에 있습니다."
    ncp_al = evaluate_document_alignment(_page(non_cov_partial), refute_plan)
    assert ncp_al["eligible"] is False and ncp_al["reason"] == "topical_denial_conflict"

    body = "『안개 편지』는 장편소설이 아니라 산문집입니다. 이 산문집은 초판입니다."
    excl_plan = build_query_plan(
        "들꽃문고의 『안개 편지』가 장편이라는 주장을 반박할 설명을 찾아 줘.",
        exclude_terms=["산문집"],
    )
    excl_al = evaluate_document_alignment(_page(body), excl_plan)
    assert excl_al["eligible"] is False and excl_al["reason"] == "excluded_by_intent"


def test_support_sense_negation_blocks_single_denied_predicate():
    query = "하늘공연장 오후 공연이 무료라는 안내문을 원문 그대로 인용해 줘."
    body = "하늘공연장 오후 공연은 무료가 아니라 성인 6천 원입니다."
    al = evaluate_document_alignment(_page(body), build_query_plan(query))
    assert al["eligible"] is False and al["reason"] == "topical_denial_conflict"

    refute_q = "하늘공연장 오후 공연이 무료라는 글이 틀렸는지 바로잡을 안내문이 있을까?"
    refute_al = evaluate_document_alignment(_page(body), build_query_plan(refute_q))
    assert refute_al["eligible"] is True and refute_al["level"] == "weak"

    # Affirmative-only confirmation ("무료라는 걸 확인") is NOT a neutral check.
    affirm_q = "하늘공연장 오후 공연이 무료라는 걸 확인할 수 있는 문장을 인용해 줘."
    affirm_al = evaluate_document_alignment(_page(body), build_query_plan(affirm_q))
    assert affirm_al["eligible"] is False and affirm_al["reason"] == "topical_denial_conflict"


def test_eligibility_conflict_checks_polarity_and_abstains_on_exceptions():
    assert "activity_eligibility_mismatch" in QUOTATION_CONFLICTS
    assert "activity_eligibility_mismatch" in HARD_REJECT_REASONS
    assert "activity_time_mismatch" in QUOTATION_CONFLICTS
    assert "activity_time_mismatch" in HARD_REJECT_REASONS
    assert "table_row_mismatch" in QUOTATION_CONFLICTS
    assert "table_row_mismatch" in HARD_REJECT_REASONS

    pos_q = "솔숲생태원 공지에서 별빛 탐방에 어린이도 참여 가능하다는 근거를 그대로 옮겨 줘."
    hdr = "# 솔숲생태원 안내\n\n"
    assert eligibility_conflict(pos_q, hdr + "별빛 탐방에는 어린이도 참여할 수 없습니다.") == "activity_eligibility_mismatch"
    assert eligibility_conflict(pos_q, hdr + "별빛 탐방에는 어린이도 참여할 수 있습니다.") is None

    neg_q = "솔숲생태원 공지에서 별빛 탐방에 어린이는 참여할 수 없다는 근거를 그대로 인용해 줘."
    assert eligibility_conflict(neg_q, hdr + "별빛 탐방에는 어린이도 참여할 수 있습니다.") == "activity_eligibility_mismatch"
    assert eligibility_conflict(neg_q, hdr + "별빛 탐방에는 어린이는 참여할 수 없습니다.") is None

    # Exceptions, refutations, and mixed statements abstain.
    assert eligibility_conflict(pos_q, hdr + "별빛 탐방에는 어린이도 참여할 수 없습니다. 단, 보호자 동반 시 가능합니다.") is None
    assert eligibility_conflict(pos_q.replace("그대로 옮겨", "반박하는 원문을 보여"), hdr + "별빛 탐방에는 어린이도 참여할 수 없습니다.") is None
    assert eligibility_conflict(pos_q, hdr + "별빛 탐방에는 어린이도 참여할 수 없습니다. 별빛 탐방에는 어린이도 참여할 수 있습니다.") is None


def test_conversational_work_credit_and_year_table_helpers():
    q = "모임 자료에 『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 풀잎책방 소개에서 근거 문장을 그대로 인용해 줘."
    assert work_evidence(q, "『돌담 우체부』의 그림은 정바다가 그렸습니다.").conflict == "record_artist_mismatch"
    assert work_evidence(q, "『돌담 우체부』의 그림은 최하늘이 그렸습니다.").conflict is None
    # Disputed text or second creator mention still abstains.
    assert work_evidence(q, "『돌담 우체부』의 그림은 최하늘과 정바다가 그렸습니다.").conflict is None
    assert work_evidence(q, "『돌담 우체부』의 그림은 정바다가 그렸습니다. 표기 오류가 있었습니다.").conflict is None
    # Prefix guard: do not drop a coordinated creator before the title.
    q_coord = "정바다와 『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 그대로 인용해 줘."
    assert work_evidence(q_coord, "『돌담 우체부』의 그림은 송다솜이 그렸습니다.").conflict is None

    table_q = "솔길수리소의 2024년 바퀴 정비 실적이 74건이라고 나온 줄을 표에서 그대로 가져와 줘."
    wrong_tbl = (
        "| 연도 | 작업 | 실적 |\n"
        "|---|---|---|\n"
        "| 2023년 | 바퀴 정비 | 62건 |\n"
        "| 2024년 | 바퀴 세척 | 74건 |\n"
        "| 2024년 | 브레이크 정비 | 31건 |\n"
    )
    right_tbl = wrong_tbl.replace("바퀴 세척", "바퀴 정비")
    assert year_table_conflict(table_q, wrong_tbl) == "table_row_mismatch"
    assert year_table_conflict(table_q, right_tbl) is None

    view_q = "새벽농원 표에서 2025년 배추 수확량이 180kg인 행을 원문으로 보고 싶어."
    wrong_val = (
        "| 연도 | 작물 | 수확량 |\n"
        "|---|---|---|\n"
        "| 2024년 | 배추 | 150kg |\n"
        "| 2025년 | 배추 | 108kg |\n"
        "| 2025년 | 당근 | 220kg |\n"
    )
    assert year_table_conflict(view_q, wrong_val) == "table_value_mismatch"
    assert year_table_conflict(view_q, wrong_val.replace("108kg", "180kg")) is None


def test_apply_document_decision_stance_guards():
    plan = build_query_plan("토요일 체험 교실이 오후 3시에 열린다는 근거를 인용해 줘.")
    page = _page("토요일 체험 교실은 오후 5시에 열립니다.")

    base = {
        "eligible": True, "level": "weak", "support_level": "weak_unverified",
        "reason": "short_compound_only", "score": 1.0, "positive_body_terms": ["토요일"],
        "denied_only_terms": [], "incidental_exclusion_mentions": 0,
    }

    # support_claim + contradicts -> hard decision block (no leak/promotion)
    blocked = _apply_document_decision(
        dict(base),
        {
            "choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.4, "score_confidence": 0.7,
            "request_direction": "support_claim", "request_direction_confidence": 0.92,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.88,
            "preview_complete": True,
        },
        page, plan,
    )
    assert blocked["eligible"] is False and blocked["reason"] == "decision_claim_contradiction"
    assert blocked["decision_alignment"]["claim_stance"] == "contradicts"

    # support_claim + inconclusive -> stays weak, never promoted
    held = _apply_document_decision(
        dict(base),
        {
            "choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.5, "score_confidence": 0.8,
            "request_direction": "support_claim", "request_direction_confidence": 0.90,
            "claim_stance": "inconclusive", "claim_stance_confidence": 0.75,
        },
        page, plan,
    )
    assert held["eligible"] is True and held["level"] == "weak" and held["reason"] == "short_compound_only"

    # neutral_check_or_info + contradicts -> retained (useful negative info)
    neutral_plan = build_query_plan("토요일 체험 교실이 몇 시에 열리는지 확인해 줘.")
    neutral = _apply_document_decision(
        dict(base),
        {
            "choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.5, "score_confidence": 0.8,
            "request_direction": "neutral_check_or_info", "request_direction_confidence": 0.90,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.88,
        },
        page, neutral_plan,
    )
    assert neutral["eligible"] is True
    assert neutral["decision_alignment"]["claim_stance"] == "contradicts"

    # Plain open topical search must NOT request extra doc_req_dir/doc_stance questions.
    from local_crawler.decision_rerank import _needs_claim_stance
    assert not _needs_claim_stance(build_query_plan("발더스 게이트 3 명예 모드 전설적 행동"))
    assert _needs_claim_stance(build_query_plan("『안개 편지』가 장편이라는 글을 반박할 설명이 있을까?"))
    assert _needs_claim_stance(plan)

    # refute_or_correct + contradicts + refutation_sense_negation + lexical refute_or_check
    # -> NOT blocked by topical_denial and NOT overwritten with decision_semantic_alignment
    refute_plan = build_query_plan("토요일 체험 교실이 오후 3시라는 글을 반박할 안내문이 있을까?")
    ref_base = dict(base, refutation_sense_negation=True, reason="refutation_sense_negation")
    ref_res = _apply_document_decision(
        ref_base,
        {
            "choice": "topical_denial_or_non_coverage", "choice_confidence": 0.90, "score": 1.0, "score_confidence": 0.8,
            "request_direction": "refute_or_correct", "request_direction_confidence": 0.95,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.90,
        },
        page, refute_plan,
    )
    assert ref_res["eligible"] is True and ref_res["level"] == "weak"
    assert ref_res["reason"] == "refutation_sense_negation"

    # Low-confidence or support-query refute_or_correct must NOT bypass topical_denial.
    no_bypass_support = _apply_document_decision(
        dict(ref_base),
        {
            "choice": "topical_denial_or_non_coverage", "choice_confidence": 0.95, "score": 0.1, "score_confidence": 0.8,
            "request_direction": "refute_or_correct", "request_direction_confidence": 0.95,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.90,
        },
        page, plan,
    )
    assert no_bypass_support["eligible"] is False and no_bypass_support["reason"] == "decision_topical_denial"

    no_bypass_lowconf = _apply_document_decision(
        dict(ref_base),
        {
            "choice": "topical_denial_or_non_coverage", "choice_confidence": 0.95, "score": 0.1, "score_confidence": 0.8,
            "request_direction": "refute_or_correct", "request_direction_confidence": 0.40,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.40,
        },
        page, refute_plan,
    )
    assert no_bypass_lowconf["eligible"] is False and no_bypass_lowconf["reason"] == "decision_topical_denial"

    # refute_or_correct + supports/inconclusive must NOT be promoted to decision_semantic_alignment.
    ref_supports = _apply_document_decision(
        dict(base),
        {
            "choice": "same_sense_relevant", "choice_confidence": 0.95, "score": 2.8, "score_confidence": 0.9,
            "request_direction": "refute_or_correct", "request_direction_confidence": 0.95,
            "claim_stance": "supports", "claim_stance_confidence": 0.95,
        },
        page, refute_plan,
    )
    assert ref_supports["level"] == "weak" and ref_supports["reason"] == "short_compound_only"

    # Neutral 여부 check with supports/inconclusive + high same_sense_relevant may promote normally.
    yn_plan = build_query_plan("수시 6회 제한에 카이스트 포함 여부")
    yn_base = dict(base, eligible=False, level="mismatch", support_level="mismatch", reason="partial_term_only")
    yn_res = _apply_document_decision(
        yn_base,
        {
            "choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.4, "score_confidence": 0.8,
            "request_direction": "neutral_check_or_info", "request_direction_confidence": 0.90,
            "claim_stance": "supports", "claim_stance_confidence": 0.80,
        },
        page, yn_plan,
    )
    assert yn_res["eligible"] is True and yn_res["reason"] == "decision_semantic_alignment"

    # Truncated preview (> 2000 chars) skips decision_claim_contradiction hard block.
    long_page = _page("토요일 체험 교실은 오후 5시에 열립니다. " + ("안내 문장입니다. " * 220))
    long_res = _apply_document_decision(
        dict(base),
        {
            "choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.4, "score_confidence": 0.7,
            "request_direction": "support_claim", "request_direction_confidence": 0.92,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.88,
            "preview_complete": False,
        },
        long_page, plan,
    )
    assert long_res["eligible"] is True and long_res["level"] == "weak"

    # incidental_exclusion_mentions > 0 -> never promoted
    excl_base = dict(base, incidental_exclusion_mentions=1)
    excl_res = _apply_document_decision(
        excl_base,
        {
            "choice": "same_sense_relevant", "choice_confidence": 0.95, "score": 2.9, "score_confidence": 0.9,
            "request_direction": "refute_or_correct", "request_direction_confidence": 0.95,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.90,
        },
        page, plan,
    )
    assert excl_res["level"] == "weak" and excl_res["reason"] == "short_compound_only"


@pytest.mark.asyncio
async def test_decisions_api_stance_end_to_end_and_refusal_fallback(tmp_path):
    pages = {
        "https://evt.example.test/p1": {
            "title": "주말 공지",
            "markdown": "# 주말 공지\n\n여름 별자리 모임은 매주 토요일 저녁에 열립니다.",
        }
    }

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        qnames = [q["name"] for q in body["questions"]]
        if qnames[0] == "req_dir" or qnames[0].startswith("doc_"):
            assert qnames.count("req_dir") == 1 and "doc_stance_0" in qnames
            answers = [
                {"type": "choice", "name": "req_dir", "choice": "support_claim", "confidence": 0.92},
                {"type": "choice", "name": "doc_choice_0", "choice": "same_sense_relevant", "confidence": 0.85},
                {"type": "score", "name": "doc_score_0", "score": 2.4, "confidence": 0.8},
                {"type": "choice", "name": "doc_stance_0", "choice": "contradicts", "confidence": 0.88},
            ]
        else:
            answers = [{"type": "predicate", "name": n, "probability": 0.9} for n in qnames]
        return httpx.Response(200, json={"answers": answers})

    svc = _make_service(tmp_path / "contra", pages, decision_transport=handler)
    try:
        res = await svc.research_web(
            "여름 별자리 모임은 매주 금요일에 열린다고 친구한테 알려주려는데 공지에서 그 부분을 따 줘.",
            urls=["https://evt.example.test/p1"],
            save_to_archive=False,
        )
        assert res["pages"][0]["intent_alignment"]["reason"] == "decision_claim_contradiction"
        assert not res["sections"] and not res["unverified_excerpts"]
        assert res["pages"][0]["intent_alignment"]["decision_alignment"]["claim_stance"] == "contradicts"
    finally:
        await svc.aclose()

    def refusal_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        qnames = [q["name"] for q in body["questions"]]
        if qnames[0] == "req_dir" or qnames[0].startswith("doc_"):
            answers = [
                {"type": "refusal", "name": "req_dir"},
                {"type": "choice", "name": "doc_choice_0", "choice": "same_sense_relevant", "confidence": 0.80},
                {"type": "score", "name": "doc_score_0", "score": 2.0, "confidence": 0.7},
                {"type": "choice", "name": "doc_stance_0", "choice": "invalid_value", "confidence": 0.99},
            ]
        else:
            answers = [{"type": "predicate", "name": n, "probability": 0.8} for n in qnames]
        return httpx.Response(200, json={"answers": answers})

    svc_ref = _make_service(tmp_path / "refusal", pages, decision_transport=refusal_handler)
    try:
        res_ref = await svc_ref.research_web(
            "여름 별자리 모임 일정 근거를 인용해 줘",
            urls=["https://evt.example.test/p1"],
            save_to_archive=False,
        )
        assert res_ref["decision_api"]["refusals"] == 1
        da = res_ref["pages"][0]["intent_alignment"]["decision_alignment"]
        assert "request_direction" not in da and "claim_stance" not in da
    finally:
        await svc_ref.aclose()


def test_review_regressions_refutation_gating_and_relaxation_scope():
    from local_crawler.decision_rerank import _needs_claim_stance
    from local_crawler.query_intent import _refutation_or_check_query

    # Source nouns and ordinary words must NOT flip queries into refutation/check mode.
    for q in (
        "은빛샘출판 정정 공지에서 『새벽 우산』이 장편이라는 근거 문장을 그대로 인용해 줘.",
        "파이썬 리스트 정렬 오류 해결",
        "하늘공연장 오후 공연이 무료라는 근거 문장을 오류 없이 그대로 인용해 줘.",
        "지원 여부 관련 500명 근거 인용해 줘.",
    ):
        assert not _refutation_or_check_query(build_query_plan(q)), q

    # Narrow _STANCE_QUERY_RE avoids plain topical queries.
    for q in ("사과라는 과일 설명", "A보다는 B 설명", "인지심리학 기초", "파이썬 리스트 정렬 오류 해결"):
        assert not _needs_claim_stance(build_query_plan(q)), q

    # Normal query with partial non-coverage disclaimer must remain eligible when work appears in prose.
    normal_body = "이 글은 『새벽 우산』의 줄거리는 다루지 않습니다. 대신 『새벽 우산』 작가 인터뷰를 실었습니다."
    normal_al = evaluate_document_alignment(_page(normal_body), build_query_plan("『새벽 우산』 작가 인터뷰"))
    assert normal_al["eligible"] is True
    # Non-refutation single-term partial non-coverage must NOT turn into topical_denial_conflict.
    veg_body = "이 글에서는 『채식주의자』의 결말을 다루지 않습니다. 대신 인물 관계를 정리합니다."
    veg_al = evaluate_document_alignment(_page(veg_body), build_query_plan("『채식주의자』 서평"))
    assert veg_al["reason"] != "topical_denial_conflict"

    # Heading repetition must NOT bypass non_coverage on a refutation query.
    refute_plan = build_query_plan("은빛샘출판의 『새벽 우산』이 장편이라는 주장을 반박할 만한 출판사 설명이 있을까?")
    heading_bypass = "# 『새벽 우산』 안내\n\n이 문서는 『새벽 우산』을 다루지 않습니다. 별도 책자는 장편소설이 아니라 연작입니다."
    hb_al = evaluate_document_alignment(_page(heading_bypass), refute_plan)
    assert hb_al["eligible"] is False and hb_al["reason"] == "topical_denial_conflict"

    # Single-mention exclude_terms on a refutation match must be withheld.
    single_excl_body = "『새벽 우산』은 장편소설이 아니라 중편 두 편을 묶은 연작입니다."
    excl_plan = build_query_plan(
        "은빛샘출판의 『새벽 우산』이 장편이라는 주장을 반박할 만한 출판사 설명이 있을까?",
        exclude_terms=["연작"],
    )
    se_al = evaluate_document_alignment(_page(single_excl_body), excl_plan)
    assert se_al["eligible"] is False and se_al["reason"] == "excluded_by_intent"

    # Per-span relaxation keeps a second sentence about another work denied.
    two_works = (
        "『새벽 우산』은 단행본이 아니라 전자책입니다. "
        "『노을 우산』은 장편소설이 아니라 산문집입니다."
    )
    tw_al = evaluate_document_alignment(_page(two_works), refute_plan)
    assert tw_al["eligible"] is True and tw_al["refutation_sense_negation"] is True
    sec_other = section_alignment("『노을 우산』은 장편소설이 아니라 산문집입니다.", [], refute_plan, tw_al)
    assert sec_other["eligible"] is False

    # Support query citing an already-negated claim or corrected alternative must stay allowed.
    neg_sup_q = build_query_plan("고운결문고의 『종이 항구』에서 서지안이 저자가 아니라 편집자라는 근거를 그대로 인용해 줘.")
    neg_sup_body = "서지안은 『종이 항구』의 저자가 아니라 편집을 맡은 기획자입니다."
    assert evaluate_document_alignment(_page(neg_sup_body), neg_sup_q)["eligible"] is True

    # Bracketed work-title topic stripping in query_polarity must keep non-coverage and other-work safety intact.
    from local_crawler.query_polarity import denied_spans
    pol_text = "서지안은 『종이 항구』의 저자가 아니라 편집자입니다."
    assert [(pol_text[a:b], k) for a, b, k in denied_spans(pol_text)] == [("저자", "sense_negation")]
    title_only = "『새벽 종소리』가 아니라 『저녁 종소리』입니다."
    assert [(title_only[a:b], k) for a, b, k in denied_spans(title_only)] == [("『새벽 종소리』", "sense_negation")]

    # Particle-stripped core term (500명이라는 -> 500명) must block support quote against 500명이 아니라 200명.
    q500 = build_query_plan("푸른강도서관 지원 여부 관련 정원이 500명이라는 근거를 인용해 줘.")
    b200 = "올해 지원 여부와 별도로 선정 정원은 500명이 아니라 200명입니다."
    al500 = evaluate_document_alignment(_page(b200), q500)
    assert al500["eligible"] is False and al500["reason"] == "topical_denial_conflict"

    # Open interrogative query with quote request must NOT be hard-blocked by decision_claim_contradiction.
    open_q = build_query_plan("하늬천문대 월요일 별자리 상영은 몇 시에 시작하나요? 근거 안내문을 인용해 주세요.")
    open_res = _apply_document_decision(
        {
            "eligible": True, "level": "medium", "support_level": "moderate",
            "reason": "positive_lexical_support", "score": 2.0,
            "positive_body_terms": ["월요일"], "denied_only_terms": [], "incidental_exclusion_mentions": 0,
        },
        {
            "choice": "same_sense_relevant", "choice_confidence": 0.9, "score": 2.0, "score_confidence": 0.8,
            "request_direction": "support_claim", "request_direction_confidence": 0.95,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.95,
        },
        _page("금요일 별자리 상영은 오후 7시에 시작합니다. 월요일은 휴관입니다."),
        open_q,
    )
    assert open_res["eligible"] is True

    alt_q = build_query_plan("『봄날』이 중편이라는 근거를 인용해 줘.")
    alt_body = "『봄날』은 장편이 아니라 중편입니다."
    assert evaluate_document_alignment(_page(alt_body), alt_q)["eligible"] is True

    # Support query must not be rejected by a correction about a different qualifier (주간 vs 야간).
    day_q = build_query_plan("솔향미술관 주간 전시는 무료라는 근거를 원문 그대로 인용해 줘.")
    day_body = "솔향미술관 주간 전시는 오전 10시에 엽니다. 야간 전시는 무료가 아니라 4천 원입니다."
    assert evaluate_document_alignment(_page(day_body), day_q)["eligible"] is True

    # Curly-quoted subject title must prevent substituting a different work's correction.
    curly_q = build_query_plan("은빛샘출판의 ‘새벽 우산’이 장편이라는 주장을 반박할 만한 출판사 설명이 있을까?")
    curly_other = "# 은빛샘출판 정정 공지\n\n‘저녁 우산’은 장편소설이 아니라 중편 두 편을 묶은 연작입니다."
    assert not evaluate_document_alignment(_page(curly_other), curly_q).get("refutation_sense_negation")


def test_review_regressions_eligibility_credit_and_table():
    from local_crawler._korean_year_table import _OTHER_REQUEST

    pos_q = "솔숲생태원 공지에서 별빛 탐방에 어린이도 참여 가능하다는 근거를 그대로 옮겨 줘."
    hdr = "# 솔숲생태원 안내\n\n"
    # Particle 가 must be caught.
    assert eligibility_conflict(pos_q, hdr + "별빛 탐방에는 어린이도 참여가 불가능합니다.") == "activity_eligibility_mismatch"
    # Double negation, contrast, modifiers, quotes, past tense, parenthetical condition, markup, sub-event must abstain.
    for safe_body in (
        "별빛 탐방에는 어린이도 참여 불가능하지 않습니다.",
        "별빛 탐방에는 어린이도 참여할 수 없지 않습니다.",
        "별빛 탐방에는 어린이도 참여할 수 있는 좌석이 없습니다.",
        "별빛 탐방에는 어린이도 참여할 수 없는 경우는 드뭅니다.",
        "별빛 탐방에는 어린이도 참여할 수 있지만 야간 일정에는 참여할 수 없습니다.",
        "별빛 탐방에는 어린이도 참여할 수 없습니다. 이는 사실이 아닙니다.",
        "흔히 ‘별빛 탐방에는 어린이도 참여할 수 없습니다’라는 오해가 많습니다.",
        "작년 별빛 탐방에는 어린이도 참여할 수 없었습니다.",
        "별빛 탐방에는 어린이도 참여할 수 없습니다. (사전 승인 시 참여 가능)",
        "> 별빛 탐방에는 어린이도 참여할 수 없습니다.",
        "```\n별빛 탐방에는 어린이도 참여할 수 없습니다.\n```",
        "심야 별빛 탐방에는 어린이도 참여할 수 없습니다.",
        "# 다름생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다.",
    ):
        assert eligibility_conflict(pos_q, safe_body) is None, safe_body

    # Event name containing 안내 must not be stripped mid-name.
    guide_q = "도서관 공지에서 도서관 안내 프로그램에 어린이도 참여 가능하다는 근거를 그대로 옮겨 줘."
    assert eligibility_conflict(guide_q, "미술관 안내 프로그램에는 어린이도 참여할 수 없습니다.") is None

    # _CLAIM_FRAMING guards: multi-work prefix, multi-sentence, question tail, ellipsis body.
    assert work_evidence(
        "『책A』, 『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 그대로 인용해 줘.",
        "『돌담 우체부』의 그림은 정바다가 그렸습니다.",
    ).conflict is None
    assert work_evidence(
        "『돌담 우체부』의 그림은 정바다가 그렸다. 『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 그대로 인용해 줘.",
        "『돌담 우체부』의 그림은 정바다가 그렸습니다.",
    ).conflict is None
    assert work_evidence(
        "『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 이 문장을 인용하면 돼?",
        "『돌담 우체부』의 그림은 정바다가 그렸습니다.",
    ).conflict is None
    assert work_evidence(
        "모임 자료에 『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 그대로 인용해 줘.",
        "『돌담 우체부』의 그림은 정바다가 그렸...",
    ).conflict is None

    # _OTHER_REQUEST must still detect nouns ending in 나 followed by 와.
    for conj_q in ("2024년 바나나와 감자 수확량은 몇 kg이야?", "2024년 코로나와 독감 건수는?", "2024년 안나와 민수 실적은?"):
        assert _OTHER_REQUEST.search(conj_q), conj_q

    # Near-synonym sheet counters 장 and 매 abstain instead of table_unit_mismatch.
    syn_tbl = "| 연도 | 품목 | 수량 |\n|---|---|---|\n| 2024년 | 안내문 | 50매 |\n| 2025년 | 안내문 | 60매 |\n"
    syn_q = "2024년 안내문 수량이 50장이라는 표 행을 그대로 인용해 줘."
    assert year_table_conflict(syn_q, syn_tbl) is None

    # Deadline clock mismatch checks (equivalences, other events, date mismatch, publisher mismatch, extensions abstain).
    from local_crawler._korean_activity import deadline_time_conflict
    dl_q = "솔향공예원 도자기 수업 신청 마감이 오후 3시라고 적힌 문구 좀 복사해 줘."
    assert deadline_time_conflict(dl_q, "# 솔향공예원 안내\n\n도자기 수업 신청은 9월 12일 오후 5시에 마감합니다.") == "activity_time_mismatch"
    assert deadline_time_conflict(dl_q, "# 솔향공예원 안내\n\n도자기 수업 신청은 9월 12일 15:00에 마감합니다.") is None
    assert deadline_time_conflict(dl_q, "# 솔향공예원 안내\n\n목공 수업 신청은 9월 12일 오후 5시에 마감합니다.") is None
    assert deadline_time_conflict(dl_q, "# 다른공예원 안내\n\n도자기 수업 신청은 9월 12일 오후 5시에 마감합니다.") is None
    assert deadline_time_conflict(dl_q, "# 솔향공예원 안내\n\n도자기 수업 신청은 연장되어 오후 5시에 마감합니다.") is None
    dl_date_q = "솔향공예원 도자기 수업 신청 마감이 9월 11일 오후 3시라고 적힌 문구 좀 복사해 줘."
    assert deadline_time_conflict(dl_date_q, "# 솔향공예원 안내\n\n도자기 수업 신청은 9월 12일 오후 5시에 마감합니다.") is None

    # Long eligibility page with unrelated footer words (작년/확인/변경) still detects clear contradiction.
    long_elig = (
        "# 솔숲생태원 공지\n\n"
        "별빛 탐방에는 어린이도 참여가 불가능합니다.\n\n"
        + ("주차 안내는 누리집에서 확인할 수 있으며 작년 실적과 변경 일정은 연보에 있습니다. " * 20)
    )
    assert eligibility_conflict(pos_q, long_elig) == "activity_eligibility_mismatch"

    # Mixed units across unrelated rows still detect missing year for a single-unit target item.
    mixed_tbl = (
        "| 연도 | 분류 | 대출량 |\n|---|---|---|\n"
        "| 2022년 | 지도 | 380매 |\n| 2024년 | 지도 | 412매 |\n| 2023년 | 도감 | 510권 |\n"
    )
    mixed_q = "해밀자료실에서 2023년에 지도를 412매 대출했다는 근거로 표 한 행을 인용해 줘."
    assert year_table_conflict(mixed_q, mixed_tbl) == "table_row_mismatch"


def test_round2_review_regressions():
    import time
    from local_crawler._korean_activity import deadline_time_conflict
    from local_crawler.decision_rerank import _needs_claim_stance
    from local_crawler.query_intent import _refutation_or_check_query, intent_diagnostics
    from local_crawler.query_polarity import denied_spans

    # 1. 장/매 synonym unit still detects numeric value mismatch.
    syn_tbl = "| 연도 | 품목 | 수량 |\n|---|---|---|\n| 2024년 | 포스터 | 999매 |\n| 2025년 | 포스터 | 60매 |\n"
    assert year_table_conflict("2024년 포스터 수량이 50장이라는 표 행을 그대로 인용해 줘.", syn_tbl) == "table_value_mismatch"

    # 2. Mixed-unit table abstains when a same-year row overlaps the requested label.
    overlap_tbl = (
        "| 연도 | 분류 | 대출량 |\n|---|---|---|\n"
        "| 2022년 | 지도 | 380매 |\n| 2024년 | 지도 | 412매 |\n| 2023년 | 지도 묶음 | 12권 |\n"
    )
    assert year_table_conflict("해밀자료실에서 2023년에 지도를 412매 대출했다는 근거로 표 한 행을 인용해 줘.", overlap_tbl) is None

    # 3. Real g26-style refutation alignment has empty resolved denied_only_terms so refuting_match works.
    g26_q = build_query_plan("검은달문고의 『풀잎 시계』가 장편이라는 글을 반박할 만한 출판사 설명이 있을까?")
    g26_body = "# 검은달문고 정정 안내\n\n『풀잎 시계』는 장편소설이 아니라 중편 두 편을 묶은 연작입니다."
    g26_al = evaluate_document_alignment(_page(g26_body), g26_q)
    assert g26_al["eligible"] is True and g26_al["refutation_sense_negation"] is True
    assert g26_al["denied_only_terms"] == []
    g26_dec = _apply_document_decision(
        dict(g26_al),
        {
            "choice": "topical_denial_or_non_coverage", "choice_confidence": 0.90, "score": 0.5, "score_confidence": 0.8,
            "request_direction": "refute_or_correct", "request_direction_confidence": 0.95,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.80,
        },
        _page(g26_body), g26_q,
    )
    assert g26_dec["eligible"] is True and g26_dec["level"] == "weak"

    # 4. refutation_missing_title does not reject unbracketed title or generic notice title.
    unbr_q = build_query_plan("『풀잎 시계』가 장편인지 확인해 줘.")
    unbr_body = "풀잎 시계는 작가의 첫 장편입니다. 「바람의 집」은 장편이 아니라 단편입니다."
    assert evaluate_document_alignment(_page(unbr_body), unbr_q)["eligible"] is True

    gen_q = build_query_plan("출판사 공지 「신간 안내」에 『새벽 우산』이 장편인지 확인해 줘.")
    gen_body = "『새벽 우산』은 장편소설이 아니라 중편입니다."
    assert evaluate_document_alignment(_page(gen_body), gen_q)["eligible"] is True

    # 5. Sub-aspect disclaimer with pronoun correction ("이 작품은") does not trip _non_coverage_hits_marked_title.
    from local_crawler.query_intent import PreparedText, _non_coverage_hits_marked_title
    sub_q = build_query_plan("『새벽 우산』이 장편이라는 주장을 반박할 설명이 있을까?")
    sub_body = "이 글은 『새벽 우산』의 줄거리를 다루지 않습니다. 이 작품은 장편이 아니라 연작 단편집입니다."
    assert not _non_coverage_hits_marked_title(PreparedText(sub_body), sub_q)

    # 6. _KO_WORK_TOPIC validates matching brackets and repeated-noun contrast.
    bad_pair = "『foo〉 장편이 아니라 중편입니다."
    assert "『foo〉" in bad_pair[denied_spans(bad_pair)[0][0]:denied_spans(bad_pair)[0][1]]
    rep_noun = "『겨울 나루』의 서문이 아니라 『여름 나루』의 서문입니다."
    assert "『겨울 나루』" in rep_noun[denied_spans(rep_noun)[0][0]:denied_spans(rep_noun)[0][1]]
    title_contra_q = build_query_plan("『겨울 나루』가 원작이라는 근거를 그대로 인용해 줘.")
    title_contra_body = "이 작품은 『겨울 나루』가 아니라 『여름 나루』입니다."
    tc_al = evaluate_document_alignment(_page(title_contra_body), title_contra_q)
    assert tc_al["eligible"] is False and tc_al["reason"] == "topical_denial_conflict"

    # 7. _support_sense_negation_conflict must not corrupt nouns ending in 이/가.
    for q, b in (
        ("『봄날』 소피아 소설가 인용해 줘", "『봄날』은 장편 소설이 아니라 연작입니다. 소피아는 저자입니다."),
        ("『봄날』 고양이 인용해 줘", "『봄날』의 배경은 고양시가 아니라 파주시입니다. 작가는 김철수입니다."),
        ("『봄날』 어린이 인용해 줘", "『봄날』은 어린 시절이 아니라 노년을 다룹니다."),
        ("『봄날』 소피아 번역가 인용해 줘", "『봄날』은 번역본이 아니라 창작입니다."),
    ):
        assert evaluate_document_alignment(_page(b), build_query_plan(q))["reason"] != "topical_denial_conflict", q

    # 8. eligibility_conflict follow-up paragraphs, ~~~ fence, > blockquote, org mismatch, linear paren scan.
    pos_q = "솔숲생태원 공지에서 별빛 탐방에 어린이도 참여 가능하다는 근거를 그대로 옮겨 줘."
    neg_q = "솔숲생태원 공지에서 별빛 탐방에 어린이는 참여할 수 없다는 근거를 그대로 인용해 줘."
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다.\n\n단, 보호자 동반 시 가능합니다.") is None
    assert eligibility_conflict(neg_q, "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 있습니다.\n\n9월부터는 어린이는 참여할 수 없습니다.") is None
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n~~~\n별빛 탐방에는 어린이도 참여할 수 없습니다.\n~~~") is None
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n> 옛 안내입니다. 별빛 탐방에는 어린이도 참여할 수 없습니다.") is None
    assert eligibility_conflict(pos_q, "# 다른생태원 안내\n\n솔숲생태원과 공동 운영합니다.\n\n별빛 탐방에는 어린이도 참여할 수 없습니다.") is None
    t0 = time.monotonic()
    eligibility_conflict(pos_q, "# 솔숲생태원\n\n" + ("(가능 " * 1500))
    assert time.monotonic() - t0 < 0.25

    # 9. deadline_time_conflict superset event, non-org lead_pub, missing date, adjacent paragraph, linear paren scan.
    dl_q = "솔향공예원 도자기 수업 신청 마감이 오후 3시라고 적힌 문구 좀 복사해 줘."
    assert deadline_time_conflict(dl_q, "# 솔향공예원\n\n주말 도자기 수업 신청은 오후 3시에 마감합니다.\n\n도자기 수업 신청은 오후 5시에 마감합니다.") is None
    assert deadline_time_conflict(
        "1차 도자기 수업 신청 마감이 오후 3시라고 적힌 문구 좀 복사해 줘.",
        "1차 모집은 완료됐습니다. 도자기 수업 신청은 오후 5시에 마감합니다.",
    ) is None
    assert deadline_time_conflict(
        "솔향공예원 도자기 수업 신청 마감이 9월 11일 오후 3시라고 적힌 문구 좀 복사해 줘.",
        "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다.",
    ) is None
    assert deadline_time_conflict(dl_q, "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다.\n\n신청 기한을 오후 6시로 늘렸습니다.") is None
    t1 = time.monotonic()
    deadline_time_conflict(dl_q, "# 솔향공예원\n\n" + ("(마감 " * 1500))
    assert time.monotonic() - t1 < 0.25

    # 10. _OPEN_INTERROGATIVE_RE must NOT treat 언제나/얼마나/누구든지/무엇보다도/몇 시가 아니라 as open questions.
    for non_open in (
        "체험 교실은 언제나 무료라는 근거를 인용해 줘.",
        "누구든지 참여 가능하다는 근거를 인용해 줘.",
        "얼마나 걸린다는 근거를 인용해 줘.",
        "무엇보다 중요하다는 근거를 인용해 줘.",
        "몇 시가 아니라 오후 3시라는 근거를 인용해 줘.",
    ):
        res = _apply_document_decision(
            {
                "eligible": True, "level": "weak", "support_level": "weak_unverified",
                "reason": "short_compound_only", "score": 1.0, "positive_body_terms": ["근거"],
                "denied_only_terms": [], "incidental_exclusion_mentions": 0,
            },
            {
                "choice": "same_sense_relevant", "choice_confidence": 0.9, "score": 2.4, "score_confidence": 0.8,
                "request_direction": "support_claim", "request_direction_confidence": 0.95,
                "claim_stance": "contradicts", "claim_stance_confidence": 0.90,
                "preview_complete": True,
            },
            _page("다른 내용입니다."), build_query_plan(non_open),
        )
        assert res["reason"] == "decision_claim_contradiction", non_open

    # 11. Refused req_dir (None) on a support query must NOT promote contradicts to decision_semantic_alignment.
    sup_plan = build_query_plan("토요일 체험 교실이 오후 3시에 열린다는 근거를 인용해 줘.")
    refused_res = _apply_document_decision(
        {
            "eligible": True, "level": "weak", "support_level": "weak_unverified",
            "reason": "short_compound_only", "score": 1.0, "positive_body_terms": ["토요일"],
            "denied_only_terms": [], "incidental_exclusion_mentions": 0,
        },
        {
            "choice": "same_sense_relevant", "choice_confidence": 0.9, "score": 2.5, "score_confidence": 0.8,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.90,
        },
        _page("토요일 체험 교실은 오후 5시에 열립니다."), sup_plan,
    )
    assert refused_res["level"] == "weak" and refused_res["reason"] == "short_compound_only"

    # 12. _REFUTATION_QUERY_RE spacing + negated context, and _STANCE_QUERY_RE typo cleanup.
    assert _refutation_or_check_query(build_query_plan("『안개 편지』가 장편이라는 주장을 정정 요청하려고 해."))
    assert not _refutation_or_check_query(build_query_plan("『새벽 우산』은 정정할 부분이 없어. 장편이라는 근거를 인용해 줘."))
    assert not _refutation_or_check_query(build_query_plan("『새벽 우산』이 장편이라는 문장을 인용해 줘. (정정해 달라는 게 아님)"))
    assert _needs_claim_stance(build_query_plan("『새벽 우산』이 장편인지 사실인지 확인해 줘."))

    # 13. _korean_work_credit 만약 tail guard and Kim Seo-i non-truncation.
    assert work_evidence(
        "『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 만약 맞으면 인용해 줘.",
        "『돌담 우체부』의 그림은 정바다가 그렸습니다.",
    ).conflict is None
    assert work_evidence(
        "『돌담 우체부』의 글은 김서가 썼다고 인용해 줘.",
        "『돌담 우체부』의 글은 김서이, 그림은 윤서해가 그렸습니다.",
    ).role_term is None

    # 14. caller_handoff surfaces decision_claim_contradiction.
    diag = intent_diagnostics(
        sup_plan, [], [{"eligible": False, "reason": "decision_claim_contradiction"}],
    )
    assert "decision_claim_contradiction" in diag["caller_handoff"]["reasons"]

    # 15. Protected table section on a refutation_sense_negation-capped document stays weak,
    #     and pre-relaxed view skips redundant _allowed_sense_negation_spans work.
    tbl_doc = {
        "eligible": True, "level": "weak", "reason": "refutation_sense_negation",
        "refutation_sense_negation": True, "score": 1.0,
    }
    prot_sec = section_alignment("『풀잎 시계』 장편", [], g26_q, tbl_doc, protected=True)
    assert prot_sec["level"] == "weak"
    g26_prepared = PreparedText(g26_body)
    relaxed = g26_prepared.relax_sense_negation_spans(g26_prepared.sense_negation_ranges[:1])
    assert relaxed._sense_relaxed is True

    # 16. update_action surfaces decision_section_filter in action_hint.
    from local_crawler._research_handoff import update_action
    fake_res = {
        "sections": [], "unverified_excerpts": [], "pages": [], "candidates": [], "warnings": [],
        "intent_diagnostics": {
            "caller_handoff": {
                "reasons": ["decision_section_filter"],
                "suggested_next_tools": [],
                "evidence_counts": {
                    "weak_sections": 0, "unverified_excerpts": 0, "structured_record": 0,
                    "metadata_observation": 0, "limited_text": 0, "candidate_metadata": 1,
                },
            }
        },
    }
    update_action(fake_res)
    assert "withheld by relevance verification" in fake_res["intent_diagnostics"]["caller_handoff"]["action_hint"]


@pytest.mark.asyncio
async def test_r3_review_regressions_and_e2e_handoff(tmp_path):
    """Regression suite for all R3 independent review findings."""
    import json
    import httpx
    from local_crawler.config import Settings
    from local_crawler.decision_rerank import DecisionReranker
    from local_crawler.network import FetchResult
    from local_crawler.query_intent import PreparedText, _non_coverage_hits_marked_title, _refutation_or_check_query, section_alignment
    from local_crawler.service import CrawlerService
    from local_crawler._korean_activity import deadline_time_conflict
    from local_crawler._korean_claim import eligibility_conflict, strip_fenced_and_blockquotes
    from local_crawler._korean_work_credit import work_evidence
    from local_crawler._research_handoff import update_action

    # 1. Unsorted heading mask in _non_coverage_hits_marked_title (single denied term so
    #    _authored_denial_conflict does not mask the test).
    nc_q = build_query_plan("『새벽 우산』이 장편이라는 주장을 반박할 설명이 있을까?")
    nc_body = "# 『새벽 우산』 독서 모임\n\n이 글은 『새벽 우산』을 다루지 않습니다. 장편소설 읽기 모임 일정만 안내합니다."
    assert _non_coverage_hits_marked_title(PreparedText(nc_body), nc_q) is True
    assert evaluate_document_alignment(_page(nc_body), nc_q)["eligible"] is False

    # 2. Delayed refutation_sense_negation must enforce exclude_terms and body_view.complete.
    ex_q = build_query_plan("『새벽 우산』 장편 여부 확인해 줘", exclude_terms=["장편소설"])
    ex_body = "『새벽 우산』은 장편소설이 아니라 연작입니다. 『새벽 우산』 출간 확인 안내입니다."
    ex_al = evaluate_document_alignment(_page(ex_body), ex_q)
    assert ex_al["eligible"] is False and ex_al["reason"] == "excluded_by_intent"

    # 3. Generic notice title ignored in _support_sense_negation_conflict and _allowed_sense_negation_spans.
    gn_q = build_query_plan("은빛샘출판 공지 「신간 안내」에서 『새벽 우산』이 장편이라는 근거를 인용해 줘.")
    gn_body = "# 신간 안내\n\n『새벽 우산』은 장편이 아니라 중편입니다."
    gn_al = evaluate_document_alignment(_page(gn_body), gn_q)
    assert gn_al["eligible"] is False and gn_al["reason"] == "topical_denial_conflict"

    # 4. Protected table section weak-capped whenever document refutation_sense_negation=True,
    #    even when document reason differs from refutation_sense_negation.
    ref_doc = {
        "eligible": True, "level": "weak", "reason": "partial_meaning_support",
        "refutation_sense_negation": True, "score": 1.0,
    }
    prot = section_alignment("『새벽 우산』 장편", [], nc_q, ref_doc, protected=True)
    assert prot["level"] == "weak"

    # 5. _REFUTATION_SOURCE_RE handles 정정 요청 게시글에서 / 정정 요청 접수 안내에서,
    #    and _NEUTRAL_CHECK_RE ignores standalone noun 인지 확인.
    assert not _refutation_or_check_query(build_query_plan("정정 요청 게시글에서 도서 장편이라는 근거 문장을 그대로 인용해 줘."))
    assert not _refutation_or_check_query(build_query_plan("정정 요청 접수 안내에서 도서 장편이라는 근거 문장을 인용해 줘."))
    assert not _refutation_or_check_query(build_query_plan("감염 인지 확인 방법"))
    assert _refutation_or_check_query(build_query_plan("『새벽 우산』이 장편인지 확인해 줘."))

    # 6. _CLAIM_FRAMING checks 만약/예시 in prefix too.
    assert work_evidence(
        "만약 『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 그대로 인용해 줘.",
        "『돌담 우체부』의 그림은 정바다가 그렸습니다.",
    ).conflict is None
    assert work_evidence(
        "예시로 『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 그대로 인용해 줘.",
        "『돌담 우체부』의 그림은 정바다가 그렸습니다.",
    ).conflict is None

    # 7. _KO_WORK_TOPIC repeated-noun guard covers 은/는/에서/에서는 as well as 의.
    q_wn = build_query_plan("『겨울 나루』가 장편이라는 근거를 인용해 줘.")
    b_wn = "『겨울 나루』는 장편이 아니라 『여름 나루』가 장편입니다."
    assert evaluate_document_alignment(_page(b_wn), q_wn)["eligible"] is False
    q_es = build_query_plan("『겨울 나루』의 그린 그림이라는 근거를 인용해 줘.")
    b_es = "『겨울 나루』에서 그린 그림이 아니라 『여름 나루』에서 그린 그림입니다."
    assert evaluate_document_alignment(_page(b_es), q_es)["eligible"] is False

    # 8. deadline_time_conflict abstains when another event block carries wanted_minutes,
    #    on inline other-org tokens, and on follow-up paraphrases.
    dl_q = "주말반 마감 오후 5시라는 문장을 그대로 인용해 줘."
    assert deadline_time_conflict(dl_q, "주말반은 오후 3시에 마감합니다.\n\n일요일은 17:00 마감.") is None
    dl_org_q = "솔향공예원 도자기 수업 신청 마감이 오후 3시라고 적힌 문구 좀 복사해 줘."
    assert deadline_time_conflict(dl_org_q, "# 솔향공예원\n\n다름공예원 공지: 도자기 수업 신청은 오후 5시에 마감합니다.") is None
    assert deadline_time_conflict(dl_org_q, "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다.\n\n마감을 앞당겼습니다.") is None
    assert "still" in strip_fenced_and_blockquotes("````\n```\ninside\n````\nstill")
    assert "inside" not in strip_fenced_and_blockquotes("````\n```\ninside\n````\nstill")

    # 9. eligibility_conflict catches non-adjacent exceptions, inline other-org, paraphrases,
    #    while still rejecting 보호자 동의서 without 동반/함께.
    pos_q = "솔숲생태원 공지에서 별빛 탐방에 어린이도 참여 가능하다는 근거를 그대로 옮겨 줘."
    assert eligibility_conflict(
        pos_q,
        "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다.\n\n준비물: 앞치마\n\n예외: 보호자와 함께라면 가능합니다.",
    ) is None
    assert eligibility_conflict(
        pos_q,
        "# 솔숲생태원\n\n다름생태원 공지: 별빛 탐방에는 어린이도 참여할 수 없습니다.",
    ) is None
    assert eligibility_conflict(
        pos_q,
        "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다.\n\n보호자를 동반하면 가능합니다.",
    ) is None
    assert eligibility_conflict(
        pos_q,
        "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다.\n\n준비물: 보호자 동의서",
    ) == "activity_eligibility_mismatch"

    # 10. _OPEN_INTERROGATIVE_RE tightened and promotion guard NOT bypassed by it,
    #     plus refute_or_correct with missing stance does not promote.
    any_q = build_query_plan("어떤 경우에도 환불이 안 된다는 근거를 인용해 줘.")
    any_res = _apply_document_decision(
        {
            "eligible": True, "level": "weak", "support_level": "weak_unverified",
            "reason": "partial_term_only", "score": 0.5, "positive_body_terms": ["환불"],
            "denied_only_terms": [], "incidental_exclusion_mentions": 0,
        },
        {
            "choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.4, "score_confidence": 0.8,
            "request_direction": "support_claim", "request_direction_confidence": 0.90,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.85,
            "preview_complete": True,
        },
        _page("조건부 환불이 가능합니다."), any_q,
    )
    assert any_res["eligible"] is False and any_res["reason"] == "decision_claim_contradiction"

    # Even if preview_complete=False skips decision_claim_contradiction, promotion stays blocked.
    no_promo = _apply_document_decision(
        {
            "eligible": False, "level": "mismatch", "support_level": "mismatch",
            "reason": "partial_term_only", "score": 0.5, "positive_body_terms": ["환불"],
            "denied_only_terms": [], "incidental_exclusion_mentions": 0,
        },
        {
            "choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.4, "score_confidence": 0.8,
            "request_direction": "support_claim", "request_direction_confidence": 0.90,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.85,
            "preview_complete": False,
        },
        _page("조건부 환불이 가능합니다."), any_q,
    )
    assert no_promo["eligible"] is False and no_promo["reason"] == "partial_term_only"

    ref_none = _apply_document_decision(
        {
            "eligible": True, "level": "weak", "support_level": "weak_unverified",
            "reason": "short_compound_only", "score": 0.5, "positive_body_terms": ["장편"],
            "denied_only_terms": [], "incidental_exclusion_mentions": 0,
        },
        {
            "choice": "same_sense_relevant", "choice_confidence": 0.95, "score": 2.8, "score_confidence": 0.9,
            "request_direction": "refute_or_correct", "request_direction_confidence": 0.95,
            "preview_complete": True,
        },
        _page("설명"), nc_q,
    )
    assert ref_none["level"] == "weak" and ref_none["reason"] == "short_compound_only"

    # 11. evaluate_documents computes preview_complete after title/headings budget AND counts
    #     doc_stance refusal even when doc_choice is also refused.
    def _mock_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        names = [q["name"] for q in body["questions"]]
        answers = []
        for name in names:
            if name == "req_dir":
                answers.append({"type": "choice", "name": name, "choice": "support_claim", "confidence": 0.95})
            elif name == "doc_choice_0":
                answers.append({"type": "choice", "name": name, "choice": "same_sense_relevant", "confidence": 0.9})
            elif name == "doc_score_0":
                answers.append({"type": "score", "name": name, "score": 2.5, "confidence": 0.9})
            elif name == "doc_stance_0":
                answers.append({"type": "choice", "name": name, "choice": "contradicts", "confidence": 0.9})
            else:
                answers.append({"type": "refusal", "name": name})
        return httpx.Response(200, json={"answers": answers, "usage": {"input_tokens": 100}})

    cfg = Settings(db_path=tmp_path / "a.db", document_root=tmp_path / "inbox",
                   decisions_api="on", openai_api_key="sk-test-dummy")
    reranker = DecisionReranker(cfg, transport=httpx.MockTransport(_mock_handler))
    trace = reranker.new_trace()
    try:
        # 1800-char body fits <=2000 alone, but 250-char title + 350-char heading force truncation!
        p0 = {
            "url": "https://t0.example.test/1",
            "title": "제목" * 125,
            "markdown": ("# " + ("소제목" * 120) + "\n\n") + ("본문" * 700),
            "content_kind": "body",
        }
        p1 = {
            "url": "https://t1.example.test/2",
            "title": "짧은 제목",
            "markdown": "토요일 체험 교실은 오후 5시에 열립니다.",
            "content_kind": "body",
        }
        ev = await reranker.evaluate_documents(
            [p0, p1],
            {p0["url"]: {"reason": "positive_lexical_support"}, p1["url"]: {"reason": "positive_lexical_support"}},
            build_query_plan("토요일 체험 교실이 오후 3시에 열린다는 근거를 인용해 줘."),
            trace=trace,
        )
        assert ev[p0["url"]]["preview_complete"] is False
        assert p1["url"] not in ev
        assert trace.refusals == 3  # doc_choice_1 + doc_score_1 + doc_stance_1
    finally:
        await reranker.aclose()

    # 12. End-to-end research_web discloses decision_section_filter in caller_handoff.
    class _SingleFetcher:
        async def fetch(self, url: str, **_kwargs):
            html = "<html><head><title>도자기 공방</title></head><body><p>도자기 수업은 상설입니다. 목공 수업 신청은 오후 5시 마감입니다.</p></body></html>"
            return FetchResult(url, html.encode("utf-8"), "text/html; charset=utf-8", 200)

        async def aclose(self):
            pass

    def _sec_filter_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        answers = []
        for q in body["questions"]:
            name = q["name"]
            if name == "req_dir":
                answers.append({"type": "choice", "name": name, "choice": "support_claim", "confidence": 0.9})
            elif name.startswith("doc_choice_"):
                answers.append({"type": "choice", "name": name, "choice": "same_sense_relevant", "confidence": 0.6})
            elif name.startswith("doc_score_"):
                answers.append({"type": "score", "name": name, "score": 1.3, "confidence": 0.7})
            elif name.startswith("doc_stance_"):
                answers.append({"type": "choice", "name": name, "choice": "inconclusive", "confidence": 0.6})
            elif name.startswith("sec_"):
                answers.append({"type": "predicate", "name": name, "probability": 0.0})
        return httpx.Response(200, json={"answers": answers, "usage": {"input_tokens": 50}})

    e2e_cfg = Settings(
        db_path=tmp_path / "e2e.db", document_root=tmp_path / "e2e_inbox",
        decisions_api="on", openai_api_key="sk-test-dummy",
        openai_web_search="off", ddgs_search="off", profile="lite",
        keep_originals="off", browser=False, searxng_url="",
    )
    svc = CrawlerService(
        e2e_cfg,
        fetcher=_SingleFetcher(),
        allow_local_files=False,
        decision_transport=httpx.MockTransport(_sec_filter_handler),
    )
    try:
        res = await svc.research_web(
            "도자기 수업 신청 마감이 오후 3시라고 적힌 문구 좀 복사해 줘.",
            urls=["https://pottery.example.test/notice"],
            save_to_archive=False,
            ttl_hours=0,
        )
        handoff = res["intent_diagnostics"]["caller_handoff"]
        assert "decision_section_filter" in handoff["reasons"]
        assert "withheld by relevance verification" in handoff["action_hint"]
    finally:
        await svc.aclose()

    # 13. update_action exposes decision_unassessed notice.
    unassessed_res = {
        "sections": [], "unverified_excerpts": [], "pages": [], "candidates": [], "warnings": [],
        "intent_diagnostics": {
            "caller_handoff": {
                "reasons": ["decision_unassessed"],
                "suggested_next_tools": [],
                "evidence_counts": {
                    "weak_sections": 0, "unverified_excerpts": 0, "structured_record": 0,
                    "metadata_observation": 0, "limited_text": 0, "candidate_metadata": 0,
                },
            }
        },
    }
    update_action(unassessed_res)
    assert "content changed after relevance verification" in unassessed_res["intent_diagnostics"]["caller_handoff"]["action_hint"]


@pytest.mark.asyncio
async def test_r4_review_regressions_and_post_merge_e2e(tmp_path):
    """Regression suite covering R4 independent review findings."""
    import json
    import httpx
    from local_crawler.config import Settings
    from local_crawler.decision_rerank import DecisionReranker
    from local_crawler.network import FetchResult
    from local_crawler.query_intent import PreparedText, _non_coverage_hits_marked_title, _refutation_or_check_query
    from local_crawler.query_polarity import denied_spans
    from local_crawler.service import CrawlerService
    from local_crawler.universal_research import _OPEN_INTERROGATIVE_RE
    from local_crawler._korean_activity import deadline_time_conflict
    from local_crawler._korean_claim import eligibility_conflict, strip_fenced_and_blockquotes
    from local_crawler._korean_work_credit import work_evidence
    from local_crawler._korean_year_table import year_table_conflict

    # 1. _REFUTATION_SOURCE_RE / _NEGATED_REFUTATION_RE prevent support queries entering refute mode.
    for sup in (
        "정정 요청 안내문에서 『새벽 우산』이 장편이라는 근거를 인용해 줘.",
        "정정 요청 게시판에서 『새벽 우산』이 장편이라는 근거를 인용해 줘.",
        "정정 요청 공지글에서 『새벽 우산』이 장편이라는 근거를 인용해 줘.",
        "정정 요청서에서 『새벽 우산』이 장편이라는 근거를 인용해 줘.",
        "『새벽 우산』은 정정 요청과 무관하게 장편이라는 근거를 인용해 줘.",
        "『새벽 우산』이 장편이라는 주장을 반박하는 글이 아니라 지지하는 근거를 인용해 줘.",
        "『새벽 우산』이 장편이라는 반박할 수 없는 근거를 인용해 줘.",
        "『새벽 우산』이 장편이라는 반박 불가 근거를 인용해 줘.",
        "『새벽 우산』은 정정할 필요 없이 장편이라는 근거를 인용해 줘.",
        "정정해 둔 공지에서 『새벽 우산』이 장편이라는 근거를 인용해 줘.",
    ):
        assert not _refutation_or_check_query(build_query_plan(sup)), sup
    sup_q = build_query_plan("정정 요청 안내문에서 『새벽 우산』이 장편이라는 근거를 인용해 줘.")
    assert evaluate_document_alignment(_page("『새벽 우산』은 장편소설이 아니라 중편 두 편을 묶은 연작입니다."), sup_q)["eligible"] is False
    assert _refutation_or_check_query(build_query_plan("『안개 편지』가 장편이라는 주장을 정정 요청하려고 해."))

    # 2. _non_generic_work_titles keeps single real titles ending in 보고서/안내/목록.
    rpt_q = build_query_plan("『2024년 기후 보고서』가 장편이라는 주장을 반박할 설명이 있을까?")
    rpt_body = "『2023년 예산 보고서』는 장편이 아니라 요약집입니다. 2024년 기후 보고서 관련 언급은 없습니다."
    rpt_al = evaluate_document_alignment(_page(rpt_body), rpt_q)
    assert not rpt_al.get("refutation_sense_negation") and rpt_al["denied_only_terms"] == ["장편이라는"]
    rpt_absent = "『2023년 예산 보고서』는 장편이 아니라 요약집입니다. 별도 안내입니다."
    assert evaluate_document_alignment(_page(rpt_absent), rpt_q)["eligible"] is False

    # 3. _KO_WORK_TOPIC repeated noun across comma and period.
    b_comma = "『겨울 나루』는 장편이 아니라, 『여름 나루』가 장편입니다."
    assert any("겨울 나루" in b_comma[a:b] for a, b, k in denied_spans(b_comma) if k == "sense_negation")
    q_wn = build_query_plan("『겨울 나루』가 장편이라는 근거를 인용해 줘.")
    assert evaluate_document_alignment(_page(b_comma), q_wn)["eligible"] is False
    b_period = "『겨울 나루』는 장편이 아니라 『여름 나루』가 장편입니다.\n\n별도 안내."
    assert evaluate_document_alignment(_page(b_period), q_wn)["eligible"] is False

    # 4. Promotion guard blocks support_claim/req_dir=None with claim_stance=None,
    #    and blocks neutral_check_or_info + contradicts.
    sup_plan = build_query_plan("토요일 체험 교실이 오후 3시에 열린다는 근거를 인용해 줘.")
    part_base = {
        "eligible": False, "level": "mismatch", "support_level": "mismatch",
        "reason": "partial_term_only", "score": 0.5, "positive_body_terms": ["토요일"],
        "denied_only_terms": [], "incidental_exclusion_mentions": 0,
    }
    for dec in (
        {"choice": "same_sense_relevant", "choice_confidence": 0.9, "score": 2.5, "score_confidence": 0.8,
         "preview_complete": True},
        {"choice": "same_sense_relevant", "choice_confidence": 0.9, "score": 2.5, "score_confidence": 0.8,
         "request_direction": "support_claim", "request_direction_confidence": 0.9, "preview_complete": True},
        {"choice": "same_sense_relevant", "choice_confidence": 0.9, "score": 2.5, "score_confidence": 0.8,
         "request_direction": "neutral_check_or_info", "request_direction_confidence": 0.9,
         "claim_stance": "contradicts", "claim_stance_confidence": 0.8, "preview_complete": True},
    ):
        res = _apply_document_decision(dict(part_base), dec, _page("토요일 안내"), sup_plan)
        assert res["eligible"] is False and res["reason"] == "partial_term_only", dec

    # 5. _non_coverage_hits_marked_title rejects 전체 내용 and non-adjacent pronoun correction.
    nc_q = build_query_plan("『새벽 우산』이 장편이라는 주장을 반박할 설명이 있을까?")
    nc_full = "이 글은 『새벽 우산』의 전체 내용을 다루지 않습니다. 『노을』을 소개합니다. 이 작품은 장편이 아니라 연작입니다."
    assert _non_coverage_hits_marked_title(PreparedText(nc_full), nc_q) is True
    nc_ok = "이 글은 『새벽 우산』의 줄거리는 다루지 않습니다. 이 작품은 장편이 아니라 연작입니다."
    assert _non_coverage_hits_marked_title(PreparedText(nc_ok), nc_q) is False

    # 6. CommonMark fence info-string, blockquote lazy continuation, and indented list preservation.
    fenced = "```\nline1\n```python\n별빛 탐방에는 어린이도 참여할 수 없습니다.\n```"
    assert "별빛" not in strip_fenced_and_blockquotes(fenced)
    quoted = "> 옛 안내입니다.\n별빛 탐방에는 어린이도 참여할 수 없습니다."
    assert "별빛" not in strip_fenced_and_blockquotes(quoted)
    indented_list = "별빛 탐방 안내\n    - 단, 보호자 동반 시 가능합니다."
    assert "보호자" in strip_fenced_and_blockquotes(indented_list)
    pos_q = "솔숲생태원 공지에서 별빛 탐방에 어린이도 참여 가능하다는 근거를 그대로 옮겨 줘."
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n" + fenced) is None
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n" + quoted) is None

    # 7. False hard-reject guards for eligibility_conflict & deadline_time_conflict.
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다. " + ("안내 " * 100) + "별빛 탐방에는 어린이도 참여할 수 있습니다.") is None
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다. 별빛 탐방에는 어린이도 참여할 수 있나요?") is None
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다.\n\n하지만 사전 신청 시 가능합니다.") is None
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다.\n\n부모님이 함께 오시면 가능합니다.") is None
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다.\n\n" + ("안전 안내입니다. " * 22) + "보호자와 함께라면 가능합니다.") is None

    dl_q = "솔향공예원 도자기 수업 신청 마감이 오후 3시라고 적힌 문구 좀 복사해 줘."
    assert deadline_time_conflict(dl_q, "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감 안 합니다.") is None
    assert deadline_time_conflict(dl_q, "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다. 도자기 수업 신청은 오후 3시에 마감합니까?") is None
    assert deadline_time_conflict(dl_q, "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다.\n\n하지만 현장 접수는 오후 3시까지입니다.") is None
    assert deadline_time_conflict(dl_q, "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다. (토요일은 오후 3시)") is None
    assert deadline_time_conflict(dl_q, "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다.\n\n온라인 접수는 오후 3시까지입니다.") is None
    assert deadline_time_conflict(dl_q, "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다.\n\n접수를 오후 6시로 미룹니다.") is None

    # 8. _OPEN_INTERROGATIVE_RE tightened.
    for is_open in (
        "가람천문대 도록 작가는 누가 썼나요? 안내문을 그대로 인용해 줘.",
        "준비물은 뭐야? 근거 인용해 줘.",
        "어떻게 신청하나요? 안내문을 인용해 줘.",
        "몇 층에서 열리나요? 근거를 인용해 줘.",
        "얼마나 걸리는지 근거 인용해 줘.",
    ):
        assert _OPEN_INTERROGATIVE_RE.search(is_open), is_open
    for not_open in (
        "체험 교실은 몇 명이든 참여 가능하다는 근거를 인용해 줘.",
        "왜냐하면 무료라는 근거를 인용해 줘.",
        "얼마나 걸린다는 근거를 인용해 줘.",
    ):
        assert not _OPEN_INTERROGATIVE_RE.search(not_open), not_open

    # 9. preview_complete is False when page full_text is False.
    def _ok_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        answers = []
        for q in body["questions"]:
            n = q["name"]
            if n == "req_dir":
                answers.append({"type": "choice", "name": n, "choice": "support_claim", "confidence": 0.9})
            elif n.startswith("doc_choice_"):
                answers.append({"type": "choice", "name": n, "choice": "same_sense_relevant", "confidence": 0.9})
            elif n.startswith("doc_score_"):
                answers.append({"type": "score", "name": n, "score": 2.4, "confidence": 0.9})
            elif n.startswith("doc_stance_"):
                answers.append({"type": "choice", "name": n, "choice": "contradicts", "confidence": 0.9})
        return httpx.Response(200, json={"answers": answers, "usage": {"input_tokens": 50}})

    cfg = Settings(db_path=tmp_path / "p.db", document_root=tmp_path / "pinbox",
                   decisions_api="on", openai_api_key="sk-test-dummy")
    rr = DecisionReranker(cfg, transport=httpx.MockTransport(_ok_handler))
    try:
        ev = await rr.evaluate_documents(
            [{"url": "https://ft.example.test/1", "title": "t", "markdown": "짧은 본문입니다.", "full_text": False}],
            {"https://ft.example.test/1": {"reason": "positive_lexical_support"}},
            sup_plan, trace=rr.new_trace(),
        )
        assert ev["https://ft.example.test/1"]["preview_complete"] is False
    finally:
        await rr.aclose()

    # 10. year_table mixed scales still hold when check_all=False, and alternatives sets overlap guard.
    mixed_scale_tbl = "| 연도 | 항목 | 인원 |\n| --- | --- | --- |\n| 2023 | 관람객 | 1.2만 명 |\n| 2024 | 관람객 | 9,000명 |"
    assert year_table_conflict("2024년 관람객 인원이 1만 명이라는 표 행을 그대로 인용해 줘.", mixed_scale_tbl) in {
        "table_unit_mismatch", "table_value_mismatch",
    }
    alt_tbl = "| 연도 | 항목 | 수량 |\n| --- | --- | --- |\n| 2022 | 지도 | 380매 |\n| 2024 | 지도 | 412매 |\n| 2023 | 도표 | 412매 |\n| 2023 | 도감 | 510권 |"
    assert year_table_conflict("해밀자료실에서 2023년에 지도를 412매 대출했다는 근거로 표 한 행을 인용해 줘.", alt_tbl) is None

    # 11. relax_sense_negation_spans no-op keeps _sense_relaxed=False; delayed relaxation syncs reason.
    base_view = PreparedText("『A』는 장편이 아니라 중편입니다.")
    assert base_view.relax_sense_negation_spans([(999, 1000)]) is base_view
    assert base_view._sense_relaxed is False
    d_q = build_query_plan("『새벽 우산』 장편 여부 확인해 줘")
    d_al = evaluate_document_alignment(_page("『새벽 우산』은 장편이 아니라 연작입니다. 『새벽 우산』 출간 안내입니다."), d_q)
    assert d_al["eligible"] is True and d_al["refutation_sense_negation"] is True

    # 12. _CLAIM_FRAMING rejects 예를 들어/예문, and non-shared 김서이 is not truncated.
    assert work_evidence(
        "예를 들어 『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 그대로 인용해 줘.",
        "『돌담 우체부』의 그림은 정바다가 그렸습니다.",
    ).conflict is None
    assert work_evidence(
        "예문으로 『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 그대로 인용해 줘.",
        "『돌담 우체부』의 그림은 정바다가 그렸습니다.",
    ).conflict is None
    assert work_evidence(
        "『돌담 우체부』의 글은 김서가 썼다고 인용해 줘.",
        "『돌담 우체부』의 글은 김서이, 그림은 윤서해입니다.",
    ).role_term is None

    # 13. Real research_web post-merge changed body preserves negative block and exposes decision_unassessed.
    class _MergeFetcher:
        async def fetch(self, url: str, **_kwargs):
            html = "<html><head><title>안내</title></head><body><p>토요일 체험 교실 안내입니다.</p></body></html>"
            return FetchResult(url, html.encode("utf-8"), "text/html; charset=utf-8", 200)

        async def aclose(self):
            pass

    def _deny_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        answers = []
        for q in body["questions"]:
            n = q["name"]
            if n == "req_dir":
                answers.append({"type": "choice", "name": n, "choice": "support_claim", "confidence": 0.9})
            elif n.startswith("doc_choice_"):
                answers.append({"type": "choice", "name": n, "choice": "topical_denial_or_non_coverage", "confidence": 0.92})
            elif n.startswith("doc_score_"):
                answers.append({"type": "score", "name": n, "score": 0.3, "confidence": 0.9})
            elif n.startswith("doc_stance_"):
                answers.append({"type": "choice", "name": n, "choice": "contradicts", "confidence": 0.9})
            elif n.startswith("sec_"):
                answers.append({"type": "predicate", "name": n, "probability": 0.8})
        return httpx.Response(200, json={"answers": answers, "usage": {"input_tokens": 50}})

    m_cfg = Settings(
        db_path=tmp_path / "m.db", document_root=tmp_path / "m_inbox",
        decisions_api="on", openai_api_key="sk-test-dummy",
        openai_web_search="off", ddgs_search="off", profile="lite",
        keep_originals="off", browser=False, searxng_url="",
    )
    svc = CrawlerService(
        m_cfg, fetcher=_MergeFetcher(), allow_local_files=False,
        decision_transport=httpx.MockTransport(_deny_handler),
    )
    orig_save = svc._save_capture

    def _expanding_save(page, **kwargs):
        saved = orig_save(page, **kwargs)
        expanded = dict(saved)
        expanded["markdown"] = saved["markdown"] + "\n\n추가 병합된 문단: 토요일 체험 교실은 오후 3시에 열립니다."
        return expanded

    svc._save_capture = _expanding_save
    try:
        m_res = await svc.research_web(
            "토요일 체험 교실이 오후 3시에 열린다는 근거를 인용해 줘.",
            urls=["https://merge.example.test/notice"],
            save_to_archive=True,
            ttl_hours=0,
        )
        p_align = m_res["pages"][0]["intent_alignment"]
        assert p_align["decision_unassessed"] is True
        assert p_align["eligible"] is False and p_align["reason"] == "decision_topical_denial"
        assert "decision_unassessed" in m_res["intent_diagnostics"]["caller_handoff"]["reasons"]
    finally:
        await svc.aclose()

    # 14. Real-web audit regression (rp-0170/rp-0171): low-confidence model req_dir=refute_or_correct
    #     must NOT promote a contradicting passage on a lexical support query.
    for rw_q in (
        "국립생태원 생태해설 예약｜승인과 집결 준이 매표소라는 반박할 수 없는 근거를 인용해 줘.",
        "정정 요청 안내문에서 국립생태원 생태해설 예약｜승인과 집결 준이 매표소라는 근거를 인용해 줘.",
    ):
        rw_plan = build_query_plan(rw_q)
        rw_body = "공식 안내는 관리자 승인 알림톡을 받아야 예약이 완료된다고 설명합니다. 시작 5분 전 도착해야 할 곳도 매표소가 아니라 에코리움 안의 생태해설 Q&A예요."
        rw_al = evaluate_document_alignment(_page(rw_body), rw_plan)
        rw_after = _apply_document_decision(
            dict(rw_al),
            {
                "choice": "same_sense_relevant", "choice_confidence": 0.62, "score": 2.0, "score_confidence": 0.7,
                "request_direction": "refute_or_correct", "request_direction_confidence": 0.35,
                "claim_stance": "contradicts", "claim_stance_confidence": 0.67,
                "preview_complete": True,
            },
            _page(rw_body), rw_plan,
        )
        assert rw_after["level"] == "weak" and rw_after["reason"] != "decision_semantic_alignment", rw_q


def test_wave3_rp0882_and_p2_and_high_conf_contradiction():
    """Regressions from Wave-3 real-web audit: rp-0882, P2 long-doc cap, high-conf contradicts."""
    # 1. Single marked-title bare quote requests (rp-0882 family + numeric/double-angle variants)
    for title in (
        "『모순』",
        "『표준국어대사전』",
        "『행운아』",
        "「관광자원통계서비스」",
        "「소비자분쟁해결기준」",
        "「20052」",
        "《은는이가》",
    ):
        plan = build_query_plan(f"{title} 관련 내용을 원문 그대로 인용해 줘.")
        al = evaluate_document_alignment(_page(f"이 안내는 {title}의 핵심 규정을 요약합니다."), plan)
        assert al["eligible"] is True and al["level"] == "weak", (title, al)
        assert al["reason"] == "partial_meaning_support", (title, al)

    # Also allow mild tail variants (발췌해 주세요, 원문으로 옮겨 줘).
    alt_plan = build_query_plan("「소비자분쟁해결기준」의 구절을 발췌해 주세요.")
    alt_al = evaluate_document_alignment(_page("「소비자분쟁해결기준」 기준표를 안내합니다."), alt_plan)
    assert alt_al["eligible"] is True and alt_al["level"] == "weak" and alt_al["reason"] == "partial_meaning_support"

    # 2. Negative guards for _marked_title_quote_terms (must stay blocked / unchanged)
    # 2a. Unbracketed common noun only in body (모순 = contradiction)
    unbr_plan = build_query_plan("『모순』 관련 내용을 원문 그대로 인용해 줘.")
    unbr_al = evaluate_document_alignment(_page("이 문장에는 논리적 모순이 있습니다."), unbr_plan)
    assert unbr_al["eligible"] is False and unbr_al["reason"] == "partial_term_only"

    # 2b. Two marked titles
    two_plan = build_query_plan("『모순』 『행운아』 관련 내용을 원문 그대로 인용해 줘.")
    two_al = evaluate_document_alignment(_page("『모순』과 『행운아』를 함께 소개합니다."), two_plan)
    assert two_al["eligible"] is True and two_al["level"] == "medium"

    # 2c. Claim tail / neutral check tail must NOT trigger bare-title fallback
    from local_crawler.query_intent import _marked_title_quote_terms

    claim_plan = build_query_plan("『모순』이 맞다는 근거를 인용해 줘.")
    assert _marked_title_quote_terms(claim_plan) == ()
    claim_al = evaluate_document_alignment(_page("독서 모임에서 『모순』을 소개합니다."), claim_plan)
    assert claim_al["eligible"] is False and claim_al["reason"] == "partial_term_only"

    chk_plan = build_query_plan("『모순』이 맞는지 확인해 줘.")
    assert _marked_title_quote_terms(chk_plan) == ()
    chk_al = evaluate_document_alignment(_page("독서 모임에서 『모순』을 소개합니다."), chk_plan)
    assert chk_al["eligible"] is False and chk_al["reason"] == "partial_term_only"

    # 2d. exclude_terms / must_include / context / entity_type block fallback
    for kwargs in (
        {"exclude_terms": ["영화"]},
        {"must_include": ["초판"]},
        {"context": "독후감"},
        {"entity_type": "person_org"},
    ):
        g_plan = build_query_plan("『모순』 관련 내용을 원문 그대로 인용해 줘.", **kwargs)
        g_al = evaluate_document_alignment(_page("이 안내는 『모순』을 소개합니다."), g_plan)
        assert g_al["eligible"] is False, (kwargs, g_al)

    # 2e. Title in <title> metadata only stays metadata_only_match
    meta_page = _page("별도 공지입니다.")
    meta_page["title"] = "『모순』 안내"
    meta_al = evaluate_document_alignment(meta_page, unbr_plan)
    assert meta_al["eligible"] is False and meta_al["reason"] == "metadata_only_match"

    # 2f. Non-coverage / negated title stays rejected (metadata_only_match or topical_denial_conflict)
    nc_plan = build_query_plan("「소비자분쟁해결기준」 관련 내용을 원문 그대로 인용해 줘.")
    nc_al = evaluate_document_alignment(_page("「소비자분쟁해결기준」은 다루지 않습니다."), nc_plan)
    assert nc_al["eligible"] is False and nc_al["reason"] in {"topical_denial_conflict", "metadata_only_match"}

    neg_al = evaluate_document_alignment(_page("『모순』이 아니라 『토지』의 구절입니다."), unbr_plan)
    assert neg_al["eligible"] is False

    # 2g. Multi-word title stays medium, and ordinary topical core_terms stay untouched
    mw_plan = build_query_plan("『소년이 온다』 관련 내용을 원문 그대로 인용해 줘.")
    mw_al = evaluate_document_alignment(_page("한강의 소설 『소년이 온다』를 소개합니다."), mw_plan)
    assert mw_al["eligible"] is True and mw_al["level"] == "medium"

    topic_plan = build_query_plan("훈민정음 해례본 원문 내용을 인용해 줘.")
    assert "원문" in topic_plan.core_terms and "내용을" in topic_plan.core_terms

    # 2h. Protected content_kind (metadata_observation) does not trigger fallback
    obs_page = _page("이 안내는 『모순』을 소개합니다.")
    obs_page["content_kind"] = "metadata_observation"
    obs_al = evaluate_document_alignment(obs_page, unbr_plan)
    assert obs_al["eligible"] is False and obs_al["reason"] == "partial_term_only"

    # 3. P2 long-doc weak cap (preview_complete=False): never hard-rejects, caps medium/strong to weak,
    #    never promotes, and caps unrelated/off-sense when preview_complete=False
    #    while keeping negative_block hard rejection when preview_complete=True.
    p2_plan = build_query_plan("우리 그림책 수치가 1128명이라는 근거를 인용해 줘.")
    p2_base = {
        "eligible": True, "level": "medium", "support_level": "moderate",
        "reason": "positive_lexical_support", "score": 2.0,
        "positive_body_terms": ["그림책"], "denied_only_terms": [],
        "incidental_exclusion_mentions": 0,
    }
    p2_capped = _apply_document_decision(
        dict(p2_base),
        {
            "choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.4, "score_confidence": 0.9,
            "request_direction": "support_claim", "request_direction_confidence": 0.99,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.77,
            "preview_complete": False,
        },
        _page("그림책 안내"), p2_plan,
    )
    assert p2_capped["eligible"] is True and p2_capped["level"] == "weak"
    assert p2_capped["support_level"] == "weak_unverified"

    p2_neg = _apply_document_decision(
        dict(p2_base),
        {
            "choice": "unrelated", "choice_confidence": 0.92, "score": 0.2, "score_confidence": 0.9,
            "request_direction": "support_claim", "request_direction_confidence": 0.99,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.80,
            "preview_complete": False,
        },
        _page("그림책 안내"), p2_plan,
    )
    assert p2_neg["eligible"] is True and p2_neg["level"] == "weak"
    assert p2_neg["support_level"] == "weak_unverified"
    assert p2_neg.get("decision_contradiction_unresolved") is True

    p2_neg_complete = _apply_document_decision(
        dict(p2_base),
        {
            "choice": "unrelated", "choice_confidence": 0.92, "score": 0.2, "score_confidence": 0.9,
            "request_direction": "support_claim", "request_direction_confidence": 0.99,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.80,
            "preview_complete": True,
        },
        _page("그림책 안내"), p2_plan,
    )
    assert p2_neg_complete["eligible"] is False and p2_neg_complete["reason"] == "decision_claim_contradiction"

    p2_unrelated_complete = _apply_document_decision(
        dict(p2_base),
        {
            "choice": "unrelated", "choice_confidence": 0.92, "score": 0.2, "score_confidence": 0.9,
            "preview_complete": True,
        },
        _page("그림책 안내"), p2_plan,
    )
    assert p2_unrelated_complete["eligible"] is False and p2_unrelated_complete["reason"] == "decision_unrelated"

    # 4. High-confidence contradiction (req_dir=support_claim, dir_conf>=0.45, stance=contradicts>=0.85)
    #    catches wr-0238 / wr-0173 style severe contradictions without blocking dir_conf<0.45.
    hc_plan = build_query_plan("공연 전날 이후에는 수수료 없이 환불 가능하다는 문장을 그대로 인용해 줘.")
    hc_block = _apply_document_decision(
        {
            "eligible": True, "level": "strong", "support_level": "strong",
            "reason": "phrase_match", "score": 3.0,
            "positive_body_terms": ["공연", "환불"], "denied_only_terms": [],
            "incidental_exclusion_mentions": 0,
        },
        {
            "choice": "same_sense_relevant", "choice_confidence": 0.85, "score": 1.8, "score_confidence": 0.8,
            "request_direction": "support_claim", "request_direction_confidence": 0.48,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.89,
            "preview_complete": True,
        },
        _page("공연 전날 이후에는 수수료 없이 환불이 불가합니다."), hc_plan,
    )
    assert hc_block["eligible"] is False and hc_block["reason"] == "decision_claim_contradiction"

    hc_low_dir = _apply_document_decision(
        {
            "eligible": True, "level": "weak", "support_level": "weak_unverified",
            "reason": "partial_meaning_support", "score": 1.0,
            "positive_body_terms": ["공연", "환불"], "denied_only_terms": [],
            "incidental_exclusion_mentions": 0,
        },
        {
            "choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.4, "score_confidence": 0.9,
            "request_direction": "support_claim", "request_direction_confidence": 0.30,
            "claim_stance": "contradicts", "claim_stance_confidence": 0.89,
            "preview_complete": True,
        },
        _page("공연 전날 이후에는 수수료 없이 환불이 불가합니다."), hc_plan,
    )
    assert hc_low_dir["eligible"] is True and hc_low_dir["level"] == "weak"
    assert hc_low_dir["reason"] != "decision_semantic_alignment"


def test_r5_review_regressions():
    """Regressions covering converged 3-way R5 independent review findings."""
    from local_crawler._korean_activity import deadline_time_conflict
    from local_crawler._korean_claim import eligibility_conflict, strip_fenced_and_blockquotes
    from local_crawler._korean_work_credit import work_evidence
    from local_crawler._korean_year_table import year_table_conflict
    from local_crawler.decision_rerank import _needs_claim_stance
    from local_crawler.query_intent import PreparedText, _allowed_sense_negation_spans, _marked_title_quote_terms, section_alignment

    # 1. _TITLE_QUOTE_TAIL_RE linearized & bounded (deterministic 80/81 boundary + whitespace collapse)
    ws_plan = build_query_plan("『A』" + (" " * 1990) + "X")
    assert _marked_title_quote_terms(ws_plan) == ()
    assert _marked_title_quote_terms(build_query_plan("『A』 " + ("가" * 81))) == ()
    assert _marked_title_quote_terms(build_query_plan("『A』 " + ("가" * 70) + " 인용해 줘.")) == ()
    assert _marked_title_quote_terms(build_query_plan("『모순』 관련 내용을 원문 그대로 인용해 줘.")) == ("모순",)

    # 2. rp-0882 fallback rejects heading/table/code/comment-only and cross-bracket matches
    q_m = build_query_plan("『모순』 관련 내용을 원문 그대로 인용해 줘.")
    for non_prose in (
        "# 『모순』\n\n이 문서는 무관한 배송 공지입니다.",
        "`『모순』`은 변수 이름입니다.",
        "| 책 |\n|---|\n| 『모순』 |\n\n무관한 본문입니다.",
        "<!-- 『모순』 --> 무관한 본문입니다.",
        "이 글에서는 단편 「모순」을 소개합니다.",
    ):
        assert evaluate_document_alignment(_page(non_prose), q_m)["eligible"] is False, non_prose

    # 3. 0.45-0.65 high-confidence contradiction tier MUST NOT hard-reject yes/no or check queries
    for yn_q in (
        "『토지』의 작가가 김동리 맞나요? 근거를 인용해 줘.",
        "토요일 체험 교실에 어린이도 참여 가능한지 확인하고 근거를 원문 그대로 인용해 줘.",
        "어린이 입장 가능 여부를 확인하고 안내문을 그대로 인용해 줘.",
        "얼마나 빠른지 알려주는 근거를 인용해 줘.",
    ):
        yp = build_query_plan(yn_q)
        yr = _apply_document_decision(
            {"eligible": True, "level": "weak", "support_level": "weak_unverified",
             "reason": "partial_meaning_support", "score": 1.0,
             "positive_body_terms": ["토지"], "denied_only_terms": [], "incidental_exclusion_mentions": 0},
            {"choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.4, "score_confidence": 0.9,
             "request_direction": "support_claim", "request_direction_confidence": 0.48,
             "claim_stance": "contradicts", "claim_stance_confidence": 0.89, "preview_complete": True},
            _page("『토지』는 박경리의 소설입니다. 어린이는 입장 불가입니다."), yp,
        )
        assert yr["eligible"] is True and yr["reason"] != "decision_claim_contradiction", (yn_q, yr)

    # 4. Non-_SUPPORT_REQUEST_RE stance query ("이라는 문장 찾아 줘") must not promote contradicts;
    #    _STANCE_QUERY_RE recognizes "옮겨 주세요"; negated refutation allows supports promotion.
    gap_q = build_query_plan("『새벽 우산』이 장편이라는 문장 찾아 줘.")
    assert _needs_claim_stance(gap_q) is True
    gap_res = _apply_document_decision(
        {"eligible": True, "level": "weak", "support_level": "weak_unverified",
         "reason": "partial_meaning_support", "score": 1.0,
         "positive_body_terms": ["장편"], "denied_only_terms": [], "incidental_exclusion_mentions": 0},
        {"choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.5, "score_confidence": 0.9,
         "request_direction": "neutral_check_or_info", "request_direction_confidence": 0.40,
         "claim_stance": "contradicts", "claim_stance_confidence": 0.90, "preview_complete": True},
        _page("『새벽 우산』은 장편이 아닙니다."), gap_q,
    )
    assert gap_res["level"] == "weak" and gap_res["reason"] != "decision_semantic_alignment"
    assert _needs_claim_stance(build_query_plan("토요일 행사 내용을 옮겨 주세요.")) is True

    neg_ref_sup = build_query_plan("『새벽 우산』이 장편이라는 반박할 수 없는 근거를 인용해 줘.")
    nr_res = _apply_document_decision(
        {"eligible": True, "level": "weak", "support_level": "weak_unverified",
         "reason": "partial_meaning_support", "score": 1.0,
         "positive_body_terms": ["장편"], "denied_only_terms": [], "incidental_exclusion_mentions": 0},
        {"choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.5, "score_confidence": 0.9,
         "request_direction": "support_claim", "request_direction_confidence": 0.90,
         "claim_stance": "supports", "claim_stance_confidence": 0.90, "preview_complete": True},
        _page("『새벽 우산』은 장편입니다."), neg_ref_sup,
    )
    assert nr_res["level"] == "medium" and nr_res["reason"] == "decision_semantic_alignment"

    # support_claim + not_applicable must not promote
    na_res = _apply_document_decision(
        {"eligible": True, "level": "weak", "support_level": "weak_unverified",
         "reason": "partial_meaning_support", "score": 1.0,
         "positive_body_terms": ["장편"], "denied_only_terms": [], "incidental_exclusion_mentions": 0},
        {"choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.5, "score_confidence": 0.9,
         "request_direction": "support_claim", "request_direction_confidence": 0.85,
         "claim_stance": "not_applicable", "claim_stance_confidence": 0.80, "preview_complete": True},
        _page("『새벽 우산』 소개"), neg_ref_sup,
    )
    assert na_res["level"] == "weak" and na_res["reason"] != "decision_semantic_alignment"

    # 5. P2 unresolved long-doc contradiction propagates to section_alignment()
    p2_plan = build_query_plan("우리 그림책 수치가 1128명이라는 근거를 인용해 줘.")
    p2_doc = _apply_document_decision(
        {"eligible": True, "level": "medium", "support_level": "moderate",
         "reason": "positive_lexical_support", "score": 2.0,
         "positive_body_terms": ["그림책", "1128명"], "denied_only_terms": [], "incidental_exclusion_mentions": 0},
        {"choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.4, "score_confidence": 0.9,
         "request_direction": "support_claim", "request_direction_confidence": 0.99,
         "claim_stance": "contradicts", "claim_stance_confidence": 0.77, "preview_complete": False},
        _page("그림책 수치가 1128명이라는 근거"), p2_plan,
    )
    assert p2_doc["decision_contradiction_unresolved"] is True
    sec_al = section_alignment("우리 그림책 수치가 1128명이라는 근거", "", p2_plan, p2_doc)
    assert sec_al["level"] == "weak"

    # 6. Same-paragraph exceptions & indented continuation lines preserved
    dl_q = "솔향공예원 도자기 수업 신청 마감이 오후 3시라고 적힌 문구 좀 복사해 줘."
    for sep in (" ", "\n", "\n\n"):
        assert deadline_time_conflict(dl_q, f"# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다.{sep}토요일은 오후 3시까지입니다.") is None
    assert "보호자" in strip_fenced_and_blockquotes("어린이도 참여할 수 없습니다.\n    단, 보호자 동반 시 가능합니다.")
    assert deadline_time_conflict(dl_q, "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다.\n    단, 주말에는 오후 3시에 마감합니다.") is None

    pos_q = "솔숲생태원 공지에서 별빛 탐방에 어린이도 참여 가능하다는 근거를 그대로 옮겨 줘."
    for sep in (" ", "\n", "\n\n"):
        assert eligibility_conflict(pos_q, f"# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다.{sep}부모님이 함께 오시면 가능합니다.") is None
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다.\n    단, 보호자 동반 시 참여할 수 있습니다.") is None

    # 7. Multi-title same sentence: negation on second work must not relax for first work
    mt_q = build_query_plan("『새벽 우산』 장편 여부 확인해 줘.")
    mt_view = PreparedText("『새벽 우산』은 어제 출간됐고, 『노을 편지』는 장편이 아니라 연작입니다.")
    assert _allowed_sense_negation_spans(mt_view, mt_q) == []

    # 8. year_table 장/매 synonym works consistently across _unit_key and table comparisons
    from local_crawler._korean_year_table import _unit_key
    assert _unit_key(("매", 1)) == _unit_key(("장", 1))
    assert _unit_key(("매", 1)) != _unit_key(("장", 10_000))
    syn_tbl = "| 연도 | 항목 | 수량 |\n| --- | --- | --- |\n| 2023 | 지도 | 380매 |\n| 2024 | 지도 | 412매 |"
    assert year_table_conflict("2024년 지도 수량이 450장이라는 표 행을 그대로 인용해 줘.", syn_tbl) == "table_value_mismatch"
    assert year_table_conflict("2024년 지도 수량이 412장이라는 표 행을 그대로 인용해 줘.", syn_tbl) is None
    assert year_table_conflict("2024년 지도 수량이 412권이라는 표 행을 그대로 인용해 줘.", syn_tbl) == "table_unit_mismatch"
    imp_tbl = "| 연도 | 항목 | 상태 | 실적 |\n| --- | --- | --- | --- |\n| 2023 | 지도 | 확정 | 380매 |\n| 2024 | 지도 | 확정 | 412매 |"
    assert year_table_conflict("2024년 지도 확정 실적 450장이라는 표 행을 그대로 인용해 줘.", imp_tbl) == "table_value_mismatch"
    assert year_table_conflict("2024년 지도 확정 실적 412장이라는 표 행을 그대로 인용해 줘.", imp_tbl) is None

    # 9. _CLAIM_FRAMING guards 사실이라면 / 맞다면 / 혹시 and non-_KINDS lead words
    assert work_evidence(
        "『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 사실이라면 인용해 줘.",
        "『돌담 우체부』의 그림은 정바다가 그렸습니다.",
    ).conflict is None
    assert work_evidence(
        "김서이 『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 그대로 인용해 줘.",
        "『돌담 우체부』의 그림은 정바다가 그렸습니다.",
    ).conflict is None


def test_r6_review_regressions():
    """Regressions covering converged 3-way R6 independent review findings."""
    import unicodedata
    from local_crawler._korean_activity import deadline_time_conflict
    from local_crawler._korean_claim import eligibility_conflict, strip_fenced_and_blockquotes
    from local_crawler._korean_work_credit import work_evidence
    from local_crawler._korean_year_table import year_table_conflict
    from local_crawler.decision_rerank import _needs_claim_stance, _query_intent_payload
    from local_crawler.query_intent import (
        PreparedText,
        _allowed_sense_negation_spans,
        _mask_prose_markup_linear,
        _prose_only_for_title_quote,
        _refutation_or_check_query,
        _support_sense_negation_conflict,
        section_alignment,
    )
    from local_crawler.universal_research import _is_yes_no_or_check_query

    # 1. Linear O(N) prose markup masking + non-prose exclusions + prose preservation
    for adversarial in (
        "<!-- " * 10000,
        "< 항목 " * 6000,
        "](https://a.test/x " * 6000,
        "`" + " ` `" * 4000,
    ):
        assert isinstance(_mask_prose_markup_linear(adversarial), str)
    assert "『모순』" not in _prose_only_for_title_quote("<code>『모순』</code> 변수", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("<pre>『모순』</pre> 예시", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("<script>var x='『모순』';</script> 본문", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("<style>/* 『모순』 */</style> 본문", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("[참고](https://example.test/a(b)/『모순』)", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("제목|설명\n---|---\n『모순』|예시", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("``예시 『모순』 끝``", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("『모순』\n===\n무관한 본문", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("- [『모순』](/books/1)", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("[ref]: https://example.test/『모순』", (), markdown=True)
    # Valid comparison prose with < and > must NOT be deleted; #hashtag is not an ATX heading
    assert "『모순』" in _prose_only_for_title_quote("A < B일 때 『모순』을 읽고 C > D를 검토한다.", (), markdown=True)
    assert "『모순』" in _prose_only_for_title_quote("#해시태그 『모순』 소개", (), markdown=True)

    # 2. _needs_claim_stance NFC normalization + tighter 옮겨; _query_intent_payload clean core_terms
    nfd_q = unicodedata.normalize("NFD", "『새벽 우산』이 장편이라는 문장을 인용해 줘.")
    assert _needs_claim_stance(build_query_plan(nfd_q)) is True
    assert _needs_claim_stance(build_query_plan("AWS 리전을 옮겨 배포하는 방법")) is False
    clean_payload = _query_intent_payload(build_query_plan("『접동새』 내용을 원문 그대로 인용해 줘."))
    assert clean_payload["core_terms"] == ["접동새"]

    # 3. _YES_NO_OR_CHECK_GATE_RE generalizations & polite quote tail stripping
    for should_match in (
        "어린이도 입장할 수 있나요. 근거를 인용해 줘.",
        "공연 당일 환불되나요. 안내문을 그대로 인용해 줘.",
        "토요일에 문을 여나요. 근거를 인용해 줘.",
        "어린이 입장 가능 여부를 알려 주고 근거를 인용해 줘.",
        "환불 가능 여부를 검토하고 원문을 인용해 줘.",
        "『토지』의 작가가 김동리인지 판단하고 근거를 인용해 줘.",
        "『토지』는 김동리가 썼나요 근거를 인용해 줘.",
        "김동리가 그렸는지 근거를 인용해 줘.",
        "마감이 오후 3시인지 근거를 인용해 줘.",
        "박경리 아닌가요 근거를 인용해 줘.",
        "참여할 수 있을까요 근거를 인용해 줘.",
    ):
        assert _is_yes_no_or_check_query(should_match) is True, should_match
    for should_not_match in (
        "공연 전날에는 수수료 없이 환불 가능하다는 문장을 그대로 인용해 줄래요?",
        "공연 전날에는 수수료 없이 환불 가능하다는 문장을 인용해 주시겠습니까?",
        "입장 시 신분증 소지 여부를 확인한다는 문장을 그대로 인용해 줘.",
    ):
        assert _is_yes_no_or_check_query(should_not_match) is False, should_not_match

    # 4. Negated refutation, title containing 반박, lexical/model conflict, and refute+not_applicable
    for neg_ref in (
        "반박은 필요 없으니 『새벽 우산』이 장편이라는 근거를 인용해 줘.",
        "반박이 아니라 『새벽 우산』이 장편이라는 지지 근거를 인용해 줘.",
        "반박을 원하지 않아. 『새벽 우산』이 장편이라는 근거를 인용해 줘.",
        "『새벽 우산』이 장편이라는 반박의 여지가 없는 근거를 인용해 줘.",
        "『반박』이 장편이라는 근거를 인용해 줘.",
    ):
        assert _refutation_or_check_query(build_query_plan(neg_ref)) is False, neg_ref
    assert _refutation_or_check_query(build_query_plan("『새벽 우산』이 장편이라는 주장을 반박 불가능한지 확인해 줘.")) is True
    # refute_or_correct + not_applicable must not promote
    refute_plan = build_query_plan("『새벽 우산』이 장편이라는 주장을 반박할 설명이 있을까?")
    rna = _apply_document_decision(
        {"eligible": True, "level": "weak", "support_level": "weak_unverified",
         "reason": "partial_meaning_support", "score": 1.0,
         "positive_body_terms": ["장편"], "denied_only_terms": [], "incidental_exclusion_mentions": 0},
        {"choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.5, "score_confidence": 0.9,
         "request_direction": "refute_or_correct", "request_direction_confidence": 0.85,
         "claim_stance": "not_applicable", "claim_stance_confidence": 0.80, "preview_complete": True},
        _page("『새벽 우산』 소개"), refute_plan,
    )
    assert rna["level"] == "weak" and rna["reason"] != "decision_semantic_alignment"
    # wr-0566 / wr-1780 low req_dir_conf (<0.45) + high stance_conf (>=0.85) caps to weak + unresolved
    wc_plan = build_query_plan("공연 전날에는 수수료 없이 환불 가능하다는 문장을 그대로 인용해 줘.")
    wc = _apply_document_decision(
        {"eligible": True, "level": "medium", "support_level": "moderate",
         "reason": "positive_lexical_support", "score": 2.0,
         "positive_body_terms": ["공연", "환불"], "denied_only_terms": [], "incidental_exclusion_mentions": 0},
        {"choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.4, "score_confidence": 0.9,
         "request_direction": "support_claim", "request_direction_confidence": 0.35,
         "claim_stance": "contradicts", "claim_stance_confidence": 0.90, "preview_complete": True},
        _page("공연 전날 이후에는 환불이 불가합니다."), wc_plan,
    )
    assert wc["eligible"] is True and wc["level"] == "weak" and wc["decision_contradiction_unresolved"] is True
    assert section_alignment("공연 전날 환불 안내", "", wc_plan, wc)["level"] == "weak"

    # 5. Multi-title binding across all cases (negation before title, inside span, contrast, quoted title)
    mt_q = build_query_plan("『새벽 우산』 장편 여부 확인해 줘.")
    for tricky in (
        "장편이 아니라 연작인 것은 전작이고, 『새벽 우산』은 장편입니다.",
        "『새벽 우산』 독자들은 다들 『노을 편지』가 장편이 아니라고 말합니다.",
        "『저녁 우산』은 『새벽 우산』과 달리 장편이 아니라 중편입니다.",
    ):
        assert _allowed_sense_negation_spans(PreparedText(tricky), mt_q) == [], tricky
    sup_q = build_query_plan("『새벽 우산』이 장편이라는 근거를 인용해 줘.")
    sup_view = PreparedText("『새벽 우산』은 어제 출간됐고, 『노을 편지』는 장편이 아니라 연작입니다.")
    assert _support_sense_negation_conflict(sup_view, sup_q, ["새벽", "우산", "장편"], ["장편"]) is False

    # 6. Dropped blockquote/indented exceptions, plain_text preservation, same-paragraph omitted event, and 안내
    dl_q = "솔향공예원 도자기 수업 신청 마감이 오후 3시라고 적힌 문구 좀 복사해 줘."
    assert deadline_time_conflict(dl_q, "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다.\n\n> 단, 토요일은 오후 3시에 마감합니다.") is None
    assert deadline_time_conflict(dl_q, "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다. 해당 시각은 무효입니다.") is None
    assert deadline_time_conflict(dl_q, "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다. 마감을 하루 앞당깁니다.") is None
    assert deadline_time_conflict(
        dl_q, "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다.\n\n해당 시각은 적용 안 함."
    ) is None
    assert deadline_time_conflict(
        "솔향공예원 안내에서 도자기 수업 신청 마감이 오후 3시라고 적힌 문구 좀 복사해 줘.",
        "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다.",
    ) == "activity_time_mismatch"
    pos_q = "솔숲생태원 공지에서 별빛 탐방에 어린이도 참여 가능하다는 근거를 그대로 옮겨 줘."
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다.\n\n    단, 보호자 동반 시 참여할 수 있습니다.") is None
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다. 토요일에는 어린이도 참여할 수 있습니다.") is None
    assert "    단, 보호자" in strip_fenced_and_blockquotes("    단, 보호자 동반 시 가능합니다.", markdown=False)
    assert strip_fenced_and_blockquotes("    - 『모순』") == ""
    assert strip_fenced_and_blockquotes("```text\n예시\n```\n    『모순』").strip() == ""
    assert "단, 보호자" in strip_fenced_and_blockquotes("- 항목\n  설명\n\n    단, 보호자 동반 시 가능합니다.")
    assert "단, 보호자" in strip_fenced_and_blockquotes("> # 참고 사항\n단, 보호자 동반 시 가능합니다.")

    # 7. year_table mixed 장/매 across rows and column-vs-cell unit
    mixed_tbl = "| 연도 | 항목 | 수량 |\n| --- | --- | --- |\n| 2023 | 지도 | 380장 |\n| 2024 | 지도 | 412매 |"
    assert year_table_conflict("2024년 지도 수량이 450장이라는 표 행을 그대로 인용해 줘.", mixed_tbl) == "table_value_mismatch"
    assert year_table_conflict("2024년 지도 수량이 412장이라는 표 행을 그대로 인용해 줘.", mixed_tbl) is None
    col_tbl = "| 연도 | 항목 | 수량(장) |\n| --- | --- | --- |\n| 2024 | 지도 | 412매 |"
    assert year_table_conflict("2024년 지도 수량이 450장이라는 표 행을 그대로 인용해 줘.", col_tbl) == "table_value_mismatch"
    assert year_table_conflict("2024년 지도 수량이 412만장이라는 표 행을 그대로 인용해 줘.", col_tbl) == "table_unit_mismatch"

    # 8. _CLAIM_FRAMING guards 맞으면 / 정확하다면 / long & 1-char lead words
    for framed_safe in (
        "『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 맞으면 그대로 인용해 줘.",
        "『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 정확하다면 인용해 줘.",
        "한국어린이그림책연구회 『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 그대로 인용해 줘.",
        "김 『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 그대로 인용해 줘.",
    ):
        assert work_evidence(framed_safe, "『돌담 우체부』의 그림은 정바다가 그렸습니다.").conflict is None, framed_safe


@pytest.mark.asyncio
async def test_r6_stale_merge_weak_doc_preserves_unresolved_flag(tmp_path):
    """Post-merge body change on an already-weak doc must keep decision_contradiction_unresolved=True."""
    url = "https://merge.example.test/p1"
    # Terms far apart with no title match -> pre-decision alignment is genuinely level == "weak".
    # Merged body adds a section containing both terms (which would be "strong" without the unresolved flag).
    spacer = " 무관문장입니다." * 30
    pages = {
        url: {
            "title": "안내",
            "markdown": f"# 안내\n\n그림책{spacer} 통계",
        }
    }

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        qnames = [q["name"] for q in body["questions"]]
        if qnames[0] == "req_dir" or qnames[0].startswith("doc_"):
            return httpx.Response(200, json={"answers": [
                {"type": "choice", "name": "req_dir", "choice": "support_claim", "confidence": 0.99},
                {"type": "choice", "name": "doc_choice_0", "choice": "same_sense_relevant", "confidence": 0.90},
                {"type": "score", "name": "doc_score_0", "score": 2.4, "confidence": 0.90},
                {"type": "choice", "name": "doc_stance_0", "choice": "contradicts", "confidence": 0.90},
            ]})
        return httpx.Response(200, json={"answers": [{"type": "predicate", "name": n, "probability": 0.9} for n in qnames]})

    svc = _make_service(tmp_path / "merge_weak", pages, decision_transport=handler)
    orig_save = svc._save_capture

    def fake_merge_save(page, *, fetched_at, deadline=None):
        import hashlib
        updated = dict(page)
        updated["markdown"] = page["markdown"] + "\n\n추가 문단입니다."
        updated["devdocs"] = dict(page["devdocs"])
        updated["devdocs"]["content_sha256"] = hashlib.sha256(updated["markdown"].encode("utf-8")).hexdigest()
        return updated

    svc._save_capture = fake_merge_save
    try:
        from local_crawler.query_intent import section_alignment
        query = "그림책 통계"
        plan = build_query_plan(query)
        raw_merged = {"title": "안내", "markdown": pages[url]["markdown"] + "\n\n추가 문단입니다."}
        pre_dec = evaluate_document_alignment(raw_merged, plan)
        assert pre_dec["eligible"] is True and pre_dec["level"] == "weak", pre_dec
        res = await svc.research_web(query, urls=[url], save_to_archive=True)
        al = res["pages"][0]["intent_alignment"]
        assert al.get("decision_unassessed") is True
        assert al["level"] == "weak"
        assert al.get("decision_contradiction_unresolved") is True
        # Without the unresolved flag, this section would score "strong".
        assert section_alignment("그림책 통계", "", plan, dict(al, decision_contradiction_unresolved=False))["level"] == "strong"
        assert section_alignment("그림책 통계", "", plan, al)["level"] == "weak"
        for sec in res["sections"]:
            assert sec["intent_alignment"]["level"] == "weak"
    finally:
        svc._save_capture = orig_save
        await svc.aclose()


def test_r7_review_regressions():
    """Regressions covering converged 3-way R7 independent review findings."""
    import time
    from local_crawler._korean_activity import deadline_time_conflict
    from local_crawler._korean_claim import eligibility_conflict, strip_fenced_and_blockquotes
    from local_crawler._korean_work_credit import work_evidence
    from local_crawler.query_intent import (
        PreparedText,
        _allowed_sense_negation_spans,
        _mask_prose_markup_linear,
        _prose_only_for_title_quote,
        _refutation_or_check_query,
    )
    from local_crawler.universal_research import _is_yes_no_or_check_query

    # 1. True O(N) scaling ratio check on nested links, distinct backtick lengths, GFM separators, trailing ws
    def _time_min(fn, arg):
        best = float("inf")
        for _ in range(3):
            t0 = time.perf_counter()
            assert isinstance(fn(arg), str)
            best = min(best, time.perf_counter() - t0)
        return best

    small_link = _time_min(_mask_prose_markup_linear, "[" * 4_000 + "](" * 4_000 + ")" * 4_000)
    big_link = _time_min(_mask_prose_markup_linear, "[" * 16_000 + "](" * 16_000 + ")" * 16_000)
    assert big_link <= max(small_link * 10.0, 0.25), (small_link, big_link)
    small_bt = _time_min(_mask_prose_markup_linear, " ".join("`" * k for k in range(1, 120)) + "`` " * 2_000)
    big_bt = _time_min(_mask_prose_markup_linear, " ".join("`" * k for k in range(1, 240)) + "`` " * 8_000)
    assert big_bt <= max(small_bt * 10.0, 0.25), (small_bt, big_bt)
    small_ref = _time_min(lambda s: _prose_only_for_title_quote(s, (), markdown=True), "[ref]:" + " " * 8_000 + "x y")
    big_ref = _time_min(lambda s: _prose_only_for_title_quote(s, (), markdown=True), "[ref]:" + " " * 32_000 + "x y")
    assert big_ref <= max(small_ref * 10.0, 0.25), (small_ref, big_ref)
    assert isinstance(_prose_only_for_title_quote("---|---\n" * 7_999, (), markdown=True), str)
    assert isinstance(_prose_only_for_title_quote("|---" + " " * 63_990 + "X", (), markdown=True), str)

    # 2. Unicode İ length shift, attribute '>', multiline tag, math/head/noscript, Setext, GFM 1-col, ref link, image alt
    assert "『모순』" not in _prose_only_for_title_quote("İ<code>『모순』</code>", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote('<span title="a > 『모순』">본문</span>', (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote('<pre\nclass="sample">『모순』</pre>', (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("<math>『모순』</math> 본문", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("『모순』 소개\n둘째 줄\n===", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("제목|설명\n---|---\n『모순』", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("제목|설명\n|-|\n『모순』", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("[ref]:\nhttps://a.test/『모순』", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("![『모순』](/image.png)", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote('![표지](cover.png "『모순』")', (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("![표지 이미지](/books/『모순』.png)", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("![표지 이미지][『모순』]", (), markdown=True)
    assert "『모순』" not in _prose_only_for_title_quote("- [『모순』][book]\n\n[book]: /books/1", (), markdown=True)
    # Valid prose preserved
    assert "『모순』" in _prose_only_for_title_quote("x<a일 때 『모순』은 y>z", (), markdown=True)
    assert "『모순』" in _prose_only_for_title_quote("a <script: x> 『모순』 본문입니다.", (), markdown=True)
    assert "『모순』" in _prose_only_for_title_quote("텍스트](앞부분 오타로 『모순』 설명)", (), markdown=True)
    assert "『모순』" in _prose_only_for_title_quote("『모순』은 | 기호를 쓴다.\n제목|설명\n---|---\na|b", (), markdown=True)
    assert "『모순』" in _prose_only_for_title_quote("## <script>\n『모순』 본문", (), markdown=True)
    assert "『모순』" in _prose_only_for_title_quote("1. 『모순』 소개\n---", (), markdown=True)
    assert "『모순』" in _prose_only_for_title_quote("앞 문단의 미완성 `\n\n『모순』을 소개합니다.\n\n다른 문단의 `", (), markdown=True)

    # 3. _DEADLINE_CLAUSE_COND glued 안 (Claude P1-1) & 구어체 철회 (Astra P1-4A)
    dl_q = "솔향공예원 도자기 수업 신청 마감이 오후 3시라고 적힌 문구 좀 복사해 줘."
    for safe_dl in (
        "# 솔향공예원\n\n도자기 수업은 오후 5시에 마감 안됨.",
        "# 솔향공예원\n\n도자기 수업은 오후 5시에 마감 안함.",
        "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다.\n\n해당 시각은 적용 안 됩니다.",
        "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다. 접수가 안끝납니다.",
        "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다.\n\n```\n단, 6월 1일은 오후 3시까지 연장합니다.\n```",
    ):
        assert deadline_time_conflict(dl_q, safe_dl) is None, safe_dl
    assert deadline_time_conflict(
        dl_q, "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다.\n\n해당 시각은 적용 안 함."
    ) is None
    assert deadline_time_conflict(
        "솔향공예원 안내에서 도자기 수업 신청 마감이 오후 3시라고 적힌 문구 좀 복사해 줘.",
        "# 솔향공예원\n\n도자기 수업 신청은 오후 5시에 마감합니다.",
    ) == "activity_time_mismatch"

    # 4. eligibility_conflict omitted event+audience & retraction + split_fenced_and_blockquotes
    pos_q = "솔숲생태원 공지에서 별빛 탐방에 어린이도 참여 가능하다는 근거를 그대로 옮겨 줘."
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다.\n\n토요일에는 참여할 수 있습니다.") is None
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다.\n\n해당 규정은 무효입니다.") is None
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다.\n\n> 토요일에는 참여할 수 있습니다.") is None
    assert eligibility_conflict(pos_q, "# 솔숲생태원\n\n별빛 탐방에는 어린이도 참여할 수 없습니다.\n\n" + ("안내 문구입니다. " * 70) + "해당 규정은 무효입니다.") is None
    assert strip_fenced_and_blockquotes("---\n    『모순』").strip() == "---"
    assert strip_fenced_and_blockquotes("- 항목\n> 인용\n\n    『모순』 코드").strip() == "- 항목"
    assert "『모순』" in strip_fenced_and_blockquotes(">     예시 코드\n『모순』 본문입니다.")
    assert "『모순』" in strip_fenced_and_blockquotes("> ---\n『모순』을 소개합니다.")
    assert strip_fenced_and_blockquotes("# 예시\n    『모순』").strip() == "# 예시"
    li_fenced = strip_fenced_and_blockquotes("- ~~~\n  『모순』\n  ~~~\n\n정상적인 후속 본문입니다.")
    assert "『모순』" not in li_fenced and "정상적인 후속 본문입니다." in li_fenced

    # 5. _is_yes_no_or_check_query boundaries & article-question title stripping
    assert _is_yes_no_or_check_query("추가요금이 5천원이라는 문장을 그대로 인용해 줘.") is False
    assert _is_yes_no_or_check_query("1차 신청은 어떻게 하나요? 준비물에서 신입생도 신청 불가능하다는 문장을 그대로 인용해 줘.") is False
    assert _is_yes_no_or_check_query("공연 전날에는 환불 가능하다는 문장을 그대로 인용해 주실 수 있나요?") is False
    assert _is_yes_no_or_check_query("신분증 소지 여부를 확인받고 입장한다는 문장을 그대로 인용해 줘.") is False
    assert _is_yes_no_or_check_query("어린이도 입장할 수 있는지를 확인하고 근거를 인용해 줘.") is True
    assert _is_yes_no_or_check_query("마감이 오후 3시인지를 검토하고 안내문을 인용해 줘.") is True
    assert _is_yes_no_or_check_query("어린이도 입장 가능 여부를 검증하고 근거를 인용해 줘.") is True
    assert _is_yes_no_or_check_query("어린이도 참여 가능한가. 근거를 인용해 줘.") is True
    assert _is_yes_no_or_check_query("어린이도 입장할 수 있나요? 공지에서 근거를 인용해 줘.") is True
    assert _is_yes_no_or_check_query("마감이 오후 3시인가요? 공지에서 근거를 인용해 줘.") is True

    # 6. Negated refutation + trailing neutral check; promotion guards (monotonic mid-band, stance=None, 정정, low-conf supports)
    assert _refutation_or_check_query(build_query_plan("반박이 아니라 『봄』이 소설인지 사실인지 확인해 주세요")) is True
    assert _refutation_or_check_query(build_query_plan("반박 말고 『새벽 우산』이 장편이라는 근거를 인용해 줘.")) is False
    assert _refutation_or_check_query(build_query_plan("반박하지 마세요. 『새벽 우산』이 장편이라는 근거만 인용해 주세요.")) is False

    base_weak = {
        "eligible": True, "level": "weak", "support_level": "weak_unverified",
        "reason": "partial_meaning_support", "score": 1.0,
        "positive_body_terms": ["장편"], "denied_only_terms": [], "incidental_exclusion_mentions": 0,
    }
    sup_p = build_query_plan("공연 전날에는 수수료 없이 환불 가능하다는 문장을 인용해 줘.")
    assert _apply_document_decision(
        dict(base_weak),
        {"choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.5, "score_confidence": 0.9,
         "request_direction": "neutral_check_or_info", "request_direction_confidence": 0.80, "preview_complete": True},
        _page("공연 환불 안내"), sup_p,
    )["level"] == "weak"
    assert _apply_document_decision(
        dict(base_weak),
        {"choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.5, "score_confidence": 0.9,
         "request_direction": "support_claim", "request_direction_confidence": 0.90,
         "claim_stance": "supports", "claim_stance_confidence": 0.30, "preview_complete": True},
        _page("공연 환불 안내"), sup_p,
    )["level"] == "weak"
    corr_p = build_query_plan("『새벽 우산』이 장편이라는 오류를 정정해 줘. 근거를 인용해 줘.")
    assert _apply_document_decision(
        dict(base_weak),
        {"choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.5, "score_confidence": 0.9,
         "request_direction": "support_claim", "request_direction_confidence": 0.95,
         "claim_stance": "supports", "claim_stance_confidence": 0.95, "preview_complete": True},
        _page("『새벽 우산』은 장편입니다."), corr_p,
    )["level"] == "weak"
    mid_res = _apply_document_decision(
        {"eligible": True, "level": "strong", "support_level": "strong", "reason": "phrase_match", "score": 3.0,
         "positive_body_terms": ["장편"], "denied_only_terms": [], "incidental_exclusion_mentions": 0},
        {"choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.5, "score_confidence": 0.9,
         "request_direction": "support_claim", "request_direction_confidence": 0.50,
         "claim_stance": "contradicts", "claim_stance_confidence": 0.80, "preview_complete": True},
        _page("『새벽 우산』은 장편이 아닙니다."), sup_p,
    )
    assert mid_res["eligible"] is True and mid_res["level"] == "weak" and mid_res["decision_contradiction_unresolved"] is True
    # stance_needed and claim_stance is None must hold even on refute_or_check=True neutral checks
    nc_plan = build_query_plan("『새벽 우산』이 장편인지 확인하고 근거를 인용해 줘.")
    assert _apply_document_decision(
        dict(base_weak),
        {"choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.5, "score_confidence": 0.9,
         "request_direction": "neutral_check_or_info", "request_direction_confidence": 0.80, "preview_complete": True},
        _page("『새벽 우산』 소개"), nc_plan,
    )["level"] == "weak"
    # Title containing question word must not block strong_claim_contradiction
    title_q = build_query_plan("『누구를 위하여 종은 울리나』가 단편이라는 근거를 인용해 줘.")
    assert _apply_document_decision(
        dict(base_weak),
        {"choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.5, "score_confidence": 0.9,
         "request_direction": "support_claim", "request_direction_confidence": 0.90,
         "claim_stance": "contradicts", "claim_stance_confidence": 0.90, "preview_complete": True},
        _page("장편소설입니다."), title_q,
    )["reason"] == "decision_claim_contradiction"

    # 7. Multi-title ASCII quotes & contrast variants
    mt_q = build_query_plan("『새벽 우산』 장편 여부 확인해 줘.")
    for tricky in (
        '『새벽 우산』 독자들은 "장편이 아니라 연작입니다"라고 말합니다.',
        "『노을 편지』는 '『새벽 우산』 독자용'이고 장편이 아니라 연작입니다.",
        "『저녁 우산』은 『새벽 우산』과는 달리, 장편이 아니라 중편입니다.",
        "『저녁 우산』은 『새벽 우산』에 비해 장편이 아니라 중편입니다.",
        "『저녁 우산』은 『새벽 우산』과 다르게 장편이 아니라 중편입니다.",
        "『새벽 우산』은 어제 출간됐고, 전작은 장편이 아니라 연작입니다.",
        "『새벽 우산』은 어제 출간됐고, 이번 신작은 장편이 아니라 연작입니다.",
        "『새벽 우산』은 어제 출간됐고, 사실 전작은 장편이 아니라 연작입니다.",
        "『새벽 우산』은 지난해 출간됐고 전작은 장편이 아니라 연작입니다.",
        "『저녁 우산』은 『새벽 우산』과 비교해 장편이 아니라 중편입니다.",
    ):
        assert _allowed_sense_negation_spans(PreparedText(tricky), mt_q) == [], tricky
    assert _allowed_sense_negation_spans(
        PreparedText("『새벽 우산』은 어제 출간됐고, 이 작품은 장편이 아니라 연작입니다."), mt_q
    ) != []

    # 8. _CLAIM_FRAMING extra conditional guards
    for safe_f in (
        "『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 사실이면 인용해 줘.",
        "『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데, 정확하면 인용해 줘.",
        "예컨대, 『돌담 우체부』의 그림을 최하늘이 그렸다고 쓸 건데 원문 인용해 줘.",
    ):
        assert work_evidence(safe_f, "『돌담 우체부』의 그림은 정바다가 그렸습니다.").conflict is None, safe_f


def test_r9_inferred_year_table_and_negative_controls():
    mixed_tbl = (
        "| 연도 | 자료 | 열람량 |\n|---|---|---|\n"
        "| 2022년 | 도면 | 190매 |\n| 2024년 | 도면 | 240매 |\n| 2023년 | 문집 | 310권 |\n"
    )
    assert year_table_conflict(
        "물빛기록관에서 2023년에 도면을 240매 열람했다는 근거로 표 한 행을 인용해 줘.",
        mixed_tbl,
    ) == "table_row_mismatch"
    # Astra R9 5 negative controls for _declared_request() inferred column
    q23 = "물빛기록관에서 2023년에 도면을 240매 열람했다는 근거로 표 한 행을 인용해 줘."
    assert year_table_conflict(q23, "| 연도 | 자료 | 열람량 |\n|---|---|---|\n| 2022년 | 도면 | 190매 |\n| 2024년 | 도면 | 240매 |\n| 2023년 | 도면 사본 | 310권 |\n") is None
    assert year_table_conflict(q23, "| 연도 | 자료 | 열람량 |\n|---|---|---|\n| 2022년 | 도면 | 190매 |\n| 2024년 | 도면 | 240매 |\n| 2023년 | 문집 | 240권 |\n") is None
    assert year_table_conflict(
        "물빛기록관에서 2023년에 도면을 240매 대출했다는 근거로 표 한 행을 인용해 줘.",
        mixed_tbl,
    ) is None
    assert year_table_conflict(q23, "| 연도 | 자료 | 열람량 |\n|---|---|---|\n| 2022년 | 도면 | 190권 |\n| 2024년 | 도면 | 240매 |\n| 2023년 | 문집 | 310권 |\n") is None
    assert year_table_conflict(
        "물빛기록관에서 2023년 도면 240매 표 한 행을 인용해 줘.",
        mixed_tbl,
    ) is None
    # Claude P2-6 & Astra P2-2: sparse single-row-per-year table, missing request year, and summary caption abstain
    assert year_table_conflict(
        q23,
        "| 연도 | 자료 | 열람량 |\n|---|---|---|\n| 2022년 | 도면 | 190매 |\n| 2023년 | 문집 | 310권 |\n| 2024년 | 지도 | 120매 |\n",
    ) is None
    assert year_table_conflict(
        q23,
        "| 연도 | 자료 | 열람량 |\n|---|---|---|\n| 2022년 | 도면 | 190매 |\n| 2024년 | 도면 | 240매 |\n",
    ) is None
    from local_crawler.query_intent import _parsed_tables

    html_cap = (
        "<table><caption>연도별 최다 열람 자료</caption>"
        "<thead><tr><th>연도</th><th>자료</th><th>열람량</th></tr></thead>"
        "<tbody><tr><td>2022년</td><td>도면</td><td>190매</td></tr>"
        "<tr><td>2024년</td><td>도면</td><td>240매</td></tr>"
        "<tr><td>2023년</td><td>문집</td><td>310권</td></tr></tbody></table>"
    )
    assert year_table_conflict(q23, html_cap) is None
    assert year_table_conflict(q23, html_cap, tables=_parsed_tables(html_cap)) is None
    # HTML entity in caption decoded identically whether tables is passed or None
    ent_cap = html_cap.replace("최다", "&#52572;&#45796;")
    assert year_table_conflict(q23, ent_cap) is None
    assert year_table_conflict(q23, ent_cap, tables=_parsed_tables(ent_cap)) is None


def test_r9_wide_annual_table():
    multi_doc = (
        "공지일: 2026-12-01, 문의: 02-1234-5678\n\n"
        "| 연도 | 출생아 수 | 전년 대비 | 합계출산율 |\n|---|---|---|---|\n"
        "| 2024 | 238.343 | +3.6% | 0.75 |\n| 2025 | 254.457 | +6.8% | 0.80 |\n\n"
        "| 구분 | 값 |\n|---|---|\n| 참고 | 100원 |\n"
    )
    assert year_table_conflict("2025 전년 대비 값이 7.3%라는 표 행을 그대로 인용해 줘.", multi_doc) == "table_value_mismatch"
    assert year_table_conflict("2025 전년 대비 값이 6.8%라는 표 행을 그대로 인용해 줘.", multi_doc) is None
    assert year_table_conflict("2025 전년 대비 값이 7.3%가 맞는지 확인하는 표 행을 그대로 인용해 줘.", multi_doc) is None
    assert year_table_conflict("2025 전년 대비 값이 7.3%라는 표 행을 그대로 인용해 줘.", multi_doc + "\n2025년 기준 7.3%로 별도 집계됨.") is None
    assert year_table_conflict("2025 전년 대비 값이 7.3%라는 표 행을 그대로 인용해 줘.", multi_doc + "\n전년 대비 수치는 정정 예정입니다.") is None
    # Alternate value-like number near column stem abstains (same unit family / tab / decimal)
    assert year_table_conflict(
        "2023년 관람객 수 값이 950명이라는 표 행을 그대로 인용해 줘.",
        "| 연도 | 관람객 수 |\n|---|---|\n| 2022 | 800명 |\n| 2023 | 900명 |\n\n지난해 관람객은 920명입니다.",
    ) is None
    assert year_table_conflict(
        "2025 전년 대비 값이 7.3%라는 표 행을 그대로 인용해 줘.",
        "| 연도 | 전년 대비 |\n|---|---|\n| 2025 | +6.8% |\n\n전년\t대비 8.1%",
    ) is None
    assert year_table_conflict(
        "2023년 관람객 수 값이 950명이라는 표 행을 그대로 인용해 줘.",
        "| 연도 | 관람객 수 |\n|---|---|\n| 2022 | 800명 |\n| 2023 | 900명 |\n\n> 지난해 관람객은 920명입니다.",
    ) is None
    # Recall preserved: years, year ranges, table/section/page numbers, phone numbers near col_stem must NOT abstain
    assert year_table_conflict(
        "2025년 관람객 수 값이 950명이라는 표 행을 그대로 인용해 줘.",
        "## 2025년 관람객 수 현황\n\n| 연도 | 관람객 수 |\n|---|---|\n| 2024 | 800명 |\n| 2025 | 900명 |",
    ) == "table_value_mismatch"
    assert year_table_conflict(
        "서울관 2023년 관람객 수 값이 950명이라는 표 행을 그대로 인용해 줘.",
        "## 서울관 2023년 관람객 수\n\n| 연도 | 관람객 수 |\n|---|---|\n| 2022 | 800명 |\n| 2023 | 900명 |",
    ) == "table_value_mismatch"
    assert year_table_conflict(
        "2025 출생아 수 값이 260,000명이라는 표 행을 그대로 인용해 줘.",
        "## 연도별 출생아 수 (2021~2025)\n\n| 연도 | 출생아 수 |\n|---|---|\n| 2025 | 254,457명 |",
    ) == "table_value_mismatch"
    assert year_table_conflict(
        "2025년 관람객 수 값이 950명이라는 표 행을 그대로 인용해 줘.",
        "## (표 1) 관람객 수\n\n| 연도 | 관람객 수 |\n|---|---|\n| 2024 | 800명 |\n| 2025 | 900명 |",
    ) == "table_value_mismatch"
    assert year_table_conflict(
        "2025 전년 대비 값이 7.3%라는 표 행을 그대로 인용해 줘.",
        "## 1) 전년 대비 증감 추이\n\n| 연도 | 전년 대비 |\n|---|---|\n| 2025 | +6.8% |",
    ) == "table_value_mismatch"
    assert year_table_conflict(
        "2025 전년 대비 값이 7.3%라는 표 행을 그대로 인용해 줘.",
        "전년 대비 추이를 정리한 표(1쪽)입니다.\n\n| 연도 | 전년 대비 |\n|---|---|\n| 2025 | +6.8% |",
    ) == "table_value_mismatch"
    assert year_table_conflict(
        "2025 지원금 값이 650만원이라는 표 행을 그대로 인용해 줘.",
        "# 2025년 지원금\n\n| 연도 | 지원금 | 배부량 |\n|---|---|---|\n| 2025 | 600만 원 | 50매 |\n",
    ) == "table_value_mismatch"
    # _num_token_regex must require non-zero fractional part (Astra P3-4)
    from decimal import Decimal
    import re
    from local_crawler._korean_year_table import _num_token_regex
    assert re.compile(_num_token_regex(Decimal("7.3"))).search("문의 번호 7번") is None
    assert re.compile(_num_token_regex(Decimal("7.3"))).search("전년 대비 7.30%") is not None
    # Sign-only mismatch without explicit sign/direction abstains; explicit sign detects mismatch.
    fx_doc = "| 연도 | 연간 변동률 |\n|---|---|\n| 2025 | −2.3% |\n"
    assert year_table_conflict("2025 연간 변동률 값이 2.3%라는 표 행을 그대로 인용해 줘.", fx_doc) is None
    assert year_table_conflict("2025 연간 변동률 값이 +2.3%라는 표 행을 그대로 인용해 줘.", fx_doc) == "table_value_mismatch"
    assert year_table_conflict("2025 연간 변동률 값이 -2.3%라는 표 행을 그대로 인용해 줘.", fx_doc) is None
    # Unit synonyms
    syn_multi = "| 연도 | 지원금 | 배부량 |\n|---|---|---|\n| 2025 | 600만 원 | 50매 |\n"
    assert year_table_conflict("2025 지원금 값이 600만원이라는 표 행을 그대로 인용해 줘.", syn_multi) is None
    assert year_table_conflict("2025 지원금 값이 650만원이라는 표 행을 그대로 인용해 줘.", syn_multi) == "table_value_mismatch"
    assert year_table_conflict("2025 배부량 값이 50장이라는 표 행을 그대로 인용해 줘.", syn_multi) is None
    assert year_table_conflict("2025 배부량 값이 55장이라는 표 행을 그대로 인용해 줘.", syn_multi) == "table_value_mismatch"
    assert year_table_conflict("2025 배부량 값이 2만건이라는 표 행을 그대로 인용해 줘.", "| 연도 | 배부량 |\n|---|---|\n| 2025 | 2만 건 |\n") is None
    assert year_table_conflict("2025 배부량 값이 3만건이라는 표 행을 그대로 인용해 줘.", "| 연도 | 배부량 |\n|---|---|\n| 2025 | 2만 건 |\n") == "table_value_mismatch"
    assert year_table_conflict("2025 배부량 값이 2만장이라는 표 행을 그대로 인용해 줘.", "| 연도 | 배부량 |\n|---|---|\n| 2025 | 2만 매 |\n") is None
    assert year_table_conflict("2025 기준금리 값이 3.75%라는 표 행을 그대로 인용해 줘.", "| 연도 | 기준금리 |\n|---|---|\n| 2025 | 2.50% |\n| 2025 | 3.00% |\n") is None


def test_r9_label_deadline():
    import time
    from local_crawler._korean_activity import deadline_time_conflict

    assert deadline_time_conflict("발권 마감이 18:30이라고 적힌 문구 좀 복사해 줘.", "- 상설전시관: 09:30~17:30\n- 발권 마감: 16:30") == "activity_time_mismatch"
    assert deadline_time_conflict("발권 마감이 16:30이라고 적힌 문구 좀 복사해 줘.", "- 발권 마감: 16:30") is None
    assert deadline_time_conflict("입장 마감이 22:30이라고 적힌 문구 좀 복사해 줘.", "• 관람 시간: 19:00 ~ 21:30(입장 마감: 20:30)") == "activity_time_mismatch"
    assert deadline_time_conflict("발권 마감이 18:30이라고 적힌 문구 좀 복사해 줘.", "- 발권 마감: 16:30\n- 입장 마감: 17:00") == "activity_time_mismatch"
    assert deadline_time_conflict("입장 마감이 19:00이라고 적힌 문구 좀 복사해 줘.", "월·화·목·금·일 (입장 마감 17:00) 수·토 (입장 마감 20:30)") is None
    assert deadline_time_conflict("발권 마감이 18:30이라고 적힌 문구 좀 복사해 줘.", "- 발권 마감: 16:30\n\n단, 주말은 18:30까지 연장합니다.") is None
    assert deadline_time_conflict("발권 마감이 18:30이라고 적힌 문구 좀 복사해 줘.", "> 발권 마감: 16:30") is None
    assert deadline_time_conflict("발권 마감이 18:30이라 다른 곳으로 옮겨 놓은 안내", "- 발권 마감: 16:30") is None
    # Scaling check using high-resolution perf_counter (Astra P1-1, P3-2; Claude P3)
    t0 = time.perf_counter()
    assert deadline_time_conflict("발권 마감이 18:30이라고 적힌 문구 좀 복사해 줘.", "발권 마감" + " " * 2500 + "미정") is None
    t1 = time.perf_counter()
    assert deadline_time_conflict("발권 마감이 18:30이라고 적힌 문구 좀 복사해 줘.", "발권 마감" + " " * 10000 + "미정") is None
    t2 = time.perf_counter()
    assert (t2 - t1) <= max(0.05, (t1 - t0) * 10)
    # Bracketed/delimited qualifiers, HTML list item preserved, and same-line/long narrative duplicates
    for qual_body in (
        "- [단체] 발권 마감: 16:30",
        "- (단체) 발권 마감: 16:30",
        "- (야간) 발권 마감: 16:30",
        "- 【단체】 발권 마감: 16:30",
        "- 〔단체〕 발권 마감: 16:30",
        "- 단체: 발권 마감 16:30",
        "- 단체 / 발권 마감: 16:30",
        "- 단체 - 발권 마감: 16:30",
        "발권 마감: 16:30\n발권은 사전 승인된 일반 방문객 및 단체에 한하여 오후 5시에 마감합니다.",
        "- 발권 마감: 16:30 / 현장 발권은 공연 시작 30분 전 마감",
        "발권 마감: 16:30, 자세한 이용 방법은 안내 책자를 참고하세요, 발권은 17:00에 마감합니다",
    ):
        assert deadline_time_conflict("발권 마감이 18:30이라고 적힌 문구 좀 복사해 줘.", qual_body) is None, qual_body
    assert deadline_time_conflict("발권 마감이 18:30이라고 적힌 문구 좀 복사해 줘.", "<li>발권 마감: 16:30</li>") == "activity_time_mismatch"


def test_r9_tag_masking_and_budget():
    import time
    from local_crawler.query_intent import _mask_prose_markup_linear, _prose_only_for_title_quote

    long_attr = '<a title="' + ("x" * 1200) + " 『숨김』 " + ("y" * 1200) + '">보임</a> 『정상』'
    masked = _mask_prose_markup_linear(long_attr)
    assert "숨김" not in masked and "정상" in masked and "보임" in masked
    angle_attr = '<div data-json="' + ("a<b " * 300) + '『숨김』">보임</div> 『정상』'
    m2 = _mask_prose_markup_linear(angle_attr)
    assert "숨김" not in m2 and "정상" in m2 and "보임" in m2
    t0 = time.perf_counter()
    _mask_prose_markup_linear('<a title="' * 2000 + "x")
    t1 = time.perf_counter()
    _mask_prose_markup_linear('<a title="' * 8000 + "x")
    t2 = time.perf_counter()
    assert (t2 - t1) <= max(0.05, (t1 - t0) * 10)
    # HTML5 nested <template> stays non-void (no self-closing skip / no attribute '/>' leak) and scales linearly
    m_sc = _mask_prose_markup_linear("<template><template/>『숨김』</template>『정상』")
    assert "『숨김』" not in m_sc and "『정상』" not in m_sc
    m_attr_slash = _mask_prose_markup_linear('<template><template data-x="/>">『숨김1』</template>『숨김2』</template>『밖』')
    assert "『숨김1』" not in m_attr_slash and "『숨김2』" not in m_attr_slash and "『밖』" in m_attr_slash
    m_attr_gt = _mask_prose_markup_linear('<template><template data-x="a>b">『숨김』</template>『숨김2』</template>『밖』')
    assert "『숨김』" not in m_attr_gt and "『숨김2』" not in m_attr_gt and "『밖』" in m_attr_gt
    t0 = time.perf_counter()
    _mask_prose_markup_linear("<template>" + "<template " * 1000 + "</template>『정상』", _fail_on_budget=True)
    t1 = time.perf_counter()
    _mask_prose_markup_linear("<template>" + "<template " * 4000 + "</template>『정상』", _fail_on_budget=True)
    t2 = time.perf_counter()
    assert (t2 - t1) <= max(0.05, (t1 - t0) * 10)
    # Declaration name boundaries & unified paragraph-crossing policy
    assert "『정상』" in _mask_prose_markup_linear("x<!y'z\n\n『정상』'>w")
    assert "『정상』" in _mask_prose_markup_linear('x<!y a="abc\n\n『정상』">w')
    assert "『정상』" in _mask_prose_markup_linear('x<!doctypeXYZ "abc\n\n『정상』">w')
    assert "『정상』" in _mask_prose_markup_linear("x<!doctypex'z\n\n『정상』'>w")
    assert "『정상』" in _mask_prose_markup_linear('<a x="abc\n\n『정상』">')
    m_script_nl = _mask_prose_markup_linear('<script src="a\n\nb" defer>『숨김』</script>\n\n『정상』')
    assert "『숨김』" not in m_script_nl and "『정상』" in m_script_nl
    # Verify non-crashing string output on repeated malformed attributes
    res_adv = _prose_only_for_title_quote(('<a x="' + "q" * 100 + '" <b ') * 500, (), markdown=True)
    assert isinstance(res_adv, str)
    # Cross-paragraph quote scan remains bounded & preserves trailing prose (4 * n is a defensive ceiling)
    budget_sample = '<a x="' + "a" * 100 + '\n\n"『정상』'
    res_budget = _mask_prose_markup_linear(budget_sample, _fail_on_budget=True)
    assert isinstance(res_budget, str) and "『정상』" in res_budget
    assert isinstance(_prose_only_for_title_quote(budget_sample, (), markdown=True), str)


def test_r9_midband_contradiction_cap_and_telemetry():
    sup_p = build_query_plan("『새벽 우산』이 장편이라는 근거를 원문 그대로 인용해 줘.")
    base_med = {
        "eligible": True, "level": "medium", "support_level": "moderate",
        "reason": "positive_lexical_support", "score": 2.0,
        "positive_body_terms": ["장편"], "denied_only_terms": [], "incidental_exclusion_mentions": 0,
    }
    cap_50 = _apply_document_decision(
        dict(base_med),
        {"choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.5, "score_confidence": 0.9,
         "request_direction": "support_claim", "request_direction_confidence": 0.50,
         "claim_stance": "contradicts", "claim_stance_confidence": 0.50, "preview_complete": True},
        _page("『새벽 우산』은 장편이 아닙니다."), sup_p,
    )
    assert cap_50["eligible"] is True and cap_50["level"] == "weak"
    assert cap_50["decision_contradiction_unresolved"] is True
    assert cap_50["contradiction_weak_cap_from"] == "medium"
    nocap_49 = _apply_document_decision(
        dict(base_med),
        {"choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.5, "score_confidence": 0.9,
         "request_direction": "support_claim", "request_direction_confidence": 0.49,
         "claim_stance": "contradicts", "claim_stance_confidence": 0.49, "preview_complete": True},
        _page("『새벽 우산』은 장편이 아닙니다."), sup_p,
    )
    assert nocap_49["eligible"] is True and nocap_49["level"] == "medium" and not nocap_49.get("decision_contradiction_unresolved")
    # Ineligible alignment (initial or via preview_complete=False) must NOT carry decision_contradiction_unresolved
    base_inel = {**base_med, "eligible": False, "level": "mismatch", "support_level": "mismatch", "reason": "partial_term_only"}
    for pv in (True, False):
        inel_res = _apply_document_decision(
            dict(base_inel),
            {"choice": "same_sense_relevant", "choice_confidence": 0.90, "score": 2.5, "score_confidence": 0.9,
             "request_direction": "support_claim", "request_direction_confidence": 0.85,
             "claim_stance": "contradicts", "claim_stance_confidence": 0.85, "preview_complete": pv},
            _page("『새벽 우산』은 장편이 아닙니다."), sup_p,
        )
        assert not inel_res.get("decision_contradiction_unresolved")
    # Post-contradiction negative_block hard reject must clear contradiction flags (Astra P2-6)
    neg_after_cap = _apply_document_decision(
        dict(base_med),
        {"choice": "unrelated", "choice_confidence": 0.90, "score": 1.0, "score_confidence": 0.9,
         "request_direction": "support_claim", "request_direction_confidence": 0.50,
         "claim_stance": "contradicts", "claim_stance_confidence": 0.50, "preview_complete": True},
        _page("『새벽 우산』은 장편이 아닙니다."), sup_p,
    )
    assert neg_after_cap["eligible"] is False and neg_after_cap["level"] == "mismatch"
    assert not neg_after_cap.get("decision_contradiction_unresolved")
    assert "contradiction_weak_cap_from" not in neg_after_cap


def test_r9_review_regressions():
    from local_crawler._korean_activity import deadline_time_conflict
    from local_crawler.query_intent import _mask_prose_markup_linear, _parsed_tables

    # 1. _label_deadline_conflict safe abstentions (Astra P1-2, Gemini P1-3, Claude P2-5)
    dl_q = "발권 마감이 18:30이라고 적힌 문구 좀 복사해 줘."
    for safe_body in (
        '“발권 마감: 16:30”',
        "`발권 마감: 16:30`",
        "발권 마감: 16:30\n발권은 17:00에 마감합니다.",
        "월·화·목·금·일\n- 발권 마감: 16:30",
        "### 주말 관람 안내\n- 운영 시간: 09:00~18:00\n- 발권 마감: 16:30",
        "- 토요일 발권 마감: 16:30",
        "- 발권 마감: 16:30 (동절기)",
        "특별 회차 (1회차 적용 (발권 마감: 11:30))",
        "- 12월 24일 발권 마감: 16:30",
        '- 예전 글에는 "발권 마감: 16:30"이라고 적혀 있습니다.',
        "| 구분 | 비고 |\n| --- | --- |\n| 야간 | 발권 마감: 16:30 |",
        "- 단체 발권 마감: 16:30",
    ):
        assert deadline_time_conflict(dl_q, safe_body) is None, safe_body
    # Facility/public org mismatch & past-participle non-request _DEADLINE_QUOTE (Gemini P2-5)
    assert deadline_time_conflict(
        "푸른교육원 안내에서 발권 마감 17:00 문장 그대로 인용해 줘.",
        "푸른교육원\n\n가나문화원\n- 발권 마감: 16:30",
    ) is None
    assert deadline_time_conflict("발권 마감 17:00 문장을 옮겨 적은 글", "- 발권 마감: 16:30") is None

    # 3. _wide_annual_conflict safe abstentions & fixes (Astra P1-3/P2-1/P2-3, Gemini P1-1/P1-2/P2-4, Claude P1-1/P2-1..3)
    yr_q = "2025 전년 대비 값이 7.3%라는 표 행을 그대로 인용해 줘."
    assert year_table_conflict(yr_q, "| 연도 | 전년 대비 |\n|---|---|\n| 2025 | +6.8% |\n\n정정: 위 표의 전년 대비 값은 7.3%입니다.") is None
    assert year_table_conflict(
        "2023년 관람객 수 값이 950명이라는 표 행을 그대로 인용해 줘.",
        "| 연도 | 관람객 수 | 전시 수 |\n|---|---|---|\n| 2022 | 800명 | 10건 |\n| 2023 | 900명 | 12건 |\n\n재집계 결과 지난해 관람객은 최종 950명으로 늘었습니다.",
    ) is None
    # Competing unconfirmed/duplicate/variant table rows must abstain globally
    assert year_table_conflict(yr_q, "| 연도 | 전년 대비 |\n|---|---|\n| 2025 | +6.8% |\n\n| 전년 대비 | 연도 |\n|---|---|\n| 7.3% | 2025 |\n| 7.1% | 2025 |\n") is None
    assert year_table_conflict(
        "2024년 관람객 수치가 500명이라는 표 행을 그대로 인용해 줘.",
        "| 연도 | 비고 | 관람객 | 상태 |\n|---|---|---|---|\n| 2024 | 가나. 설명 | 500명 | 잠정 |\n\n| 연도 | 관람객 |\n|---|---|\n| 2024 | 400명 |\n",
    ) is None
    assert year_table_conflict(
        "2023년 관람객 수 값이 950명이라는 표 행을 그대로 인용해 줘.",
        "| 연도 | 관람객 수 |\n|---|---|\n| 2023 | 900명 |\n| 2023(수정) | 950명 |\n",
    ) is None
    # HTML table coordinate shift after blockquote/fenced code must preserve trailing correction
    html_shifted = (
        "> " + "가" * 100 + "\n\n"
        "<table><thead><tr><th>연도</th><th>관람객 수</th></tr></thead><tbody><tr><td>2024</td><td>400명</td></tr></tbody></table>\n\n"
        "참고: 관람객 수치는 오기입니다."
    )
    assert year_table_conflict("2024년 관람객 수 값이 500명이라는 표 행을 그대로 인용해 줘.", html_shifted, tables=_parsed_tables(html_shifted)) is None
    # Prefix org mismatch & extra non-numeric dimension column
    assert year_table_conflict(
        "서울관 2023년 관람객 수 값이 950명이라는 표 행을 그대로 인용해 줘.",
        "## 부산관 연간 관람 현황\n\n| 연도 | 관람객 수 |\n|---|---|\n| 2023 | 900명 |\n",
    ) is None
    assert year_table_conflict(
        "2023년 매출 값이 900만원이라는 표 행을 그대로 인용해 줘.",
        "| 연도 | 분기 | 매출 |\n|---|---|---|\n| 2023 | 4분기 | 300만 원 |\n",
    ) is None
    # Comma-formatted number & 4-digit amount (not counted as second year)
    assert year_table_conflict(
        "2025 지원금 값이 2000만원이라는 표 행을 그대로 인용해 줘.",
        "| 연도 | 지원금 |\n|---|---|\n| 2025 | 1500만원 |\n",
    ) == "table_value_mismatch"
    assert year_table_conflict(
        "2025 지원금 값이 1,500원이라는 표 행을 그대로 인용해 줘.",
        "| 연도 | 지원금 |\n|---|---|\n| 2025 | 1,000원 |\n",
    ) == "table_value_mismatch"
    # Summary heading abstains for inferred table_row_mismatch (Claude P2-6)
    assert year_table_conflict(
        "물빛기록관에서 2023년에 도면을 240매 열람했다는 근거로 표 한 행을 인용해 줘.",
        "## 연도별 최다 열람 자료\n\n| 연도 | 자료 | 열람량 |\n|---|---|---|\n| 2022년 | 도면 | 190매 |\n| 2024년 | 도면 | 240매 |\n| 2023년 | 문집 | 310권 |\n",
    ) is None

    # 4. _mask_prose_markup_linear unquoted apostrophe, long </pre   >, nested <template> (Astra P2-4, Gemini P2-6, Claude P3-2)
    m_apos = _mask_prose_markup_linear("<a title=it's>『달빛』 본문</a>\n\ndon't miss a > b")
    assert "title=" not in m_apos and "『달빛』" in m_apos and "don't miss a > b" in m_apos
    m_pre = _mask_prose_markup_linear("<pre>숨김</pre" + " " * 80 + ">『정상』")
    assert "숨김" not in m_pre and "『정상』" in m_pre
    m_tpl = _mask_prose_markup_linear("<template><template>내부</template>『숨김』</template>『정상』")
    assert "『숨김』" not in m_tpl and "『정상』" in m_tpl
