"""Rules for single sites. Each applies only where the site's own markup proves it."""

from __future__ import annotations

import copy
import json
import re
from hashlib import sha1, sha256
from html import unescape
from pathlib import PurePosixPath
from unicodedata import category
from urllib.parse import unquote, urlsplit

from lxml import etree, html as lxml_html

from .html_body import _prune_body_subtree
from .html_dom import _DISCLOSURE_ATTRIBUTE, _SPACE, _classes, _first, _text
from .html_visibility import _body_access_limited, _body_visible, _public_disclosures, _visible_body_nodes

def _nikl_header(root, url: str) -> dict | None:
    source = urlsplit(url)
    if (source.hostname not in {"www.korean.go.kr", "korean.go.kr"}
            or not re.fullmatch(r"/nkview/nklife/\d{4}_\d+/[^/]+\.html?", source.path)):
        return None
    body = _first(root.xpath("//body"))
    if body is None:
        return None
    titles = body.xpath('./p[@align="center"]//font[@size="4"]|./center//font[@size="5"]')
    title = _first(titles)
    if title is None or not 2 <= len(_text(title)) <= 250:
        return None
    title_block = next((parent for parent in title.iterancestors() if parent.getparent() is body), title)
    byline = None
    for candidate in body.xpath('./div[@align="right"]|./p[@align="right"]'):
        if 0 < body.index(candidate) - body.index(title_block) <= 3 and len(_text(candidate)) <= 250:
            byline = candidate
            break
    raw_byline = _text(byline) if byline is not None else ""
    author = None
    if "/" in raw_byline:
        candidate = raw_byline.split("/", 1)[0].strip()
        if re.fullmatch(r"[가-힣]{2,6}", candidate):
            author = candidate
    else:
        match = re.fullmatch(r"([가-힣]{2,6})\s+.*(?:대학교|교수|연구원|학과).*", raw_byline)
        if match:
            author = match[1]
    return {"title": _text(title), "author": author, "byline": raw_byline,
            "title_source": "NIKL legacy article centered font size 4/5 heading",
            "author_source": "NIKL legacy article adjacent right-aligned byline"}


def _prepare_nikl(body, header: dict):
    content = copy.deepcopy(body)
    for title in content.xpath('./p[@align="center"]//font[@size="4"]|./center//font[@size="5"]'):
        if _text(title) == header["title"]:
            block = next((parent for parent in title.iterancestors() if parent.getparent() is content), title)
            heading = lxml_html.Element("h1")
            heading.text, heading.tail = header["title"], block.tail
            block.getparent().replace(block, heading)
            break
    for paragraph in content.xpath('.//p[@align="center"]'):
        value = _text(paragraph)
        if (len(value) < 180 and paragraph.xpath(".//b")
                and re.match(r"^(?:[IVXLCDM]+\.|\d+\.|참\s*고\s*문\s*헌)", value)):
            heading = lxml_html.Element("h2")
            heading.text, heading.tail = value, paragraph.tail
            paragraph.getparent().replace(paragraph, heading)
    for call in content.xpath('.//sup[starts-with(@id,"sup_u")]'):
        suffix = call.get("id", "")[5:]
        if not suffix.isdigit():
            continue
        note = _first(content.xpath('.//div[@id="sup_d' + suffix + '"]'))
        if note is None:
            continue
        label = _text(call)
        for child in list(call):
            call.remove(child)
        call.text = None
        link = lxml_html.Element("a", href="#sup_d" + suffix)
        link.set("data-local-footnote-call", "true")
        link.text = label
        call.append(link)
        # A one-cell table is the source popup's container, not a data table.
        # Preserve actual multi-cell/nested tables if a different note uses one.
        for table in list(note.xpath(".//table")):
            if len(table.xpath(".//tr")) == 1 and len(table.xpath(".//td|.//th")) == 1:
                for wrapper in reversed(list(table.iter())):
                    if wrapper.tag in {"table", "tbody", "tr", "td", "th"}:
                        wrapper.drop_tag()
        note.attrib.pop("style", None)
        note.tag = "blockquote"
        marker = lxml_html.Element("a", id="sup_d" + suffix)
        marker.set("data-local-footnote-target", "true")
        heading = lxml_html.Element("p")
        heading.text = "주석 " + label
        note.insert(0, heading)
        note.insert(0, marker)
    # Several old articles omit closing </dd>; lxml nests their bibliography
    # items. Restore sibling entries in observed order without changing text.
    for definition_list in content.xpath(".//dl"):
        for item in list(definition_list.xpath(".//dd")):
            if item.getparent() is not None and item.getparent().tag == "dd":
                definition_list.append(item)
    return content


_EXCELSIOR_PRINT_PROMPT = (
    "After completing this activity, you may download or print a completion report that summarizes your results. "
    "To save a PDF copy of the report, click below and follow instructions for your browser."
)
_EXCELSIOR_PRINT_TABS = {"Edge", "Firefox", "Google Chrome", "Internet Explorer", "Safari"}


def _excelsior_lesson_entry(root, content, source_article, url: str):
    """Bind an Excelsior WordPress lesson entry to its captured page identity."""
    source = urlsplit(url)
    if (source.scheme != "https" or source.netloc != "owl.excelsior.edu" or source.query or source.fragment
            or not re.fullmatch(r"/(?:[a-z0-9-]+/)*[a-z0-9-]+/?", source.path)):
        return None
    canonicals = root.xpath('//head/link[@rel="canonical"]/@href')
    expected = "https://owl.excelsior.edu" + source.path.rstrip("/")
    if len(canonicals) != 1 or canonicals[0].rstrip("/") != expected:
        return None
    if (source_article.tag != "article"
            or not {"type-page", "status-publish"}.issubset(source_article.get("class", "").split())
            or not source_article.xpath('parent::div[' + _classes("hu-pad") + ']/parent::main[@id="content"]')):
        return None
    entries = content.xpath('./div[' + _classes("entry") + ' and ' + _classes("themeform") + ']')
    return entries[0] if len(entries) == 1 else None


def _excelsior_h5p_ids(entry) -> list[str]:
    return list(dict.fromkeys(
        iframe.get("data-content-id")
        for iframe in entry.xpath('./div[' + _classes("h5p-iframe-wrapper") + ']/iframe['
                                  + _classes("h5p-iframe") + ' and @src="about:blank"]')
        if re.fullmatch(r"[0-9]+", iframe.get("data-content-id", ""))
        and iframe.get("id") == "h5p-iframe-" + iframe.get("data-content-id")
    ))


def _clean_excelsior_grammar(entry, url: str) -> bool:
    """Remove a verified grammar printing widget while keeping the transcript."""
    if not re.fullmatch(r"/grammar-essentials/(?:[a-z0-9-]+/){1,2}[a-z0-9-]+/?", urlsplit(url).path):
        return False
    transcript = entry.xpath('./div[' + _classes("su-spoiler") + '][./div['
                             + _classes("su-spoiler-title") + ' and normalize-space(.)="Transcript"]]/div['
                             + _classes("su-spoiler-content") + '][.//p[normalize-space()]]')
    if len(transcript) != 1:
        return False
    panels = entry.xpath('./div[' + _classes("su-spoiler") + '][./div['
                         + _classes("su-spoiler-title") + ' and normalize-space(.)="Printing and Download Instructions"]]')
    if len(panels) == 1:
        panel = panels[0]
        tabs = panel.xpath('./div[' + _classes("su-spoiler-content") + ']/div['
                           + _classes("su-tabs") + ']/div[' + _classes("su-tabs-nav") + ']/span')
        if len(tabs) == len(_EXCELSIOR_PRINT_TABS) and {_text(tab) for tab in tabs} == _EXCELSIOR_PRINT_TABS:
            prompt = panel.getprevious()
            if prompt is not None and prompt.tag == "p" and not len(prompt) and _text(prompt) == _EXCELSIOR_PRINT_PROMPT:
                prompt.drop_tree()
            panel.drop_tree()
            return True
    return False


def _prepare_excelsior_lesson_paragraphs(entry) -> None:
    for reference in entry.xpath('.//div[' + _classes("style-apa-mla-reference") + ']'
                                 '[em][not(ancestor::pre or ancestor::code)]'
                                 '[not(.//div or .//p or .//ul or .//ol or .//table or .//figure)]'):
        if (reference.text or "").strip():
            # A div with an inline bibliography paragraph can lose its leading text.
            reference.tag = "p"
    for label in entry.xpath('.//div[' + _classes("teal-example") + '][not(ancestor::pre or ancestor::code)]'
                             '/div[' + _classes("example") + ']/strong[not(*) and normalize-space()]'):
        example = label.getparent()
        following = label.getnext()
        label_text = label.text or ""
        prose = label.tail or ""
        if (label.getprevious() is None and not (example.text or "").strip()
                and label_text.strip() and prose.strip()
                and (label_text[-1].isspace() or prose[0].isspace())
                and (following is None or following.tag in {"ul", "ol"})):
            # The single paragraph keeps the authored separator on either
            # side of the label boundary, including nonbreaking spaces.
            intro = lxml_html.Element("p")
            example.insert(0, intro)
            intro.append(label)


def _excelsior_h5p_sources(root, content_ids: list[str]) -> list[dict]:
    """Identify saved H5P payload strings without reading their activity content."""
    prefix = "H5PIntegration = "
    locator = '//script[not(@src) and starts-with(normalize-space(.), "H5PIntegration =")]'
    scripts = root.xpath(locator)
    if len(scripts) != 1:
        return []
    script = (scripts[0].text or "").strip()
    if len(script) > 512_000 or not script.startswith(prefix) or not script.endswith(";"):
        return []
    try:
        integration = json.loads(script[len(prefix):-1])
    except (ValueError, RecursionError):
        return []
    contents = integration.get("contents") if isinstance(integration, dict) else None
    if not isinstance(contents, dict):
        return []
    found = []
    for content_id in content_ids:
        key = "cid-" + content_id
        item = contents.get(key)
        payload = item.get("jsonContent") if isinstance(item, dict) else None
        if not isinstance(payload, str) or not payload.strip():
            continue
        try:
            utf8 = payload.encode("utf-8")
        except UnicodeEncodeError:
            continue
        found.append({
            "content_id": content_id, "script_xpath": locator,
            "source_field": f"H5PIntegration.contents[{key!r}].jsonContent",
            "source_value_type": "string", "characters": len(payload), "utf8_bytes": len(utf8),
            "utf8_sha256": sha256(utf8).hexdigest(), "status": "embedded_source_present_but_unread",
        })
    return found


def _rmit_lesson_body(root, url: str):
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    if parts.hostname != "learninglab.rmit.edu.au" or path not in {
        "/referencing/quoting", "/writing-fundamentals/writing-paragraphs/usage-linking-words",
        "/writing-fundamentals/writing-sentences/sentence-length",
    }:
        return None
    canonical = root.xpath('/html/head/link[@rel="canonical"]/@href')
    if len(canonical) != 1 or canonical[0].rstrip("/") != "https://learninglab.rmit.edu.au" + path:
        return None
    columns = root.xpath('//main[@id="theme-main"]/div[@id="page-content"]/div/div['
                         + _classes("col-xl-8") + '][a[@id="main-content"]][h1][p[' + _classes("lead") + ']]')
    if len(columns) != 1:
        return None
    body = copy.deepcopy(columns[0])
    linking = path.endswith("/usage-linking-words")
    sentence_length = path.endswith("/sentence-length")
    if linking:
        headings = body.xpath('./div/h2[@id="head-common-linking-words-and-phrases-1"]'
                             '/button[@aria-controls="body-common-linking-words-and-phrases-1"]')
        cards = body.xpath('./div/div[@id="body-common-linking-words-and-phrases-1"]'
                           '[@aria-labelledby="head-common-linking-words-and-phrases-1"]'
                           '//div[' + _classes("card-body") + '][h3][ul/li]')
        if len(headings) != 1 or not cards:
            return None
        headings[0].drop_tag()  # The button contains the actual lesson section title.
        highlight_regions = body.xpath('./blockquote/p')
    elif sentence_length:
        highlight_regions = body.xpath('./div[' + _classes("highlight-text") + '][div[' + _classes("key")
                                       + ']/ul/li]/div[' + _classes("content") + ']')
        if len(highlight_regions) != 1 or not _text(highlight_regions[0]):
            return None
        highlight_regions[0].tag = "p"  # The source stores the example as one text block.
        for intro in body.xpath('./p[' + _classes("visually-hidden") + ']'):
            if _text(intro).startswith("Screen reader users, this text uses visual highlights"):
                intro.drop_tree()
    elif body.xpath('./h2[normalize-space(.)="How to insert a direct quote"]/following-sibling::*[2][self::ol][li]'):
        highlight_regions = []
    else:
        return None
    for region in highlight_regions:
        for highlight in region.xpath('.//span[' + _classes("highlight-1") + ' or ' + _classes("highlight-2") + ']'):
            for cue in highlight.xpath('./span[' + _classes("visually-hidden") + ']'):
                if _text(cue) in {"Screen reader users, this is a linking word.",
                                  "Screen reader users, this is a combined sentence.",
                                  "Screen reader users, this is a short sentence."}:
                    badge = cue.getprevious()
                    if badge is not None and badge.tag == "sup" and badge.get("aria-hidden") == "true":
                        if sentence_length and _text(badge) in {"1", "2"}:
                            badge.tag, badge.text = "span", " [" + _text(badge) + "]"
                        elif linking and _text(badge) == "1":
                            badge.drop_tree()
                    cue.drop_tree()
            highlight.tag = "strong"
    for node in body.xpath('./div[@id="additional-info"]/div[@id="embedModal" or '
                           + _classes("keyword-embed-contain") + ']|./div[@id="additional-info"]/hr'):
        node.drop_tree()
    for card in body.xpath('./div[@id="additional-info"]/blockquote[' + _classes("complex") + ']'
                           '/a[@href][div[h3]][not(.//a)]'):
        # A multi-block HTML link cannot be serialized as one Markdown link.
        heading = card.xpath('./div/h3')[0]
        link = lxml_html.Element("a", href=card.get("href"))
        link.text, heading.text = heading.text, None
        for node in list(heading):
            link.append(node)
        heading.append(link)
        card.drop_tag()
    return body


def _purdue_owl_lesson_body(root, url: str):
    """Select the observed static lesson, without OWL's nested layout articles."""
    parts = urlsplit(url)
    if (parts.hostname != "owl.purdue.edu"
            or not re.fullmatch(r"/owl/(?:[^/.]+/)*[^/.]+\.html", parts.path)
            or PurePosixPath(parts.path).name.lower() == "index.html"):
        return None
    articles = root.xpath('//main[@id="main"]/section[' + _classes("content__content") + ']'
                          '/article[' + _classes("row") + ']/article[@id="content__main"]'
                          '[@role="main"][' + _classes("content__main") + ']')
    if len(articles) != 1:
        return None
    headings = articles[0].xpath('./h1[@id="main-heading"]')
    lessons = articles[0].xpath('./section[' + _classes("content__group") + ']'
                                '[' + _classes("printarea") + ']')
    if (len(headings) != 1 or not _text(headings[0]) or len(lessons) != 1
            or not any(_text(paragraph) for paragraph in lessons[0].xpath('./p'))):
        return None
    # The siblings are breadcrumbs and print branding/legal information, while
    # the authored explanation, handout links and video live in this section.
    body = lxml_html.Element("section")
    body.append(copy.deepcopy(headings[0]))
    body.append(copy.deepcopy(lessons[0]))
    return body


_GITHUB_BLOB_LANGUAGES = {
    ".md": ("Markdown", ""), ".markdown": ("Markdown", ""), ".txt": ("Text", "text"),
    ".py": ("Python", "python"), ".js": ("JavaScript", "javascript"), ".ts": ("TypeScript", "typescript"),
    ".json": ("JSON", "json"), ".html": ("HTML", "html"), ".css": ("CSS", "css"),
    ".sh": ("Shell", "sh"), ".go": ("Go", "go"), ".rs": ("Rust", "rust"),
}
_GITHUB_PAYLOAD_LIMIT = 4 * 1024 * 1024
_GITHUB_SOURCE_LIMIT = 1024 * 1024
_GITHUB_MAX_LINES = 20_000
_GITHUB_FILE_PATH = re.compile(r"/([\w.-]+)/([\w.-]+)/blob/(.+)", re.ASCII)
_GITHUB_BLOB_CONTRACT = "github_blob_v1"
_SCRIBD_DOCUMENT_PATH = re.compile(r"^/document/\d+(?:/|$)")
_SCRIBD_DOCUMENT_CONTRACT = "scribd_document_v1"
_GITHUB_MARKDOWN_COMMENT = re.compile(r"<!--(?!>|->)(?:(?!<!--|--!?>).)*-->", re.S)
_GITHUB_MARKDOWN_HTML = re.compile(r"(?i)<(?:[/!?]|[a-z][\w-]*(?=[\s/>]))")
_GITHUB_MARKDOWN_ACTIVE_LINK = re.compile(
    r"(?:\](?:\(|:)<?|<)(?:javascript|vbscript|data):", re.I,
)


def _github_safe_markdown(source):
    # The typed blob is still untrusted. Keep normal Markdown and source
    # comments, but leave any raw HTML or unsafe destination unverified.
    without_comments = _GITHUB_MARKDOWN_COMMENT.sub(lambda match: match[0][4:-3], source)
    destinations = re.sub(r"[\x00-\x20\x7f]+|\\(?=:)", "", unescape(without_comments))
    return (not _GITHUB_MARKDOWN_HTML.search(without_comments)
            and not _GITHUB_MARKDOWN_ACTIVE_LINK.search(destinations))


def _github_line_payload(app, target):
    declared = app.xpath('./script[@type="application/json" and @data-target="react-app.embeddedData"]')
    if len(declared) != 1 or not declared[0].text or len(declared[0].text) > _GITHUB_PAYLOAD_LIMIT:
        raise ValueError("payload_missing_or_oversized")

    def unique_fields(items):
        fields = dict(items)
        if len(fields) != len(items):
            raise ValueError("duplicate_payload_field")
        return fields

    payload = json.loads(declared[0].text, object_pairs_hook=unique_fields)["payload"]
    layout = payload["codeViewLayoutRoute"]
    view = payload["codeViewBlobLayoutRoute"]
    blob = view["blob"]
    repo, ref, path = layout["repo"], layout["refInfo"], layout["path"]
    owner, name, target_relative = _GITHUB_FILE_PATH.fullmatch(unquote(target.path)).groups()
    if (not isinstance(path, str) or not isinstance(ref["name"], str)
            or any(part in {"", ".", ".."} for value in (path, ref["name"]) for part in value.split("/"))
            or re.search(r"[\\\x00-\x20\x7f?#]", path + ref["name"])
            or target_relative != ref["name"] + "/" + path
            or view["path"] != path or view["refInfo"]["name"] != ref["name"]
            or not re.fullmatch(r"[0-9a-f]{40}", ref["currentOid"])
            or view["refInfo"]["currentOid"] != ref["currentOid"]
            or repo["name"].casefold() != name.casefold() or repo["ownerLogin"].casefold() != owner.casefold()
            or repo["public"] is not True or repo["private"] is not False or layout["currentUser"] is not None
            or PurePosixPath(path).name != blob["displayName"]):
        raise ValueError("payload_identity_mismatch")
    initial = urlsplit(app.get("initial-path", ""))
    display = urlsplit(blob["displayUrl"])
    if (initial.scheme or initial.netloc or initial.fragment or unquote(initial.path) != unquote(target.path)
            or display.scheme != "https" or display.netloc.lower() != "github.com"
            or unquote(display.path) != unquote(target.path)):
        raise ValueError("payload_url_mismatch")
    header = blob["headerInfo"]
    if (blob["viewable"] is not True or blob["isPlain"] is not True or blob["truncated"] is not False
            or blob["large"] is not False or blob["renderImageOrRaw"] is not False or blob["image"] is not False
            or header["isGitLfs"] is not False or header["mode"] != "file"):
        raise ValueError("payload_not_complete_public_text")
    language, fence_lang = _GITHUB_BLOB_LANGUAGES[PurePosixPath(path).suffix.lower()]
    if blob["language"] != language:
        raise ValueError("payload_language_mismatch")
    lines = payload["codeViewBlobLayoutRoute.StyledBlob"]["rawLines"]
    counts = header["lineInfo"]
    if (not isinstance(lines, list) or not 0 < len(lines) <= _GITHUB_MAX_LINES
            or counts["truncatedLoc"] != str(len(lines))
            or any(not isinstance(line, str) or re.search(r"[\x00-\x08\x0a-\x1f\x7f]", line) for line in lines)
            or counts["truncatedSloc"] != str(sum(bool(line.strip()) for line in lines))
            or sum(map(len, lines)) + len(lines) > _GITHUB_SOURCE_LIMIT):
        raise ValueError("payload_line_count_or_size")
    source = "\n".join(lines)
    raw = source.encode("utf-8")
    prefix = header["shortPath"]
    if not raw.strip() or len(raw) + 1 > _GITHUB_SOURCE_LIMIT or not re.fullmatch(r"[0-9a-f]{7,40}", prefix):
        raise ValueError("payload_size_or_blob_id")
    # rawLines does not record a terminal newline. Accept only the exact join
    # whose Git blob hash agrees with the displayed blob ID, with or without LF.
    matches = [value for value in (raw, raw + b"\n") if sha1(
        f"blob {len(value)}\0".encode("ascii") + value, usedforsecurity=False,
    ).hexdigest().startswith(prefix)]
    if len(matches) != 1:
        raise ValueError("payload_blob_id_mismatch")
    if not fence_lang and not _github_safe_markdown(source):
        raise ValueError("payload_active_markdown")
    source = matches[0].decode("utf-8")
    if fence_lang:
        fence = "`" * max(3, max((len(run) + 1 for run in re.findall(r"`+", source)), default=3))
        source = fence + fence_lang + "\n" + source + ("" if source.endswith("\n") else "\n") + fence + "\n"
    return source, {"adapter": "github-public-file", "source_scope": "public_blob_raw_lines",
                    "repository": f"{owner}/{name}", "path": path, "ref": ref["name"],
                    "commit_oid": ref["currentOid"], "blob_id_prefix": prefix, "language": language,
                    "source_line_count": len(lines), "source_sha256": sha256(matches[0]).hexdigest()}


def html_source_contract(url: str) -> str | None:
    """Revision of a source-specific HTML extraction contract, when applicable."""
    target = urlsplit(url)
    if (target.scheme == "https" and target.netloc.lower() == "github.com"
            and _GITHUB_FILE_PATH.fullmatch(unquote(target.path))):
        return _GITHUB_BLOB_CONTRACT
    if (target.netloc.lower() in {"scribd.com", "www.scribd.com"}
            and _SCRIBD_DOCUMENT_PATH.match(unquote(target.path))):
        return _SCRIBD_DOCUMENT_CONTRACT
    return None


def _select_github_blob(root, url):
    target = urlsplit(url)
    apps = root.xpath('//main//react-app[@app-name="code-view"]')
    if len(apps) == 1 and _body_visible(apps[0]) and not any(
        _body_access_limited(node) for node in apps[0].iterdescendants()
    ):
        try:
            return _github_line_payload(apps[0], target)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            pass
    # Avoid falling back to flattened code-view chrome and line gutters.
    return "", {"adapter": "github-public-file", "source_scope": "unverified_file_wrapper"}


def _public_metadata_text(node, *, include_disclosures=False):
    visible = copy.deepcopy(node)
    disclosures = _public_disclosures(visible, node, authored=True) if include_disclosures else None
    # This wrapper label is explicitly non-authored metadata. Keep its visible
    # tails independently from the interrupted-clause policy for source text.
    _prune_body_subtree(visible, True, disclosures, False, omissions=set(), interrupted=None)
    collapsed = (disclosures and bool(visible.xpath(f'.//details[@{_DISCLOSURE_ATTRIBUTE}="collapsed_by_default"]')))
    return _text(visible), bool(collapsed)


def _select_generated_description(root):
    wrappers = root.xpath('//*[@data-e2e="center-col-desktop-metadata"]')
    descriptions, labeled_wrapper = [], False
    for wrapper in wrappers:
        markers = wrapper.xpath('.//*[@data-e2e="ai-enhanced-tag"]')
        # A hidden marker still identifies a generated-content wrapper. Only
        # the visible label can be emitted as attribution.
        labeled_wrapper |= bool(markers)
        labels = [node for node in markers if _body_visible(node)]
        prose = _visible_body_nodes(wrapper, './/*[@data-e2e="description"]')
        titles = _visible_body_nodes(wrapper, './/h1[@data-e2e="doc_page_title"]/following-sibling::p[1]')
        if len(labels) == len(prose) == len(titles) == 1:
            label, _ = _public_metadata_text(labels[0])
            title, _ = _public_metadata_text(titles[0])
            description, collapsed = _public_metadata_text(prose[0], include_disclosures=True)
            if label and description and title:
                descriptions.append((label, description, title, collapsed))
    if not labeled_wrapper:
        return None
    if len(set(descriptions)) != 1:
        return None, {}
    label, description, title, collapsed = descriptions[0]
    return title, {"generated_description": {
        "label": label, "text": description[:4000], "truncated": len(description) > 4000,
        "source": "Scribd document wrapper", "source_scope": "generated_description",
        "authored_document_text": False,
        **({"contains_collapsed_by_default": True} if collapsed else {}),
    }}


def _file_wrapper_page(title, adapter, encoding_info, warnings, *, scope, markdown="", metadata=None, quality=None):
    limited = not markdown
    if limited:
        from ._html_markdown import _AuthoredBodyMarkdownConverter

        converter = _AuthoredBodyMarkdownConverter()
        identity = converter.escape(_SPACE.sub(" ", title).strip(), set())
        markdown = "## Document identity metadata (authored body unavailable)\n\n" + identity
    return {
        "title": title, "authors": [], "published_at": None, "encoding": encoding_info,
        "markdown": markdown,
        "engine": adapter, "representation": adapter, "content_scope": scope, "full_text": not limited,
        "content_kind": "metadata_observation" if limited else "public_file_source",
        "structured_metadata": metadata or {},
        "quality": {"method": "structural", "adapter": adapter, "source_scope": scope,
                    "status": "metadata_only" if limited else "extracted", "source_reviewed": False,
                    **({"body_usable": False} if limited else {}), **(quality or {})},
        "links": [], "resources": [], "warnings": warnings,
    }


def _uvu_handout_figures(content, url: str) -> dict:
    """Find teaching examples with captions next to the picture in UVU's handouts."""
    parts = urlsplit(url)
    if (parts.scheme != "https" or parts.netloc != "www.uvu.edu" or parts.query or parts.fragment
            or parts.path not in {"/writingcenter/handouts/author-date.html",
                                  "/writingcenter/handouts/notes-and-bibliography.html",
                                  "/writingcenter/handouts/mla-format.html"}
            or content.tag != "main" or content.get("id") != "content-wrap"):
        return {}
    figures = {}
    for node in content.xpath('.//div[' + _classes("region") + ']//p[' + _classes("text-center") + ']/img[@alt]'):
        source = node.get("src", "")
        if not node.get("alt", "").strip() or not re.fullmatch(
                r"/writingcenter/images/handouts/[a-z0-9_.-]+\.(?:png|svg|jpe?g|webp)", source, re.I):
            continue
        caption = node.getparent().getnext()
        if caption is not None and caption.tag == "p" and re.match(r"^(?:Figure|Fig\.)\s+\d+\.?\s+\S", _text(caption)):
            figures[node] = _text(caption)[:1500]
    return figures


def _sep_article_regions(content, url: str):
    source = urlsplit(url)
    if (source.scheme != "https" or source.netloc != "plato.stanford.edu" or source.query or source.fragment
            or not re.fullmatch(r"/entries/[a-z0-9-]+/?", source.path)):
        return None
    entries = content.xpath('.//div[@id="article"]/div[@id="article-content"]/div[@id="aueditable"][h1]')
    if len(entries) != 1:
        return None
    main = entries[0].xpath('./div[@id="main-text"]')
    bibliography = entries[0].xpath('./div[@id="bibliography"]')
    preamble = entries[0].xpath('./div[@id="preamble"]')
    return (main[0], bibliography[0], preamble[0]) if len(main) == len(bibliography) == len(preamble) == 1 else None


def _join_source_line_wraps(blocks, pattern) -> None:
    for block in blocks:
        # Touch the text in the paragraph or item, and the text after any
        # inline child. Text inside code, links or rendered math stays intact.
        for node, attribute in [(block, "text"), *((child, "tail") for child in block)]:
            text = getattr(node, attribute)
            if text:
                setattr(node, attribute, pattern.sub(" ", text))


def _prepare_sep_prose(main, bibliography, preamble) -> list:
    normal_prose = '[not(ancestor-or-self::*[self::pre or self::code or contains(@style,"white-space")])]'
    paragraphs = preamble.xpath('.//p' + normal_prose) + main.xpath('.//p' + normal_prose)
    references = bibliography.xpath('.//li' + normal_prose)
    arithmetic_wrap = re.compile(r"(?<=\d)[ \t]*\r?\n[ \t]*(?=\+[ \t]*\d+[ \t]*=[ \t]*\d+\b)")
    terminal_year_wrap = re.compile(r"(?<=,)[ \t]*\r?\n[ \t]*(?=[12][0-9]{3}\.[ \t\r\n]*$)")
    _join_source_line_wraps(paragraphs, arithmetic_wrap)
    _join_source_line_wraps(references, terminal_year_wrap)
    marks = []
    for block in paragraphs + references:
        for node in block.xpath('./*[self::strong or self::em or self::b or self::i][not(*)][normalize-space()]'):
            before = node.getprevious()
            left = (before.tail if before is not None else block.text) or ""
            right = node.tail or ""
            text = node.text
            # Markdown emphasis cannot open on punctuation after a word or
            # close on punctuation before a word in these source positions.
            if ((left and left[-1].isalnum() and category(text[0]).startswith(("P", "S")))
                    or (right and right[0].isalnum() and category(text[-1]).startswith(("P", "S")))):
                marks.append(node)
    return marks


def _source_answer_markers(content) -> list[dict]:
    markers = []
    for node in content.xpath('.//*[' + _classes("correctness-icon-correct") + ' or '
                              + _classes("correctness-icon-wrong") + ']'):
        correct = "correctness-icon-correct" in node.get("class", "").split()
        label = _first(node.xpath("ancestor::label[1]"))
        option = _SPACE.sub(" ", label.text_content()).strip() if label is not None else ""
        option = re.sub(r"\s*(?:check|close)\s*$", "", option).strip()
        node.text = " [원문 정답 표시: " + ("정답" if correct else "오답") + "] "
        for child in list(node):
            node.remove(child)
        markers.append({"option": option[:1000], "correct": correct,
                        "source": "page correctness-icon class", "is_user_answer": False})
    return markers


def _research_square_metadata_content(metadata):
    """Keep the verified title, DOI and status if the body was not available."""
    content = lxml_html.Element("section")
    etree.SubElement(content, "h1").text = metadata["observed_title"]
    doi = "https://doi.org/" + metadata["observed_doi"]
    paragraph = etree.SubElement(content, "p")
    etree.SubElement(paragraph, "a", href=doi).text = doi
    for line in metadata.get("visible_publication_status", []):
        if line != doi:
            etree.SubElement(content, "p").text = line
    return content
