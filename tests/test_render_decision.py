"""Synthetic pages: which ones need a browser, and which near-identical ones do not."""
import json
import time

import pytest

from local_crawler.render_contract import RenderDecision
from local_crawler.render_decision import MAX_HTML_BYTES, decide_render

SCRIPTS = '<script src="/a.js"></script><script src="/b.js"></script><script src="/c.js"></script>'
KO = "서울시는 올해 대중교통 요금 체계를 개편하고 청소년 할인 대상을 넓히겠다고 밝혔다. " * 20
EN = "The city council approved a new transit plan after a long public hearing on Tuesday evening. " * 9
JA = "市議会は火曜日の長い公聴会の後で新しい交通計画を承認し、来年度から実施すると発表しました。" * 14
ZH = "市议会在周二的长时间公开听证会之后批准了新的交通规划，并宣布明年开始实施。" * 22
MENU = "<nav><ul>" + "".join(f"<li><a href='/s{i}'>Section number {i} of this site</a></li>" for i in range(40)) \
    + "</ul></nav>"
FOOTER = "<footer><p>" + "Company address, terms of service, privacy policy and contacts. " * 10 + "</p></footer>"
BODY = f"<article><h1>Transit plan</h1><p>{EN}</p><p>{EN.replace('Tuesday', 'Monday')}</p></article>"


def doc(body, head="", attrs="", scripts=SCRIPTS):
    return f"<!doctype html><html {attrs}><head><meta charset='utf-8'>{head}</head><body>{body}{scripts}</body></html>"


def script_json(value, ident="__NEXT_DATA__"):
    return f'<script id="{ident}" type="application/json">{json.dumps(value, ensure_ascii=False)}</script>'


def decide(page, markdown="", **kwargs):
    return decide_render(page.encode("utf-8"), markdown, **kwargs)


def ld(value):
    return f'<script type="application/ld+json">{json.dumps(value, ensure_ascii=False)}</script>'


def flight(text):
    row = json.dumps(["$", "p", None, {"children": text}], ensure_ascii=False)
    return f"<script>self.__next_f.push([1,{json.dumps('3:' + row, ensure_ascii=False)}])</script>"


RENDER = {
    # empty roots
    "react": (doc('<div id="root"></div>'), "empty_app_root"),
    "vue": (doc('<div id="app"></div>'), "empty_app_root"),
    "angular": (doc("<app-root></app-root>"), "empty_app_root"),
    "angular_version": (doc('<div ng-version="17.0.0"></div>'), "empty_app_root"),
    "next": (doc('<div id="__next"></div>'), "empty_app_root"),
    "nuxt": (doc('<div id="__nuxt"></div>'), "empty_app_root"),
    "svelte": (doc('<div id="svelte"></div>'), "empty_app_root"),
    "gatsby": (doc('<div id="___gatsby"></div>'), "empty_app_root"),
    "astro_island": (doc('<astro-island client="only"></astro-island>'), "empty_app_root"),
    "remix": (doc('<div id="root"></div><script>window.__remixContext={}</script>'), "empty_app_root"),
    "root_with_long_menus": (doc(MENU + '<div id="root"></div>' + FOOTER), "empty_app_root"),
    "div_menus_and_root": (doc('<div class="gnb-menu">' + "<a>메뉴 항목 하나</a>" * 90 + '</div><div id="app"></div>'),
                           "empty_app_root"),
    "unknown_framework_main": (doc(MENU + "<main></main>" + FOOTER), "empty_main_container"),
    "unknown_content_div": (doc(MENU + '<div id="content"> </div>' + FOOTER), "empty_main_container"),
    "scripts_only": (doc("", scripts="<script>boot()</script>"), "empty_body_with_scripts"),
    "bare_divs": (doc("<div><div></div></div>"), "script_heavy_empty_body"),
    # JavaScript notices
    "notice_ko": (doc("<div>이 사이트를 이용하려면 자바스크립트를 켜 주세요.</div>"), "javascript_required_notice"),
    "notice_en": (doc("<div>Please enable JavaScript to view this page.</div>"), "javascript_required_notice"),
    "notice_ja": (doc("<div>このサイトを表示するにはJavaScriptを有効にしてください。</div>"), "javascript_required_notice"),
    "notice_zh": (doc("<div>请启用JavaScript后继续访问。</div>"), "javascript_required_notice"),
    "notice_zh_tw": (doc("<div>請開啟JavaScript以瀏覽本網站。</div>"), "javascript_required_notice"),
    "notice_fr": (doc("<div>Veuillez activer JavaScript pour continuer.</div>"), "javascript_required_notice"),
    "notice_de": (doc("<div>Bitte JavaScript aktivieren.</div>"), "javascript_required_notice"),
    "notice_es": (doc("<div>Por favor, activa JavaScript.</div>"), "javascript_required_notice"),
    "notice_it": (doc("<div>Abilita JavaScript per continuare.</div>"), "javascript_required_notice"),
    "notice_pt": (doc("<div>Ative o JavaScript para continuar.</div>"), "javascript_required_notice"),
    "notice_ru": (doc("<div>Включите JavaScript в браузере.</div>"), "javascript_required_notice"),
    "notice_noscript_only_de": (doc("<noscript>Bitte aktivieren Sie JavaScript.</noscript><div></div>"),
                                "javascript_required_notice"),
    # placeholders
    "skeletons": (doc(MENU + '<div class="skeleton-line"></div>' * 6), "skeleton_placeholder"),
    "shimmer": (doc('<div class="card shimmer"></div>' * 4), "skeleton_placeholder"),
    "spinner": (doc('<div class="spinner"></div>'), "skeleton_placeholder"),
    "aria_busy": (doc('<section aria-busy="true"></section>'), "skeleton_placeholder"),
    "loading_en": (doc("<div>Loading...</div>"), "loading_text"),
    "loading_ko": (doc("<div>불러오는 중입니다…</div>"), "loading_text"),
    "loading_ko2": (doc("<p>로딩중</p>"), "loading_text"),
    "loading_ja": (doc("<div>読み込み中...</div>"), "loading_text"),
    "loading_zh": (doc("<div>正在加载…</div>"), "loading_text"),
    "loading_fr": (doc("<div>Chargement en cours…</div>"), "loading_text"),
    "loading_es": (doc("<div>Cargando...</div>"), "loading_text"),
    "loading_de": (doc("<div>Wird geladen …</div>"), "loading_text"),
    # data present, text absent
    "next_data": (doc(MENU + "<div></div>" + script_json({"props": {"body": EN}})), "hydration_data_not_shown"),
    "nuxt_state": (doc(MENU + f"<script>window.__NUXT__={json.dumps({'d': KO}, ensure_ascii=False)}</script>"),
                   "hydration_data_not_shown"),
    "apollo_cjk": (doc(MENU + f"<script>window.__APOLLO_STATE__={json.dumps({'d': JA}, ensure_ascii=False)}</script>"),
                   "hydration_data_not_shown"),
    "redux": (doc(f"<div></div><script>window.__PRELOADED_STATE__={json.dumps({'d': EN})}</script>"),
              "hydration_data_not_shown"),
    "app_json_html_value": (doc(MENU + script_json({"html": f"<p>{ZH}</p>"}, "state")), "hydration_data_not_shown"),
    "rsc_flight": (doc(MENU + flight(EN)), "hydration_data_not_shown"),
    "ld_article_body": (doc(MENU + "<div></div>", head=ld({"@type": "NewsArticle", "articleBody": KO})),
                        "article_body_missing"),
    "ld_graph": (doc("<div>tiny</div>", head=ld({"@graph": [{"articleBody": EN}]})), "article_body_missing"),
    "og_description": (doc("<div></div>", head=f"<meta property='og:description' content='{EN[:150]}'>"),
                       "description_missing"),
    # containers
    "empty_tbody": (doc("<h1>Rates</h1><p>Daily rates.</p><table><thead><tr><th>Day</th></tr></thead>"
                        "<tbody id='rows'></tbody></table>"), "empty_data_container"),
    "empty_list": (doc("<h1>공지사항</h1><ul data-bind='items'></ul>"), "empty_data_container"),
    "custom_elements": (doc("<my-shell></my-shell>"), "empty_custom_elements"),
    "template_only": (doc(f"<template id='t'><p>{EN}</p></template><div></div>"), "template_only_content"),
    "naver_iframe": (doc('<iframe id="mainFrame" src="/PostView.naver?blogId=a&logNo=1"></iframe>'), "iframe_body"),
    "cafe_iframe": (doc('<iframe name="cafe_main" src="https://cafe.naver.com/ArticleRead.nhn?x=1"></iframe>'),
                    "iframe_body"),
    "full_width_iframe": (doc('<iframe width="100%" src="/inner.html"></iframe>'), "iframe_body"),
    "frameset": ("<html><head></head><frameset><frame src='a.htm'><frame src='b.htm'></frameset></html>", "frameset"),
    "amp_list": (doc('<amp-list src="/d.json"></amp-list>', attrs="amp"), "amp_dynamic_content"),
}


@pytest.mark.parametrize("name", RENDER)
def test_render(name):
    page, code = RENDER[name]
    result = decide(page)
    assert result.render, result
    assert code in result.reasons


DONT = {
    "full_article": doc(BODY),
    "full_article_ko": doc(f"<article><h1>요금 개편</h1><p>{KO}</p></article>"),
    "ssr_next": doc(f'<div id="__next">{MENU}{BODY}{FOOTER}</div>' + script_json({"props": {"body": EN}})),
    "ssr_next_ko": doc(f'<div id="__next"><p>{KO}</p></div>' + script_json({"body": KO})),
    "ssr_rsc": doc(f"<main><p>{EN}</p></main>" + flight(EN)),
    "ssr_nuxt": doc(f'<div id="__nuxt"><p>{JA}</p></div><script>window.__NUXT__={{d:"{JA}"}}</script>'),
    "ssr_react_root": doc(f'<div id="root">{BODY}</div>'),
    "widget_mount_beside_article": doc(BODY + '<div id="app"></div>'),
    "empty_main_beside_article": doc(BODY + '<div id="content"></div>'),
    "astro_ssr": doc(f"<astro-island><p>{EN}</p></astro-island>"),
    "noscript_notice_full_text": doc("<noscript>Please enable JavaScript.</noscript>" + BODY),
    "noscript_notice_short_text": doc("<noscript>Please enable JavaScript.</noscript><p>Office closed Monday.</p>"),
    "visible_mention_long": doc(BODY + "<p>Some features need JavaScript.</p>"),
    "code_docs": doc("<h1>noscript</h1><p>Show a fallback.</p><pre><code>Please enable JavaScript</code></pre>"),
    "inline_code_ko": doc("<h1>안내문 예시</h1><p>다음 문구를 씁니다.</p><code>자바스크립트를 켜 주세요</code>"),
    "404_en": doc("<h1>404 Not Found</h1><p>The page you requested does not exist.</p>"),
    "404_ko": doc("<h1>페이지를 찾을 수 없습니다</h1><p>주소를 다시 확인해 주세요.</p>"),
    "short_notice_ko": doc("<h1>휴관 안내</h1><p>월요일은 휴관합니다.</p>"),
    "short_notice_div": doc("<div>Office closed on Monday for maintenance, back on Tuesday.</div>"),
    "definition_ja": doc("<h1>定義</h1><p>素数とは一と自分以外に約数を持たない自然数です。</p>"),
    "definition_of_loading": doc("<h1>Loading</h1><p>Loading is the act of putting cargo onto a ship.</p>"),
    "short_with_menus": doc(MENU + "<main><h1>Note</h1><p>We moved to a new office.</p></main>" + FOOTER),
    "link_index": doc(MENU + "<main><ul><li><a href=/a>First report of the year</a></li></ul></main>"),
    "spinner_beside_article": doc(BODY + '<div class="spinner"></div>'),
    "hidden_spinner": doc("<h1>Hi</h1><p>A short but whole note.</p><div class='spinner' style='display: none'></div>"),
    "lazy_image_class": doc("<h1>Gallery</h1><p>Our new building.</p><img class='lazyload' src=a.jpg>"),
    "loading_in_sentence": doc("<p>Loading the truck takes about an hour.</p>"),
    "og_tagline_short_page": doc("<h1>Hi</h1><p>" + "Short page. " * 25 + "</p>",
                                 head="<meta property='og:description' content='" + "A tagline for site. " * 4 + "'>"),
    "og_present": doc(f"<p>{EN[:150]}</p>", head=f"<meta property='og:description' content='{EN[:150]}'>"),
    "ld_present": doc(f"<p>{KO}</p>", head=ld({"articleBody": KO})),
    "ld_invalid": doc(BODY, head="<script type='application/ld+json'>{bad json</script>"),
    "i18n_dictionary": doc(BODY + script_json({"a": "Please confirm that you want to remove this item. " * 3}, "i")),
    "hydration_short_strings": doc("<p>Fine.</p>" + script_json({"a": ["ok"] * 500})),
    "hydration_urls": doc("<p>Fine.</p>" + script_json({"a": ["https://example.test/" + "x" * 200] * 20})),
    "table_filled": doc("<p>Rates</p><table><tbody id='r'><tr><td>1</td></tr></tbody></table>"),
    "empty_list_no_script": doc("<p>Nothing yet.</p><ul id='x'></ul>", scripts=""),
    "empty_list_plain": doc("<h1>Empty</h1><p>Nothing yet.</p><ul></ul>"),
    "empty_menu_list": doc("<h1>Empty</h1><p>Nothing yet.</p><nav><ul id='m'></ul></nav>"),
    "icon_element": doc("<h1>Hi</h1><p>A whole short note.</p><ion-icon></ion-icon>"),
    "filled_custom": doc("<my-card><p>A whole short note.</p></my-card>"),
    "template_beside_text": doc(f"<template><p>{EN}</p></template>{BODY}"),
    "ad_iframe": doc('<p>Short note here.</p><iframe width="100%" src="https://ads.doubleclick.net/x"></iframe>'),
    "video_iframe": doc('<p>Short note here.</p><iframe width="100%" src="https://youtube.com/embed/x"></iframe>'),
    "hidden_iframe": doc('<p>Short note here.</p><iframe id="main" width="0" src="/x"></iframe>'),
    "iframe_beside_article": doc(BODY + '<iframe id="content" src="/related"></iframe>'),
    "amp_static": doc(BODY, attrs="amp"),
    "static_no_scripts": doc("<p>Hello.</p>", scripts=""),
    "picture_only": doc("<img src=a.png alt=''>"),
}


@pytest.mark.parametrize("name", DONT)
def test_do_not_render(name):
    markdown = EN if name.startswith(("full", "ssr")) else ""
    result = decide(DONT[name], markdown)
    assert not result.render and not result.strong, result


@pytest.mark.parametrize("page", [
    doc("<h1>Sign in</h1><form><input type=password></form>"),
    doc('<div id="root"></div><form><input type="PASSWORD"></form>', head="<title>로그인</title>"),
    doc("<div>Checking your browser</div>", head="<title>Just a moment...</title>"),
    doc('<div class="g-recaptcha"></div>'),
    doc('<iframe id="main-iframe" src="/_Incapsula_Resource?SWUDNSAI=31&amp;incident_id=1-2">Unsuccessful</iframe>'),
    doc('<form id="challenge-form"></form><script src="/cdn-cgi/challenge-platform/x.js"></script>',
        head="<title>Attention Required!</title>"),
])
def test_login_and_challenge_are_reported_never_rendered(page):
    assert decide(page) == RenderDecision(False, ("login_or_challenge",))


def test_article_with_header_login_form_is_not_a_login_page():
    assert "login_or_challenge" not in decide(doc("<header><input type=password></header>" + BODY)).reasons


@pytest.mark.parametrize("data,content_type", [
    (b'{"a": "<div id=root></div>"}', "application/json"), (b'[1, 2]', ""), (b"just text", "text/plain"),
    (b"no markup at all", ""), (b"<rss></rss>", "application/rss+xml"), (b'  {"x":1}', "text/html"),
])
def test_non_html(data, content_type):
    assert decide_render(data, "", content_type=content_type) == RenderDecision(False, ("not_html",))


def test_strong_only_when_static_text_is_not_the_content():
    assert decide(doc('<div id="root"></div>')).strong
    partial = decide(doc("<h1>News</h1><p>" + "A real sentence of text. " * 12 + "</p><div id=root></div>"))
    assert partial.render and not partial.strong


def test_navigation_heavy_shell_is_reported():
    assert "body_mostly_navigation" in decide(doc(MENU + '<div id="root"></div>')).reasons


def test_markdown_already_holding_the_data_blocks_hydration_signal():
    page = doc("<div></div>" + script_json({"body": EN}))
    assert "hydration_data_not_shown" in decide(page).reasons
    assert "hydration_data_not_shown" not in decide(page, EN).reasons


@pytest.mark.parametrize("encoding", ["cp949", "utf-16"])
def test_korean_encodings(encoding):
    page = "<html><head><meta charset='euc-kr'></head><body><div>자바스크립트를 켜 주세요</div></body></html>"
    result = decide_render(page.encode(encoding), "", content_type="text/html")
    assert "javascript_required_notice" in result.reasons


@pytest.mark.parametrize("data", [
    b"", b"   ", b"<", b"<<<<>>>>", b"<div" * 1000, b"\x00\x01\x02<html>", b"%PDF-1.7 <html>", b"\x1f\x8b\x08junk",
    b"<html><body>\xff\xfe\xfa</body></html>", b"<?xml version='1.0' encoding='bogus'?><html></html>",
    b"<html><body><script>window.__NUXT__=\"\\ud800" + b"a " * 100 + b"\"</script></body></html>",
])
def test_bad_input_never_raises(data):
    assert isinstance(decide_render(data, ""), RenderDecision)


@pytest.mark.parametrize("markdown,url", [(None, ""), ("\udcff", "http://[bad"), ("x" * 3_000_000, "")], ids=["none", "surrogate", "huge"])
def test_odd_arguments_never_raise(markdown, url):
    assert isinstance(decide_render(doc("<p>x</p>").encode(), markdown, url=url), RenderDecision)


def test_wrong_type_fails_soft():
    assert decide_render(None, "") == RenderDecision(False, ("analysis_failed",))


@pytest.mark.parametrize("data", [
    b"<div>" * 2_000_000,
    b"<p>a</p>" * 1_300_000,
    b"<div id=app>" * 300 + b"word " * 2_000_000,
    b"<script type='application/json'>" + b'\\"' * 3_000_000 + b"</script>",
    b"<script type='application/json'>" + b'"' * 5_000_000 + b"</script>",
    b"<noscript>need" + b" " * 9_000_000 + b"</noscript>",
    b"<p class='" + b"a-" * 3_000_000 + b"'>x</p>",
    b"<html><body>" + "가".encode() * 4_000_000,
    b"<script " * 30_000,
    b"<title " * 30_000 + b"<p " * 30_000,
], ids=["deep", "wide", "nested_roots", "escapes", "quotes", "spaces", "class", "hangul", "open_scripts",
        "open_titles"])
def test_pathological_input_is_bounded(data):
    started = time.monotonic()
    assert isinstance(decide_render(data[:MAX_HTML_BYTES + 100], ""), RenderDecision)
    assert time.monotonic() - started < 30
