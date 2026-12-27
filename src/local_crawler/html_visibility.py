"""Which parts of a page a visitor can see without an account. Everything else is never read."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from .html_dom import (
    ExtractionError, _ARTICLE_BODY_CLASSES, _DISCLOSURE_ATTRIBUTE, _FLOW_BLOCKS, _REGION_PROSE, _SPACE,
    _TABLE_ELEMENTS, _TABLE_PARTS, _drop, _empty_table_part, _first, _prose_size, _text, _text_outside,
)
from .html_styles import hidden_elements

_HEADING_HIDDEN_STYLE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse))\b", re.I,
)
_HEADING_EXCLUDED = {
    "aside", "blockquote", "button", "code", "footer", "form", "nav", "noscript",
    "pre", "script", "style", "table", "template",
}
_HEADING_CHROME_ROLES = {
    "banner", "complementary", "contentinfo", "dialog", "menu", "navigation", "search", "toolbar",
}
_BODY_FILTER_STYLE = re.compile(r"(?:^|(?<=;))\s*filter\s*:([^;]*)", re.I)
_BODY_FILTER_IMPORTANT = re.compile(r"!\s*important\s*$", re.I)
_BODY_FILTER_SIMPLE_STYLE = re.compile(r"""(?:[^(){}\[\]'"\\]|[(][^;(){}\[\]'"\\]*[)])*""")
_BODY_BLUR = re.compile(r"\bblur\s*\(([^)]*)\)", re.I)
_BODY_ZERO_BLUR = re.compile(r"[+-]?(?:0+(?:\.0*)?|\.0+)(?:[a-z]+)?", re.I)
_BODY_EXTRA_HIDDEN_STYLE = re.compile(
    r"(?:^|;)\s*(?:content-visibility\s*:\s*hidden\b|opacity\s*:\s*0(?:\.0+)?\s*(?:[;!]|$))",
    re.I,
)
_ACCESS_RESTRICTED_CLASSES = {
    "private", "auth-only", "login-required", "requires-auth", "restricted", "locked",
    "paywall", "subscriber-only", "subscription-only",
}
_BODY_RESTRICTED_CLASSES = _ACCESS_RESTRICTED_CLASSES | {
    "blurred", "blurred-page", "blurred_page", "paywall-content", "bot-only",
}
_BODY_PROMOTIONS = {
    "ad", "ads", "ad-slot", "advertisement", "promo", "subscribe", "subscription-prompt",
    "related", "related-articles", "related-posts", "related-stories",
}
_PROMOTION_ELEMENTS = _TABLE_ELEMENTS | {
    "div", "section", "aside", "header", "article", "form", "p", "figure", "ul", "ol", "li", "span",
}
_BODY_CHROME_CLASSES = {
    "breadcrumb", "breadcrumbs", "skip-link", "toc", "table-of-contents", "toc-link-back",
    "pilcrow", "popup", "modal",
}
_BODY_CHROME_TAGS = {
    "base", "dialog", "embed", "footer", "link", "meta", "nav", "noscript", "object", "script",
    "style", "template", "title",
}


# What a protection service shows in place of the site's own page, known by an address in its markup:
# Imperva's check or block page (as a frame, or put in place of the frame by our browser), and Amazon's robot check.
_CHECK_PAGE = ('//iframe[contains(@src,"/_Incapsula_Resource?SWUDNSAI=")]'
               '|//*[contains(@data-lrc-source,"/_Incapsula_Resource?SWUDNSAI=")]'
               '|//form[contains(@action,"/errors/validateCaptcha")]')
# Any other check is known by three things together: a CAPTCHA, words that ask for a person, and nowhere to type.
# Contact and sign-up forms have the CAPTCHA and often the words, but also a field.
_CAPTCHA = ('//*[contains(concat(" ",normalize-space(@class)," ")," cf-turnstile ")'
            ' or contains(concat(" ",normalize-space(@class)," ")," h-captcha ")'
            ' or contains(concat(" ",normalize-space(@class)," ")," g-recaptcha ")]'
            '|//*[self::script or self::iframe][contains(@src,"challenges.cloudflare.com/turnstile/")'
            ' or contains(@src,"hcaptcha.com/") or contains(@src,"/recaptcha/")]')
_FIELD = ('//textarea|//select|//input[not(@type) or contains(" text email search tel url password number file ",'
          'concat(" ",translate(@type,"ABCDEFGHIJKLMNOPQRSTUVWXYZ","abcdefghijklmnopqrstuvwxyz")," "))]')
_ASKS_FOR_A_PERSON = re.compile(
    r"\b(?:verify|verifying|confirm|confirming|check|checking|test|testing|prove|make sure|whether)\b"
    r"[^.!?]{0,60}\b(?:human|robot|bot)\b|\bnot a (?:ro)?bot\b|\b(?:complete|solve)\b[^.!?]{0,30}\bcaptcha\b"
    r"|로봇이 아닙니다|사람인지")


def _check_interstitial(root, url: str) -> None:
    if (urlsplit(url).hostname or "").lower() == "unblock.federalregister.gov":
        # Cloud/datacenter networks are redirected here instead of to the document.
        raise ExtractionError(
            "The Federal Register redirected to its unblock page (automated access from this network "
            "is blocked); no document was extracted. Try the govinfo.gov PDF listed in fulltext_urls "
            "or another network.", code="challenge")
    title = _SPACE.sub(" ", " ".join(root.xpath("//title/text()"))).strip().lower()
    normalized_title = title.replace("\u2019", "'")
    visible = _text(root)[:20_000]
    body = _first(root.xpath("//body"))
    visible_body = _SPACE.sub(" ", " ".join(_text_outside(body, {"script", "style", "noscript"}))).strip()
    challenge = bool(root.xpath(
        '//*[@id="challenge-form" or starts-with(@id,"cf-chl-")'
        ' or @id="anubis_challenge" or @id="anubis_version"]'
        '|//script[contains(@src,"/cdn-cgi/challenge-platform/")'
        ' or contains(@src,"boq-recaptcha") or contains(@src,"RecaptchaChallengePageUi")]'
        '|//head/base[contains(@href,"/recaptcha/challengepage")]'
    ))
    challenge_title = any(term in normalized_title for term in (
        "just a moment", "checking your browser", "verify you are human",
        "security verification", "making sure you're not a bot",
    ))
    denied_title = title.strip(" .!…") in {"access denied", "attention required! | cloudflare"}
    if (challenge and challenge_title) or (denied_title and len(visible) < 2000):
        raise ExtractionError("Recognized bot challenge/access-denied page; no article was extracted.",
            code="challenge")
    has_password = bool(root.xpath('//input[translate(@type,"PASSWORD","password")="password"]'))
    login_title = any(term in title for term in ("sign in", "log in", "login", "로그인"))
    substantive = root.xpath("//article")
    stripped_title = normalized_title.strip(" .!…")
    exact_check_title = bool(re.fullmatch(
        r"(?:just a moment|checking your browser|verify you are human|security verification"
        r"|making sure you're not a bot|pardon our interruption|human verification|robot check"
        r"|(?:additional )?security check(?: is)?(?: required)?)"
        r"(?:\s*[-–—|]\s*(?:recaptcha|hcaptcha|cloudflare|turnstile|anubis|ddos protection))?",
        stripped_title,
    ))
    visible_body_lower = visible_body.lower().replace("\u2019", "'")
    explicit_check_body = any(phrase in visible_body_lower for phrase in (
        "checking your browser", "verifying you are human", "verify you are human",
        "enable javascript and cookies", "enable cookies to continue",
        "making sure you're not a bot", "ensure the security of your connection",
        "made us think you were a bot", "confirm you are human", "confirm you are a human",
        "you're not a robot", "you are not a robot",
    ))
    asks_for_a_person = (len(visible_body) < 1000 and _ASKS_FOR_A_PERSON.search(visible_body_lower)
                         and root.xpath(_CAPTCHA) and not root.xpath(_FIELD))
    if (((exact_check_title and explicit_check_body) or asks_for_a_person or root.xpath(_CHECK_PAGE))
            and len(visible_body) < 2000 and not any(len(_text(node)) >= 300 for node in substantive)):
        raise ExtractionError("Recognized browser/human verification page; no article was extracted.", code="challenge")
    if has_password and login_title and not any(len(_text(node)) >= 300 for node in substantive) and sum(
            _prose_size(node) for node in root.xpath("//body//*[self::p or self::td or self::li or self::dd]"
                                                     "[not(ancestor::form) and not(.//input) and not(.//p|.//td|.//li|.//dd)]")
            if _prose_size(node) >= 40) < 400:
        raise ExtractionError("Recognized login page; authenticated content is not available.", code="login_required")
    # A few institutional endpoints return HTTP 200 with only an alert and
    # history.back/location assignment. Recognize this narrow executable shape;
    # prose/code examples and script strings are not navigation instructions.
    alert_navigation = re.compile(
        r'''^\s*(?:<!--\s*)?(?:window\.)?alert\s*\(\s*(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')'''
        r'''\s*\)\s*;?\s*(?:(?:window\.)?history\.(?:back|go)\s*\('''
        r'''|(?:(?:window|top|parent)\.)?location(?:\.href)?\s*=)''', re.S)
    if len(visible_body) < 100:
        for script in root.xpath('//script[not(@src)]'):
            if script.get("type", "").strip().lower() not in {
                "", "text/javascript", "application/javascript", "module",
            }:
                continue
            source = script.text or ""
            if len(source) <= 4000 and alert_navigation.search(source):
                raise ExtractionError(
                    "Recognized alert/navigation rejection page; no document body is available.", code="rejection_page")
    destination = urlsplit(url)
    saml_path = "/idp/profile/saml" in destination.path.lower() or "/sso" in destination.path.lower()
    identity_host = (destination.hostname or "").lower().startswith(("login.", "sso.", "idp."))
    if (title.startswith("web login service") and len(visible) < 3000
            and (saml_path or identity_host)
            and any(phrase in visible.lower() for phrase in ("log in", "stale request", "back button", "sign in"))):
        raise ExtractionError("Recognized SAML login/error page; the requested document is unavailable.",
            code="login_required")


def _body_identity_tokens(node) -> set[str]:
    return set(node.get("class", "").lower().split()) | {node.get("id", "").lower()}


def _restricted_attributes(node):
    attrs = node.attrib
    return any(attrs[attr].strip().lower() not in {"false", "0", "off"}
               for attr in ("data-private", "data-requires-auth", "data-auth-required", "data-paywall")
               if attr in attrs)


def _body_access_limited(node) -> bool:
    style = node.get("style")
    return (
        _restricted_attributes(node)
        or bool(_BODY_RESTRICTED_CLASSES & _body_identity_tokens(node))
        or bool(style and _body_blurred(style))
    )


def restricted_metadata(node) -> bool:
    """Metadata need not be displayed, but it cannot override an explicit access boundary."""
    return _body_access_limited(node) or any(
        parent.attrib and _body_access_limited(parent) for parent in node.iterancestors()
    )


def _body_blurred(style: str) -> bool:
    # Only admit a reset in simple declaration lists. Quoted text, comments or
    # nested CSS can contain lookalike declarations which do not apply.
    allow_reset = "/*" not in style and _BODY_FILTER_SIMPLE_STYLE.fullmatch(style) is not None
    blurred, prioritized = False, False
    for declaration in _BODY_FILTER_STYLE.findall(style):
        important = _BODY_FILTER_IMPORTANT.search(declaration)
        if prioritized and not important:
            continue
        value = _BODY_FILTER_IMPORTANT.sub("", declaration).strip().lower()
        if value == "none" and allow_reset:
            blurred, prioritized = False, bool(important)
        elif any(amount.strip() and not _BODY_ZERO_BLUR.fullmatch(amount.strip())
                 for amount in _BODY_BLUR.findall(value)):
            blurred, prioritized = True, bool(important)
    return blurred


def _body_restricted(node, *, authored: bool) -> bool:
    if node.tag in {"noscript", "template"}:
        return True
    if node.tag == "article" and (bodies := [
            parent for parent in node.iterancestors()
            if "articleBody" in parent.get("itemprop", "").split()
            or _ARTICLE_BODY_CLASSES.intersection(parent.get("class", "").split())]):
        # A nested story is not part of its enclosing article body. Some templates instead put
        # the story itself in an <article> inside that box; then it holds most of the prose.
        size = _prose_size(node)
        if size < _REGION_PROSE or 2 * size <= _prose_size(bodies[0]):
            return True
    attrs = node.attrib
    if not attrs:
        return False
    style = attrs.get("style")
    return (
        "hidden" in attrs or "inert" in attrs
        or ((authored or node.tag in _TABLE_ELEMENTS or node.tag in {"div", "section", "li", "span", "p"})
            and ({"hidden", "is-hidden", "d-none", "display-none", "display_none", "visually-hidden"} & _body_identity_tokens(node)
                 or (node.tag != "details" and attrs.get("data-state", "").strip().lower()
                     in {"hidden", "closed", "collapsed"})))
        # Use exact class tokens. Substrings and IDs can name ordinary prose.
        or (node.tag in _PROMOTION_ELEMENTS
            and bool(_BODY_PROMOTIONS.intersection(attrs.get("class", "").lower().split())))
        or bool(style and (_HEADING_HIDDEN_STYLE.search(style) or _BODY_EXTRA_HIDDEN_STYLE.search(style)))
        or _body_access_limited(node)
    )


def _body_chrome(node) -> bool:
    identities = _body_identity_tokens(node)
    return (
        node.tag in _BODY_CHROME_TAGS
        or node.get("role", "").lower() in _HEADING_CHROME_ROLES | {"tablist"}
        or (_BODY_CHROME_CLASSES & identities)
        or any(token.endswith(("-breadcrumb", "-breadcrumbs", "-popup", "-modal"))
               for token in identities)
        or (node.tag == "aside" and node.get("role") != "note"
            and not (node.getparent() is not None and node.getparent().tag in {"article", "section"}
                     and (node.xpath("./dl[dt and dd]") and node.xpath("./figure[figcaption]")
                          or node.xpath("./h2|./h3|./h4|./h5|./h6")
                          and node.xpath("./p[.//text()[not(ancestor::a) and normalize-space()]]"))))
        or (node.tag in {"ol", "ul"} and "tab" in identities
            and bool(node.xpath('./li/a[@href="#" and @onclick]')))
    )


def _body_visible(node, *, include_public_details: bool = False) -> bool:
    current = node
    while current is not None:
        if _body_restricted(current, authored=True) or (
                current.tag not in {"html", "body"} and _body_chrome(current)):
            return False
        parent = current.getparent()
        if (not include_public_details and parent is not None
                and parent.tag == "details" and "open" not in parent.attrib
                and current is not parent.find("summary")):
            return False
        current = parent
    return True


def _visible_body_nodes(scope, xpath):
    # Nested articles can independently declare a title and articleBody.
    return [node for node in scope.xpath(xpath)
            if (scope.tag != "article" or next(node.iterancestors("article"), None) is scope)
            and _body_visible(node)]


_NOTICE_EXCLUDED = {
    "layout", "layout-table", "login", "sign-in", "pricing", "pricing-table", "price-table",
    "price-card", "offer", "teaser", "preview", "summary", "article-summary", "story-summary",
}


def _notice_excluded(node):
    return (
        _NOTICE_EXCLUDED.intersection(_body_identity_tokens(node))
        or node.get("role", "").strip().lower() in {"none", "presentation"}
        or {"abstract", "offers", "price"}.intersection(node.get("itemprop", "").split())
        or any(value.rstrip("/").rsplit("/", 1)[-1] in {"Product", "Offer", "AggregateOffer"}
               for value in node.get("itemtype", "").split())
    )


_RECOVERY_HIDDEN_CLASSES = {
    "d-none", "is-collapsed", "is-spoiler", "sr-only", "visually-hidden",
    "spoiler", "spoiler-content", "collapsed",
}


def _recovery_restricted(node):
    return (
        node.get("aria-hidden", "").strip().lower() == "true"
        or node.get("data-state", "").strip().lower() in {"closed", "collapsed", "hidden"}
        or node.get("data-toggle-state", "").strip().lower() == "off"
        or bool(_body_identity_tokens(node) & _RECOVERY_HIDDEN_CLASSES)
    )


def _disclosure_access_limited(node):
    return bool(_ACCESS_RESTRICTED_CLASSES & _body_identity_tokens(node)) or _restricted_attributes(node)


def _disclosure_restricted(node):
    return (
        _disclosure_access_limited(node)
        or bool({"popover", "fancy_toc", "nav-disclosure"} & _body_identity_tokens(node))
        or "data-spoiler" in node.attrib
        or node.get("aria-expanded", "").strip().lower() == "false"
        or (node.tag != "details" and _recovery_restricted(node))
        or node.get("aria-hidden", "").strip().lower() == "true"
    )


def _collapsed_disclosure(node):
    for parent in node.iterancestors():
        if parent.tag == "details" and "open" not in parent.attrib and node is not parent.find("summary"):
            return parent
        node = parent
    return None


def _public_disclosures(content, source_scope, *, authored):
    details = content.xpath(".//details|self::details")
    if not details:
        return None

    # Only our extraction may set the state marker used by the converters.
    for node in content.xpath(f".//*[@{_DISCLOSURE_ATTRIBUTE}]|self::*[@{_DISCLOSURE_ATTRIBUTE}]"):
        del node.attrib[_DISCLOSURE_ATTRIBUTE]
    outer = tuple(source_scope.iterancestors())
    public = set()
    for node in details:
        summary = node.find("summary")
        if not ((node.text or "").strip() or any(
            (child.tail or "").strip()
            or (child is not summary and isinstance(child.tag, str) and not _body_chrome(child))
            for child in node
        )):
            continue
        lineage = (node, *node.iterancestors(), *outer)
        if (not authored and _prose_size(node, links=True) > _prose_size(node)
                and not any(parent.tag in {"article", "main"} or parent.get("role") == "main" for parent in lineage)):
            continue    # a menu of links
        if any((_body_restricted(parent, authored=True) or _disclosure_restricted(parent)
                or (parent.tag not in {"html", "body"} and _body_chrome(parent))) for parent in lineage):
            continue
        public.add(node)
    return public


def _recovery_visible(node):
    return _body_visible(node) and not any(
        _recovery_restricted(ancestor) for ancestor in (node, *node.iterancestors())
    )


def _record_visible(node):
    # Validate the original lineage before detaching any text from the page.
    return (_recovery_visible(node) and all(
        not _disclosure_restricted(part) and not _notice_excluded(part)
        and "onclick" not in part.attrib and "data-tex" not in part.attrib and "contenteditable" not in part.attrib
        and part.get("role", "").strip().lower() in {"", "main", "region", "heading"}
        and not _body_identity_tokens(part).intersection({"dialog", "recommendations", "carousel"})
        for part in (node, *node.iterancestors())
    ))


HTML_VISIBILITY_REVISION = "static-html-v10"


def _prune_static_html(root, *, preserve_gaps=False):
    # Remove protected declarations before the reader or a fallback parser can use them.
    # The original tree still records access declarations and robots directives.
    try:
        hidden = hidden_elements(root)
        hidden.update(node for node in root.iter("meta", "script") if restricted_metadata(node))
    except ValueError:
        raise ExtractionError("Embedded HTML visibility could not be checked within its static limits.",
            code="parser_limit") from None
    if not hidden:
        return None
    # Match every selector before editing the tree. Keep original image
    # positions even when an earlier image is removed from the projection.
    image_ordinals = list(enumerate(root.iter("img"), 1))
    scripts = (node for node in root.iter("script")
               if node.get("type", "").split(";", 1)[0].strip().lower() == "application/ld+json")
    script_indices = {node: index for index, node in enumerate(scripts)}
    topmost = [node for node in root.iter() if node in hidden
               and not any(parent in hidden for parent in node.iterancestors())]
    for node in topmost:
        if node.tag in {"html", "body"}:
            body = node if node.tag == "body" else node.find("body")
            if body is not None:
                body.clear()
        elif node.tag in _TABLE_PARTS:
            _empty_table_part(node)
        elif preserve_gaps and node.tag not in _FLOW_BLOCKS and _body_access_limited(node):
            # Keep only a blank restriction marker until source selection.
            # Removing it now could splice two public fragments together.
            node.clear(keep_tail=True)
            node.tag = "span"
            node.set("hidden", "")
            node.set("data-private", "")
        elif preserve_gaps and node.tag == "li" and node.getparent().tag == "ol":
            # Delay the numbering decision until the article is selected.
            node.clear(keep_tail=True)
            node.set("hidden", "")
        else:
            _drop(node)
    return image_ordinals, script_indices


def _heading_node_visible(node) -> bool:
    if node.tag in _HEADING_EXCLUDED:
        return False
    attrs = node.attrib
    if not attrs:
        return True
    style = attrs.get("style")
    role = attrs.get("role")
    return not ("hidden" in attrs or "inert" in attrs
                or attrs.get("aria-hidden", "").strip().lower() == "true"
                or (style and _HEADING_HIDDEN_STYLE.search(style))
                or (role and _HEADING_CHROME_ROLES.intersection(role.lower().split())))


def _heading_scope_visible(node) -> bool:
    inside_article = False
    for ancestor in [*reversed(list(node.iterancestors())), node]:
        if not _heading_node_visible(ancestor) or (ancestor.tag == "header" and not inside_article):
            return False
        inside_article |= ancestor.tag == "article"
    return True
