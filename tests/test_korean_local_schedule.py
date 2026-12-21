"""An unrelated paragraph or fee table must not change a prose statement's meaning."""

from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.network import FetchResult
from local_crawler.query_intent import build_query_plan, evaluate_document_alignment, section_alignment


QUERY = "수요일 운영시간"
HOURS = "운영시간: 수, 토요일 08:00~20:00 (접수 마감 19:30). 별관은 예약자만 이용할 수 있습니다."
PARKING = "이 문서는 주차 요금을 다루지 않습니다."
FEE = "<table><tr><th>시설</th><th>요금</th></tr><tr><td>샤워실</td><td>2000원</td></tr></table>"
PIPE = "| 시설 | 요금 |\n|---|---|\n| 샤워실 | 2000원 |"
URL = "https://example.test/guide"


def page(body):
    return {"url": URL, "title": "이용 안내", "markdown": body,
            "devdocs": {"content_sha256": sha256(body.encode()).hexdigest()}}


def alignment(body, query=QUERY):
    return evaluate_document_alignment(page(body), build_query_plan(query))


@pytest.mark.parametrize("other", [PARKING, FEE, PIPE, PARKING + "\n\n" + FEE])
@pytest.mark.parametrize("before", [True, False])
@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_schedule_is_quoted_from_its_own_prose(other, before, form):
    body = normalize(form, "\r\n\r\n".join([other, HOURS] if before else [HOURS, other]))
    source = page(body)
    result = DevDocs(None, registry=[]).select_sections([source], QUERY, max_sections=1)
    (doc,) = result["alignments"]
    assert doc.get("weekday_list") == "수요일" and doc["support_level"] == "moderate"
    assert not doc["semantic_truth_verified"]
    (row,) = result["sections"]
    assert row["text"] == body[slice(*row["char_range"])]
    assert row["content_sha256"] == sha256(body.encode()).hexdigest()
    assert HOURS in normalize("NFC", row["text"])
    assert row["table_count"] == 0 and "table_evidence" not in row
    assert set(row["matched_terms"]) == {"수요일", "운영시간"}
    assert "korean_weekday_list" in row["match_kinds"]


async def test_html_extracted_fee_table_keeps_schedule_separate():
    raw = f"<html><body><p>{HOURS}</p>{FEE}</body></html>".encode()

    class Source:
        async def fetch(self, url, **kwargs):
            assert url == URL
            return FetchResult(url, raw, "text/html;charset=UTF-8", 200, {}, len(raw), len(raw))

    reader = DevDocs(Source())
    result = await reader.query_docs(QUERY, root_url=URL, urls=[URL], max_chars_per_section=500)
    body = reader._cache(URL, 1)["markdown"]
    assert "2000원" in body
    (row,) = result["sections"]
    assert row["text"] == body[slice(*row["char_range"])]
    assert "19:30" in row["text"] and "예약자만" in row["text"] and "2000원" not in row["text"]
    assert "korean_weekday_list" in row["match_kinds"]


@pytest.mark.parametrize("other", [
    "이 문서는 운영시간을 다루지 않습니다.",
    "이 문서는 수, 토요일의 일정을 다루지 않습니다.",
    "이 안내는 위 내용을 포함하지 않습니다.",
    "해당 시간은 적용되지 않습니다.",
    "단, 이 일정은 무효입니다.",
    "위의 안내는 인쇄 오류입니다.",
    "정정. 접수는 16시에 마칩니다.",
    "수요일은 정기 휴관입니다.",
    "수, 금요일 09:00~17:00",
    "수·목요일은 제외합니다.",
    "운영시간은 수요일에 달라집니다.",
    "변경된 시간표를 확인하세요.",
    "단위는 시간이 아니라 분입니다.",
    FEE.replace("샤워실", "수요일").replace("2000원", "휴관"),
    FEE.replace("요금", "운영시간").replace("2000원", "09:00~17:00"),
    PIPE.replace("요금", "운영시간").replace("2000원", "09:00~17:00"),
    PIPE.replace("샤워실", "수, 토요일").replace("2000원", "휴관"),
])
@pytest.mark.parametrize("before", [True, False])
def test_contradictions_and_qualifiers_withhold_abbreviation(other, before):
    body = "\n\n".join([other, HOURS] if before else [HOURS, other])
    assert "weekday_list" not in alignment(body)


@pytest.mark.parametrize("prose, query", [
    ("운영시간: 입장객 수, 토요일 08:00~20:00", QUERY),
    ("운영시간: 수, 토요일 12월 3일", QUERY),
    ("운영시간: 수, 토요일 08:00~20:00. 정정합니다.", QUERY),
    ("지난해 운영시간: 수, 토요일 08:00~20:00", QUERY),
    ("2024년 7월 3일 운영시간: 수, 토요일 08:00~20:00", QUERY),
    ("비교용 운영시간: 수, 토요일 08:00~20:00", QUERY),
    ("## 운영시간\n\n" + FEE + "\n\n수, 토요일 08:00~20:00", QUERY),
    ("## 운영시간\n\n셔틀 시간: 수, 토요일 08:00~20:00", QUERY),
    ("운영시간: 수, 토요일 08:00~20:00이 아닙니다.", QUERY),
    ("운영시간: 수, 토요일 08:00~20:00 미제공", QUERY),
    ("“운영시간: 수, 토요일 08:00~20:00”", QUERY),
    ("운영시간: 수, 토요일 08:00~20:00", "수요일 운영시간 비교"),
    ("운영시간: 수, 토요일 08:00~20:00", "수요일 운영시간은 몇 시간인가요?"),
    ("운영시간: 수, 토요일 08:00~20:00", "야간 연장 수요일 운영시간"),
    ("식당 운영시간: 수, 토요일 08:00~20:00", "도서관 수요일 운영시간"),
])
def test_unrelated_paragraph_does_not_permit_partial_or_unbound_evidence(prose, query):
    assert "weekday_list" not in alignment(prose + "\n\n" + PARKING, query)


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("other", [PARKING, "이 안내는 교통편을 설명하지 않습니다."])
def test_unrelated_denial_does_not_hide_a_whole_predicate(form, other):
    text = normalize(form, other + "\n\n이름을 변경할 수 있습니다.")
    plan = build_query_plan("이름 변경")
    doc = evaluate_document_alignment(page(text), plan)
    assert doc["support_level"] == "moderate" and not doc["weak_short_terms"]
    assert not doc["semantic_truth_verified"]
    assert section_alignment(text, [], plan, doc)["level"] == "strong"


@pytest.mark.parametrize("prose", [
    "이름을 변경할 수 없습니다.",
    "이름을 변경할 수 있습니다. 단, 위 설명은 무효입니다.",
    "이름을 변경할 수 있습니다.\n\n이 문서는 이름 변경을 다루지 않습니다.",
    "이름을 변경할 수 있습니다.\n\n이름은 변경할 수 없습니다.",
    "이름을 변경할 수 있습니다.\n\n이 안내는 위 내용을 포함하지 않습니다.",
    "이름을 변경할 수 있습니다. " + PARKING,
    "이름만 기록하세요. 숫자를 변경할 수 있습니다.",
    "이름을\n\n번호를 변경할 수 있습니다.",
    "이름을 \x60변경할\x60 수 있습니다.",
    "이름을 \x60일부만\x60 변경할 수 있습니다.",
    "이름을 <span hidden>일부만</span> 변경할 수 있습니다.",
    "이름을\n\n" + FEE + "\n\n변경할 수 있습니다.",
    "> 이름을 변경할 수 있습니다.",
])
def test_predicates_keep_topic_denials_and_source_boundaries(prose):
    text = prose + "\n\n" + PARKING
    assert alignment(text, "이름 변경")["weak_short_terms"] == ["변경"]


@pytest.mark.parametrize("other", [
    "이 문서는 이 내용을 다루지 않습니다.",
    "위 시간은 틀렸습니다.",
    "해당 일정은 참고용입니다.",
    "이제는 적용하지 않습니다.",
    "기준 시각은 한국 시간으로 환산해야 합니다.",
    "이 정보를 적용하지 마세요.",
    "수·토: 12:00~17:00",
    "여름철에는 18:00에 닫습니다.",
    "## 2026년 5월",
])
def test_indirect_revisions_and_secondary_intervals_do_not_validate_the_list(other):
    assert "weekday_list" not in alignment(other + "\n\n" + HOURS + "\n\n" + FEE)


@pytest.mark.parametrize("prose", [
    "이름을 변경할 수 있습니다.\n\n위 설명은 현재 적용하지 않습니다.",
    "이름을 변경할 수 있습니다.\n\n신청 기간은 이미 종료되어 적용되지 않습니다.",
    "[이름을 변경할 수 있습니다.](https://example.test/help)",
    "<span aria-hidden=true>이름을 변경할 수 있습니다.</span>",
])
def test_protected_or_contradicted_predicates_keep_their_hold(prose):
    assert alignment(PARKING + "\n\n" + prose, "이름 변경")["weak_short_terms"] == ["변경"]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_keep_the_entire_condition_or_withhold_the_schedule(form):
    note = " 단, " + "이용 신청 기간을 확인한 단체 " * 40 + "예약자만 입장할 수 있습니다."
    body = normalize(form, HOURS + note + "\n\n" + FEE)
    reader = DevDocs(None, registry=[])
    short = reader.select_sections([page(body)], QUERY, max_chars_per_section=500)
    assert not any("korean_weekday_list" in row["match_kinds"] for row in short["sections"])
    full = reader.select_sections([page(body)], QUERY, max_chars_per_section=3500)
    (row,) = full["sections"]
    assert "korean_weekday_list" in row["match_kinds"]
    assert row["text"] == body[slice(*row["char_range"])]
    assert HOURS + note in normalize("NFC", row["text"])


@pytest.mark.parametrize("table", [FEE, PIPE])
def test_do_not_separate_a_qualifying_note_across_an_unrelated_table(table):
    body = HOURS + "\n\n" + table + "\n\n단, 예약자만 이용할 수 있습니다."
    sections = DevDocs(None, registry=[]).select_sections([page(body)], QUERY)["sections"]
    assert not any("korean_weekday_list" in row["match_kinds"] for row in sections)


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_a_local_subject_and_complete_field_are_independently_supported(form):
    query = "도서관 수요일 운영시간"
    body = normalize(form, PARKING + "\n\n도서관 " + HOURS + "\n\n" + PIPE)
    result = DevDocs(None, registry=[]).select_sections([page(body)], query)
    (row,) = result["sections"]
    assert "korean_weekday_list" in row["match_kinds"]
    assert set(row["matched_terms"]) == {"도서관", "수요일", "운영시간"}
    assert row["text"] == body[slice(*row["char_range"])]
    for subject in ("도서관장", "별빛도서관", "도서관. 식당", "도서관\n\n식당"):
        assert "weekday_list" not in alignment(subject + " " + HOURS + "\n\n" + PIPE, query)


@pytest.mark.parametrize("notice", [
    "홈페이지 최종 수정일은 2024. 3. 9.",
    "주차 요금은 현금 결제가 불가합니다.",
    "이 안내는 교통편을 설명하지 않습니다.",
    "월요일은 휴관입니다.",
])
def test_separate_notices_do_not_invalidate_the_schedule(notice):
    assert alignment(HOURS + "\n\n" + notice).get("weekday_list") == "수요일"


@pytest.mark.parametrize("notice", [
    "토요일은 휴관입니다.",
    "해당 일정은 취소되었습니다.",
    "우천으로 임시 중단합니다.",
    "현장 입장 불가",
    "단, 공사 기간에는 제외합니다.",
])
def test_all_members_of_the_selected_group_and_its_exceptions_stay_consistent(notice):
    assert "weekday_list" not in alignment(HOURS + "\n\n" + notice)


def test_an_incomplete_denial_index_cannot_enable_either_supplement(monkeypatch):
    monkeypatch.setattr("local_crawler.query_intent.MAX_DENIED_SPANS", 1)
    doc = alignment(HOURS + "\n\n" + PARKING)
    assert not doc["topic_analysis_complete"] and "weekday_list" not in doc
    predicate = alignment("이름을 변경할 수 있습니다.\n\n" + PARKING, "이름 변경")
    assert not predicate["topic_analysis_complete"] and predicate["weak_short_terms"] == ["변경"]
