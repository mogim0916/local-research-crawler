"""A supplied figure and a superseded title require the right local context."""

from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import build_query_plan, build_unverified_excerpt
from test_research_intent import exact_sections, make as make, url


PAD = "\n\n" + "보관함에서 자료를 꺼낼 때에는 기록 번호와 원래 정리된 순서를 확인합니다. " * 106
OLD = "초안에서 들꽃 목공반의 필독 도서는 『나무의 결』 한 권이었다."
NEW = "다시 펴낸 안내서에서 들꽃 목공반은 『숲과 사람』을 필독 도서로 지정했다."
BOOK = "들꽃 목공반의 필독 도서는 『나무의 결』 한 권이라고 들었어요. 지금도 맞나요?"


def pick(question, text, cap=500):
    plan = build_query_plan(question)
    digest = sha256(text.encode()).hexdigest()
    page = {"url": url("bulletin"), "markdown": text, "devdocs": {"content_sha256": digest, "retrieved_at": "now"}}
    result = DevDocs(None, registry=[]).select_sections([page], question, plan=plan, max_chars_per_section=cap)
    doc, = result["alignments"]
    assert not result["warnings"] and not doc["semantic_truth_verified"]
    for row in result["sections"]:
        a, b = row["char_range"]
        left, right = row["section_char_range"]
        assert left <= a < b <= right <= len(text) and b - a <= cap
        assert row["text"] == text[a:b] and row["content_sha256"] == digest
    if not result["sections"]:
        assert not build_unverified_excerpt(page, doc, plan)
    return result["sections"]


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("ending", ["인용할 출처를 찾아줘.", "구절을 발췌해 주세요.", "문장을 그대로 보여 줘."])
@pytest.mark.parametrize("claim,source,missing,actual", [
    ("은빛 사진전의 작품 신청을 {}에 마감한다는 ", "은빛 사진전의 작품 신청은 {}에 마감합니다.", "5월 3일", "5월 13일"),
    ("연화 공모전의 제출을 {}에 마감한다는 ", "연화 공모전의 제출은 {}에 마감합니다.", "1월 8일", "11월 8일"),
    ("모래 연구반의 첫 강연이 {}에 시작된다는 ", "모래 연구반의 첫 강연은 {}에 시작됩니다.", "오전 1시", "오전 11시"),
    ("두레 도서관 독서반의 등록자가 {}이라는 ", "두레 도서관 독서반의 등록자는 {}입니다.", "8명", "28명"),
    ("노을 회관의 관람료가 {}이라는 ", "노을 회관의 관람료는 {}입니다.", "800원", "1,800원"),
])
def test_substring_is_not_the_value_of_an_asserted_quotation(claim, source, missing, actual, ending, cap):
    statement = source.format(actual)
    assert not pick(claim.format(missing) + ending, statement, cap)
    row, = pick(claim.format(actual) + ending, statement, cap)
    assert statement in row["text"]
    # A check can use a source saying something different.
    assert pick(claim.format(missing) + "말이 맞나요?", statement, cap)


@pytest.mark.parametrize("request_value,body", [
    ("5월 2일", "은빛 사진전의 접수는 5월 2일에 시작하고 5월 12일에 마감합니다."),
    ("오후 2시", "은빛 사진전의 접수는 오후 2시에 시작해 오후 6시에 마감합니다."),
    ("5월 2일", "은빛 사진전의 접수는 5월 2일에 시작합니다."),
])
def test_a_start_is_not_proof_of_a_deadline(request_value, body):
    q = f"은빛 사진전의 접수를 {request_value}에 마감한다는 인용 출처를 찾아 줘."
    for row in pick(q, body):
        assert row["intent_alignment"]["level"] == "weak" and row["text"] == body


@pytest.mark.parametrize("neighbour", [
    "가을 마을 사진전의 풍경화 접수 인원은 38명입니다.",
    "가을 마을 사진전의 풍경화 접수는 5월 3일에 시작합니다.",
    "가을 마을 사진전의 인물화 접수는 5월 3일에 마감합니다.",
])
@pytest.mark.parametrize("reverse", [False, True])
def test_a_neighbour_cannot_license_the_wrong_deadline(neighbour, reverse):
    q = "가을 마을 사진전의 풍경화 접수를 5월 3일에 마감한다는 구절을 발췌해 줘."
    target = "가을 마을 사진전의 풍경화 접수는 5월 13일에 마감합니다."
    pair = [target, neighbour]
    for row in pick(q, "\n\n".join(pair[::-1] if reverse else pair)):
        assert row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("cap", [500, 3500])
def test_a_disagreement_does_not_switch_to_a_distant_subject_with_the_suggested_value(cap):
    q = "들국화 마을 공예반의 도자기 체험 접수를 9월 7일에 마감한다는 구절을 발췌해 줘."
    neighbour = "들국화 마을 오후 전시 접수는 9월 7일에 마감합니다."
    answer = "들국화 마을 공예반의 도자기 체험 접수는 9월 17일에 마감합니다."
    row, = pick(q, neighbour + PAD + "\n\n" + answer, cap)
    assert row["text"] == answer and row["intent_alignment"]["level"] == "weak"


def test_quantities_and_dates_remain_scoped_to_their_own_fields():
    q = "산들 공방의 입회 인원이 37명이라는 인용 출처를 찾는다."
    body = "산들 공방의 입회 인원은 73명이고 탈퇴 인원은 37명이다."
    assert all(r["intent_alignment"]["level"] == "weak" for r in pick(q, body))
    q = "7월 3일에 접수한 산들 공방의 입회 인원은 몇 명인가요?"
    first = "7월 13일에 접수한 산들 공방의 입회 인원은 37명이다."
    right = "7월 3일에 접수한 산들 공방의 입회 인원은 73명이다."
    assert pick(q, first + " " + right + PAD)[0]["text"] == right


def test_a_year_as_an_answer_is_different_from_a_year_identifying_a_count():
    q = "‘들꽃 도서관의 첫 개관일은 2011년이다’ 이 주장을 반박하는 자료를 인용해 줘."
    assert pick(q, "들꽃 도서관의 첫 개관일은 2021년이다.")
    assert not pick(q, "들꽃 도서관의 첫 개관일은 2011년이다.")
    count = "‘들꽃 도서관의 2011년 이용자는 32명이다’ 이 주장을 반박하는 자료를 인용해 줘."
    assert not pick(count, "들꽃 도서관의 2021년 이용자는 23명이다.")


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("older", ["초안", "구판", "이전 판", "개정 전 안내서"])
@pytest.mark.parametrize("reverse", [False, True])
def test_a_different_assigned_title_can_supersede_an_earlier_one(older, form, reverse):
    entries = [OLD.replace("초안", older), NEW]
    span = normalize(form, "\r\n\r\n".join(entries[::-1] if reverse else entries))
    row, = pick(normalize(form, BOOK), PAD + "\n\n" + span + PAD)
    assert row["text"] == span and row["intent_alignment"]["level"] == "weak"
    assert row.get("quote_eligible", True)


@pytest.mark.parametrize("cap", [500, 3500])
async def test_current_instruction_and_historical_check_reopen_their_exact_spans(make, cap):
    span = OLD + "\n\n" + NEW
    source = "# 들꽃 목공반 독서 목록\n\n" + span + PAD
    svc = make([("bulletin", "공지", source)])
    for question, answer in [(BOOK, span), ("들꽃 목공반의 필독 도서 제목을 알려 줘.", NEW)]:
        reply = await svc.research_web(question, urls=[url("bulletin")], max_chars_per_section=cap)
        exact_sections(reply, svc)
        assert not reply["unverified_excerpts"] and len(svc.fetcher.calls) == 1
        row, = reply["sections"]
        assert row["text"] == answer
        assert svc.read_archive(**row["read_archive_hint"])["markdown"].startswith(answer)
        note = reply["intent_diagnostics"]["caller_handoff"]
        assert note["verification_required"] and not note["semantic_truth_verified"]
        if question == BOOK:
            assert note["evidence_counts"]["weak_sections"] == 1 and not note["evidence_counts"]["source_passages"]


@pytest.mark.parametrize("other", [
    NEW.replace("들꽃", "물빛"),
    NEW.replace("필독 도서", "참고 자료"),
    "## 다른 강의\n\n" + NEW,
    "~~" + NEW + "~~",
    "\x60" + NEW + "\x60",
    "안내서에서 들꽃 목공반의 『숲과 사람』은 필독 도서 목록을 해설한 문서다.",
])
def test_unrelated_or_non_prose_titles_cannot_be_attached(other):
    row, = pick(BOOK, OLD + "\n\n" + other + PAD)
    assert row["text"] == OLD and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("explanation", [
    "행사는 열리지 않아 시작 시각을 확인할 수 없습니다.",
    "행사는 개최되지 않았으므로 시작 시간을 알 수 없습니다.",
])
def test_known_negative_premise_survives_an_unknown_time(explanation):
    body = "참빛 공방의 개막 " + explanation
    claim = "‘참빛 공방의 개막 행사는 오전 9시에 시작한다’ "
    refute = claim + "이 주장을 반박하는 근거만 인용해 줘."
    row, = pick(refute, body)
    assert row["text"] == body and row["intent_alignment"]["level"] == "weak"
    assert not pick(claim + "이 주장을 지지하는 근거만 인용해 줘.", body)
    assert not pick(refute, "참빛 공방의 개막 행사 시작 시간은 아직 미정입니다.")


@pytest.mark.parametrize("note", [
    "그 내용은 오기였습니다. 실제 행사는 없습니다.",
    "새 안내문에서는 해당 행사가 없다고 정정합니다.",
    "그날은 휴관했습니다.",
])
def test_undated_denial_after_obsolete_date_stays_visible(note):
    previous = "옛 공고에는 별빛 축제가 6월 23일에 열린다고 적혀 있다."
    q = "별빛 축제가 6월 23일에 열린다고 들었어요. 지금도 맞나요?"
    pair = previous + "\n\n" + note
    row, = pick(q, pair + PAD)
    assert row["text"] == pair and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("other", ["매점은 운영하지 않았다.", "선물을 지급하지 않았다."])
def test_a_negation_of_another_subject_does_not_revive_an_old_schedule(other):
    previous = "옛 공고에는 별빛 축제가 6월 23일에 열린다고 적혀 있다."
    q = "별빛 축제가 6월 23일에 열린다고 들었어요. 지금도 맞나요?"
    row, = pick(q, previous + "\n\n" + other + PAD)
    assert row["text"] == previous and row["intent_alignment"]["level"] == "weak"
