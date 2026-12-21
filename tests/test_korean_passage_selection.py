"""Select one Korean notice in context without moving facts between subjects."""

import copy
from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler import universal_research as research
from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import build_query_plan, build_unverified_excerpt
from test_research_intent import exact_sections, make as make, url


FILLER = "행사장에 도착하시면 개인 물품을 입구에 있는 보관함에 맡겨 주세요. " * 104
LIMIT = "자수 강좌 신청 마감이 오후 3시 반이라고 적힌 문구를 복사해 줘."
OTHER = "엮기 강좌 신청은 오후 3시 반에 마감합니다."
TARGET = "자수 강좌 신청은 15:30에 마감합니다."
INTRO = "자수 강좌는 상설로 운영합니다."
RAIN = "하늘공원 조류 탐방에 비가 오면 실내로 옮긴다는 안내를 인용해 주세요."
MOVE = "우천 시 조류 탐방은 실내 강의실로 자리를 옮깁니다."
START = "수요일 달빛 산책은 몇 시에 출발하나요? 한 문장을 그대로 인용해 줘."
WORK = "『비 오는 뜨락』의 그린이가 누구인지 한 문장 그대로 인용해 줘."
VERDICT = "『비 오는 뜨락』은 장편소설이 아니라 단편집입니다."


def select(question, body, cap=500, **hints):
    source = sha256(body.encode()).hexdigest()
    page = {"url": url("guide"), "markdown": body,
            "devdocs": {"content_sha256": source, "retrieved_at": "now"}}
    result = DevDocs(None, registry=[]).select_sections(
        [page], question, plan=build_query_plan(question, **hints), max_chars_per_section=cap,
    )
    for row in result["sections"]:
        left, right = row["char_range"]
        start, end = row["section_char_range"]
        assert 0 <= start <= left < right <= end <= len(body) and right - left <= cap
        assert row["content_sha256"] == source and body[left:right] == row["text"]
        for context in row.get("scope_evidence", []):
            assert body[slice(*context["char_range"])] == context["value"]
    return page, result


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("query,first,right", [
    (LIMIT, OTHER, TARGET),
    (LIMIT, OTHER, "자수 강좌 신청 마감: 15:30"),
    (RAIN, "비가 오면 생태 체험은 실내로 옮깁니다.", MOVE),
    (START, "토요일 달빛 산책은 오후 3시에 출발합니다.", "수요일 달빛 산책은 취소됐습니다."),
    (WORK, "『가을 정원』의 그린이는 박준성입니다.", "『비 오는 뜨락』의 그린이는 미상입니다."),
    ("『비 오는 뜨락』 번역자가 권여진이라는 근거를 한 줄 따 줘.",
     "『비 오는 뜨락』의 글쓴이는 권여진입니다.", "『비 오는 뜨락』을 우리말로 옮긴 이는 권여진입니다."),
])
async def test_matching_statement_beats_a_more_literal_neighbour(make, cap, query, first, right):
    body = f"# 하늘공원 일정\n\n{first}\n\n{FILLER}\n\n{right}\n\n{FILLER}"
    assert len(body) > 2 * cap
    service = make([("guide", "하늘공원", body)])
    result = await service.research_web(query, urls=[url("guide")], max_chars_per_section=cap)
    assert not result["failed_urls"] and not result["unverified_excerpts"]
    page, = result["pages"]
    assert page["intent_alignment"]["semantic_truth_verified"] is False
    assert service.archive.get(url("guide"), 3600)["markdown"] == body
    exact_sections(result, service)
    row, = result["sections"]
    assert right in row["text"] and first not in row["text"]
    assert 0 < len(row["text"]) <= cap and row.get("quote_eligible", True)
    assert row["read_archive_hint"]["expected_content_sha256"] == sha256(body.encode()).hexdigest()
    assert service.read_archive(**row["read_archive_hint"])["markdown"].startswith(row["text"])


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("query,right,wrong", [
    (LIMIT, INTRO, OTHER),
    ("누리식물원 주간 온실 관람은 무료라는 근거를 원문 그대로 인용해 줘.",
     "누리식물원 주간 온실은 오전 9시에 엽니다.", "야간 온실은 무료가 아니라 8천 원입니다."),
])
async def test_only_neighbour_has_the_requested_field(make, monkeypatch, cap, query, right, wrong):
    body = f"# 이용 안내\n\n{wrong}\n\n{right}"
    service = make([("guide", "이용 안내", body)])
    result = await service.research_web(query, urls=[url("guide")], max_chars_per_section=cap)
    page, = result["pages"]
    assert page["intent_alignment"]["passage_condition_unbound"] is True
    assert page["intent_alignment"]["support_level"] == "weak_unverified"
    row, = result["sections"]
    assert right in row["text"] and wrong not in row["text"]
    assert row["intent_alignment"]["level"] == "weak"
    assert not result["unverified_excerpts"]
    retained = []
    for factor in (1, .8):
        budget = int(research._size(result) * factor) - 1
        monkeypatch.setattr(research, "RESPONSE_BYTES", budget)
        projected = research._bounded(copy.deepcopy(result))
        # With a pinned archive link the first projection may fit just by
        # shortening notices, keeping the original status and exact section.
        assert research._size(projected) <= budget
        exact_sections(projected, service)
        assert not projected["unverified_excerpts"]
        assert all(r == row for r in projected["sections"])
        counts = projected["intent_diagnostics"]["caller_handoff"]["evidence_counts"]
        assert counts["source_passages"] == 0 and counts["weak_sections"] == len(projected["sections"])
        retained.append(len(projected["sections"]))
        if not retained[-1]:
            assert projected["status"] == "partial"
            assert projected["continue"]["offset"] == row["char_range"][0]
    assert retained == [1, 0]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("first,right", [
    ("금요일 달빛 산책은 오후 3시에 출발합니다.", "수요일은 휴관입니다."),
    ("수요일 장터 구경은 오전 10시에 출발합니다.", "수요일 달빛 산책은 취소됐습니다."),
    ("토요일 달빛 산책은 오후 3시에 출발합니다.", "수요일 달빛 산책은 14:00에 출발합니다."),
])
def test_weekday_answer_stays_with_its_event(form, first, right):
    def norm(text):
        return normalize(form, text)

    body = norm(f"# 달빛 산책 안내\n\n{first} {right}")
    _, result = select(norm(START), body)
    row, = result["sections"]
    assert norm(right) in row["text"] and norm(first) not in row["text"]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_elliptical_unknown_credit_keeps_its_source_title_as_context(form):
    query = "〈먼 아침〉의 작가는 누구야? 한 문장을 그대로 인용해 줘."
    body = normalize(form, "# 소장품 안내\n\n판화 〈먼 아침〉의 소장자는 이명철입니다. 작가는 미상입니다.")
    _, result = select(normalize(form, query), body)
    row, = result["sections"]
    assert row["text"] == normalize(form, "작가는 미상입니다.")
    title, = row["scope_evidence"]
    assert title["kind"] == "title" and title["value"] == normalize(form, "〈먼 아침〉")
    assert title["text_sha256"] == sha256(title["value"].encode()).hexdigest()
    assert title["char_range"][1] < row["char_range"][0]
    assert row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("question,body", [
    ("〈먼 아침〉의 작가는 누구야?", "판화 〈먼 아침〉의 소장자는 이명철입니다. 작가는 미상입니다."),
    ("수요일 달빛 산책은 몇 시에 출발하나요?", "월요일 달빛 산책은 오전 3시에 출발합니다. 수요일은 휴관입니다."),
])
def test_an_elliptical_response_stays_a_lead_on_a_high_scoring_page(question, body):
    _, result = select(question, body)
    row, = result["sections"]
    assert row["intent_alignment"] == {"level": "weak", "document_level": "strong"}


def test_a_quote_of_a_correction_remains_a_correction():
    body = f"# 정정 안내\n\n『저녁 뜨락』은 장편소설이 아니라 수필집입니다. {VERDICT}"
    claim = "『비 오는 뜨락』이 장편소설"
    for tail in ("이라는 주장을 반박할 안내를 인용해 줘.", "인지 확인하고 싶어. 원문을 보여 줘."):
        _, result = select(claim + tail, body)
        row, = result["sections"]
        assert VERDICT in row["text"] and "저녁 뜨락" not in row["text"]
        assert row["intent_alignment"]["level"] == "weak"
    _, result = select(claim + "이라는 근거를 원문 그대로 인용해 줘.", body)
    assert not result["sections"]


def test_the_same_price_on_another_session_cannot_cancel_a_local_denial():
    other = "야간 전시는 무료입니다."
    correction = "주간 전시는 무료가 아니라 5천 원입니다."
    body = f"# 관람 안내\n\n{other} {correction}"
    claim = "주간 전시가 무료"
    _, quoted = select(claim + "라는 근거를 그대로 인용해 줘.", body)
    assert not quoted["sections"] and not quoted["alignments"][0]["eligible"]
    for tail in ("라는 말이 맞는지 확인하고 싶어.", "라는 주장을 반박할 자료가 필요해."):
        _, checked = select(claim + tail + " 원문을 인용해 줘.", body)
        row, = checked["sections"]
        assert correction in row["text"] and other not in row["text"]
    # Fewer lexical matches can still lead to an unverified reading hint.
    # Preserve the local correction there without forcing eligibility.
    question = claim + "인지 확인하고 싶어. 원문을 인용해 줘."
    page, check = select(question, body)
    alignment, = check["alignments"]
    excerpt = build_unverified_excerpt(page, alignment, build_query_plan(question))
    assert excerpt["support_level"] == "unverified_lexical_gap"
    assert correction in excerpt["text"] and other not in excerpt["text"]


@pytest.mark.parametrize("query,first,right", [
    ("자수 강좌 신청 마감이 오후 3시 반인지 확인하고 싶어. 그대로 인용해 줘.",
     OTHER, "자수 강좌 신청은 오후 6시에 마감합니다."),
    ("자수 강좌 신청 마감이 오후 3시 반이라는 주장을 반박할 근거를 인용해 줘.",
     OTHER, "자수 강좌 신청은 오후 6시에 마감합니다."),
    ("자수 강좌 신청은 몇 시에 마감하나요? 안내문을 인용해 줘.", OTHER, TARGET),
    (LIMIT, OTHER, "자수 강좌는 상설로 운영합니다. 신청은 15:30에 마감합니다."),
    (LIMIT, OTHER, "자수 강좌가 상설로 운영됩니다."),
    (LIMIT, OTHER, "자수 강좌도 상설로 운영합니다."),
    (LIMIT, OTHER, "## 자수 강좌\n\n신청 마감: 15:30"),
    ("주간 온실 관람은 무료라는 근거를 그대로 인용해 주세요.",
     "야간 온실은 무료가 아니라 4천 원입니다.", "주간 온실은 오전 9시에 엽니다. 관람료는 무료입니다."),
    ("숲속 관찰에 유아도 참여가 가능하다는 근거를 그대로 옮겨 줘.",
     "물새 관찰에는 유아도 참여가 가능합니다.", "숲속 관찰에는 유아도 참여할 수 있습니다."),
    ("숲속 관찰에 유아도 참여가 가능하다는 근거를 그대로 옮겨 줘.",
     "숲속 관찰에는 성인도 참여가 가능합니다.",
     "숲속 관찰에는 유아도 참여할 수 있습니다. 다만, 보호자가 동반해야 합니다."),
    ("화요일 숲속 상영에 현장 입장이 가능하다는 근거를 그대로 인용해 줘.",
     "금요일 숲속 상영은 현장 입장이 가능합니다.", "화요일 숲속 상영은 현장 입장이 가능합니다."),
    (START, "수요일 달빛 산책은 오후 3시에 종료합니다.", "수요일 달빛 산책은 14:00에 출발합니다."),
    (START, "금요일 달빛 산책은 오후 3시에 출발합니다.", "수요일 달빛 산책이 취소됐습니다."),
    (START, "목요일 달빛 산책은 오후 3시에 출발합니다.",
     "수요일 달빛 산책은 취소되지 않습니다. 출발 시각은 14:00입니다."),
    ("수요일 달빛 산책의 장소는 어디인가요? 안내문을 인용해 줘.",
     "목요일 달빛 산책의 장소는 운동장입니다.", "수요일 달빛 산책의 장소는 미정입니다."),
    ("『구름 나무』의 그린이를 알고 싶어. 이름과 역할이 담긴 문장을 그대로 인용해 줄래?",
     "『구름 나무』의 글쓴이는 지소희입니다.", "『구름 나무』의 그린이는 미상입니다."),
])
def test_another_section_cannot_supply_a_value(query, first, right):
    body = f"# 안내\n\n## 다른 소식\n\n{first}\n\n## 이번 소식\n\n{right}"
    _, result = select(query, body)
    row, = result["sections"]
    assert right in row["text"] and first not in row["text"]
    assert row.get("quote_eligible", True)


def test_fallback_preview_cannot_restore_an_unrelated_clock():
    body = f"# 강좌 안내\n\n{OTHER}\n\n{TARGET}"
    page, result = select(LIMIT, body)
    alignment, = result["alignments"]
    weak = dict(alignment, level="weak", support_level="weak_unverified", reason="partial_meaning_support")
    excerpt = build_unverified_excerpt(page, weak, build_query_plan(LIMIT))
    assert TARGET in excerpt["text"] and OTHER not in excerpt["text"]
    assert "오후" in excerpt["missing_terms"] and "오후" not in excerpt["matched_terms"]
    assert excerpt["text"] == body[slice(*excerpt["char_range"])]
    assert excerpt["semantic_truth_verified"] is False


def test_exception_and_same_subject_conflict_are_not_sliced_away():
    for followup in ("단, 주말에는 17:00까지 연장합니다.", "자수 강좌 신청은 17:00에 마감합니다.",
                     "토요일에는 오후 6시에 마감합니다.", "주말에는 오후 6시까지 받습니다."):
        source = f"# 강좌 안내\n\n{OTHER}\n\n{TARGET} {followup}"
        _, result = select(LIMIT, source)
        assert any(TARGET + " " + followup in row["text"] for row in result["sections"])
    assert not select(LIMIT, source, must_include=["빠진 단서"])[1]["sections"]


@pytest.mark.parametrize("fee", ["주간 전시의 관람료는 무료입니다.", "주간 요금은 무료입니다."])
def test_a_following_fee_field_is_part_of_the_answer(fee):
    query = "주간 전시가 무료라는 근거를 원문 그대로 인용해 주세요."
    other = "야간 전시는 유료입니다."
    _, result = select(query, f"주간 전시는 오전 9시부터 엽니다. {fee} {other}")
    row, = result["sections"]
    assert fee in row["text"] and other not in row["text"]
    assert not result["alignments"][0].get("passage_condition_unbound")


def test_oversized_exception_needs_rereading_even_when_the_closing_time_fits():
    qualification = "단, " + "유효한 회원증과 수강증을 미리 발급받은 기존 회원은 " * 26 + "신청할 수 없습니다."
    statement = TARGET + " " + qualification
    source = f"# 신청 안내\n\n{OTHER}\n\n{statement}"
    _, short = select(LIMIT, source)
    row, = short["sections"]
    assert not row["quote_eligible"] and row["quote_omission_reason"] == "incomplete_sentence"
    assert source[slice(*row["sentence_char_range"])] == statement
    _, long = select(LIMIT, source, 3500)
    row, = long["sections"]
    assert statement in row["text"] and row.get("quote_eligible", True)


def test_two_requested_roles_and_separate_credits_do_not_lose_one_side():
    query = "『구름 나무』의 그린이는 누구이고 글쓴이는 누구야? 문장을 인용해 줘."
    author = "『구름 나무』의 글쓴이는 지소희입니다."
    artist = "『구름 나무』의 그린이는 문연준입니다."
    _, result = select(query, f"# 작품 소개\n\n{author} {artist}")
    row, = result["sections"]
    assert author in row["text"] and artist in row["text"]


def test_an_unknown_credit_cannot_inherit_a_title_across_a_paragraph():
    question = "〈먼 아침〉의 작가는 누구야? 한 문장을 그대로 인용해 줘."
    _, result = select(question, "판화 〈먼 아침〉의 소장자는 이명철입니다.\n\n작가는 미상입니다.")
    assert all(not row.get("scope_evidence") for row in result["sections"])
