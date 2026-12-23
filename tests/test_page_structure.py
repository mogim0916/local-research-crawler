"""Regression tests for generic HTML page structure, links, code placement, tables and chrome."""

from __future__ import annotations

from lxml import html
from markdown_it import MarkdownIt

from local_crawler import extraction, html_render
from local_crawler.extraction import extract_html_page
from local_crawler.html_encoding import html_options
from local_crawler.service import _html_page

PROSE = "".join(
    f"<p>공개 문서의 {n}번째 문단으로 충분한 설명과 수치 {n}.25를 담고 있으며 다음 문단으로 이어집니다.</p>"
    for n in range(1, 9)
)


def _doc(body: str, *, title: str = "예시 문서", head: str = "") -> bytes:
    return (
        f'<!doctype html><html><head><meta charset="utf-8"><title>{title}</title>{head}</head>'
        f"<body>{body}</body></html>"
    ).encode("utf-8")


def _extract(body: str, url: str = "https://site.example/docs/page", *, title: str = "예시 문서", head: str = "") -> dict:
    raw = _doc(body, title=title, head=head)
    return _html_page(raw, url, **html_options(_html_page, "text/html; charset=utf-8"))


def _empty_code_fences(markdown: str) -> int:
    lines = markdown.splitlines()
    i = 0
    empty = 0
    while i < len(lines):
        line = lines[i].lstrip()
        marker = line[:3]
        if marker in ("```", "~~~") and len(line) - len(line.lstrip(marker[0])) >= 3:
            ch = marker[0]
            width = len(line) - len(line.lstrip(ch))
            j = i + 1
            body = []
            while j < len(lines):
                cand = lines[j].lstrip()
                if cand.startswith(ch * width) and not cand.lstrip(ch).strip():
                    break
                body.append(lines[j])
                j += 1
            if j < len(lines) and not "".join(body).strip():
                empty += 1
            i = j + 1
        else:
            i += 1
    return empty


def test_listing_recovers_titles_and_links_when_density_strips_urls(monkeypatch):
    items = "".join(
        f'<article><h3><a href="/news/{n}" title="상세 보기">지역 소식 {n}번: 공공 도서관 개관 안내 및 이용 시간</a></h3>'
        f"<span>2026-12-{n:02d}</span></article>"
        for n in range(1, 22)
    )
    plain_only = "\n\n".join(f"2026-12-{n:02d}" for n in range(1, 22))
    monkeypatch.setattr(extraction.trafilatura, "extract", lambda *args, **kwargs: plain_only)

    page = _extract(f"<main>{items}</main>", url="https://news.example/section/list.html")
    md = page["markdown"]
    assert "https://news.example/news/1" in md
    assert "https://news.example/news/21" in md
    assert "지역 소식 1번: 공공 도서관 개관 안내 및 이용 시간" in md
    assert "지역 소식 21번: 공공 도서관 개관 안내 및 이용 시간" in md


def test_partial_link_stripping_triggers_recovery_including_titled_links(monkeypatch):
    items = "".join(
        f'<li><a href="/post/{n}" title="글 이동">한국어 공지사항 제목 {n}번째 게시물과 세부 일정 안내입니다</a></li>'
        for n in range(1, 28)
    )
    # Simulate density output that kept 2 links and flattened the other 25 labels to plain text.
    flattened = (
        '[한국어 공지사항 제목 1번째 게시물과 세부 일정 안내입니다](https://news.example/post/1 "글 이동")\n\n'
        '[한국어 공지사항 제목 2번째 게시물과 세부 일정 안내입니다](https://news.example/post/2 "글 이동")\n\n'
        + "\n\n".join(f"한국어 공지사항 제목 {n}번째 게시물과 세부 일정 안내입니다" for n in range(3, 28))
    )
    monkeypatch.setattr(extraction.trafilatura, "extract", lambda *args, **kwargs: flattened)

    page = _extract(f"<main><ul>{items}</ul></main>", url="https://news.example/board")
    md = page["markdown"]
    assert "https://news.example/post/27" in md
    assert "https://news.example/post/10" in md


def test_table_layout_front_page_still_recovers_stripped_links(monkeypatch):
    links = "".join(
        f'<tr><td><a href="/article/{n}">농업 뉴스 속보 {n}번 제목 안내</a></td></tr>'
        for n in range(1, 18)
    )
    body = (
        "<table><tr><td>머리글 영역</td></tr></table>"
        f"<table><tr><td>{links}</td></tr></table>"
    )
    plain = "\n".join(f"농업 뉴스 속보 {n}번 제목 안내" for n in range(1, 18))
    monkeypatch.setattr(extraction.trafilatura, "extract", lambda *args, **kwargs: plain)

    page = _extract(body, url="https://news.example/index.html")
    assert "https://news.example/article/1" in page["markdown"]
    assert "https://news.example/article/17" in page["markdown"]


def test_short_article_with_sidebar_links_is_not_replaced_by_links():
    sidebar = "".join(f'<li><a href="/other/{n}">관련 목록 항목 {n}번 링크</a></li>' for n in range(1, 25))
    body = (
        f"<article><h1>도서관 소식</h1>{PROSE}</article>"
        f"<aside><ul>{sidebar}</ul></aside>"
    )
    page = _extract(body, url="https://news.example/story/42")
    assert "공개 문서의 1번째 문단" in page["markdown"]
    assert "관련 목록 항목 20번" not in page["markdown"]


def test_figcaptions_survive_generic_density_extraction_without_image_spam():
    caption = "1번 자료 - 2026년 12월 영천읍성 남문 복원 기본계획 보고회 발표"
    body = (
        f"<main><h1>복원 기록</h1>{PROSE}"
        '<figure><img src="/pic/gate.jpg?signature=secret" alt="남문 사진">'
        f"<figcaption>{caption}</figcaption></figure>{PROSE}</main>"
    )
    page = _extract(body, url="https://blog.example/post/1")
    md = page["markdown"]
    assert caption in md
    assert "signature=secret" not in md
    assert page["images"][0]["caption"] == caption


def test_hidden_or_aside_figcaptions_are_never_promoted():
    body = (
        f"<main><h1>복원 기록</h1>{PROSE}"
        '<figure hidden><img src="/a.jpg" alt="a"><figcaption>숨겨진 캡션 문구</figcaption></figure>'
        '<aside><figure><img src="/b.jpg" alt="b"><figcaption>사이드바 캡션 문구</figcaption></figure></aside>'
        "</main>"
    )
    page = _extract(body)
    assert "숨겨진 캡션 문구" not in page["markdown"]
    assert "사이드바 캡션 문구" not in page["markdown"]


def test_adjacent_links_get_space_without_breaking_punctuation():
    body = (
        f"<main><h1>링크 간격</h1>{PROSE}"
        '<p>문서 링크로 <a href="/openapi.json">OpenAPI spec</a><a href="/postman.json">Postman collection</a> 자료를 제공하며, '
        '구두점 경계인 <a href="/c">다</a><a href="/d">.</a> 앞뒤에는 공백을 넣지 않고 그대로 유지합니다.</p>'
        f"{PROSE}</main>"
    )
    page = _extract(body)
    md = page["markdown"]
    assert "[OpenAPI spec](https://site.example/openapi.json) [Postman collection](https://site.example/postman.json)" in md
    assert "[다](https://site.example/c)[.](https://site.example/d)" in md


def test_div_and_figure_wrapped_code_blocks_stay_in_place():
    body = (
        f"<main><h1>API 문서</h1>{PROSE}"
        "<h2>인증</h2>"
        '<div class="code-tab"><pre><code>curl https://api.example/v1/items</code></pre></div>'
        "<p>응답 형식은 아래와 같습니다.</p>"
        '<figure class="highlight"><pre><code>{"ok": true, "count": 42}</code></pre></figure>'
        "<p>호출 후 상태를 확인하세요.</p>"
        '<div class="endpoint"><div>POST</div><code>/v1/upload</code></div>'
        "<p>마지막 설명 문단입니다. 이 문단은 충분히 길게 작성하여 추출 범위를 유지합니다.</p></main>"
    )
    page = _extract(body, url="https://docs.example/api")
    md = page["markdown"]
    assert "본문 추출에서 위치가 유지되지 않은" not in md
    assert md.index("인증") < md.index("curl https://api.example/v1/items") < md.index("응답 형식은")
    assert md.index("응답 형식은") < md.index('"count": 42') < md.index("호출 후 상태를")
    assert "`/v1/upload`" in md
    assert _empty_code_fences(md) == 0


def test_empty_pre_blocks_emit_no_empty_fences_or_empty_appendix():
    body = (
        f"<main><h1>결과 화면</h1>{PROSE}"
        '<div><pre><code id="result"></code></pre></div>'
        "<div><pre>   \n\t  </pre></div></main>"
    )
    page = _extract(body)
    md = page["markdown"]
    assert _empty_code_fences(md) == 0
    assert "본문 추출에서 위치가 유지되지 않은" not in md
    assert page["quality"]["code_blocks"] == 0


def test_hidden_and_paywall_code_blocks_are_never_promoted():
    body = (
        f"<main><h1>문서</h1>{PROSE}"
        '<div hidden><pre><code>HIDDEN_CODE_TOKEN</code></pre></div>'
        '<div style="display:none"><pre><code>NONE_CODE_TOKEN</code></pre></div>'
        '<div class="paywall"><pre><code>PAYWALL_CODE_TOKEN</code></pre></div>'
        "</main>"
    )
    page = _extract(body)
    for forbidden in ("HIDDEN_CODE_TOKEN", "NONE_CODE_TOKEN", "PAYWALL_CODE_TOKEN"):
        assert forbidden not in page["markdown"]


def test_simple_authored_and_details_tables_render_as_markdown_tables():
    simple = (
        '<table class="w-full"><thead><tr><th>Name</th><th>Required</th><th>Description</th></tr></thead>'
        "<tbody>"
        '<tr><td><code>limit</code></td><td><div class="badge">Optional</div></td><td>Max 100 items</td></tr>'
        '<tr><td><code>cursor</code></td><td><div class="badge">Required</div></td><td>Page token</td></tr>'
        "</tbody></table>"
    )
    body = (
        f"<main><h1>API Reference</h1>"
        f'<section id="auth"><h2>Authentication</h2><p>First auth explanation paragraph.</p><p>Second auth paragraph.</p>{simple}</section>'
        '<section id="endpoints"><h2>Endpoints</h2><p>Endpoint overview prose one.</p><p>Endpoint overview prose two.</p>'
        f'<details open><summary>GET /items</summary>{simple}</details></section>'
        '<section id="errors"><h2>Errors</h2><p>Error overview paragraph.</p></section></main>'
    )
    page = _extract(body, url="https://docs.example/reference")
    md = page["markdown"]
    assert "<table" not in md
    assert "| Name | Required | Description |" in md
    assert "| `limit` | Optional | Max 100 items |" in md
    assert "| `cursor` | Required | Page token |" in md


def test_noop_span_table_becomes_markdown_while_merged_and_scoped_stay_html():
    noop = (
        '<table><thead><tr><th colspan="1">항목</th><th rowspan="1">값</th></tr></thead>'
        "<tbody><tr><td>가</td><td>10</td></tr><tr><td>나</td><td>20</td></tr></tbody></table>"
    )
    merged = (
        '<table><tr><td colspan="2">합계 구간</td></tr>'
        "<tr><td>가</td><td>1,234</td></tr><tr><td>나</td><td>5.60</td></tr></table>"
    )
    scoped = (
        '<table><tr><th scope="col">기간</th><th scope="col">수치</th></tr>'
        "<tr><td>7.20</td><td>5.03</td></tr></table>"
    )
    # 1. No-op span=1 table
    p_noop = _extract(f"<article>{PROSE}{noop}</article>")
    assert "<table" not in p_noop["markdown"]
    assert "10" in p_noop["markdown"] and "20" in p_noop["markdown"]
    # 2. Real colspan=2 keeps HTML (nothing repeated silently)
    p_merged = _extract(f"<article>{PROSE}{merged}</article>")
    assert 'colspan="2"' in p_merged["markdown"] and "1,234" in p_merged["markdown"]
    # 3. Scoped table nested inside a merged outer layout table keeps scope= verbatim
    p_scoped = _extract(f'<table><tr><td colspan="2">머리글</td></tr><tr><td>{PROSE}</td><td>{scoped}</td></tr></table>')
    assert scoped in p_scoped["markdown"]


def test_outer_layout_table_unwraps_even_when_inner_plain_data_table_has_th():
    inner = "<table><thead><tr><th>항목</th><th>금액</th></tr></thead><tbody><tr><td>기본</td><td>3,500</td></tr></tbody></table>"
    body = f'<table width="950"><tr><td>머리글 영역</td></tr><tr><td>{PROSE}{inner}</td></tr></table>'
    page = _extract(body, url="https://legacy.example/view.html")
    md = page["markdown"]
    assert "<td" not in md
    assert "3,500" in md and "공개 문서의 1번째 문단" in md


def test_recovery_strips_skip_links_cookie_banners_and_header_menus_but_keeps_real_content():
    skip = (
        '<div class="skip-nav">'
        '<a href="#content">본문으로 바로가기</a>'
        '<a href="#gnb">주메뉴 바로가기</a>'
        "</div>"
    )
    header = (
        '<header><div class="gnb">'
        + "".join(f'<a href="/m/{n}">메뉴 {n}</a>' for n in range(1, 12))
        + "</div></header>"
    )
    cookie = (
        '<div id="onetrust-consent-sdk" class="cookie-banner">'
        "<p>We use cookies to improve your experience. Accept all cookies or manage preferences.</p>"
        "</div>"
    )
    items = "".join(f'<li><a href="/item/{n}">실제 목록 기사 제목 {n}번째 항목</a></li>' for n in range(1, 20))
    page = _extract(f"{skip}{header}{cookie}<main><ul>{items}</ul></main>", url="https://site.example/")
    md = page["markdown"]
    assert "본문으로 바로가기" not in md
    assert "주메뉴 바로가기" not in md
    assert "We use cookies" not in md
    assert "메뉴 5" not in md
    assert "실제 목록 기사 제목 1번째 항목" in md
    assert "https://site.example/item/19" in md


def test_cookie_class_wrapping_main_article_is_not_dropped():
    body = (
        f'<div class="cookie-notice"><article><h1>쿠키 정책 변경 안내</h1>{PROSE}</article></div>'
    )
    page = _extract(body, url="https://site.example/policy")
    assert "공개 문서의 1번째 문단" in page["markdown"]
    assert "공개 문서의 8번째 문단" in page["markdown"]


def test_unknown_icon_beside_amount_still_withholds_text():
    icon = '<svg viewBox="0 0 1 1"><path d="M0 0"/></svg>'
    page = _extract(f"<main><h1>요금 안내</h1>{PROSE}<ul><li>할인율 {icon}12.5%</li><li>일반 항목</li></ul></main>")
    assert "12.5" not in page["markdown"]
    assert "일반 항목" in page["markdown"]
    assert page["full_text"] is False


def test_div_container_headings_are_repaired_to_atx():
    body = (
        '<div id="content"><p>도입 문단입니다. 이 문단은 충분히 긴 본문 맥락을 제공합니다.</p>'
        "<h2>세부 측정 절차</h2>"
        "<p>두 번째 문단입니다. 첫 번째 절차와 이어지는 설명을 상세하게 기록합니다.</p></div>"
    )
    root = html.document_fromstring(body)
    content = root.xpath("//div[@id='content']")[0]
    md = (
        "도입 문단입니다. 이 문단은 충분히 긴 본문 맥락을 제공합니다.\n\n"
        "세부 측정 절차\n\n"
        "두 번째 문단입니다. 첫 번째 절차와 이어지는 설명을 상세하게 기록합니다."
    )
    edits = extraction._dom_heading_edits(root, content, md)
    for start, end, rep in reversed(edits):
        md = md[:start] + rep + md[end:]
    assert "\n\n## 세부 측정 절차\n\n" in md


def test_simple_markdown_table_rejects_malformed_spans_and_multiblock_cells():
    for bad in (
        '<table><tr><th colspan="abc">A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>',
        '<table><tr><th rowspan="0">A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>',
        "<table><tr><th>A</th><th>B</th></tr><tr><td><ul><li>x</li><li>y</li></ul></td><td>2</td></tr></table>",
        '<table><caption>제목</caption><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>',
        '<table><tr><th scope="col">A</th><th scope="col">B</th></tr><tr><td>1</td><td>2</td></tr></table>',
        "<table><tr><th>A</th><td>1</td></tr><tr><th>B</th><td>2</td></tr></table>",
    ):
        node = html.fragment_fromstring(bad)
        assert html_render._simple_markdown_table(node) is False
    # Verify Markdown-rendered simple table stays structurally faithful.
    rendered = MarkdownIt("commonmark", {"html": True}).enable("table").render(
        "| A | B |\n| --- | --- |\n| 1 | 2 |"
    )
    assert "<table" in rendered


def test_non_generic_adapter_output_keeps_appendix_and_table_rules_intact():
    raw = _doc(
        '<main id="course-content-section"><h2>Unit</h2>'
        '<table><tr><th colspan="2">Merged</th></tr><tr><td>1</td><td>2</td></tr></table>'
        "<pre><code>   </code></pre></main>",
    )
    page = extract_html_page(raw, "https://ocw.mit.edu/courses/sample/pages/unit/")
    assert page["quality"]["adapter"] == "mit-ocw-section"
    assert 'colspan="2"' in page["markdown"]
    assert "본문 추출에서 위치가 유지되지 않은" not in page["markdown"]
