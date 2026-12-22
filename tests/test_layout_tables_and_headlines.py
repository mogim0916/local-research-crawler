"""Tables that only arrange a page read as text; data tables and citable cells keep their structure."""

from local_crawler.extraction import extract_html_page

STORY = "".join(f"<p>공개 기사 {n}번째 문단으로 충분한 길이의 설명을 담고 있습니다. 다음 문단과 이어집니다.</p>" for n in range(8))


def _page(body, title="회의 결과를 공개했습니다 | 예시신문"):
    raw = f"<html><head><title>{title}</title></head><body>{body}</body></html>".encode()
    return extract_html_page(raw, "https://news.example/view.asp?idx=3")


def test_a_page_built_from_nested_tables_becomes_text():
    page = _page(f"<table width=952><tr><td colspan=2><table><tr><td>머리</td></tr></table></td></tr>"
                 f"<tr><td rowspan=2>{STORY}</td><td>사이드 안내</td></tr><tr><td>아래</td></tr></table>")
    assert "```" not in page["markdown"] and "<td" not in page["markdown"]
    assert all(f"공개 기사 {n}번째" in page["markdown"] for n in range(8))


def test_a_merged_data_table_keeps_its_cells_without_styling():
    page = _page(STORY + "<table class='w-full' border=0><tr><td colspan='2' style='x' class='y'>합계 구분</td></tr>"
                 "\r\n\r\n<tr><td>가</td><td>1,234</td></tr><tr><td>나</td><td>5.60</td></tr></table>")
    text = page["markdown"]
    assert '<td colspan="2">합계 구분</td>' in text and "<td>1,234</td>" in text and "<td>5.60</td>" in text
    assert "class=" not in text and "&#13;" not in text


def test_a_labelled_table_is_kept_verbatim_for_cell_citations():
    table = '<table class="key"><tr><th scope="col" colspan="2">기간(일)</th></tr><tr><td>7.20</td><td>5.03</td></tr></table>'
    assert table in _page(STORY + table)["markdown"]


def test_the_headline_is_restored_only_when_the_document_title_confirms_it():
    head = "<header><h1>예시신문</h1></header><div><h2>회의 결과를 공개했습니다</h2></div>"
    page = _page(f"{head}<article>{STORY}</article>")
    assert page["markdown"].startswith("# 회의 결과를 공개했습니다\n\n") and page["markdown"].count("회의 결과를") == 1
    other = _page(f"<div><h2>전혀 다른 추천 기사 제목</h2></div><article>{STORY}</article>")
    assert "추천 기사" not in other["markdown"]
    hidden = _page(f"<div hidden><h2>회의 결과를 공개했습니다</h2></div><article>{STORY}</article>")
    assert not hidden["markdown"].startswith("# ")
