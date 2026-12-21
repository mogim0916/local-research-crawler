"""Local controls for narrowing a Korean question to an attributable source span."""

from copy import deepcopy
from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler import _korean_passages as passages, universal_research as research
from local_crawler._korean_work_credit import work_evidence
from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import build_query_plan, build_unverified_excerpt, evaluate_document_alignment
from test_research_intent import exact_sections, make as make, url


FILL = "\n\n" + "열람실에서는 신청한 기록의 번호를 먼저 확인해 주세요. " * 145
QUESTION = "2023년 다래 도서관의 이용자는 몇 명인가요?"
RIVAL = "2023년 새봄 도서관의 이용자는 72명입니다."
ANSWER = "다래 도서관은 2023년에 총 19명이 이용했습니다."
FACT = "다래 도서관의 2023년 이용자는 19명이다"
TRIP = "월요일 솔숲 기행은 몇 시에 출발하나요?"
NOTICE = "월요일 솔숲 기행은 오후 1시에 출발합니다."
OTHER = "목요일 솔숲 기행은 오전 9시에 출발합니다."
BOOK = "『바람의 정원』 한국어판의 첫 발행 연도는 1997년이라는 근거를 인용해 줘."


def request(direction, statement=FACT):
    return f"‘{statement}’ 이 주장을 {direction}하는 근거만 찾아 줘."


def page(body):
    return {"url": url("guide"), "markdown": body, "title": "열람 기록",
            "devdocs": {"content_sha256": sha256(body.encode()).hexdigest(), "retrieved_at": "now"}}


def read(query, body, cap=500):
    source = page(body)
    result = DevDocs(None, registry=[]).select_sections(
        [source], query, plan=build_query_plan(query), max_chars_per_section=cap, max_sections=1)
    assert not result["warnings"]
    assert result["alignments"][0]["semantic_truth_verified"] is False
    for row in result["sections"]:
        a, b = row["char_range"]
        left, right = row["section_char_range"]
        assert 0 <= left <= a < b <= right <= len(body) and b - a <= cap
        assert row["text"] == body[a:b] and row["content_sha256"] == source["devdocs"]["content_sha256"]
    return result["sections"]


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("form,reverse", [("NFC", True), ("NFD", False)])
@pytest.mark.parametrize("query,right,other", [
    (QUESTION, ANSWER, RIVAL),
    (QUESTION, ANSWER.replace("다래 도서관", "다래도서관"), RIVAL.replace("새봄 ", "")),
    (QUESTION, "## 다래 도서관\r\n\r\n2023년에 총 19명이 이용했습니다.",
     "## 새봄 도서관\r\n\r\n2023년 이용자는 72명입니다."),
    ("09월 07일 산들 강좌의 시작 시각은 언제인가요?",
     "9월 7일 산들 강좌는 18:10에 시작합니다.", "9월 8일 산들 강좌의 시작 시각은 13:30입니다."),
    ("9월 7일 산들 강좌의 시작 시각은 언제인가요?",
     "## 9월 7일\r\n\r\n산들 강좌는 18:10에 시작합니다.", "## 9월 8일\r\n\r\n산들 강좌의 시작 시각은 13:30입니다."),
    ("9월 7일 산들 강좌 예약 시작 시각은 언제인가요?",
     "9월 7일 산들 강좌 예약은 18:10에 시작합니다.", "9월 8일 산들 강좌 예약 시작 시각은 13:30입니다."),
    ("단풍 회관 오후 공연의 시작 시각을 알려 주세요.",
     "단풍 회관 오후 공연은 18시입니다.", "단풍 회관 오전 공연의 시작 시각은 10시입니다."),
    ("단풍 회관 오후 공연의 시작 시각을 알려 주세요.",
     "단풍 회관 공연은 18:00에 시작합니다.", "단풍 회관 공연의 시작 시각은 오전 10시입니다."),
])
def test_named_condition_survives_the_more_literal_neighbour(query, right, other, form, reverse, cap):
    separator = "\r\n\r\n" if right.startswith("#") else " "
    group = separator.join([other, right] if reverse else [right, other])
    source = normalize(form, FILL + "\n\n" + group + FILL)
    row, = read(normalize(form, query), source, cap)
    assert row["text"] == normalize(form, right)


def test_unresolved_and_missing_scope_do_not_license_the_first_value():
    other = RIVAL.replace("새봄", "다래")
    row, = read(QUESTION, ANSWER + " " + other + FILL)
    assert ANSWER in row["text"] and other in row["text"]
    assert row["intent_alignment"]["level"] == "weak"
    for body in [RIVAL, RIVAL.replace("새봄 ", "")]:
        assert all(row["intent_alignment"]["level"] == "weak" for row in read(QUESTION, body + FILL))


@pytest.mark.parametrize("irrelevant", ["등록과 무관하게", "등록과 관계없이"])
def test_a_matching_number_can_be_explicitly_independent_of_the_requested_field(irrelevant):
    statement = "해솔 센터의 등록 인원은 37명이다"
    other = f"해솔 센터는 {irrelevant} 37명을 인터뷰했다."
    body = other + FILL + "\n\n~~해솔 센터의 등록 인원은 37명이다.~~"
    assert not read(request("지지", statement), body)
    answer = "해솔 센터에 등록한 인원은 31명이다."
    row, = read(request("반박", statement), other + FILL + "\n\n" + answer)
    assert row["text"] == answer


def test_a_distant_heading_is_not_silently_transferred_to_a_standalone_preview():
    answer = "2023년에 총 19명이 이용했습니다."
    source = page("## 새봄 도서관\n\n" + RIVAL + "\n\n## 다래 도서관" + FILL + "\n\n" + answer)
    plan = build_query_plan(QUESTION)
    result = DevDocs(None, registry=[]).select_sections([source], QUESTION, plan=plan, max_chars_per_section=500)
    row, = result["sections"]
    assert row["text"] == answer and row["heading_path"][-1] == "다래 도서관"
    assert row["intent_alignment"]["level"] == "weak"
    weak = dict(result["alignments"][0], level="weak", support_level="weak_unverified",
                reason="partial_meaning_support")
    assert build_unverified_excerpt(source, weak, plan) is None


@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("query,first,answer", [
    (TRIP, OTHER, NOTICE + " 모든 일정은 취소됐습니다."),
    (TRIP, OTHER, NOTICE + " 새 출발 시각은 오후 6시입니다."),
    (request("지지"), RIVAL, FACT + ". 실제 인원은 43명으로 수정됐습니다."),
    ("주간 수목원은 무료인가요?", "야간 수목원은 유료입니다.",
     "주간 수목원은 무료입니다. 등록된 회원만 무료입니다. 미가입자는 8천 원입니다."),
])
async def test_full_qualification_survives_selection_reopening_and_projection(
        make, monkeypatch, query, first, answer, cap):
    source = f"# 이용 안내\n\n{first} {answer}{FILL}"
    service = make([("guide", "이용 안내", source)])
    result = await service.research_web(query, urls=[url("guide")], max_chars_per_section=cap)
    assert not result["unverified_excerpts"] and not result["failed_urls"]
    row, = result["sections"]
    assert row["text"] == answer and row["intent_alignment"]["level"] == "weak"
    assert service.read_archive(**row["read_archive_hint"])["markdown"].startswith(answer)
    monkeypatch.setattr(research, "RESPONSE_BYTES", research._size(result) - 128)
    for response in (result, research._bounded(deepcopy(result))):
        exact_sections(response, service)
        assert all(s == row for s in response["sections"])
        handoff = response["intent_diagnostics"]["caller_handoff"]
        assert handoff["verification_required"] and not handoff["semantic_truth_verified"]
        assert handoff["evidence_counts"]["source_passages"] == 0


def test_another_days_cancellation_is_separate_and_a_long_correction_is_not_a_quote():
    row, = read(TRIP, OTHER + " " + NOTICE + " 수요일 솔숲 기행은 취소됐습니다.")
    assert row["text"] == NOTICE
    qualified = NOTICE + " 실제 출발 시각은 " + "참가 신청서와 안내장의 " * 55 + "기록대로 오후 4시로 변경됐습니다."
    source = OTHER + " " + qualified
    row, = read(TRIP, source)
    assert not row["quote_eligible"] and row["quote_omission_reason"] == "incomplete_sentence"
    assert source[slice(*row["sentence_char_range"])] == qualified
    full, = read(TRIP, source, 3500)
    assert full["text"] == qualified


@pytest.mark.parametrize("left,right", [
    ("\x60", "\x60"), ("\x60\x60", "\x60\x60"), ("~~", "~~"), ("“", "”"), ("‘", "’"), ('"', '"'), ("", ""),
])
def test_a_withdrawn_example_does_not_escape_its_delimiters(left, right):
    lead = "지난 공지입니다." if left else "예시입니다."
    example = left + lead + "\r\n" + FACT + ". 실제 내용과 다릅니다." + right
    body = RIVAL + "\n\n" + example
    assert not read(request("지지"), body)
    row, = read(QUESTION, body + FILL + "\n\n" + ANSWER)
    assert row["text"] == ANSWER


@pytest.mark.parametrize("verdict", ["거짓이다", "사실이 아니다", "허위다", "사실무근이다", "사실과 다르다", "틀렸다"])
def test_a_verdict_and_its_reported_proposition_have_different_polarity(verdict):
    claim = FACT.removesuffix("이다") + "이라는 주장은 "
    body = claim + verdict + "."
    assert not read(request("지지"), body)
    refutation, = read(request("반박"), body)
    assert refutation["text"] == body
    confirmed = claim + "사실이다."
    assert read(request("지지"), confirmed) and not read(request("반박"), confirmed)


@pytest.mark.parametrize("verdict", ["거짓이 아니다", "확인 중이다", "허위로 알려졌다"])
def test_an_unresolved_report_cannot_be_decided_by_equal_numbers(verdict):
    source = FACT.removesuffix("이다") + "이라는 주장은 " + verdict + "."
    for direction in ["지지", "반박"]:
        assert all(r["intent_alignment"]["level"] == "weak" for r in read(request(direction), source))


@pytest.mark.parametrize("claim,source,correct", [
    ("은행 문고 이용자 수 감소폭은 6%다", "은행 문고 이용자 수는 6% 감소했다.", "지지"),
    ("나루천 수위는 기준보다 7cm 낮다", "나루천 수위는 기준보다 7cm 높다.", "반박"),
])
def test_direction_is_not_just_the_magnitude(claim, source, correct):
    for direction in ["지지", "반박"]:
        rows = read(request(direction, claim), source)
        assert bool(rows) == (direction == correct)


def test_an_unsigned_magnitude_does_not_decide_a_comparison():
    source = "나루천 수위는 기준과 7cm 차이가 난다."
    for direction in ("지지", "반박"):
        row, = read(request(direction, "나루천 수위는 기준보다 7cm 낮다"), source)
        assert row["text"] == source and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("counter", ["장", "상자", "통", "그루"])
def test_the_output_length_is_not_a_support_request(counter):
    query = f"올해 물길 마을에 도착한 물품은 몇 {counter}이야? 원문 한 문장만 인용해 줘."
    answer = "올해 물길 마을에 도착한 물품은 아직 미집계입니다."
    row, = read(query, answer)
    assert answer in row["text"]


@pytest.mark.parametrize("field", ["대출자 수는", "연령은", "등록 인원은"])
def test_a_separate_unknown_does_not_suppress_an_explicit_count(field):
    source = FACT + f". 다만, {field} 미정입니다."
    row, = read(request("지지"), source)
    assert row["text"] == source
    assert not read(request("지지"), source.replace(field, "이용자 수는"))


@pytest.mark.parametrize("query,a,b", [
    ("다래 도서관의 2023년과 2024년 이용자 수를 비교해 주세요.", ANSWER, RIVAL.replace("새봄", "다래").replace("2023", "2024")),
    ("월요일 솔숲 기행은 몇 시에 출발하고 종료하나요?", NOTICE, "월요일 솔숲 기행은 오후 7시에 종료합니다."),
    ("『바람의 정원』의 그린이는 누구야? 글쓴이도 알려 줘. 원문을 인용해 줘.",
     "『바람의 정원』의 그린이는 주하늘입니다.", "『바람의 정원』의 글쓴이는 유재인입니다."),
])
def test_two_comparable_answers_are_not_narrowed_to_one(query, a, b):
    for cap in (500, 3500):
        row, = read(query, a + " " + b + FILL, cap)
        assert a in row["text"] and b in row["text"]


def test_checking_one_statement_against_the_original_is_not_a_two_subject_comparison():
    question = "아래 한 문장을 원문과 비교해 줘.\n" + FACT + "."
    row, = read(question, RIVAL + FILL + "\n\n" + ANSWER)
    assert row["text"] == ANSWER


@pytest.mark.parametrize("label", ["한국어판", "우리말판"])
@pytest.mark.parametrize("action", ["처음 출간했다", "초판을 발행했다"])
def test_a_language_alias_does_not_merge_other_editions(label, action):
    source = f"『바람의 정원』 {label}은 1997년에 {action}."
    assert work_evidence(BOOK, source).bound is True
    assert work_evidence(BOOK, source.replace("1997", "1999")).conflict == "quotation_attribute_mismatch"
    assert read(BOOK, source)[0]["text"] == source
    for other in ("국내판", "번역판", "일본어판"):
        assert not read(BOOK, source.replace(label, other))


def test_credit_and_publication_readers_use_the_same_language_label():
    query = "『여름 숲』 한국어판 번역자가 정하늘이라는 근거를 한 줄 따 줘."
    assert work_evidence(query, "『여름 숲』 우리말판 번역자는 정하늘이다.").bound
    assert not work_evidence(query, "『여름 숲』 국내판 번역자는 정하늘이다.").bound


def test_candidate_work_is_request_local_and_a_timeout_cannot_decide_a_claim(monkeypatch):
    calls = []
    original = passages._match_statement

    def track(wanted, index, row):
        calls.append(index)
        return original(wanted, index, row)

    monkeypatch.setattr(passages, "_match_statement", track)
    plan = build_query_plan(QUESTION)
    body = ANSWER + "\n" + (RIVAL + "\n") * 512
    source = page(body)
    document = evaluate_document_alignment(source, plan)
    first = list(calls)
    assert len(first) == 2
    chosen = DevDocs(None, registry=[]).select_sections([source], QUESTION, plan=plan, max_chars_per_section=500)
    assert chosen["sections"][0]["text"] == ANSWER
    weak = dict(document, level="weak", support_level="weak_unverified", reason="partial_meaning_support")
    assert build_unverified_excerpt(source, weak, plan)["text"] == ANSWER
    assert calls == first
    assert not build_query_plan(QUESTION)._passage_cache
    replacement = body.replace("19명", "51명")
    focus = passages.korean_passage(plan, replacement)
    assert "51명" in replacement[focus.start:focus.end] and len(calls) == 4

    calls.clear()
    support = build_query_plan(request("지지"))
    source = page("\n".join(RIVAL.replace("72명", f"{i}명") for i in range(300)) + "\n" + ANSWER)
    aborted = evaluate_document_alignment(source, support, expired=lambda: len(calls) >= 10)
    assert 10 <= len(calls) < 50 and not support._passage_cache
    assert not aborted.get("passage_condition_unbound")
    assert evaluate_document_alignment(source, support)["eligible"]


def test_repeated_notice_checks_only_reuse_the_same_budget_condition(monkeypatch):
    query = "목공 강좌 신청은 몇 시에 마감하나요? 공지를 인용해 줘."
    body = "목공 강좌 신청은 16:00에 마감합니다."
    plan = build_query_plan(query)
    calls = []
    original = passages._deadline

    def count(*args):
        calls.append(True)
        return original(*args)

    monkeypatch.setattr(passages, "_deadline", count)
    assert passages.korean_passage(plan, body) is None
    assert passages.korean_passage(plan, body, {}, maximum=500) is None
    assert len(calls) == 1
    forced = passages.korean_passage(plan, body, {}, maximum=0)
    assert body[forced.start:forced.end] == body and len(calls) == 2
