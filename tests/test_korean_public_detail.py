"""Static detail pages whose only article is a viewer dialog."""

from hashlib import sha256

import pytest

from local_crawler.config import Settings
from local_crawler.decision_rerank import HARD_REJECT_REASONS
from local_crawler.extraction import extract_html_page
from local_crawler.html_dom import ExtractionError
from local_crawler.network import FetchResult
from local_crawler.query_intent import build_query_plan, can_excerpt_unverified, evaluate_document_alignment
from local_crawler.service import CrawlerService


URL = "https://records.example.test/items/6"
TITLE = "가상 해담전시관 공개 자료"
HEADING = "이아름 | 구름결 | 2007"
PROSE = (
    "가상 해담전시관은 이아름의 설치 작품 〈구름결〉을 2007년에 처음 전시했다. "
    "창가에서 들어오는 빛이 벽에 비칠 때마다 그림자의 모양이 달라진다. "
    "작가는 유리 조각 2,047개를 사용했다. 수리용 조각 31개는 이 수에 포함하지 않았다."
)
QUALIFIER = "※ 모형에는 같은 규격의 유리를 쓰지 않았다."
FIELDS = [
    ("제목", "구름결"), ("공개연도", "2007"), ("보관번호", "006-07"), ("외부 기록", "별도 항목 537개"),
]
PAIRS = [f"<dt>{label}</dt><dd>{value}</dd>" for label, value in FIELDS]
GROUP = "<div><ul>" + "".join(f"<li><dl>{pair}</dl></li>" for pair in PAIRS) + "</ul></div>"
DIALOG = ('<article class="layer dialog"><h2>확대 보기</h2><div>도움말을 열까요?</div>'
          '<button type="button">확인</button></article>')
DESCRIPTION = (f'<div class="description"><div tabindex="-1"><p>{PROSE}</p><p>{QUALIFIER}</p>'
               '<br><p>&nbsp;</p></div><button type="button">펼치기</button></div>')
BODY = (
    '<form id="browse" method="post"><input type="hidden" name="state" value="SECRET_STATE">'
    '<nav aria-hidden="true"><label>찾기</label><select><option>이동</option></select></nav>'
    f'<main><div><h3>{HEADING}</h3><button type="button">공유</button></div>'
    f'<section><h4>자료 정보</h4>{DIALOG}<p>열람 안내</p>{GROUP}{DESCRIPTION}'
    '<nav><a href="/next">다음 기록</a></nav></section>'
    '<section class="related"><a href="/other"><p>이아름의 〈구름결 II〉은 600개이다.</p></a>'
    '</section></main></form>'
)


def document(body=BODY, head=""):
    return (f'<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>{TITLE}</title>'
            f'<meta name="description" content="검색 요약 990개">{head}</head><body>{body}</body></html>').encode()


@pytest.mark.parametrize("body", [
    BODY,
    BODY.replace(GROUP, "<dl>" + "".join(PAIRS) + "</dl>").replace('class="layer dialog"', 'role="dialog"'),
    BODY.replace("<main>", '<div role="main">').replace("</main>", "</div>"),
])
def test_only_identity_and_visible_prose_survive_the_viewer(body):
    page = extract_html_page(document(body), URL)
    assert page["markdown"] == f"### 이아름 \\| 구름결 \\| 2007\n\n{PROSE}\n\n{QUALIFIER}"
    assert page["title"] == TITLE
    assert page["engine"] == "markdownify:generic-authored-body"
    assert page["quality"]["post_forms"] == 1
    assert page["quality"]["content_forms_unwrapped"] == 0
    assert page["quality"]["source_reviewed"] is False
    assert "SECRET_STATE" not in str(page)


def test_identity_and_literal_measurements_are_independent_of_language_and_host():
    description = (
        'For the trial “Silver Alps” the team set the first chamber to −1,024.50 °C on the display. '
        'The reported number was a simulated input for the display test.'
    )
    # Keep the source's unusual value and explicit qualification together.
    body = (BODY.replace(DESCRIPTION, f'<p>{description}</p>')
            .replace(HEADING, 'Archive · Silver Alps · 2007')
            .replace('<dd>구름결</dd>', '<dd>Silver Alps</dd>'))
    page = extract_html_page(document(body), "https://other.example.org/records")
    assert page["markdown"] == f"### Archive · Silver Alps · 2007\n\n{description}"


@pytest.mark.parametrize("attr", [
    "hidden", "inert", 'style="visibility:hidden"', 'style="filter:blur(3px)"',
    'aria-hidden="true"', 'aria-expanded="false"', 'class="paywall"', 'class="sr-only"',
    'class="related"', 'role="navigation"', 'data-private', 'data-state="closed"',
    'data-spoiler', 'data-paywall', 'class="preview"', 'role="button"', 'onclick="show()"',
])
def test_excluded_ancestor_never_supplies_the_body(attr):
    body = BODY.replace('<div tabindex="-1">', f'<div {attr}>')
    assert "2,047" not in extract_html_page(document(body), URL)["markdown"]


@pytest.mark.parametrize("control", [
    '<input>', '<input type="search">', '<input type="password">', '<input type="email">',
    '<input type="submit">', '<button>Submit</button>', '<button type="submit">Send</button>',
    '<textarea>PRIVATE</textarea>', '<select name="mode"></select>', '<label>Login</label>',
    '<div contenteditable="true">EDIT</div>', '<div role="textbox">EDIT</div>',
])
def test_controls_even_outside_main_disqualify_a_record(control):
    body = BODY.replace("<main>", control + "<main>")
    assert "2,047" not in extract_html_page(document(body), URL)["markdown"]


@pytest.mark.parametrize("before,after", [
    ('id="browse"', 'id="searchForm"'), ('id="browse"', 'name="login"'),
    ('id="browse"', 'action="/send"'), ('id="browse"', 'onsubmit="send()"'),
    ('id="browse"', 'contenteditable="true"'),
    ("</form>", '</form><input form="browse" name="password">'),
    (DIALOG, '<article><h2>독립 기사</h2><p>다른 기록의 본문입니다.</p></article>'),
    (DIALOG, DIALOG * 2), (GROUP, GROUP * 2), (HEADING, "다른 이름 | 다른 제목 | 2007"),
    (HEADING, HEADING + " II"), ("〈구름결〉", "〈구름결 II〉"),
    ("〈구름결〉", "〈구름결정〉"), ("<dd>구름결", "<dd hidden>구름결"),
    ("<h3>", "<h3 hidden>"), ("<h3>", "<h3 aria-hidden='true'>"),
    ("<section>", '<section data-requires-auth>'),
    ("<main>", '<main style="visibility:hidden">'),
    ("<main>", '<main data-private>'), ("<main>", '<main role="search">'),
    ("<p>" + PROSE, '<p><span data-private>조건</span>' + PROSE),
    ("<p>" + PROSE, '<p><input type="hidden" value="x">' + PROSE),
    ("<p>" + PROSE, "<p>" + PROSE + "</p><p>" + PROSE),
    ("<p>" + PROSE, '<p><a href="/other">' + PROSE + "</a>"),
    ("<p>" + PROSE, '<p><q>' + PROSE + "</q>"),
    (GROUP, "<blockquote>" + GROUP + "</blockquote>"),
    (GROUP, "<div>" + GROUP * 2 + "</div>"),
    (DESCRIPTION, DESCRIPTION + "<p>수량에 대한 별도 정정</p>"),
    (DESCRIPTION, DESCRIPTION + "수량에 대한 별도 정정"),
    (DESCRIPTION, f"<p>{PROSE}</p><p>{QUALIFIER}</p>"),
    ("<br><p>&nbsp;", "</div><div><p>기타 자료"),
    ("31개", '<span aria-hidden="true">31개</span>'),
    ("31개", '<span data-tex="42">31개</span>'),
    ("31개", '<span style="display:none">31개</span>'),
    (DESCRIPTION, "<blockquote>" + DESCRIPTION + "</blockquote>"),
    (DESCRIPTION, "<aside>" + DESCRIPTION + "</aside>"),
    (DESCRIPTION, "<table><tr><td>" + DESCRIPTION + "</td></tr></table>"),
    (DESCRIPTION, '<details><summary>설명</summary>' + DESCRIPTION + "</details>"),
    (DESCRIPTION, '<script type="application/json">' + PROSE + "</script>"),
    (DESCRIPTION, '<div class="recommendations">' + DESCRIPTION + "</div>"),
])
def test_ambiguous_record_or_active_form_is_not_promoted(before, after):
    assert before in BODY
    page = extract_html_page(document(BODY.replace(before, after)), URL)
    assert "2,047" not in page["markdown"]


def test_quoted_artist_does_not_identify_the_work():
    body = (BODY.replace(PAIRS[2], "<dt>작가명</dt><dd>이아름</dd>")
            .replace("이아름의 설치 작품 〈구름결〉", "‘이아름’의 설치 작품 〈구름결 II〉"))
    assert "2,047" not in extract_html_page(document(body), URL)["markdown"]


def test_another_works_subheading_precludes_a_comparative_mention():
    body = (BODY.replace("<h4>자료 정보", "<h4>〈구름결 II〉")
            .replace("이아름의 설치 작품 〈구름결〉을", "〈구름결〉에 이은 후속작 〈구름결 II〉를"))
    assert "2,047" not in extract_html_page(document(body), URL)["markdown"]


def test_embedded_css_cannot_hide_a_condition_or_its_whole_paragraph():
    for body in (BODY, BODY.replace("31개", '<span class="condition">31개</span>')):
        head = "<style>.description {visibility:hidden}</style>" if body == BODY else (
            "<style>.condition {display:none}</style>"
        )
        assert "2,047" not in extract_html_page(document(body, head), URL)["markdown"]


def test_challenge_check_precedes_detail_selection():
    raw = document(BODY.replace('id="browse"', 'id="challenge-form"'))
    with pytest.raises(ExtractionError, match="challenge"):
        extract_html_page(raw.replace(TITLE.encode(), b"Just a moment..."), URL)


WORK_QUERY = "해담미술관의 이아름 작품 구름결에는 유리 조각이 몇 개 쓰였나요?"


@pytest.mark.parametrize("other", ["별빛들", "구름결 2", "구름결 연작"])
@pytest.mark.parametrize("requested", [
    "구름결에는", "〈구름결〉에는", "《구름결》에는", "「구름결」에는", "『구름결』에는",
    "‘구름결’에는", "“구름결”에는", "'구름결'에는", '"구름결"에는',
])
def test_a_record_for_another_work_does_not_support_the_requested_one(other, requested):
    raw = document().decode().replace("해담전시관", "해담미술관").replace("구름결", other)
    # An incidental mention of the requested item cannot change the record title.
    page = extract_html_page(raw.replace("작가는", "〈구름결〉도 만든 작가는").encode(), URL)
    assert page["source_unit"]["record_title"] == other
    alignment = evaluate_document_alignment(page, build_query_plan(WORK_QUERY.replace("구름결에는", requested)))
    assert not alignment["eligible"] and not can_excerpt_unverified(alignment)
    assert alignment["reason"] == "record_title_mismatch" and alignment["reason"] in HARD_REJECT_REASONS


@pytest.mark.parametrize("query", [
    WORK_QUERY, WORK_QUERY.replace("구름결에는", "〈구름결〉에는"),
    WORK_QUERY.replace("구름결에는", "소개에서"), WORK_QUERY.replace("구름결", "제작"),
    WORK_QUERY.replace("구름결", "소개"), WORK_QUERY.replace("구름결", "표현"),
    WORK_QUERY.replace("구름결에는", "설명에서는"), WORK_QUERY.replace("구름결", "‘구름결’"),
    "해담미술관의 이아름 작품 별빛들과 구름결 비교",
])
def test_only_an_explicit_title_conflict_can_withhold_a_record(query):
    page = extract_html_page(document().replace("해담전시관".encode(), "해담미술관".encode()), URL)
    alignment = evaluate_document_alignment(page, build_query_plan(query))
    assert alignment["reason"] != "record_title_mismatch"


async def direct_read(tmp_path, raw, query):
    calls = []

    class Offline:
        async def fetch(self, url, **kwargs):
            calls.append(url)
            return FetchResult(url, raw, "text/html; charset=utf-8", 200, {}, len(raw), len(raw))

        async def aclose(self):
            pass

    service = CrawlerService(
        Settings(db_path=tmp_path / "test.db", document_root=tmp_path / "inbox",
                 decisions_api="off", ddgs_search="off", keep_originals="off"),
        fetcher=Offline(), allow_local_files=False,
    )
    try:
        result = await service.research_web(query, urls=[URL], save_to_archive=False)
        assert service.archive.get_stored(URL, 10**12) is None
    finally:
        await service.aclose()
    assert calls == [URL]
    return result


async def test_research_withholds_excerpts_and_passages_from_a_different_work(tmp_path):
    raw = document().decode().replace("해담전시관", "해담미술관").replace("구름결", "구름결 2")
    result = await direct_read(tmp_path, raw.encode(), WORK_QUERY)
    assert not result["sections"] and not result["unverified_excerpts"]
    assert result["pages"][0]["intent_alignment"]["reason"] == "record_title_mismatch"
    assert "record_title_mismatch" in result["intent_diagnostics"]["caller_handoff"]["reasons"]


async def test_direct_read_returns_the_exact_source_slice_without_submitting_or_saving(tmp_path):
    raw = document()
    result = await direct_read(tmp_path, raw, "이아름 구름결 유리 조각")
    page, = result["pages"]
    assert not page["archive_saved"] and not page["raw_original_stored"]
    assert result["status"] == "ok"
    section, = result["sections"]
    md = extract_html_page(raw, URL)["markdown"]
    assert section["evidence_kind"] == "source_passages"
    assert section["text"] == md[slice(*section["char_range"])]
    assert PROSE in section["text"] and PROSE.encode() in raw
    assert QUALIFIER in section["text"]
    assert section["raw_sha256"] == sha256(raw).hexdigest()
    assert section["content_sha256"] == sha256(md.encode()).hexdigest()
    assert not result["intent_diagnostics"]["caller_handoff"]["semantic_truth_verified"]
