"""An academic period belongs to an applicable heading or row, not an example."""

from hashlib import sha256
import json

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.devdocs import DevDocs
from local_crawler.extraction import extract_html_page
from local_crawler.network import FetchResult
from local_crawler.query_intent import build_query_plan, evaluate_document_alignment
from local_crawler.service import CrawlerService

URL = "https://catalog.example.test/calendar"
TOPIC = "Library applications"
YEAR = "2032–2033 academic year"
SUBJECT = "소나무대 열람실 신청 기간"
QUESTION = f"{SUBJECT} 2032학년도"
NOTE = "※ 단, 외부인은 사전 등록을 해야 합니다."


def select(text, query=TOPIC, context=YEAR, *, limit=6):
    digest = sha256(text.encode()).hexdigest()
    page = dict(url=URL, title=query, markdown=text, devdocs={"content_sha256": digest})
    plan = build_query_plan(query, context=context)
    result = DevDocs(None).select_sections(
        [page], query, plan=plan, max_sections=limit, max_chars_per_section=500
    )
    for row in result["sections"]:
        assert text[slice(*row["char_range"])] == row["text"]
        assert row["content_sha256"] == digest
        for item in row.get("scope_evidence", ()):
            if item["kind"] == "academic_year":
                assert text[slice(*item["char_range"])] == item["value"]
        for part in row.get("table_evidence", {}).get("context", ()):
            source = text[slice(*part["char_range"])]
            assert sha256(source.encode()).hexdigest() == part["text_sha256"]
            assert part.get("text", source) == source
    return evaluate_document_alignment(page, plan), result["sections"]


def announcement(label):
    return f"# {TOPIC} {label}\n\nLibrary applications close in March for all students."


@pytest.mark.parametrize(
    "label,other_label",
    [
        ("academic year 2032–2033", "academic year 2033–2034"),
        ("2032-33 academic year", "2033-34 academic year"),
        ("Academic Year: 2032/33", "Academic Year: 2033/34"),
        ("2032学年度", "2033学年度"),
    ],
)
def test_explicit_year_uses_the_same_source_start_in_both_orders(label, other_label):
    text = announcement(label)
    alignment, [row] = select(text)
    assert alignment["eligible"] and not row["unconfirmed_scope"]
    [year] = row["scope_evidence"]
    assert year["value"] == "2032" and year["char_range"][0] == text.index("2032")
    other, rows = select(announcement(other_label))
    assert not rows and other["reason"] == "scope_mismatch"


@pytest.mark.parametrize(
    "period", ["2032–35 academic year", "academic year 2032/2036", "2032-31학년도"]
)
def test_nonconsecutive_range_does_not_certify_the_first_year(period):
    _, rows = select(announcement(period))
    assert all("academic_year" in row["unconfirmed_scope"] for row in rows)
    plan = build_query_plan(TOPIC, context=period)
    assert "academic_year" not in plan.scope_request.wanted
    assert plan.scope_request.conflicts == {"academic_year": ["context"]}


@pytest.mark.parametrize(
    "example", ["예시: 2032학년도", "예: [2032학년도](/samples)", "2032학년도 (예시)"]
)
def test_example_heading_cannot_establish_an_academic_year(example):
    source = f"# {SUBJECT}\n\n## {example}\n\n열람실 신청 기간은 4월 10일부터 4월 14일까지입니다."
    _, rows = select(source, SUBJECT, "2032학년도")
    assert all("academic_year" in row["unconfirmed_scope"] for row in rows)


def test_example_does_not_override_an_actual_period_or_reappear_after_a_comma():
    actual = "academic year 2032–2033 (e.g. 2031–2032 academic year)"
    _, [row] = select(announcement(actual))
    assert not row["unconfirmed_scope"]
    [year] = row["scope_evidence"]
    assert year["value"] == "2032"
    other = "academic year 2031–2032 (for example, 2032–33 academic year)"
    alignment, rows = select(announcement(other))
    assert not rows and alignment["reason"] == "scope_mismatch"


def test_local_period_change_in_prose_overrides_page_heading():
    source = (
        f"# {TOPIC} {YEAR}\n\nLibrary applications close in March.\n\n"
        "For academic year 2031-32, library applications closed in November."
    )
    _, [row] = select(source)
    assert "March" in row["text"] and "November" not in row["text"]


@pytest.mark.parametrize("label", ["For example, academic year 2032–33", "2032–36 academic year"])
@pytest.mark.parametrize("separator", [" ", "\n\n"])
def test_illustration_does_not_take_the_heading_or_hide_the_next_sentence(label, separator):
    source = (
        f"# {TOPIC} {YEAR}\n\n{label}: Library applications close in November.{separator}"
        "Library applications close in March for all students."
    )
    _, [row] = select(source)
    assert "March" in row["text"] and "November" not in row["text"]
    assert not row["unconfirmed_scope"]


def test_visible_linked_heading_shadows_parent_without_borrowing_link_destination():
    source = (
        f"# {QUESTION}\n\n## [2031학년도](/2032학년도)\n\n열람실 신청 기간은 11월입니다.\n\n"
        "## [2032학년도](/2031학년도)\n\n열람실 신청 기간은 4월입니다."
    )
    _, [row] = select(source, QUESTION, None)
    assert "11월" not in row["text"] and "4월" in row["text"]
    year = next(e for e in row["scope_evidence"] if e["kind"] == "academic_year")
    assert year["char_range"][0] == source.rindex("2032")


def test_actual_caption_and_illustrative_year_are_distinct():
    table = (
        f"# {SUBJECT}\n\n<table><caption>2032학년도 (예시: 2031학년도) 신청 기간</caption>"
        "<tr><th>열람실</th><th>창고</th></tr><tr><td>4월 7일</td><td>6월 2일</td></tr></table>"
    )
    _, [cell] = select(table, SUBJECT, "2032학년도")
    assert cell["text"] == "<td>4월 7일</td>"
    year = next(e for e in cell["scope_evidence"] if e["kind"] == "academic_year")
    assert year["source"] == "table_caption" and year["value"] == "2032"
    _, rows = select(
        table.replace("2032학년도 (예시: 2031학년도)", "예시: 2032학년도"), SUBJECT, "2032학년도"
    )
    assert all("academic_year" in row["unconfirmed_scope"] for row in rows)


def calendar(old="2031", current="2032", *, answer="4월 2일~8일※"):
    return (
        "<table><thead><tr><th>학년도</th><th>열람실 신청 기간</th></tr></thead>"
        f"<tbody><tr><td>{old}</td><td>11월 2일~8일</td></tr>"
        f"<tr><td>{current}</td><td>{answer}</td></tr></tbody></table>"
    )


@pytest.mark.parametrize(
    "old,current", [("2031", "2032"), ("2031학년도", "2032학년도"), ("2031–32", "2032–33")]
)
def test_short_html_table_first_slot_retains_its_own_year_and_exception(old, current):
    html = (
        '<html><head><meta charset="utf-8"></head><body><article>'
        f"<h1>{QUESTION}</h1>{calendar(old, current)}<p>{NOTE}</p></article></body></html>"
    )
    body = extract_html_page(html.encode(), URL)["markdown"]
    _, [row] = select(body, QUESTION, None, limit=1)
    assert row["text"].replace(r"\~", "~") == "4월 2일~8일※"
    assert "11월" not in str(row) and not row["unconfirmed_scope"]
    year = next(e for e in row["scope_evidence"] if e["kind"] == "academic_year")
    assert year["source"] == "table_cell" and year["char_range"][0] == body.rindex("2032")
    context = [s.get("text") for s in row["table_evidence"]["context"]]
    assert NOTE in context and current in context and "학년도" in context


def test_bare_year_in_explicit_year_column_can_override_the_document_heading():
    text = f"# {SUBJECT} 2031학년도\n\n" + calendar()
    alignment, [cell] = select(text, SUBJECT, "2032학년도")
    assert alignment["eligible"] and "4월" in cell["text"] and "11월" not in cell["text"]


@pytest.mark.parametrize("label", ["2031", "2032–35", "", "2032–33"])
def test_explicit_row_header_under_year_column_never_borrows_the_heading(label):
    source = (
        f"# {QUESTION}\n\n<table><tr><th>학년도</th><th>열람실 신청 기간</th></tr>"
        f'<tr><th scope="row">{label}</th><td>4월 7일</td></tr></table>'
    )
    _, rows = select(source, SUBJECT, "2032학년도")
    if label == "2032–33":
        [row] = rows
        year = next(e for e in row["scope_evidence"] if e["kind"] == "academic_year")
        assert year["source"] == "table_header_cell"
        assert year["char_range"][0] == source.rindex("2032")
    else:
        assert not rows


@pytest.mark.parametrize("key", ["2032", "2032–33", "2032학년도"])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_plain_year_table_is_considered_before_rejecting_a_document(key, newline):
    body = (f"# {SUBJECT} 2031학년도\n\n| 학년도 | 열람실 신청 기간 |\n|---|---|\n"
            f"| {key} | 4월 7일 |").replace("\n", newline)
    alignment, [cell] = select(body, SUBJECT, "2032학년도")
    assert alignment["eligible"] and cell["text"] == "4월 7일"
    assert cell["table_evidence"]


def test_unrelated_year_in_a_pipe_table_is_not_evidence_for_the_heading():
    old = "| 학년도 | 열람실 신청 기간 |\n|---|---|\n| 2031 | 11월 |"
    result, rows = select(f"# {QUESTION}\n\n{old}", SUBJECT, "2032학년도")
    assert not result["eligible"] and result["reason"] == "scope_mismatch" and not rows
    example = old.replace("2031", "2032")
    result, rows = select(f"# {SUBJECT} 2031학년도\n\n```\n{example}\n```", SUBJECT, "2032학년도")
    assert not result["eligible"] and not rows


def test_repeating_the_field_name_in_a_value_does_not_bypass_the_year_key():
    source = (
        f"# {QUESTION}\n\n| 학년도 | 열람실 신청 기간 |\n|---|---|\n"
        "| 2031 | 열람실 신청 기간은 11월 |\n| 2032 | 열람실 신청 기간은 4월 |\n"
    )
    _, [row] = select(source, SUBJECT, "2032학년도")
    assert "4월" in row["text"] and "11월" not in row["text"]
    year = next(e for e in row["scope_evidence"] if e["kind"] == "academic_year")
    assert year["source"] == "table_cell"
    _, old_only = select(source.rsplit("| 2032 |", 1)[0], SUBJECT, "2032학년도")
    assert not old_only


class OfflineFetcher:
    def __init__(self, text):
        self.raw = text.encode()

    async def fetch(self, url, **kwargs):
        assert url == URL
        return FetchResult(url, self.raw, "text/markdown", 200, {}, len(self.raw), len(self.raw))

    async def aclose(self):
        pass


def service(tmp_path, source, decisions=None):
    return CrawlerService(
        Settings(
            db_path=tmp_path / "test.db",
            document_root=tmp_path / "inbox",
            app_mcp="off",
            decisions_api="on" if decisions else "off",
            openai_api_key="synthetic-offline",
        ),
        fetcher=OfflineFetcher(source),
        allow_local_files=False,
        decision_transport=decisions,
    )


@pytest.mark.parametrize("save", [True, False])
async def test_oversized_answer_does_not_fall_back_to_another_year(tmp_path, save):
    source = f"# {QUESTION}\n\n" + calendar(answer="4월 7일 " + "예약 안내 " * 110)
    crawler = service(tmp_path, source)
    try:
        result = await crawler.research_web(
            QUESTION, urls=[URL], save_to_archive=save, max_chars_per_section=500
        )
        assert not result["sections"] and not result["unverified_excerpts"]
        assert result["pages"][0]["archive_saved"] is save
        cursor = result["continue"]
        handoff = result["intent_diagnostics"]["caller_handoff"]
        assert cursor["reason"] == "oversized_protected_block"
        assert cursor["offset"] == source.index("<table>")
        if save:
            assert cursor["reader"] == handoff["next_if_needed"] == "read_archive"
            reopened = crawler.read_archive(
                cursor["url"],
                offset=cursor["offset"],
                expected_content_sha256=handoff["continue_content_sha256"],
            )
            assert reopened["markdown"] == source[cursor["offset"] :]
        else:
            assert cursor["reader"] == "source_url"
            assert "continue_content_sha256" not in handoff
            assert crawler.archive.get_stored(URL, 10**12) is None
    finally:
        await crawler.aclose()


@pytest.mark.parametrize("minority_score", [0.39, 0])
async def test_rerank_keeps_both_supported_editions_without_reviving_rejected_text(
    tmp_path, minority_score
):
    source = (
        "# 도서 예약 규칙\n\n## 제9판 도서 예약 규칙\n\n도서 예약 규칙에 따르면 한 권까지 예약합니다.\n\n"
        "## 제9판 도서 예약 규칙의 예외\n\n도서 예약 규칙에 따르면 단체 대출은 별도입니다.\n\n"
        "## 제2판 도서 예약 규칙\n\n도서 예약 규칙에 따르면 세 권까지 예약합니다."
    )
    probabilities = []

    def decide(request):
        data = json.loads(request.content)
        answers = []
        for question in data["questions"]:
            answer = {"name": question["name"], "type": question["type"]}
            if question["type"] == "score":
                answer.update(score=2.5, confidence=0.95)
            elif question["type"] == "choice":
                answer.update(choice="same_sense_relevant", confidence=0.95)
            else:
                assert question["type"] == "predicate"
                if not probabilities:
                    block = next(
                        b
                        for m in data["input"]
                        if m["role"] == "user"
                        for b in m["content"]
                        if b["type"] == "input_json"
                    )
                    probabilities.extend(
                        minority_score if "제2판" in str(item) else 0.99
                        for item in block["data"]["passages"]
                    )
                answer["probability"] = probabilities[int(question["name"].split("_")[-1])]
            answers.append(answer)
        return httpx.Response(200, json={"answers": answers})

    crawler = service(tmp_path, source, decide)
    try:
        result = await crawler.research_web(
            "제9판과 제2판 도서 예약 규칙 비교", urls=[URL], max_sections=2
        )
        assert sorted(probabilities) == [minority_score, 0.99, 0.99]
        assert len(result["sections"]) == 2
        sides = [row["scope_evidence"][0]["value"] for row in result["sections"]]
        assert sorted(sides) == (["2", "9"] if minority_score else ["9", "9"])
    finally:
        await crawler.aclose()
