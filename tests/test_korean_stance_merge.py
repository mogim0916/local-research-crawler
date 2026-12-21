"""A relevance decision cannot supply missing evidence for a Korean claim."""
from copy import deepcopy
from hashlib import sha256
import json

import httpx
import pytest

from local_crawler import universal_research as research
from local_crawler.query_intent import build_query_plan, evaluate_document_alignment, section_alignment
from test_decision_rerank import _make_service
from test_korean_table_grounding import BAD, GOOD, PACKED, RECEIPT, VISITORS, table


URL = "https://notice.example.test/read"
SUPPORT = dict(
    choice="same_sense_relevant", choice_confidence=.99, score=3, score_confidence=.99,
    request_direction="support_claim", request_direction_confidence=.99, claim_stance="supports",
    claim_stance_confidence=.99, preview_complete=True,
)


def merge(query, text, **decision):
    page, plan = {"url": URL, "markdown": text}, build_query_plan(query)
    local = evaluate_document_alignment(page, plan)
    result = research._apply_document_decision(dict(local), SUPPORT | decision, page, plan)
    assert not result["semantic_truth_verified"]
    return local, result


@pytest.mark.parametrize("body,missing", [
    (GOOD.replace("성인", "청년"), "scope"),
    (GOOD.replace("2024", "2022"), "scope"),
    (GOOD.replace("방문객 수(명)", "방문객 수"), "unit"),
    (GOOD.replace("65|56", "65 이하|56"), "condition"),
    (GOOD.replace("65|56", "약 65|56"), "value"),
    (GOOD + "\n\n" + BAD, "multiple"),
    (GOOD + "\n\n※ 이 표의 수치는 승인 시 적용합니다.", "context"),
], ids=["population", "year", "unit", "upper-bound", "approximation", "competing", "condition"])
@pytest.mark.parametrize("stance", ["supports", "contradicts"])
def test_model_cannot_settle_unresolved_table_conditions(body, missing, stance):
    local, result = merge(VISITORS, body, claim_stance=stance)
    assert result["decision_alignment"]["claim_stance"] == stance
    assert result["table_condition_unbound"] == missing
    assert result["eligible"] and result["level"] == "weak"
    assert result["score"] == local["score"] and result["reason"] == local["reason"]
    assert section_alignment(VISITORS, [], build_query_plan(VISITORS), result, protected=True)["level"] == "weak"


@pytest.mark.parametrize("body", [
    table(("연도", "대상", "방문객 수(명)"), ("2021년", "어린이", "56")),
    table(("제목", "분야", "언어"), ("세계사", "역사", "독일어")),
], ids=["partial", "metadata"])
def test_sparse_table_cannot_bypass_missing_conditions_via_a_lexical_gap(body):
    local, result = merge(VISITORS.replace("2024년", "2024년 자료에서"), body)
    assert local["reason"] in {"partial_term_only", "metadata_only_match"}
    assert not result["eligible"] and result["reason"] == local["reason"]


@pytest.mark.parametrize("stance", ["supports", "contradicts"])
def test_missing_edition_is_not_a_contradiction(stance):
    query = "『밤의 정원』 일본어판이 2017년에 처음 발행됐다는 근거를 인용해 줘."
    local, result = merge(query, "『밤의 정원』 영어판은 2017년에 처음 발행됐다.", claim_stance=stance)
    assert local["reason"] == result["reason"] == "work_condition_unbound"
    assert not result["eligible"]


@pytest.mark.parametrize("stance", ["supports", "contradicts"])
@pytest.mark.parametrize("scope", ["2023년 성인", "2024년 어린이", "성인"])
def test_other_or_missing_statistical_scope_cannot_decide_a_claim(stance, scope):
    query = "다온연구소 통계에서 2024년 성인 방문객 수가 65명이라는 근거를 인용해 줘."
    _, result = merge(query, f"# 다온연구소 통계\n\n{scope} 방문객 수는 65명입니다.", claim_stance=stance)
    assert result["eligible"] and result["level"] == "weak"
    assert result["reason"] != "decision_claim_contradiction"
    assert section_alignment(query, [], build_query_plan(query), result)["level"] == "weak"


def test_matching_scope_and_direct_disagreement_keep_different_outcomes():
    query = "다온연구소 통계에서 2024년 성인 방문객 수가 65명이라는 근거를 인용해 줘."
    body = "# 다온연구소 통계\n\n2024년 성인 방문객 수는 65명입니다."
    assert merge(query, body)[1]["level"] == "medium"
    _, different = merge(query, body.replace("65명", "56명"), claim_stance="contradicts")
    assert not different["eligible"] and different["reason"] == "decision_claim_contradiction"
    query = "2027년 소책자 수량이 194장이라는 표의 행을 인용해 줘."
    body = table(("연도", "품목", "수량"), ("2027년", "소책자", "194매"), ("2028년", "소책자", "232매"))
    assert merge(query, body)[1]["level"] == "medium"
    _, equiv = merge(query, body, claim_stance="contradicts")
    assert equiv["eligible"] and equiv["level"] == "weak"
    assert equiv["decision_contradiction_unresolved"]
    assert merge(query, body.replace("194매", "149매"))[1]["reason"] == "table_value_mismatch"


@pytest.mark.parametrize("claim,label,observed,different", [
    ("둑길의 전체 길이가 2.5km라는", "둑길의 전체 길이는", "2,500m", "2,510m"),
    ("잎사귀 만들기 소요 시간이 150분이라는", "잎사귀 만들기 소요 시간은", "두 시간 반", "세 시간 반"),
    ("작품집 한 권의 무게가 750g이라는", "작품집 한 권의 무게는", "0.75kg", "0.7kg"),
    ("연간 탐방객 증가율이 -1.3%라는", "연간 탐방객 증가율은", "−1.30%", "+1.3%"),
])
def test_exact_one_statement_quantities_preserve_sign_and_scale(claim, label, observed, different):
    query = claim + " 근거를 인용해 줘."
    wrong = f"{label} {different}입니다."
    _, equiv = merge(query, f"{label} {observed}입니다.", claim_stance="contradicts")
    assert equiv["eligible"] and equiv["level"] == "weak"
    assert equiv["decision_contradiction_unresolved"]
    assert merge(query, wrong, claim_stance="contradicts")[1]["reason"] == "decision_claim_contradiction"
    assert merge(query, wrong)[1]["level"] == "weak"


def test_measurement_comparison_does_not_override_a_lexical_gap():
    local, result = merge("탐방객 증가율이 -1.3%라는 근거를 인용해 줘.",
                          "탐방객 증가율은 −1.30%입니다.", claim_stance="contradicts")
    assert not local["eligible"] and not result["eligible"]
    assert local["reason"] == result["reason"] == "partial_term_only"


def test_an_approval_condition_applies_to_its_statement_only():
    query = "2024년 성인 방문객 수가 65명이라는 근거를 인용해 줘."
    source = "2024년 성인 방문객 수는 승인 시 65명으로 정했습니다."
    for stance in ("supports", "contradicts"):
        assert merge(query, source, claim_stance=stance)[1]["level"] == "weak"
    independent = "2024년 성인 방문객 수는 65명입니다. 시설은 승인 시 대관할 수 있습니다."
    assert merge(query, independent)[1]["level"] == "medium"


def test_clock_alias_is_a_reason_to_recheck_a_model_contradiction():
    query = "목판 수업 접수 마감이 오후 2시라는 안내를 인용해 줘."
    _, result = merge(query, "목판 수업 접수는 14:00에 마감합니다.", claim_stance="contradicts")
    assert result["eligible"] and result["decision_contradiction_unresolved"]
    assert result["level"] == "weak"


@pytest.mark.parametrize("direction,stance,tail", [
    ("support_claim", "supports", "근거를 인용해 줘."),
    ("refute_or_correct", "contradicts", "주장을 반박할 자료를 찾아 줘."),
])
def test_claim_promotion_needs_both_confident_answers_and_a_complete_preview(direction, stance, tail):
    query = "이 공연이 무료라는 " + tail
    plan = build_query_plan(query)
    local = dict(eligible=True, level="weak", support_level="weak_unverified",
                 reason="partial_meaning_support", score=.8, positive_body_terms=["공연"])
    page = {"markdown": "공연 관람료는 없습니다." if stance == "supports" else "공연 관람료는 1천 원입니다."}
    positive = dict(SUPPORT, request_direction=direction, claim_stance=stance)
    promoted = research._apply_document_decision(dict(local), positive, page, plan)
    assert promoted["level"] == "medium" and promoted["reason"] == "decision_semantic_alignment"
    for change in (dict(preview_complete=False), dict(request_direction_confidence=.2),
                   dict(request_direction="neutral_check_or_info"),
                   dict(claim_stance_confidence=.2), dict(request_direction=None),
                   dict(claim_stance="not_applicable"), dict(claim_stance="inconclusive")):
        result = research._apply_document_decision(dict(local), positive | change, page, plan)
        assert result["reason"] == local["reason"] and result["level"] == "weak", change


def test_open_title_lookup_can_still_use_a_relevance_decision():
    original, result = merge("『모순』 관련 내용을 원문 그대로 인용해 줘.", "독서 모임에서 『모순』을 소개합니다.",
                             request_direction="neutral_check_or_info", claim_stance="not_applicable")
    assert original["level"] == "weak"
    assert result["level"] == "medium" and result["reason"] == "decision_semantic_alignment"


@pytest.mark.parametrize("direction,tail", [
    ("refute_or_correct", "이라는 주장을 반박할 자료가 있을까?"),
    ("neutral_check_or_info", "인지 확인해 줘."),
])
def test_topic_classifier_does_not_erase_a_locally_matched_correction(direction, tail):
    query = "『따뜻한 꽃』이 장편" + tail
    body = "『따뜻한 꽃』은 장편소설이 아니라 중편 두 편을 묶은 책입니다."
    local, result = merge(query, body, choice="topical_denial_or_non_coverage", score=.1,
                          request_direction=direction, claim_stance="contradicts")
    assert local["refutation_sense_negation"]
    assert result["eligible"] and result["level"] == "weak"
    assert result["reason"] == local["reason"]


def test_a_closure_answers_an_open_question_but_a_different_day_does_not():
    query = "북쪽천문대 화요일 별자리 상영은 몇 시에 시작하나요? 안내문을 그대로 인용해 주세요."
    decision = dict(choice="topical_denial_or_non_coverage", score=.1,
                    request_direction="neutral_check_or_info", claim_stance="contradicts")
    source = "월요일 별자리 상영은 오후 9시에 시작합니다. 화요일은 휴관입니다."
    _, answer = merge(query, source, **decision)
    assert answer["eligible"]
    _, other = merge(query, source.replace("화요일", "목요일"), **decision)
    assert not other["eligible"] and other["reason"] == "decision_topical_denial"


@pytest.mark.parametrize("query,body", [
    ("금요일 판화 수업 장소는 어디야? 안내문에서 그대로 인용해 줘.", "금요일 판화 수업 장소는 미정입니다."),
    ("전시 도록의 〈궂은 날〉 작가는 누구야? 한 문장 그대로 인용해 줘.", "유화 〈궂은 날〉의 작가는 미상입니다."),
])
def test_an_explicit_unknown_can_answer_an_open_lookup(query, body):
    decision = dict(choice="topical_denial_or_non_coverage", score=.1)
    _, result = merge(query, body, **decision, request_direction="neutral_check_or_info",
                      claim_stance="inconclusive")
    assert result["eligible"]
    _, refused = merge(query, body, **decision, request_direction=None, claim_stance=None)
    assert not refused["eligible"]


def test_local_answer_without_optional_stance_questions():
    query = "은솔천문대 수요일 태양 관측이 열리는지 알려 줘."
    body = "# 태양 관측\n\n금요일 태양 관측은 오후 2시에 시작합니다. 수요일은 휴관입니다."
    _, answer = merge(query, body, choice="topical_denial_or_non_coverage", score=.1,
                      request_direction=None, claim_stance=None)
    assert answer["eligible"] and "claim_stance" not in answer["decision_alignment"]


class MockDecisions:
    def __init__(self, stance="supports", probability=.99):
        self.stance, self.probability = stance, probability
        self.requests = []

    def __call__(self, request):
        payload = json.loads(request.content)
        self.requests.append(payload)
        answers = []
        for q in payload["questions"]:
            name = q["name"]
            if name.startswith("sec_"):
                answer = {"probability": self.probability}
            elif name.startswith("doc_score_"):
                answer = {"score": 3}
            else:
                answer = {"choice": {"doc_choice_0": "same_sense_relevant", "req_dir": "support_claim",
                                     "doc_stance_0": self.stance}[name]}
            answers.append(dict(answer, name=name, type=q["type"], confidence=.99))
        return httpx.Response(200, json={"answers": answers})


async def read(tmp_path, response, query, text, *, cap=500, replacement=None):
    pages = {URL: {"title": "안내", "markdown": text}}
    service = _make_service(tmp_path, pages, decision_transport=httpx.MockTransport(response))
    if replacement:
        save = service._save_capture

        def merge_before_save(page, *, fetched_at):
            updated = dict(page, markdown=replacement, devdocs=dict(
                page["devdocs"], content_sha256=sha256(replacement.encode()).hexdigest()))
            return save(updated, fetched_at=fetched_at)

        service._save_capture = merge_before_save
    try:
        result = await service.research_web(query, urls=[URL], max_chars_per_section=cap,
                                            save_to_archive=bool(replacement))
        if replacement:
            assert service.archive.get(URL, 3600)["markdown"] == replacement
    finally:
        await service.aclose()
    source = replacement or text
    assert not result["failed_urls"] and result["decision_api"]["calls"] == len(response.requests)
    assert result["pages"][0]["content_sha256"] == sha256(source.encode()).hexdigest()
    for row in result["sections"] + result["unverified_excerpts"]:
        assert source[slice(*row["char_range"])] == row["text"]
        assert row["content_sha256"] == result["pages"][0]["content_sha256"]
    return result


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("stance", ["supports", "contradicts"])
async def test_reranking_and_projection_respect_the_local_limit(tmp_path, monkeypatch, cap, stance):
    mock = MockDecisions(stance)
    result = await read(tmp_path, mock, VISITORS, "# 통계 안내\n\n" + GOOD.replace("성인", "청년"), cap=cap)
    assert result["decision_api"]["stages"] == ["stage2_documents", "stage3_sections"]
    assert [q["name"] for q in mock.requests[0]["questions"]] == [
        "req_dir", "doc_choice_0", "doc_score_0", "doc_stance_0"]
    assert result["pages"][0]["intent_alignment"]["level"] == "weak"
    row, = result["sections"]
    assert row["intent_alignment"]["level"] == row["intent_alignment"]["document_level"] == "weak"
    # The byte cap drops candidates before sections. Require a projection
    # that cannot fit the page and its passage even without those rows.
    budget = research._size(dict(result, candidates=[])) - research._size(row) // 2
    monkeypatch.setattr(research, "RESPONSE_BYTES", budget)
    projected = research._bounded(deepcopy(result))
    assert projected["truncated"] and not projected["sections"]
    for output in (result, projected):
        handoff = output["intent_diagnostics"]["caller_handoff"]
        assert not handoff["semantic_truth_verified"] and handoff["verification_required"]
        assert "table_condition_unbound" in handoff["reasons"]
        assert handoff["evidence_counts"]["source_passages"] == 0
        assert handoff["evidence_counts"]["weak_sections"] == len(output["sections"])
        assert ("leads only" in handoff["action_hint"]) == bool(output["sections"])
        assert not output["unverified_excerpts"]


@pytest.mark.parametrize("stance", ["supports", "contradicts"])
@pytest.mark.parametrize("query,target,other", [
    ("푸른문화원 자수 강좌 신청 마감이 오후 3시라고 적힌 문구를 복사해 줘.",
     "자수 강좌는 상설로 운영합니다.", "서예 강좌 신청은 오후 3시에 마감합니다."),
    ("푸른식물원 주간 온실 관람은 무료라는 근거를 원문 그대로 인용해 줘.",
     "푸른식물원 주간 온실은 오전 9시에 엽니다.", "야간 온실은 무료가 아니라 7천 원입니다."),
], ids=["other-event", "other-period"])
async def test_neighbouring_notice_cannot_license_a_claim(tmp_path, stance, query, target, other):
    result = await read(tmp_path, MockDecisions(stance), query, f"# 안내\n\n{other}\n\n{target}")
    page = result["pages"][0]["intent_alignment"]
    assert page["eligible"] and page["reason"] == "passage_condition_unbound"
    row, = result["sections"]
    assert target in row["text"] and other not in row["text"]
    assert row["intent_alignment"]["level"] == "weak"
    assert not result["intent_diagnostics"]["caller_handoff"]["evidence_counts"]["source_passages"]


async def test_revised_document_does_not_inherit_a_previous_stance(tmp_path):
    original = "# 통계 안내\n\n" + GOOD
    changed = original.replace("성인", "청년")
    result = await read(tmp_path, MockDecisions(), VISITORS, original, replacement=changed)
    alignment = result["pages"][0]["intent_alignment"]
    assert alignment["decision_unassessed"] and alignment["level"] == "weak"
    assert "decision_alignment" not in alignment
    assert alignment["previous_decision_alignment"]["content_sha256"] == sha256(original.encode()).hexdigest()
    assert "decision_unassessed" in result["intent_diagnostics"]["caller_handoff"]["reasons"]
    assert all(row["intent_alignment"]["level"] == "weak" for row in result["sections"])


async def test_no_preview_for_hard_rejection_and_no_excerpt_after_zero(tmp_path):
    rejected = MockDecisions()
    result = await read(tmp_path / "hard", rejected, RECEIPT, PACKED)
    assert not rejected.requests and not result["sections"] and not result["unverified_excerpts"]
    zero = MockDecisions(probability=0)
    result = await read(tmp_path / "zero", zero, VISITORS, "# 통계 안내\n\n" + BAD)
    assert len(zero.requests) == 2 and not result["sections"] and not result["unverified_excerpts"]
    assert "decision_section_filter" in result["intent_diagnostics"]["caller_handoff"]["reasons"]


@pytest.mark.parametrize("fault", ["duplicate", "wrong_type", "bad_confidence", "incomplete"])
async def test_uncertain_wire_answers_cannot_promote_a_claim(tmp_path, fault):
    class Uncertain(MockDecisions):
        def __call__(self, request):
            answers = super().__call__(request).json()["answers"]
            stance = next((a for a in answers if a["name"] == "doc_stance_0"), None)
            if stance:
                if fault == "duplicate":
                    answers.insert(0, dict(stance, choice="contradicts"))
                elif fault == "wrong_type":
                    stance["type"] = "score"
                elif fault == "bad_confidence":
                    stance["confidence"] = 2
            return httpx.Response(200, json={"answers": answers})

    query = "가족극 〈고요한 강〉의 초연 장소는 성벽극장이라는 근거를 인용해 줘."
    body = "# 공지\n\n가족극 〈고요한 강〉은 성벽극장에서 초연됐습니다."
    if fault == "incomplete":
        body += "\n\n" + "주차장은 별관에 있습니다. " * 180
    mock = Uncertain()
    result = await read(tmp_path, mock, query, body)
    alignment = result["pages"][0]["intent_alignment"]
    preview, = mock.requests[0]["input"][1]["content"][1]["data"]["documents"]
    assert preview["preview_truncated"] == (fault == "incomplete")
    assert alignment["decision_alignment"]["preview_complete"] == (fault != "incomplete")
    assert alignment["eligible"] and alignment["level"] == "weak"
    if fault == "duplicate":
        assert "duplicate_answer" in result["decision_api"]["fallback_reasons"]
