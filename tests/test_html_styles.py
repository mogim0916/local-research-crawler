"""What a page's own stylesheets hide in an ordinary desktop window, by the rules of the CSS cascade."""

import time

import pytest

from local_crawler.html_state import parse_page
from local_crawler.html_styles import hidden_elements

WORDS = "word " * 60


def hidden(css: str, body: str) -> str:
    """The ids of the hidden elements, in order."""
    root = parse_page(f"<html><head><style>{css}</style></head><body>{body}</body></html>")
    found = hidden_elements(root)
    return " ".join(node.get("id", node.tag) for node in root.iter("*") if node in found)


@pytest.mark.parametrize("css", [
    ".a{display:none}", ".a{display:none;display:none}", "p.a{color:red;DISPLAY : None}", "#x{display:none!important}",
    ".b{display:block}.a{display:none}", ".a{display:none}p{display:block}", ".a.b{display:none}.a{display:block}",
    ".a{display:none!important}#x{display:block}", "@layer base{.a{display:block}}.a{display:none}",
    "@layer one{.a{display:block}}@layer two{.a{display:none}}",
    "@layer one{.a{display:none!important}}@layer two{.a{display:block!important}}.a{display:block!important}",
    "@supports (display:grid){.a{display:none}}",
    "@media screen{.a{display:none}}", "@media (min-width:1024px){.a{display:none}}", "@media not print{.a{display:none}}",
    "@media (width >= 60em){.a{display:none}}", "@media (400px <= width <= 1400px){.a{display:none}}",
    "@media print, screen and (min-width:700px){.a{display:none}}", "@media screen{@media (min-width:1px){.a{display:none}}}",
    "/* .a{display:block} */ .a{display:none} /* } */", ".a:hover{display:block}.a{display:none}",
    ".a{visibility:hidden}", ".a{opacity:0}", ".a{opacity:0%}", ".a{filter:blur(4px)}", ".a{content-visibility:hidden}",
    "body .a{display:none}", "body>.a{display:none}", "h2+p{display:none}", "h2~.a{display:none}", "*{display:block}.a{display:none}",
    "[data-k]{display:none}", "[data-k='one two']{display:none}", '[data-k~="two"]{display:none}', "[data-k^=one]{display:none}",
    "[data-k$=two]{display:none}", "[data-k*='e t']{display:none}", "[lang|=ko]{display:none}", ".lg\\:none{display:none}",
    ".x,.a{display:none}", ".a{display:none}.a:not(.b){display:block}", ":root .a{display:none}",
])
def test_the_rule_that_wins_hides(css):
    assert hidden(css, "<h2>H</h2><p id=x class='a b lg:none' data-k='one two' lang=ko-KR>t</p><p>s</p>") == "x"


@pytest.mark.parametrize("css", [
    ".a{display:none}.b{display:block}", ".b.a{display:block}.a{display:none}", "#x{display:block}.a{display:none}",
    ".a{display:none}.a{display:block!important}", "@layer base{.a{display:block!important}}.a{display:none!important}",
    "@layer base{.a{display:none}}.a{display:block}", "@media print{.a{display:none}}", "@media (max-width:600px){.a{display:none}}",
    "@media (orientation:portrait){.a{display:none}}", "@media (prefers-reduced-motion:reduce){.a{display:none}}",
    "@media (unknown:thing){.a{display:none}}", "@supports not (display:grid){.a{display:none}}",
    ".a:hover{display:none}", ".a::before{display:none}", ".a:not(.b){display:none}", ".c{display:none}", "div>.a{display:none}",
    "p+.a{display:none}", "h3~.a{display:none}", ".b .a{display:none}", "[data-k=one]{display:none}", "[data-k~='one two']{display:none}",
    ".a{.b{display:none}}", "@font-face{.a{display:none}}", "/* .a{display:none} */", ".a{opacity:.5}", ".a{filter:blur(0)}",
    # What cannot be read is passed over. It never means every element.
    "[\ud55c!]{display:none}", "[a=b c]{display:none}", ":host{display:none}", "..a{display:none}", ">.a{display:none}", "{display:none}",
])
def test_a_rule_that_loses_or_does_not_apply_hides_nothing(css):
    assert hidden(css, "<h2>H</h2><p id=x class='a b' data-k='one two' style='color:red'>t</p><p>s</p>") == ""


@pytest.mark.parametrize(("css", "style", "result"), [
    (".a{display:none}", "display:block", ""), (".a{display:none!important}", "display:block", "x"),
    (".a{display:none!important}", "display:block!important", ""), (".a{opacity:0}", "opacity:1", ""),
    (".a{display:none}", "opacity:1", "x"),
])
def test_the_style_of_the_element_itself(css, style, result):
    assert hidden(css, f"<p id=x class=a style='{style}'>t</p>") == result


@pytest.mark.parametrize("sheet", [
    "<style media=print>.a{display:none}</style>", "<style type=text/template>.a{display:none}</style>",
    "<noscript><style>.a{display:none}</style></noscript>", "<style media='(max-width: 700px)'>.a{display:none}</style>",
])
def test_a_sheet_that_does_not_apply(sheet):
    assert not hidden_elements(parse_page(f"<body>{sheet}<p class=a>t</p>"))


@pytest.mark.parametrize(("css", "attributes", "result"), [
    (".a{opacity:0;transform:translateY(20px)}", "", ""),                        # it slides in
    (".a{opacity:0;transition:opacity .3s}", "", ""),
    (".a{opacity:0;visibility:hidden;transform:scale(.9)}", "", ""),
    (".a{opacity:0;transition:opacity .3s;pointer-events:none}", "", "x"),       # a window that opens on a click
    (".a{opacity:0;transition:opacity .3s;position:fixed}", "", "x"),
    (".a{opacity:0;animation:in 1s}", "", "x"),                                  # nobody saw its last frame
    (".a{opacity:0}", "data-aos=fade-up", ""), (".wow{visibility:hidden}", "class='a wow'", ""),
    (".a{display:none;transition:opacity .3s}", "", "x"),
])
def test_entrance_effects_belong_to_the_page(css, attributes, result):
    markup = f"<p id=x {attributes or 'class=a'}{' class=a' if attributes.startswith('data') else ''}>t</p><p>{WORDS}</p>"
    assert hidden(css, markup) == result


def test_a_page_that_fades_in_as_a_whole_is_shown():
    assert hidden("#app{opacity:0}", f"<div id=app>{WORDS}</div><p>s</p>") == ""
    assert hidden("#app{opacity:0}", f"<div id=app>{WORDS}</div><p>{WORDS}</p>") == "app"
    assert hidden("#app{display:none}", f"<div id=app>{WORDS}</div><p>s</p>") == "app"


@pytest.mark.parametrize("markup", [
    "<style>.a .b{", "<style>}}}{{{</style>", "<style>@media{", "<style>" + "\\" * 50 + "{display:none}</style>",
    "<style>.a{display:none", "<style>@layer</style>", "<style>.a{display:}</style>", "<style>.a{opacity:x}</style>",
])
def test_broken_styles_hide_nothing(markup):
    assert not hidden_elements(parse_page(f"<body>{markup}<p class=a>t</p>"))


NESTED = "<div class=a>" * 240
HOSTILE = {
    "ancestors": "<style>.b .a .a .a .a .a .a .c{display:none}</style>" + NESTED + "<p class=c>x</p>" * 500,
    "siblings": "<style>.z ~ .p{display:none}</style>" + "<p class=p>x</p>" * 20_000,
    "sibling chain": "<style>.o~.p~.p~.p~.p~.p~.q>.r{display:none}</style>" + "<p class=p>x</p>" * 3000 + "<div class=q><i class=r>x",
    "many rules": "<style>" + "p.x,p{display:none}" * 20_000 + "</style>" + "<p>x</p>" * 20_000,
    "many selectors": "<style>" + ",".join(f".a{i}>.b{i}" for i in range(200_000)) + "{display:none}</style><p>x",
    "open blocks": "<style>" + ".a{display:none;" * 100_000, "layers": "<style>" + "@layer a{" * 100_000,
    "comments": "<style>" + "/*" * 300_000 + "display:none", "spaces": "<style>a" + " " * 300_000 + "b{display:none}" + " " * 300_000,
    "attribute": "<style>[" + "\ud55c" * 500 + "!]{display:none}", "escapes": "<style>[" + "\\1234567" * 90 + "!]{display:none}",
    "media": "<style>@media screen" + " " * 300_000 + "x{.a{display:none}}", "not": "<style>@media " + "not " * 100_000 + "x{.a{display:none}}",
}


@pytest.mark.parametrize("name", HOSTILE)
def test_hostile_styles_take_bounded_time(name):
    root = parse_page("<html><body>" + HOSTILE[name])
    start = time.perf_counter()
    try:
        found = hidden_elements(root)
    except ValueError:
        found = set()
    assert time.perf_counter() - start < 12
    assert len(found) in {0, 20_000}
