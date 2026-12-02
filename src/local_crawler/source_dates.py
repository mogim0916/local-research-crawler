"""Explicit publication/update observations from verified article date markup.

Publication fallback is deliberately limited to source templates inspected in
saved articles. Head article metadata and identity-matched JSON-LD updates are
kept separate; footer years and human-readable guesses are never candidates.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from urllib.parse import urljoin, urlsplit

from .source_public_domain_review import essay_publication_observations, select_essay_view

MAX_OBSERVATIONS = 100
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}(?:[Tt ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}(?::?\d{2})?)?)?\Z")
_ARTICLE_TYPES = {"Article", "NewsArticle", "BlogPosting", "ScholarlyArticle", "TechArticle", "WebPage"}
_EXCLUDED = re.compile(r"(?:^|[-_\s])(?:related|recommended|recommendations|sidebar|footer|teaser|promo|read-next)(?:$|[-_\s])", re.I)


def _class(name: str) -> str:
    return f'contains(concat(" ", normalize-space(@class), " "), " {name} ")'


def _normalize(raw: str) -> tuple[str | None, str | None, str | None]:
    """Return displayed ISO value, comparison identity and explicit precision."""
    value = raw.strip()
    if not _ISO.fullmatch(value):
        return None, None, None
    try:
        if len(value) == 10:
            normalized = date.fromisoformat(value).isoformat()
            return normalized, "date:" + normalized, "day"
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        normalized = parsed.isoformat()
        identity = ("instant:" + parsed.astimezone(timezone.utc).isoformat()
                    if parsed.tzinfo is not None else "local-time:" + normalized)
        return normalized, identity, "datetime"
    except ValueError:
        return None, None, None


def _observation(raw: str, source: str, **details) -> dict:
    raw = raw[:200]
    value, _, precision = _normalize(raw)
    return {"value": value, "raw": raw, "source": source, "precision": precision,
            "valid": value is not None, **details}


def _safe_primary_time(node, article) -> bool:
    for ancestor in node.iterancestors():
        if ancestor is article:
            return True
        if ancestor.tag in {"footer", "aside", "nav", "article"}:
            return False
        if _EXCLUDED.search((ancestor.get("class") or "") + " " + (ancestor.get("id") or "")):
            return False
    return False


def _primary_times(root, url: str) -> tuple[list[dict], list[dict]]:
    host = (urlsplit(url).hostname or "").lower()
    published, updated = [], []
    scopes = []
    if host in {"theconversation.com", "www.theconversation.com"}:
        for article in root.xpath('//article[@id="article"][contains(@itemtype,"schema.org/Article")]'):
            times = article.xpath('.//header//*[' + _class("timestamps") + ']//time[@itemprop]')
            scopes.append((article, times, "TheConversation article#article header .timestamps"))
    elif host in {"propublica.org", "www.propublica.org"} and urlsplit(url).path.startswith("/article/"):
        for article in root.xpath('//main[@id="main"]/article'):
            times = article.xpath('.//*[' + _class("entry-header") + ']//*['
                                  + _class("p-article-meta-1__pubdate") + ']//time[@datetime or @content]')
            scopes.append((article, times, "ProPublica main#main > article .entry-header .p-article-meta-1__pubdate"))
    else:
        pdr_essay = select_essay_view(root, url)
        if pdr_essay is not None:
            return essay_publication_observations(pdr_essay), updated
    for article, times, scope in scopes:
        for node in times:
            if not _safe_primary_time(node, article):
                continue
            props = set(node.get("itemprop", "").split())
            modified = "dateModified" in props
            publication = "datePublished" in props or (not props and scope.startswith("ProPublica"))
            if not modified and not publication:
                continue
            for attribute in ("datetime", "content"):
                raw = node.get(attribute)
                if not raw:
                    continue
                details = {"scope": scope, "attribute": attribute,
                           "path": node.getroottree().getpath(node)}
                if publication:
                    published.append(_observation(raw, "primary-article:datePublished", **details))
                if modified:
                    updated.append(_observation(raw, "primary-article:dateModified", **details))
    return published, updated


def _identity(value: str, base: str) -> str | None:
    try:
        parsed = urlsplit(urljoin(base, value))
        if parsed.scheme not in {"https", "http"} or not parsed.hostname:
            return None
        host = parsed.hostname.lower().removeprefix("www.")
        path = parsed.path.rstrip("/") or "/"
        return host + path + ("?" + parsed.query if parsed.query else "")
    except ValueError:
        return None


def _jsonld_updates(root, url: str) -> list[dict]:
    page_ids = {_identity(url, url)}
    source_host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    for canonical in root.xpath('//head/link[contains(concat(" ",normalize-space(@rel)," ")," canonical ")]/@href')[:10]:
        parsed = urlsplit(urljoin(url, canonical))
        if (parsed.hostname or "").lower().removeprefix("www.") == source_host:
            page_ids.add(_identity(canonical, url))
    page_ids.discard(None)
    candidates = []
    for script_index, node in enumerate(root.xpath('//script[@type="application/ld+json"]')[:20]):
        raw = node.text or ""
        if len(raw) > 256_000:
            continue
        try:
            value = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        queue = [(value, "$", 0)]
        checked = 0
        while queue and checked < 200:
            item, path, depth = queue.pop(0)
            checked += 1
            if depth > 6:
                continue
            if isinstance(item, list):
                queue.extend((child, f"{path}[{index}]", depth + 1) for index, child in enumerate(item[:100]))
            elif isinstance(item, dict):
                kinds = item.get("@type", [])
                kinds = [kinds] if isinstance(kinds, str) else kinds
                if isinstance(kinds, list) and any(kind in _ARTICLE_TYPES for kind in kinds if isinstance(kind, str)):
                    raw_date = item.get("dateModified")
                    if isinstance(raw_date, str):
                        identities = []
                        for key in ("@id", "url", "mainEntityOfPage"):
                            identity = item.get(key)
                            if isinstance(identity, dict):
                                identity = identity.get("@id") or identity.get("url")
                            if isinstance(identity, str):
                                identities.append(_identity(identity, url))
                        candidates.append((item, raw_date, identities, script_index, path))
                for key in ("@graph", "mainEntity", "mainEntityOfPage"):
                    if key in item:
                        queue.append((item[key], f"{path}.{key}", depth + 1))
    matched = [item for item in candidates if any(identity in page_ids for identity in item[2])]
    if not matched:
        unidentified = [item for item in candidates if not item[2]]
        # A sole typed article/page object can explicitly describe this page
        # without an ID. Do not choose among anonymous graph article objects.
        matched = unidentified if len(unidentified) == 1 else []
    return [_observation(raw, "json-ld:dateModified", script_index=index, path=path,
                         scope="identity-matched primary article/page" if identities else "sole typed article/page object")
            for _, raw, identities, index, path in matched]


def _choose(observations: list[dict], label: str) -> tuple[str | None, dict | None, bool, list[str]]:
    identities = {}
    for item in observations:
        if item["valid"]:
            _, identity, _ = _normalize(item["value"])
            identities.setdefault(identity, item)
    truncated = len(observations) > MAX_OBSERVATIONS
    ambiguous = len(identities) > 1 or truncated
    warnings = []
    if ambiguous:
        warnings.append(f"명시된 {label} 날짜가 서로 다르거나 관찰 상한을 넘었습니다. 날짜를 하나로 추정하지 않았습니다.")
    if any(not item["valid"] for item in observations):
        warnings.append(f"해석할 수 없는 명시 {label} 날짜 값을 관찰 정보에 남겼습니다.")
    selected = next(iter(identities.values())) if len(identities) == 1 and not ambiguous else None
    return (selected["value"] if selected else None,
            {key: value for key, value in selected.items() if key not in {"value", "valid"}}
            if selected else None, ambiguous, warnings)


def extract_source_dates(root, url: str) -> dict:
    """Return supplemental explicit dates; publication and update never mix."""
    published, primary_updates = _primary_times(root, url)
    updates = []
    for node in root.xpath("//head/meta[@content]"):
        key = (node.get("property") or node.get("name") or "").lower()
        if key in {"article:modified_time", "og:updated_time"}:
            updates.append(_observation(node.get("content", ""), "meta:" + key, scope="document head"))
    updates.extend(_jsonld_updates(root, url))
    updates.extend(primary_updates)
    publication, publication_source, publication_ambiguous, warnings = _choose(published, "발행")
    updated, updated_source, updated_ambiguous, update_warnings = _choose(updates, "수정")
    return {
        "microdata_published_at": publication,
        "microdata_date_provenance": publication_source,
        "publication_date_observations": published[:MAX_OBSERVATIONS],
        "publication_date_ambiguous": publication_ambiguous,
        "publication_date_observations_truncated": len(published) > MAX_OBSERVATIONS,
        "updated_at": updated,
        "updated_provenance": updated_source,
        "update_date_observations": updates[:MAX_OBSERVATIONS],
        "updated_date_ambiguous": updated_ambiguous,
        "update_date_observations_truncated": len(updates) > MAX_OBSERVATIONS,
        "warnings": list(dict.fromkeys(warnings + update_warnings)),
    }
