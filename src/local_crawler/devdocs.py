"""Static, bounded documentation discovery and exact-source section retrieval.

No model, translation, browser, or external crawling service is invoked. The
caller owns the SafeFetcher and optional archive callbacks. TTLs are in hours.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
from importlib.resources import files
import inspect
import json
import re
import time
import unicodedata
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

from defusedxml import ElementTree as ET

from ._parser_workers import ParserSlot, run_parser
from ._preserved_table import navigation_prefix, preserved_table_ranges
from .acquire import Acquired, acquire, kind_of, represent
from .admissions import admissions_context
from .browser import js_shell_signals
from .doc_cache import SizedCache
from .doc_sections import _sha
from .doc_selection import ADMISSION_QUERY_ALIASES, select_sections
from .doc_terms import _matching_tokens, _ranking_tokens, rank_candidates
from .document_types import attachment_filename, document_suffix, reject_unsupported_binary
from .documents import PDF_QUOTE_HOLD, is_pdf_extraction, pdf_quotation_limits
from .errors import CrawlerError, error_code
from .extraction import extract_html_page
from .korean_match import AUXILIARY_WEIGHT, auxiliary_terms
from .markdown_source import markdown_alternates
from .network import CrawlerNetworkError, guard_redirects, network_status_code, normalize_url, url_in_scope
from .query_intent import build_query_plan, intent_diagnostics, rank_web_candidates
from .read_budget import ReadBudget, metadata_only_profile
from .response_projection import text_quote_hold
from .review_registry import annotate_reviewed_page
from .site_navigation import embedded_from_tree, navigation_from_tree, navigation_tree
from .urls import absolute_url

QUERY_SECONDS = 90
RESPONSE_BYTES = 48 * 1024
MAX_DISCOVERY_REQUESTS = 8
MAX_DISCOVERY_BYTES = 10 * 1024 * 1024
MAX_LLMS_BYTES = 1024 * 1024
MAX_LLMS_LINKS = 2000
MAX_SITEMAP_URLS = 5000
MAX_SITEMAP_CHILDREN = 5
_DOC_LINK_EXT_RE = re.compile(r"\.(?:hwp|xlsx?|pptx?|zip|png|jpe?g|gif|mp4|md|mdx|json|jsonl|txt|xml)$", re.I)
_DOC_TITLE_EXT_RE = re.compile(r"\.(?:pdf|docx|epub|hwpx|hwp)(?:$|[\s)])", re.I)
_DOC_QUERY_EXT_RE = re.compile(r"\.(?:pdf|docx|epub|hwpx|hwp)$", re.I)
_LLMS_LINK_RE = re.compile(r"(?m)^\s*[-*]?\s*\[([^\]]+)\]\(([^\s)]+)\)(?:\s*:\s*(.*))?")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _retrieval_range(pages):
    """Compare acquisition instants while retaining each citation's original offset."""
    stamps = sorted((p["retrieved_at"] for p in pages if "retrieved_at" in p), key=datetime.fromisoformat)
    return {"earliest": stamps[0] if stamps else None, "latest": stamps[-1] if stamps else None}


def _size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _metadata_projection(value, maximum=1200):
    """Compact tool metadata only; the complete archive evidence is retained."""
    if _size(value) <= maximum:
        return copy.deepcopy(value)
    if isinstance(value, dict):
        result = {"metadata_truncated": True}
        preferred = ("status", "cache_source_revalidation", "encoding_uncertain", "body_usable", "body_usable_reasons",
                     "full_text", "limited", "partial", "text_fidelity_verified",
                     "source_completeness_verified", "scientific_validity_verified", "layout_preserved",
                     "ocr_supported", "confidence", "engine", "limitations", "warnings",
                     "pages_total", "pages_extracted", "page_ranges")
        for key in dict.fromkeys((*preferred, *value)):
            if key not in value:
                continue
            remaining = maximum - _size(result) - len(key.encode("utf-8")) - 10
            if remaining < 8:
                break
            candidate = _metadata_projection(value[key], min(350, remaining))
            if isinstance(candidate, dict) and set(candidate) == {"metadata_truncated"}:
                continue
            if _size({**result, key: candidate}) <= maximum:
                result[key] = candidate
        return result
    if isinstance(value, list):
        result = []
        for item in value:
            remaining = maximum - _size(result) - 1
            if remaining < 8 or len(result) >= 32:
                break
            # Structured observations are atomic: preserve text/field/range
            # together rather than replacing them with empty truncation stubs.
            if _size(item) <= remaining:
                result.append(copy.deepcopy(item))
            elif isinstance(item, str):
                candidate = _metadata_projection(item, remaining)
                if _size([*result, candidate]) <= maximum:
                    result.append(candidate)
        return result
    return str(value).encode("utf-8")[:max(0, maximum - 8)].decode("utf-8", errors="ignore") + "…"


def _bounded(result: dict) -> dict:
    """Bound whole records while retaining each section's exact page context."""
    while _size(result) > RESPONSE_BYTES:
        # A visual follow-up must not displace the source or text reading hint.
        if pdf := next((row for row in reversed(result.get("pages", [])) if row.get("read_pdf_page_hint")), None):
            del pdf["read_pdf_page_hint"], pdf["visual_status"]
            continue
        target = next((key for key in ("sites", "entries", "not_selected_candidates", "rejected_pages")
                       if result.get(key)), None)
        page_index = None
        if target is None:
            linked = {(row["url"], row.get("content_sha256")) for row in result.get("sections", [])}
            page_index = next((index for index in range(len(result.get("pages", [])) - 1, -1, -1)
                if (result["pages"][index].get("source_url", result["pages"][index]["url"]),
                    result["pages"][index].get("content_sha256")) not in linked), None)
            target = "pages" if page_index is not None else "sections" if result.get("sections") else None
        if target is None:
            raise ValueError("Documentation response metadata exceeds the response limit.")
        removed = result[target].pop(page_index) if page_index is not None else result[target].pop()
        result["truncated"] = True
        result.setdefault("warnings", [])
        if "response_byte_limit" not in result["warnings"]:
            result["warnings"].append("response_byte_limit")
        if target in {"entries", "sites"}:
            result["next_offset"] = result.get("offset", 0) + len(result[target])
        if "sections" in result:
            result["status"] = "partial"
        if target == "sections":
            result["continue"] = {"url": removed["url"], "offset": removed["char_range"][0]}
    return result


class CachedHTMLScopeUnavailable(CrawlerError):
    """A retained HTML extraction cannot support automated source selection."""

    code = "cached_html_source_scope_unavailable"


def _parser_error_details(exc) -> dict:
    """A transport message that resembles a parser diagnostic is still private."""
    if not isinstance(exc, CrawlerError) or isinstance(exc, CrawlerNetworkError):
        return {}
    if exc.diagnostic:
        return {"error_code": exc.diagnostic}
    return {"error_code": "encrypted_document_unsupported"} if exc.error_code == "encrypted_document" else {}


def _clean_link(raw: str, base: str, scopes: list[str]) -> str | None:
    clean = absolute_url(raw, base)
    return clean if clean and any(url_in_scope(clean, scope) for scope in scopes) else None


def _document_link(url: str, title="") -> bool:
    if document_suffix(url, "", b"") or _DOC_LINK_EXT_RE.search(urlsplit(url).path):
        return True
    if _DOC_TITLE_EXT_RE.search(title):
        return True
    try:
        return any(_DOC_QUERY_EXT_RE.search(value)
                   for _, value in parse_qsl(urlsplit(url).query, max_num_fields=100))
    except ValueError:
        return False


def _index_links(response, title, source, root, scopes):
    """Return plain link data without handing a mutable DOM to the caller."""
    tree = navigation_tree(response.content, response.url, content_type=response.content_type)
    if tree is None:
        raise CrawlerError("unsupported HTML index", code="unsupported")
    titles = tree.xpath("//title/text()")
    page_title = titles[0].strip() if titles else ""
    if source == "seed_link":
        context_title = title or page_title
    else:
        context_title = " | ".join(filter(None, [title, page_title]))
    links = []

    def collect(target, title, description, source):
        if clean := _clean_link(target, root, scopes):
            links.append((clean, title[:500], description[:1000], source))

    for node in tree.xpath("//a[@href]")[:5000]:
        try:
            target = urljoin(response.url, node.get("href"))
        except ValueError as exc:
            # Preserve earlier in-scope results and the original discovery error.
            return links, exc
        collect(target, " ".join(node.itertext()).strip(),
                context_title if document_suffix(target, "", b"") else "", source)
    for row in navigation_from_tree(tree, response.url):
        collect(row["url"], "", "", row["source"])
    for row in embedded_from_tree(tree, response.url):
        collect(row["url"], context_title, context_title, row["source"])
    return links, None


async def _discover(budget, errors, root, scopes, hints, query="", *, entries=None, sitemap_only_filter=None,
                    text_semaphore=None):
    text_semaphore = text_semaphore or ParserSlot()
    entries = entries if entries is not None else []
    seen = set()
    sitemap_count = 0

    def add_clean(clean, title, description, source, lastmod=None):
        nonlocal sitemap_count
        if not clean or clean in seen or len(entries) >= MAX_SITEMAP_URLS + MAX_LLMS_LINKS + 5000:
            return
        if source == "sitemap":
            sitemap_count += 1
            if sitemap_count > MAX_SITEMAP_URLS:
                budget.limits.append("sitemap_url_limit")
                return
        seen.add(clean)
        entries.append({"url": clean, "title": title[:500], "description": description[:1000],
                        "source": source, "lastmod": lastmod})

    def add(raw, title="", description="", source="link", lastmod=None):
        add_clean(_clean_link(raw, root, scopes), title, description, source, lastmod)

    async def add_index(response, title, source):
        links, error = await run_parser(text_semaphore, _index_links, response, title, source, root, scopes)
        for link in links:
            add_clean(*link)
        if error is not None:
            raise error

    if hints.get("include_root"):
        add(root, hints.get("root_title", ""), hints.get("root_description", ""), source="registered_root")
    for seed in hints.get("seed_urls", [])[:100]:
        if isinstance(seed, dict):
            add(seed.get("url", ""), seed.get("title", ""), seed.get("description", ""), source="registry_seed")
        elif isinstance(seed, str):
            add(seed, source="registry_seed")
    origin = root.split("/", 3)[:3]
    origin = "/".join(origin) + "/"
    llms = hints.get("llms_txt", [urljoin(root.rstrip("/") + "/", "llms.txt"), urljoin(origin, "llms.txt")])
    sitemaps = hints.get("sitemap", [urljoin(origin, "sitemap.xml")])
    for endpoint in dict.fromkeys(llms):
        if budget.calls >= MAX_DISCOVERY_REQUESTS - 1:
            budget.limits.append("discovery_request_limit")
            break
        if not url_in_scope(endpoint, origin):
            continue
        try:
            response = await budget.fetch(endpoint, scope_prefix=origin, max_bytes=MAX_LLMS_BYTES)
            text = response.content.decode("utf-8-sig", errors="strict")
            count = 0
            for match in _LLMS_LINK_RE.finditer(text):
                count += 1
                if count > MAX_LLMS_LINKS:
                    budget.limits.append("llms_link_limit")
                    break
                add(urljoin(endpoint, match.group(2)), match.group(1), match.group(3) or "", "llms")
        except Exception as exc:
            errors.append({"url": endpoint, "status": error_code(exc), "stage": "llms"})
    if hints.get("robots_sitemap_hints"):
        for target in budget.cached_sitemaps(root)[:5]:
            clean = _clean_link(target, root, scopes)
            if clean and url_in_scope(clean, origin) and clean not in sitemaps:
                sitemaps = [*sitemaps, clean]
    children = []
    for endpoint in dict.fromkeys(sitemaps):
        if budget.calls >= MAX_DISCOVERY_REQUESTS - 1:
            budget.limits.append("discovery_request_limit")
            break
        try:
            response = await budget.fetch(endpoint, scope_prefix=origin)
            xml = ET.fromstring(response.content)
            name = xml.tag.rsplit("}", 1)[-1]
            if name == "sitemapindex":
                locations = [node.text for node in xml.findall("{*}sitemap/{*}loc") if node.text]
                if len(locations) > MAX_SITEMAP_CHILDREN:
                    budget.limits.append("sitemap_child_limit")
                children.extend(locations[:MAX_SITEMAP_CHILDREN])
            elif name == "urlset":
                for item in xml.findall("{*}url"):
                    add(item.findtext("{*}loc", ""), source="sitemap", lastmod=item.findtext("{*}lastmod"))
            else:
                raise CrawlerError("unsupported sitemap root", code="unsupported")
        except Exception as exc:
            errors.append({"url": endpoint, "status": error_code(exc), "stage": "sitemap"})
    for endpoint in dict.fromkeys(children):
        if budget.calls >= MAX_DISCOVERY_REQUESTS - 1:
            budget.limits.append("sitemap_child_limit")
            break
        if sitemap_only_filter is not None and not sitemap_only_filter(endpoint):
            continue
        if not url_in_scope(endpoint, origin):
            continue
        try:
            response = await budget.fetch(endpoint, scope_prefix=origin)
            xml = ET.fromstring(response.content)
            if xml.tag.rsplit("}", 1)[-1] == "sitemapindex":
                budget.limits.append("sitemap_depth_limit")
                continue
            if xml.tag.rsplit("}", 1)[-1] != "urlset":
                raise CrawlerError("unsupported sitemap root", code="unsupported")
            for item in xml.findall("{*}url"):
                add(item.findtext("{*}loc", ""), source="sitemap", lastmod=item.findtext("{*}lastmod"))
        except Exception as exc:
            errors.append({"url": endpoint, "status": error_code(exc), "stage": "sitemap"})
    if sitemap_only_filter is not None:
        # Filtered crawl_docs checks and fetches the seed through its own page queue.
        return entries
    # Seed links are a fallback and supplement, never unbounded breadth-first crawl.
    followed = {root}
    if budget.calls < MAX_DISCOVERY_REQUESTS and not _document_link(root):
        try:
            response = await budget.fetch_within(root, scopes)
            followed.add(response.url)
            reject_unsupported_binary(response.content, response.content_type, response.url, response.headers)
            await add_index(response, hints.get("root_title"), "seed_link")
        except Exception as exc:
            errors.append({"url": root, "status": error_code(exc), "stage": "seed"})
    # Opt-in bounded link expansion for institutional indexes without a useful
    # sitemap. Query-specific maps get separate cache keys. Every read shares
    # the same eight-request/byte/time budget, scope checks and robots policy.
    depth = min(2, max(0, hints.get("link_depth", 0)))
    frontier = list(entries)
    for level in range(depth):
        next_frontier = []
        ranked = rank_candidates(frontier, query) if query else frontier
        for row in ranked:
            target = row["url"]
            if target in followed or budget.calls >= MAX_DISCOVERY_REQUESTS:
                continue
            if _document_link(target, row.get("title", "")):
                continue
            followed.add(target)
            try:
                response = await budget.fetch_within(target, scopes)
                mime = response.content_type.split(";", 1)[0].strip().lower()
                if mime not in {"text/html", "application/xhtml+xml", ""}:
                    continue
                reject_unsupported_binary(response.content, response.content_type, response.url, response.headers)
                followed.add(response.url)
                before = len(entries)
                await add_index(response, row.get("title"), "index_link")
                next_frontier.extend(entries[before:])
            except Exception as exc:
                errors.append({"url": target, "status": error_code(exc), "stage": "index_link"})
            # Reserve part of the discovery budget for the next depth.
            if len(followed) >= 1 + 2 * (level + 1):
                if any(item["url"] not in followed for item in ranked):
                    budget.limits.append("index_link_limit")
                break
        frontier = next_frontier
    if depth and frontier and budget.calls >= MAX_DISCOVERY_REQUESTS:
        budget.limits.append("discovery_request_limit")
    return entries


async def discover_docs(fetcher, root_url: str, *, scopes=None, discovery=None, query="",
                        sitemap_only_filter=None, text_semaphore=None) -> dict:
    """Bounded discovery. A sitemap-only filter guards child maps and skips seed HTML."""
    root = normalize_url(root_url)
    scopes = [normalize_url(scope) for scope in (scopes or [root])]
    if not any(url_in_scope(root, scope) for scope in scopes):
        raise CrawlerError("root_url is outside scopes", code="redirect_out_of_scope")
    budget = ReadBudget(fetcher, max_calls=MAX_DISCOVERY_REQUESTS, max_bytes=MAX_DISCOVERY_BYTES,
                        call_limit="discovery_request_limit", byte_limit="discovery_byte_limit")
    entries, errors = [], []
    try:
        async with asyncio.timeout(90):
            await _discover(budget, errors, root, scopes, discovery or {}, query, entries=entries,
                            sitemap_only_filter=sitemap_only_filter, text_semaphore=text_semaphore)
    except TimeoutError:
        budget.limits.append("total_timeout")
    return {"entries": entries, "truncated": bool(budget.limits),
            "discovery": {"requests": budget.calls, "bytes": budget.charged,
                          "downloaded_bytes": budget.received, "estimated_bytes": budget.charged - budget.received,
                          "errors": errors, "limits_reached": list(dict.fromkeys(budget.limits))}}


@lru_cache(maxsize=1)
def _packaged_registry_text() -> str:
    return files("local_crawler").joinpath("devdocs_sites.json").read_text(encoding="utf-8")


_ARCHIVE_NOT_LOADED = object()
_DENIALS = frozenset((
    "robots_disallowed", "robots_unavailable", "robots_pacing_limit", "redirect_out_of_scope", "too_large",
    "budget_exhausted", "download_byte_limit", "challenge", "login_required", "access_denied", "source_host_stopped"))


def _html_anchors(page, got, scopes):
    """The canonical address and the heading anchors that the page itself declares."""
    response, canonical, anchors = got.response, got.response.url, {}
    try:
        if page.get("quality", {}).get("complex_tables"):
            if spans := preserved_table_ranges(page, response):
                page["preserved_table_ranges"] = spans
        tree = navigation_tree(response.content, response.url, page=got.page)
        if tree is None:
            raise CrawlerError("unsupported HTML anchors", code="unsupported")
        if page.get("preserved_table_ranges"):
            introduction = page["markdown"][:page["preserved_table_ranges"][0][0]]
            if prefix := navigation_prefix(tree, introduction):
                page["table_navigation_end"] = prefix
        for node in tree.xpath("//*[self::h1 or self::h2 or self::h3 or self::h4 or self::h5 or self::h6][@id]"):
            anchors[" ".join(node.itertext()).strip().rstrip("¶").strip()] = node.get("id")
        for node in tree.xpath("//link[@href]"):
            if "canonical" in node.get("rel", "").lower().split():
                canonical = _clean_link(node.get("href"), response.url, scopes) or response.url
    except (ValueError, TypeError):
        pass
    return canonical, anchors


def _denied(exc) -> bool:
    """A refusal or a spent budget stands for the document, whichever of its representations was asked."""
    return error_code(exc) in _DENIALS or network_status_code(exc) in {403, 429}


def _on_origin(scopes, url):
    origin = "/".join(url.split("/", 3)[:3]) + "/"
    return [scope for scope in scopes if url_in_scope(scope, origin)]


def _version_label(versioning, url):
    label = {"kind": versioning.get("kind", "unknown"), "value": None, "alias": False}
    if label["kind"] == "rolling_current":
        label["value"] = "rolling_current"
    elif label["kind"] == "path_segment":
        if match := re.search(versioning.get("pattern", r"(?!)"), urlsplit(url).path):
            label.update(value=match.group(1), alias=match.group(1) in versioning.get("aliases", []))
    return label


class DevDocs:
    def __init__(self, fetcher, *, get_cached=None, save_page=None,
                 extract_html=extract_html_page, max_download_bytes=10 * 1024 * 1024,
                 registry=None, save_original=None, document_semaphore=None, generic_link_depth=0,
                 pdf_page_view=None, text_semaphore=None, acquired=None):
        if type(generic_link_depth) is not int or generic_link_depth not in (0, 1):
            raise ValueError("generic_link_depth must be 0 or 1.")
        self.fetcher, self.get_cached, self.save_page = fetcher, get_cached, save_page
        self.acquired = acquired or (lambda url: None)
        self.extract_html = extract_html
        self.max_download_bytes = max_download_bytes
        self.save_original = save_original
        self.pdf_page_view = pdf_page_view
        self.document_semaphore = document_semaphore or ParserSlot()
        self.text_semaphore = text_semaphore or ParserSlot()
        # Section indexing mutates this reader's _indexes cache. Serialize it
        # independently so a timed-out HTML parser cannot block partial results.
        self._section_slot = ParserSlot()
        self.generic_link_depth = generic_link_depth
        self.registry = registry if registry is not None else json.loads(_packaged_registry_text())["sites"]
        self._pages, self._maps, self._indexes = SizedCache(), SizedCache(), SizedCache()

    def _scope(self, site, root_url):
        entry = None
        if site:
            entry = next((row for row in self.registry if site == row["id"] or site in row.get("aliases", [])), None)
            if entry is None:
                if site in {"web", "primary_sources", "met"}:
                    raise ValueError(f"'{site}' is a research_web discovery source, not a site profile; "
                                     f"use research_web(..., sources=['{site}']).")
                raise ValueError("Unknown documentation site.")
        if not site and not root_url:
            raise ValueError("Specify site or root_url.")
        scopes = [normalize_url(scope) for scope in entry["scopes"]] if entry else [normalize_url(root_url)]
        root = normalize_url(root_url) if root_url else scopes[0]
        if not any(url_in_scope(root, scope) for scope in scopes):
            raise ValueError("root_url is outside the registered scopes.")
        verified = bool(entry and entry.get("verification", {}).get("status") == "verified"
                        and entry["verification"].get("robots_allowed") is True
                        and entry["verification"].get("sample_query_passed") is True
                        and entry.get("official_basis", {}).get("checked_at"))
        return entry, root, scopes, {"site": entry["id"] if entry else None,
            "root_url": root, "scopes": scopes,
            "official_status": "registry_verified" if verified else "user_supplied_unverified",
            **({"registry_verification": copy.deepcopy(entry.get("verification", {}))} if entry else {}),
            **({"site_kind": entry["kind"], "access_policy": entry.get("access_policy", "check_current_terms"),
                "access_note": entry.get("access_note"), "policy_urls": entry.get("policy_urls", [])}
               if entry and entry.get("kind") else {})}

    @staticmethod
    def _ttl(ttl_hours):
        if type(ttl_hours) is not int or not 0 <= ttl_hours <= 720:
            raise ValueError("ttl_hours must be an integer from 0 to 720.")

    async def _mapping(self, entry, root, scopes, ttl_hours, query=""):
        discovery = copy.deepcopy((entry or {}).get("discovery") or {})
        if entry is None and self.generic_link_depth:
            discovery["link_depth"] = self.generic_link_depth
            discovery["robots_sitemap_hints"] = True
        if (entry or {}).get("access_policy") == "metadata_only":
            candidates = [root, *(entry or {}).get("policy_urls", [])]
            rows = [{"url": url, "title": "", "description": "", "source": "registry_metadata", "lastmod": None}
                    for url in dict.fromkeys(candidates) if _clean_link(url, root, scopes)]
            return {"entries": rows, "truncated": False,
                    "discovery": {"requests": 0, "errors": [], "limits_reached": [],
                                  "metadata_only": True, "note": entry.get("access_note")}}
        focus = query if discovery.get("link_depth") else ""
        key = (root, tuple(scopes), json.dumps(discovery, sort_keys=True, separators=(",", ":")), focus)
        cached = self._maps.get(key)
        if ttl_hours and cached and time.time() - cached[0] < ttl_hours * 3600:
            self._maps.move_to_end(key)
            result = copy.deepcopy(cached[1])
            result["discovery"]["requests"] = 0
            result["discovery"]["cached"] = True
            return result
        result = await discover_docs(self.fetcher, root, scopes=scopes, discovery=discovery, query=focus,
                                     text_semaphore=self.text_semaphore)
        self._maps.put(key, (time.time(), copy.deepcopy(result)), 16)
        return result

    async def map_docs(self, site=None, root_url=None, filter="", limit=100, offset=0, ttl_hours=24):
        self._ttl(ttl_hours)
        if not isinstance(filter, str) or len(filter) > 500 or type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("filter must be <=500 characters; limit must be 1..500.")
        if type(offset) is not int or not 0 <= offset <= 10000:
            raise ValueError("offset must be 0..10000.")
        if not site and not root_url:
            needle = unicodedata.normalize("NFC", filter).casefold().strip()
            matches = [row for row in self.registry if not needle or needle in unicodedata.normalize(
                "NFC", " ".join(str(row.get(key, "")) for key in ("id", "name", "publisher", "kind", "aliases"))).casefold()]
            end = offset + limit
            return _bounded({"sites": copy.deepcopy(matches[offset:end]), "count": len(matches),
                             "total": len(matches), "offset": offset,
                             "next_offset": end if end < len(matches) else None,
                             "truncated": end < len(matches), "status": "ok"})
        entry, root, scopes, scope = self._scope(site, root_url)
        mapped = await self._mapping(entry, root, scopes, ttl_hours, filter)
        terms = set(_ranking_tokens(filter))
        auxiliary = auxiliary_terms(filter)
        rows = [row for row in mapped["entries"] if not terms or terms <= _matching_tokens(
            unquote(row["url"]) + " " + row["title"] + " " + row["description"], terms, auxiliary)[0]]
        end = offset + limit
        return _bounded({"status": "metadata_only" if mapped["discovery"].get("metadata_only") else
                         "partial" if mapped["truncated"] else "ok", "scope": scope,
                         "entries": rows[offset:end], "total": len(rows), "offset": offset,
                         "next_offset": end if end < len(rows) else None,
                         "truncated": mapped["truncated"] or end < len(rows), "discovery": mapped["discovery"]})

    def _cache(self, url, ttl_hours, *, archive_page=_ARCHIVE_NOT_LOADED):
        if not ttl_hours:
            return None
        # Window reads can extend the archive after our in-process copy was
        # made. Consult that authoritative snapshot before the memory cache.
        page = archive_page
        if page is _ARCHIVE_NOT_LOADED:
            page = (self.get_cached(url, ttl_hours)
                    if self.get_cached and not inspect.iscoroutinefunction(self.get_cached) else None)
        if page and page.get("devdocs") and page.get("markdown"):
            digest = _sha(page["markdown"])
            raw_hash = page["devdocs"].get("raw_sha256")
            original_hash = page.get("original", {}).get("sha256")
            profiled_url = page["devdocs"].get("response_url")
            if (page["devdocs"].get("content_sha256", digest) != digest
                    or (raw_hash and original_hash and raw_hash != original_hash)
                    or (profiled_url and profiled_url != page.get("final_url", page.get("url")))):
                self._pages.pop(url, None)
                return None
            fetched = datetime.fromisoformat(page["devdocs"]["retrieved_at"]).timestamp()
            self._pages.put(url, (fetched, copy.deepcopy(page)), 32)
            return page
        if page is not None:
            # A fresh non-devdocs acquisition supersedes this cached profile.
            self._pages.pop(url, None)
            return None
        cached = self._pages.get(url)
        if cached and time.time() - cached[0] < ttl_hours * 3600:
            digest = _sha(cached[1]["markdown"])
            if cached[1].get("devdocs", {}).get("content_sha256", digest) != digest:
                self._pages.pop(url, None)
                return None
            self._pages.move_to_end(url)
            return copy.deepcopy(cached[1])
        return None

    def _check_refresh_policy(self, url):
        if metadata_only_profile(url, self.registry):
            raise CrawlerNetworkError("HTML refresh left the permitted body scope.", code="redirect_out_of_scope",
                url=url)

    async def _stored_page(self, url, scopes, ttl_hours):
        """The saved page, if every address on its way is one that this request may read."""
        archive_page = None
        if ttl_hours and self.get_cached:
            if inspect.iscoroutinefunction(self.get_cached):
                archive_page = await self.get_cached(url, ttl_hours)
            else:
                archive_page = await asyncio.to_thread(self.get_cached, url, ttl_hours)
        cached = self._cache(url, ttl_hours, archive_page=archive_page)
        if not cached:
            return None
        # A page acquired under a broader scope may have redirected or
        # selected a canonical representation outside this request's scope.
        final = cached.get("final_url") or url
        locations = [final, *(step[key] for step in cached.get("navigation", []) for key in ("from", "to"))]
        for location in locations:
            if not any(url_in_scope(location, allowed) for allowed in scopes):
                raise CrawlerError("Cached document is outside the requested documentation scope.",
                    code="redirect_out_of_scope")
            if cached.get("navigation"):
                self._check_refresh_policy(location)
        canonical = (cached.get("devdocs") or {}).get("canonical_url")
        if canonical and not any(url_in_scope(canonical, allowed) for allowed in scopes):
            # Like a fresh HTML read, cite the in-scope response rather
            # than a broader canonical alias. Preserve the stored evidence.
            cached = copy.deepcopy(cached)
            cached["devdocs"]["canonical_url"] = final
        return cached

    async def _acquire(self, url, target, scopes, budget, attempts, *, after=None) -> Acquired:
        """One representation of `url`. `after` is the page that a refresh led to and that announced `target`.

        What follows a refresh stays on its origin, never returns to an address it came from and never enters a
        metadata-only profile, HTTP redirects included.
        """
        came_from = ({after.response.url, *(step[key] for step in after.navigation for key in ("from", "to"))}
                     if after and after.navigation else set())
        seen = {*attempts, *came_from}
        visited = set(seen)
        attempts.append(target)

        def admit(address):
            if address in visited:
                raise CrawlerNetworkError("HTML refresh loop.", code="redirect_error", url=address)
            # A budget that reports the blocking profile itself speaks first.
            budget._check_destination(address)
            self._check_refresh_policy(address)

        async def get(address, limit):
            if address == target and not came_from:
                response = await budget.fetch_within(address, scopes, max_bytes=limit)
            else:
                if address != target:
                    attempts.append(address)
                admit(address)
                with guard_redirects(admit):
                    response = await budget.fetch(address, max_bytes=limit, scope_prefix=next(
                        scope for scope in _on_origin(scopes, address) if url_in_scope(address, scope)))
                admit(response.url)     # injected fetchers know no guard
            visited.update((address, response.url))
            return response

        def in_scope(address):
            if not any(url_in_scope(address, scope) for scope in scopes):
                raise CrawlerError("HTML refresh left the requested documentation scope.", code="redirect_out_of_scope")

        return await acquire(
            target, get, max_bytes=after.remaining if came_from else self.max_download_bytes, slot=self.text_semaphore,
            check=in_scope, received=lambda: (self.acquired(url), _now()), seen=seen)

    async def _represent(self, got, target, url) -> dict:
        """The page record of the response for `target`, a representation of `url`."""
        response = got.response
        # The refreshed page does not inherit the hints of the page it replaced.
        alternate = target != url and not got.navigation
        named = urlsplit(response.url if got.navigation else target).path.endswith(".md")
        kind = kind_of(got, markdown_hint=alternate or named)
        if alternate and kind == "html":
            raise CrawlerError("The Markdown alternate is an HTML page.", code="unsupported")
        page = await represent(got, kind, text_slot=self.text_semaphore, document_slot=self.document_semaphore,
                               max_bytes=self.max_download_bytes, extract_html=self.extract_html)
        if kind == "html":
            if not page.get("markdown", "").strip():
                shell = await run_parser(self.text_semaphore, js_shell_signals, response.content,
                                         url=response.url, content_type=response.content_type)
                raise CrawlerError("js_shell: empty HTML body" if shell else "empty HTML body",
                                   code="js_shell" if shell else "empty")
            page.setdefault("representation", "html-extracted")
        elif kind == "document":
            page["representation"] = "document-extracted"
            filename = attachment_filename(response.headers)
            if filename and not page.get("title"):
                page.update(title=filename, title_provenance="content_disposition_filename_hint")
        else:
            page.setdefault("representation", page["engine"])
            page["title"] = page.get("title") or response.url.rsplit("/", 1)[-1]
        return page

    async def _read_source(self, url, scopes, rule, budget):
        """(response, page, addresses asked): a known Markdown alternate, else the page or the one it announces."""
        attempts = []
        for target in dict.fromkeys([*markdown_alternates(url, scopes, rule=rule), url]):
            asked = len(attempts) + 1
            try:
                got = await self._acquire(url, target, scopes, budget, attempts)
                page = await self._represent(got, target, url)
                break
            except Exception as exc:
                # A followed refresh supersedes the address, so another representation of it is no way back.
                if target == url or len(attempts) > asked or _denied(exc):
                    raise
        if not got.is_html:
            return got, page, attempts
        response = got.response
        near = _on_origin(scopes, response.url) if got.navigation else scopes
        announced = await run_parser(self.text_semaphore, markdown_alternates, response.url, near,
                                     headers=response.headers, page=got.page)
        target = next((address for address in announced if address not in attempts), None)
        if target is None or budget.stop_reason() or not got.remaining:
            return got, page, attempts
        try:
            other = await self._acquire(url, target, near, budget, attempts, after=got)
            markdown = await self._represent(other, target, url)
            if markdown["representation"] != "markdown-source":
                raise CrawlerError("The announced alternate is not Markdown.", code="unsupported")
        except Exception as exc:
            page.setdefault("warnings", []).append("Markdown alternate rejected: " + error_code(exc))
            return got, page, attempts
        other.navigation = got.navigation
        return other, markdown, attempts

    async def _page(self, url, scopes, entry, ttl_hours, budget):
        """The page, its state and, for a fresh read, what was acquired, which is no part of the page data."""
        if not any(url_in_scope(url, scope) for scope in scopes):
            raise CrawlerError("URL is outside the requested documentation scope.", code="redirect_out_of_scope")
        if cached := await self._stored_page(url, scopes, ttl_hours):
            return cached, "cached", None
        entry = entry or {}
        alternate = entry.get("markdown_alternate", {})
        got, page, attempts = await self._read_source(
            url, scopes, alternate.get("rule") if alternate.get("verified") else None, budget)
        response, headers = got.response, got.response.headers
        acquisition, obtained = got.receipt
        if got.suffix and self.save_original:
            parameters = inspect.signature(self.save_original).parameters
            options = {"requested_url": url} if "requested_url" in parameters else {}
            if "fetched_at" in parameters:
                # The immutable sidecar and the archived row identify one acquisition.
                options["fetched_at"] = datetime.fromisoformat(obtained).timestamp()
            page["original"] = await asyncio.to_thread(self.save_original, response, got.suffix, **options)
        context = admissions_context(page, response.url)
        if context is not None:
            page["admissions_context"] = context
        canonical, anchors = response.url, {}
        if page["representation"] in {"html-extracted", "html-mediawiki"}:
            near = _on_origin(scopes, response.url) if got.navigation else scopes
            canonical, anchors = await run_parser(self.text_semaphore, _html_anchors, page, got, near)
        page.update(url=url, final_url=response.url, fetched_at=obtained, cached=False)
        if got.navigation:
            page["navigation"] = got.navigation
        page["devdocs"] = {"representation": page["representation"], "retrieved_at": obtained,
            "response_url": response.url,
            "http_last_modified": headers.get("last-modified"), "http_etag": headers.get("etag"),
            "content_language": headers.get("content-language"), "content_sha256": _sha(page["markdown"]),
            "raw_sha256": hashlib.sha256(response.content).hexdigest(),
            "version_label": _version_label(entry.get("versioning", {}), response.url),
            "canonical_url": canonical, "anchors": anchors, "attempted_urls": attempts}
        if self.save_page:
            pending = copy.deepcopy(page)
            saved = self.save_page(acquisition.bind(pending) if acquisition else pending)
            if isinstance(saved, dict):
                page = saved
                page["devdocs"]["content_sha256"] = _sha(page["markdown"])
        self._pages.put(url, (time.time(), copy.deepcopy(page)), 32)
        if acquisition and not self.save_page:
            # research_web defers the write. Never put this receipt in the cache.
            page = acquisition.bind(page)
        return page, "read", got

    def select_sections(self, loaded, query, **options):
        """Rank the sections of `loaded` pages; their index is kept for the next request."""
        return select_sections(loaded, query, indexes=self._indexes, archived=bool(self.save_page), **options)

    async def query_docs(self, query, site=None, root_url=None, urls=None, max_pages=5,
                         max_sections=6, max_chars_per_section=4000, ttl_hours=24, *,
                         context=None, must_include=None, exclude_terms=None, entity_type="any"):
        self._ttl(ttl_hours)
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 2000:
            raise ValueError("query must contain 1..2000 characters.")
        for name, value, lower, upper in (("max_pages", max_pages, 1, 8), ("max_sections", max_sections, 1, 10),
                                          ("max_chars_per_section", max_chars_per_section, 500, 12000)):
            if type(value) is not int or not lower <= value <= upper:
                raise ValueError(f"{name} must be {lower}..{upper}.")
        if urls is not None and (not isinstance(urls, list) or not 1 <= len(urls) <= 10
                                 or not all(isinstance(url, str) for url in urls)):
            raise ValueError("urls must be a list of 1..10 URLs.")
        entry, root, scopes, scope = self._scope(site, root_url)
        plan = build_query_plan(query, context=context, must_include=must_include,
            exclude_terms=exclude_terms, entity_type=entity_type, scoped=True,
            aliases=ADMISSION_QUERY_ALIASES if (entry or {}).get("kind") == "admissions" else None)
        enforce = bool(context or must_include or exclude_terms or entity_type != "any" or entry is None)
        if (entry or {}).get("access_policy") == "metadata_only":
            mapped = await self._mapping(entry, root, scopes, ttl_hours, query)
            return {"status": "metadata_only", "scope": scope, "discovery": mapped["discovery"],
                    "pages": [], "sections": [], "not_selected_candidates": mapped["entries"],
                    "truncated": False, "warnings": [entry.get("access_note", "Review current access policy.")]}
        terms = set(_ranking_tokens(query))
        admission_alias = bool((entry or {}).get("kind") == "admissions" and "모집요강" in terms)
        if admission_alias:
            terms.add("모집안내")
        budget, mapped, page_rows, candidates = (
            ReadBudget(self.fetcher, max_calls=max_pages, call_limit="page_request_limit"), {}, [], [])
        loaded, warnings = [], []
        deadline = time.monotonic() + QUERY_SECONDS
        try:
            async with asyncio.timeout(QUERY_SECONDS):
                if urls is not None:
                    candidates = []
                    for raw in urls:
                        clean = _clean_link(raw, root, scopes)
                        if clean is None:
                            raise CrawlerError("Requested URL is outside the documentation scope.",
                                code="redirect_out_of_scope")
                        if clean not in [item["url"] for item in candidates]:
                            candidates.append({"url": clean, "title": "", "description": ""})
                else:
                    mapped = await self._mapping(entry, root, scopes, ttl_hours, query)
                    candidates = mapped["entries"]
                    candidates = rank_candidates(candidates, query + (" 모집안내" if admission_alias else ""))
                    if enforce:
                        candidates, _ = rank_web_candidates(candidates, plan, use_provider_prior=False)
                targets = [row for row in candidates if not enforce or urls is not None
                           or row.get("intent_alignment", {}).get("eligible", True)]
                for candidate in targets[:max_pages]:
                    url = candidate["url"]
                    try:
                        page, status, _ = await self._page(url, scopes, entry, ttl_hours, budget)
                        page = annotate_reviewed_page(page)
                        meta = copy.deepcopy(page["devdocs"])
                        meta.pop("anchors", None)
                        meta.pop("attempted_urls", None)
                        age = max(0, time.time() - datetime.fromisoformat(meta["retrieved_at"]).timestamp())
                        page_rows.append({"url": url, "final_url": page.get("final_url", url), "status": status,
                                          **({"source_url": page["url"]} if page["url"] != url else {}),
                                          "cache_age_seconds": round(age, 3), "warnings": page.get("warnings", []),
                                          **({"encoding": page["encoding"]} if "encoding" in page else {}),
                                          **({"document_coverage": _metadata_projection(page["coverage"])} if "coverage" in page else {}),
                                          **({"extraction_quality": _metadata_projection(page["quality"])} if "quality" in page else {}),
                                          **({"full_text": _metadata_projection(page["full_text"])} if "full_text" in page else {}),
                                          **({"admissions_context": copy.deepcopy(page["admissions_context"])} if "admissions_context" in page else {}),
                                          **meta})
                        if is_pdf_extraction(page):
                            page_rows[-1].update(source_limits=pdf_quotation_limits(page),
                                section_omission_reason=PDF_QUOTE_HOLD,
                                read_document_hint={"url_or_path": page["url"]})
                            if page.get("page_window"):
                                page_rows[-1]["read_document_hint"]["pages"] = page["page_window"]
                            if PDF_QUOTE_HOLD not in warnings:
                                warnings.append(PDF_QUOTE_HOLD)
                            if self.pdf_page_view:
                                page_rows[-1].update(await run_parser(
                                    self.document_semaphore, self.pdf_page_view, page, page.get("page_window")))
                        elif hold := text_quote_hold(page):
                            page_rows[-1].update(quote_eligible=False, section_omission_reason=hold)
                            if hold not in warnings:
                                warnings.append(hold)
                        else:
                            loaded.append(page)
                    except Exception as exc:
                        page_rows.append({"url": url, "status": error_code(exc), **_parser_error_details(exc)})
                if not candidates:
                    warnings.append("no_document_candidates")
                if time.monotonic() >= deadline:
                    raise TimeoutError
                selected = await run_parser(
                    self._section_slot, self.select_sections, loaded, query, max_sections=max_sections,
                    max_chars_per_section=max_chars_per_section, plan=plan, deadline=deadline,
                    admission_alias=admission_alias, enforce_alignment=enforce)
        except TimeoutError:
            selected = {"sections": [], "continue": None, "warnings": ["total_timeout"],
                        "alignments": [], "rejected_pages": []}
        if "total_timeout" in selected["warnings"]:
            budget.limits.append("total_timeout")
        sections, continuation = selected["sections"], selected["continue"]
        warnings.extend(selected["warnings"])
        requested_years = plan.scope_request.wanted.get("academic_year")
        years = ({item["value"] for item in row.get("scope_evidence", ())
                  if item["kind"] == "academic_year"} or row["academic_years"] for row in sections)
        if requested_years and any(values and not requested_years.intersection(values) for values in years):
            warnings.append("academic_year_mismatch")
        failures = any(row["status"] not in {"read", "cached"} for row in page_rows)
        status = "ok" if sections else "no_relevant_sections"
        if failures or warnings or budget.limits or mapped.get("truncated"):
            status = ("partial" if loaded or any(row.get("section_omission_reason") for row in page_rows)
                      else "blocked" if any("robots" in row["status"] for row in page_rows) else "error")
        if enforce and candidates and not sections and not failures and not budget.limits and not warnings:
            status = "no_aligned_candidates"
        if not loaded and any("robots" in row["status"] for row in mapped.get("discovery", {}).get("errors", [])):
            status = "blocked"
        discovery = mapped.get("discovery", {"requests": 0, "errors": [], "limits_reached": []})
        return _bounded({"status": status, "scope": scope, "discovery": discovery, "pages": page_rows,
            "sections": sections, "not_selected_candidates": [row for row in candidates
                if row["url"] not in {page["url"] for page in page_rows}][:5],
            "intent_diagnostics": intent_diagnostics(plan, candidates, selected["alignments"]),
            "rejected_pages": selected["rejected_pages"],
            **({"continue": continuation} if continuation else {}),
            "as_of": _retrieval_range(page_rows),
            "query_normalization": {"tokens": sorted(terms), "numeric_equivalences": ["1M", "1000000", "1,000,000", "1 million"],
                                    "admissions_guide_alias": {"모집요강": ["모집안내", "모집 안내"]} if admission_alias else {},
                                    "hangul_infix": "NFC index-only; 2..32 Hangul syllables, at most 64 query terms; no stemming/translation",
                                    "auxiliary_matching": {"weight": AUXILIARY_WEIGHT, "max_terms": 64,
                                        "max_compact_chars": 32, "kinds": ["korean_spacefold", "letter_digit_boundary"]},
                                    "ranking_only": "conversational grammar excluded; exact identifiers plus lexical components"},
            "limits": {"discovery_requests": discovery["requests"], "page_requests": budget.calls,
                       "max_pages": max_pages, "max_sections": max_sections, "max_response_bytes": RESPONSE_BYTES},
            "truncated": bool(budget.limits or mapped.get("truncated")),
            "warnings": list(dict.fromkeys(warnings + budget.limits))})
