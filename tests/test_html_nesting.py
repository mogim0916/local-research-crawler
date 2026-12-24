"""Tags are closed where the HTML standard closes them.

The expected trees are those of an HTML 5 parser (lexbor), without the <tbody> and the empty <p> that it adds. The one
exception is marked.
"""

import time

import pytest

from local_crawler.html_nesting import standard_nesting
from local_crawler.html_state import parse_page


def outline(markup: str) -> str:
    """The tree the parser builds, as tag(child child), with text in quotes."""
    def write(node):
        parts = [repr(node.text.strip())] if (node.text or "").strip() else []
        for child in node:
            if isinstance(child.tag, str):
                parts.append(write(child))
            if (child.tail or "").strip():
                parts.append(repr(child.tail.strip()))
        return node.tag + (f"({' '.join(parts)})" if parts else "")
    return write(parse_page(markup).find("body")).removeprefix("body(").removesuffix(")")


@pytest.mark.parametrize(("markup", "tree"), [
    # What HTML 4 rules got wrong: an unclosed <div> kept the menu open for the rest of the page.
    ("<body><nav><div>menu</nav><main>text</main>", "nav(div('menu')) main('text')"),
    ("<body><header><div><div>a</div></header><p>b", "header(div(div('a'))) p('b')"),
    ("<body><div><nav>a</div></nav><p>b", "div(nav('a')) p('b')"),
    ("<body><div>a</div></div></section><p>b", "div('a') p('b')"),
    ("<body><section><p>a<section>b</section></section>c", "section(p('a') section('b')) 'c'"),
    ("<body><p>a<aside>b</aside>c</p>d", "p('a') aside('b') 'cd'"),
    # Lists, terms and options end each other.
    ("<body><ul><li>a<div>b<li>c</ul>d", "ul(li('a' div('b')) li('c')) 'd'"),
    ("<body><ul><li>a<ul><li>b</li></ul><li>c</ul>", "ul(li('a' ul(li('b'))) li('c'))"),
    ("<body><dl><dt>a<dd>b<dt>c</dl>", "dl(dt('a') dd('b') dt('c'))"),
    ("<body><select><option>a<option>b</select>c", "select(option('a') option('b')) 'c'"),
    # Tables: a cell protects what is outside it, and rows and cells end each other.
    ("<body><div><table><tr><td>a</div><td>b</table>c</div>", "div(table(tr(td('a') td('b'))) 'c')"),
    ("<body><table><tr><td>a<tr><td>b</table>", "table(tr(td('a')) tr(td('b')))"),
    ("<body><table><tr><td><table><tr><td>a</table>b</table>c",
     "table(tr(td(table(tr(td('a'))) 'b'))) 'c'"),
    ("<body><table><td>a</table>", "table(tr(td('a')))"),
    ("<body><td>a</td>b", "'ab'"),
    ("<body><table><form><tr><td>a</form></table>b", "table(form tr(td('a'))) 'b'"),
    # Headings, buttons, links and forms.
    ("<body><h2>a</h3>b", "h2('a') 'b'"),
    ("<body><h2>a<h3>b</h3>", "h2('a') h3('b')"),
    ("<body><button>a<button>b</button>c", "button('a') button('b') 'c'"),
    ("<body><a href=1>a<a href=2>b</a>c", "a('a') a('b') 'c'"),
    ("<body><form><div>a<form><p>b</form>c</div>d", "form(div('a' p('b') 'c')) 'd'"),
    ("<body><p><b>a<i>b</b>c</i>d", "p(b('a' i('b')) i('c') 'd')"),
    # A slash does not end an element, but it belongs to an address without quotes.
    ("<body><div/>a<p>b", "div('a' p('b'))"),
    ("<body><a href=https://x.test/>a</a>b", "a('a') 'b'"),
    ("<body><i class=x/>a", "i('a')"),
    ("<body><i class='x'/>a", "i 'a'"),     # an icon; a browser would set all that follows in italics
    # The body begins once and ends with the file.
    ("<html><body>a</body></html><footer>b</footer>", "'a' footer('b')"),
    ("<body><div>a<html><head><title></title></head><body>b</body></html>c</div>", "div('a' title 'bc')"),
    ("<html><head><link rel=x><header>a</header><p>b", "header('a') p('b')"),
    ("<html><head><template><div>a</div></template></head><body class=x>b", "'b'"),
    # Drawings are one piece until HTML begins inside them.
    ("<body><p><svg><g><path d='M0'/></g></svg>a</p>", "p(svg(g(path)) 'a')"),
    ("<body><p><svg><use href='#a'><p>b", "p(svg(use)) p('b')"),
    ("<body><svg><title>a</title><path/></svg>b", "svg(title('a') path) 'b'"),
    # What looks like tags in scripts, comments and attributes is text.
    ("<body><nav><script>'</nav>'</script><a title='</nav>'>a</a></nav>b", "nav(script(\"'</nav>'\") a('a')) 'b'"),
    ("<body><nav><!-- </nav> -->a</nav><!-->b", "nav('a') 'b'"),
    ("<body><nav><a href='x''>a</a></nav>b", "nav(a('a')) 'b'"),
])
def test_tags_close_as_in_a_browser(markup, tree):
    assert outline(markup) == tree


@pytest.mark.parametrize("markup", [
    "<!doctype html><html><head><title>a</title></head><body><main><p>b<br>c</p><ul><li>d</li></ul></main>",
    "<body><table><tbody><tr><td>a</td></tr></tbody></table><p>5 < 6 & 7 > 6</p>",
    "plain text", "",
])
def test_a_well_nested_page_stays_as_it_is(markup):
    assert standard_nesting(markup) is markup


def test_only_tags_are_added_or_dropped():
    import re
    markup = "<body><nav><div>one &amp; two</nav></div><p>three<section>four</p></section>five"
    text = lambda source: re.sub(r"<[^>]*>", "", source)     # noqa: E731
    assert text(standard_nesting(markup)) == text(markup)


def test_a_page_served_as_xml_ends_its_elements_where_it_says():
    assert parse_page("<html><body><div/><p>a</p></body></html>", xhtml=True).xpath("name(//p/..)") == "body"


@pytest.mark.parametrize("markup", [
    "<div>" * 150_000, "<ul><li>" * 80_000, "<x>" * 80_000 + "</p>" * 80_000, "<div>" * 80_000 + "</span>" * 80_000,
    "".join(f"<b id={n}><div>" for n in range(30_000)) + "</b>" * 30_000, "<a <a " * 100_000, "<!--" * 100_000,
    "<svg>" * 60_000, "<script>" * 60_000, "<table><td>" * 60_000, "<p><b>" * 60_000 + "x",
], ids=["deep", "lists", "stray p", "stray span", "formatting", "no end", "comments", "svg", "script", "table", "bold"])
def test_hostile_nesting_takes_bounded_time(markup):
    start = time.perf_counter()
    standard_nesting(markup)
    assert time.perf_counter() - start < 8


def test_a_page_of_millions_of_tags_is_left_as_it_is():
    page = "<nav><div></nav>" + "<p>a</p>" * 1_300_000
    start = time.perf_counter()
    assert standard_nesting(page) is page
    assert time.perf_counter() - start < 1
