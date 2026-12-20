"""An admission rule and a no-fee transaction refer to one stated condition."""

from copy import deepcopy
from unicodedata import normalize

import pytest

from local_crawler import universal_research as research
from local_crawler._korean_passages import korean_passage
from local_crawler.query_intent import build_query_plan, can_excerpt_unverified
from test_korean_passage_selection import FILLER, select
from test_research_intent import exact_sections, make as make, url


REFUND = "강좌 개강 이후에는 수수료 없이 환불 가능하다"
REFUND_RULE = "※ 단, 강좌 개강 이후에는 무료 환불이 불가합니다."
WAIVER = "배편 확정 전 대기 상태에서는 무료 취소가 불가능하다"
WAIVER_RULE = "배편 확정 전 대기 상태에서는 수수료 없이 무료 취소가 가능합니다."
ENTRY = "초대장 도난 또는 파손 시 입장 가능하다"
ENTRY_RULE = "· 초대장 도난 또는 파손 시 재발급 및 입장이 불가하오니 보관에 유의해 주세요."
CASES = [
    pytest.param(REFUND, REFUND_RULE, "강좌 개강 이전에는 수수료 없이 환불이 가능합니다.", id="fee"),
    pytest.param(WAIVER, WAIVER_RULE, "배편 확정 후 대기 상태에서는 무료 취소가 불가능합니다.", id="stage"),
    pytest.param(ENTRY, ENTRY_RULE, "초대장 정상 제시 시 입장이 가능합니다.", id="document"),
]
PROMOTION = {
    "choice": "same_sense_relevant", "choice_confidence": 1, "score": 4, "score_confidence": 1,
    "request_direction": "support_claim", "request_direction_confidence": 1,
    "claim_stance": "supports", "claim_stance_confidence": 1,
}


def quote(claim):
    return claim + "는 문구를 그대로 인용해 주세요."


def reverse(claim):
    return claim.replace("불가능", "가능") if "불가능" in claim else claim.replace("가능", "불가능")


@pytest.mark.parametrize("claim,rule,other", CASES)
@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_a_competing_permission_requires_the_same_condition(claim, rule, other, cap, form):
    def norm(text):
        return normalize(form, text)
    q = norm(quote(claim))
    for parts in ((rule,), (other, rule), (rule, other)):
        body = norm("\n\n".join(parts))
        _, result = select(q, body, cap)
        alignment, = result["alignments"]
        assert not result["sections"] and alignment["reason"] == "passage_condition_unbound"
        assert not alignment["semantic_truth_verified"] and not can_excerpt_unverified(alignment)
    _, accepted = select(norm(quote(reverse(claim))), norm(rule), cap)
    assert any(norm(rule) in row["text"] for row in accepted["sections"])
    _, same = select(norm(reverse(claim) + "는 주장을 반박해 줘."), norm(rule), cap)
    assert not same["sections"]


@pytest.mark.parametrize("claim,rule,other", CASES)
@pytest.mark.parametrize("tail", ["는 주장을 반박해 줘.", "는 말이 맞는지 확인해 줘.", "는 말을 부정하는 근거를 인용해 줘."])
def test_check_and_refutation_keep_the_original_rule(claim, rule, other, tail):
    for lead in ("", "현장 약관에서 "):
        _, result = select(lead + claim + tail, rule)
        assert any(rule in row["text"] for row in result["sections"])


@pytest.mark.parametrize("claim,rule,other", CASES)
def test_a_true_condition_is_not_lost_to_a_competing_keyword(claim, rule, other):
    tail = "는 내용을 지지하는 근거만 인용해 줘."
    _, supported = select(reverse(claim) + tail, rule)
    assert any(rule in row["text"] for row in supported["sections"])
    _, held = select(claim + tail, rule)
    assert not held["sections"]


@pytest.mark.parametrize("claim,rule", [
    ("강좌 개강 이후에는 무료 환불이 가능하다", "강좌 개강 이후 환불 수수료 없이 환불할 수 없습니다."),
    ("어린이권 훼손 시 입장이 가능하다", "어린이권 훼손 시 입장이 안 됩니다."),
    ("예매 확정 후 무료 취소를 할 수 없다", "예매 확정 후 수수료 없이 취소할 수 있습니다."),
])
def test_modal_permission_and_a_no_fee_qualification(claim, rule):
    _, result = select(quote(claim), rule)
    assert not result["sections"] and result["alignments"][0]["passage_condition_unbound"]


@pytest.mark.parametrize("claim,rule,other", CASES)
@pytest.mark.parametrize("cap", [500, 3500])
def test_unverified_title_and_opposite_statement_can_only_supply_a_lead(claim, rule, other, cap):
    lead = "사계절 안내문에서 "
    query = lead + quote(claim)
    for body in (rule, f"# 이용 수칙\n\n| 항목 | 종류 |\n|---|---|\n| 좌석 | 일반 |\n\n{other}\n\n{rule}"):
        page, result = select(query, body, cap)
        alignment, = result["alignments"]
        assert alignment["eligible"] and alignment["passage_condition_unbound"]
        decision = research._apply_document_decision(deepcopy(alignment), PROMOTION, page, build_query_plan(query))
        assert decision["support_level"] == "weak_unverified" and not decision["semantic_truth_verified"]
        row, = result["sections"]
        assert rule in row["text"] and row["intent_alignment"]["level"] == "weak"
        if claim == REFUND and other in body:
            assert other in row["text"]  # 단, ... qualifies the preceding deadline.


@pytest.mark.parametrize("claim,rule", [
    (REFUND, "강좌 개강 이전에는 무료 환불이 불가능합니다."),
    (REFUND, "강좌 개강 이후에는 무료 취소가 불가능합니다."),
    (REFUND, "강좌 개강 이후에는 환불 수수료가 없습니다."),
    (REFUND, "강좌 개강 이후에는 수수료 없이 환불이 불가능하지 않습니다."),
    (REFUND, "강좌 개강 이후에는 무료 환불이 불가할 수 있습니다."),
    (REFUND, "강좌 개강 이후에는 무료 환불이 불가합니다. 단, 가족은 가능합니다."),
    (REFUND, REFUND_RULE + " 하지만 사전 등록자는 가능합니다."),
    (REFUND, REFUND_RULE + " 해당 안내는 무효입니다."),
    (REFUND, REFUND_RULE + "\n\n보호자가 동행하면 환불할 수 있습니다."),
    (REFUND, "정정 전 안내입니다.\n\n" + REFUND_RULE),
    (REFUND, "앞선 공지\n\n" + REFUND_RULE),
    (REFUND, "# 예외 적용\n\n" + REFUND_RULE),
    (REFUND, "다른 강좌 개강 이후에는 무료 환불이 불가능합니다."),
    (REFUND, "강좌 개강 이후에는 수수료 없이 환불이 불가능하다는 소문은 사실이 아닙니다."),
    (WAIVER, "배편 확정 후 대기 상태에서는 수수료 없이 취소할 수 있습니다."),
    (WAIVER, "배편 확정 전 결제 상태에서는 수수료 없이 취소할 수 있습니다."),
    (WAIVER, "배편 확정 전 대기 상태에서는 취소할 수 있습니다."),
    (WAIVER, "배편 확정 전 대기 상태에서는 무료 환불이 가능합니다."),
    (WAIVER, "예전 공지문입니다.\n\n" + WAIVER_RULE),
    (WAIVER, WAIVER_RULE + "\n\n지금은 무료 취소가 안 됩니다."),
    (WAIVER, "배편 확정 전 대기 상태에서는 일부만 무료 취소가 가능합니다."),
    (ENTRY, "초대장 도난 시 입장이 불가능합니다."),
    (ENTRY, "초대장 도난 또는 파손 시 재발급이 불가합니다."),
    (ENTRY, "초대장 도난 또는 파손 시 재입장이 불가합니다."),
    (ENTRY, "초대장 도난 또는 파손 시 입장이 불가하다는 말은 틀렸습니다."),
    (ENTRY, "초대장 도난 또는 파손 시 재발급은 불가하나 확인 후 입장이 가능합니다."),
    (ENTRY, "초대장 도난 또는 파손 시 입장이 가능합니다. " + ENTRY_RULE),
])
def test_another_scope_an_exception_or_a_report_is_not_an_explicit_opposite(claim, rule):
    focus = korean_passage(build_query_plan(quote(claim)), rule)
    assert not (focus and focus.withhold)


@pytest.mark.parametrize("wrapper", ["~~~\n{}\n~~~", "> {}", "\x60{}\x60", "<pre>\n{}\n</pre>",
                                     "# 예시\n\n{}", "    {}", " \t {}", "‘{}’"])
def test_markup_cannot_supply_a_conflict(wrapper):
    focus = korean_passage(build_query_plan(quote(REFUND)), wrapper.format(REFUND_RULE))
    assert not (focus and focus.withhold)


@pytest.mark.parametrize("claim,rule,other", CASES)
@pytest.mark.parametrize("cap", [500, 3500])
async def test_archive_preserves_the_policy_across_directions_and_projection(
        claim, rule, other, cap, make, monkeypatch):
    body = f"# 이용 수칙\n\n{other}\n\n{FILLER}\n\n{rule}\n\n{FILLER}"
    assert len(body) > 2 * cap
    service = make([("notice", "이용 수칙", body)])
    link = url("notice")
    held = await service.research_web(quote(claim), urls=[link], max_chars_per_section=cap)
    assert not held["failed_urls"] and not held["sections"] and not held["unverified_excerpts"]
    assert held["intent_diagnostics"]["caller_handoff"]["evidence_counts"]["source_passages"] == 0
    page, = held["pages"]
    decision = research._apply_document_decision(deepcopy(page["intent_alignment"]), PROMOTION,
                                                 {"markdown": body}, build_query_plan(quote(claim)))
    assert not decision["eligible"]
    checked = await service.research_web(claim + "는 주장을 반박해 줘.", urls=[link], max_chars_per_section=cap)
    assert checked["pages"][0]["cached"] and len(service.fetcher.calls) == 1
    assert any(rule in row["text"] for row in checked["sections"])
    assert service.archive.get(link, 3600)["markdown"] == body
    for result in (held, checked):
        with monkeypatch.context() as m:
            m.setattr(research, "RESPONSE_BYTES", research._size(result) - 1)
            projected = research._bounded(deepcopy(result))
        for response in (result, projected):
            exact_sections(response, service)
            assert not response["unverified_excerpts"]
            assert all(row in result["sections"] for row in response["sections"])
            assert not response["intent_diagnostics"]["caller_handoff"]["semantic_truth_verified"]


def test_large_inputs_and_an_expired_scan_do_not_decide_an_opposite():
    plan = build_query_plan(quote(REFUND))
    assert korean_passage(plan, REFUND_RULE + "\n" + "가" * 64_000) is None
    assert korean_passage(build_query_plan("가" * 240 + quote(REFUND)), REFUND_RULE) is None
    checks = 0

    def stop():
        nonlocal checks
        checks += 1
        return checks > 3

    assert korean_passage(plan, REFUND_RULE + "\n\n" + FILLER, expired=stop) is None
    assert checks > 3
