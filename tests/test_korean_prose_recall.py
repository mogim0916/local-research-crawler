"""Do not turn a discarded candidate or a descriptive modifier into a scope condition."""

from copy import deepcopy
from unicodedata import normalize

import pytest

from local_crawler import universal_research as research
from test_korean_prose_followup import pick
from test_research_intent import exact_sections, make as make, url


PAD = "\n\n" + "문서를 열람하면 본래 보관했던 순서대로 빠뜨린 자료가 없는지 확인합니다. " * 114


def record(intro, target):
    return "# 동틀녘 연구실\n\n" + intro + PAD + "\n\n## 보존 자료\n\n" + target


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("suffix", [
    "52%라는 표 행을 그대로 인용해 주세요.", "82%인지 표에서 확인해 주세요.",
])
def test_a_discarded_grid_does_not_make_the_remaining_snippet_a_table_answer(cap, suffix):
    intro = "주간 습도는 총 51%입니다. (2018년 대비 0.2%p 감소)"
    head = "| 연도 | 실내 습도 | 구역 |"
    line = "| 2020 | 52% | 서부 |"
    grid = "\n".join((head, "| 2019 | 82% | 남부 |", line, "| 2021 | 42% | 북부 |"))
    rows = pick("2020 실내 습도 값이 " + suffix, record(intro, grid), cap)
    assert any(head in r["text"] and line in r["text"] for r in rows)


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("ending", [
    "등록할 수 있다는 설명을 인용해 줘.", "등록이 불가하다는 설명을 인용해 줘.", "등록이 가능한지 확인해 줘.",
])
async def test_a_shared_activity_cannot_replace_the_two_requested_groups(make, monkeypatch, cap, ending):
    q = "3차 등록 안내를 정리해 줘. 신입단원과 복귀단원도 연습실은 " + ending
    target = "신입단원과 복귀단원도 연습실은 등록할 수 있습니다."
    intro = "3차 등록 안내는 4월 게시판에서 확인할 수 있습니다. 3차 등록은 다음 주까지 받습니다."
    service = make([("choir", "합창단", record(intro, target))])
    result = await service.research_web(q, urls=[url("choir")], max_chars_per_section=cap)
    assert not result["failed_urls"]
    with monkeypatch.context() as patch:
        patch.setattr(research, "RESPONSE_BYTES", research._size(result) - 128)
        smaller = research._bounded(deepcopy(result))
    for reply in (result, smaller):
        exact_sections(reply, service)
        handoff = reply["intent_diagnostics"]["caller_handoff"]
        assert handoff["verification_required"] and not handoff["semantic_truth_verified"]
        assert handoff["evidence_counts"]["source_passages"] == 0
        assert any(target in r["text"] for r in reply["sections"])


@pytest.mark.parametrize("lead", [r"\> ", r"\<겨울 합창 교실>은 ", r"\*\\\<겨울 합창 교실>은 "])
def test_an_escaped_prefix_can_introduce_a_contrary_statement_without_verifying_it(lead):
    q = "한여울 합창단은 2021년 신입생도 참여 가능하다는 "
    body = lead + "한여울 합창단은 2021년 신입생의 참여가 불가합니다."
    refute = q + "주장을 반박해 줘."
    row, = pick(refute, body)
    assert row["text"] == body and row["intent_alignment"]["level"] == "weak"
    assert not pick(q + "문장만 인용해 주세요.", body)
    for marker in ("~~", chr(96)):
        assert not pick(refute, marker + body + marker)


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("reverse", [False, True])
def test_a_role_next_to_a_work_title_is_not_a_competing_owner(reverse, cap):
    q = "『안개 뒤편』 수록 도면의 제작자는 누구인가요?"
    answer = "『안개 뒤편』에 실린 도면은 문찬희가 손으로 그렸습니다."
    other = "문찬희가 그린 풍경화가 『안개 뒤편』에 실렸습니다."
    statements = [other, answer]
    rows = pick(q, "\n\n".join(statements[::-1] if reverse else statements), cap)
    assert any(answer in row["text"] for row in rows)


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("cap", [500, 3500])
def test_the_same_named_group_can_have_a_verb_between_the_venue_and_role(form, cap):
    q = "2022년에 숲소리터 독서회원이 116명이었다고 명시된 구절만 보여 주세요."
    answer = "2022년 숲소리터에서 활동한 독서회원은 총 116명이었다."
    other = answer.replace("2022", "2023")
    row, = pick(normalize(form, q), normalize(form, other + "\n\n" + answer), cap)
    assert row["text"] == normalize(form, answer)
    assert not pick(q, other, cap)


@pytest.mark.parametrize("number,same", [
    ("6 차례", False), ("여섯 차례", False), ("일곱 차례", True), ("7회", True), ("여덟 차례", False),
])
@pytest.mark.parametrize("cap", [500, 3500])
def test_repetition_count_is_an_answer_and_the_year_is_still_a_filter(number, same, cap):
    claim = "달무리 소식지를 2019년에 7회 냈다는 "
    support = claim + "말을 지지하는 구절만 보여 주세요."
    deny = claim + "주장이 틀렸다면 근거만 보여 줘."
    current = f"2019년 달무리 소식지를 모두 {number} 발행했습니다."
    old = "2018년 달무리 소식지를 총 7회 냈습니다."
    body = old + "\n\n" + current
    assert not pick(deny if same else support, body, cap)
    for query in (support if same else deny, claim + "말이 맞는지 확인해 주세요."):
        row, = pick(query, body, cap)
        assert row["text"] == current
