"""Choose a page's text on its tree. The density library only votes; nothing here writes Markdown.

Each run of inline text gets one rare character. The runs whose character survives in the library's plain text are
its vote. What to keep is then decided on the nodes themselves, so headings, dates, code, tables and links stay where
the author put them and no text has to be found again in someone else's output.
"""

from __future__ import annotations

import copy
import re
from collections import defaultdict
from dataclasses import dataclass
from urllib.parse import urlsplit

import trafilatura
from lxml import html as lxml_html

from .html_dom import (
    _DISCLOSURE_ATTRIBUTE, _REGION_PROSE, _SPACE, _carries_on, _drop, _heading_level, _prose_size, _text,
)
from .html_facts import _meta_values
from .html_visibility import (
    _HEADING_CHROME_ROLES, _body_identity_tokens, _body_restricted, _heading_node_visible, _recovery_restricted,
)

_INLINE = frozenset(
    "a abbr acronym area b bdi bdo big br button canvas cite code data del dfn em font i img input ins kbd label link map"
    " mark math meta meter noscript object output picture progress q rp rt ruby s samp script small span strike strong"
    " style sub sup svg template time tt u var video audio wbr".split())
_HEADINGS = frozenset("h1 h2 h3 h4 h5 h6".split())
_WHOLE = frozenset("table pre dl".split())                 # kept entirely once a part of it is chosen
_GROUPS = _WHOLE | {"ul", "ol", "details"}
_CARDS = frozenset("a article div dl li section".split())  # what a repeated entry of a list is made of
_UNSEEN_CLASSES = {"blind", "hidden", "is-hidden"}           # how publishers hide a heading from sighted readers
_MARK_START = 0x20000                                      # rare, printable: the library strips private-use characters
_CHROME_WORD = re.compile(
    r"(?<![a-z])(?:share|social|sns|related|recommend(?:ed|ations?)?|breadcrumbs?|paginat\w*|pager|comments?|cookies?"
    r"|newsletter|subscribe|sidebar|advert\w*|toolbar|print|login|menu|nav)(?![a-z]|\d{3})", re.I)
_COMMENT_WORD = re.compile(r"(?<![a-z])comments?(?![a-z]|\d{3})", re.I)
_SKIP_CLASSES = {
    "skip-link", "skip-links", "skip-nav", "skipnav", "skip-to-content", "skiplink", "skipmenu", "skip-menu",
    "a11y-skip", "accessibility-skip",
}
_SKIP_TEXT = re.compile(
    r"^(?:(?:본문|메뉴|주\s*메뉴|대\s*메뉴|서브\s*메뉴|메인\s*메뉴|하단|카피라이트|컨텐츠|콘텐츠|메인|푸터)(?:\s*내용|\s*영역)?(?:으로|로)?\s*(?:바로\s*)?가기|바로\s*가기\s*메뉴"
    r"|skip\s+to\s+(?:main\s+|the\s+|footer\s+)?(?:content|navigation|menu|footer)|skip\s+navigation|jump\s+to\s+content)$",
    re.I,
)
_MENU_TOKENS = {
    "gnb", "gnbwrap", "gnb-wrap", "gnb_wrap", "lnb", "snb", "mega-menu", "megamenu",
    "site-menu", "sitemenu", "allmenu", "all-menu", "all_menu", "mobile-menu", "mobile_menu",
    "sitemap", "breadcrumb", "breadcrumbs", "nav-menu", "top-menu", "main-menu", "main-nav",
    "mainnav", "topbar", "top-bar", "site-nav", "sitenav", "site-header", "site-footer",
}
_COOKIE = re.compile(
    r"(?:^|[-_\s])(?:cookie[-_]?(?:banner|notice|consent|bar|popup|modal|policy[-_]?banner|settings|preferences|dialog)"
    r"|cookiebanner|cookienotice|cookieconsent|cookiebot|cybotcookiebotdialog"
    r"|onetrust[-_]?(?:consent|banner|pc)|qc[-_]cmp2?|cc[-_](?:banner|window)"
    r"|gdpr[-_]?(?:banner|consent|modal|notice|bar)|consent[-_]?(?:banner|modal|popup|bar)"
    r"|privacy[-_]?(?:banner|consent|modal))(?:$|[-_\s])",
    re.I,
)
# A site's front page has no article to protect. Elsewhere a doubtful region stays unread on purpose.
FRONT_PAGE = re.compile(r"/?(?:(?:[a-z]{2}|main|home)/)?(?:(?:index|main|home|default)(?:\.\w{2,5})?)?/?", re.I)


@dataclass(slots=True)
class Selection:
    """The chosen part of a page, ready to be written."""
    content: lxml_html.HtmlElement
    wide: bool                # no single article could be told apart, so menus or lists may be mixed in
    voted: int                # runs the density library chose
    kept: int                 # runs in `content`
    total: int


@dataclass(slots=True)
class _Run:
    """One stretch of inline content directly inside `node`: from `node.text`, or from the tail of block `after`."""
    node: object
    after: object | None
    size: int = 0             # visible characters
    linked: int = 0           # of which inside links
    chrome: bool = False      # in a menu or a side box
    menu: bool = False        # in what the site itself marks as its menu, header or footer
    keep: bool = False


def _blocks(content) -> set:
    """Elements that start a new block: not inline, or inline around something that is not."""
    found = set()
    for node in reversed(list(content.iter())):
        if isinstance(node.tag, str) and (node.tag not in _INLINE or node in found):
            found.add(node)
            parent = node.getparent()
            if parent is not None and node is not content:
                found.add(parent)
    return found


def _runs(content, blocks) -> list[_Run]:
    found = []

    def count(run, text, linked):
        size = len(re.sub(r"\s+", "", text)) if text else 0
        run.size += size
        run.linked += size if linked else 0

    def inline(run, node, linked):
        if not isinstance(node.tag, str) or node.tag in {"script", "style", "noscript", "template"}:
            return
        linked = linked or node.tag == "a"
        count(run, node.text, linked)
        for child in node:
            inline(run, child, linked)
            count(run, child.tail, linked)

    def visit(node):
        # A link around whole blocks is a card: what it says is content, unlike a link inside a line.
        linked = False
        run = _Run(node, None)
        count(run, node.text, linked)
        for child in node:
            if child in blocks:
                if run.size:
                    found.append(run)
                visit(child)
                run = _Run(node, child)
            else:
                inline(run, child, linked)
            count(run, child.tail, linked)
        if run.size:
            found.append(run)

    visit(content)
    return found


def _vote(content, runs, url, **options) -> set[int]:
    """Indexes of the runs that the density library would keep."""
    twin = dict(zip(content.iter(), (work := copy.deepcopy(content)).iter(), strict=True))
    used = set("".join(work.itertext()))
    marks, point = {}, _MARK_START
    for index, run in enumerate(runs):
        while chr(point) in used:
            point += 1
        mark, point = chr(point), point + 1
        marks[mark] = index
        if run.after is None:
            node = twin[run.node]
            node.text = mark + (node.text or "")
        else:
            node = twin[run.after]
            node.tail = mark + (node.tail or "")
    page = lxml_html.Element("html")
    body = lxml_html.Element("body")
    page.append(body)
    work.tail = None
    body.append(work)
    text = trafilatura.extract(page, url=url, output_format="txt", include_links=False, include_tables=True,
                               include_comments=False, **options) or ""
    return {marks[char] for char in text if char in marks}


def _is_cookie_banner(node) -> bool:
    if node.tag not in {"div", "section", "aside", "form", "dialog"}:
        return False
    identity = f"{node.get('id', '')} {node.get('class', '')} {node.get('aria-label', '')}"
    if not identity.strip() or not _COOKIE.search(identity):
        return False
    if node.find(".//main") is not None or node.find(".//article") is not None:
        return False
    return _prose_size(node) < 1500


def _site_chrome(content) -> set:
    """Site menus and skip links, told by their own markup rather than by the text around them."""
    total, found = _prose_size(content), set()
    for node in content.iterdescendants():
        if not isinstance(node.tag, str):
            continue
        tag = node.tag
        if tag in {"nav", "footer"}:
            found.add(node)
            continue
        if tag == "a":
            href, label = node.get("href", "").strip(), _text(node)
            if (href == "#" and not label) or ("#" in href and _SKIP_TEXT.fullmatch(label)):
                found.add(node)
            continue
        if tag not in {"header", "div", "section", "aside", "ul", "ol", "dl", "p", "dialog"}:
            continue
        if node.find(".//main") is not None or node.find(".//article") is not None:
            continue
        identity, role = _body_identity_tokens(node), node.get("role", "").strip().lower()
        menu_role = role in {"navigation", "menu", "menubar", "contentinfo", "search", "dialog", "alertdialog"}
        if tag != "header" and not menu_role and not identity & (_SKIP_CLASSES | _MENU_TOKENS):
            continue        # measuring every box would cost more than the whole choice on a very large page
        size, linked = _prose_size(node), _prose_size(node, links=True)
        minor = total <= 0 or size < 0.4 * total
        if (
            (identity & _SKIP_CLASSES and size < 200 and linked < 400)
            or (tag == "header" and next(node.iterancestors("article"), None) is None
                and minor and not any(_prose_size(p) >= 80 for p in node.findall(".//p"))
                and (len(node.findall(".//a")) >= 4 or (size < 120 and linked >= 4 * max(1, size))))
            or (menu_role and size < 1500 and minor)
            or (identity & _MENU_TOKENS and size < 120
                and (linked > 4 * size or (minor and (linked > size or node.find(".//a") is not None))))
        ):
            found.add(node)
    return found


def _name(node) -> str:
    return f"{node.get('class') or ''} {node.get('id') or ''}"


def _totals(content, runs) -> dict:
    """Characters outside links under each node that holds text."""
    totals = defaultdict(int)
    for run in runs:
        for node in (run.node, *run.node.iterancestors()):
            totals[node] += run.size - run.linked
            if node is content:
                break
    return totals


def _mark_chrome(content, runs, totals) -> None:
    """Menus and side columns. A box that holds most of the page's words is its layout, whatever it is called."""
    chrome, known, half = _site_chrome(content), {}, totals[content] / 2
    comments = {node for node in totals if _COMMENT_WORD.search(_name(node))}
    if sum(totals[node] for node in comments if comments.isdisjoint(node.iterancestors())) < half:
        comments = set()        # else the page is a discussion, and the comments are what it says

    def inside(node):
        if node is None or node is content:
            return False
        if node not in known:
            named = (node.tag == "aside"
                     or node.tag not in {"main", "article"} and node not in comments and _CHROME_WORD.search(_name(node)))
            known[node] = node in chrome or bool(named) and totals.get(node, 0) < half or inside(node.getparent())
        return known[node]

    menus = {}

    def menu(node):
        if node is None or node is content:
            return False
        if node not in menus:
            menus[node] = node in chrome or menu(node.getparent())
        return menus[node]

    for run in runs:
        run.chrome, run.menu = inside(run.node), menu(run.node)


def _later_parts(runs, votes) -> set[int]:
    """The runs of further articles that carry on the chosen one."""
    parts = defaultdict(list)
    for index, run in enumerate(runs):
        article = next((node for node in (run.node, *run.node.iterancestors()) if node.tag == "article"), None)
        if article is not None and not run.chrome and 5 * run.linked <= 4 * run.size:
            parts[article].append(index)
    if all(votes.isdisjoint(indexes) for indexes in parts.values()):
        return set()
    return {index for article, indexes in parts.items()
            if votes.isdisjoint(indexes) and not _CHROME_WORD.search(_name(article)) and _carries_on(article)
            for index in indexes}


def _link_lists(content, runs) -> set:
    """Lists of nothing but links. They say little on a page that is not a listing itself."""
    members = defaultdict(list)
    for run in runs:
        for node in _ancestry(run.node, content):
            if node.tag in {"ul", "ol"}:
                members[node].append(run)
    return {node for node, inside in members.items()
            if len(inside) >= 4 and all(10 * run.linked >= 9 * run.size for run in inside)}


def _ancestry(node, content):
    while node is not None and node is not content:
        yield node
        node = node.getparent()


def _shape(node) -> set:
    return {child.tag for child in node if isinstance(child.tag, str)} | {
        grandchild.tag for child in node for grandchild in child if isinstance(grandchild.tag, str)}


def _alike(shape, other) -> bool:
    return 2 * len(shape & other) >= len(shape | other)


def _complete_cards(content, runs) -> None:
    """Repeated siblings built alike are one list. If a good part of it was chosen, every entry belongs to it."""
    members = defaultdict(list)
    for run in runs:
        for node in _ancestry(run.node, content):
            if node.tag in _CARDS:
                members[node].append(run)
    groups = defaultdict(list)
    for node in members:
        groups[node.getparent(), node.tag].append(node)
    for cards in groups.values():
        if len(cards) < 3:
            continue
        # A card is more than a line: it has parts, such as a title, a link, a date or a summary.
        chosen = [node for node in cards if any(run.keep for run in members[node]) and len(node)]
        if len(chosen) < 2 or 3 * len(chosen) < len(cards):
            continue
        shapes = [_shape(node) for node in chosen[:8]]
        for node in cards:
            if len(node) and any(_alike(_shape(node), shape) for shape in shapes):
                for run in members[node]:
                    run.keep = run.keep or not run.chrome


def _complete_opening(runs) -> None:
    """What stands between the main heading and the first chosen paragraph opens the story: standfirst, byline, date."""
    title = next((index for index, run in enumerate(runs) if run.node.tag == "h1" and not run.chrome), None)
    if title is None:
        return
    first = next((index for index, run in enumerate(runs)
                  if index > title and run.keep and run.size >= 80 and run.node.tag not in _HEADINGS), None)
    if first is None:
        return
    between = [run for run in runs[title:first] if not run.chrome and 2 * run.linked <= run.size]
    if sum(run.size for run in between) <= 800:
        for run in (runs[title], *between):
            run.keep = True


def _complete(content, runs) -> None:
    """Keep what belongs to the chosen text: its cards, opening, gaps, headings, and whole tables, lists and code."""
    _complete_cards(content, runs)
    _complete_opening(runs)
    chosen = [index for index, run in enumerate(runs) if run.keep]
    if not chosen:
        return
    for run in runs[chosen[0]:chosen[-1]]:
        if not run.keep and not run.chrome and (
                run.node.tag in _HEADINGS or run.linked < 0.6 * run.size
                or any(parent.tag in _WHOLE for parent in _ancestry(run.node, content))):
            run.keep = True
    groups = defaultdict(list)
    for run in runs:
        for node in _ancestry(run.node, content):
            if node.tag in _GROUPS and (node.tag != "details" or _DISCLOSURE_ATTRIBUTE in node.attrib):
                groups[node].append(run)
    for node, members in groups.items():
        kept = sum(run.keep for run in members)
        if kept and (node.tag in _WHOLE or node.tag == "details" or 2 * kept >= len(members)):
            for run in members:
                run.keep = True
    # A heading stands for what follows it, up to the next heading of the same or a higher level.
    below = [False] * 7
    for run in reversed(runs):
        level = _heading_level(run.node, run.node.tag)
        if level:
            run.keep = run.keep or (any(below[level:]) and not run.chrome)
            below[level:] = [False] * (7 - level)
            below[level - 1] = below[level - 1] or run.keep
        elif run.keep:
            below[6] = True


def _unseen(node, content) -> bool:
    """Marked as something a sighted reader does not get. A responsive "hidden md:block" is shown on some screens."""
    classes = set(node.get("class", "").split())
    if not any(":" in name for name in classes) and (_UNSEEN_CLASSES & classes or _recovery_restricted(node)):
        return True
    return any(part.get("aria-hidden", "").strip().lower() == "true"
               or _HEADING_CHROME_ROLES.intersection(part.get("role", "").lower().split())
               for part in _ancestry(node, content) if part.tag != "body")


def _settle_headings(content, runs) -> None:
    """A declared heading gets its tag. One in a menu, a side box or a part the reader does not see is plain text."""
    for run in runs:
        node = run.node
        if not run.keep or not (level := _heading_level(node, node.tag)):
            continue
        side = run.chrome or _unseen(node, content)
        if side or node.tag not in _HEADINGS:
            node.tag = "p" if side else f"h{level}"
            node.attrib.pop("role", None)


def _prune(content, runs, blocks) -> None:
    for run in runs:
        if run.keep:
            continue
        if run.after is None:
            run.node.text = None
            children = list(run.node)
        else:
            run.after.tail = None
            children = list(run.after.itersiblings())
        for child in children:
            if child in blocks:
                break
            child.tail = None
            run.node.remove(child)
    # A list item, cell or heading that lost its text must not stay behind as an empty bullet or box.
    for node in reversed(list(content.iterdescendants())):
        if (isinstance(node.tag, str) and node.getparent() is not None
                and node.tag not in {"br", "hr", "img", "td", "th", "col", "colgroup"}
                and not len(node) and not (node.text or "").strip() and "id" not in node.attrib):
            _drop(node)
    for table in list(content.iter("table")):
        if not _text(table) and table.find(".//img") is None:
            _drop(table)


def _headline(root, title: str, content) -> str:
    """The page's own headline when the chosen text lacks it, checked against the document title."""
    document_title = _SPACE.sub(" ", " ".join(root.xpath("/html/head/title/text()"))).strip()
    if not document_title or not title:
        return ""
    sites = {value.casefold() for _, value in _meta_values(root, {"og:site_name", "application-name"})}
    have = re.sub(r"\W+", "", content.text_content()).casefold()
    for heading in root.xpath("//body//h1|//body//h2|//body//h3")[:60]:
        text = _text(heading)
        plain = re.sub(r"\W+", "", text).casefold()
        if (6 <= len(plain) and len(text) <= 300 and text.casefold() not in sites
                and (document_title.startswith(text) or document_title.endswith(text))
                and _heading_node_visible(heading) and all(map(_heading_node_visible, heading.iterancestors()))
                and not any(_body_restricted(node, authored=False) for node in (heading, *heading.iterancestors()))):
            return "" if plain in have else text
    return ""


def select_text(content, url: str, *, root, title: str, whole_page: bool = False, arranged: bool = False,
                settled: bool = False) -> Selection:
    """Prune `content` in place to the page's text. `settled` pages (landing records) are never widened."""
    for node in [node for node in content.iterdescendants() if isinstance(node.tag, str)]:
        if _is_cookie_banner(node):
            _drop(node)      # before the vote: a consent box is never the text, even when it is all there is
    blocks = _blocks(content)
    runs = _runs(content, blocks)
    if not runs:
        return Selection(content, False, 0, 0, 0)
    totals = _totals(content, runs)
    _mark_chrome(content, runs, totals)
    prose = totals[content]

    def enough(indexes):
        size = sum(runs[index].size - runs[index].linked for index in indexes)
        # A story of ordinary length explains a low share: the rest is comments, teasers and menus.
        # A page laid out with tables has no markup that tells a story from the rest: expect nearly all of it.
        return 5 * size >= 4 * prose if arranged else 2 * size >= prose or (size >= 1500 and 8 * size >= prose)

    votes = _vote(content, runs, url)
    votes |= _later_parts(runs, votes)
    if votes and all(runs[index].chrome for index in votes):
        # Only side boxes were chosen. What the page itself says stands beside them.
        votes |= {index for index, run in enumerate(runs)
                  if not run.chrome and (10 * run.linked < 9 * run.size or run.node.tag in _HEADINGS)}
    wide = listing = False
    if not settled:
        size = sum(runs[index].size for index in votes)
        linked = _prose_size(content, links=True)
        paragraphs = sum(runs[index].size for index in votes if runs[index].size - runs[index].linked >= 80)
        # A front page or listing says most of what it says inside links. It has no story to protect.
        listing = (whole_page or (FRONT_PAGE.fullmatch(urlsplit(url).path) is not None
                                  and linked >= max(600, 1.5 * size))
                   or size < 1500 and linked >= max(300, 3 * size)
                   and (paragraphs < 300 or (content.tag == "body" and linked >= 30 * size)))
        small = prose < (_REGION_PROSE / 2 if arranged else 2 * _REGION_PROSE)
        if listing or not (small or enough(votes)):
            wider = set() if listing else _vote(content, runs, url, favor_recall=True)
            if not listing and enough(wider):
                votes = wider
            else:
                lists = set() if listing else _link_lists(content, runs)
                everything = {index for index, run in enumerate(runs)
                              if not run.chrome and lists.isdisjoint(_ancestry(run.node, content))}
                if sum(runs[index].size for index in everything) >= 1.2 * size:
                    votes = everything
            wide = True
    for index in votes:
        # A voted line of links in a menu or side box is still a menu, unless the page is a list of links itself.
        run = runs[index]
        run.keep = 5 * run.linked <= 4 * run.size or not (run.menu or run.chrome and not listing)
    _complete(content, runs)
    _settle_headings(content, runs)
    _prune(content, runs, blocks)
    if not settled and (headline := _headline(root, title, content)):
        heading = lxml_html.Element("h1")
        heading.text = headline
        heading.tail, content.text = content.text, None
        content.insert(0, heading)
    return Selection(content, wide, len(votes), sum(run.keep for run in runs), len(runs))
