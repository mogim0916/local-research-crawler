"""Flatten a rendered page (DOM, open shadow roots, captured frames) into one plain HTML document.

Pure function, no I/O. The result goes to the ordinary extractor, so headings, tables, lists, links,
code and ``lang`` stay, hidden content stays hidden, and text is never rewritten. Page content is
untrusted: every walk is iterative and bounded, and a reached limit is reported in ``removed`` under
a ``limit_`` key rather than silently returning part of a page.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from urllib.parse import urljoin, urlsplit, urlunsplit

from lxml import etree, html as lxml_html

from .render_contract import FRAME_ATTRIBUTE, CapturedFrame, FlattenedHtml

__all__ = ["flatten_rendered_html"]

MAX_INPUT_CHARS = 20 * 1024 * 1024      # main document and all frames together
MAX_OUTPUT_BYTES = 10 * 1024 * 1024
MAX_NODES = 200_000
MAX_DEPTH = 200                         # the extractor's parser stops at 256
MAX_FRAMES = 100
MAX_FRAME_DEPTH = 16

_SOURCE_ATTRIBUTE = "data-lrc-source"
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_TAG_NAME = re.compile(r"[A-Za-z][^\s/<>\"'=\x00]*\Z")
_ATTR_NAME = re.compile(r"[^\s/<>\"'=\x00]+\Z")
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
         "track", "wbr", "frame"}
_RAW_TEXT = {"script", "style"}
_INLINE = {"a", "abbr", "b", "bdi", "bdo", "br", "cite", "code", "data", "dfn", "em", "i", "kbd", "mark", "q",
           "s", "samp", "small", "span", "strong", "sub", "sup", "time", "u", "var", "font", "label"}
# Unwrapping one of these would turn something invisible into visible text.
_NEVER_UNWRAP = {"script", "style", "template", "noscript"}
_HIDING_CLASSES = {"hidden", "is-hidden", "d-none", "visually-hidden", "sr-only", "collapsed"}
_HIDING_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)|opacity\s*:\s*0(?![.\d])"
                           r"|content-visibility\s*:\s*hidden|blur\(", re.I)
_URL_ATTRIBUTES = ("href", "src", "poster", "cite", "action", "data-src", "data-original", "longdesc")


def _new(tag: str):
    return lxml_html.Element(tag)


def _last_child(node):
    return next(node.iterchildren(reversed=True), None)   # len() and index() are linear in lxml


def _append_text(parent, pieces: list[str]) -> None:
    """Flush collected text at the end of parent (once, so repeated pieces stay linear)."""
    if not pieces:
        return
    text = "".join(pieces)
    pieces.clear()
    last = _last_child(parent)
    if last is None:
        parent.text = (parent.text or "") + text
    else:
        last.tail = (last.tail or "") + text


def _hides(node) -> bool:
    attrib = node.attrib
    return bool("hidden" in attrib or "inert" in attrib
                or attrib.get("aria-hidden", "").strip().lower() == "true"
                or _HIDING_STYLE.search(attrib.get("style", ""))
                or _HIDING_CLASSES.intersection(attrib.get("class", "").lower().split()))


_MARKUP = re.compile(
    r"<!--.*?(?:-->|\Z)"
    r"|<(?P<raw>script|style|textarea|title|xmp)(?=[\s/>]).*?(?:</(?P=raw)\s*>|\Z)"
    r"|<(?P<end>/?)(?P<name>[A-Za-z][^\s/<>]*)(?P<attrs>(?:\"[^\"]*\"|'[^']*'|=\s*(?=[\"'])|[^<>\"'=]|=)*)>",
    re.S | re.I)
_REPEATABLE = {"p", "li", "tr", "td", "th", "dt", "dd", "option"}
_HIDING_MARKUP = re.compile(r"(?<![\w-])(?:hidden|inert)(?![\w-])|display\s*:\s*none|visibility\s*:\s*hidden", re.I)


def _cap_nesting(text: str) -> str:
    """Drop tags nested past MAX_DEPTH (keeping their text) and unmatched end tags, in one pass.

    Only used on documents past the parser's own limits: libxml2 is quadratic on stray end tags
    under a very deep stack.
    """
    parts: list[str] = []
    stack: list[tuple[str, bool]] = []  # (name, tag was kept)
    open_names: Counter[str] = Counter()
    position, hiding = 0, 0   # hiding: stack length at which a dropped hidden subtree began
    for match in _MARKUP.finditer(text):
        if not hiding:
            parts.append(text[position:match.start()])
        position = match.end()
        name = (match["name"] or "").lower()
        if not name:
            if not hiding:
                parts.append(match[0])
        elif match["end"]:
            if not open_names[name]:
                continue
            while stack:
                closed, kept = stack.pop()
                open_names[closed] -= 1
                if closed == name:
                    break
            if hiding and len(stack) < hiding:
                hiding = 0
            elif kept and not hiding:
                parts.append(match[0])
        elif name in _VOID or match["attrs"].endswith("/"):
            if not hiding and len(stack) < MAX_DEPTH:
                parts.append(match[0])
        else:
            if name in _REPEATABLE and stack and stack[-1][0] == name:
                stack.pop()
                open_names[name] -= 1
            kept = not hiding and len(stack) < MAX_DEPTH
            if kept:
                parts.append(match[0])
            elif not hiding and (name in _NEVER_UNWRAP or _HIDING_MARKUP.search(match["attrs"])):
                hiding = len(stack) + 1
            elif not hiding:
                parts.append(" ")
            stack.append((name, kept))
            open_names[name] += 1
    if not hiding:
        parts.append(text[position:])
    return "".join(parts)


def _lxml_parse(data: bytes, *, huge: bool):
    parser = lxml_html.HTMLParser(encoding="utf-8", no_network=True, recover=True,
                                  remove_comments=True, remove_pis=True, huge_tree=huge)
    try:
        return lxml_html.document_fromstring(data, parser=parser), parser.error_log
    except (etree.LxmlError, ValueError, TypeError):
        return None, parser.error_log


def _parse(text: str, removed: Counter):
    text = _CONTROL.sub("", text)
    if not text.strip():
        return None
    data = text.encode("utf-8", "replace")
    root, errors = _lxml_parse(data, huge=False)
    # The default parser silently drops everything past depth 256 or 10 MB of text. Only then is
    # the unlimited parser used, on input whose nesting has been capped first.
    if any("Excessive depth" in e.message or "huge" in e.message.lower() for e in errors):
        capped = _cap_nesting(text)
        if len(capped) != len(text):
            removed["limit_depth"] = 1
        root, _ = _lxml_parse(capped.encode("utf-8", "replace"), huge=True)
    return root


def _expand_holders(items: list) -> list:
    """Content forwarded by an outer slot counts as the inner host's own children."""
    result, queue = [], items[::-1]
    while queue:
        item = queue.pop()
        if isinstance(item, str) or item.tag != "lrc-slot":
            result.append(item)
            continue
        inner: list = [item.text] if item.text else []
        for child in list(item):
            tail, child.tail = child.tail, None
            item.remove(child)
            inner.append(child)
            if tail:
                inner.append(tail)
        queue.extend(inner[::-1])
    return result


class _Flattener:
    def __init__(self, frames: Sequence[CapturedFrame], url: str):
        self.removed: Counter[str] = Counter()
        self.url = url if isinstance(url, str) else ""
        self.nodes = 0
        self.frames_inlined = 0
        self.shadow_roots = 0
        self.hints: dict = {}              # frame container -> identity of the replaced element
        self.frames: dict[int, CapturedFrame] = {}
        for frame in frames:
            if not isinstance(frame, CapturedFrame) or type(frame.index) is not int:
                self.removed["frame_invalid"] += 1
            elif frame.index in self.frames:
                self.removed["frame_duplicate"] += 1
            elif len(self.frames) >= MAX_FRAMES:
                self.removed["limit_frames"] += 1
            else:
                self.frames[frame.index] = frame
        self.used: set[int] = set()
        self.input_left = MAX_INPUT_CHARS

    def clip(self, text: str) -> str:
        if len(text) > self.input_left:
            self.removed["limit_input"] += 1
            text = text[:self.input_left]
        self.input_left -= len(text)
        return text

    # ---- bounding -------------------------------------------------------------------------
    def bounded_copy(self, root):
        """Copy the tree, unwrapping elements past the depth or node budget (their text is kept)."""
        result = _new("html")
        for name, value in root.attrib.items():
            self.set_attribute(result, name, value)
        pending: list[str] = [root.text or ""]
        current = result                      # where the pending text belongs

        def add(destination, text: str) -> None:
            nonlocal current
            if destination is not current:
                _append_text(current, pending)
                current = destination
            pending.append(text)

        # lxml walks to the nearest wrapped ancestor when a wrapper is freed, which is quadratic on a
        # very deep tree. Holding every source node (freed deepest first) keeps that walk one step.
        alive = [root]
        # (source children, destination, destination depth, text following this entry)
        stack = [(root.iterchildren(), result, 1, "")]
        while stack:
            children, destination, depth, after = stack[-1]
            node = next(children, None)
            if node is None:
                stack.pop()
                if stack:
                    add(stack[-1][1], after)
                continue
            alive.append(node)
            if not isinstance(node.tag, str):
                add(destination, node.tail or "")
                continue
            over_depth, over_nodes = depth >= MAX_DEPTH, self.nodes >= MAX_NODES
            unwrap = over_depth or over_nodes or not _TAG_NAME.match(node.tag)
            if over_depth or over_nodes:
                self.removed["limit_depth" if over_depth else "limit_nodes"] = 1
                if node.tag in _NEVER_UNWRAP or _hides(node):
                    add(destination, node.tail or "")
                    continue
            if unwrap:
                space = "" if node.tag in _INLINE else " "
                add(destination, space + (node.text or ""))
                stack.append((node.iterchildren(), destination, depth, space + (node.tail or "")))
                continue
            _append_text(current, pending)
            try:
                copied = etree.SubElement(destination, node.tag)
            except ValueError:
                copied = etree.SubElement(destination, "span")
            self.nodes += 1
            for name, value in node.attrib.items():
                self.set_attribute(copied, name, value)
            current = copied
            pending.append(node.text or "")
            stack.append((node.iterchildren(), copied, depth + 1, node.tail or ""))
        _append_text(current, pending)
        return result

    @staticmethod
    def set_attribute(node, name, value) -> None:
        if name.startswith("data-lrc-") and name != FRAME_ATTRIBUTE:
            return  # only this module may claim a source URL
        try:
            node.set(name, value)
        except ValueError:
            pass  # a name XML cannot hold carries no readable content

    def load(self, text: str):
        root = _parse(self.clip(text), self.removed)
        if root is None:
            return None
        return self.bounded_copy(root)

    # ---- stylesheet visibility ------------------------------------------------------------
    def apply_styles(self, scope) -> bool:
        """Blank what this scope's own stylesheet hides; False when that cannot be decided."""
        from .visual_source import VisualUnavailable, _static_hidden_html_nodes

        if next(scope.iter("style"), None) is None:
            return True
        try:
            hidden = _static_hidden_html_nodes(scope)
        except (VisualUnavailable, etree.LxmlError, ValueError):
            return False
        stack = [scope]
        while stack:
            node = stack.pop()
            if node.tag == "template":
                continue  # a shadow tree has its own scope
            if node in hidden:
                if node.tag in {"html", "body"}:
                    node.set("hidden", "")
                else:
                    node.clear(keep_tail=True)
                    node.set("hidden", "")
                    continue
            stack.extend(node.iterchildren(tag=etree.Element))
        return True

    @staticmethod
    def strip_code(scope) -> None:
        """Remove styles and scripts of one scope, leaving nested templates for their own pass."""
        stack = [scope]
        while stack:
            node = stack.pop()
            for child in list(node.iterchildren(tag=etree.Element)):
                if child.tag in {"style", "script"} or (
                        child.tag == "link" and "stylesheet" in child.get("rel", "").lower()):
                    child.clear(keep_tail=True)
                    child.tag = "span"
                elif child.tag != "template":
                    stack.append(child)

    # ---- shadow DOM -----------------------------------------------------------------------
    def compose_shadows(self, root) -> None:
        stack = [root]
        while stack:
            node = stack.pop()
            if node.tag == "template":
                continue
            if node.tag not in {"html", "head"}:
                template = next((child for child in node.iterchildren("template")
                                 if child.get("shadowrootmode", "").strip().lower() == "open"), None)
                if template is not None:
                    self.compose(node, template)
            stack.extend(reversed(list(node.iterchildren(tag=etree.Element))))

    def compose(self, host, template) -> None:
        self.shadow_roots += 1
        scope = _new("div")
        scope.text = template.text
        for child in list(template):
            scope.append(child)
        # The template's tail is a light-DOM text child of the host.
        light: list = [host.text] if host.text else []
        for child in list(host):
            tail, child.tail = child.tail, None
            host.remove(child)
            if child is not template:
                light.append(child)
            if tail:
                light.append(tail)
        template.tail = None
        host.text = None
        light = _expand_holders(light)

        if not self.apply_styles(scope):
            self.removed["limit_style_unchecked"] += 1
            scope = _new("div")
        self.strip_code(scope)

        slots, stack = [], [scope]
        while stack:
            node = stack.pop()
            if node.tag == "slot":
                slots.append(node)
            if node.tag != "template":
                stack.extend(reversed(list(node.iterchildren(tag=etree.Element))))
        assigned: dict[str, list] = {}
        for item in light:
            name = "" if isinstance(item, str) else item.get("slot", "")
            assigned.setdefault(name, []).append(item)
        claimed: dict = {}
        for slot in slots:  # the first slot of a name in tree order receives its nodes
            name = slot.get("name", "")
            items = assigned.get(name)
            if items and not (name == "" and all(isinstance(i, str) and not i.strip() for i in items)):
                claimed[slot] = assigned.pop(name)
        # Innermost first, so a slot inside another slot's fallback is settled before its parent.
        for slot in reversed(slots):
            self.fill(slot, claimed.get(slot))
        for items in assigned.values():
            if any(not isinstance(i, str) or i.strip() for i in items):
                self.removed["unslotted"] += 1  # not rendered by the browser either

        host.text = scope.text
        for child in list(scope):
            host.append(child)

    @staticmethod
    def fill(slot, items) -> None:
        """Replace a slot by its assigned nodes, or by its fallback content."""
        parent = slot.getparent()
        if parent is None:
            return
        if items is None:
            items = [slot.text] if slot.text else []
            for child in list(slot):
                tail, child.tail = child.tail, None
                items.append(child)
                if tail:
                    items.append(tail)
        holder = _new("span")
        pending: list[str] = []
        for item in items:
            if isinstance(item, str):
                pending.append(item)
            else:
                _append_text(holder, pending)
                holder.append(item)
        _append_text(holder, pending)
        forwarded = slot.get("slot")
        wrap = _hides(slot) or slot.get("lang") or (forwarded is not None and bool(holder.text))
        if forwarded is not None and not wrap:
            for child in holder.iterchildren(tag=etree.Element):
                child.set("slot", forwarded)
        # Put a marked holder in place, then dissolve it unless its attributes must stay.
        for name in ("hidden", "style", "class", "aria-hidden", "inert", "lang", "slot"):
            if wrap and name in slot.attrib:
                holder.set(name, slot.get(name))
        holder.tail, slot.tail = slot.tail, None
        slot.addprevious(holder)
        parent.remove(slot)
        if not wrap:
            holder.tag = "lrc-slot"

    # ---- frames ---------------------------------------------------------------------------
    def document(self, text: str, base: str, parent: int | None, level: int):
        """One document with shadow roots composed and its own frames inlined."""
        root = self.load(text)
        if root is None:
            return None
        composed = level > 0 or bool(self.frames) or any(
            t.get("shadowrootmode") for t in root.iter("template"))
        if composed:
            # Flattening merges scopes, so each stylesheet must be applied before its scope is lost.
            if self.apply_styles(root):
                self.strip_code_styles(root)
            elif level > 0:
                self.removed["limit_style_unchecked"] += 1
                return None
        self.compose_shadows(root)
        etree.strip_tags(root, "lrc-slot")
        self.inline_frames(root, base, parent, level)
        return root

    @staticmethod
    def strip_code_styles(root) -> None:
        for style in list(root.iter("style")):
            if not any(node.tag == "template" for node in style.iterancestors()):
                style.clear(keep_tail=True)
                style.tag = "span"

    def inline_frames(self, root, base: str, parent: int | None, level: int) -> None:
        marked, stack = [], [root]
        while stack:
            node = stack.pop()
            if node.tag in {"iframe", "frame"} and FRAME_ATTRIBUTE in node.attrib:
                marked.append(node)
            if node.tag != "template":
                stack.extend(reversed(list(node.iterchildren(tag=etree.Element))))
        for element in marked:
            raw = element.attrib.pop(FRAME_ATTRIBUTE).strip()
            index = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 10 else None
            frame = self.frames.get(index)
            if frame is None or frame.parent != parent:
                self.removed["frame_missing"] += 1
                continue
            if index in self.used:
                self.removed["frame_duplicate"] += 1
                continue
            self.used.add(index)
            if level >= MAX_FRAME_DEPTH:
                self.removed["limit_frame_depth"] += 1
                continue
            container = self.frame_container(frame, base, level)
            if container is None:
                self.removed["frame_unreadable"] += 1
                continue
            for name in ("hidden", "style", "aria-hidden", "inert"):
                if name in element.attrib:
                    container.set(name, element.get(name))
            self.hints[container] = (element.get("id", ""), element.get("class", ""),
                                     element.get("title", ""))
            container.tail, element.tail = element.tail, None
            for ancestor in element.iterancestors("p"):
                ancestor.tag = "div"  # a block inside <p> would be re-parsed out of place
            element.addprevious(container)
            element.getparent().remove(element)
            self.frames_inlined += 1

    def frame_container(self, frame: CapturedFrame, parent_base: str, level: int):
        url = frame.url if isinstance(frame.url, str) else ""
        base = url if url.lower().startswith(("http://", "https://")) else parent_base
        if not isinstance(frame.html, str):
            return None
        root = self.document(frame.html, base, frame.index, level + 1)
        if root is None:
            return None
        href = next((b.get("href") for b in root.iter("base") if b.get("href")), None)
        resolved_base = _join(base, href) if href else base
        body = root.find("body")
        frameset = root.find("frameset")
        if body is None and frameset is not None:
            body = self.frameset_body(frameset)
        container = _new("div")
        container.set(_SOURCE_ATTRIBUTE, _public_url(base))
        if lang := root.get("lang"):
            container.set("lang", lang)
        for node in (root, body):
            if node is not None and _hides(node):
                container.set("hidden", "")
        if body is not None:
            self.strip_code(body)
            self.resolve(body, resolved_base)
            container.text = body.text
            for child in list(body):
                container.append(child)
        return container

    def resolve(self, body, base: str) -> None:
        """Make links absolute against this frame, leaving already inlined inner frames alone."""
        stack = [body]
        while stack:
            node = stack.pop()
            if _SOURCE_ATTRIBUTE in node.attrib:
                continue
            for name in _URL_ATTRIBUTES:
                if value := node.get(name):
                    node.set(name, _join(base, value))
            if srcset := node.get("srcset"):
                parts = []
                for candidate in srcset.split(", "):
                    pieces = candidate.split()
                    if pieces:
                        pieces[0] = _join(base, pieces[0])
                        parts.append(" ".join(pieces))
                node.set("srcset", ", ".join(parts))
            stack.extend(node.iterchildren(tag=etree.Element))

    @staticmethod
    def frameset_body(frameset):
        """Turn a frameset into a body holding the inlined frames in document order."""
        body = _new("body")
        containers = [n for n in frameset.iter("div") if n.get(_SOURCE_ATTRIBUTE) is not None
                      and not any(a.get(_SOURCE_ATTRIBUTE) is not None for a in n.iterancestors())]
        for node in containers or list(frameset.iter("noframes")):
            node.tail = None
            body.append(node)
            if node.tag == "noframes":
                node.tag = "div"
        parent = frameset.getparent()
        frameset.addprevious(body)
        parent.remove(frameset)
        return body


def _join(base: str, value: str) -> str:
    try:
        joined = urljoin(base, value.strip())
        return joined if urlsplit(joined).scheme in {"http", "https"} else value
    except ValueError:
        return value


def _public_url(url: str) -> str:
    """The frame's address without any user name or password."""
    try:
        parts = urlsplit(url)
        return urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2]))[:4096]
    except ValueError:
        return ""


# ---- overlays ---------------------------------------------------------------------------------
_OVERLAY_TAGS_KEPT = {"html", "head", "body", "main", "article", "table", "thead", "tbody", "tr", "td", "th",
                      "pre", "code", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "a", "p",
                      "script", "style", "template", "meta", "link", "title"}
_OVERLAY_MAX_CHARS = 4000
_COOKIE_TERM = re.compile(r"cookie|쿠키|クッキー|témoins de connexion|galletas", re.I)
_CONSENT_ACTION = re.compile(
    r"accept|agree|allow|reject|decline|got it|preferences|동의|허용|수락|거부|설정|확인|同意|許可|拒否|承諾|承認"
    r"|akzeptier|zustimm|ablehn|einverstanden|j['’]accepte|accepter|refuser|tout refuser|aceptar|rechazar|acepto", re.I)
_NEWSLETTER_TERM = re.compile(
    r"newsletter|subscribe|sign up for|구독|뉴스레터|ニュースレター|メルマガ|メールマガジン|abonnier|abonnez|s['’]abonner"
    r"|suscr[íi]b|bolet[íi]n", re.I)
_APP_TERM = re.compile(
    r"open in (?:the )?app|get (?:the|our) app|download (?:the|our) app|install (?:the|our) app|use the app"
    r"|앱에서|앱으로 (?:보기|열기)|앱 ?설치|앱 ?다운|アプリで|アプリを|in der app|app (?:öffnen|herunterladen)"
    r"|(?:ouvrir|voir) dans l['’]appli|télécharger l['’]appli|(?:abrir|ver) en la app|descarga(?:r)? la app", re.I)
_COOKIE_IDENTITY = re.compile(
    r"onetrust|cookiebot|usercentrics|didomi|qc-cmp|sp-message|truste-consent|cc-window|cookielaw|cookie-?law"
    r"|(?:cookie|consent|gdpr|ccpa)s?-?(?:banner|notice|consent|popup|modal|bar|wall|dialog|overlay|box|layer)"
    r"|cmp-(?:container|banner|popup)")
_CHAT_IDENTITY = re.compile(
    r"(?:^| )(?:intercom-(?:container|frame|lightweight|launcher|app)|drift-(?:widget|frame)|tawk-|zopim"
    r"|zendesk-(?:widget|chat)|crisp-client|chat-widget|chat-launcher|livechat-widget|chat-bubble"
    r"|ch-plugin|hubspot-messages|fb-customerchat|kakao-talk-channel-chat)")
_NEWSLETTER_IDENTITY = re.compile(
    r"(?:newsletter|subscribe|subscription)-?(?:popup|modal|overlay|dialog)"
    r"|(?:popup|modal|overlay)-(?:newsletter|subscribe)")
_APP_IDENTITY = re.compile(r"smartbanner|smart-app-banner|app-(?:install|download)-?(?:banner|popup|modal|bar)"
                           r"(?![a-z])|app-banner(?![a-z])|open-in-app(?![a-z])")
_FIXED = re.compile(r"(?:^|;)\s*position\s*:\s*(?:-webkit-)?(?:fixed|sticky)\b", re.I)


def _identity(node, hint) -> str:
    """id, class and similar names as lower-case dash words; state classes (has-, no-) do not count."""
    values = [node.get("id", ""), node.get("class", ""), *(hint or ())]
    words = []
    for value in values:
        for word in value[:500].split():
            word = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", word).lower().replace("_", "-")
            if not word.startswith(("has-", "with-", "no-", "is-", "js-has-")):
                words.append(word)
    return " ".join(words)


def _overlay_kind(node, identity: str, text: str) -> str | None:
    role = node.get("role", "").strip().lower()
    floating = (node.tag == "dialog" or role in {"dialog", "alertdialog"}
                or node.get("aria-modal", "").lower() == "true" or bool(_FIXED.search(node.get("style", ""))))
    if _CHAT_IDENTITY.search(identity) and len(text) <= 1500:
        return "chat_widget"
    cookie_name = bool(_COOKIE_IDENTITY.search(identity))
    if cookie_name or floating:
        about_cookies = bool(_COOKIE_TERM.search(text))
        action = bool(_CONSENT_ACTION.search(text))
        # A named consent container may be empty (its text lives in a cross-origin frame).
        if (about_cookies and action) or (cookie_name and (not text.strip() or (floating and about_cookies))):
            return "cookie_banner"
    if _NEWSLETTER_IDENTITY.search(identity) or (
            floating and len(text) <= 1500 and _NEWSLETTER_TERM.search(text)
            and next(node.iter("input", "button", "form"), None) is not None):
        return "newsletter_modal"
    if (floating or _APP_IDENTITY.search(identity)) and len(text) <= 800 and (
            _APP_TERM.search(text) or _APP_IDENTITY.search(identity)):
        return "app_install"
    return None


def _remove_overlays(root, hints: dict, removed: Counter) -> None:
    body = root.find("body")
    if body is None:
        return
    order, stack = [], [body]
    while stack:
        node = stack.pop()
        order.append(node)
        stack.extend(node.iterchildren(tag=etree.Element))
    size: dict = {}
    protected: set = set()   # holds the page's main heading or body
    for node in reversed(order):  # children before parents, one pass
        if node.tag in {"script", "style", "template", "noscript"} or "hidden" in node.attrib:
            size[node] = 0
            continue
        total = len((node.text or "").strip())
        for child in node.iterchildren(tag=etree.Element):
            total += size.get(child, 0) + len((child.tail or "").strip())
            if child in protected:
                protected.add(node)
        size[node] = total
        if node.tag in {"main", "article", "h1"}:
            protected.add(node)
    total = size.get(body, 0)

    stack = [(child, False) for child in body.iterchildren(tag=etree.Element)]
    while stack:
        node, in_main = stack.pop()
        if node.tag in {"article", "pre", "code", "table", "template"}:
            continue  # quoted or tabulated material is content
        length = size.get(node, 0)
        dialogish = (node.tag == "dialog" or node.get("role", "") in {"dialog", "alertdialog"}
                     or node.get("aria-modal") == "true" or bool(_FIXED.search(node.get("style", ""))))
        if (node.tag not in _OVERLAY_TAGS_KEPT and node not in protected
                and length <= _OVERLAY_MAX_CHARS and length * 2 <= total
                and (not in_main or dialogish)):
            identity = _identity(node, hints.get(node))
            candidate = dialogish or _COOKIE_IDENTITY.search(identity) or _CHAT_IDENTITY.search(identity) \
                or _NEWSLETTER_IDENTITY.search(identity) or _APP_IDENTITY.search(identity)
            if candidate:
                text = " ".join(node.itertext())
                if kind := _overlay_kind(node, identity, text):
                    removed[kind] += 1
                    node.clear(keep_tail=True)
                    node.tag = "span"
                    continue
        inside = in_main or node.tag == "main" or node.get("role") == "main"
        stack.extend((child, inside) for child in node.iterchildren(tag=etree.Element))


def _neutralize_frame_landmarks(root) -> None:
    """A frame's <main>/<article> must not make the extractor discard the page around it."""
    body = root.find("body")
    if body is None:
        return
    outer, inner = 0, []
    stack = [(body, False)]
    while stack:
        node, framed = stack.pop()
        framed = framed or _SOURCE_ATTRIBUTE in node.attrib
        if framed:
            if node.tag in {"main", "article"} or node.get("role") == "main":
                inner.append(node)
        elif node.tag not in {"script", "style", "template", "noscript"}:
            outer += len((node.text or "").strip())
        for child in node.iterchildren(tag=etree.Element):
            stack.append((child, framed))
            if not framed:
                outer += len((child.tail or "").strip())
    if outer >= 200:
        for node in inner:
            if node.tag in {"main", "article"}:
                node.tag = "div"
            node.attrib.pop("role", None)


# ---- serialisation ----------------------------------------------------------------------------
def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _serialize(root, removed: Counter, *, lean: bool) -> tuple[str, bool]:
    """Iterative, depth and size bounded. Returns (html, complete)."""
    parts: list[str] = []
    used = 0
    alive: list = []   # see bounded_copy: keeps wrapper disposal linear
    closers: list[str] = []
    reserve = 16 * MAX_DEPTH

    def emit(chunk: str) -> bool:
        nonlocal used
        length = len(chunk.encode("utf-8", "replace"))
        if used + length > MAX_OUTPUT_BYTES - reserve:
            return False
        used += length
        parts.append(chunk)
        return True

    def text_out(text: str | None, raw: bool = False) -> bool:
        if not text:
            return True
        chunk = text if raw else _escape(text)
        if emit(chunk):
            return True
        room = max(0, MAX_OUTPUT_BYTES - reserve - used)
        cut = text.encode("utf-8", "replace")[:room].decode("utf-8", "ignore")
        while cut:
            chunk = cut if raw else _escape(cut)
            if emit(chunk):
                break
            excess = len(chunk.encode("utf-8", "replace")) - room
            cut = cut[:len(cut) - max(1, excess // 4)]  # escaping made it longer than the room
        return False

    def walk() -> bool:
        nonlocal used
        stack: list = [(iter([root]), None, "")]
        while stack:
            children, owner, closer = stack[-1]
            node = next(children, None)
            if node is None:
                stack.pop()
                if closer:
                    parts.append(closer)
                    closers.pop()
                if owner is not None and owner is not root and not text_out(owner.tail):
                    return False
                continue
            alive.append(node)
            tag = node.tag
            if not isinstance(tag, str) or (lean and (
                    tag == "svg" or (tag == "script" and "ld+json" not in node.get("type", "")))):
                if not text_out(node.tail):
                    return False
                continue
            if len(closers) >= MAX_DEPTH:
                removed["limit_depth"] = 1
                if tag in _NEVER_UNWRAP or _hides(node):
                    if not text_out(node.tail):
                        return False
                    continue
                if not text_out(" " + (node.text or "")):
                    return False
                stack.append((node.iterchildren(), node, ""))
                continue
            attributes = []
            for name, value in node.attrib.items():
                if not _ATTR_NAME.match(name) or (lean and value.startswith("data:") and len(value) > 1024):
                    continue
                attributes.append(f' {name}="{_escape(value).replace(chr(34), "&quot;")}"')
            closed = 0 if tag in _VOID else len(tag.encode()) + 3
            if used + closed > MAX_OUTPUT_BYTES - reserve or not emit(f"<{tag}{''.join(attributes)}>"):
                return False
            if tag in _VOID and node.text is None and next(node.iterchildren(), None) is None:
                if not text_out(node.tail):
                    return False
                continue
            closer = f"</{tag}>"
            used += len(closer.encode())
            closers.append(closer)
            stack.append((node.iterchildren(), node, closer))
            raw = tag in _RAW_TEXT and f"</{tag}" not in (node.text or "").lower()
            if not text_out(node.text, raw):
                return False
        return True

    complete = walk()
    if not complete:
        parts.extend(reversed(closers))
    return "".join(parts), complete


def flatten_rendered_html(html: str, frames: Sequence[CapturedFrame] = (), *, url: str = "") -> FlattenedHtml:
    """Return one plain HTML document with shadow roots and captured frames inlined, overlays removed.

    Never raises for bad input. ``removed`` counts overlays by kind, frame problems and, under
    ``limit_`` keys, every bound that was reached.
    """
    if not isinstance(html, str):
        return FlattenedHtml("", removed={"parse_error": 1})
    state = None
    try:
        state = _Flattener(tuple(frames or ()), url)
        root = state.document(html, state.url, None, 0)
        if root is None:
            if html.strip():
                state.removed["parse_error"] += 1
            return FlattenedHtml("", removed=dict(state.removed))
        frameset = root.find("frameset")
        if frameset is not None and root.find("body") is None:
            state.frameset_body(frameset)
        if unplaced := len(set(state.frames) - state.used):
            state.removed["frame_unplaced"] += unplaced
        _remove_overlays(root, state.hints, state.removed)
        _neutralize_frame_landmarks(root)
        result, complete = _serialize(root, state.removed, lean=False)
        if not complete:
            # Retry without scripts, drawings and embedded blobs before giving up any text.
            result, complete = _serialize(root, state.removed, lean=True)
            state.removed["limit_output" if not complete else "limit_output_trimmed"] += 1
        return FlattenedHtml(result, state.frames_inlined, state.shadow_roots, dict(state.removed))
    except Exception:  # noqa: BLE001 - untrusted input must never break the read
        removed = dict(state.removed) if state is not None else {}
        removed["limit_error"] = 1
        # The unflattened page is incomplete (no frames) but hides and invents nothing.
        fallback = html.encode("utf-8", "replace")[:MAX_OUTPUT_BYTES].decode("utf-8", "ignore")
        return FlattenedHtml(fallback, removed=removed)
