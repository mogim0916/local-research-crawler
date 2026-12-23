"""The reader can show a label and its answer only at actual source offsets."""

from hashlib import sha256
from unicodedata import normalize

from pydantic_core import to_json
import pytest

from local_crawler import devdocs, doc_selection
from test_research_intent import archive_count, make as make, url


QUERY = "Cedar Valley board가 수영장 예산을 확정했나요?"
HEAD = "# Cedar Valley news\r\n\r\n"
SUBJECT = "Cedar Valley board"
DETAIL = "after reviewing the written proposals, " * 15
DECISION = "did not approve the proposed expenditure."
SENTENCE = SUBJECT + ", " + DETAIL + DECISION


def select(source, query, *, size=500, **hints):
    page = {
        "url": url("guide"),
        "title": "Field notes",
        "markdown": source,
        "devdocs": {"content_sha256": sha256(source.encode()).hexdigest()},
    }
    result = devdocs.DevDocs(None, registry=[]).select_sections(
        [page], query, plan=devdocs.build_query_plan(query, **hints), max_chars_per_section=size
    )
    for row in result["sections"]:
        left, right = row["section_char_range"]
        a, b = row["char_range"]
        assert 0 <= left <= a < b <= right <= len(source)
        assert b - a <= size and row["text"] == source[a:b]
        assert row["content_sha256"] == sha256(source.encode()).hexdigest()
    return result["sections"]


@pytest.mark.parametrize("saved", [True, False])
async def test_clipped_subject_repeated_below_a_heading_is_only_a_rereading_lead(make, saved):
    source = HEAD + SENTENCE + " The next meeting is on Thursday."
    svc = make([("guide", "Minutes", source)])
    result = await svc.research_web(
        QUERY, urls=[url("guide")], max_chars_per_section=500, save_to_archive=saved
    )
    assert max(len(to_json(result)), devdocs._size(result)) <= 48 * 1024
    (row,) = result["sections"]
    a, b = row["char_range"]
    assert row["text"] == source[a:b] and b - a <= 500
    assert SUBJECT in row["text"] and DECISION not in row["text"]
    assert row["quote_eligible"] is False and row["quote_omission_reason"] == "incomplete_sentence"
    left, right = row["sentence_char_range"]
    assert source[left:right] == SENTENCE
    handoff = result["intent_diagnostics"]["caller_handoff"]
    assert handoff["evidence_counts"]["source_passages"] == 0
    assert handoff["evidence_counts"]["weak_sections"] == 1
    if saved:
        assert handoff["next_if_needed"] == "read_archive"
        pin = row["read_archive_hint"]
        assert pin["expected_content_sha256"] == sha256(source.encode()).hexdigest()
        assert (
            svc.read_archive(**dict(pin, offset=left, max_chars=right - left))["markdown"]
            == SENTENCE
        )
    else:
        assert not archive_count(svc) and "read_archive" not in str(handoff)
        assert "read_archive_hint" not in row and row["continue"]["reader"] == "source_url"
    (complete,) = select(source, QUERY, size=3500)
    assert SENTENCE in complete["text"] and "quote_omission_reason" not in complete


@pytest.mark.parametrize(
    "body",
    [
        "Cedar City board, " + DETAIL + DECISION,
        "Cedar " + "north " * 40 + "Valley " + DETAIL + DECISION,
        "Click here for Cedar Valley information, " + DETAIL + DECISION,
        "~~~\n" + SENTENCE + "\n~~~",
        "<aside>" + SENTENCE + "</aside>",
    ],
    ids=["one-hit", "far-apart", "referral", "fence", "opaque-markup"],
)
def test_heading_cannot_create_independent_subject_support(body):
    assert not select(HEAD + body, QUERY)


def test_missing_requirement_and_excluded_body_cannot_be_rescued_as_a_tie():
    assert not select(
        "# Cedar Valley resolution\n\n" + SENTENCE, QUERY, must_include=["resolution"]
    )
    assert not select(HEAD + SENTENCE, QUERY, exclude_terms=["proposals"])
    assert not select(HEAD + SENTENCE, QUERY, exclude_terms=["expenditure"])


def test_an_incomplete_tie_never_takes_the_only_slot_from_a_complete_passage():
    answer = "Cedar Valley board는 수영장 예산을 확정하지 않았습니다."
    source = HEAD + SENTENCE + "\n\n## 보고서\n\n" + answer
    first, second = select(source, QUERY)
    assert answer in first["text"] and "quote_omission_reason" not in first
    assert (
        not second["quote_eligible"] and source[slice(*second["sentence_char_range"])] == SENTENCE
    )
    page = {"url": url("guide"), "title": "Field notes", "markdown": source, "devdocs": {}}
    result = devdocs.DevDocs(None, registry=[]).select_sections(
        [page], QUERY, max_sections=1, max_chars_per_section=500
    )
    (only,) = result["sections"]
    assert only["text"] == first["text"]


@pytest.mark.parametrize("size", [500, 3500])
@pytest.mark.parametrize("reverse", [True, False])
def test_repeated_child_under_distinct_parents_keeps_both_uncertain_readings(size, reverse):
    records = [
        "## 솔빛 마을\r\n\r\n#### 운영 시간\r\n\r\n금요일에는 오후 4시에 닫습니다.\r\n\r\n",
        "## 솔빛 도서관\r\n\r\n#### 운영 시간\r\n\r\n금요일에는 오후 6시까지 열지 않습니다.\r\n\r\n",
    ]
    source = "# 소식지\r\n\r\n" + "".join(reversed(records) if reverse else records)
    rows = select(source, "솔빛 금요일 운영 시간", size=size)
    assert {row["text"] for row in rows} == set(records)
    assert all(row["heading_path"][-1] == "운영 시간" for row in rows)


def test_parent_context_spans_only_adjacent_headings_in_the_same_branch():
    source = (
        "# 대관 안내\n\n"
        "## 북관\n\n### 운영\n\n#### 관람 시간\n\n일요일은 오후 2시입니다.\n\n"
        "## 남관\n\n### 운영\n\n#### 관람 시간\n\n일요일은 입장할 수 없습니다."
    )
    first, second = select(source, "일요일 관람 시간")
    assert {first["text"], second["text"]} == {
        source[source.index("## 북관") : source.index("## 남관")],
        source[source.index("## 남관") :],
    }


@pytest.mark.parametrize(
    "other,wanted,query",
    [
        ("2034년", "2035년", "2035년 도서 대출 기간"),
        ("2034학년도", "2035학년도", "2035학년도 도서 대출 기간"),
        ("영화판", "원작", "원작 도서 대출 기간"),
        ("C#", "C++", "C++ 도서 대출 기간"),
    ],
)
def test_a_matching_child_does_not_erase_a_distinct_year_or_type(other, wanted, query):
    previous = f"## {other}\n\n### 도서 대출 기간\n\n도서 대출 기간은 2일입니다.\n\n"
    current = (
        f"## {wanted}\n\n### 도서 대출 기간\n\n도서 대출 기간은 6일입니다. 단, 연장할 수 없습니다."
    )
    source = "# 개별 기록\n\n" + previous + current
    (row,) = select(source, query)
    assert row["text"] == current
    assert all(
        source[slice(*item["char_range"])] in wanted for item in row.get("scope_evidence", ())
    )


def test_context_never_consumes_prose_above_the_child_or_displaces_its_conclusion():
    parent = "## 배정 내역\n\n학생별로 7장씩 받았습니다.\n\n"
    child = "### 교환 방법\n\n표를 교환할 수 없습니다.\n\n"
    next_parent = "## 교환 안내 " + "참조 " * 150 + "\n\n"
    last = "### 교환 방법\n\n표를 교환할 수 있습니다. 단, 이미 사용한 표는 제외합니다."
    source = "# 항목\n\n" + parent + child + next_parent + last
    assert len(next_parent + last) > 500
    assert {row["text"] for row in select(source, "교환 방법")} == {child, last}


def test_setext_and_decomposed_labels_keep_their_original_offsets():
    source = normalize(
        "NFD",
        "봄학기\r\n=====\r\n\r\n## 접수\r\n\r\n신청 마감은 목요일입니다.\r\n\r\n"
        "가을학기\r\n=====\r\n\r\n## 접수\r\n\r\n신청 마감은 금요일입니다.",
    )
    boundary = source.index(normalize("NFD", "가을학기"))
    assert {row["text"] for row in select(source, "신청 마감")} == {
        source[:boundary],
        source[boundary:],
    }


def test_only_the_adjacent_branch_can_expand_when_the_other_has_an_introduction():
    earlier = "## 오리동\n\n이전 학기에 비해 기간을 줄였습니다.\n\n"
    previous = "### 신청 마감\n\n신청 마감은 수요일입니다.\n\n"
    latest = normalize("NFD", "## 기린동\n\n### 신청 마감\n\n신청 마감은 일요일입니다.")
    body = "# 공지\n\n" + earlier + previous + latest
    assert {row["text"] for row in select(body, "신청 마감")} == {previous, latest}


def test_a_posting_date_does_not_promote_the_other_years_nested_answer():
    body = (
        "# 누적 안내\n\n"
        "## 2031년\n\n### 접수 마감\n\n접수 마감일은 3월 2일입니다. 2032년 4월에 게시했습니다.\n\n"
        "## 2032년\n\n### 접수 마감\n\n접수 마감일은 4월 8일입니다."
    )
    (row,) = select(body, "2032년 접수 마감")
    assert row["text"] == body[body.index("## 2032년") :]


def test_replaced_academic_scope_must_not_be_added_back_to_the_answer():
    body = (
        "# 2031학년도\n\n## 2032학년도\n\n### 서류 접수\n\n서류 접수 시 원본은 내지 않습니다.\n\n"
        "# 2033학년도\n\n## 2032학년도\n\n### 서류 접수\n\n서류 접수 마감은 15일입니다."
    )
    rows = select(body, "2032학년도 서류 접수")
    assert len(rows) == 2
    assert all("2031" not in row["text"] and "2033" not in row["text"] for row in rows)
    assert all([item["value"] for item in row["scope_evidence"]] == ["2032"] for row in rows)


def test_a_local_exclusion_is_checked_against_the_distinguishing_parent():
    body = (
        "# 일정표\n\n## 여름 초안\n\n### 운영 시간\n\n평일 운영 시간은 아홉 시입니다.\n\n"
        "## 여름 확정안\n\n### 운영 시간\n\n평일 운영 시간은 열 시입니다. 초안보다 한 시간 늦습니다."
    )
    (row,) = select(body, "평일 운영 시간", exclude_terms=["초안"])
    assert row["text"] == body[body.index("## 여름 확정안") :]


def test_an_unrelated_heading_cannot_resupply_a_required_subject():
    body = (
        "# 가격표\n\n## 여름 뜰\n\n### 금액\n\n300원입니다.\n\n"
        "## 겨울 숲\n\n### 금액\n\n400원입니다."
    )
    assert not select(body, "겨울 숲")


def test_expiring_during_the_heading_walk_does_not_begin_ranking(monkeypatch):
    from types import SimpleNamespace

    source = "# 본문\n\n" + "".join(
        f"## 분관 {n}\n\n### 접수 기간\n\n접수 기간은 열흘입니다.\n\n" for n in range(100)
    )
    page = {"url": url("guide"), "title": "게시판", "markdown": source, "devdocs": {}}
    ticks = iter(range(1000))
    monkeypatch.setattr(doc_selection, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(
        doc_selection, "_matching_tokens", lambda *a, **k: pytest.fail("ranking after timeout")
    )
    result = devdocs.DevDocs(None, registry=[]).select_sections([page], "접수 기간", deadline=6)
    assert result["warnings"] == ["total_timeout"] and not result["sections"]


async def test_budget_preserves_each_nested_answer_with_its_own_parent_and_digest(make):
    source = "# 객실 안내\n\n" + "".join(
        f"## 지점 {i}\n\n### 객실 예약\n\n" + "객실 예약은 " * 830 + f"{i}일 전에 마감합니다.\n\n"
        for i in range(4)
    )
    service = make([("guide", "안내", source)])
    result = await service.research_web(
        "객실 예약", urls=[url("guide")], max_chars_per_section=7000
    )
    assert "response_byte_limit" in result["warnings"] and 0 < len(result["sections"]) < 4
    assert max(len(to_json(result)), devdocs._size(result)) <= 48 * 1024
    for row in result["sections"]:
        branch = row["heading_path"][-2]
        assert row["text"].startswith(f"## {branch}\n\n### 객실 예약\n\n")
        assert row["text"].endswith(f"{branch.split()[-1]}일 전에 마감합니다.\n\n")
        assert row["text"] == source[slice(*row["char_range"])]
        pin = row["read_archive_hint"]
        assert pin["expected_content_sha256"] == sha256(source.encode()).hexdigest()
        assert service.read_archive(**pin)["markdown"] == row["text"]
