"""Does this static capture need a browser? Pure and bounded: no I/O, no script execution.

The page is untrusted data. It is parsed once into a tree and walked once; hydration JSON is
scanned with a tokenizer that cannot backtrack. A marker alone (a framework, a noscript notice,
a spinner) is not enough: every weak signal also requires that the static page shows little
content outside its menus, header and footer.
"""

from __future__ import annotations

import json
import re

from lxml import etree

from .browser import _JS_REQUIRED, detect_challenge, js_shell_signals
from .page_source import ParsedPage
from .render_contract import RenderDecision

__all__ = ["decide_render"]

MAX_HTML_BYTES = 10 * 1024 * 1024
_MAX_ELEMENTS = 150_000
_MAX_VISIBLE_CHARS = 600_000       # kept for matching; the length counters keep counting
_MAX_SCRIPT_CHARS = 4 * 1024 * 1024
_MAX_PROSE_ITEMS = 200
_MAX_LITERALS = 60_000
_LITTLE = 500                      # main-content characters below which weak signals count
_TINY = 200

_SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "head", "title", "iframe", "select"}
_CHROME_TAGS = {"nav", "header", "footer", "aside"}
_CHROME_ROLES = {"navigation", "menu", "menubar", "banner", "contentinfo"}
_CHROME_NAME = re.compile(
    r"(?:^|[-_])(?:nav|navbar|navigation|menu|gnb|lnb|snb|footer|sidebar|breadcrumbs?|header)(?:$|[-_])", re.I)
_ROOT_IDS = {"root", "app", "__next", "__nuxt", "react-root", "q-app", "svelte", "___gatsby", "app-root",
             "__layout", "ember-app"}
_MAIN_IDS = {"content", "main", "container", "contents", "main-content", "wrap", "wrapper", "article",
             "page-content"}
_SKELETON = re.compile(r"(?:^|[-_])(?:skeleton|shimmer|spinner|loader|loading)(?:$|[-_])", re.I)
_LOADING_TEXT = re.compile(
    r"\s*(?:(?:now\s+)?loading(?:\s+(?:content|data|page))?|please\s+wait"
    r"|(?:데이터를?\s*|페이지를?\s*|콘텐츠를?\s*)?(?:로딩|불러오는|가져오는)\s*(?:중|중입니다)?|잠시만\s*기다려\s*(?:주세요|주십시오)"
    r"|読み込み中(?:です)?|読込中|ロード中|加载中|正在加载|載入中|载入中|加載中"
    r"|chargement(?:\s+en\s+cours)?|cargando|wird\s+geladen|lädt|laden|caricamento(?:\s+in\s+corso)?"
    r"|carregando|a\s+carregar|загрузка|идет\s+загрузка|bezig\s+met\s+laden|ładowanie)[\s.…!。]*", re.I)
# Languages `_JS_REQUIRED` (English, Korean) does not cover.
_JS_NOTICE_MORE = re.compile(
    r"javascript\s*を\s*(?:有効|オン)|javascript\s*が\s*(?:無効|オフ)|(?:启用|開啟|开启|啟用|打开)\s*javascript"
    r"|javascript\s*(?:未启用|已禁用|已停用|未啟用)"
    r"|(?:activ(?:ez|er|e)|veuillez\s+activer)\s+(?:le\s+)?javascript|javascript\s+(?:est\s+)?désactivé"
    r"|(?:activa|habilita|active|habilite)\s+(?:el\s+)?javascript|javascript\s+(?:está\s+)?(?:desactivado|deshabilitado)"
    r"|(?:aktivieren\s+sie|bitte)\s+javascript|javascript\s+(?:ist\s+)?deaktiviert|javascript\s+aktivieren"
    r"|(?:abilita|attiva)\s+(?:il\s+)?javascript|javascript\s+(?:è\s+)?disabilitato"
    r"|(?:ative|ativar|habilitar)\s+(?:o\s+)?javascript|javascript\s+(?:está\s+)?desativado"
    r"|включите\s+javascript|javascript\s+отключен|schakel\s+javascript|włącz\s+(?:obsługę\s+)?javascript", re.I)
_LOGIN_TITLE = re.compile(r"sign\s?in|log\s?in|로그인|ログイン|登录|登入|connexion|anmelden|iniciar\s+sesi", re.I)
_STATE_SCRIPT = re.compile(
    r"__NUXT__|__APOLLO_STATE__|__INITIAL_STATE__|__PRELOADED_STATE__|__INITIAL_DATA__|__remixContext"
    r"|__next_f|__sveltekit|__APP_STATE__|__DATA__")
# The closing quote is optional so that an unterminated string cannot cause rescanning.
_STRING = re.compile(r'"([^"\\]*(?:\\.[^"\\]*)*)"?', re.S)
_TAGS = re.compile(r"<[^<>]{0,500}>")
_NON_WORD = re.compile(r"[\W_]+")
_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힣]")
_AD_FRAME = re.compile(
    r"doubleclick|googlesyndication|googletagmanager|google\.com/(?:maps|recaptcha)|youtube|youtu\.be|vimeo"
    r"|facebook\.com/plugins|platform\.twitter|/ads?[/.?_-]|adserver|analytics|player", re.I)
_BODY_FRAME_NAME = re.compile(r"main|content|body|cont|article|post|view", re.I)
_CHALLENGE_MARKS = re.compile(
    r"""/cdn-cgi/challenge-platform/|id=["']challenge-form|cf-chl|hcaptcha|g-recaptcha|cf-turnstile|geetest|arkoselabs|/_Incapsula_Resource\?SWUDNSAI=""",
    re.I)
_PORTAL_FRAME = re.compile(r"PostView|blog\.naver|cafe\.naver|ArticleRead", re.I)


class _Node:
    """One watched element and what its subtree showed."""
    __slots__ = ("element", "kind", "start_text", "start_media", "start_children", "text", "media")

    def __init__(self, element, kind, start_text, start_media):
        self.element, self.kind = element, kind
        self.start_text, self.start_media = start_text, start_media
        self.text = self.media = 0


class _Page:
    def __init__(self):
        self.total = 0          # visible characters
        self.main = 0           # visible characters outside menus, header, footer
        self.media = 0
        self.visible: list[str] = []
        self.prose_text: list[str] = []   # visible text outside code samples
        self.kept = 0
        self.noscript: list[str] = []
        self.template_chars = 0
        self.scripts = []
        self.watched: list[_Node] = []
        self.loading = 0
        self.loading_chars = 0
        self.skeletons = 0
        self.spinners = 0
        self.prose_block = False
        self.password = False
        self.title = ""
        self.heading = ""
        self.meta_description = ""
        self.frames = []
        self.frameset = False
        self.amp = False
        self.amp_dynamic = False
        self.truncated = False


def _kind(element, tag: str) -> str | None:
    ident = (element.get("id") or "").lower()
    if tag in {"app-root", "astro-island"} or ident in _ROOT_IDS or element.get("ng-version") is not None \
            or element.get("data-reactroot") is not None:
        return "root"
    if tag in {"main", "article"} or element.get("role") == "main" or ident in _MAIN_IDS:
        return "main"
    if tag in {"table", "tbody", "ul", "ol"}:
        return tag
    if "-" in tag and not tag.startswith("amp-"):
        return "custom"
    return None


def _walk(root) -> _Page:
    page = _Page()
    html_attrs = set(root.attrib)
    page.amp = "amp" in html_attrs or "⚡" in html_attrs
    # (skipped, chrome, code, noscript, template) inherited by children
    stack = [(False, False, False, False, False)]
    open_nodes: list[_Node | None] = []
    count = 0

    def add(text, state):
        if not text:
            return
        skipped, chrome, code, noscript, template = state
        if noscript:
            if page.kept < _MAX_VISIBLE_CHARS:
                page.noscript.append(text[:5000])
            return
        words = " ".join(text[:MAX_HTML_BYTES].split())
        if not words:
            return
        if template:
            page.template_chars += len(words)
            return
        if skipped:
            return
        page.total += len(words)
        if not chrome:
            page.main += len(words)
        if len(words) <= 60 and _LOADING_TEXT.fullmatch(words):
            page.loading += 1
            page.loading_chars += len(words)
        if page.kept < _MAX_VISIBLE_CHARS:
            words = words[:_MAX_VISIBLE_CHARS - page.kept]
            page.kept += len(words)
            page.visible.append(words)
            if not code:
                page.prose_text.append(words)

    for event, element in etree.iterwalk(root, events=("start", "end")):
        tag = element.tag
        if not isinstance(tag, str):
            if event == "end":
                add(element.tail, stack[-1])
            continue
        tag = tag.lower()
        if event == "end":
            stack.pop()
            node = open_nodes.pop()
            if node is not None:
                node.text = page.total - node.start_text
                node.media = page.media - node.start_media
            add(element.tail, stack[-1])
            continue
        count += 1
        if count > _MAX_ELEMENTS:
            page.truncated = True
            break
        skipped, chrome, code, noscript, template = stack[-1]
        style = (element.get("style") or "")[:500].replace(" ", "").lower()
        if tag in _SKIP_TAGS or element.get("hidden") is not None or "display:none" in style:
            skipped = True
        noscript = noscript or tag == "noscript"
        template = template or tag == "template"
        code = code or tag in {"pre", "code", "kbd", "samp"}
        names = (element.get("class") or "")[:500].split()
        if tag not in {"html", "body", "main", "article"}:
            ident = element.get("id") or ""
            if tag in _CHROME_TAGS or (element.get("role") or "").lower() in _CHROME_ROLES or any(
                    _CHROME_NAME.search(name) and not name.lower().startswith(("has-", "with-", "no-"))
                    for name in [*names[:30], ident[:100]]):
                chrome = True
        state = (skipped, chrome, code, noscript, template)
        stack.append(state)
        node = None
        if not noscript and not template:
            if tag == "script":
                page.scripts.append(element)
            elif tag == "title" and not page.title:
                page.title = " ".join((element.text or "")[:500].split())
            elif tag == "meta":
                if (element.get("property") or element.get("name") or "").lower() == "og:description":
                    page.meta_description = (element.get("content") or "")[:2000]
            elif tag in {"iframe", "frame"}:
                page.frames.append(element)
            elif tag == "frameset":
                page.frameset = True
            elif tag == "input" and (element.get("type") or "").lower() == "password":
                page.password = True
            elif tag in {"img", "canvas", "video", "picture"}:
                page.media += 1
            elif tag in {"amp-list", "amp-script"}:
                page.amp_dynamic = True
            if tag == "h1" and not page.heading:
                page.heading = " ".join((element.text or "")[:500].split())
            if not skipped:
                if element.get("aria-busy") == "true":
                    page.spinners += 1
                if any(_SKELETON.search(name) for name in names[:30]):
                    if any("skeleton" in name.lower() or "shimmer" in name.lower() for name in names[:30]):
                        page.skeletons += 1
                    else:
                        page.spinners += 1
                if tag in {"p", "h1", "h2", "h3", "td", "dd", "blockquote"} and not chrome \
                        and len((element.text or "").strip()) >= 2:
                    page.prose_block = True
                kind = _kind(element, tag)
                if kind and len(page.watched) < 5000:
                    node = _Node(element, kind, page.total, page.media)
                    page.watched.append(node)
        open_nodes.append(node)
        add(element.text, state)
    return page


def _unescape(raw: str) -> str:
    if "\\" not in raw:
        return raw
    try:
        return json.loads(f'"{raw}"', strict=False)
    except ValueError:
        return raw


def _as_prose(text: str) -> str | None:
    """A sentence-like string long enough to be article text, with any inline markup removed."""
    if len(text) < 80:
        return None
    text = " ".join(_TAGS.sub(" ", text[:4000]).split())
    if len(text) < 80 or text.startswith(("http", "/", "data:", "{", "[", "function", "M0", "eyJ")):
        return None
    spaced = text.count(" ") >= len(text) / 14
    if not spaced and len(_CJK.findall(text)) < len(text) / 2:
        return None
    letters = sum(char.isalpha() or char.isspace() for char in text)
    return text if letters >= len(text) * 0.7 else None


def _hydration_prose(scripts) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    budget, literals = _MAX_SCRIPT_CHARS, 0
    for script in scripts:
        if budget <= 0 or len(found) >= _MAX_PROSE_ITEMS:
            break
        kind = (script.get("type") or "").lower()
        text = script.text or ""
        if kind == "application/ld+json" or not text:
            continue
        if not (kind == "application/json" or script.get("id") == "__NEXT_DATA__"
                or _STATE_SCRIPT.search(text[:2000])):
            continue
        text = text[:budget]
        budget -= len(text)
        flight = "__next_f" in text[:200]
        pending = [(text, flight)]
        while pending and len(found) < _MAX_PROSE_ITEMS and literals < _MAX_LITERALS:
            source, nested = pending.pop()
            for match in _STRING.finditer(source):
                literals += 1
                if literals >= _MAX_LITERALS or len(found) >= _MAX_PROSE_ITEMS:
                    break
                if match.end(1) - match.start(1) < 80:
                    continue
                value = _unescape(match[1])
                if nested and ('":' in value or '",' in value):
                    pending.append((value, False))   # one level: RSC rows hold JSON inside a string
                    continue
                prose = _as_prose(value)
                if prose and prose not in seen:
                    seen.add(prose)
                    found.append(prose)
    return found


def _squash(text: str) -> str:
    return _NON_WORD.sub("", text).lower()


def _absent(text: str, haystack: str) -> bool:
    """True when none of three samples of the text appears in what is already readable."""
    squashed = _squash(text[:20_000])
    if len(squashed) < 30:
        return False
    starts = (0, max(0, len(squashed) // 2 - 15), len(squashed) - 30)
    return not any(squashed[start:start + 30] in haystack for start in starts)


def _article_bodies(scripts) -> list[str]:
    bodies: list[str] = []
    budget = _MAX_SCRIPT_CHARS
    for script in scripts:
        if (script.get("type") or "").lower() != "application/ld+json":
            continue
        text = script.text or ""
        if len(text) > budget:
            break
        budget -= len(text)
        try:
            pending = [json.loads(text, strict=False)]
        except (ValueError, RecursionError):
            continue
        for _ in range(2000):
            if not pending or len(bodies) >= 5:
                break
            value = pending.pop()
            if isinstance(value, dict):
                body = value.get("articleBody")
                if isinstance(body, str) and len(body) >= 200:
                    bodies.append(" ".join(_TAGS.sub(" ", body[:20_000]).split()))
                pending.extend(list(value.values())[:200])
            elif isinstance(value, list):
                pending.extend(value[:200])
    return bodies


def _body_frame(frames, little: bool) -> bool:
    if not little:
        return False
    for frame in frames[:50]:
        src = (frame.get("src") or "").strip()[:2000]
        if not src or src.lower().startswith(("about:", "javascript:", "data:")) or _AD_FRAME.search(src):
            continue
        style = (frame.get("style") or "")[:500].replace(" ", "").lower()
        if "display:none" in style or frame.get("width") in {"0", "1"} or frame.get("height") in {"0", "1"}:
            continue
        name = f"{frame.get('id') or ''} {frame.get('name') or ''}"
        if _BODY_FRAME_NAME.search(name) or _PORTAL_FRAME.search(src) or frame.get("width") == "100%":
            return True
    return False


def _not_html(data: bytes, content_type: str) -> bool:
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime and mime not in {"text/html", "application/xhtml+xml"}:
        return True
    head = data[:2048].lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return False
    return head.startswith((b"{", b"[")) or (not mime and b"<" not in data[:65536])


def _is_challenge(data: bytes, title: str, visible: str) -> bool:
    """Ask `detect_challenge` about a small rebuilt document.

    Its patterns rescan hostile unclosed markup, so it gets only the title, the challenge
    markers actually present and the visible text.
    """
    markup = data[:200_000].decode("utf-8", errors="replace")
    markers = " ".join(dict.fromkeys(match[0].lower() for match in _CHALLENGE_MARKS.finditer(markup)))
    plain = str.maketrans("<>", "  ")
    return detect_challenge(f"<title>{title.translate(plain)}</title><script>{markers}</script>"
                            f"<p>{visible[:3000].translate(plain)}</p>", None, {}) is not None


def _decide(data: bytes, markdown: str, url: str, content_type: str, source: ParsedPage | None) -> RenderDecision:
    if not data.strip():
        return RenderDecision(False, ("empty_response",))
    if _not_html(data, content_type):
        return RenderDecision(False, ("not_html",))
    # A shared page is read only if it holds exactly the bytes examined here.
    if source is None or len(source.raw) > MAX_HTML_BYTES:
        source = ParsedPage(data, url, content_type)
    root = source.root
    if root is None:
        return RenderDecision(False, ("unparseable_html",))
    page = _walk(root)
    visible = " ".join(page.visible)
    little, tiny = page.main < _LITTLE, page.main < _TINY
    has_script = bool(page.scripts)

    # Reports only: a login wall or bot check is never a reason to start a browser.
    title_and_heading = f"{page.title} {page.heading}"
    login = page.password and page.main < 1000 and (little or bool(_LOGIN_TITLE.search(title_and_heading)))
    challenge = little and _is_challenge(data, page.title, visible)
    if login or challenge:
        return RenderDecision(False, ("login_or_challenge",))

    base: list[str] = []
    # Its cost grows with nesting times text, so very large pages (never "shells") skip it.
    if page.total < 200_000 and not page.truncated:
        base = js_shell_signals(root)

    reasons: list[str] = []
    strong = False

    def add(code: str, evident: bool = False):
        nonlocal strong
        if code not in reasons:
            reasons.append(code)
        strong = strong or evident

    empty_root = any(node.kind == "root" and node.text < 20 for node in page.watched)
    if little and (empty_root or "empty_app_root" in base):
        add("empty_app_root", tiny)
    empty_main = has_script and any(
        node.kind == "main" and node.text < 20 and not node.media for node in page.watched)
    if little and empty_main:
        add("empty_main_container", tiny)

    notice_text = " ".join(page.prose_text)[:20_000]
    noscript = " ".join(page.noscript)[:20_000]
    visible_notice = little and bool(_JS_REQUIRED.search(notice_text) or _JS_NOTICE_MORE.search(notice_text))
    if visible_notice and (has_script or tiny):
        add("javascript_required_notice", tiny)
    elif (tiny and not page.prose_block
          and (_JS_REQUIRED.search(noscript) or _JS_NOTICE_MORE.search(noscript))):
        add("javascript_required_notice", True)

    if (page.skeletons >= 3 and page.main < 1500) or (little and page.skeletons + page.spinners >= 1):
        # A lone spinner beside real paragraphs is usually a widget, not the article.
        if page.skeletons >= 3 or not page.prose_block or tiny:
            add("skeleton_placeholder", tiny)
    if little and page.loading and page.main - page.loading_chars < 40:
        add("loading_text", tiny)

    haystack = _squash(f"{markdown[:2_000_000]} {visible}")
    missing = sum(len(text) for text in _hydration_prose(page.scripts) if _absent(text, haystack))
    if missing >= max(600, 2 * page.main):
        add("hydration_data_not_shown", missing >= 1000 and little)
    if any(len(body) > 1.5 * page.main and _absent(body, haystack) for body in _article_bodies(page.scripts)):
        add("article_body_missing", little)
    if tiny and has_script and len(page.meta_description) >= 60 and _absent(page.meta_description, haystack):
        add("description_missing")

    if has_script and page.main < 1500:
        for node in page.watched:
            element = node.element
            driven = element.get("id") is not None or any(name.startswith(("data-", "ng-", "v-", "x-"))
                                                          for name in element.attrib)
            if node.text or node.media or not driven:
                continue
            if node.kind == "tbody" or (little and node.kind in {"table", "ul", "ol"}):
                parent = element.getparent()
                in_menu = any(_CHROME_NAME.search(f"{item.get('id') or ''}") or item.tag in _CHROME_TAGS
                              for item in (element, parent) if item is not None)
                if not in_menu:
                    add("empty_data_container")
                    break
    if tiny and has_script and not page.prose_block and any(
            node.kind == "custom" and not node.text and not node.media and len(node.element) == 0
            for node in page.watched):
        add("empty_custom_elements", True)
    if tiny and page.template_chars >= 200 and page.template_chars > 3 * page.main:
        add("template_only_content", True)
    if page.frameset:
        add("frameset", True)
    elif _body_frame(page.frames, little):
        add("iframe_body", tiny)
    if page.amp and page.amp_dynamic and little:
        add("amp_dynamic_content")
    if "script_heavy_empty_body" in base and page.main < 40 and not page.prose_block and not page.media:
        add("script_heavy_empty_body", True)
    if not reasons and has_script and page.main < 20 and not page.total and not page.media:
        add("empty_body_with_scripts", True)

    render = bool(reasons)
    if render and page.total - page.main >= _LITTLE and tiny:
        add("body_mostly_navigation", True)
    if not render and page.amp:
        reasons.append("amp_page")
    return RenderDecision(render, tuple(reasons), strong and render)


def decide_render(html: bytes, markdown: str, *, url: str = "", content_type: str = "",
                  page: ParsedPage | None = None) -> RenderDecision:
    """Whether the static HTML is evidently missing content a browser would draw.

    Never raises. Input past 10 MiB is not examined. `reasons` are stable codes.
    """
    try:
        data = bytes(html[:MAX_HTML_BYTES])
        return _decide(data, markdown or "", url, content_type or "", page)
    except Exception:  # fail soft: the static extraction is still returned to the caller
        return RenderDecision(False, ("analysis_failed",))
