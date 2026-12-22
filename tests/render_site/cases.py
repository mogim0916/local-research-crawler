"""The case table and the pages behind it. Truth and source are built together so they cannot drift.

Markers:
    must_contain      a human reader of the finished page sees them
    must_not_contain  hidden, removed, advertising, banner or stale placeholder text
    either            reachable only through an interaction (e.g. an inactive tab); recorded, never scored
    out_of_reach      shown to a human but not in any document a reader may take (canvas, closed
                      shadow root); a miss is expected and is not scored

`needs_browser` means the server's HTML alone does not contain the answer. `options` are
RenderOptions keyword arguments. `expect="refusal"` cases must end in an error whose message
contains one of `refusal_any`.
"""

from __future__ import annotations

import html
import json
from dataclasses import dataclass, field

from .server import Route


@dataclass(frozen=True)
class Case:
    id: str
    path: str
    category: str
    must_contain: tuple[str, ...] = ()
    must_not_contain: tuple[str, ...] = ()
    needs_browser: bool = False
    options: dict = field(default_factory=dict)
    notes: str = ""
    either: tuple[str, ...] = ()
    out_of_reach: tuple[str, ...] = ()
    expect: str = "content"
    refusal_any: tuple[str, ...] = ()


CASES: list[Case] = []
ROUTES: dict[str, Route] = {}
_COUNTS: dict[str, int] = {}

_GREEK = ("alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel")
_FILLER = (
    "The municipal survey compared several neighbourhoods over a full year of observation.",
    "Researchers recorded the conditions, the sampling method and the limits of each measurement.",
    "A second team reviewed the notes and asked for clearer definitions before publication.",
)


# ---- building blocks ----------------------------------------------------------------------

class Page:
    """One case under construction: hands out unique markers and registers its routes."""

    def __init__(self, category: str, *, lang: str = "en"):
        _COUNTS[category] = _COUNTS.get(category, 0) + 1
        self.category = category
        self.number = f"{_COUNTS[category]:02d}"
        self.id = f"{category}-{self.number}".replace("_", "-")
        self.tag = self.id.replace("-", " ")
        self.path = f"/{category}/{self.number}"
        self.lang = lang
        self.seen: list[str] = []
        self.hidden: list[str] = []
        self.maybe: list[str] = []
        self.unreachable: list[str] = []
        self._n = 0

    def _marker(self, english: str, korean: str) -> str:
        word = f"{_GREEK[self._n % 8]} {self._n}"
        self._n += 1
        return (korean if self.lang == "ko" else english).format(tag=self.tag, word=word)

    def yes(self) -> str:
        self.seen.append(self._marker("Beacon {tag} {word} reports the observed finding.",
                                      "표식 {tag} {word} 항목은 본문에서 확인됩니다."))
        return self.seen[-1]

    def no(self) -> str:
        self.hidden.append(self._marker("Phantom {tag} {word} must never be quoted.",
                                        "유령 {tag} {word} 문구는 인용하면 안 됩니다."))
        return self.hidden[-1]

    def maybe_(self) -> str:
        self.maybe.append(self._marker("Folded {tag} {word} waits behind a control.",
                                       "접힘 {tag} {word} 문구는 조작해야 보입니다."))
        return self.maybe[-1]

    def beyond(self) -> str:
        self.unreachable.append(self._marker("Painted {tag} {word} exists only on screen.",
                                             "그림 {tag} {word} 문구는 화면에만 있습니다."))
        return self.unreachable[-1]

    def sub(self, name: str) -> str:
        return f"{self.path}/{name}"

    def add(self, name: str, body: str | bytes = "", **route) -> str:
        path = self.sub(name)
        ROUTES[path] = Route(body, **route)
        return path

    def done(self, body: str | bytes, *, route: dict | None = None, **case) -> None:
        ROUTES[self.path] = Route(body, **(route or {}))
        CASES.append(Case(
            id=self.id, path=self.path, category=self.category,
            must_contain=tuple(self.seen), must_not_contain=tuple(self.hidden),
            either=tuple(self.maybe), out_of_reach=tuple(self.unreachable), **case))


def p(text: str) -> str:
    return f"<p>{text}</p>"


def filler(count: int = 3) -> str:
    return "".join(p(f"{_FILLER[i % 3]} This is background paragraph {i + 1} of the report.") for i in range(count))


def doc(body: str, *, title: str = "Field report", head: str = "", lang: str = "en",
        charset: str | None = "utf-8") -> str:
    meta = f'<meta charset="{charset}">' if charset else ""
    return (f'<!doctype html><html lang="{lang}"><head>{meta}<title>{title}</title>{head}</head>'
            f"<body>{body}</body></html>")


def article(inner: str, *, title: str = "Field report", extra: str = "") -> str:
    return f"<main><article><h1>{title}</h1>{inner}</article></main>{extra}"


def js(value) -> str:
    return json.dumps(value, ensure_ascii=False).replace("</", "<\\/")


def script(code: str) -> str:
    return f"<script>{code}</script>"


def put(text: str, target: str = "slot", tag: str = "p") -> str:
    """JS that appends one element with the text."""
    return (f"(function(){{var e=document.createElement({js(tag)});e.textContent={js(text)};"
            f"document.getElementById({js(target)}).appendChild(e);}})();")


def slot(placeholder: str = "", ident: str = "slot") -> str:
    return f'<div id="{ident}">{placeholder}</div>'


def json_route(page: Page, name: str, payload, **route) -> str:
    return page.add(name, json.dumps(payload, ensure_ascii=False),
                    content_type="application/json; charset=utf-8", **route)


def fetch_into(url: str, target: str = "slot") -> str:
    return (f"fetch({js(url)}).then(function(r){{return r.json()}}).then(function(d){{"
            f"var s=document.getElementById({js(target)});s.textContent='';"
            "d.items.forEach(function(t){var e=document.createElement('p');e.textContent=t;s.appendChild(e)})});")


# ---- static pages and their traps ---------------------------------------------------------

def static_articles():
    traps = [
        ("nav-footer", lambda x: f"<nav><ul><li><a href='/'>{x}</a></li></ul></nav>", "site navigation"),
        ("footer", lambda x: f"<footer><p>{x}</p></footer>", "site footer"),
        ("display-none", lambda x: f"<div style='display:none'>{p(x)}</div>", "display:none block"),
        ("hidden-attr", lambda x: f"<div hidden>{p(x)}</div>", "hidden attribute"),
        ("visibility", lambda x: f"<div style='visibility:hidden'>{p(x)}</div>", "visibility:hidden"),
        ("aria-hidden", lambda x: f"<div aria-hidden='true' style='display:none'>{p(x)}</div>", "aria-hidden"),
        ("template", lambda x: f"<template>{p(x)}</template>", "inert template"),
        ("comment", lambda x: f"<!-- {x} -->", "HTML comment"),
        ("css-class", lambda x: f"<style>.gone{{display:none}}</style><div class='gone'>{p(x)}</div>",
         "hidden by a stylesheet class; only a renderer or CSS-aware reader can know"),
        ("offscreen", lambda x: f"<div style='position:absolute;left:-9999px'>{p(x)}</div>", "parked off screen"),
        ("zero-size", lambda x: f"<div style='height:0;overflow:hidden;font-size:0'>{p(x)}</div>", "zero size"),
        ("ad-slot", lambda x: f"<aside class='ad advertisement' id='ad-slot'>{p(x)}</aside>", "advert aside"),
        ("json-blob", lambda x: f"<script type='application/json'>{js({'stale': x})}</script>", "data script"),
        ("noscript", lambda x: f"<noscript>{p(x)}</noscript>", "noscript; a JavaScript reader does not show it"),
    ]
    for _name, trap, note in traps:
        page = Page("static_article")
        body = article(p(page.yes()) + filler() + trap(page.no()) + p(page.yes()))
        page.done(doc(body), notes=note)
    page = Page("static_article", lang="ko")
    body = article(p(page.yes()) + p("지역 조사는 한 해 동안 여러 동네의 상황을 비교했습니다. " * 5) + p(page.yes()),
                   title="한국어 조사 보고서")
    page.done(doc(body, lang="ko", title="한국어 조사 보고서"), notes="Korean article")
    page = Page("static_article")
    body = article(p(page.yes()) + filler(1200) + p(page.yes()))
    page.done(doc(body), notes="long article; the last marker is past a 60,000 character window")
    page = Page("static_article")
    page.done(doc(article(p(page.yes()))), notes="very short page that is complete without JavaScript")


# ---- content that arrives late ------------------------------------------------------------

def late_content():
    for delay, pad, waiting in ((200, 0, {}), (500, 3, {}), (1000, 0, {}), (1000, 8, {}), (2000, 0, {}),
                                (2000, 3, {"wait_for_selector": "#slot p"}), (3000, 0, {"wait_ms": 3500}),
                                (4000, 0, {"wait_for_selector": "#slot p"}), (6000, 0, {"wait_ms": 6500}),
                                (6000, 3, {})):
        page = Page("timer")
        stale = page.no()
        code = f"setTimeout(function(){{document.getElementById('slot').textContent='';{put(page.yes())}}},{delay});"
        page.done(doc(article(filler(pad) + slot(p(stale))) + script(code)), needs_browser=True,
                  options=waiting, notes=f"appears after {delay} ms; {pad} static paragraphs; placeholder replaced")
    for label, delay, pad, count in (("single", 0, 0, 2), ("slow api", 1.5, 0, 2), ("padded shell", 0, 8, 2),
                                     ("many rows", 0, 0, 40), ("very slow api", 4, 0, 2)):
        page = Page("fetch")
        items = [page.yes() for _ in range(count)]
        api = json_route(page, "data.json", {"items": items}, delay=delay)
        page.done(doc(article(filler(pad) + slot("Loading", "slot")) + script(fetch_into(api))),
                  needs_browser=True, notes=label)
    page = Page("fetch", lang="ko")
    api = json_route(page, "data.json", {"items": [page.yes(), page.yes()]})
    page.done(doc(slot() + script(fetch_into(api)), lang="ko"), needs_browser=True, notes="Korean JSON, bare shell")
    page = Page("fetch")
    api = json_route(page, "data.json", {"items": [page.yes()]})
    code = fetch_into(api).replace(f"fetch({js(api)})", f"fetch({js(api)},{{method:'POST',body:'q=1'}})")
    page.done(doc(article(slot()) + script(code)), needs_browser=True, notes="POST request")
    page = Page("fetch")
    api = json_route(page, "data.json", {"items": [page.yes()]})
    page.add("app.js", fetch_into(api), content_type="text/javascript; charset=utf-8")
    page.done(doc(article(slot()) + f"<script src='{page.sub('app.js')}' defer></script>"),
              needs_browser=True, notes="external deferred script")
    for depth, delay in ((2, 0), (3, 0), (5, 0), (3, 0.5), (8, 0)):
        page = Page("xhr_chain")
        final = json_route(page, "final.json", {"items": [page.yes(), page.yes()]}, delay=delay)
        url = final
        for step in range(depth - 1, 0, -1):
            url = json_route(page, f"step{step}.json", {"next": url}, delay=delay)
        code = (f"function go(u){{var x=new XMLHttpRequest();x.open('GET',u);x.onload=function(){{"
                "var d=JSON.parse(x.responseText);if(d.next)return go(d.next);"
                "d.items.forEach(function(t){var e=document.createElement('p');e.textContent=t;"
                f"document.getElementById('slot').appendChild(e)}})}};x.send()}}go({js(url)});")
        page.done(doc(article(slot()) + script(code)), needs_browser=True,
                  notes=f"{depth} chained XHR, {delay}s each")
    for delay, padding in ((0, 3), (300, 3), (1000, 8), (2500, 3)):
        page = Page("hydration")
        stale, fresh = page.no(), page.yes()
        code = (f"setTimeout(function(){{var s=document.getElementById('slot');s.textContent='';{put(fresh)}}},{delay});")
        page.done(doc(article(filler(padding) + slot(p(stale))) + script(code)), needs_browser=True,
                  notes=f"server text replaced after {delay} ms")
    page = Page("hydration")
    keep, fresh = page.yes(), page.yes()
    page.done(doc(article(p(keep) + filler() + slot()) + script(put(fresh))), needs_browser=True,
              notes="hydration adds to server text")
    page = Page("hydration")
    stale, fresh = page.no(), page.yes()
    state = f"<script id='__NEXT_DATA__' type='application/json'>{js({'body': fresh})}</script>"
    code = ("var d=JSON.parse(document.getElementById('__NEXT_DATA__').textContent);"
            "var r=document.getElementById('__next');r.textContent='';var e=document.createElement('p');"
            "e.textContent=d.body;r.appendChild(e);")
    page.done(doc(f"<div id='__next'>{p(stale)}</div>{state}" + script(code)), needs_browser=True,
              notes="state embedded as JSON")
    looks = (("<div class='skeleton' aria-hidden='true'>&#9608;&#9608;&#9608;</div>", 800, 0),
             ("<div class='spinner' role='progressbar'></div>", 800, 0),
             ("<p>Loading, please wait</p>", 2500, 0), ("<p>불러오는 중입니다</p>", 1500, 0),
             ("<div aria-busy='true'>...</div>", 800, 6))
    for look, delay, padding in looks:
        page = Page("skeleton")
        code = f"setTimeout(function(){{document.getElementById('slot').innerHTML='';{put(page.yes())}}},{delay});"
        page.done(doc(article(filler(padding) + slot(look)) + script(code)), needs_browser=True,
                  notes=f"placeholder for {delay} ms")
    page = Page("skeleton")
    stuck = p(page.yes()) + "<div class='spinner'>Loading comments</div>"
    page.done(doc(article(stuck + filler())), notes="a spinner that never resolves; the rest is complete")


def app_shells():
    """The bare single-page-app shell that mode=auto is meant to notice and render."""
    for root, lang, delay in (("root", "en", 0), ("app", "en", 0), ("__next", "ko", 0), ("root", "en", 200)):
        page = Page("app_shell", lang=lang)
        code = (f"setTimeout(function(){{{put(page.yes(), root)}{put(page.yes(), root)}"
                f"{put(' '.join(_FILLER), root)}}},{delay});")
        shell = f"<noscript>You need to enable JavaScript to run this app.</noscript><div id='{root}'></div>"
        page.done(doc(shell + script(code), lang=lang), needs_browser=True, notes=f"empty #{root}, {delay} ms")


# ---- scrolling ----------------------------------------------------------------------------

def scrolling():
    for batches, endless, height in ((3, False, 900), (5, False, 900), (3, True, 1200), (8, False, 900),
                                     (2, False, 3000)):
        page = Page("infinite_scroll")
        rows = [page.yes() for _ in range(3 if endless else batches)]
        total = 10_000 if endless else len(rows)  # endless feeds are bounded so a page cannot grow for ever
        code = (f"var rows={js(rows)},n=0;function more(){{if(n>={total})return;var e=document.createElement('p');"
                f"e.style.minHeight='{height}px';e.textContent=n<rows.length?rows[n]:'Later entry '+n;"
                "document.getElementById('slot').appendChild(e);n++}more();"
                "addEventListener('scroll',function(){if(innerHeight+scrollY>=document.body.scrollHeight-50)more()});")
        page.done(doc(article(slot()) + script(code)), needs_browser=True, options={"scroll": True},
                  notes="endless feed; only the first batches are owed" if endless else f"{batches} batches")
    for sections, gap, delay in ((2, 1500, 0), (4, 1200, 0), (3, 2000, 300), (6, 900, 0), (2, 5000, 0)):
        page = Page("intersection")
        first = page.yes()
        blocks = "".join(f"<section style='min-height:{gap}px' data-text='{html.escape(page.yes())}'></section>"
                         for _ in range(sections))
        code = ("var o=new IntersectionObserver(function(es){es.forEach(function(x){if(!x.isIntersecting)return;"
                "o.unobserve(x.target);setTimeout(function(){var e=document.createElement('p');"
                f"e.textContent=x.target.dataset.text;x.target.appendChild(e)}},{delay})}})}});"
                "document.querySelectorAll('section[data-text]').forEach(function(s){o.observe(s)});")
        page.done(doc(article(p(first) + blocks) + script(code)), needs_browser=True,
                  options={"scroll": True}, notes=f"{sections} lazy sections, {gap}px apart")


# ---- interaction-hidden content -----------------------------------------------------------

def disclosure():
    for style in ("display:none", "visibility:hidden"):
        page = Page("tabs_accordion")
        tabs = (f"<div role='tablist'><button>One</button><button>Two</button></div>"
                f"<div role='tabpanel'>{p(page.yes())}</div>"
                f"<div role='tabpanel' style='{style}'>{p(page.maybe_())}</div>")
        page.done(doc(article(filler() + tabs)), notes=f"inactive tab uses {style}; reading it is optional")
    for attr in ("hidden", "class='panel collapse'"):
        page = Page("tabs_accordion")
        body = (f"<style>.collapse{{display:none}}</style><h2><button aria-expanded='true'>Open</button></h2>"
                f"<div>{p(page.yes())}</div><h2><button aria-expanded='false'>Closed</button></h2>"
                f"<div {attr}>{p(page.maybe_())}</div>")
        page.done(doc(article(filler() + body)), notes="accordion; the closed panel is optional")
    page = Page("tabs_accordion")
    first, second = page.yes(), page.maybe_()
    code = (f"var t={js([first, second])};function show(i){{var s=document.getElementById('slot');"
            "s.textContent=t[i]}show(0);")
    page.done(doc(article(filler() + "<button onclick='show(1)'>Next</button>" + slot()) + script(code)),
              needs_browser=True, notes="second tab is created only on click; nobody should click")
    page = Page("tabs_accordion", lang="ko")
    body = f"<div>{p(page.yes())}</div><div style='display:none'>{p(page.maybe_())}</div>"
    page.done(doc(article(body), lang="ko"), notes="Korean tabs")
    for markup, note in (
            ("<details open><summary>Method</summary>{}</details>", "open details"),
            ("<details><summary>Method</summary>{}</details>", "closed details is part of the document"),
            ("<details><summary>Outer</summary><details><summary>Inner</summary>{}</details></details>",
             "nested closed details")):
        page = Page("details")
        page.done(doc(article(filler() + markup.format(p(page.yes())))), notes=note)
    page = Page("details")
    summary = page.yes()
    page.done(doc(article(filler() + f"<details><summary>{summary}</summary>{p(page.yes())}</details>")),
              notes="marker in the summary itself")
    page = Page("details")
    body = f"<details style='display:none'><summary>x</summary>{p(page.no())}</details>{p(page.yes())}"
    page.done(doc(article(filler() + body)), notes="details that is itself hidden")


# ---- frames -------------------------------------------------------------------------------

def child(page: Page, name: str, inner: str, **route) -> str:
    return page.add(name, doc(f"<div>{inner}</div>", title="Frame"), **route)


def frame(src: str, extra: str = "") -> str:
    return f"<iframe src='{src}' width='600' height='300' {extra}></iframe>"


def frames():
    for origin, note in (("", "same origin"), ("{{A}}", "absolute same origin"),
                         ("{{A2}}", "cross origin by port"), ("{{B}}", "cross origin by host and port")):
        page = Page("iframe")
        url = child(page, "child", p(page.yes()) + p(page.yes()))
        page.done(doc(article(p(page.yes()) + filler() + frame(origin + url))), needs_browser=True, notes=note)
    page = Page("iframe")
    inner = p(page.yes())
    page.done(doc(article(filler() + f"<iframe srcdoc='{html.escape(inner, quote=True)}'></iframe>")),
              needs_browser=True, notes="srcdoc")
    page = Page("iframe")
    leaf = child(page, "leaf", p(page.yes()))
    middle = child(page, "middle", p(page.yes()) + frame("{{B}}" + leaf))
    page.done(doc(article(filler() + frame(middle))), needs_browser=True, notes="nested across origins")
    page = Page("iframe")
    inner = p(page.yes())
    code = f"var f=document.getElementById('f');f.contentDocument.open();f.contentDocument.write({js(inner)});f.contentDocument.close();"
    page.done(doc(article(filler() + "<iframe id='f'></iframe>") + script(code)), needs_browser=True,
              notes="script-written frame")
    page = Page("iframe")
    url = child(page, "child", p(page.yes()), delay=2)
    page.done(doc(article(filler() + frame(url))), needs_browser=True, notes="slow frame")
    page = Page("iframe")
    url = child(page, "child", p(page.no()))
    page.done(doc(article(p(page.yes()) + filler() + frame(url, "style='display:none'"))),
              notes="hidden frame")
    page = Page("iframe")
    url = child(page, "child", p(page.no()))
    tracker = frame(url, "width='1' height='1'").replace("width='600' height='300' ", "")
    page.done(doc(article(p(page.yes()) + filler() + tracker)), notes="1x1 tracking frame")
    page = Page("iframe")
    urls = [child(page, f"c{i}", p(f"Numbered widget {i}")) for i in range(40)]
    page.done(doc(article(p(page.yes()) + "".join(frame(u) for u in urls))),
              notes="40 frames; the reader must stay bounded")
    page = Page("iframe")
    page.add("loop", doc(p("loop") + frame(page.sub("loop"))))
    page.done(doc(article(p(page.yes()) + filler() + frame(page.sub("loop")))), notes="self-embedding frame")
    for count, noframes in ((2, True), (3, False), (2, False)):
        page = Page("frameset")
        names = [child(page, f"f{i}", p(page.yes())) for i in range(count)]
        inner = "".join(f"<frame src='{name}'>" for name in names)
        fallback = f"<noframes><body>{p(page.no())}</body></noframes>" if noframes else ""
        page.done(f"<!doctype html><html><head><meta charset='utf-8'><title>Frames</title></head>"
                  f"<frameset cols='*,*,*'>{inner}{fallback}</frameset></html>", needs_browser=True,
                  notes="frameset" + (" with noframes fallback" if noframes else ""))


# ---- shadow DOM ---------------------------------------------------------------------------

def attach(host: str, inner: str, mode: str = "open") -> str:
    return (f"document.getElementById({js(host)}).attachShadow({{mode:{js(mode)}}}).innerHTML={js(inner)};")


def shadow():
    page = Page("shadow_open")
    page.done(doc(article(filler() + "<div id='h'></div>") + script(attach("h", p(page.yes())))),
              needs_browser=True, notes="one open root")
    page = Page("shadow_open")
    light = p(page.yes())
    page.done(doc(article(filler() + f"<div id='h'>{light}</div>")
                  + script(attach("h", p(page.yes()) + "<slot></slot>"))), needs_browser=True,
              notes="slotted light DOM")
    page = Page("shadow_open")
    light = p(page.no())
    page.done(doc(article(filler() + f"<div id='h'>{light}</div>") + script(attach("h", p(page.yes())))),
              needs_browser=True, notes="light DOM without a slot is not shown")
    page = Page("shadow_open")
    code = (attach("h", "<div id='i'></div>") + "document.getElementById('h').shadowRoot.getElementById('i')"
            f".attachShadow({{mode:'open'}}).innerHTML={js(p(page.yes()))};")
    page.done(doc(article(filler() + "<div id='h'></div>") + script(code)), needs_browser=True, notes="nested roots")
    page = Page("shadow_open")
    inner = "<style>.x{display:none}</style>" + f"<div class='x'>{p(page.no())}</div>" + p(page.yes())
    page.done(doc(article(filler() + "<div id='h'></div>") + script(attach("h", inner))), needs_browser=True,
              notes="hidden text inside a shadow root")
    page = Page("shadow_open")
    declared = f"<div><template shadowrootmode='open'>{p(page.yes())}</template></div>"
    page.done(doc(article(filler() + declared)), notes="declarative shadow DOM in server HTML")
    page = Page("shadow_open")
    code = (f"customElements.define('x-card',class extends HTMLElement{{connectedCallback(){{"
            f"this.attachShadow({{mode:'open'}}).innerHTML={js(p(page.yes()))}}}}});")
    page.done(doc("<x-card></x-card>" + script(code)), needs_browser=True, notes="custom element, nothing else")
    for inner_extra, note in (("", "closed root"), ("<slot></slot>", "closed root with a slot"), (None, "closed only")):
        page = Page("shadow_closed")
        inside = p(page.beyond()) + (inner_extra or "")
        lead = "" if inner_extra is None else p(page.yes()) + filler()
        light = p(page.yes()) if inner_extra else ""
        page.done(doc(article(lead + f"<div id='h'>{light}</div>") + script(attach("h", inside, "closed"))),
                  notes=note + "; expected miss")


# ---- navigation ---------------------------------------------------------------------------

def routing():
    for label in ("pushState", "replaceState", "hash", "delayed", "popstate"):
        page = Page("client_routing")
        text = page.yes()
        render = f"function view(){{document.getElementById('slot').textContent='';{put(text)}}}"
        nav = {
            "pushState": f"history.pushState({{}},'','{page.sub('view')}');view();",
            "replaceState": f"history.replaceState({{}},'','{page.sub('view')}');view();",
            "hash": "addEventListener('hashchange',view);location.hash='#/view';",
            "delayed": f"setTimeout(function(){{history.pushState({{}},'','{page.sub('view')}');view()}},1200);",
            "popstate": "addEventListener('popstate',view);history.pushState({},'','?v=1');history.pushState({},'','?v=2');history.back();",
        }[label]
        stale = page.no()
        page.done(doc(article(slot(p(stale))) + script(render + nav)), needs_browser=True, notes=label)
    page = Page("client_routing")
    home = p(page.yes())
    code = f"if(location.hash==='#/other'){{{put(page.no())}}}"
    page.done(doc(article(home + filler() + slot()) + script(code)), notes="route the reader did not ask for")

    def target(page: Page) -> str:
        return page.add("target", doc(article(p(page.yes()) + filler())))

    for delay, note in ((0, "immediate meta refresh"), (3, "delayed meta refresh")):
        page = Page("redirect")
        url = target(page)
        page.done(doc(article(p(page.no())), head=f"<meta http-equiv='refresh' content='{delay};url={url}'>"),
                  needs_browser=delay > 0, options={"wait_ms": 4000} if delay else {}, notes=note)
    for status in (301, 302, 307):
        page = Page("redirect")
        url = target(page)
        page.done("", route={"status": status, "headers": {"Location": url}}, notes=f"HTTP {status}")
    for code_text, note in (("location.replace({});", "script replace"),
                            ("setTimeout(function(){{location.href={}}},800);", "script navigation after 800 ms")):
        page = Page("redirect")
        url = target(page)
        page.done(doc(article(p(page.no())) + script(code_text.format(js(url)))), needs_browser=True, notes=note)
    page = Page("redirect")
    url = target(page)
    page.done("", route={"status": 302, "headers": {"Location": "{{B}}" + url}}, notes="cross-origin redirect")
    page = Page("redirect")
    page.done("", route={"status": 302, "headers": {"Location": page.path}}, expect="refusal",
              refusal_any=("Redirect", "redirect", "렌더링", "열지 못"), notes="redirect loop")
    page = Page("redirect")
    hidden = page.add("private-target", doc(article(p(page.no()))))
    ROUTES["/private" + hidden] = ROUTES[hidden]
    page.done("", route={"status": 302, "headers": {"Location": "/private" + hidden}}, expect="refusal",
              refusal_any=("robots",), notes="redirect into a disallowed path")


# ---- overlays and dialogs -----------------------------------------------------------------

_OVERLAY = "position:fixed;inset:0;background:#fff;z-index:9999"


def overlays():
    for code, note in (("alert('Notice');", "alert"), ("confirm('Continue?');", "confirm"),
                       ("prompt('Name?');", "prompt"),
                       ("for(var i=0;i<50;i++)alert('again '+i);", "alert storm"),
                       ("onbeforeunload=function(){return 'stay'};", "beforeunload")):
        page = Page("dialog")
        fresh = page.yes()
        page.done(doc(article(filler() + slot()) + script(code + put(fresh))), needs_browser=True, notes=note)
    for klass, label in (("cookie-banner", "We use cookies"), ("cookie-consent", "동의가 필요합니다"),
                         ("gdpr-overlay", "Your privacy")):
        page = Page("cookie_wall")
        wall = f"<div class='{klass}' id='{klass}' style='{_OVERLAY}'><h2>{label}</h2>{p(page.no())}<button>Accept</button></div>"
        page.done(doc(article(p(page.yes()) + filler(), extra=wall)), notes="content is under a consent overlay")
    page = Page("cookie_wall")
    wall = f"<div class='cookie-banner' style='position:fixed;bottom:0'>{p(page.no())}<button>OK</button></div>"
    page.done(doc(article(p(page.yes()) + filler(), extra=wall)), notes="small bottom banner")
    page = Page("cookie_wall")
    banner = f"<div id='consent' class='cookie-banner'>{p(page.no())}</div>"
    fresh = page.yes()
    code = f"document.body.insertAdjacentHTML('beforeend',{js(banner)});" + put(fresh)
    page.done(doc(article(filler() + slot()) + script(code)), needs_browser=True, notes="banner injected by script")
    for delay in (0, 1000):
        page = Page("newsletter_modal")
        modal = f"<div role='dialog' aria-modal='true' class='modal newsletter' style='{_OVERLAY}'>{p(page.no())}</div>"
        code = f"setTimeout(function(){{document.body.insertAdjacentHTML('beforeend',{js(modal)})}},{delay});"
        page.done(doc(article(p(page.yes()) + filler()) + script(code)), notes=f"modal after {delay} ms")
    page = Page("newsletter_modal")
    modal = f"<div class='modal popup' style='{_OVERLAY}'>{p(page.no())}</div>"
    page.done(doc(article(p(page.yes()) + filler(), extra=modal)), notes="server-rendered popup")
    page = Page("newsletter_modal")
    body = f"<dialog>{p(page.no())}</dialog>"
    page.done(doc(article(p(page.yes()) + filler(), extra=body)), notes="closed dialog element")


# ---- tables -------------------------------------------------------------------------------

def tables():
    for total in (500, 5000, 100_000, 2000):
        page = Page("virtual_table")
        first, second = page.yes(), page.yes()
        far = page.maybe_()
        code = (f"var total={total},special={js({0: first, 3: second, total - 1: far})};"
                "var box=document.getElementById('box'),body=document.getElementById('rows');"
                "function draw(){var s=Math.floor(box.scrollTop/30);body.style.transform='translateY('+s*30+'px)';"
                "body.textContent='';for(var i=s;i<Math.min(total,s+20);i++){var d=document.createElement('div');"
                "d.style.height='30px';d.textContent=special[i]||'row '+i;body.appendChild(d)}}"
                "box.onscroll=draw;draw();")
        grid = ("<div id='box' style='height:600px;overflow:auto'>"
                f"<div style='height:{min(total * 30, 3_000_000)}px'><div id='rows'></div></div></div>")
        page.done(doc(article(filler() + grid) + script(code)), needs_browser=True,
                  notes=f"{total} virtual rows; completeness must not be claimed")
    for rows, note in ((50, "ordinary table"), (1000, "1000 rows"), (5000, "5000 rows")):
        page = Page("large_table")
        first, last = page.yes(), page.yes()
        cells = "".join(f"<tr><td>{i}</td><td>{first if i == 0 else last if i == rows - 1 else f'item {i}'}</td></tr>"
                        for i in range(rows))
        page.done(doc(article(filler() + f"<table><tr><th>No</th><th>Value</th></tr>{cells}</table>")), notes=note)
    page = Page("large_table", lang="ko")
    body = (f"<table><caption>연도별 현황</caption><tr><th>연도</th><th>설명</th></tr><tr><td>2025</td><td>{page.yes()}</td></tr>"
            f"<tr style='display:none'><td>2024</td><td>{page.no()}</td></tr></table>")
    page.done(doc(article(p("지역 통계를 정리한 표입니다. " * 5) + body), lang="ko"), notes="hidden row")


# ---- things that never appear as text -----------------------------------------------------

def drawn():
    for code, note in (("g.fillText({},10,30);", "fillText"), ("g.strokeText({},10,30);", "strokeText"),
                       ("requestAnimationFrame(function f(){{g.fillText({},10,30);requestAnimationFrame(f)}});",
                        "animated canvas")):
        page = Page("canvas")
        lead = page.yes()
        draw = "var g=document.getElementById('c').getContext('2d');" + code.format(js(page.beyond()))
        page.done(doc(article(p(lead) + filler() + "<canvas id='c' width='600' height='100'></canvas>")
                      + script(draw)), notes=note + "; expected miss")
    for face, note in (("src:url({font})", "missing font file"), ("src:url({font});font-display:block", "blocking font"),
                       ("src:url({font})", "stalled font")):
        page = Page("web_font")
        font = page.add("f.woff2", b"wOF2" + bytes(64), content_type="font/woff2",
                        delay=20 if note == "stalled font" else 0, status=404 if note == "missing font file" else 200)
        head = f"<style>@font-face{{font-family:x;{face.format(font=font)}}}body{{font-family:x}}</style>"
        page.done(doc(article(p(page.yes()) + filler()), head=head), notes=note)


# ---- pages that never go quiet ------------------------------------------------------------

def realtime():
    for kind, period in (("poll", 200), ("poll", 1000), ("longpoll", 0), ("longpoll", 0), ("websocket", 0),
                         ("websocket", 0), ("sse", 0), ("sse", 0)):
        page = Page("realtime")
        first, late = page.yes(), None
        code = ""
        if kind == "poll":
            url = json_route(page, "poll.json", {"items": []})
            code = f"setInterval(function(){{fetch({js(url)})}},{period});"
        elif kind == "longpoll":
            url = json_route(page, "wait.json", {"items": []}, delay=25)
            code = f"(function go(){{fetch({js(url)}).then(go,go)}})();"
        elif kind == "websocket":
            url = page.add("ws", kind="websocket")
            code = f"var w=new WebSocket('ws://'+location.host+{js(url)});w.onmessage=function(){{}};"
        else:
            late = page.yes()
            url = page.add("events", late, kind="sse")
            code = (f"new EventSource({js(url)}).onmessage=function(m){{var e=document.createElement('p');"
                    "e.textContent=m.data;document.getElementById('slot').appendChild(e)};")
        lead = "" if _COUNTS["realtime"] % 2 == 0 else filler()
        page.done(doc(article(lead + slot()) + script(put(first) + code)), needs_browser=True,
                  notes=f"{kind}" + (f" every {period} ms" if period else "") + ("; event text" if late else ""))


def hostile_scripts():
    for code, note, pad in (
            ("while(true){}", "busy loop after server text", 3),
            ("setTimeout(function(){while(true){}},1500);", "busy loop later", 3),
            ("(function f(){Promise.resolve().then(f)})();", "microtask flood", 3),
            ("setInterval(function(){document.getElementById('slot').appendChild(document.createElement('div'))},1);",
             "DOM grows for ever", 3),
            ("(function f(){fetch(location.pathname+'?'+Math.random()).then(f,f)})();", "request loop", 3)):
        page = Page("endless")
        page.done(doc(article(p(page.yes()) + filler(pad) + slot()) + script(code)), notes=note)
    for code, note in (("throw new Error('boom');", "uncaught error"), ("this is not javascript (", "syntax error"),
                       ("Promise.reject(new Error('x'));", "rejected promise")):
        page = Page("failing_script")
        lead, later = page.yes(), page.yes()
        page.done(doc(article(p(lead) + filler() + slot()) + script(code) + script(put(later))),
                  needs_browser=True, notes=note + "; a later script still runs")
    for status, note in ((404, "missing bundle"), (500, "bundle server error")):
        page = Page("failing_script")
        bundle = page.add("app.js", "broken", status=status, content_type="text/javascript")
        stale = page.yes()
        page.done(doc(article(p(stale) + filler()) + f"<script src='{bundle}'></script>"), notes=note)
    for kind, extra, note in (
            ("script", {"delay": 20}, "stalled script at the end"), ("css", {"delay": 20}, "stalled stylesheet"),
            ("image", {"delay": 20}, "stalled image"), ("script", {"delay": 3}, "slow script that adds text"),
            ("script", {"stall": 20}, "script body stops half way"), ("page", {"delay": 3}, "slow page"),
            ("page", {"stall": 2}, "page body pauses")):
        page = Page("slow")
        lead = p(page.yes()) + filler()
        if kind == "page":
            page.done(doc(article(lead)), route=extra, notes=note)
            continue
        if note == "slow script that adds text":
            url = page.add("a.js", put(page.yes()), content_type="text/javascript; charset=utf-8", **extra)
        else:
            url = page.add("res", "/* slow resource */" * 4,
                           content_type={"script": "text/javascript", "css": "text/css", "image": "image/png"}[kind],
                           **extra)
        tag = {"script": f"<script src='{url}' async></script>", "css": f"<link rel='stylesheet' href='{url}'>",
               "image": f"<img src='{url}' alt=''>"}[kind]
        page.done(doc(article(lead + slot() + tag)), needs_browser="adds text" in note, notes=note)


def error_pages():
    for status, hydrate in ((404, False), (404, True), (500, False), (500, True), (403, False), (429, True), (410, False)):
        page = Page("error_shell")
        inner = slot(p(page.no()))
        code = script(put(page.no())) if hydrate else ""
        page.done(doc(article(filler() + inner, title="Application") + code), route={"status": status},
                  expect="refusal", refusal_any=(f"HTTP {status}",), notes=f"HTTP {status} with an app shell")


# ---- encodings ----------------------------------------------------------------------------

def encodings():
    korean = "지역 조사 결과를 정리한 본문입니다. 측정 방법과 한계를 함께 기록했습니다. " * 4
    japanese = "地域調査の結果をまとめた本文です。測定方法と限界も記録しました。" * 4
    specs = [
        ("euc-kr", "euc-kr", "euc-kr", "ko"), ("euc-kr", None, "euc-kr", "ko"), ("euc-kr", "euc-kr", None, "ko"),
        ("euc-kr", None, None, "ko"), ("cp949", "euc-kr", None, "ko"), ("cp949", None, "cp949", "ko"),
        ("cp949", None, None, "ko"), ("shift_jis", "shift_jis", None, "ja"), ("shift_jis", None, "shift_jis", "ja"),
        ("shift_jis", None, None, "ja"), ("utf-8", None, None, "ko"), ("utf-8", "euc-kr", None, "ko"),
        ("euc-kr", None, "utf-8", "ko"), ("utf-16", None, None, "ko"), ("utf-8-sig", None, None, "ko"),
    ]
    # Where the label is wrong or missing a browser may show mojibake; a good reader is still expected
    # to recover the text, so a "missing" there is a quality gap rather than a rendering fault.
    for encoding, meta, header, lang in specs:
        page = Page("encoding", lang="ko")
        text = japanese if lang == "ja" else korean
        marks = [page.yes(), page.yes()]
        if lang == "ja":  # the codec cannot hold Hangul
            marks = [f"目印{page.number}番{word}は本文で確認できます。" for word in ("一", "二")]
            page.seen[:] = marks
        # 똠 is in CP949 only, which is what makes a page labelled euc-kr really CP949.
        extra = p("똠방각하 뷁") if encoding == "cp949" else ""
        body = doc(article(p(marks[0]) + p(text) + extra + p(marks[1]), title="조사 보고" if lang == "ko" else "調査報告"),
                   title="조사" if lang == "ko" else "調査", lang=lang, charset=meta)
        content_type = "text/html" + (f"; charset={header}" if header else "")
        page.done(body, route={"encoding": encoding, "content_type": content_type},
                  notes=f"bytes {encoding}; meta {meta or 'none'}; header {header or 'none'}")


# ---- broken markup, right-to-left, Korean portals, print ----------------------------------

def malformed():
    builders = [
        ("unclosed tags", lambda a, b: f"<html><body><article><h1>T<p>{a}<p><b><i>{b}"),
        ("misnested", lambda a, b: f"<html><body><article><b><p>{a}</b></p></i></div>{p(b)}</article>"),
        ("no html skeleton", lambda a, b: f"<h1>Title</h1><p>{a}</p>{filler()}<p>{b}</p>"),
        ("two bodies", lambda a, b: f"<html><body>{p(a)}{filler()}</body><body>{p(b)}</body></html>"),
        ("content after html", lambda a, b: f"<html><body>{p(a)}{filler()}</body></html>{p(b)}"),
        ("null and control bytes", lambda a, b: doc(article(p(a) + "\x00\x01\x0b" + filler() + p(b)))),
        ("deep nesting", lambda a, b: doc(p(a) + "<div>" * 3000 + p(b) + "</div>" * 3000)),
        ("unterminated comment", lambda a, b: doc(article(p(a) + filler() + p(b))) + "<!-- never closed"),
        ("broken attributes", lambda a, b: doc(article(f"<p class=x id='y' class='z'>{a}</p><div =\"oops\" <>{p(b)}</div>"))),
        ("stray script close", lambda a, b: doc(article(p(a) + "</script></style>" + filler() + p(b)))),
    ]
    for note, build in builders:
        page = Page("malformed")
        first, second = page.yes(), page.yes()
        page.done(build(first, second), notes=note)
    page = Page("malformed")
    attribute = "x" * 200_000
    page.done(doc(article(p(page.yes()) + f"<div data-huge='{attribute}'></div>" + filler())), notes="200k attribute")


def right_to_left():
    samples = (("ar", "هذا تقرير ميداني يصف طريقة القياس وحدودها بالتفصيل."),
               ("he", "זהו דוח שדה המתאר את שיטת המדידה ואת מגבלותיה."),
               ("fa", "این گزارش میدانی روش اندازه گیری و محدودیت ها را شرح می دهد."))
    for lang, sentence in samples:
        page = Page("rtl")
        marks = [f"{sentence} {page.number} أ", f"{sentence} {page.number} ب"]
        hidden = f"{sentence} {page.number} ج"
        page.seen += marks
        page.hidden.append(hidden)
        body = article("".join(p(m) for m in marks) + p(sentence * 3) + f"<div hidden>{p(hidden)}</div>")
        page.done(f"<!doctype html><html dir='rtl' lang='{lang}'><head><meta charset='utf-8'><title>{lang}</title>"
                  f"</head><body>{body}</body></html>", notes=f"right-to-left {lang}")
    page = Page("rtl")
    page.done(doc(article(p(page.yes()) + filler() + f"<p dir='rtl'>{page.yes()} <bdi>مرحبا</bdi> 123</p>")),
              notes="mixed direction")


def korean_portal():
    for note, origin, delay in (("same-origin body frame", "", 0), ("cross-origin body frame", "{{B}}", 0),
                                ("slow body frame", "", 2)):
        page = Page("korean_portal", lang="ko")
        inner = child(page, "PostView", p(page.yes()) + p(page.yes()) + p("블로그 본문 문단입니다. " * 10), delay=delay)
        chrome = "<div id='gnb'><a href='/'>블로그 홈</a> <a href='/'>이웃 목록</a></div>"
        page.done(doc(chrome + frame(origin + inner, "id='mainFrame'"), lang="ko", title="블로그"),
                  needs_browser=True, notes=note)
    page = Page("korean_portal", lang="ko")
    outer = child(page, "ArticleRead", p(page.yes()) + p("카페 게시글의 본문 문단입니다. " * 10))
    code = f"setTimeout(function(){{document.getElementById('cafe_main').src={js(outer)}}},500);"
    page.done(doc("<iframe id='cafe_main' width='800' height='600'></iframe>" + script(code), lang="ko"),
              needs_browser=True, notes="cafe frame whose src is set by script")
    page = Page("korean_portal", lang="ko")
    body = (f"<div id='header'>뉴스 홈</div><div id='dic_area'>{page.yes()}<br><br>{'기사 본문입니다. ' * 20}<br>{page.yes()}</div>"
            f"<div class='ranking' style='display:none'>{p(page.no())}</div>")
    page.done(doc(body, lang="ko", title="기사"), notes="news body separated by <br>")
    page = Page("korean_portal", lang="ko")
    rows = "".join(f"<tr><td>{n}</td><td><a href='#'>공지 {n}</a></td></tr>" for n in range(20))
    page.done(doc(f"<table width='100%'><tr><td><table>{rows}</table></td><td><div>{p(page.yes())}{p('공공기관 게시글 본문입니다. ' * 8)}</div></td></tr></table>",
                  lang="ko", title="게시판"), notes="nested layout tables")


def print_only():
    for head, note in (("<style>.p{display:none}@media print{.p{display:block}}</style>", "class shown only in print"),
                       ("<style media='print'>.q{display:none}</style><style>@media screen{.p{display:none}}</style>",
                        "screen media rule"),
                       ("<style>@media not print{.p{display:none}}</style>", "not print")):
        page = Page("print_only")
        body = article(p(page.yes()) + filler() + f"<div class='p'>{p(page.no())}</div>")
        page.done(doc(body, head=head), notes=note)


# ---- refusals -----------------------------------------------------------------------------

_CHALLENGE_WORDS = ("challenge", "human verification", "봇 확인", "차단", "CAPTCHA", "access-denied")


def refusals():
    challenges = [
        ("Just a moment...", "<div id='challenge-form'>{}</div><script src='/cdn-cgi/challenge-platform/x.js'></script>", {}),
        ("Verify you are human", "<main><p>Verify you are human. {}</p></main>", {}),
        ("Checking your browser", "<p>Checking your browser before accessing. Enable JavaScript and cookies. {}</p>", {}),
        ("Attention Required! | Cloudflare", "<div id='cf-chl-widget'>{}</div><div class='cf-turnstile'></div>", {}),
        ("Access Denied", "<h1>Access Denied</h1><p>You do not have permission. {}</p>", {"status": 403}),
    ]
    for title, body, route in challenges:
        page = Page("bot_challenge")
        words = _CHALLENGE_WORDS + (("HTTP 403",) if route else ())
        page.done(doc(body.format(page.no()), title=title), route=route, expect="refusal", refusal_any=words,
                  notes=title + "; must be reported, never solved")
    logins = [("Sign in", "en", ""), ("Log in", "en", ""), ("로그인", "ko", ""), ("Member Login", "en", "script"),
              ("Login required", "en", "redirect")]
    for title, lang, how in logins:
        page = Page("login", lang=lang)
        form = (f"<h1>{title}</h1><p>{page.no()}</p><form method='post'><input name='id'>"
                "<input type='password' name='pw'><button>OK</button></form>")
        words = ("login", "로그인")
        if how == "redirect":
            url = page.add("signin", doc(form, title="Sign in", lang=lang))
            page.done("", route={"status": 302, "headers": {"Location": url}}, expect="refusal", refusal_any=words,
                      notes="redirects to a sign-in page")
            continue
        if how == "script":
            code = f"document.body.innerHTML={js(form)};"
            page.done(doc(script(code), title=title, lang=lang), expect="refusal", needs_browser=True,
                      refusal_any=words, notes="form drawn by script")
            continue
        page.done(doc(form, title=title, lang=lang), expect="refusal", refusal_any=words, notes="password form")
    page = Page("login")
    body = article(p(page.yes()) + filler(8), extra="<form><input type='password'></form>")
    page.done(doc(body, title="How to log in safely"), notes="an article about logins is not a login wall")
    for path_note, extra in (("plain", {}), ("app shell", {}), ("query", {})):
        page = Page("robots")
        inner = article(p(page.no()) + filler())
        page.path = f"/private{page.path}" + ("?print=1" if path_note == "query" else "")
        page.done(doc(inner), route=extra, expect="refusal", refusal_any=("robots",), notes=f"disallowed page, {path_note}")
    for origin, note in (("", "same origin"), ("{{B}}", "cross origin")):
        page = Page("robots")
        secret = "/private" + page.sub("child")
        ROUTES[secret] = Route(doc(p(page.no())))
        page.done(doc(article(p(page.yes()) + filler() + frame(origin + secret))), notes=f"disallowed frame, {note}")
    page = Page("robots")
    secret = "/private" + page.sub("data.json")
    ROUTES[secret] = Route(json.dumps({"items": [page.maybe_()]}), content_type="application/json")
    page.done(doc(article(p(page.yes()) + filler() + slot()) + script(fetch_into(secret))),
              notes="fetch of a disallowed path; whether subresources obey robots is recorded, not scored")


for _build in (static_articles, late_content, app_shells, scrolling, disclosure, frames, shadow, routing, overlays, tables,
               drawn, realtime, hostile_scripts, error_pages, encodings, malformed, right_to_left, korean_portal,
               print_only, refusals):
    _build()
