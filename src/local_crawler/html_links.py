"""Links, downloads and unresolved script targets of a page."""

from __future__ import annotations

import copy
import re
from pathlib import PurePosixPath
from urllib.parse import parse_qsl, urlsplit

from .document_formats import BY_SUFFIX, KNOWN
from .html_dom import MAX_LINKS, MAX_RESOURCES, _absolute_url, _first
from .html_facts import collect_links
from .scholarly_landing import classify_scholarly_landing
from .site_navigation import prune_navigation
from .source_kff_news import is_kff_documentcloud_embed
from .source_research_square import select_research_square

_DOCUMENTS = frozenset(suffix for suffix, item in KNOWN.items() if item.name != "image")
_OTHER_DOCUMENTS = frozenset("." + suffix for suffix in _DOCUMENTS - {"pdf"})
_FILE_NAME = re.compile(r"\.(" + "|".join(sorted(_DOCUMENTS, key=len, reverse=True)) + r")(?=$|[\s)\]}>'\"])", re.I)


def _resource_type(url: str, label: str, base: str, adapter: str) -> str | None:
    parsed = urlsplit(url)
    suffix = PurePosixPath(parsed.path).suffix.lower()
    lower = (label + " " + parsed.path).lower()
    if "transcript" in lower or "자막" in lower or "대본" in lower:
        return "transcript"
    if suffix == ".pdf" or (parsed.hostname == "arxiv.org" and parsed.path.startswith("/pdf/")):
        return "pdf"
    if suffix == ".zip" or suffix in _OTHER_DOCUMENTS:
        return suffix[1:]
    if suffix in {".mp4", ".webm", ".mov", ".m4v"} or parsed.hostname in {
        "youtube.com", "www.youtube.com", "youtu.be", "vimeo.com", "player.vimeo.com",
    }:
        return "video"
    if suffix in {".txt", ".srt", ".vtt"}:
        return "text" if suffix == ".txt" else "transcript"
    source = urlsplit(base)
    if adapter.startswith("mit-ocw"):
        course_root = "/".join(source.path.split("/")[:3]) + "/"
        if parsed.hostname == source.hostname and parsed.path.startswith(course_root):
            return "course_page"
    if adapter == "mit-course-reading" and parsed.hostname == source.hostname:
        course_root = "/".join(source.path.split("/")[:5]) + "/"
        if parsed.path.startswith(course_root):
            return "course_page"
    if adapter.startswith("stanford") and parsed.hostname == source.hostname:
        return "video" if re.search(r"\b(video|lecture)\b", lower) else "course_page"
    if adapter in {"yale-open-course", "cmu-teaching"} and parsed.hostname == source.hostname:
        return "course_page"
    if adapter == "openstax-textbook" and parsed.hostname == source.hostname:
        book_root = "/".join(source.path.split("/")[:3]) + "/pages/"
        if parsed.path.startswith(book_root):
            return "book_section"
        if parsed.path.startswith("/l/"):
            # OpenStax shortlinks may lead to audio, video or another learning
            # resource. Keep the observed label without guessing the target.
            return "learning_resource"
    if parsed.hostname == source.hostname and "/courses/" in parsed.path:
        return "course_page"
    return None


def _attachment_hint(anchor, url: str, label: str) -> dict | None:
    """Describe an explicit filename hint, without certifying downloaded bytes."""
    suffix = PurePosixPath(urlsplit(url).path).suffix.lower().lstrip(".")
    if suffix in _DOCUMENTS:
        candidates = [("url_path", "." + suffix)]
    else:
        candidates = [("download_attribute", anchor.get("download", "")), ("link_label", label)]
        try:
            parameters = parse_qsl(urlsplit(url).query, max_num_fields=100)
        except ValueError:
            parameters = []
        for key, value in parameters:
            if re.sub(r"[_-]", "", key).casefold() in {
                "filename", "downloadfilename", "originalfilename", "orgfilename", "origfilename",
                "attachmentfilename", "attachfilename", "fname", "furl",
            }:
                candidates.append(("url_query_filename", value))
    for source, value in candidates:
        match = _FILE_NAME.search(value)
        if match:
            kind = match.group(1).lower()
            hint = {"type": kind, "format_hint": kind, "format_hint_source": source,
                    "format_verified": False, "downloaded": False}
            if kind not in BY_SUFFIX:
                hint.update(parser_support="unsupported", unsupported_reason="optional_packages_missing")
            return hint
    return None


def _restrict_metadata_downloads(root, url, metadata, navigation, *, preprint=False):
    """Keep the original metadata-only classification, even when its link is withheld."""
    fields = ("same_version_pdf_candidates",) if preprint else ("full_text_links", "candidate_full_text_links")
    if not any(metadata.get(key) for key in fields):
        return
    targets = root.xpath(".//a[@href]|.//link[@href]|.//meta[@content]|.//object[@data]|.//iframe[@src]")
    if all(navigation.allows(node) for node in targets):
        return
    # A publisher's citation URL can differ from its link. Recheck its own
    # matching rules, never admit a new target or grant a broader text scope.
    view = prune_navigation(copy.deepcopy(root))
    public = {}
    if view is not None:
        if preprint:
            selected = select_research_square(view, url)
            if selected:
                public = selected[1]
        else:
            public = classify_scholarly_landing(view, url) or {}
    for key in fields:
        if key in metadata:
            metadata[key] = [item for item in metadata[key] if item in public.get(key, ())]


def _script_resource_diagnostics(root, navigation) -> tuple[list[dict], int, int]:
    """Keep unresolved source observations; never assemble or execute a URL."""
    unresolved = []
    script_links = 0
    for node in root.xpath('.//a[@href or @onclick]|.//button[@onclick]'):
        href = node.get("href", "").strip()
        handler = node.get("onclick", "").strip()
        script_href = re.sub(r"[\x00-\x20\x7f]", "", href).lower().startswith("javascript:")
        if (not handler and not script_href) or not navigation.allows(node):
            continue
        script_links += 1
        label = navigation.label(node) or node.get("title", "")
        observed = handler or href
        if len(unresolved) < 50 and re.search(
                r"download|filedown|downfile|첨부|다운로드|모집요강|\.(?:pdf|docx|epub|hwpx?)\b",
                label + " " + observed, re.I):
            unresolved.append({"label": label[:200], "reason": "script_navigation_unresolved",
                               "attribute": "onclick" if handler else "href",
                               "raw_attribute": observed[:200]})
    post_forms = sum(navigation.allows(form) for form in root.xpath('.//form[translate(@method,"POST","post")="post"]'))
    return unresolved, script_links, post_forms


def _links_and_resources(root, resource_root, url: str, adapter: str, navigation):
    links, _ = collect_links((anchor.get("href", "") for anchor in root.xpath(".//a[@href]") if navigation.allows(anchor)),
                             lambda href: _absolute_url(href, url), limit=MAX_LINKS)
    resources = []
    seen = set()
    row_labels = {}
    for anchor in resource_root.xpath(".//a[@href]"):
        href = anchor.get("href", "")
        if not href or href.startswith("#") or not navigation.allows(anchor):
            continue
        resolved = _absolute_url(href, url, fragment=True)
        if not resolved or resolved in seen:
            continue
        label = navigation.label(anchor) or anchor.get("title", "")
        kind = _resource_type(resolved, label, url, adapter)
        hint = _attachment_hint(anchor, resolved, label)
        # Keep established typed resources unchanged. Filename-only hints apply
        # to download endpoints or previously unsupported document extensions.
        inferred = hint if hint and kind in {None, "course_page", "book_section", "learning_resource"} else None
        if inferred:
            kind = inferred["type"]
        if not kind:
            continue
        if len(label) < 16 or label.casefold() in {"download", "pdf", "html", "zip", "watch video"}:
            row = _first(anchor.xpath("ancestor::tr[1]"))
            # Other column headings do not describe this attachment. Only
            # borrow context from a data row and keep its cell boundaries.
            if row is not None and row.find("td") is not None:
                if row not in row_labels:
                    parts = (navigation.label(cell) for cell in row.iterchildren("th", "td"))
                    row_labels[row] = " ".join(filter(None, parts))[:400]
                label = row_labels[row] or label
        resources.append({"url": resolved, "label": (label or PurePosixPath(urlsplit(resolved).path).name)[:500],
                          "type": kind, **(inferred or {})})
        seen.add(resolved)
    for media in resource_root.xpath(".//iframe[@src]|.//video[@src]|.//video/source[@src]|.//track[@src]"):
        if not navigation.allows(media):
            continue
        src = media.get("src", "")
        resolved = _absolute_url(src, url)
        if resolved and resolved not in seen:
            if (adapter == "kff-health-news-article" and media.tag == "iframe"
                    and is_kff_documentcloud_embed(src)):
                resources.append({"url": src, "label": "DocumentCloud embedded document (URL only)",
                                  "type": "document_embed", "source": "iframe@src",
                                  "provider": "DocumentCloud", "downloaded": False})
                seen.add(resolved)
                continue
            kind = _resource_type(resolved, media.get("title", ""), url, adapter)
            if kind == "video" or media.tag in {"video", "source", "track"}:
                is_caption = media.tag == "track"
                resources.append({"url": resolved,
                                  "label": media.get("label") or media.get("title") or
                                  ("Caption track (URL only)" if is_caption else "Embedded video (URL only)"),
                                  "type": "transcript" if is_caption else "video", "downloaded": False})
                seen.add(resolved)
    return links, resources[:MAX_RESOURCES], len(resources)
