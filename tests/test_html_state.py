"""A page is put into the state its visitor gets before anything judges what is visible."""

import pytest
from lxml import html

from local_crawler.extraction import extract_html_page
from local_crawler.html_state import parse_page

STORY = "<p>" + "The museum opens at ten and closes at six on every day of the week. " * 6 + "</p>"
URL = "https://site.example/guide/one"


def _body(markup, frame="<html><body>{}</body></html>"):
    return parse_page(frame.format(markup)).find("body")


def _words(markup):
    return " ".join(_body(markup).text_content().split())


def _markdown(markup, attrs=""):
    page = f"<html><head><title>Guide</title></head><body {attrs}>{markup}</body></html>"
    return extract_html_page(page.encode(), URL)["markdown"]


# ---- Streamed parts ----

def test_a_streamed_part_replaces_its_fallback_and_fills_its_own_gaps():
    body = _body('<div>before <!--$?--><template id="B:0"></template><p>Loading</p>please wait<!--/$--> after</div>'
                 '<div hidden id="S:0">lead <p>Real</p>tail <template id="P:1"></template></div>'
                 '<script>$RC=function(b,s){};$RC("B:0","S:0")</script>'
                 '<div hidden id="S:1"><b>Late</b></div><script>$RS("S:1","P:1")</script>')
    for script in list(body.iter("script")):
        script.drop_tree()
    assert " ".join(body.text_content().split()) == "before lead Realtail Late after"
    assert not body.xpath("//template|//comment()|//*[@hidden]")


def test_boundaries_inside_a_fallback_or_a_part_do_not_end_it_early():
    words = _words('<!--$?--><template id="B:0"></template><i>a<!--$-->b<!--/$--></i><!--$-->c<!--/$-->d<!--/$--><p>End</p>'
                   '<div hidden id="S:0"><!--$?--><template id="B:1"></template>wait<!--/$--></div>'
                   '<div hidden id="S:1">inner</div><script></script>'
                   '<script type="x">$RC("B:1","S:1");$RR("B:0","S:0",[])</script>')
    assert words.startswith("innerEnd")


@pytest.mark.parametrize("call", ['$RC("B:9","S:0")', '$RC("B:0","S:9")', '$RS("S:0","S:0")', '$RC("S:0","S:0")'])
def test_a_call_that_does_not_fit_the_page_moves_nothing(call):
    body = _body('<p>Shown</p><!--$?--><template id="B:0"></template>Wait<!--/$--><div hidden id="S:0">Part</div>'
                 f"<script>{call}</script>")
    assert body.xpath("string(//*[@hidden])") == "Part"


def test_a_streamed_article_is_read_where_it_belongs():
    markdown = _markdown('<main><h1>Guide</h1><!--$?--><template id="B:0"></template><p>Loading…</p><!--/$--></main>'
                         f'<div hidden id="S:0">{STORY}</div><script>$RC("B:0","S:0")</script>')
    assert "The museum opens at ten" in markdown and "Loading" not in markdown


def test_a_declared_shadow_root_shows_its_slots_filled():
    body = _body('<x-card><template shadowrootmode="open"><style>p{display:none}</style><h2><slot name="t">No title</slot></h2>'
                 '<slot></slot></template><span slot="t">Title</span><p>Body</p></x-card>')
    assert body.text_content() == "TitleBody"
    lone = _body('<x-card><template shadowrootmode="open"><b>Only this</b></template><p>Never shown</p></x-card>')
    assert lone.xpath("//p")[0].get("hidden") == ""
    assert _body("<div><template><p>Inert</p></template></div>").find(".//template") is not None


# ---- Marks a page lifts for everyone ----

@pytest.mark.parametrize("attrs", ['style="visibility: hidden"', 'style="opacity:0;transition:opacity .2s"', "hidden",
                                   'class="hidden dark"', 'aria-hidden="true"', 'style="display:none!important"'])
def test_a_page_hidden_as_a_whole_is_only_loading(attrs):
    assert "The museum opens at ten" in _markdown(f"<main><h1>Guide</h1>{STORY}</main>", attrs)


def test_a_blurred_or_restricted_page_stays_closed():
    for attrs in ('style="filter:blur(8px)"', 'class="paywall"', "data-requires-auth"):
        assert "museum opens" not in _markdown(f"<main><h1>Guide</h1>{STORY}</main>", attrs)


@pytest.mark.parametrize(("classes", "shown"), [
    ("hidden lg:block", True), ("hidden md:!flex", True), ("d-none d-md-block", True), ("tw-hidden md:tw-grid", True),
    ("hidden tablet:block", True), ("hidden sm:block lg:hidden", False), ("lg:hidden", False), ("d-md-none", False),
    ("block xl:hidden", False), ("hidden", False), ("d-none", False), ("hidden 2xl:block", False),
    ("hidden hover:block", False), ("hidden lg:mt-4", False), ("md:hidden xl:block", True), ("sm:flex", True),
])
def test_a_wide_screen_decides_what_responsive_classes_show(classes, shown):
    markdown = _markdown(f'<main><h1>Guide</h1>{STORY}<div class="{classes}"><p>Opening hours differ on holidays.</p></div>'
                         f"{STORY}</main>")
    assert ("differ on holidays" in markdown) is shown


@pytest.mark.parametrize(("attrs", "shown"), [
    ('style="opacity:0;transform:translateY(20px)"', True), ('style="opacity: 0; filter: blur(8px); translate: 0 1rem"', True),
    ('style="opacity:0" data-aos="fade-up"', True), ('style="opacity:0"', False),
    ('style="opacity:0;transform:none;position:absolute"', False), ('style="opacity:0;transform:none;pointer-events:none"', False),
    ('style="opacity:0;transform:none;display:none"', False), ('style="opacity:0.4;transform:none"', True),
])
def test_a_part_that_moves_in_is_read_and_a_transparent_one_is_not(attrs, shown):
    markdown = _markdown(f"<main><h1>Guide</h1>{STORY}<div {attrs}><p>Opening hours differ on holidays.</p></div>{STORY}</main>")
    assert ("differ on holidays" in markdown) is shown


# ---- Parts a visible control opens ----

PANEL = "<p>Bring the ticket and a photo card to the desk.</p>"


@pytest.mark.parametrize("markup", [
    '<button aria-controls="p1" aria-expanded="false">Q</button><div id="p1" hidden>{}</div>',
    '<h3 id="h1"><button>Q</button></h3><div aria-labelledby="h1" role="region" style="display:none">{}</div>',
    '<div data-state="closed"><h3 data-state="closed"><button data-state="closed" aria-controls="p1">Q</button></h3>'
    '<div id="p1" data-state="closed" hidden>{}</div></div>',
    '<div role="tablist"><button role="tab">A</button></div><div role="tabpanel" aria-hidden="true">{}</div>',
    '<nav role="tablist"><a role="tab" href="#p1" aria-controls="p1">A</a></nav><div id="p1" class="hidden">{}</div>',
    '<button aria-controls="a">Q</button><div id="a" hidden><button aria-controls="b">R</button><div id="b" hidden>{}</div></div>',
    '<button aria-expanded="false">Q</button><div hidden>{}</div>',
    '<h3><button aria-expanded="false">Q</button></h3><div class="hidden">{}</div>',
    '<style>.shut {{visibility:hidden}}</style><button aria-expanded="false">Q</button><div><div class="shut">{}</div></div>',
    '<style>.tab {{display:none}}</style><button role="tab" id="t">A</button><div aria-labelledby="t" class="tab">{}</div>',
])
def test_what_a_visible_button_opens_belongs_to_the_page(markup):
    assert "Bring the ticket" in _markdown(f"<main><h1>Guide</h1>{STORY}{markup.format(PANEL)}{STORY}</main>")


@pytest.mark.parametrize("markup", [
    "<div hidden>{}</div>", '<button aria-expanded="false" aria-haspopup="true">Q</button><div hidden>{}</div>',
    '<button aria-expanded="false">Q</button><p>A</p><div hidden>{}</div>',
    '<style>.shut {{display:none}}</style><div class="shut" data-local-crawler-opened>{}</div>',
    '<div hidden><button aria-controls="p1">Q</button></div><div id="p1" hidden>{}</div>',
    '<button aria-controls="p1" aria-haspopup="dialog">Q</button><div id="p1" hidden>{}</div>',
    '<button aria-controls="p1">Q</button><div id="p1" role="dialog" hidden>{}</div>',
    '<button aria-controls="p1">Q</button><div id="p1" class="paywall" hidden>{}</div>',
    '<nav><button aria-controls="p1">Q</button></nav><div id="p1" hidden>{}</div>',
    '<div role="tabpanel" hidden>{}</div>', '<div data-state="closed">{}</div>',
])
def test_what_nobody_can_open_stays_hidden(markup):
    assert "Bring the ticket" not in _markdown(f"<main><h1>Guide</h1>{STORY}{markup.format(PANEL)}{STORY}</main>")


def test_a_site_menu_behind_a_button_is_not_opened():
    menu = "".join(f'<a href="/{n}">Department number {n}</a> ' for n in range(12))
    assert "Department number 3" not in _markdown(
        f'<button aria-controls="m">Menu</button><div id="m" hidden>{menu}</div><main><h1>Guide</h1>{STORY}</main>')


def test_the_state_of_a_trigger_is_about_what_it_opens():
    markdown = _markdown(f'<main><h1>Guide</h1>{STORY}<p>Send an <a data-state="closed" href="/keys">API key</a> of the '
                         f'workspace that owns the file.</p>{STORY}</main>')
    assert "Send an [API key](https://site.example/keys) of the workspace" in markdown


# ---- Differences from the HTML 4 parser ----

@pytest.mark.parametrize(("declared", "shown"), [
    ("true", True), ('"True"', True), ("false", False), ('"False"', False),
    ('true,"hasPart":{"isAccessibleForFree":false,"cssSelector":".paywall"}', False), ("", False),
])
def test_a_paywall_class_is_a_leftover_only_where_the_page_is_declared_free(declared, shown):
    script = f'<script type="application/ld+json">{{"isAccessibleForFree":{declared}}}</script>' if declared else ""
    markdown = _markdown(f'{script}<main><h1>Guide</h1><p>Lead.</p><div class="paywall box">{STORY}</div></main>')
    assert ("The museum opens at ten" in markdown) is shown


def test_character_names_of_html5_are_read_outside_scripts():
    root = parse_page("<html><body><p>&lbrace;bank&rbrace; &lt;b&gt; &LT;i&GT; &nbsp;&apos;x&apos; &unknown;</p>"
                      '<script>var a="&lbrace;"</script></body></html>')
    assert root.find(".//p").text == "{bank} <b> <i> \xa0'x' &unknown;"
    assert root.find(".//script").text == 'var a="&lbrace;"'


def test_text_for_browsers_without_a_player_is_not_page_text():
    body = _body('<video controls>Old browser<source src="a.mp4">note<p>Update</p></video><canvas>chart</canvas>after')
    assert body.text_content() == "after" and body.find(".//source").get("src") == "a.mp4"


@pytest.mark.parametrize("value", [None, "", "   ", b"<p>x</p>", 7])
def test_nothing_to_parse(value):
    assert parse_page(value) is None


def test_plain_markup_is_left_as_it_is():
    markup = '<html><body><p class="a b" style="color:red">x</p><div hidden>y</div></body></html>'
    assert html.tostring(parse_page(markup), encoding="unicode") == html.tostring(html.document_fromstring(markup), encoding="unicode")
