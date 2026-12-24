"""Flattening a rendered page: shadow roots, frames, overlays, hidden content and bounds."""

import time

import pytest
from lxml import html as lxml_html

from local_crawler import html_styles
from local_crawler import render_flatten
from local_crawler.render_contract import CapturedFrame, FlattenedHtml
from local_crawler.render_flatten import flatten_rendered_html
from local_crawler.service import _html_page

PAGE = "https://example.org/page"
PROSE = ("이 문단은 실제 본문입니다. The article body explains the measured result in detail, "
         "with enough ordinary sentences to be recognised as prose. " * 4)


def doc(body, *, head="", lang="ko"):
    return f'<html lang="{lang}"><head><title>t</title>{head}</head><body>{body}</body></html>'


def shadow(content, light="", tag="x-card"):
    return f'<{tag}><template shadowrootmode="open">{content}</template>{light}</{tag}>'


def text_of(result: FlattenedHtml) -> str:
    root = lxml_html.document_fromstring(result.html.encode(), parser=lxml_html.HTMLParser(encoding="utf-8"))
    for node in root.xpath("//script|//style|//template"):
        node.drop_tree()
    return " ".join(" ".join(root.itertext()).split())


def markdown(result: FlattenedHtml) -> str:
    return _html_page(result.html.encode(), PAGE)["markdown"]


# ---- shadow DOM ---------------------------------------------------------------------------------
def test_shadow_content_replaces_template_in_place():
    result = flatten_rendered_html(doc("<p>before</p>" + shadow("<p>inside</p>") + "<p>after</p>"))
    assert text_of(result).endswith("before inside after")
    assert result.shadow_roots == 1 and "shadowrootmode" not in result.html


def test_default_and_named_slots_receive_light_children():
    result = flatten_rendered_html(doc(shadow(
        '<h2><slot name="title"></slot></h2><div><slot></slot></div>',
        'loose <b>bold</b><span slot="title">제목</span> tail')))
    assert text_of(result).endswith("제목 loose bold tail")
    assert "<h2><span slot=\"title\">제목</span></h2>" in result.html


@pytest.mark.parametrize("light,expected", [
    ("", "fallback"), ("given", "given"), ("<i>x</i>", "x"), ("   \n ", "fallback"),
])
def test_slot_fallback_only_when_nothing_is_slotted(light, expected):
    result = flatten_rendered_html(doc(shadow("<p><slot>fallback</slot></p>", light)))
    assert text_of(result).split()[-1] == expected
    assert ("fallback" in result.html) == (expected == "fallback")


def test_second_slot_of_same_name_shows_fallback_not_a_copy():
    result = flatten_rendered_html(doc(shadow('<slot name="a">f1</slot><slot name="a">f2</slot>',
                                              '<b slot="a">once</b>')))
    assert text_of(result).count("once") == 1 and "f2" in text_of(result) and "f1" not in text_of(result)


def test_unslotted_light_content_is_not_shown_and_is_counted():
    result = flatten_rendered_html(doc(shadow("<p>shadow only</p>", "<p>never rendered</p>")))
    assert "never rendered" not in result.html
    assert result.removed["unslotted"] == 1


def test_nested_shadow_roots():
    inner = shadow("<em><slot></slot></em>", "deep", tag="x-in")
    result = flatten_rendered_html(doc(shadow(f"<div>{inner}</div>")))
    assert text_of(result).endswith("deep") and result.shadow_roots == 2


def test_slot_forwarding_through_two_shadow_trees():
    inner = shadow('<h3><slot name="y">inner-fallback</slot></h3>', '<slot name="x" slot="y"></slot>', tag="x-in")
    result = flatten_rendered_html(doc(shadow(inner, '<span slot="x">전달됨</span>')))
    assert "<h3><span slot=\"y\">전달됨</span></h3>" in result.html
    assert "inner-fallback" not in result.html


def test_forwarded_plain_text_reaches_named_inner_slot():
    inner = shadow('<b><slot name="y">no</slot></b>', '<slot slot="y">plain</slot>', tag="x-in")
    result = flatten_rendered_html(doc(shadow(inner)))
    assert text_of(result).endswith("plain") and "no" not in text_of(result).split()


def test_slot_inside_fallback_of_another_slot():
    result = flatten_rendered_html(doc(shadow('<slot name="a">A<slot name="b">B</slot></slot>',
                                              '<i slot="b">bee</i>')))
    assert text_of(result).endswith("A bee")


def test_template_without_shadowrootmode_stays_inert():
    result = flatten_rendered_html(doc("<div><template><p>inert</p></template><p>real</p></div>"))
    assert "<template><p>inert</p></template>" in result.html and result.shadow_roots == 0
    assert "inert" not in markdown(result)


def test_closed_shadow_template_is_not_composed():
    result = flatten_rendered_html(doc('<x-a><template shadowrootmode="closed"><p>c</p></template></x-a>'))
    assert result.shadow_roots == 0 and "<template" in result.html


def test_template_tail_text_is_light_content():
    result = flatten_rendered_html(doc(shadow("<b><slot></slot></b>", "after-template")))
    assert "<b>after-template</b>" in result.html


def test_shadow_stylesheet_hides_in_its_own_scope_only():
    page = doc('<p class="x">outer visible</p>' + shadow(
        '<style>.x{display:none}</style><p class="x">shadow hidden</p><p>shown</p>'))
    result = flatten_rendered_html(page)
    assert "shadow hidden" not in result.html and "shown" in result.html and "<style" not in result.html
    assert "outer visible" in markdown(result)


def test_main_stylesheet_does_not_leak_into_shadow_tree():
    page = doc(shadow('<p class="x">shadow text</p>') + '<p class="x">light hidden</p>',
               head="<style>.x{display:none}</style>")
    result = flatten_rendered_html(page)
    assert "shadow text" in result.html and "light hidden" not in result.html


def test_oversized_shadow_stylesheet_drops_that_tree_and_says_so(monkeypatch):
    monkeypatch.setattr(html_styles, "MAX_CSS", 100_000)
    rules = "".join(f".c{i}{{display:none}}" for i in range(8200))
    result = flatten_rendered_html(doc("<p>keep</p>" + shadow(f"<style>{rules}</style><p>unknown</p>")))
    assert "unknown" not in result.html and "keep" in result.html
    assert result.removed["limit_style_unchecked"] == 1


def test_large_shadow_stylesheet_within_the_limit_is_checked_rule_by_rule():
    rules = "".join(f".c{i}{{display:none}}" for i in range(600))
    result = flatten_rendered_html(doc(shadow(f'<style>{rules}</style><p>shown</p><p class="c599">secret</p>')))
    assert "shown" in result.html and "secret" not in result.html
    assert not result.removed.get("limit_style_unchecked")


def test_shadow_scripts_are_removed_but_main_json_ld_stays():
    page = doc(shadow("<script>steal()</script><p>a</p>"),
               head='<script type="application/ld+json">{"name":"</p>x"}</script>')
    result = flatten_rendered_html(page)
    assert "steal" not in result.html and '{"name":"</p>x"}' in result.html


def test_table_and_code_survive_composition_and_reach_markdown():
    page = doc("<article><h1>표 보고서</h1><p>" + PROSE + "</p>" + shadow(
        "<table><thead><tr><th>연도</th><th>값</th></tr></thead><tbody><tr><td>2024</td><td>−3.5%</td></tr>"
        "</tbody></table><pre><code>x = 1 &lt; 2</code></pre><ul><li>첫째</li></ul>"
        '<a href="/ref">참고</a>') + "</article>")
    out = markdown(flatten_rendered_html(page))
    for expected in ("표 보고서", "2024", "−3.5%", "x = 1 < 2", "첫째", "https://example.org/ref"):
        assert expected in out


def test_japanese_and_arabic_text_is_unchanged():
    words = "値は３．５％です مرحبا בדיקה E=mc²"
    assert words in flatten_rendered_html(doc(shadow(f"<p>{words}</p>"))).html


# ---- frames -------------------------------------------------------------------------------------
def frame(body, index=0, url="https://frames.example/dir/a.html", parent=None, head=""):
    return CapturedFrame(index, url, f"<html lang='en'><head>{head}</head><body>{body}</body></html>", parent)


def marker(index=0, extra=""):
    return f'<iframe data-lrc-frame="{index}" {extra}>fallback text</iframe>'


def test_frame_is_inlined_with_source_and_resolved_links():
    result = flatten_rendered_html(
        doc("<p>a</p>" + marker() + "<p>z</p>"),
        [frame('<p>framed <a href="b.html">next</a> <a href="#s">s</a><img src="/i.png"></p>')], url=PAGE)
    assert result.frames_inlined == 1 and "<iframe" not in result.html and "fallback text" not in result.html
    assert 'data-lrc-source="https://frames.example/dir/a.html"' in result.html and 'lang="en"' in result.html
    for resolved in ("https://frames.example/dir/b.html", "https://frames.example/dir/a.html#s",
                     "https://frames.example/i.png"):
        assert resolved in result.html
    assert text_of(result).endswith("a framed next s z")


def test_frame_base_href_wins_and_srcset_is_resolved():
    result = flatten_rendered_html(doc(marker()), [frame(
        '<a href="x">x</a><img srcset="s.png 1x, l.png 2x">', head='<base href="/other/">')])
    assert "https://frames.example/other/x" in result.html
    assert "https://frames.example/other/s.png 1x, https://frames.example/other/l.png 2x" in result.html


def test_special_and_malformed_links_are_left_alone():
    result = flatten_rendered_html(doc(marker()), [frame(
        '<a href="mailto:a@b.c">m</a><a href="javascript:x()">j</a><a href="http://[bad">b</a>')])
    for raw in ('href="mailto:a@b.c"', 'href="javascript:x()"', 'href="http://[bad"'):
        assert raw in result.html


def test_about_blank_frame_uses_parent_url_and_credentials_are_stripped():
    result = flatten_rendered_html(doc(marker(0) + marker(1)), [
        frame('<a href="rel">r</a>', url="about:blank"),
        frame("<p>p</p>", index=1, url="https://user:pw@h.example/x")], url=PAGE)
    assert "https://example.org/rel" in result.html and "pw@" not in result.html


def test_nested_frames_resolve_against_their_own_url():
    result = flatten_rendered_html(doc(marker(0)), [
        frame("<p>outer</p>" + marker(1)),
        frame('<a href="leaf">inner</a>', index=1, url="https://inner.example/p/q", parent=0)])
    assert result.frames_inlined == 2 and "https://inner.example/p/leaf" in result.html
    assert text_of(result).endswith("outer inner")


def test_frame_inside_shadow_root():
    result = flatten_rendered_html(doc(shadow(marker())), [frame("<p>in both</p>")])
    assert "in both" in text_of(result) and result.frames_inlined == 1


def test_shadow_root_inside_frame():
    result = flatten_rendered_html(doc(marker()), [frame(shadow("<p>shadowed</p>"))])
    assert "shadowed" in text_of(result) and result.shadow_roots == 1


def test_frame_styles_and_scripts_do_not_leak():
    result = flatten_rendered_html(doc('<p class="h">outer</p>' + marker()), [frame(
        '<style>.h{display:none}</style><script>evil()</script><p class="h">SECRET</p><p>open</p>',
        head="<style>p{color:red}</style><script>evil2()</script>")])
    for leaked in ("evil", "<style", "SECRET", "color:red"):
        assert leaked not in result.html
    assert "outer" in markdown(result) and "open" in result.html


@pytest.mark.parametrize("attribute", ["hidden", 'style="display:none"', 'aria-hidden="true"'])
def test_hidden_iframe_stays_hidden(attribute):
    result = flatten_rendered_html(doc(f"<article><h1>T</h1><p>{PROSE}</p>{marker(0, attribute)}</article>"),
                                   [frame("<p>INVISIBLEWORD</p>")])
    container = lxml_html.document_fromstring(result.html.encode()).xpath("//*[@data-lrc-source]")[0]
    assert attribute.split("=")[0] in container.attrib


def test_hidden_frame_body_is_not_in_markdown():
    result = flatten_rendered_html(doc(f"<article><h1>T</h1><p>{PROSE}</p>{marker()}</article>"), [
        CapturedFrame(0, "https://f.example/", "<html><body style='display:none'><p>INVISIBLEWORD</p></body></html>")])
    assert "INVISIBLEWORD" not in markdown(result)


def test_missing_index_and_bad_marker_keep_element():
    result = flatten_rendered_html(doc(marker(7) + marker("abc") + marker(-1) + marker("9" * 50)))
    assert result.frames_inlined == 0 and result.removed["frame_missing"] == 4
    assert result.html.count("<iframe") == 4


def test_duplicate_markers_and_duplicate_capture_indexes():
    result = flatten_rendered_html(doc(marker() + marker()),
                                   [frame("<p>ONE</p>"), frame("<p>TWO</p>")])
    assert result.html.count("ONE") == 1 and "TWO" not in result.html
    assert result.removed["frame_duplicate"] == 2


def test_cycles_and_wrong_parent_are_not_followed():
    frames = [frame("<p>A</p>" + marker(1), parent=1), frame("<p>B</p>" + marker(0), index=1, parent=0),
              frame("<p>self</p>" + marker(2), index=2, parent=2)]
    result = flatten_rendered_html(doc(marker(0) + marker(2)), frames)
    assert result.frames_inlined == 0 and result.removed["frame_unplaced"] == 3


def test_self_reference_in_own_document_is_not_recursion():
    result = flatten_rendered_html(doc(marker(0)), [frame("<p>A</p>" + marker(0))])
    assert result.frames_inlined == 1 and result.html.count(">A<") == 1


def test_frame_chain_depth_is_bounded():
    frames = [frame(f"<p>L{i}</p>" + marker(i + 1), index=i, parent=i - 1 if i else None) for i in range(40)]
    result = flatten_rendered_html(doc(marker(0)), frames)
    assert result.removed["limit_frame_depth"] == 1 and result.frames_inlined == render_flatten.MAX_FRAME_DEPTH


def test_frame_count_is_bounded():
    frames = [frame("<p>x</p>", index=i) for i in range(150)]
    result = flatten_rendered_html(doc("".join(marker(i) for i in range(150))), frames)
    assert result.frames_inlined == 100 and result.removed["limit_frames"] == 50


def test_unreadable_and_non_string_frames():
    result = flatten_rendered_html(doc(marker(0) + marker(1)), [
        CapturedFrame(0, "https://f.example/", ""), CapturedFrame(1, "https://f.example/", None), "junk"])
    assert result.removed["frame_unreadable"] == 2 and result.removed["frame_invalid"] == 1


def test_frameset_page():
    page = ('<html><head><title>f</title></head><frameset cols="*,*"><frame data-lrc-frame="0">'
            '<frame data-lrc-frame="1"><noframes><body>no frames here</body></noframes></frameset></html>')
    result = flatten_rendered_html(page, [frame("<h1>왼쪽</h1><p>" + PROSE + "</p>"),
                                          frame("<p>오른쪽 내용</p>", index=1)])
    assert "<frameset" not in result.html and "no frames here" not in result.html
    assert text_of(result).index("왼쪽") < text_of(result).index("오른쪽")
    page_out = _html_page(result.html.encode(), PAGE)  # the first heading becomes the title
    assert page_out["title"] == "왼쪽" and "실제 본문" in page_out["markdown"] and "오른쪽 내용" in page_out["markdown"]


def test_frameset_without_captures_keeps_noframes_text():
    result = flatten_rendered_html("<frameset><frame src=a><noframes><p>대체 안내</p></noframes></frameset>")
    assert "대체 안내" in text_of(result)


def test_frame_main_does_not_replace_surrounding_article():
    result = flatten_rendered_html(
        doc(f"<article><h1>바깥 글</h1><p>{PROSE}</p>{marker()}</article>"),
        [frame("<main><p>작은 위젯</p></main>")])
    assert "<main" not in result.html
    out = markdown(result)
    assert "바깥 글" in out and "실제 본문" in out


def test_frame_inside_paragraph_keeps_order():
    result = flatten_rendered_html(doc(f"<p>first {marker()} last</p>"), [frame("<div>middle</div>")])
    assert text_of(result).endswith("first middle last")
    reparsed = lxml_html.document_fromstring(result.html.encode())
    assert " ".join(" ".join(reparsed.body.itertext()).split()) == "first middle last"


def test_page_cannot_claim_a_source_url():
    result = flatten_rendered_html(doc('<div data-lrc-source="https://bank.example/">x</div>'))
    assert "bank.example" not in result.html


# ---- overlays -----------------------------------------------------------------------------------
def page_with(extra):
    return doc(f"<main><h1>제목</h1><p>{PROSE}</p></main>{extra}<p>{PROSE}</p>")


OVERLAYS = [
    ("cookie_banner", '<div role="dialog">우리는 쿠키를 사용합니다. <button>모두 허용</button></div>'),
    ("cookie_banner", '<div style="position: fixed; bottom:0">We use cookies. <a>Accept all</a></div>'),
    ("cookie_banner", '<div id="onetrust-banner-sdk">This site uses cookies <button>Accept</button></div>'),
    ("cookie_banner", '<div aria-modal="true">当サイトはCookie（クッキー）を使用します <button>同意する</button></div>'),
    ("cookie_banner", '<div class="cookie-consent">Wir verwenden Cookies. <button>Akzeptieren</button></div>'),
    ("cookie_banner", '<dialog open>Nous utilisons des cookies <button>Tout refuser</button></dialog>'),
    ("cookie_banner", '<section class="CookieBanner">Usamos cookies <button>Aceptar</button></section>'),
    ("cookie_banner", '<div id="CybotCookiebotDialog"></div>'),
    ("newsletter_modal", '<div class="newsletter-popup">Join us <input type="email"></div>'),
    ("newsletter_modal", '<div role="dialog">뉴스레터를 구독하세요 <input> <button>구독</button></div>'),
    ("app_install", '<div style="position:fixed">앱에서 보기 <a href="/app">열기</a></div>'),
    ("app_install", '<div class="smartbanner">Our application</div>'),
    ("app_install", '<div role="dialog">Get our app <button>Install</button></div>'),
    ("chat_widget", '<div id="intercom-container">Chat with us</div>'),
    ("chat_widget", '<div class="chat-widget"><button>문의하기</button></div>'),
]


@pytest.mark.parametrize("kind,overlay", OVERLAYS)
def test_overlay_is_removed_and_counted(kind, overlay):
    result = flatten_rendered_html(page_with(overlay))
    assert result.removed == {kind: 1}
    assert result.html.count("실제 본문") == 8
    # Nothing but the title, the heading and the two real paragraphs may remain.
    assert text_of(result) == " ".join(["t", "제목", PROSE.strip(), PROSE.strip()])


KEPT = [
    '<div class="cookie-recipe">Chocolate cookies: accept no substitutes and allow them to cool.</div>',
    '<div>We use cookies. Accept all</div>',
    '<div class="has-cookie-banner">쿠키 동의 안내를 설명합니다</div>',
    '<article><div role="dialog">We use cookies <button>Accept</button></div></article>',
    '<div role="dialog">오류: 저장에 실패했습니다. <button>확인</button></div>',
    '<pre><div class="cookie-banner">Accept cookies</div></pre>',
    '<table><tr><td><div class="cookie-banner">Accept cookies</div></td></tr></table>',
    '<div style="position:fixed">목차: 1장, 2장</div>',
    '<div class="newsletter">Our newsletter archive lists every issue.</div>',
    '<header style="position:sticky">Subscribe</header>',
    '<div id="intercom">Intercom systems in buildings are described here.</div>',
    '<div class="app-bannerless">The app stores data.</div>',
    '<div class="modal-logic">In modal logic we accept the axiom.</div>',
]


@pytest.mark.parametrize("content", KEPT)
def test_similar_real_content_is_kept(content):
    result = flatten_rendered_html(page_with(content))
    assert result.removed == {}
    words = " ".join(lxml_html.fragment_fromstring(content, create_parent=True).itertext()).split()
    assert all(word in text_of(result) for word in words)


def test_dialog_that_is_the_only_content_stays():
    result = flatten_rendered_html(doc('<div role="dialog">We use cookies. <button>Accept</button></div>'))
    assert "We use cookies" in result.html and result.removed == {}


def test_large_share_of_text_stays_even_with_vendor_name():
    policy = "We use cookies and you may accept or reject them. " * 40
    result = flatten_rendered_html(doc(f'<div class="cookie-notice">{policy}</div><p>short footer</p>'))
    assert result.removed == {}


def test_privacy_policy_wrapper_with_heading_stays():
    result = flatten_rendered_html(page_with(
        '<div class="cookie-consent"><h1>Cookie policy</h1><p>You can accept cookies.</p></div>'))
    assert result.removed == {} and "Cookie policy" in result.html


def test_very_long_dialog_stays():
    body = "cookie accept " * 400
    result = flatten_rendered_html(page_with(f'<div role="dialog">{body}</div>') + "<p>" + "y" * 20000 + "</p>")
    assert result.removed == {}


def test_consent_iframe_is_removed_with_its_container():
    result = flatten_rendered_html(page_with('<div id="sp_message_container_1">' + marker() + "</div>"),
                                   [frame("<p>We value your privacy. Cookies. Accept</p>")])
    assert "value your privacy" not in result.html and result.removed["cookie_banner"] == 1
    assert "frame_unplaced" not in result.removed


def test_chat_iframe_identified_by_its_own_id():
    result = flatten_rendered_html(page_with(marker(0, 'id="intercom-frame"')), [frame("<p>Hi there</p>")])
    assert "Hi there" not in result.html and result.removed == {"chat_widget": 1}


def test_overlay_inside_shadow_root_is_removed_and_text_after_survives():
    result = flatten_rendered_html(page_with(shadow(
        '<div role="dialog">쿠키 사용에 동의해 주세요</div>') + "꼬리 글"))
    assert result.removed["cookie_banner"] == 1 and "꼬리 글" in result.html


def test_overlay_removal_end_to_end():
    out = markdown(flatten_rendered_html(page_with(OVERLAYS[0][1])))
    assert "실제 본문" in out and "모두 허용" not in out


# ---- hidden semantics ---------------------------------------------------------------------------
@pytest.mark.parametrize("attribute", ['hidden', 'style="display:none"', 'aria-hidden="true"', 'class="d-none"'])
def test_hidden_markup_is_preserved(attribute):
    result = flatten_rendered_html(doc(shadow(f"<p {attribute}>HIDDENWORD</p><p>shown</p>")))
    assert attribute.split("=")[0] in result.html.split("HIDDENWORD")[0]


def test_hidden_slot_keeps_assigned_nodes_hidden():
    result = flatten_rendered_html(doc(shadow("<slot hidden></slot>", "<b>x</b>")))
    assert '<span hidden=""><b>x</b></span>' in result.html


def test_document_order_and_numbers_are_unchanged():
    body = "<p>1,234.50</p>" + shadow("<p>−0.0001</p>") + "<p>x² + y² = 10⁻³</p>"
    assert text_of(flatten_rendered_html(doc(body))).endswith("1,234.50 −0.0001 x² + y² = 10⁻³")


def test_escaping_round_trips():
    result = flatten_rendered_html(doc('<p title="a&quot;<b>">&lt;script&gt;alert(1)&lt;/script&gt; &amp;</p>'))
    assert "<script>alert" not in result.html and "&lt;script&gt;" in result.html and "&quot;" in result.html


# ---- malformed input and bounds -----------------------------------------------------------------
@pytest.mark.parametrize("source", ["", "   ", "<!-- c -->", "\x00\x01", "<", "</div>", "<p", "plain",
                                    "<div><span></div></span>", "<table><div></table>", "\ud800<p>a</p>",
                                    '<?xml version="1.0" encoding="euc-kr"?><p>한글</p>'])
def test_malformed_input_never_raises(source):
    result = flatten_rendered_html(source)
    assert isinstance(result, FlattenedHtml) and "limit_error" not in result.removed
    result.html.encode("utf-8")


def test_non_string_input():
    assert flatten_rendered_html(None).removed == {"parse_error": 1}


def test_control_characters_keep_the_rest():
    assert "ab" in flatten_rendered_html("<p>a\x0bb</p>").html


def test_unexpected_failure_returns_original_and_says_so(monkeypatch):
    def boom(*args):
        raise RuntimeError("boom")
    monkeypatch.setattr(render_flatten, "_remove_overlays", boom)
    result = flatten_rendered_html("<p>원문</p>")
    assert result.html == "<p>원문</p>" and result.removed == {"limit_error": 1}


@pytest.mark.parametrize("source", ["<div>" * 50_000 + "끝", "<span>" * 30_000 + "</zz>" * 30_000 + "끝",
                                    "<div>" * 300 + "끝" + "</div>" * 300 + "<p>뒤</p>"],
                         ids=["open-divs", "stray-end-tags", "closed-divs"])
def test_deep_nesting_keeps_text_within_extractor_depth(source):
    started = time.perf_counter()
    result = flatten_rendered_html(source)
    assert time.perf_counter() - started < 10
    assert "끝" in result.html and result.removed["limit_depth"] == 1
    if "뒤" in source:
        assert "뒤" in result.html
    reparsed = lxml_html.document_fromstring(result.html.encode(), parser=lxml_html.HTMLParser(encoding="utf-8"))
    assert "끝" in "".join(reparsed.itertext())


def test_depth_limit_does_not_reveal_hidden_text():
    for source in ("<div>" * 220 + '<p hidden>SECRET</p>', "<div>" * 400 + '<div hidden><p>SECRET</p></div>ok'):
        assert "SECRET" not in flatten_rendered_html(source).html


def test_node_limit_keeps_all_visible_text(monkeypatch):
    monkeypatch.setattr(render_flatten, "MAX_NODES", 10)
    result = flatten_rendered_html(doc("".join(f"<p>n{i}</p>" for i in range(50)) + "<p hidden>SECRET</p>"))
    assert all(f"n{i}" in result.html for i in range(50)) and "SECRET" not in result.html
    assert result.removed["limit_nodes"] == 1


@pytest.mark.parametrize("fill", ["a", "한", "&amp;"])
def test_output_cap_is_respected_and_reported(monkeypatch, fill):
    monkeypatch.setattr(render_flatten, "MAX_OUTPUT_BYTES", 20_000)
    result = flatten_rendered_html(doc("<div>" + f"<p>{fill * 100}</p>" * 1000 + "</div>"))
    assert len(result.html.encode()) <= 20_000 and result.removed["limit_output"] == 1
    assert result.html.endswith("</div></body></html>") or result.html.endswith("</p></div></body></html>")


def test_output_cap_drops_scripts_before_text(monkeypatch):
    monkeypatch.setattr(render_flatten, "MAX_OUTPUT_BYTES", 20_000)
    result = flatten_rendered_html(doc("<script>" + "j" * 30_000 + "</script><p>끝 문장</p>"))
    assert "끝 문장" in result.html and result.removed == {"limit_output_trimmed": 1}


def test_input_cap_is_reported(monkeypatch):
    monkeypatch.setattr(render_flatten, "MAX_INPUT_CHARS", 100)
    result = flatten_rendered_html("<p>start</p>" + "<p>more</p>" * 100)
    assert "start" in result.html and result.removed["limit_input"] == 1


def test_input_budget_is_shared_with_frames(monkeypatch):
    monkeypatch.setattr(render_flatten, "MAX_INPUT_CHARS", 200)
    result = flatten_rendered_html(doc(marker()), [frame("<p>" + "z" * 500 + "</p>")])
    assert result.removed["limit_input"] == 1


def test_text_node_over_ten_megabytes_is_not_silently_cut():
    result = flatten_rendered_html("<p>" + "a" * 10_600_000 + "</p><p>AFTER</p>")
    assert result.removed["limit_output"] == 1 and len(result.html.encode()) <= 10 * 1024 * 1024


@pytest.mark.parametrize("source", [
    "<p>a</p>" * 60_000,
    '<x><template shadowrootmode="open">' + "<slot name=a></slot>" * 20_000 + "<slot></slot></template>"
    + "t<b slot=b></b>" * 20_000 + "</x>",
    '<div role="dialog">cookie accept</div>' * 20_000,
    "<iframe data-lrc-frame=0></iframe>" * 20_000,
], ids=["paragraphs", "slots", "dialogs", "markers"])
def test_wide_pathological_input_is_fast(source):
    started = time.perf_counter()
    result = flatten_rendered_html(source)
    assert time.perf_counter() - started < 12 and "limit_error" not in result.removed


def test_attribute_names_that_html_cannot_repeat_are_skipped():
    result = flatten_rendered_html('<div @click="x" :a="1" [b]="2" a"b="3">ok</div>')
    assert "ok" in result.html and "limit_error" not in result.removed
