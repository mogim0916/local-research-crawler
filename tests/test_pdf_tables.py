"""Derived ruled-table view of preserved PDF originals (synthetic PDFs only)."""
import hashlib

import pytest

from local_crawler.config import Settings
from local_crawler.documents import parse_document_bytes
from local_crawler.network import FetchResult
from local_crawler.pdf_tables import pdf_layout
from local_crawler.service import CrawlerService

from pdf_layout_factory import make_layout_pdf, ruled_table

HEADER = ["모집군", "모집단위", "모집인원"]


def two_tables(*, shuffled=False, filled=False):
    caption_a = [("text", 50, 785, "가군", 11)]
    table_a = ruled_table(50, 775, [80, 150, 60], [HEADER, ["가군", "경영학부", "40"], ["", "경제학과", "35"]],
                          merges={(1, 0): (2, 1)}, filled_borders=filled)
    caption_b = [("text", 50, 700, "다군", 11)]
    table_b = ruled_table(50, 690, [80, 150, 60], [HEADER, ["다군", "인문사회자율전공", "30"],
                                                  ["", "자연과학자율전공", "25"], ["", "공학자율전공", "20"]],
                          merges={(1, 0): (3, 1)}, filled_borders=filled)
    title = [("text", 50, 810, "2027학년도 모집단위별 모집인원", 14)]
    # Content-stream order differs from visual order, as in many HWP exports:
    # the second table's rows are drawn before the first table's caption.
    parts = [title, table_b, caption_a, table_a, caption_b] if shuffled else [title, caption_a, table_a, caption_b, table_b]
    return make_layout_pdf([[op for part in parts for op in part]])


def test_plain_text_order_can_attach_rows_to_the_wrong_group_but_layout_view_keeps_membership():
    data = two_tables(shuffled=True)
    text = parse_document_bytes(data, ".pdf")["markdown"]
    # Reproduces the reported hazard: in stream order the second table's rows precede "가군".
    assert text.index("인문사회자율전공") < text.index("가군")
    page = pdf_layout(data, 1, 1, max_input_bytes=10**7)["pages"][0]
    first, second = page["tables"]
    assert first["caption_candidates"][0]["text"] == "가군"
    assert second["caption_candidates"][0]["text"] == "다군"
    assert first["columns"] == second["columns"] == HEADER
    assert [row[1] for row in first["rows"]] == ["경영학부", "경제학과"]
    assert second["rows"] == [["다군", "인문사회자율전공", "30"], ["↑ 다군", "자연과학자율전공", "25"],
                              ["↑ 다군", "공학자율전공", "20"]]
    assert second["merged_cells"] == [{"row": 1, "col": 0, "rowspan": 3, "colspan": 1, "text": "다군"}]
    assert page["reading_order"].splitlines() == ["2027학년도 모집단위별 모집인원", "가군", "[table p1-t1]",
                                                  "다군", "[table p1-t2]"]
    assert first["verified"] is False and first["structure_basis"] == "ruling_lines"


def test_filled_rectangle_borders_and_multilevel_headers():
    ops = ruled_table(50, 760, [120, 60, 60], [["모집단위", "2026학년도", ""], ["", "경쟁률", "충원율"],
                                               ["인문사회자율전공", "4.21", "120%"]],
                      merges={(0, 0): (2, 1), (0, 1): (1, 2)}, filled_borders=True)
    table = pdf_layout(make_layout_pdf([ops]), 1, 1, max_input_bytes=10**7)["pages"][0]["tables"][0]
    assert table["header_rows_guess"] == 2
    assert table["columns"] == ["모집단위", "2026학년도 / 경쟁률", "2026학년도 / 충원율"]
    assert table["rows"] == [["인문사회자율전공", "4.21", "120%"]]


def test_unruled_page_reports_reading_order_without_inventing_tables():
    data = make_layout_pdf([[("text", 50, 800, "모집단위 모집인원", 10), ("text", 50, 780, "경영학부 40", 10)]])
    page = pdf_layout(data, 1, 1, max_input_bytes=10**7)["pages"][0]
    assert page["tables"] == []
    assert page["reading_order"] == "모집단위 모집인원\n경영학부 40"
    assert any("without lines" in note for note in page["notes"])


def test_page_border_frame_is_not_a_table():
    data = make_layout_pdf([[("rect", 20, 20, 555, 802), ("text", 50, 800, "안내문", 10)]])
    assert pdf_layout(data, 1, 1, max_input_bytes=10**7)["pages"][0]["tables"] == []


def test_layout_view_limits_pages():
    data = make_layout_pdf([[("text", 50, 800, f"p{n}", 10)] for n in range(12)])
    with pytest.raises(ValueError, match="at most 10"):
        pdf_layout(data, 1, 11, max_input_bytes=10**7)


@pytest.fixture
def service(tmp_path):
    made = CrawlerService(Settings(db_path=tmp_path / "isolated.db", document_root=tmp_path / "inbox", app_mcp="off"),
                          fetcher=None, allow_local_files=True)
    yield made


async def test_read_archive_tables_view_uses_preserved_encrypted_original(service, tmp_path):
    data = two_tables(shuffled=True, filled=True)
    encrypted = make_layout_pdf([[("text", 50, 800, "다군 모집인원", 10)]], encrypt_owner="owner")
    (tmp_path / "inbox").mkdir()
    (tmp_path / "inbox" / "guide.pdf").write_bytes(data)
    (tmp_path / "inbox" / "locked.pdf").write_bytes(encrypted)
    saved = await service.parse_document("guide.pdf")
    before = service.archive.get(saved["url"], 10**12)
    view = service.read_archive(saved["url"], pages="1", view="tables")
    assert view["view"] == "tables" and view["pages"] == "1"
    assert view["original_sha256"] == hashlib.sha256(data).hexdigest()
    assert [table["caption_candidates"][0]["text"] for table in view["layout_pages"][0]["tables"]] == ["가군", "다군"]
    assert view["page_views"] == [{"page": 1, "source_url": None, "original_sha256": view["original_sha256"]}]
    assert view["structure"]["verified"] is False
    after = service.archive.get(saved["url"], 10**12)
    assert after["markdown"] == before["markdown"]  # the derived view never edits archived text
    locked = await service.parse_document("locked.pdf")
    assert any("owner password only" in warning for warning in locked["warnings"])
    assert service.archive.get(locked["url"], 10**12)["pdf_encryption"]["opened_with"] == "empty_user_password"
    locked_view = service.read_archive(locked["url"], pages="1", view="tables")
    assert locked_view["pdf_encryption"]["encrypted"] is True
    assert "다군 모집인원" in locked_view["layout_pages"][0]["reading_order"]
    with pytest.raises(ValueError, match="requires pages"):
        service.read_archive(saved["url"], view="tables")


async def test_tables_view_requires_stored_original_and_web_page_view_links(tmp_path):
    url = "https://www.univ.ac.kr/guide.pdf"
    data = two_tables()

    class Fetcher:
        async def fetch(self, target, **_):
            return FetchResult(target, data, "application/pdf", 200, {}, len(data), len(data))

        async def aclose(self):
            pass

    service = CrawlerService(Settings(db_path=tmp_path / "a.db", document_root=tmp_path / "inbox", app_mcp="off"),
                             fetcher=Fetcher(), allow_local_files=False)
    await service.research_web("다군 모집인원", urls=[url], detail="full")
    view = service.read_archive(url, pages="1", view="tables")
    assert view["page_views"][0]["source_url"] == url + "#page=1"
    page = service.archive.get(url, 10**12)
    service.originals.root = tmp_path / "missing-originals"
    with pytest.raises(ValueError, match="original_unavailable"):
        service.read_archive(url, pages="1", view="tables")
    assert page["original"]["stored"] is True
