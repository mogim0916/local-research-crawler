"""A table's scope has to belong to the answer field, including before auto-save."""

from hashlib import sha256
from unicodedata import normalize

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.devdocs import DevDocs
from local_crawler.network import SafeFetcher
from local_crawler.query_intent import build_query_plan, evaluate_document_alignment
from local_crawler.service import CrawlerService


URL = "https://archive.example.test/fees.md"
QUESTION = "물결대 장학금 장학생 수수료"
YEAR = "2031학년도"
QUERY = YEAR + " " + QUESTION
HEAD = "# 물결대 장학금 안내\n\n"
CAPTION = YEAR + " 수수료 (단위 원)"


def fees(caption=CAPTION, other="2030학년도 1200", named="장학생", answer="면제", heading=HEAD):
    return (
        heading
        + "<table>"
        + (f"<caption>{caption}</caption>" if caption else "")
        + '<tr><th scope="col">일반</th>'
        + f'<th scope="col">{named}</th></tr>'
        + f"<tr><td>{other}</td><td>{answer}</td></tr></table>"
    )


def evaluate(source, query=QUERY, **options):
    document = {
        "url": URL,
        "markdown": source,
        "title": QUERY,
        "devdocs": {"content_sha256": sha256(source.encode()).hexdigest()},
    }
    plan = build_query_plan(query, **options)
    before = evaluate_document_alignment(document, plan)
    result = DevDocs(None).select_sections([document], query, plan=plan, max_chars_per_section=500)
    assert result["alignments"][0]["reason"] == before["reason"]
    selected = [s for s in result["sections"] if "table_evidence" in s]
    for row in selected:
        assert source[slice(*row["char_range"])] == row["text"]
        assert row["content_sha256"] == document["devdocs"]["content_sha256"]
        for item in row["table_evidence"]["context"]:
            exact = source[slice(*item["char_range"])]
            assert sha256(exact.encode()).hexdigest() == item["text_sha256"]
            if "text" in item:
                assert item["text"] == exact
    return before, selected


@pytest.mark.parametrize(
    "caption",
    [
        CAPTION,
        "<strong>" + CAPTION + "</strong>",
        normalize("NFD", CAPTION),
        normalize("NFD", "2030학년도가 아니라 " + CAPTION),
        CAPTION + " · 2030학년도 대비",
        "2030학년도가 아니라 " + CAPTION,
        "2030학년도와 달리 " + CAPTION,
        CAPTION + " (2030년 4월 1일 발표)",
    ],
)
@pytest.mark.parametrize("context", [False, True])
def test_caption_is_not_overruled_by_another_values_year(caption, context):
    source = fees(caption)
    alignment, selected = evaluate(source, QUESTION, context=YEAR) if context else evaluate(source)
    assert alignment["eligible"]
    [cell] = selected
    assert cell["text"] == "<td>면제</td>" and not cell["unconfirmed_scope"]
    [year] = [e for e in cell["scope_evidence"] if e["kind"] == "academic_year"]
    assert year["source"] == "table_caption"
    assert source[slice(*year["char_range"])] == "2031"
    assert year["char_range"][0] == source.index("2031")
    assert "1200" not in str(cell)


@pytest.mark.parametrize(
    "source",
    [
        fees("2030학년도 수수료", other="1200"),
        fees("2030학년도 수수료", other="2031학년도 1200"),
        fees("2030학년도 수수료 (2031학년도 대비)", other="1200"),
        fees("2031학년도가 아니라 2030학년도 수수료", other="1200"),
        fees("2030학년도 수수료 (2031년 1월 발표)", other="1200"),
        fees(other="1200", named="2030학년도 장학생"),
        fees(other="1200", answer="2030학년도 면제"),
        fees("2030학년도 수수료", other="1200")
        + "\n\n<table><caption>2031학년도 참고 도서</caption><tr><th>분류</th></tr>"
        + "<tr><td>산문집</td></tr></table>",
        HEAD
        + "2030학년도 장학금 장학생 수수료는 50원입니다.\n\n"
        + "<table><caption>2031학년도 참고 도서</caption><tr><th>분류</th></tr>"
        + "<tr><td>2031학년도 산문집</td></tr></table>",
    ],
)
def test_only_a_different_applicable_year_blocks_automatic_capture(source):
    alignment, selected = evaluate(source)
    assert not selected
    assert not alignment["eligible"] and alignment["reason"] == "scope_mismatch"
    assert alignment["scope_mismatches"] == ["academic_year"]


@pytest.mark.parametrize(
    "extra",
    [
        '<span title="2031학년도">수수료</span>',
        '<a href="/2031학년도">수수료</a>',
        "2031년 1월 발표 수수료",
        "수수료 (2031학년도 제외)",
        "수수료 (2031학년도 아님)",
        "수수료 (2031학년도 대비)",
    ],
)
def test_no_affirmative_year_does_not_become_a_confirmed_table(extra):
    _, rows = evaluate(fees(extra, other="1200"))
    assert all("academic_year" in row["unconfirmed_scope"] for row in rows)


@pytest.mark.parametrize(
    "source",
    [
        fees(),
        fees('<a href="/2031학년도">수수료</a>', other="1200"),
        fees("수수료", other='<span title="2031학년도">1200</span>'),
        fees("수수료", other="1200"),
        fees("수수료", other="1200", heading="# 물결대 2031학년도 장학금\n\n"),
        fees("수수료", other="1200", heading=HEAD + "[2031학년도](/related)\n\n"),
    ],
)
def test_caption_url_attribute_and_page_title_do_not_satisfy_a_literal_requirement(source):
    alignment, rows = evaluate(source, QUESTION, must_include=[YEAR])
    assert not rows and alignment["reason"] == "missing_must_include"
    assert alignment["missing_must_include"] == [YEAR]


def test_applicable_visible_column_can_satisfy_a_literal_requirement():
    source = fees("수수료", named="2031학년도 장학생")
    alignment, [row] = evaluate(source, QUESTION, must_include=[YEAR])
    assert not alignment["missing_must_include"]
    assert row["text"] == "<td>면제</td>"


@pytest.mark.parametrize("scope_source", ["heading", "table_header_cell", "table_cell"])
def test_year_can_come_from_a_real_parent_header_or_value(scope_source):
    source = fees(
        "수수료",
        heading="# 2031학년도 물결대 장학금\n\n## 장학금 안내\n\n"
        if scope_source == "heading"
        else HEAD,
        named="2031학년도 장학생" if scope_source == "table_header_cell" else "장학생",
        answer="2031학년도 면제" if scope_source == "table_cell" else "면제",
    )
    _, [row] = evaluate(source)
    [year] = [e for e in row["scope_evidence"] if e["kind"] == "academic_year"]
    assert year["source"] == scope_source
    assert source[slice(*year["char_range"])] == "2031"


def test_named_row_and_column_keep_their_own_scope():
    source = (
        HEAD + "<table><caption>2031학년도 수수료</caption>"
        "<tr><th>구분</th><th>도서관</th><th>실험실</th></tr>"
        "<tr><th>장학생</th><td>2030학년도 3200</td><td>면제</td></tr>"
        "<tr><th>일반</th><td>2400</td><td>500</td></tr></table>"
    )
    alignment, [answer] = evaluate(source, QUERY + " 실험실")
    assert alignment["eligible"] and answer["text"] == "<td>면제</td>"
    assert "3200" not in str(answer) and "500" not in str(answer)


@pytest.mark.parametrize(
    "elsewhere",
    [
        "## 2031학년도 인사말\n\n감사합니다.",
        "2031학년도 공지 예정입니다.",
        fees("2031학년도 기숙사비", other="1200", heading="## 생활관\n\n"),
        "<blockquote>" + fees(heading="", other="1200") + "</blockquote>",
    ],
)
def test_unrelated_current_label_does_not_rescue_old_table(elsewhere):
    source = fees("2030학년도 수수료", other="1200") + "\n\n" + elsewhere
    alignment, rows = evaluate(source)
    assert not rows and alignment["reason"] == "scope_mismatch"


@pytest.mark.parametrize(
    "source",
    [
        fees(heading="# 2031학년도 물결대 장학금\n\n", caption="수수료 (2031학년도 제외)"),
        fees(heading="# 2031학년도 물결대 장학금\n\n", caption="2030학년도 수수료"),
        fees(named="장학생 (2031학년도 아님)"),
        fees(caption="2030학년도 수수료", named="2031학년도 장학생"),
    ],
)
def test_explicitly_contradicted_table_field_cannot_inherit_the_wider_year(source):
    alignment, rows = evaluate(source)
    assert not rows and alignment["reason"] == "scope_mismatch"


def test_independent_current_prose_or_table_stays_eligible_alongside_old_table():
    old = fees("2030학년도 수수료", other="1200")
    for addition in ["2031학년도 장학생 수수료는 100원입니다.", fees()]:
        alignment, rows = evaluate(old + "\n\n" + addition)
        assert alignment["eligible"]
        assert not any("2030학년도" in str(row) for row in rows)


def test_a_repeated_topic_inside_an_old_value_cannot_outweigh_current_labels():
    source = fees("2030학년도 수수료", other="1200", answer="장학금 1000") + "\n\n" + fees()
    alignment, [row] = evaluate(source)
    assert alignment["eligible"] and row["text"] == "<td>면제</td>"


@pytest.mark.parametrize("answer", ["면제가 아닙니다", "2030학년도 대비 면제"])
def test_qualification_on_the_value_does_not_negate_or_change_the_caption_year(answer):
    source = fees(answer=answer)
    alignment, [row] = evaluate(source)
    assert alignment["eligible"] and row["text"] == f"<td>{answer}</td>"
    [year] = [e for e in row["scope_evidence"] if e["kind"] == "academic_year"]
    assert year["source"] == "table_caption" and year["value"] == "2031"


@pytest.mark.parametrize(
    "source,expected,options",
    [
        (fees(), "<td>면제</td>", {"query": QUESTION, "context": YEAR}),
        (
            fees("2030학년도 수수료", other="2031학년도 1200"),
            None,
            {"query": QUESTION, "context": YEAR},
        ),
        (fees(answer="2030학년도 대비 면제"), "<td>2030학년도 대비 면제</td>", {"query": QUERY}),
    ],
)
async def test_automatic_storage_and_direct_document_read_use_the_same_scoped_cell(
    tmp_path, source, expected, options
):
    correct = expected is not None
    raw = source.encode()

    async def resolve(host, port):
        return ["93.184.216.34"]

    def transport(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        return httpx.Response(200, headers={"content-type": "text/markdown"}, content=raw)

    async def search(query, **kwargs):
        return {"status": "ok", "results": [{"url": URL, "title": QUERY}]}

    service = CrawlerService(
        Settings(
            db_path=tmp_path / "db.sqlite",
            document_root=tmp_path / "inbox",
            decisions_api="off",
            app_mcp="off",
        ),
        allow_local_files=False,
        fetcher=SafeFetcher(interval=0, resolver=resolve, transport=httpx.MockTransport(transport)),
    )
    service.discovery.search = search
    try:
        found = await service.research_web(**options)
        [loaded] = found["pages"]
        assert loaded["archive_saved"] is correct and loaded["raw_original_stored"] is correct
        if correct:
            assert service.read_archive(URL)["markdown"] == source
        else:
            assert service.archive.get_stored(URL, 10**12) is None
            assert not found["unverified_excerpts"]
        docs = await service.query_docs(
            root_url="https://archive.example.test/", urls=[URL], **options
        )
        for result in (found, docs):
            assert [s["text"] for s in result["sections"] if "table_evidence" in s] == (
                [expected] if correct else []
            )
            assert "academic_year_mismatch" not in result["warnings"]
    finally:
        await service.aclose()
