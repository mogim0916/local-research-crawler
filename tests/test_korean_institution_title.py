"""A repeated breadcrumb and a visible page heading can disambiguate Home."""

import pytest

from local_crawler.extraction import extract_html_page


TRAIL = "예시해양자료관>방문 정보>체험 안내"
HEADING = '<h2 class="page-title">체험 안내</h2>'


def page(*, title=TRAIL, site=TRAIL, og_title="Home", extra="", heading=HEADING):
    raw = f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
        <title>{title}</title><meta property="og:type" content="website">
        <meta property="og:site_name" content="{site}">
        <meta property="og:title" content="{og_title}">{extra}</head>
        <body><div class="page-header">{heading}</div>
        <main><p>이곳에서 바닷가 생물 관찰 체험을 신청할 수 있습니다.</p>
        <p>관찰실은 주말에는 열지 않습니다. 예약 내역을 입구에서 확인합니다.</p>
        </main></body></html>"""
    return extract_html_page(raw.encode(), "https://ocean.example.test/visit/seashore")


@pytest.mark.parametrize("title", [TRAIL, TRAIL + ">상세"])
def test_page_label_preserves_document_title_and_metadata(title):
    result = page(title=title)
    assert result["title"] == title
    assert result["structured_metadata"]["open_graph"]["og:title"] == ["Home"]
    assert result["markdown"] == page(title=title, og_title="관찰실")["markdown"]


def test_prefer_explicit_publication_title_and_specific_og_title():
    assert page(extra='<meta name="citation_title" content="Home">')["title"] == "Home"
    assert page(extra='<meta name="citation_title" content="해변 기록">')["title"] == "해변 기록"
    assert page(og_title="해양 센터")["title"] == "해양 센터"


def test_only_the_headings_own_text_is_used_even_with_an_empty_subtitle():
    result = page(heading='<h2>체험 안내&nbsp;<span style="display:none"></span></h2>')
    assert result["title"] == TRAIL


@pytest.mark.parametrize("changes", [
    {"site": "다른자료관>방문 정보>체험 안내"},
    {"title": TRAIL + ">보도 자료"},
    {"extra": "<title>다른 문서</title>"},
    {"extra": '<meta property="og:site_name" content="다른자료관">'},
    {"heading": "<h2>안내</h2>"},
    {"heading": HEADING * 2},
    {"heading": '<h2>체험 <span aria-hidden="true">안내</span></h2>'},
    {"heading": '<h2>체험 안내<span hidden>옛 공지</span></h2>'},
    {"heading": '<h2>체험 안내<span></span> 옛 공지</h2>'},
    {"heading": '<h2><a href="/visit">체험 안내</a></h2>'},
    *({"heading": f"<{tag}>{HEADING}</{tag.split()[0]}>"} for tag in (
        "aside", "nav", "footer", "form", "details", 'div style="display:none"',
        'div aria-hidden="true"', 'div role="dialog"', 'div class="login-required"',
        'div role="button"', 'div class="recommendations"',
    )),
])
def test_ambiguous_or_restricted_headings_do_not_support_a_title(changes):
    assert page(**changes)["title"] == "Home"
