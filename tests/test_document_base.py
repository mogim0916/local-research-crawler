import pytest

from local_crawler._table_source import source_tables
from local_crawler.document_base import (
    MAX_OUTPUT_CHARS, Cell, DocumentParseError, Output, document_page, first_run, table_markdown,
)
from local_crawler import document_formats
from local_crawler.document_formats import BY_ENGINE, BY_SUFFIX, FORMATS, KNOWN, SUFFIXES
from local_crawler.document_types import document_suffix
from local_crawler.documents import parse_document_bytes
from local_crawler.query_intent import _PROTECTED_TEX, _literal_parser


def test_a_plain_table_is_a_pipe_table_that_keeps_every_character():
    text = table_markdown([["이름", "값|단위"], ["경로 C:\\a", "1\n2"], ["짧은 행"]], header=True)
    assert text.splitlines() == ["| 이름 | 값\\|단위 |", "| --- | --- |", "| 경로 C:\\\\a | 1<br>2 |", "| 짧은 행 |  |"]


def test_the_first_row_is_a_header_only_when_the_document_says_so():
    assert table_markdown([["1", "2"]]).splitlines() == ["|  |  |", "| --- | --- |", "| 1 | 2 |"]


def test_merged_cells_become_html_that_the_table_reader_understands():
    text = table_markdown([[Cell("<b>구분</b>", rowspan=2), Cell("점수", colspan=2)], ["국어", "수학"]])
    assert '<td rowspan="2">&lt;b&gt;구분&lt;/b&gt;</td><td colspan="2">점수</td>' in text
    assert len(source_tables(text, _literal_parser(), _PROTECTED_TEX)) == 1


@pytest.mark.parametrize("span", [0, -1, 1001])
def test_impossible_spans_are_refused(span):
    with pytest.raises(DocumentParseError):
        table_markdown([[Cell("x", colspan=span)]])


def test_an_empty_table_writes_nothing():
    assert table_markdown([["", " "], []]) == table_markdown([]) == ""


def test_output_stops_at_its_limit():
    output = Output(limit=10)
    output.add("12345")
    output.add("  \n")
    with pytest.raises(DocumentParseError, match="10-character limit"):
        output.add("6789")
    assert output.text() == "12345" and Output().limit == MAX_OUTPUT_CHARS


def test_a_result_names_what_it_left_out_and_is_never_empty():
    page = document_page("본문", engine="x", omitted={"image": 2, "chart": 0})
    assert page["quality"]["status"] == "limited" and page["quality"]["unsupported_elements"] == {"image": 2}
    assert "image (2)" in page["warnings"][-1]
    assert document_page("본문", engine="x")["quality"]["status"] == "extracted"
    with pytest.raises(DocumentParseError) as caught:
        document_page(" \n", engine="x")
    assert caught.value.code == "empty"


def test_the_format_table_is_the_only_list_of_formats():
    assert {".pdf", ".docx", ".doc", ".hwp", ".hwpx", ".odt", ".rtf", ".epub", ".pptx", ".ppt", ".odp", ".csv"} <= set(SUFFIXES)
    assert len(KNOWN) == sum(len(item.suffixes) for item in {id(item): item for item in KNOWN.values()}.values())
    for item in FORMATS.values():
        assert callable(item.load())
        assert all(BY_ENGINE[engine] is item for engine in item.engines) and all(BY_SUFFIX[suffix] is item for suffix in item.suffixes)
        # A picture is known by its bytes only.
        found = document_suffix("https://example.org/f", item.mimes[0], b"plain text without any signature")
        assert found == (None if item.name == "image" else "." + item.name)
    with pytest.raises(DocumentParseError, match=r"\.xyz is not a supported document\. Supported: PDF, DOCX, DOC, HWP, HWPX"):
        parse_document_bytes(b"x", ".xyz")


def test_the_range_to_ask_for_next_holds_only_missing_units():
    assert [first_run(numbers) for numbers in ([], [7], [9, 4, 5, 8], range(3, 900))] == [None, "7", "4-5", "3-302"]


def test_a_missing_optional_package_is_named(monkeypatch):
    kind = KNOWN["xlsx"]
    monkeypatch.setattr(document_formats, "FORMATS", {name: item for name, item in FORMATS.items() if name != kind.name})
    assert document_formats.why_unsupported(".xlsx") == '.xlsx files need optional packages: pip install "local-crawler[sheets]".'
