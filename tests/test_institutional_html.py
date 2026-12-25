"""Synthetic institutional bulletin wrappers and explicit attachment hints."""

from urllib.parse import urlencode

import pytest

from local_crawler.extraction import extract_html_page
from local_crawler.html_dom import ExtractionError


URL = "https://admission.example.test/admission/view.do?id=7"
PROSE = ("지원자는 제출 서류와 지원 자격을 모집요강 원문에서 확인해야 합니다. "
         "원서 접수는 2026년 9월 7일부터 9월 11일까지이며 마감 뒤에는 접수하지 않습니다. ")
BODY = (f"<h1>2027학년도 수시 학생부종합전형</h1><p>{PROSE}</p>"
        '<table><tr><th rowspan="2">전형</th><th colspan="2">모집인원</th></tr>'
        '<tr><th>일반</th><th>특별</th></tr><tr><td>학생부종합</td><td>120명</td><td>30명</td></tr>'
        '</table><p><a href="/download.do?id=7">모집요강.pdf</a></p>')


def document(body, title="2027학년도 모집 안내"):
    return (f'<html><head><meta charset="utf-8"><title>{title}</title></head>'
            f'<body><main>{body}</main></body></html>').encode()


def test_bulletin_form_unwrap_preserves_authored_body_and_merged_table():
    plain = extract_html_page(document(BODY), URL)
    wrapped = extract_html_page(document('<form name="board" action="/submit" method="post">'
                                         + BODY + '</form>'), URL)
    assert wrapped["markdown"] == plain["markdown"]
    assert PROSE.strip() in wrapped["markdown"]
    assert 'rowspan="2"' in wrapped["markdown"] and 'colspan="2"' in wrapped["markdown"]
    assert "120명" in wrapped["markdown"] and "30명" in wrapped["markdown"]
    assert wrapped["resources"] == plain["resources"]
    assert wrapped["resources"][0]["format_verified"] is False
    assert wrapped["quality"]["content_forms_unwrapped"] == 1
    assert wrapped["quality"]["post_forms"] == 1


def test_bulletin_controls_are_removed_without_losing_authored_labels():
    controls = ('<input name="token" value="SECRET_INPUT">'
                '<select><option>SECRET_SELECT</option></select>'
                '<textarea>SECRET_TEXTAREA</textarea><button>SECRET_BUTTON</button>')
    labelled = BODY.replace(PROSE, PROSE + '<label>지원 전형 설명입니다.</label>')
    page = extract_html_page(document('<form>' + labelled + controls + '</form>'), URL)
    assert "지원 전형 설명입니다." in page["markdown"]
    assert PROSE.strip() in page["markdown"]
    assert "SECRET_" not in page["markdown"]


@pytest.mark.parametrize("body,title", [
    ('<form><input type="password"><button>Sign in</button></form>', "Login"),
    ('<form id="challenge-form">Checking</form>'
     '<script src="/cdn-cgi/challenge-platform/test.js"></script>', "Just a moment..."),
])
def test_unwrapping_does_not_admit_login_or_challenge(body, title):
    with pytest.raises(ExtractionError):
        extract_html_page(document(body, title), URL)


@pytest.mark.parametrize("extension", ["pdf", "docx", "docm", "doc", "epub", "hwp", "hwpx", "pptx"])
def test_extensionless_downloads_report_explicit_label_as_unverified_hint(extension):
    page = extract_html_page(document(f'<p>{PROSE}</p><a href="/download.do?id=7">'
                                      f'2027학년도 모집요강.{extension}</a>'), URL)
    resource, = page["resources"]
    assert resource["url"] == "https://admission.example.test/download.do?id=7"
    assert resource["type"] == resource["format_hint"] == extension
    assert resource["format_hint_source"] == "link_label"
    assert resource["format_verified"] is False and resource["downloaded"] is False
    assert "parser_support" not in resource


def test_a_download_without_its_optional_reader_says_so(monkeypatch):
    monkeypatch.setattr("local_crawler.html_links.BY_SUFFIX", {})
    page = extract_html_page(document(f'<p>{PROSE}</p><a href="/download.do?id=7">명단.xlsx</a>'), URL)
    resource, = page["resources"]
    assert resource["type"] == "xlsx" and resource["parser_support"] == "unsupported"
    assert resource["unsupported_reason"] == "optional_packages_missing"


@pytest.mark.parametrize("key", ["fileName", "fname", "furl"])
def test_percent_encoded_korean_query_filename_is_observed_without_rewriting_url(key):
    href = "/download.do?" + urlencode({key: "2027학년도_수시_모집요강.PDF", "id": "7"})
    page = extract_html_page(document(f'<p>{PROSE}</p><a href="{href}">첨부파일</a>'), URL)
    resource, = page["resources"]
    assert resource["url"] == "https://admission.example.test" + href
    assert resource["type"] == "pdf"
    assert resource["format_hint_source"] == "url_query_filename"
    assert resource["format_verified"] is False


def test_download_attribute_is_an_explicit_filename_hint():
    page = extract_html_page(document(f'<p>{PROSE}</p><a href="/download?id=1" '
                                      'download="모집요강.docx">첨부</a>'), URL)
    resource, = page["resources"]
    assert resource["type"] == "docx"
    assert resource["format_hint_source"] == "download_attribute"


def test_unsafe_pseudo_urls_and_javascript_functions_are_not_attachment_candidates():
    links = ('<a href="javascript:downloadFile(7)">모집요강.pdf</a>'
             '<a href="file:///private/guide.pdf">모집요강.pdf</a>'
             '<a href="data:application/pdf;base64,AAA">모집요강.pdf</a>'
             '<a href="#" onclick="downloadFile(7)">모집요강.pdf</a>'
             '<button onclick="downloadFile(8)">모집요강.pdf</button>')
    page = extract_html_page(document(f'<p>{PROSE}</p>{links}'), URL)
    assert page["resources"] == []
    assert "javascript:" not in page["markdown"]
    assert "file:///" not in page["markdown"]
    assert "data:application" not in page["markdown"]
    assert "downloadFile" not in page["markdown"]
    assert page["quality"]["script_navigation_links"] == 3
    assert len(page["unresolved_resources"]) == 3
    assert all("url" not in row and row["reason"] == "script_navigation_unresolved"
               for row in page["unresolved_resources"])


def test_generic_download_words_and_misleading_filename_suffix_do_not_infer_format():
    links = ('<a href="/download?id=1">PDF 다운로드</a>'
             '<a href="/download?id=2">모집요강.pdf.exe</a>'
             '<a href="/download?description=guide.pdf">첨부</a>')
    page = extract_html_page(document(f'<p>{PROSE}</p>{links}'), URL)
    assert page["resources"] == []


def test_existing_pdf_resource_contract_is_unchanged():
    page = extract_html_page(document(f'<p>{PROSE}</p><a href="/guide.pdf">모집요강</a>'), URL)
    assert page["resources"] == [{"url": "https://admission.example.test/guide.pdf",
                                  "label": "모집요강", "type": "pdf"}]


def test_search_and_inline_login_forms_do_not_pollute_authored_article():
    search = ('<form id="searchForm" method="post"><h2>검색 도우미</h2>'
              '<table><tr><td>SEARCH_FORM_NOISE</td><td><input name="q"></td></tr></table></form>')
    login = ('<form><h2>로그인</h2><p>LOGIN_FORM_NOISE</p>'
             '<input name="username"><input type="password"></form>')
    page = extract_html_page(document(search + BODY + login), URL)
    assert PROSE.strip() in page["markdown"]
    assert "FORM_NOISE" not in page["markdown"]
    assert page["quality"]["content_forms_unwrapped"] == 0
    assert page["quality"]["noncontent_forms_removed"] == 2
    assert page["quality"]["post_forms"] == 1


@pytest.mark.parametrize("contents", [f"<p>{PROSE}추가적인 안내입니다.</p>", PROSE])
def test_long_paragraph_or_major_body_text_qualifies_as_readable_form(contents):
    plain = extract_html_page(document(contents), URL)
    wrapped = extract_html_page(document("<form>" + contents + "</form>"), URL)
    assert wrapped["markdown"] == plain["markdown"]
    assert PROSE.strip() in wrapped["markdown"]
    assert wrapped["quality"]["content_forms_unwrapped"] == 1


def test_short_control_form_is_removed_without_reclassifying_label_as_body():
    page = extract_html_page(document(BODY + '<form><label>CONTROL_NOISE</label>'
                                      '<input name="query"><button>Submit</button></form>'), URL)
    assert "CONTROL_NOISE" not in page["markdown"]
    assert page["quality"]["noncontent_forms_removed"] == 1


def test_unresolved_script_resource_rows_and_raw_attributes_are_bounded():
    links = ''.join(f'<a href="javascript:downloadFile({i},\'{"x" * 300}\')">'
                    f'{"긴파일이름" * 60}.pdf</a>' for i in range(60))
    page = extract_html_page(document(f'<p>{PROSE}</p>{links}'), URL)
    assert page["resources"] == []
    assert page["quality"]["script_navigation_links"] == 60
    assert len(page["unresolved_resources"]) == 50
    assert all(len(row["raw_attribute"]) <= 200 and len(row["label"]) <= 200
               for row in page["unresolved_resources"])


@pytest.mark.parametrize("navigation", ["history.back();", "window.history.go(-1);",
                                         "location.href='/main';", "window.location='/main';"])
def test_short_executable_alert_navigation_is_rejected(navigation):
    raw = document('<script>alert("잘못된 접근입니다.");' + navigation + '</script>')
    with pytest.raises(ExtractionError, match="alert/navigation rejection"):
        extract_html_page(raw, URL)


def test_alert_navigation_without_body_element_is_also_rejected():
    with pytest.raises(ExtractionError, match="alert/navigation rejection"):
        extract_html_page(b'<script>alert("Unavailable");history.back();</script>', URL)


@pytest.mark.parametrize("source", [
    '<pre><code>alert("Example");history.back();</code></pre>',
    '<script type="application/ld+json">alert("Example");history.back();</script>',
    '<script>const example = \'alert("Example");history.back();\';</script>',
])
def test_alert_code_examples_and_inert_script_data_are_not_rejections(source):
    assert extract_html_page(document(source), URL)["engine"] == "markdownify:generic"


def test_news_article_with_alert_script_is_not_a_short_navigation_rejection():
    page = extract_html_page(document('<article><p>' + PROSE * 3 + '</p>'
                                      '<script>alert("Example");history.back();</script></article>'), URL)
    assert PROSE.strip() in page["markdown"]


def test_cp949_extended_korean_with_legacy_euckr_declaration_is_preserved():
    prose = "똠 학생의 지원 자격은 모집요강을 확인하십시오. " * 6
    raw = ('<html><head><meta charset="euc-kr"><title>똠 지원 안내</title></head>'
           '<body><main><h1>똠 전형</h1><p>' + prose + '</p></main></body></html>').encode('cp949')
    page = extract_html_page(raw, URL)
    assert "똠" in page["title"] and prose.strip() in page["markdown"]
    assert "�" not in page["markdown"]
