"""Keep structured catalogue fields and explicitly paired notice labels intact."""

from copy import deepcopy
from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler import universal_research as research
from local_crawler._korean_passages import korean_passage
from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import build_query_plan
from test_research_intent import exact_sections, make as make, url


WEDNESDAY = "수요일 공방 강좌의 주제는 물감 만들기입니다."
SUNDAY = "일요일 공방 강좌의 주제는 종이 접기입니다."
TOPIC = "일요일 공방 강좌의 주제가 종이 접기라고 적힌 문장을 그대로 인용해 줘."
CARD = ("**소나무 병풍**\n\n- **별칭** 전래 소나무 그림 병풍\n"
        "- **제작지** 전주\n- **시대** 조선 후기\n- **크기** 높이 90 cm\n\n")
DETAIL = "소나무 병풍은 전주에서 제작했다. "
PAD = "종이와 비단을 겹쳐 만든 무늬는 " + "아주 " * 200 + "선명하다."


def select(query, source, cap):
    digest = sha256(source.encode()).hexdigest()
    page = {"url": url("sheet"), "title": "원문", "engine": "markdown-source",
            "markdown": source, "devdocs": {"content_sha256": digest}}
    result = DevDocs(None, registry=[]).select_sections([page], query, max_chars_per_section=cap)
    assert result["alignments"][0]["semantic_truth_verified"] is False
    for row in result["sections"]:
        left, right = row["char_range"]
        assert 0 <= left < right <= len(source) and right - left <= cap
        assert row["text"] == source[left:right] and row["content_sha256"] == digest
    return result["sections"]


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("order", [(WEDNESDAY, SUNDAY), (SUNDAY, WEDNESDAY)])
async def test_same_class_keeps_parallel_labels_when_reopening_the_record(make, monkeypatch, cap, order):
    pair = "  ".join(order)
    body = f"# 주간 공지\n\n{PAD}\n\n{pair}\n\n{PAD}"
    service = make([("notice", "주간 공지", body)])
    link = url("notice")
    wrong = await service.research_web(TOPIC.replace("일요일", "수요일"), urls=[link],
                                       max_chars_per_section=cap)
    assert not wrong["sections"] and not wrong["unverified_excerpts"]
    right = await service.research_web(TOPIC, urls=[link], max_chars_per_section=cap)
    assert right["pages"][0]["cached"] and len(service.fetcher.calls) == 1
    assert any(pair in s["text"] for s in right["sections"])
    assert not right["unverified_excerpts"]
    exact_sections(right, service)
    row, = right["sections"]
    raw = sha256(body.encode()).hexdigest()
    assert row["raw_sha256"] == raw and row["content_sha256"] == raw
    assert service.read_archive(**row["read_archive_hint"])["markdown"].startswith(pair)
    monkeypatch.setattr(research, "RESPONSE_BYTES", research._size(right) - 128)
    bounded = research._bounded(deepcopy(right))
    exact_sections(bounded, service)
    counts = bounded["intent_diagnostics"]["caller_handoff"]["evidence_counts"]
    assert counts["source_passages"] == 0 and counts["weak_sections"] == len(bounded["sections"])
    assert all(r == row for r in bounded["sections"])


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_three_parallel_sessions_share_a_contiguous_source_paragraph(form):
    group = f"{WEDNESDAY} {SUNDAY} 금요일 공방 강좌의 주제는 조각 연습입니다."
    text = normalize(form, "# 공지\n\n" + group + "\n\n" + PAD)
    row, = select(normalize(form, TOPIC), text, 500)
    assert normalize(form, group) in row["text"]


@pytest.mark.parametrize("before,separator", [
    (WEDNESDAY.replace("공방 강좌", "음악 강좌"), " "),
    (WEDNESDAY.replace("주제는 물감 만들기", "장소는 별관"), " "),
    (SUNDAY.replace("공방 강좌", "음악 강좌"), " "),
    (SUNDAY.replace("주제는 종이 접기", "장소는 별관"), " "),
    (SUNDAY.replace("강좌의", "강좌 고급반의"), " "),
    (WEDNESDAY.replace("물감 만들기", "미정"), " "),
    (WEDNESDAY.replace("물감 만들기", "준비 중"), " "),
    (WEDNESDAY, "\n\n"),
])
def test_another_class_field_or_paragraph_is_not_a_parallel_assignment(before, separator):
    for pair in [(before, SUNDAY), (SUNDAY, before)]:
        row, = select(TOPIC, "# 주간 공지\n\n" + separator.join(pair), 500)
        assert SUNDAY in row["text"] and before not in row["text"]


def test_open_lookup_keeps_only_the_requested_session():
    row, = select("일요일 공방 강좌의 주제는 무엇인가요?", f"{WEDNESDAY} {SUNDAY}", 500)
    assert SUNDAY in row["text"] and WEDNESDAY not in row["text"]


def test_two_assignments_for_one_day_remain_distinguishable():
    other = SUNDAY.replace("종이 접기", "풀잎 염색")
    row, = select(TOPIC, f"{other} {SUNDAY}", 500)
    assert other in row["text"] and SUNDAY in row["text"]
    assert row["intent_alignment"]["level"] == "weak"


def test_matching_place_labels_also_need_the_exact_weekday():
    left = "월요일 공방 강좌의 장소는 별관입니다."
    right = "일요일 공방 강좌의 장소는 지하 강당입니다."
    query = TOPIC.replace("주제가 종이 접기", "장소가 지하 강당")
    notice = f"{left} {right}"
    assert not select(query.replace("일요일", "월요일"), notice, 500)
    row, = select(query, notice, 500)
    assert row["text"] == notice


@pytest.mark.parametrize("limit", [500, 3500])
def test_parallel_context_never_truncates_the_requested_label(limit):
    space = limit - len(WEDNESDAY + SUNDAY)
    pair = WEDNESDAY + " " * space + SUNDAY
    exact, = select(TOPIC, pair, limit)
    over, = select(TOPIC, WEDNESDAY + " " * (space + 1) + SUNDAY, limit)
    assert exact["text"] == pair and over["text"] == SUNDAY


@pytest.mark.parametrize("tail", [
    "이 공지는 철회합니다.",
    "정정: 종이 접기가 아니라 목공입니다.",
    "정정합니다. 실제 주제는 손뜨개입니다.",
    "지금은 주제를 수공예로 변경했습니다.",
    "이 문장은 사실이 아닙니다.",
])
def test_a_following_disclaimer_stays_with_its_own_label(tail):
    answer = f"{SUNDAY} {tail}"
    row, = select(TOPIC, f"{WEDNESDAY} {answer}", 500)
    assert row["text"] == answer and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("separator", ["\n\n# 매점\n\n", "\n\n참고\n\n", " ~~지난 안내~~. "])
def test_a_qualification_cannot_cross_skipped_markup(separator):
    notice = f"{WEDNESDAY} {SUNDAY}"
    body = notice + separator + "이 내용은 매점에 관한 것입니다."
    row, = select(TOPIC, body, 500)
    assert row["text"] == notice


def test_a_fenced_example_is_not_a_continuation_of_the_notice():
    notice = f"{WEDNESDAY} {SUNDAY}"
    body = notice + "\n\n~~~\n예문\n~~~\n\n이 내용은 매점에 관한 것입니다."
    chosen = korean_passage(build_query_plan(TOPIC), body, maximum=500)
    assert body[chosen.start:chosen.end] == notice
    # The general reader keeps mixed code sections intact, with their own grade.
    row, = select(TOPIC, body, 500)
    assert row["code_count"] == 1 and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("qualifier", [
    "다만 일부 병풍은 출처가 불명이다. ",
    "하지만 산지는 아직 확인되지 않았다. ",
    "예외 자료의 원산지는 미상이다. ",
])
@pytest.mark.parametrize("more", ["", "소나무 병풍은 별관에 전시 중이다. "])
def test_a_qualified_description_does_not_displace_the_catalogue_record(qualifier, more):
    body = CARD + DETAIL + qualifier + more + PAD
    query = "소나무 병풍의 제작지는 어디인가요?"
    row, = select(query, body, 500)
    full, = select(query, body, 3500)
    assert row["text"] == CARD and row["char_range"] == [0, len(CARD)]
    assert row["continue"]["offset"] == len(CARD)
    assert full["text"] == body and full["intent_alignment"] == row["intent_alignment"]
    assert full["score"] == row["score"]


def test_the_same_catalogue_still_returns_an_unqualified_description():
    row, = select("소나무 병풍의 제작지는 어디인가요?", CARD + DETAIL + PAD, 500)
    assert row["text"] == CARD + DETAIL


@pytest.mark.parametrize("query", [
    "소나무 병풍 제작지?",
    "이 소나무 병풍의 제작지는 어디야?",
    "기록에서 소나무 병풍의 제작지를 찾아 줘.",
    "소나무 병풍의 제작지 알려줘.",
])
def test_field_lookup_does_not_depend_on_a_single_question_ending(query):
    body = CARD + DETAIL + "다만 일부는 산지가 미상이다. " + PAD
    row, = select(query, body, 500)
    assert row["text"] == CARD


@pytest.mark.parametrize("revision", [
    "소나무 병풍의 제작지는 전주가 아니라 단양이다.",
    "소나무 병풍의 제작지는 아직 확인되지 않았다.",
    "소나무 병풍은 전주에서 제작되지 않았습니다.",
    "소나무 병풍은 전주에서 제작한 것이 아니다. 다만 상세한 원산지는 미정이다.",
])
def test_an_explicit_update_of_the_field_survives_the_catalogue(revision):
    row, = select("소나무 병풍의 제작지는 어디인가요?", CARD + revision + " " + PAD, 500)
    assert row["text"] == revision


def test_a_longer_name_cannot_borrow_the_shorter_record():
    answer = "가을 소나무 병풍은 다른 곳에서 제작됐다. 다만 자세한 산지는 미상이다."
    row, = select("가을 소나무 병풍의 제작지는 어디인가요?", CARD + answer + " " + PAD, 500)
    assert row["text"] == answer


def test_an_unrelated_card_cannot_disable_local_correction_selection():
    query = "은빛 박물관의 화요일 저녁 개방 여부를 알고 싶어요."
    other = "은빛 박물관은 목요일 저녁에 연장 개방합니다."
    answer = "은빛 박물관의 화요일 야간 개방 여부는 아직 미정입니다."
    row, = select(query, f"{CARD}{other}\n\n{PAD}\n\n{answer}", 500)
    assert answer in row["text"] and other not in row["text"]
