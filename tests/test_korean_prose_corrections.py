"""A historical quotation needs the author's correction and a local subject."""

from copy import deepcopy
from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler import _korean_passages as passages, universal_research as research
from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import build_query_plan, build_unverified_excerpt
from test_research_intent import exact_sections, make as make, url


PAD = "\n\n" + "열람실에서는 안내 데스크에 자료 번호를 적은 쪽지를 내고 원본의 위치를 확인합니다. " * 99
DEADLINE = "여린잎 목공 교실은 4월 16일에 접수를 마친다"
NOTE = "예전 신청 안내문의 오류."
BEFORE = "여린잎 목공 교실은 4월 16일에 접수를 마칩니다."
AFTER = "현재 공지에서는 여린잎 목공 교실 접수 마감일을 4월 12일로 밝혔습니다."
PAIR = NOTE + " " + BEFORE + "\n\n" + AFTER


def ask(claim, mode):
    return f"‘{claim}’ " + {
        "check": "이 말이 맞나요? 원문을 보여 주세요.",
        "support": "이 주장을 지지하는 근거만 인용해 주세요.",
        "refute": "이 주장을 반박하는 근거만 인용해 주세요.",
    }[mode]


def choose(q, body, cap=500):
    digest = sha256(body.encode()).hexdigest()
    page = {"url": url("notice"), "markdown": body, "devdocs": {"content_sha256": digest, "retrieved_at": "now"}}
    plan = build_query_plan(q)
    result = DevDocs(None, registry=[]).select_sections([page], q, plan=plan, max_chars_per_section=cap)
    doc, = result["alignments"]
    assert not doc["semantic_truth_verified"] and not result["warnings"]
    for row in result["sections"]:
        a, b = row["char_range"]
        left, right = row["section_char_range"]
        assert left <= a < b <= right <= len(body) and b - a <= cap
        assert body[a:b] == row["text"] and row["content_sha256"] == digest
    if not result["sections"]:
        assert not build_unverified_excerpt(page, doc, plan)
    return result["sections"]


@pytest.mark.parametrize("mode", ["check", "refute"])
@pytest.mark.parametrize("cap", [500, 3500])
@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_error_label_and_new_deadline_survive_paragraphs(mode, cap, form):
    source = "# 공방 소식" + PAD + "\n\n" + PAIR + PAD
    text = normalize(form, source.replace("\n", "\r\n"))
    row, = choose(normalize(form, ask(DEADLINE, mode)), text, cap)
    assert row["text"] == normalize(form, PAIR.replace("\n", "\r\n"))
    assert row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("label", ["당초 공고의 오기.", "초안의 잘못된 날짜.", "정정 전 표기."])
@pytest.mark.parametrize("sep", [" ", "\n", "\n\n"])
def test_a_label_is_not_separated_from_the_old_fact(label, sep):
    pair = label + " " + BEFORE + sep + AFTER
    row, = choose(ask(DEADLINE, "check"), pair + PAD)
    assert row["text"] == pair
    assert not choose(ask(DEADLINE, "support"), pair + PAD)


@pytest.mark.parametrize("cap", [500, 3500])
async def test_archive_handoff_preserves_the_whole_revision_on_a_cached_read(make, cap, monkeypatch):
    body = "# 수강 공지\n\n" + PAIR + PAD
    service = make([("notice", "수강 공지", body)])
    for mode in ["check", "refute", "support"]:
        result = await service.research_web(ask(DEADLINE, mode), urls=[url("notice")], max_chars_per_section=cap)
        assert not result["failed_urls"] and not result["unverified_excerpts"]
        assert result["pages"][0]["cached"] == (mode != "check")
        assert len(service.fetcher.calls) == 1
        if mode == "support":
            assert not result["sections"]
            continue
        row, = result["sections"]
        assert row["text"] == PAIR
        assert service.read_archive(**row["read_archive_hint"])["markdown"].startswith(PAIR)
        with monkeypatch.context() as patch:
            patch.setattr(research, "RESPONSE_BYTES", research._size(result) - 128)
            projected = research._bounded(deepcopy(result))
        for response in [result, projected]:
            exact_sections(response, service)
            handoff = response["intent_diagnostics"]["caller_handoff"]
            assert handoff["verification_required"] and not handoff["semantic_truth_verified"]
            assert handoff["evidence_counts"]["source_passages"] == 0
            assert all(section == row for section in response["sections"])


def test_the_disputed_date_is_not_an_event_selector():
    claim = "나무반 신청 마감일은 5월 8일이다"
    new = "나무반 신청 마감일은 5월 11일이다."
    assert choose(ask(claim, "refute"), new)[0]["text"] == new
    assert not choose(ask(claim, "support"), new)
    assert choose(ask(claim.replace("8일", "11일"), "support"), new)
    dated = "5월 8일 나무반 강습은 14시에 시작합니다."
    different = "5월 11일 나무반 강습은 16시에 시작합니다."
    row, = choose("5월 8일 나무반 강습은 몇 시에 시작하나요?", different + " " + dated + PAD)
    assert row["text"] == dated


def test_a_confirmed_current_date_has_independent_support_in_either_source_order():
    q = ask(DEADLINE.replace("16일", "12일"), "support")
    previous = "지난 공지에는 여린잎 목공 교실 접수 마감일이 4월 16일이라고 적혀 있었다."
    for pair in [previous + "\n\n" + AFTER, AFTER + "\n\n" + previous]:
        row, = choose(q, pair + PAD)
        assert row["text"] == AFTER


def test_calendar_date_keeps_distinct_sessions_separate():
    query = "6월 12일 푸른뜰 신청은 몇 시에 마감하나요?"
    answer = "6월 12일 푸른뜰 신청은 오후 1시에 마감합니다."
    other = "6월 13일 푸른뜰 신청은 오후 6시에 마감합니다."
    row, = choose(query, other + "\n\n" + answer + PAD)
    assert row["text"] == answer


@pytest.mark.parametrize("verb", ["신청", "등록", "접수"])
def test_a_count_date_remains_a_filter_even_before_an_application_verb(verb):
    q = f"7월 6일에 {verb}한 구름 교실 수강생은 몇 명인가요?"
    answer = f"7월 6일에 {verb}한 구름 교실 수강생은 총 19명입니다."
    other = f"7월 7일에 {verb}한 구름 교실 수강생은 25명입니다."
    row, = choose(q, other + " " + answer + PAD)
    assert row["text"] == answer


@pytest.mark.parametrize("denial", ["그러나 이 공지는 사실이 아니다.", "이 안내는 거짓입니다."])
def test_a_later_verdict_negates_the_date_claim_even_without_a_new_value(denial):
    source = BEFORE + "\n\n" + denial
    assert not choose(ask(DEADLINE, "support"), source)
    assert choose(ask(DEADLINE, "refute"), source + PAD)[0]["text"] == source


def test_an_explicitly_erroneous_quote_is_only_a_lead_for_a_refutation():
    labelled = NOTE + " " + BEFORE
    row, = choose(ask(DEADLINE, "refute"), labelled + PAD)
    assert row["text"] == labelled and row["intent_alignment"]["level"] == "weak"
    assert not choose(ask(DEADLINE, "support"), labelled + PAD)


@pytest.mark.parametrize("mode", ["check", "refute"])
@pytest.mark.parametrize("claim,old,new", [
    ("들풀 관측단의 등록 인원은 38명이다", "종전 기록의 착오. 들풀 관측단 등록 인원은 38명이다.",
     "다시 확인한 들풀 관측단의 등록 인원은 83명이다."),
    ("산새 모임이 오후 5시에 시작된다", "초안에는 산새 모임이 오후 5시에 시작된다고 쓰여 있다.",
     "실제 산새 모임의 시작 시각은 오후 3시다."),
    ("『새벽빛』의 삽화는 문해솔이 그렸다", "수정 전 기록. 『새벽빛』의 그림은 문해솔이 그렸다.",
     "정정: 『새벽빛』의 삽화는 전호수가 그렸다."),
    ("향나무 전시관은 목요일에 야간 해설을 한다", "향나무 전시관은 목요일에 야간 해설을 합니다.",
     "현재 향나무 전시관은 야간 해설을 운영하지 않습니다."),
    ("네모 광장 영화제는 토요일에 열린다", "지난 공고에는 네모 광장 영화제가 토요일에 열린다고 적혀 있다.",
     "네모 광장 영화제는 올해 열리지 않았습니다."),
    ("차밭 오솔길 탐방은 오후 3시에 출발한다", "차밭 오솔길 탐방은 오후 3시에 출발합니다.",
     "이번 주에는 탐방 자체가 취소되었습니다."),
])
def test_useful_negation_or_correction_is_not_lost_to_the_claim(mode, claim, old, new):
    source = PAD + "\n\n" + old + "\n\n" + new + PAD
    for cap in (500, 3500):
        row, = choose(ask(claim, mode), source, cap)
        assert new in row["text"]
        if old in row["text"]:
            assert old + "\n\n" + new in row["text"]


@pytest.mark.parametrize("new", [
    "수정: 접수는 4월 12일까지만 받습니다.",
    "실제 접수 마감일은 4월 12일입니다.",
    "앞의 날짜는 잘못된 표기입니다. 현재는 4월 12일까지 신청해야 합니다.",
])
def test_an_elliptical_correction_cannot_be_quoted_as_an_independent_fact(new):
    pair = BEFORE + "\n\n" + new
    row, = choose(ask(DEADLINE, "check"), pair + PAD)
    assert row["text"] == pair
    assert row["intent_alignment"]["level"] == "weak"


def test_an_oversized_revision_must_be_reopened_before_quoting_the_prefix():
    note = "정정: " + "외부 참가자가 접수한 내역과 내부 대장을 여러 번 비교한 뒤 " * 25 + "접수를 4월 12일에 마쳤습니다."
    pair = BEFORE + "\n\n" + note
    row, = choose(ask(DEADLINE, "check"), pair)
    assert not row["quote_eligible"] and row["quote_omission_reason"] == "incomplete_sentence"
    assert pair[slice(*row["sentence_char_range"])] == pair
    assert note in choose(ask(DEADLINE, "check"), pair, 3500)[0]["text"]


def test_a_self_contained_replacement_can_fit_when_a_history_does_not():
    pair = NOTE + " 여린잎 목공 교실은 " + "신청받은 의견을 정리하고 " * 55 + "4월 16일에 접수를 마칩니다.\n\n" + AFTER
    short, = choose(ask(DEADLINE, "check"), pair)
    assert short["text"] == AFTER
    full, = choose(ask(DEADLINE, "check"), pair, 3500)
    assert full["text"] == pair


@pytest.mark.parametrize("status", ["잠정", "예비", "임시"])
def test_a_provisional_result_is_not_evidence_of_a_final_one(status):
    claim = "고운 공방의 항목별 점수는 최종 49점이다"
    planned = f"고운 공방의 항목별 점수는 {status} 49점이다."
    final = claim + "."
    assert not choose(ask(claim, "support"), planned)
    assert choose(ask(claim, "check"), planned)[0]["text"] == planned
    assert choose(ask(claim, "support"), final)
    assert choose(ask(claim.replace("최종", status), "support"), planned)


def test_an_unresolved_final_result_remains_available_for_neutral_reading():
    question = "하천 연구반의 모래 입자를 3등급으로 최종 분류했다고 합니다. 이를 입증해 주세요."
    sentence = "하천 연구반은 모래 입자를 3등급으로 잠정 분류했고 최종 등급은 정하지 못했다."
    assert not choose(question, sentence)
    assertion = "하천 연구반은 모래 입자를 3등급으로 최종 분류했다."
    assert choose(question, assertion)
    check = "하천 연구반에서 모래 입자를 3등급으로 최종 분류했는지 확인해 주세요."
    row, = choose(check, sentence)
    assert sentence in row["text"] and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("yes,no", [
    ("그림은", "문구는"), ("삽화는", "글귀는"), ("일러스트는", "문안은"), ("글씨는", "그림은"),
])
def test_an_illustrator_and_a_writer_are_separate_even_without_a_marked_title(yes, no):
    prefix = "오솔길 산책로 안내판의 "
    tail = " 하늘이가 직접 만들었다."
    claim = prefix + yes + tail[:-1]
    right, wrong = claim + ".", prefix + no + tail
    q = claim + "는 말의 증거를 보여 주세요."
    assert not choose(q, wrong)
    assert choose(q, right)
    row, = choose(q, wrong + "\n\n" + right + PAD)
    assert row["text"] == right


def test_author_and_task_must_match_even_if_another_task_includes_the_name():
    claim = "단풍 공원 기념판의 그림을 조하늘이 혼자 완성했다"
    source = "단풍 공원 기념판의 삽화는 전수영이 완성했고 문구는 조하늘이 완성했다."
    assert not choose(ask(claim, "support"), source)
    assert choose(ask(claim, "refute"), source)[0]["text"] == source


def test_another_class_cannot_revise_the_first_class():
    later = "마루꽃 목공 교실의 접수는 4월 12일로 변경했습니다."
    row, = choose(ask(DEADLINE, "check"), BEFORE + "\n\n" + later + PAD)
    assert row["text"] == BEFORE


def test_a_class_name_is_still_required_when_only_the_word_for_class_changes():
    question = "중학생도 풀잎 공예 수업을 들을 수 있나요?"
    answer = "풀잎 공예 교실에서는 중학생을 받지 않습니다."
    rival = "나무 공예 교실은 중학생도 참여할 수 있습니다."
    row, = choose(question, rival + "\n\n" + answer)
    assert row["text"] == answer


def test_an_earlier_undecided_result_does_not_erase_later_confirmation():
    claim = "들풀 공방의 최종 인원은 48명이다"
    provisional = "들풀 공방의 최종 인원은 아직 미정이다."
    confirmed = "최종 공지에서 들풀 공방의 인원을 48명으로 확정했다."
    row, = choose(ask(claim, "support"), provisional + "\n\n" + confirmed)
    assert row["text"] == confirmed


def test_a_limited_exception_must_not_suppress_an_otherwise_valid_time():
    q = ask("월요일 청람 산책은 오후 2시에 출발한다", "support")
    source = "월요일 청람 산책은 오후 2시에 출발한다. 단, 방학 중에는 운행하지 않습니다."
    assert source in choose(q, source)[0]["text"]


@pytest.mark.parametrize("next_event", ["다음 주에는 휴관합니다.", "다음 행사는 취소됐습니다."])
def test_a_later_event_does_not_revise_a_completed_head_count(next_event):
    query = "2023년 5월 7일 모래 미술관의 성인 방문자는 몇 명인가요?"
    record = "2023년 5월 7일 모래 미술관의 성인 방문자는 78명입니다."
    row, = choose(query, record + " " + next_event)
    assert record in row["text"] and row["intent_alignment"]["level"] in {"medium", "strong"}


def test_a_date_can_be_inherited_by_a_corrected_count_in_the_next_sentence():
    q = "2023년 5월 7일 별빛 미술관의 성인 방문자는 몇 명인가요?"
    pair = "2023년 5월 7일 별빛 미술관의 성인 방문자는 78명입니다. 정정: 실제 수치는 87명입니다."
    row, = choose(q, pair + PAD)
    assert row["text"] == pair and row["intent_alignment"]["level"] == "weak"


def test_an_event_retraction_retains_the_negative_explanation():
    statement = "모래 축제 입장료는 4천 원입니다."
    denial = "이는 취소되었습니다. 올해 모래 축제는 열리지 않습니다."
    q = ask("모래 축제 입장료는 4천 원이다", "refute")
    row, = choose(q, statement + "\n\n" + denial + PAD)
    assert denial in row["text"] and row["intent_alignment"]["level"] == "weak"


def test_a_pending_final_grade_needs_the_preliminary_observation_too():
    source = "마루 건축소의 예비 판정은 3등급입니다. 최종 등급은 아직 미정입니다."
    q = ask("마루 건축소의 최종 판정은 3등급이다", "check")
    row, = choose(q, source + PAD)
    assert row["text"] == source and row["intent_alignment"]["level"] == "weak"


@pytest.mark.parametrize("other", ["수강료는 3만 원으로 수정했습니다.", "정정: 여린잎 목공 교실의 준비물은 종이입니다."])
def test_a_price_or_materials_note_is_not_a_deadline_correction(other):
    row, = choose(ask(DEADLINE, "check"), BEFORE + "\n\n" + other)
    assert row["text"] == BEFORE


def test_repeated_pairs_keep_separate_positions_and_paragraph_boundaries(monkeypatch):
    old, calls = passages._connection, []

    def count(*args):
        calls.append(args)
        return old(*args)

    monkeypatch.setattr(passages, "_connection", count)
    note = "참고 사항도 확인하세요."
    pair = BEFORE + " " + note
    source = (pair + "\n\n") * 350 + BEFORE + "\n\n" + note
    rows = passages._prose_rows(source)
    assert len(calls) <= 5 and len(rows) == 352
    assert all(source[r.start:r.end] == pair for r in rows[:-2])
    assert source[rows[-1].start:rows[-1].end] == note


@pytest.mark.parametrize("status", ["열리지 않습니다.", "운행하지 않았습니다.", "취소됐습니다.", "예정이 없습니다."])
def test_a_false_timing_premise_is_a_useful_answer_but_not_support(status):
    claim = "토요일 들길 산책은 오전 10시에 출발한다"
    sentence = "토요일 들길 산책은 " + status
    assert not choose(ask(claim, "support"), sentence)
    assert choose(ask(claim, "refute"), sentence)[0]["text"] == sentence
    assert choose("토요일 들길 산책은 몇 시에 출발하나요?", sentence)[0]["text"] == sentence


@pytest.mark.parametrize("tail", [
    "정정: 소나무 회관 신청 마감일은 6월 8일입니다.",
    "현재 다래 도서관의 접수는 마감했습니다.",
    "## 강의실 변경\n\n실제 접수 마감은 오후 1시입니다.",
    "~~정정: 솔빛 도서관의 오후 강연은 취소됐습니다.~~",
])
def test_a_replacement_cannot_cross_subject_section_or_markup(tail):
    question = "솔빛 도서관의 오후 강연은 몇 시에 시작하나요?"
    answer = "솔빛 도서관의 오후 강연은 14시에 시작합니다."
    other = "솔빛 도서관의 오전 강연은 9시에 시작합니다."
    row, = choose(question, other + "\n\n" + answer + "\n\n" + tail + PAD)
    assert answer in row["text"] and tail not in row["text"] and other not in row["text"]
