#!/usr/bin/env python
"""Research-quality benchmark harness for the local crawler.

Three subcommands share one frozen spec directory (one ``<discipline>.json`` per discipline,
optionally ``news.json``):

* ``run``      execute search / fulltext / pages / news / longdoc tasks and write one JSON per task plus a
               scorecard. Evidence only: nothing here grades relevance.
* ``packets``  build BLIND judging packets from the search results of one or more runs.
* ``score``    turn filled judgments into P@10 / nDCG@10 and a run-vs-run comparison.

Definitions used throughout (also repeated in the scorecards):

* token estimate: every Hangul / CJK / kana character counts as one token, all other characters
  (including spaces and JSON punctuation) as one token per four characters, rounded up. It is a
  budgeting aid for model-driven use, not a tokenizer.
* response size: UTF-8 bytes / characters of the compact JSON (``separators=(",", ":")``,
  non-ASCII kept) of the full tool response.
* landmark match: DOI equal (case-insensitive), else normalized-title similarity >= 0.9 with
  the landmark's surname or an author alias and years within +-1 when both are known.
  Normalization: NFKD, casefold, combining marks removed, punctuation and symbols treated
  as spaces, whitespace collapsed.
* duplicate works in a top 10: records joined by shared DOI or normalized-title similarity
  >= 0.92; duplicates = records - clusters.
* P@10: relevant (grade >= 1) slots among ranks 1..10 divided by 10. nDCG@10 uses linear
  gains 0/1/2, DCG = sum(grade / log2(rank + 1)), the ideal ranking sorts the judged union of all
  compared runs for that query. A repeated work in one run earns credit only at its first rank.

Tests use fake services; no network is touched unless a real service is built.
"""

from __future__ import annotations

import argparse
import asyncio
import calendar
import difflib
import hashlib
import importlib.util
import inspect
import json
import math
import platform
import re
import statistics
import subprocess
import sys
import time
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

PHASES = ("search", "fulltext", "pages", "news", "longdoc")
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
DOI_RE = re.compile(r"10\.\d{4,9}/\S+\Z")
PAGE_WINDOW_RE = re.compile(r"([1-9][0-9]{0,8})(?:-([1-9][0-9]{0,8})?)?")
# ISO 639-1 column from the Library of Congress ISO 639-2 registration authority.
# https://www.loc.gov/standards/iso639-2/ISO-639-2_utf-8.txt (2026-12-04)
ISO_639_1 = frozenset("""
    aa ab ae af ak am an ar as av ay az ba be bg bi bm bn bo br bs ca ce ch co
    cr cs cu cv cy da de dv dz ee el en eo es et eu fa ff fi fj fo fr fy ga gd
    gl gn gu gv ha he hi ho hr ht hu hy hz ia id ie ig ii ik io is it iu ja jv
    ka kg ki kj kk kl km kn ko kr ks ku kv kw ky la lb lg li ln lo lt lu lv mg
    mh mi mk ml mn mr ms mt my na nb nd ne ng nl nn no nr nv ny oc oj om or os
    pa pi pl ps pt qu rm rn ro ru rw sa sc sd se sg si sk sl sm sn so sq sr ss
    st su sv sw ta te tg th ti tk tl tn to tr ts tt tw ty ug uk ur uz ve vi vo
    wa wo xh yi yo za zh zu
""".split())
LANDMARK_TITLE_THRESHOLD = 0.9
DUPLICATE_TITLE_THRESHOLD = 0.92
TOP_N = 10
SNIPPET_CHARS = 400
BODY_PREVIEW_CHARS = 300
FAILURE_STATUSES = {"error", "unconfigured", "not_configured", "unavailable"}
EXPECTED_COUNTS = {"queries": 5, "queries_en": 4, "queries_ko": 1, "fulltext": 12, "pages": 3}
BOILERPLATE_RE = re.compile(r"subscribe|cookie|newsletter|advertisement|광고|구독", re.IGNORECASE)
FAILURE_CATEGORIES = ("no_candidate", "robots", "http_403", "http_4xx", "http_5xx", "timeout",
                      "parser_limit", "metadata_only", "needs_review", "unsupported_type",
                      "network_error", "other")
# When several attempts failed for different reasons the hardest block is reported.
_CATEGORY_PRIORITY = ("robots", "http_403", "http_4xx", "http_5xx", "timeout", "parser_limit",
                      "unsupported_type", "network_error", "needs_review", "metadata_only", "other")


class BenchmarkError(ValueError):
    """A problem with the user's input; reported without a traceback."""


# --------------------------------------------------------------------------- small helpers

def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n",
                         encoding="utf-8")
    temporary.replace(path)


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _mean(values):
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 4) if values else None


def _median(values):
    values = [v for v in values if v is not None]
    return round(float(statistics.median(values)), 4) if values else None


def _ratio(numerator, denominator):
    return round(numerator / denominator, 4) if denominator else None


def _trim(text, limit):
    text = "" if text is None else str(text)
    return text if len(text) <= limit else text[:limit]


def compact_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


# --------------------------------------------------------------------------- text metrics

def _is_cjk(char: str) -> bool:
    cp = ord(char)
    return (0x1100 <= cp <= 0x11FF or 0x3040 <= cp <= 0x30FF or 0x3130 <= cp <= 0x318F
            or 0x31F0 <= cp <= 0x31FF or 0x3400 <= cp <= 0x4DBF or 0x4E00 <= cp <= 0x9FFF
            or 0xA960 <= cp <= 0xA97F or 0xAC00 <= cp <= 0xD7FF or 0xF900 <= cp <= 0xFAFF
            or 0xFF66 <= cp <= 0xFF9F or 0x20000 <= cp <= 0x2FA1F)


def estimate_tokens(text: str) -> int:
    """Hangul/CJK/kana characters ~1 token each; everything else ~4 characters per token."""
    cjk = sum(1 for char in text if _is_cjk(char))
    return cjk + math.ceil((len(text) - cjk) / 4)


def normalize_title(text) -> str:
    value = unicodedata.normalize("NFKD", str(text or "")).casefold()
    value = "".join(ch for ch in value if unicodedata.category(ch) != "Mn")
    value = unicodedata.normalize("NFKC", value)  # recompose Hangul jamo
    value = "".join(" " if ch.isspace() or unicodedata.category(ch)[0] in "PSZ" else ch
                    for ch in value)
    return " ".join(value.split())


def title_similarity(first, second) -> float:
    a, b = normalize_title(first), normalize_title(second)
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def normalize_doi(value) -> str:
    text = str(value or "").strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/",
                   "http://dx.doi.org/", "doi:"):
        if text.startswith(prefix):
            text = text[len(prefix):]
    return text.strip()


def record_dois(record: dict) -> set[str]:
    found = {normalize_doi(record.get("doi"))}
    found.update(normalize_doi(d) for d in (record.get("doi_aliases") or []))
    identifiers = record.get("identifiers") or record.get("ids") or {}
    if isinstance(identifiers, dict):
        found.add(normalize_doi(identifiers.get("doi")))
    aliases = record.get("identifier_aliases") or {}
    if isinstance(aliases, dict):
        found.update(normalize_doi(d) for d in (aliases.get("doi") or []) if isinstance(d, str))
    found.discard("")
    return found


def _years_compatible(first, second) -> bool:
    if isinstance(first, int) and isinstance(second, int) and not isinstance(first, bool) \
            and not isinstance(second, bool):
        return abs(first - second) <= 1
    return True


def _landmark_author_matches(landmark: dict, record: dict) -> bool:
    surname = normalize_title(landmark.get("first_author"))
    aliases = {normalize_title(alias) for alias in landmark.get("author_aliases") or []}
    aliases.discard("")
    author_field = record.get("authors")
    names, _ = _author_names(author_field)
    if isinstance(author_field, (list, tuple)):
        for author in author_field:
            if isinstance(author, dict) and surname and normalize_title(author.get("family")) == surname:
                return True
    for author in names:
        name = normalize_title(author)
        if name in aliases:
            return True
        if surname and (name == surname or name.endswith(f" {surname}")
                        or ("," in author and normalize_title(author.split(",", 1)[0]) == surname)):
            return True
    return False


def landmark_matches(landmark: dict, record: dict) -> bool:
    doi = normalize_doi(landmark.get("doi"))
    if doi and doi in record_dois(record):
        return True
    if not _years_compatible(landmark.get("year"), record.get("year")):
        return False
    return (title_similarity(landmark.get("title"), record.get("title")) >= LANDMARK_TITLE_THRESHOLD
            and _landmark_author_matches(landmark, record))


def landmark_recall(landmarks: list[dict], records: list[dict], top: int = TOP_N) -> dict:
    window = records[:top]
    details = []
    for landmark in landmarks:
        rank = next((i + 1 for i, rec in enumerate(window) if landmark_matches(landmark, rec)),
                    None)
        details.append({"title": landmark.get("title"), "doi": landmark.get("doi"), "rank": rank})
    hits = sum(1 for d in details if d["rank"] is not None)
    return {"recall": _ratio(hits, len(landmarks)), "hits": hits, "total": len(landmarks),
            "landmarks": details}


def cluster_works(records: list[dict], threshold: float = DUPLICATE_TITLE_THRESHOLD) -> list[int]:
    """Connected components: a shared DOI or title similarity >= threshold joins two records."""
    parent = list(range(len(records)))

    def find(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    dois = [record_dois(r) for r in records]
    titles = [normalize_title(r.get("title")) for r in records]
    for i in range(len(records)):
        for j in range(i + 1, len(records)):
            same = bool(dois[i] & dois[j])
            if not same and titles[i] and titles[j]:
                same = difflib.SequenceMatcher(None, titles[i], titles[j]).ratio() >= threshold
            if same:
                parent[find(j)] = find(i)
    roots = {}
    return [roots.setdefault(find(i), len(roots)) for i in range(len(records))]


def duplicate_count(records: list[dict]) -> int:
    return len(records) - len(set(cluster_works(records))) if records else 0


# --------------------------------------------------------------------------- spec validation

def _check_id(errors, where, value, seen: dict):
    if not isinstance(value, str) or not SAFE_ID.match(value) or ".." in value:
        errors.append(f"{where}: id {value!r} must match [A-Za-z0-9][A-Za-z0-9_.-]* (filename-safe)")
        return
    if value in seen:
        errors.append(f"{where}: duplicate id {value!r} (also in {seen[value]})")
    else:
        seen[value] = where


def _text(errors, where, obj, key, *, required=True):
    value = obj.get(key)
    if value is None and not required:
        return
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{where}: {key!r} must be a non-empty string")


def _page_bounds(window: str, page_count: int) -> tuple[int, int]:
    start, end = PAGE_WINDOW_RE.fullmatch(window).groups()
    last = page_count if window.endswith("-") else int(end or start)
    return int(start), last


def _validate_longdoc_items(items, here: str, seen: dict) -> list[str]:
    if not isinstance(items, list):
        return [f"{here}: 'longdoc_items' must be a list"]
    errors: list[str] = []
    for index, item in enumerate(items):
        where = f"{here} longdoc_items[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where}: must be an object")
            continue
        _check_id(errors, where, item.get("id"), seen)
        targets = [key for key in ("doi", "url", "synthetic_pages") if key in item]
        if len(targets) != 1:
            errors.append(f"{where}: specify exactly one of 'doi', 'url', 'synthetic_pages'")
        doi, url = item.get("doi"), item.get("url")
        if "doi" in item and (not isinstance(doi, str) or not DOI_RE.fullmatch(doi)):
            errors.append(f"{where}: 'doi' must be a DOI (10.xxxx/...)")
        if "url" in item and (not isinstance(url, str) or not re.fullmatch(r"https?://[^\s/]+\S*", url)):
            errors.append(f"{where}: 'url' must be an http(s) URL")
        page_count = item.get("expected_pages", item.get("synthetic_pages"))
        if type(page_count) is not int or page_count < 1:
            errors.append(f"{where}: page count must be a positive integer")
        if "synthetic_pages" in item and (type(item["synthetic_pages"]) is not int
                                          or item["synthetic_pages"] != page_count):
            errors.append(f"{where}: 'synthetic_pages' must equal the expected page count")
        windows = item.get("windows")
        if not isinstance(windows, list) or not windows:
            errors.append(f"{where}: 'windows' must be a non-empty list")
            continue
        for window in windows:
            if not isinstance(window, str) or not PAGE_WINDOW_RE.fullmatch(window):
                errors.append(f"{where}: invalid page window {window!r}")
            elif type(page_count) is int:
                start, end = _page_bounds(window, page_count)
                if not start <= end <= page_count:
                    errors.append(f"{where}: page window {window!r} is outside the expected page count")
    return errors


def validate_discipline_spec(data, stem: str, seen: dict, *, strict_counts: bool = True) -> list[str]:
    errors: list[str] = []
    here = f"{stem}.json"
    if not isinstance(data, dict):
        return [f"{here}: top level must be an object"]
    if data.get("discipline") != stem:
        errors.append(f"{here}: 'discipline' is {data.get('discipline')!r}, expected {stem!r}")
    queries = data.get("topic_queries")
    if not isinstance(queries, list) or not queries:
        errors.append(f"{here}: 'topic_queries' must be a non-empty list")
        queries = []
    elif strict_counts:
        languages = Counter(q["language"] for q in queries
                            if isinstance(q, dict) and isinstance(q.get("language"), str))
        if len(queries) != EXPECTED_COUNTS["queries"]:
            errors.append(f"{here}: expected {EXPECTED_COUNTS['queries']} topic_queries, got {len(queries)}")
        if languages.get("en") != EXPECTED_COUNTS["queries_en"] \
                or languages.get("ko") != EXPECTED_COUNTS["queries_ko"]:
            errors.append(f"{here}: expected 4 'en' and 1 'ko' queries, got {dict(languages)}")
    for index, query in enumerate(queries):
        where = f"{here} topic_queries[{index}]"
        if not isinstance(query, dict):
            errors.append(f"{where}: must be an object")
            continue
        _check_id(errors, where, query.get("id"), seen)
        _text(errors, where, query, "query")
        if isinstance(query.get("query"), str) and len(query["query"].strip()) > 500:
            errors.append(f"{where}: 'query' is longer than 500 characters")
        language = query.get("language")
        if not isinstance(language, str) or language not in ISO_639_1:
            errors.append(f"{where}: 'language' must be a lowercase ISO 639-1 code")
        _text(errors, where, query, "intent")
        rubric = query.get("relevance_rubric")
        if not isinstance(rubric, dict) or set(rubric) != {"0", "1", "2"} \
                or not all(isinstance(v, str) and v.strip() for v in rubric.values()):
            errors.append(f"{where}: 'relevance_rubric' needs non-empty text for keys '0', '1', '2'")
        landmarks = query.get("landmarks")
        if not isinstance(landmarks, list) or not 2 <= len(landmarks) <= 4:
            errors.append(f"{where}: 'landmarks' must be a list of 2 to 4 works")
            landmarks = landmarks if isinstance(landmarks, list) else []
        for number, landmark in enumerate(landmarks):
            lw = f"{where} landmarks[{number}]"
            if not isinstance(landmark, dict):
                errors.append(f"{lw}: must be an object")
                continue
            _text(errors, lw, landmark, "title")
            _text(errors, lw, landmark, "first_author")
            aliases = landmark.get("author_aliases", [])
            if not isinstance(aliases, list) or not all(isinstance(a, str) and a.strip() for a in aliases):
                errors.append(f"{lw}: 'author_aliases' must be a list of non-empty strings")
            year = landmark.get("year")
            if year is not None and (isinstance(year, bool) or not isinstance(year, int)
                                     or not 1000 <= year <= 2100):
                errors.append(f"{lw}: 'year' must be an integer year or null")
            doi = landmark.get("doi")
            if doi is not None and (not isinstance(doi, str) or not DOI_RE.match(doi.strip())):
                errors.append(f"{lw}: 'doi' {doi!r} is not a DOI (10.xxxx/...) ; omit it when unverified")
            if not isinstance(landmark.get("verified"), bool):
                errors.append(f"{lw}: 'verified' must be true or false")
    items = data.get("fulltext_items")
    if not isinstance(items, list) or not items:
        errors.append(f"{here}: 'fulltext_items' must be a non-empty list")
        items = []
    elif strict_counts and len(items) != EXPECTED_COUNTS["fulltext"]:
        errors.append(f"{here}: expected {EXPECTED_COUNTS['fulltext']} fulltext_items, got {len(items)}")
    for index, item in enumerate(items):
        where = f"{here} fulltext_items[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where}: must be an object")
            continue
        _check_id(errors, where, item.get("id"), seen)
        doi = item.get("doi")
        if not isinstance(doi, str) or not DOI_RE.match(doi.strip()):
            errors.append(f"{where}: 'doi' {doi!r} is not a DOI (10.xxxx/...)")
        _text(errors, where, item, "title")
        if item.get("expected") not in {"readable", "unavailable"}:
            errors.append(f"{where}: 'expected' must be 'readable' or 'unavailable'")
    pages = data.get("learning_pages")
    if not isinstance(pages, list) or not pages:
        errors.append(f"{here}: 'learning_pages' must be a non-empty list")
        pages = []
    elif strict_counts and len(pages) != EXPECTED_COUNTS["pages"]:
        errors.append(f"{here}: expected {EXPECTED_COUNTS['pages']} learning_pages, got {len(pages)}")
    for index, page in enumerate(pages):
        where = f"{here} learning_pages[{index}]"
        if not isinstance(page, dict):
            errors.append(f"{where}: must be an object")
            continue
        _check_id(errors, where, page.get("id"), seen)
        if not isinstance(page.get("url"), str) or not re.match(r"https?://[^\s/]+", page["url"]):
            errors.append(f"{where}: 'url' must be an http(s) URL")
        _text(errors, where, page, "kind")
        if "likely_js_rendered" in page and not isinstance(page["likely_js_rendered"], bool):
            errors.append(f"{where}: 'likely_js_rendered' must be true or false")
    errors.extend(_validate_longdoc_items(data.get("longdoc_items", []), here, seen))
    return errors


def validate_news_spec(data, seen: dict) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict) or not isinstance(data.get("outlets"), list) or not data["outlets"]:
        return ["news.json: needs an object with a non-empty 'outlets' list"]
    for index, outlet in enumerate(data["outlets"]):
        where = f"news.json outlets[{index}]"
        if not isinstance(outlet, dict):
            errors.append(f"{where}: must be an object")
            continue
        _check_id(errors, where, outlet.get("id"), seen)
        for key in ("name", "language", "category", "terms_note"):
            _text(errors, where, outlet, key)
        for key in ("homepage", "feed_url"):
            if not isinstance(outlet.get(key), str) or not re.match(r"https?://[^\s/]+", outlet[key]):
                errors.append(f"{where}: {key!r} must be an http(s) URL")
        if not isinstance(outlet.get("store_body"), bool):
            errors.append(f"{where}: 'store_body' must be true or false")
        samples = outlet.get("sample_article_urls", [])
        if not isinstance(samples, list) or not all(
                isinstance(u, str) and re.match(r"https?://[^\s/]+", u) for u in samples):
            errors.append(f"{where}: 'sample_article_urls' must be a list of http(s) URLs")
    return errors


def load_specs(spec_dir, *, strict_counts: bool = True):
    """Return ({discipline: spec}, news_spec_or_None); raise BenchmarkError listing every problem."""
    root = Path(spec_dir)
    if not root.is_dir():
        raise BenchmarkError(f"spec directory not found: {root}")
    seen: dict = {}
    errors: list[str] = []
    specs: dict = {}
    news = None
    for path in sorted(root.glob("*.json")):
        try:
            data = read_json(path)
        except (OSError, ValueError) as exc:
            errors.append(f"{path.name}: cannot read JSON ({exc})")
            continue
        if path.stem == "news":
            problems = validate_news_spec(data, seen)
            errors.extend(problems)
            if not problems:
                news = data
            continue
        if not SAFE_ID.match(path.stem) or ".." in path.stem:
            errors.append(f"{path.name}: discipline file name must be filename-safe")
            continue
        problems = validate_discipline_spec(data, path.stem, seen, strict_counts=strict_counts)
        errors.extend(problems)
        if not problems:
            specs[path.stem] = data
    if not specs and not news and not errors:
        errors.append(f"{root}: no <discipline>.json or news.json files found")
    if errors:
        raise BenchmarkError("invalid benchmark spec:\n  - " + "\n  - ".join(errors))
    return specs, news


# --------------------------------------------------------------------------- compact records

def _author_name(author) -> str:
    if isinstance(author, dict):
        author = author.get("name") or author.get("family") or ""
    return str(author).strip()


def _author_names(value) -> tuple[list[str], bool]:
    """Author names from a list of strings/dicts or the compact single string ("A; B; C et al.").

    Returns the names and whether the source said the list was truncated ("et al.").
    """
    if isinstance(value, str):
        text = value.strip()
        truncated = bool(re.search(r"\bet\.? al\.?\s*$", text, re.IGNORECASE))
        text = re.sub(r"\s*\bet\.? al\.?\s*$", "", text, flags=re.IGNORECASE)
        return [name for name in (part.strip() for part in text.split(";")) if name], truncated
    items = value if isinstance(value, (list, tuple)) else []
    return [name for name in (_author_name(a) for a in items) if name], False


def _venue(record: dict):
    for key in ("venue", "journal", "container_title", "source_title", "host_venue"):
        value = record.get(key)
        if isinstance(value, list):
            value = next((v for v in value if isinstance(v, str) and v.strip()), None)
        if isinstance(value, dict):
            value = value.get("name") or value.get("title")
        if isinstance(value, str) and value.strip():
            return value.strip()[:200]
    return None


def compact_result(record: dict, rank: int) -> dict:
    authors, truncated = _author_names(record.get("authors"))
    abstract = " ".join(str(record.get("abstract") or "").split())[:SNIPPET_CHARS]
    ids = record.get("identifiers") if isinstance(record.get("identifiers"), dict) else {}
    doi = record.get("doi") or ids.get("doi")
    aliases = sorted(record_dois(record) - {normalize_doi(doi)})
    return {
        "rank": rank, "title": _trim(record.get("title"), 300), "year": record.get("year"),
        "venue": _venue(record), "authors": authors[:3],
        "n_authors": max(len(authors), 4) if truncated else len(authors),
        "doi": doi or None, "doi_aliases": aliases, "ids": ids,
        "sources": list(record.get("sources") or ([record["source_engine"]]
                                                   if record.get("source_engine") else [])),
        "work_type": record.get("work_type"), "open_access": record.get("open_access"),
        "has_fulltext_link": bool(record.get("fulltext_urls")), "abstract": abstract,
    }


def compact_source_status(status: dict) -> dict:
    keep = {k: status[k] for k in ("source", "status", "result_count", "accepted_count",
                                   "elapsed_seconds", "cache_state", "configured", "auth_mode")
            if k in status}
    for key in ("error", "message"):
        if status.get(key):
            keep[key] = _trim(status[key], 300)
    return keep


# --------------------------------------------------------------------------- failure categories

def classify_attempt(attempt: dict) -> str:
    status = attempt.get("status")
    if status == "metadata_only":
        return "metadata_only"
    if status == "needs_review":
        return "needs_review"
    low = str(attempt.get("error") or "").lower()
    if "robots" in low:
        return "robots"
    match = re.search(r"http (\d{3})", low)
    if match:
        code = int(match.group(1))
        if code == 403:
            return "http_403"
        if 400 <= code < 500:
            return "http_4xx"
        if 500 <= code < 600:
            return "http_5xx"
    if any(t in low for t in ("time limit", "timed out", "timeout", "pacing allowance")):
        return "timeout"
    if "metadata or an abstract" in low:
        return "metadata_only"
    if any(t in low for t in ("unsupported content type", "not a supported", "ocr", "scanned")):
        return "unsupported_type"
    if any(t in low for t in ("exceeds", "parsing limit", "lite limit", "-page")):
        return "parser_limit"
    if any(t in low for t in ("non-public", "redirect", "crawl scope", "closed", "connect", "dns",
                              "ssl", "certificate", "network", "too many active", "unreachable")):
        return "network_error"
    return "other"


def classify_attempts(attempts: list[dict]) -> str:
    if not attempts:
        return "no_candidate"
    found = {classify_attempt(a) for a in attempts if a.get("status") != "read"}
    for category in _CATEGORY_PRIORITY:
        if category in found:
            return category
    return "other"


def _compact_attempt(attempt) -> dict:
    if not isinstance(attempt, dict):
        return {"status": "unknown", "error": _trim(attempt, 300)}
    out = {k: attempt[k] for k in ("url", "status", "engine", "content_scope") if k in attempt}
    if attempt.get("error"):
        out["error"] = _trim(attempt["error"], 300)
    if attempt.get("body_usable_reasons"):
        out["body_usable_reasons"] = [_trim(r, 200) for r in attempt["body_usable_reasons"][:5]]
    if attempt.get("warnings"):
        out["warnings"] = [_trim(w, 200) for w in attempt["warnings"][:5]]
    return out


def headings_of(markdown: str, limit: int = 300) -> list[str]:
    found = [line.strip()[:200] for line in (markdown or "").splitlines() if line.startswith("#")]
    return found[:limit]


def body_preview(markdown: str) -> str:
    return (markdown or "")[:BODY_PREVIEW_CHARS]


# --------------------------------------------------------------------------- tasks

def _error_info(exc: BaseException) -> dict:
    return {"type": type(exc).__name__, "message": _trim(exc, 500)}


async def task_search(service, query: dict, discipline: str) -> dict:
    started = time.monotonic()
    response = await service.search_literature(query["query"], limit=TOP_N)
    elapsed = time.monotonic() - started
    records = [r for r in (response.get("results") or []) if isinstance(r, dict)]
    top = records[:TOP_N]
    rendered = compact_json(response)
    sources = [compact_source_status(s) for s in (response.get("sources") or [])
               if isinstance(s, dict)]
    recall = landmark_recall(query.get("landmarks") or [], top)
    dups = duplicate_count(top)
    # v0.4 W3-4: the separate foundational list is scored on its own, never mixed into top 10.
    foundational = [r for r in (response.get("foundational") or []) if isinstance(r, dict)]
    with_foundational = landmark_recall(query.get("landmarks") or [], top + foundational,
                                        top=len(top) + len(foundational))
    return {
        "task_id": query["id"], "phase": "search", "discipline": discipline, "ok": True,
        "query": query["query"], "language": query.get("language"),
        "elapsed_seconds": round(elapsed, 3), "response_json_bytes": len(rendered.encode("utf-8")),
        "response_chars": len(rendered), "token_estimate": estimate_tokens(rendered),
        "status": response.get("status"), "sources": sources,
        "provider_failures": [{"source": s.get("source"), "status": s.get("status")}
                              for s in sources if s.get("status") in FAILURE_STATUSES],
        "provider_partial": [s.get("source") for s in sources if s.get("status") == "partial"],
        "routing": response.get("routing"), "warnings": [_trim(w, 300) for w in
                                                         (response.get("warnings") or [])[:20]],
        "top10": [compact_result(r, i + 1) for i, r in enumerate(top)],
        "metrics": {"n_results": len(top), "landmark_recall_at_10": recall["recall"],
                    "landmark_hits": recall["hits"], "landmark_total": recall["total"],
                    "landmarks": recall["landmarks"], "duplicate_count": dups,
                    "duplicate_rate": _ratio(dups, len(top)) if top else 0.0,
                    "foundational_status": response.get("foundational_status"),
                    "foundational_count": len(foundational),
                    "landmark_recall_with_foundational": with_foundational["recall"]},
        "raw": response,
    }


async def task_fulltext(service, item: dict, discipline: str) -> dict:
    started = time.monotonic()
    result = await service.read_paper(item["doi"], ttl_hours=0)
    elapsed = time.monotonic() - started
    status = result.get("status")
    document = result.get("document") or {}
    markdown = document.get("markdown") or ""
    attempts = [_compact_attempt(a) for a in (result.get("attempts") or [])]
    paper = result.get("paper") or {}
    return {
        "task_id": item["id"], "phase": "fulltext", "discipline": discipline, "ok": True,
        "doi": item["doi"], "expected": item.get("expected"), "oa_status": item.get("oa_status"),
        "publisher": item.get("publisher"), "status": status,
        "body_presence": result.get("body_presence"), "elapsed_seconds": round(elapsed, 3),
        "document": None if not document else {
            "engine": document.get("engine"), "title": _trim(document.get("title"), 300),
            "content_chars": document.get("content_chars", len(markdown)),
            "content_scope": document.get("content_scope"),
            "headings": headings_of(markdown), "first_300": body_preview(markdown)},
        "paper": {"title": _trim(paper.get("title"), 300), "doi": paper.get("doi"),
                  "year": paper.get("year"), "sources": paper.get("sources")} if paper else None,
        "attempts": attempts, "warnings": [_trim(w, 300) for w in (result.get("warnings") or [])[:20]],
        "failure_category": None if status == "read" else classify_attempts(attempts),
    }


async def task_page(service, page: dict, discipline: str) -> dict:
    started = time.monotonic()
    result = await service.scrape_url(page["url"], ttl_hours=0)
    elapsed = time.monotonic() - started
    markdown = result.get("markdown") or ""
    chars = result.get("content_chars", len(markdown))
    warnings = [_trim(w, 300) for w in (result.get("warnings") or [])[:20]]
    return {
        "task_id": page["id"], "phase": "pages", "discipline": discipline, "ok": True,
        "success": True, "url": page["url"], "kind": page.get("kind"),
        "likely_js_rendered": page.get("likely_js_rendered"), "final_url": result.get("final_url"),
        "engine": result.get("engine"), "title": _trim(result.get("title"), 300),
        "content_chars": chars, "warnings": warnings, "elapsed_seconds": round(elapsed, 3),
        "js_suspected": chars < 500 or any("javascript" in w.lower() for w in warnings),
        "headings": headings_of(markdown), "first_300": body_preview(markdown),
    }


def _archived_page_marker(service, url: str | None, page_number: int) -> bool | None:
    """Check full archived text until Wave 2 provides read_archive(url, page=page_number)."""
    archive = getattr(service, "archive", None)
    if not url or archive is None:
        return None
    page = archive.get(url, ttl_seconds=10**12)
    if page is None:
        return None
    marker = f"## Page {page_number}"
    return any(line.strip() == marker for line in page["markdown"].splitlines())


def _longdoc_unmeasured(status: str) -> dict:
    return {"status": status, "page_count": None, "page_window": None, "content_chars": None,
            "response_truncated": None, "last_page_marker_present": None}


async def task_longdoc(service, window: dict, task_id: str, discipline: str) -> dict:
    result = {
        "task_id": task_id, "phase": "longdoc", "discipline": discipline, "ok": True,
        **window,
    }
    identifier = window.get("identifier")
    if identifier is None:
        return result | _longdoc_unmeasured("skipped_synthetic")
    response = await service.read_paper(identifier, pages=window["requested_pages"], ttl_hours=0)
    document = response.get("document") or {}
    return result | {
        "status": response.get("status"),
        "page_count": document.get("page_count", response.get("page_count")),
        "page_window": document.get("page_window", response.get("page_window")),
        "content_chars": document.get("content_chars", len(document.get("markdown") or "")),
        "response_truncated": document.get("truncated"),
        "last_page_marker_present": _archived_page_marker(
            service, document.get("url"), window["expected_last_page"]),
    }


def boilerplate_signal(markdown: str) -> dict:
    lines = [ln.strip() for ln in (markdown or "").splitlines() if ln.strip()]
    body = [ln for ln in lines if not ln.startswith("#")]
    short = sum(1 for ln in body if len(ln) < 40)
    return {"lines": len(body), "short_line_share": _ratio(short, len(body)),
            "keyword_lines": sum(1 for ln in lines if BOILERPLATE_RE.search(ln))}


def _entry_epoch(entry):
    for key in ("published_parsed", "updated_parsed"):
        stamp = entry.get(key)
        if stamp:
            return calendar.timegm(stamp)
    return None


def _news_failure_category(error: dict) -> str:
    category = classify_attempt({"error": error.get("message")})
    if category == "other" and (error.get("type") == "ExtractionError"
                                or "추출할 본문이 없습니다" in (error.get("message") or "")):
        return "extraction_failed"
    return category


async def task_news(service, outlet: dict, now: datetime | None = None,
                    news_bodies: str = "stored-only") -> dict:
    import feedparser  # a declared dependency; imported lazily to keep this module light

    started = time.monotonic()
    now = now or utc_now()
    out = {"task_id": outlet["id"], "phase": "news", "discipline": None, "ok": True,
           "name": outlet.get("name"), "language": outlet.get("language"),
           "category": outlet.get("category"), "feed_url": outlet["feed_url"],
           "store_body": outlet["store_body"], "news_bodies": news_bodies,
           "feed": {"fetched": False}, "items": []}
    entries = []
    try:
        response = await service.fetcher.fetch(outlet["feed_url"])
        parsed = feedparser.parse(response.content)
        entries = list(parsed.entries)
        feed = out["feed"]
        feed.update(fetched=True, item_count=len(entries), parse_errors=[])
        if parsed.get("bozo"):
            feed["parse_errors"].append(_trim(repr(parsed.get("bozo_exception")), 300))
        stamps = [t for t in (_entry_epoch(e) for e in entries) if t is not None]
        feed["newest_item_age_hours"] = (
            round(max(0.0, (now.timestamp() - max(stamps)) / 3600), 2) if stamps else None)
        feed["ok"] = bool(entries)
        if not entries:
            feed["parse_errors"].append("feed contains no items")
    except Exception as exc:
        out["feed"].update(ok=False, error=_error_info(exc))
    out["feed"].setdefault("ok", False)
    ordered = sorted((e for e in entries if e.get("link")),
                     key=lambda e: _entry_epoch(e) or 0, reverse=True)
    targets = [(e["link"], "feed", e) for e in ordered[:2]]
    if not targets:
        targets = [(u, "sample", None) for u in (outlet.get("sample_article_urls") or [])[:2]]
    for link, origin, entry in targets:
        item = {"url": link, "from": origin, "feed_title": _trim(entry.get("title"), 200)
                if entry else None}
        stamp = _entry_epoch(entry) if entry else None
        item["feed_published"] = iso(datetime.fromtimestamp(stamp, timezone.utc)) if stamp else None
        item["store_body_policy"] = outlet["store_body"]
        if not outlet["store_body"]:
            if news_bodies != "all":
                item.update(body_skipped=True,
                            reason="store_body=false (outlet terms); body not fetched")
                out["items"].append(item)
                continue
            # Read only to measure extraction quality; robots are still enforced by the fetcher.
            item["evaluation_only"] = True
        item_started = time.monotonic()
        try:
            page = await service.scrape_url(link, ttl_hours=0)
            markdown = page.get("markdown") or ""
            item.update(success=True, title=_trim(page.get("title"), 300),
                        published_at=page.get("published_at"), engine=page.get("engine"),
                        content_chars=page.get("content_chars", len(markdown)),
                        warnings=[_trim(w, 300) for w in (page.get("warnings") or [])[:10]],
                        boilerplate=boilerplate_signal(markdown), first_300=body_preview(markdown))
        except Exception as exc:
            error = _error_info(exc)
            item.update(success=False, error=error, failure_category=_news_failure_category(error))
        item["elapsed_seconds"] = round(time.monotonic() - item_started, 3)
        out["items"].append(item)
    out["elapsed_seconds"] = round(time.monotonic() - started, 3)
    return out


def build_tasks(service, specs: dict, news, phases, disciplines, now=None,
                news_bodies="stored-only"):
    """Yield (phase, task_id, discipline, factory, identity) in a fixed, sequential order.

    ``identity`` holds the spec fields that must survive in a result even when the task raises.
    """
    for phase in phases:
        if phase == "news":
            for outlet in (news or {}).get("outlets", []):
                yield (phase, outlet["id"], None, (lambda o=outlet: task_news(service, o, now, news_bodies)),
                       {"feed_url": outlet["feed_url"], "store_body": outlet["store_body"]})
            continue
        for name in disciplines:
            spec = specs[name]
            if phase == "search":
                for q in spec["topic_queries"]:
                    yield (phase, q["id"], name, (lambda q=q, n=name: task_search(service, q, n)),
                           {"query": q["query"], "language": q.get("language")})
            elif phase == "fulltext":
                for it in spec["fulltext_items"]:
                    yield (phase, it["id"], name, (lambda it=it, n=name: task_fulltext(service, it, n)),
                           {"doi": it["doi"], "expected": it.get("expected"),
                            "oa_status": it.get("oa_status"), "publisher": it.get("publisher")})
            elif phase == "pages":
                for pg in spec["learning_pages"]:
                    yield (phase, pg["id"], name, (lambda pg=pg, n=name: task_page(service, pg, n)),
                           {"url": pg["url"], "kind": pg.get("kind")})
            elif phase == "longdoc":
                for item in spec.get("longdoc_items", []):
                    expected_pages = item.get("expected_pages", item.get("synthetic_pages"))
                    for index, pages in enumerate(item["windows"], 1):
                        task_id = f"{item['id']}.w{index}"
                        _, last_page = _page_bounds(pages, expected_pages)
                        window = {"item_id": item["id"], "identifier": item.get("doi") or item.get("url"),
                                  "expected_pages": expected_pages, "expected_last_page": last_page,
                                  "requested_pages": pages}
                        yield (phase, task_id, name,
                               lambda w=window, t=task_id, n=name: task_longdoc(service, w, t, n), window)


def _failure_fields(phase: str, exc: BaseException) -> dict:
    if phase == "fulltext":
        return {"status": "exception", "body_presence": "not_read",
                "failure_category": classify_attempt({"status": "unavailable", "error": str(exc)})}
    if phase == "pages":
        return {"success": False}
    if phase == "longdoc":
        return _longdoc_unmeasured("exception")
    return {}


async def execute_task(phase, task_id, discipline, factory, identity=None) -> dict:
    started, clock = utc_now(), time.monotonic()
    try:
        result = await factory()
    except Exception as exc:  # isolate: one bad task must not stop the run
        result = {"task_id": task_id, "phase": phase, "discipline": discipline, "ok": False,
                  **(identity or {}), "error": _error_info(exc), **_failure_fields(phase, exc)}
    result.setdefault("elapsed_seconds", round(time.monotonic() - clock, 3))
    result["started_at"] = iso(started)
    result["finished_at"] = iso(utc_now())
    return result


def result_path(run_dir: Path, phase: str, task_id: str) -> Path:
    return run_dir / phase / f"{task_id}.json"


def _is_done(path: Path, retry_failed: bool) -> bool:
    if not path.exists():
        return False
    if not retry_failed:
        return True
    try:
        return bool(read_json(path).get("ok"))
    except (OSError, ValueError):
        return False


async def run_tasks(service, specs, news, run_dir: Path, *, phases, disciplines, resume=False,
                    retry_failed=False, now=None,
                    news_bodies="stored-only") -> dict:
    counts = Counter()
    for phase, task_id, discipline, factory, identity in build_tasks(
            service, specs, news, phases, disciplines, now, news_bodies):
        path = result_path(run_dir, phase, task_id)
        if (resume or retry_failed) and _is_done(path, retry_failed):
            counts["skipped"] += 1
            continue
        result = await execute_task(phase, task_id, discipline, factory, identity)
        write_json(path, result)
        if phase == "longdoc" and result.get("status") == "skipped_synthetic":
            counts["skipped"] += 1
            outcome = "skipped_synthetic"
        elif result["ok"]:
            counts["done"] += 1
            outcome = "ok"
        else:
            counts["failed"] += 1
            outcome = "FAILED " + result["error"]["type"]
        log(f"[{phase}] {task_id}: {outcome} ({result['elapsed_seconds']}s)")
    return dict(counts)


# --------------------------------------------------------------------------- code identity

def package_identity() -> dict:
    info = {"python": sys.version.split()[0], "platform": platform.platform(),
            "local_crawler_file": None, "git_head": None, "package_sha256": None}
    try:
        import local_crawler
    except ImportError:
        return info
    package_file = Path(local_crawler.__file__).resolve()
    info["local_crawler_file"] = str(package_file)
    directory = package_file.parent
    try:
        done = subprocess.run(["git", "-C", str(directory), "rev-parse", "HEAD"],
                              capture_output=True, text=True, encoding="utf-8", timeout=10, check=False)
        if done.returncode == 0:
            info["git_head"] = done.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        if path.is_file() and path.suffix in {".py", ".json"} and "__pycache__" not in path.parts:
            digest.update(path.relative_to(directory).as_posix().encode() + b"\0")
            digest.update(path.read_bytes())
    info["package_sha256"] = digest.hexdigest()
    return info


# --------------------------------------------------------------------------- scorecard

def load_results(run_dir: Path, phase: str) -> list[dict]:
    rows = []
    for path in sorted((run_dir / phase).glob("*.json")) if (run_dir / phase).is_dir() else []:
        try:
            rows.append(read_json(path))
        except (OSError, ValueError):
            log(f"warning: unreadable result {path}")
    return rows


def summarize_search(rows: list[dict]) -> dict:
    good = [r for r in rows if r.get("ok")]
    recalls = [(r["metrics"]["landmark_recall_at_10"] if r.get("ok") else 0.0) for r in rows
               if not r.get("ok") or r["metrics"]["landmark_total"]]
    failures, partial = Counter(), Counter()
    for r in good:
        failures.update(f["source"] for f in r.get("provider_failures", []))
        partial.update(r.get("provider_partial", []))
    total = sum(r["metrics"]["n_results"] for r in good)
    dups = sum(r["metrics"]["duplicate_count"] for r in good)
    return {
        "tasks": len(rows), "task_errors": len(rows) - len(good),
        "mean_landmark_recall_at_10": _mean(recalls),
        "mean_landmark_recall_with_foundational": _mean(
            [(r["metrics"].get("landmark_recall_with_foundational", r["metrics"]["landmark_recall_at_10"])
              if r.get("ok") else 0.0) for r in rows if not r.get("ok") or r["metrics"]["landmark_total"]]),
        "queries_with_foundational": sum(1 for r in good if r["metrics"].get("foundational_count")),
        "duplicate_rate": _mean([r["metrics"]["duplicate_rate"] for r in good]),
        "duplicate_works_total": dups, "results_total": total,
        "mean_tokens": _mean([r["token_estimate"] for r in good]),
        "mean_response_bytes": _mean([r["response_json_bytes"] for r in good]),
        "mean_latency_seconds": _mean([r["elapsed_seconds"] for r in good]),
        "median_latency_seconds": _median([r["elapsed_seconds"] for r in good]),
        "provider_failures": dict(sorted(failures.items())),
        "provider_partial": dict(sorted(partial.items())),
        "queries_with_provider_failure": sum(1 for r in good if r.get("provider_failures")),
    }


def summarize_fulltext(rows: list[dict]) -> dict:
    read = [r for r in rows if r.get("status") == "read"]
    by_expected = {}
    for expected in ("readable", "unavailable"):
        subset = [r for r in rows if r.get("expected") == expected]
        got = sum(1 for r in subset if r.get("status") == "read")
        by_expected[expected] = {"tasks": len(subset), "read": got, "read_rate": _ratio(got, len(subset))}
    structured = sum(1 for r in read if r.get("body_presence") == "structured_article_body")
    categories = Counter(r.get("failure_category") or "other" for r in rows
                         if r.get("status") != "read")
    return {
        "tasks": len(rows), "read": len(read), "read_rate": _ratio(len(read), len(rows)),
        "by_expected": by_expected, "structured_article_body": structured,
        "structured_share_of_read": _ratio(structured, len(read)),
        "false_read_on_expected_unavailable": by_expected["unavailable"]["read"],
        "failure_categories": dict(sorted(categories.items())),
        "median_seconds": _median([r.get("elapsed_seconds") for r in rows]),
        "task_errors": sum(1 for r in rows if not r.get("ok")),
    }


def summarize_pages(rows: list[dict]) -> dict:
    good = [r for r in rows if r.get("ok") and r.get("success")]
    return {"tasks": len(rows), "success": len(good), "success_rate": _ratio(len(good), len(rows)),
            "median_chars": _median([r.get("content_chars") for r in good]),
            "js_suspected": sum(1 for r in good if r.get("js_suspected")),
            "median_seconds": _median([r.get("elapsed_seconds") for r in rows])}


def summarize_longdoc(rows: list[dict]) -> dict:
    return {"windows": len(rows),
            "task_errors": sum(row.get("status") != "skipped_synthetic" and not row["ok"] for row in rows),
            "skipped_synthetic": sum(row.get("status") == "skipped_synthetic" for row in rows),
            "read": sum(row.get("status") == "read" for row in rows),
            "last_page_markers": sum(row.get("last_page_marker_present") is True for row in rows)}


def summarize_news(rows: list[dict]) -> dict:
    feeds_ok = [r for r in rows if (r.get("feed") or {}).get("ok")]
    items = [i for r in rows for i in r.get("items", [])]
    attempted = [i for i in items if not i.get("body_skipped")]
    failures = Counter(
        item.get("failure_category") or _news_failure_category(item.get("error") or {})
        for item in attempted if item.get("success") is False
    )
    return {"outlets": len(rows), "feeds_ok": len(feeds_ok),
            "median_newest_item_age_hours": _median(
                [(r["feed"]).get("newest_item_age_hours") for r in feeds_ok]),
            "bodies_attempted": len(attempted),
            "bodies_skipped_by_terms": len(items) - len(attempted),
            "bodies_evaluation_only": sum(1 for i in attempted if i.get("evaluation_only")),
            "body_success_rate": _ratio(sum(1 for i in attempted if i.get("success")), len(attempted)),
            "body_failures_by_category": dict(sorted(failures.items())),
            "median_body_chars": _median([i.get("content_chars") for i in attempted
                                          if i.get("success")]),
            "boilerplate_keyword_lines": sum((i.get("boilerplate") or {}).get("keyword_lines", 0)
                                             for i in attempted)}


def build_scorecard(run_dir: Path) -> dict:
    results = {phase: load_results(run_dir, phase) for phase in PHASES}
    summarizers = {"search": summarize_search, "fulltext": summarize_fulltext,
                   "pages": summarize_pages, "longdoc": summarize_longdoc}
    disciplines = sorted({r["discipline"] for phase in summarizers for r in results[phase]
                          if r.get("discipline")})
    scorecard = {"label": run_dir.name, "generated_at": iso(utc_now()),
                 "definitions": {"token_estimate": "Hangul/CJK chars 1 token each, other chars /4",
                                 "landmark_match": "DOI, else title similarity >= 0.9 (+-1 year) and author match",
                                 "duplicates": "DOI or title similarity >= 0.92 within top 10"},
                 "overall": {}, "disciplines": {d: {} for d in disciplines}}
    run_meta = run_dir / "run.json"
    if run_meta.exists():
        try:
            scorecard["run"] = read_json(run_meta)
        except ValueError:
            pass
    for phase, summarize in summarizers.items():
        if results[phase]:
            scorecard["overall"][phase] = summarize(results[phase])
        for name in disciplines:
            subset = [r for r in results[phase] if r.get("discipline") == name]
            if subset:
                scorecard["disciplines"][name][phase] = summarize(subset)
    if results["news"]:
        scorecard["overall"]["news"] = summarize_news(results["news"])
    return scorecard


def _cell(value, digits=3) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def render_scorecard_md(card: dict) -> str:
    lines = [f"# Scorecard: {card['label']}", "", f"Generated {card['generated_at']}", ""]
    code = (card.get("run") or {}).get("sessions") or []
    if code:
        last = code[-1]
        lines += [f"Code: `{last.get('git_head')}` package sha256 `{str(last.get('package_sha256'))[:12]}` "
                  f"at `{last.get('local_crawler_file')}` (Python {last.get('python')})", ""]
    groups = [("overall", card["overall"])] + [(n, d) for n, d in card["disciplines"].items()]
    tables = [
        ("search", "Search (landmark recall@10, duplicates, size, latency)",
         ["tasks", "task_errors", "mean_landmark_recall_at_10", "mean_landmark_recall_with_foundational",
          "duplicate_rate", "mean_tokens", "mean_latency_seconds", "queries_with_provider_failure"]),
        ("fulltext", "Full text", ["tasks", "read", "read_rate", "structured_share_of_read",
                                  "false_read_on_expected_unavailable", "median_seconds"]),
        ("pages", "Learning pages", ["tasks", "success", "success_rate", "median_chars",
                                     "js_suspected"]),
        ("longdoc", "Long document windows",
         ["windows", "task_errors", "skipped_synthetic", "read", "last_page_markers"]),
    ]
    for phase, title, columns in tables:
        rows = [(name, data[phase]) for name, data in groups if phase in data]
        if not rows:
            continue
        lines += [f"## {title}", "", "| scope | " + " | ".join(columns) + " |",
                  "|---|" + "---|" * len(columns)]
        for name, summary in rows:
            lines.append(f"| {name} | " + " | ".join(_cell(summary.get(c)) for c in columns) + " |")
        lines.append("")
    search = card["overall"].get("search")
    if search and (search["provider_failures"] or search["provider_partial"]):
        lines += ["Provider failures: " + json.dumps(search["provider_failures"]) +
                  "; partial: " + json.dumps(search["provider_partial"]), ""]
    fulltext = card["overall"].get("fulltext")
    if fulltext:
        lines += ["Full-text by expectation: " + json.dumps(fulltext["by_expected"]),
                  "Failure categories: " + json.dumps(fulltext["failure_categories"]), ""]
    news = card["overall"].get("news")
    if news:
        lines += ["## News", "", "| " + " | ".join(news) + " |", "|" + "---|" * len(news),
                  "| " + " | ".join(_cell(v) for v in news.values()) + " |", ""]
        if news["bodies_evaluation_only"]:
            lines += [f"Note: {news['bodies_evaluation_only']} article bodies of outlets with "
                      "store_body=false were read for evaluation only (extraction quality); "
                      "only the first 300 characters are kept in results, and the policy is "
                      "recorded per item as store_body_policy.", ""]
    return "\n".join(lines).rstrip() + "\n"


def write_scorecard(run_dir: Path) -> dict:
    card = build_scorecard(run_dir)
    write_json(run_dir / "scorecard.json", card)
    (run_dir / "scorecard.md").write_text(render_scorecard_md(card), encoding="utf-8")
    return card


# --------------------------------------------------------------------------- service building

def _close_callable(closer):
    return closer if callable(closer) else None


async def _maybe_await(value):
    return await value if inspect.isawaitable(value) else value


async def load_service_factory(spec_text: str):
    path_text, separator, function = spec_text.rpartition(":")
    if not separator or not path_text or not function.isidentifier():
        raise BenchmarkError("--service-factory must look like FILE.py:function")
    path = Path(path_text).expanduser().resolve()
    if not path.is_file():
        raise BenchmarkError(f"--service-factory file not found: {path}")
    name = "_bench_service_factory_" + hashlib.sha1(str(path).encode()).hexdigest()[:8]
    module_spec = importlib.util.spec_from_file_location(name, path)
    if module_spec is None or module_spec.loader is None:
        raise BenchmarkError(f"cannot load {path} as a Python module")
    module = importlib.util.module_from_spec(module_spec)
    sys.modules[name] = module
    module_spec.loader.exec_module(module)
    factory = getattr(module, function, None)
    if not callable(factory):
        raise BenchmarkError(f"{path.name} has no callable {function!r}")
    value = await _maybe_await(factory())
    if not isinstance(value, tuple) or len(value) != 2:
        raise BenchmarkError("the service factory must return (service, closer); closer may be None")
    service, closer = value
    if closer is not None and not callable(closer):
        raise BenchmarkError("the closer returned by the service factory must be callable or None")
    return service, closer


async def build_service(factory_spec: str | None, out_dir: Path):
    if factory_spec:
        return await load_service_factory(factory_spec)
    from local_crawler.config import Settings
    from local_crawler.service import CrawlerService

    out_dir.mkdir(parents=True, exist_ok=True)
    service = CrawlerService(Settings(db_path=out_dir / "bench.db", document_root=out_dir / "inbox"))
    return service, service.aclose


# --------------------------------------------------------------------------- run command

def _csv(text: str | None, allowed=None, what="value") -> list[str] | None:
    if text is None:
        return None
    values = [v.strip() for v in text.split(",") if v.strip()]
    if allowed is not None:
        bad = [v for v in values if v not in allowed]
        if bad:
            raise BenchmarkError(f"unknown {what}: {', '.join(bad)} (choose from {', '.join(allowed)})")
    return values


async def cmd_run(args) -> int:
    if not SAFE_ID.match(args.label) or ".." in args.label:
        raise BenchmarkError("--label must be filename-safe ([A-Za-z0-9][A-Za-z0-9_.-]*)")
    specs, news = load_specs(args.spec, strict_counts=not args.lenient_counts)
    phases = _csv(args.phases, PHASES, "phase") or list(PHASES)
    phases = [p for p in PHASES if p in phases]
    names = _csv(args.disciplines, tuple(specs), "discipline") or sorted(specs)
    if "news" in phases and not news:
        log("note: no news.json in the spec directory; the news phase has no tasks")
    out_dir = Path(args.out)
    run_dir = out_dir / args.label
    resume = args.resume or args.retry_failed
    if not resume and any((run_dir / p).is_dir() and any((run_dir / p).glob("*.json"))
                          for p in PHASES):
        raise BenchmarkError(f"{run_dir} already has results; use --resume (or a new --label)")
    session = {"started_at": iso(utc_now()), "argv": sys.argv[1:], "phases": phases,
               "disciplines": names, "news_bodies": args.news_bodies,
               "service_factory": args.service_factory,
               **package_identity()}
    service, closer = await build_service(args.service_factory, out_dir)
    try:
        counts = await run_tasks(service, specs, news, run_dir, phases=phases, disciplines=names,
                                 resume=resume, retry_failed=args.retry_failed,
                                 news_bodies=args.news_bodies)
    finally:
        if closer is not None:
            await _maybe_await(closer())
    session.update(finished_at=iso(utc_now()), counts=counts)
    meta_path = run_dir / "run.json"
    meta = read_json(meta_path) if meta_path.exists() else {"label": args.label, "sessions": []}
    previous = [s.get("package_sha256") for s in meta["sessions"]]
    if previous and session["package_sha256"] not in previous:
        log("warning: package source differs from an earlier session of this label")
    meta["sessions"].append(session)
    write_json(meta_path, meta)
    card = write_scorecard(run_dir)
    log(f"done {counts}; scorecard: {run_dir / 'scorecard.md'}")
    print(json.dumps({"label": args.label, "run_dir": str(run_dir), "counts": counts,
                      "overall": card["overall"]}, ensure_ascii=False, default=str, indent=2))
    return 0


# --------------------------------------------------------------------------- packets

def parse_run_arg(text: str) -> tuple[Path, str | None]:
    path_text, separator, label = text.rpartition(":")
    if separator and path_text and len(path_text) > 1 and label and "/" not in label \
            and "\\" not in label:
        return Path(path_text), label
    return Path(text), None


def resolve_run(path: Path, label: str | None) -> tuple[Path, str]:
    if label:
        run_dir = path / label
        if not (run_dir / "search").is_dir():
            raise BenchmarkError(f"{run_dir}/search not found (run '{label}' under {path})")
        return run_dir, label
    if (path / "search").is_dir():
        return path, path.name
    children = [c for c in sorted(path.iterdir()) if (c / "search").is_dir()] if path.is_dir() else []
    if len(children) == 1:
        return children[0], children[0].name
    raise BenchmarkError(f"{path}: not a run directory; give DIR:LABEL "
                         f"({'candidates: ' + ', '.join(c.name for c in children) if children else 'no runs found'})")


def collect_runs(text: str) -> list[tuple[str, Path]]:
    runs, labels = [], set()
    for piece in [p for p in text.split(",") if p.strip()]:
        run_dir, label = resolve_run(*parse_run_arg(piece.strip()))
        if label in labels:
            raise BenchmarkError(f"duplicate run label {label!r}; use DIR:LABEL to distinguish runs")
        labels.add(label)
        runs.append((label, run_dir))
    if len(runs) < 1:
        raise BenchmarkError("--runs needs at least one run")
    return runs


PACKET_INSTRUCTIONS = (
    "Grade every item for the query it appears under, using only that query's rubric: "
    "2 = directly addresses the intent, 1 = related or background, 0 = off-topic. "
    "Judge the work, not how it is displayed. Fill the judgment template with 0, 1 or 2 for "
    "every id (no nulls) and save it as <discipline>.json."
)


def _merge_cluster(entries: list[dict], include_sources: bool) -> dict:
    ordered = sorted(entries, key=lambda e: (-len(e.get("abstract") or ""),
                                             normalize_title(e.get("title")), e.get("doi") or ""))
    rep = ordered[0]
    item = {"title": rep.get("title"), "year": rep.get("year") or next(
        (e.get("year") for e in ordered if e.get("year")), None),
        "venue": rep.get("venue") or next((e["venue"] for e in ordered if e.get("venue")), None),
        "authors": rep.get("authors") or [], "n_authors": rep.get("n_authors"),
        "doi": rep.get("doi") or next((e["doi"] for e in ordered if e.get("doi")), None),
        "ids": rep.get("ids") or {}, "work_type": rep.get("work_type"),
        "open_access": True if any(e.get("open_access") is True for e in ordered)
        else rep.get("open_access"),
        "has_fulltext_link": any(e.get("has_fulltext_link") for e in ordered),
        "abstract": rep.get("abstract") or ""}
    if include_sources:
        item["sources"] = sorted({s for e in ordered for s in e.get("sources", [])})
    return item


def _opaque_ids(keys_by_cluster: dict[int, str], salt: str, scope: str) -> list[tuple[int, str]]:
    """Clusters in deterministic shuffled order with opaque ids derived from a salted hash."""
    hashed = sorted((hashlib.sha256(f"{salt}|{scope}|{key}".encode()).hexdigest(), cluster)
                    for cluster, key in keys_by_cluster.items())
    used, result = set(), []
    for digest, cluster in hashed:
        width = 4
        while f"r{digest[:width]}" in used:
            width += 1
        used.add(f"r{digest[:width]}")
        result.append((cluster, f"r{digest[:width]}"))
    return result


def build_query_packet(query: dict, runs: list[tuple[str, dict]], discipline: str, salt: str,
                       include_sources: bool) -> tuple[dict, dict]:
    """runs: [(label, search-result-json)]. Returns (packet entry, mapping entry)."""
    entries = []
    for label, result in runs:
        for compact in (result.get("top10") or []) if result.get("ok") else []:
            entries.append((label, compact))
    labels = cluster_works([c for _, c in entries]) if entries else []
    clusters: dict[int, list] = {}
    for (label, compact), cluster in zip(entries, labels):
        clusters.setdefault(cluster, []).append((label, compact))
    merged = {c: _merge_cluster([e for _, e in members], include_sources)
              for c, members in clusters.items()}
    keys = {c: normalize_doi(m["doi"]) or normalize_title(m["title"]) for c, m in merged.items()}
    shuffled = _opaque_ids(keys, salt, f"{discipline}|{query['id']}")
    opaque = dict(shuffled)
    packet_items = [{"id": oid, **merged[c]} for c, oid in shuffled]
    mapping_items = {opaque[c]: {"title": merged[c]["title"], "doi": merged[c]["doi"],
                                 "appearances": sorted(
                                     ({"run": label, "rank": compact.get("rank")}
                                      for label, compact in clusters[c]),
                                     key=lambda a: (a["run"], a["rank"] or 0))}
                     for c in clusters}
    run_metrics = {}
    for label, result in runs:
        metrics = result.get("metrics") or {}
        run_metrics[label] = {
            "ok": bool(result.get("ok")),
            "landmark_recall_at_10": metrics.get("landmark_recall_at_10"),
            "duplicate_rate": metrics.get("duplicate_rate"),
            "token_estimate": result.get("token_estimate"),
            "elapsed_seconds": result.get("elapsed_seconds")}
    packet = {"id": query["id"], "query": query["query"], "language": query.get("language"),
              "intent": query.get("intent"), "relevance_rubric": query.get("relevance_rubric"),
              "items": packet_items}
    return packet, {"discipline": discipline, "items": mapping_items, "run_metrics": run_metrics}


def render_packet_md(discipline: str, packets: list[dict]) -> str:
    lines = [f"# Judging packet: {discipline}", "", PACKET_INSTRUCTIONS, ""]
    for packet in packets:
        lines += [f"## {packet['id']}: {packet['query']}", "", f"Intent: {packet['intent']}", "",
                  "Rubric:"]
        for grade in ("2", "1", "0"):
            lines.append(f"- {grade}: {packet['relevance_rubric'][grade]}")
        lines.append("")
        for item in packet["items"]:
            authors = ", ".join(item["authors"]) + (" et al." if (item.get("n_authors") or 0) > 3
                                                     else "")
            meta = " | ".join(str(v) for v in (item.get("year"), item.get("venue"), authors,
                                               item.get("doi")) if v)
            lines.append(f"- **{item['id']}** {item['title']}" + (f" ({meta})" if meta else ""))
            if item.get("abstract"):
                lines.append(f"  > {item['abstract']}")
        lines.append("")
    template = {p["id"]: {i["id"]: None for i in p["items"]} for p in packets}
    lines += ["## Judgment template", "", "```json",
              json.dumps(template, ensure_ascii=False, indent=2), "```", ""]
    return "\n".join(lines)


def cmd_packets(args) -> int:
    specs, _ = load_specs(args.spec, strict_counts=not args.lenient_counts)
    runs = collect_runs(args.runs)
    names = _csv(args.disciplines, tuple(specs), "discipline") or sorted(specs)
    out_dir = Path(args.out)
    mapping = {"salt": args.salt, "runs": [{"label": label, "path": str(path)} for label, path in runs],
               "queries": {}, "skipped_queries": []}
    written = []
    for name in names:
        packets = []
        for query in specs[name]["topic_queries"]:
            loaded = []
            for label, run_dir in runs:
                path = result_path(run_dir, "search", query["id"])
                if path.exists():
                    loaded.append((label, read_json(path)))
            if not loaded:
                mapping["skipped_queries"].append(query["id"])
                continue
            packet, entry = build_query_packet(query, loaded, name, args.salt, args.include_sources)
            packets.append(packet)
            mapping["queries"][query["id"]] = entry
        if not packets:
            continue
        template = {p["id"]: {i["id"]: None for i in p["items"]} for p in packets}
        write_json(out_dir / f"{name}.json", {
            "discipline": name, "instructions": PACKET_INSTRUCTIONS, "queries": packets,
            "judgment_template": template})
        (out_dir / f"{name}.md").write_text(render_packet_md(name, packets), encoding="utf-8")
        write_json(out_dir / "judgment_templates" / f"{name}.json", template)
        written.append(name)
    write_json(out_dir / "mapping.json", mapping)
    log(f"packets for {len(written)} discipline(s) in {out_dir}; keep mapping.json away from reviewers")
    return 0


# --------------------------------------------------------------------------- scoring

def ranking_metrics(by_rank: dict[int, str], grades: dict[str, int], ideal_grades: list[int]) -> dict:
    """Credited grades per rank 1..10; a repeated work earns credit only at its first rank."""
    seen, credited = set(), []
    for rank in range(1, TOP_N + 1):
        opaque = by_rank.get(rank)
        if opaque is None:
            credited.append(0)
        elif opaque in seen:
            credited.append(0)
        else:
            seen.add(opaque)
            credited.append(grades[opaque])
    dcg = sum(g / math.log2(i + 2) for i, g in enumerate(credited))
    ideal = sorted(ideal_grades, reverse=True)[:TOP_N]
    idcg = sum(g / math.log2(i + 2) for i, g in enumerate(ideal))
    returned = len(by_rank)
    return {"p_at_10": sum(1 for g in credited if g >= 1) / TOP_N,
            "ndcg_at_10": dcg / idcg if idcg > 0 else None,
            "mean_grade": sum(credited) / returned if returned else 0.0,
            "n_returned": returned}


def validate_judgments(mapping: dict, judgments: dict[str, dict], disciplines: list[str]) -> list[str]:
    errors = []
    for name in disciplines:
        data = judgments.get(name)
        if data is None:
            errors.append(f"{name}.json: judgments file is missing")
            continue
        if not isinstance(data, dict):
            errors.append(f"{name}.json: top level must be an object {{query_id: {{item_id: grade}}}}")
            continue
        expected_queries = {q for q, e in mapping["queries"].items() if e["discipline"] == name}
        for qid in sorted(set(data) - expected_queries):
            errors.append(f"{name}.json: unknown query id {qid!r}")
        for qid in sorted(expected_queries):
            given = data.get(qid)
            if not isinstance(given, dict):
                errors.append(f"{name}.json: query {qid} has no judgments")
                continue
            expected = set(mapping["queries"][qid]["items"])
            for oid in sorted(set(given) - expected):
                errors.append(f"{name}.json {qid}: unknown item id {oid!r}")
            for oid in sorted(expected):
                grade = given.get(oid)
                if grade is None:
                    errors.append(f"{name}.json {qid}: item {oid} is not graded")
                elif isinstance(grade, bool) or not isinstance(grade, int) or grade not in (0, 1, 2):
                    errors.append(f"{name}.json {qid}: item {oid} has invalid grade {grade!r} (use 0, 1 or 2)")
    return errors


def _diff(a, b):
    return None if a is None or b is None else round(a - b, 4)


METRICS = ("p_at_10", "ndcg_at_10", "mean_grade", "landmark_recall_at_10", "duplicate_rate",
           "mean_tokens", "mean_latency_seconds")


def score_judgments(mapping: dict, judgments: dict[str, dict], disciplines: list[str]) -> dict:
    labels = [r["label"] for r in mapping["runs"]]
    rows = {label: [] for label in labels}  # per (discipline, query) metric rows
    for qid, entry in mapping["queries"].items():
        if entry["discipline"] not in disciplines:
            continue
        grades = {oid: judgments[entry["discipline"]][qid][oid] for oid in entry["items"]}
        ideal = list(grades.values())
        for label in labels:
            if label not in entry["run_metrics"]:
                continue
            by_rank = {}
            for oid, item in entry["items"].items():
                for appearance in item["appearances"]:
                    if appearance["run"] == label and appearance["rank"]:
                        by_rank[appearance["rank"]] = oid
            metrics = ranking_metrics(by_rank, grades, ideal)
            run_metrics = entry["run_metrics"][label]
            ok = run_metrics.get("ok")
            metrics.update(landmark_recall_at_10=run_metrics.get("landmark_recall_at_10") if ok else 0.0,
                           duplicate_rate=run_metrics.get("duplicate_rate") if ok else None,
                           mean_tokens=run_metrics.get("token_estimate"),
                           mean_latency_seconds=run_metrics.get("elapsed_seconds"))
            rows[label].append({"discipline": entry["discipline"], "query": qid, **metrics})

    def aggregate(selected):
        out = {"n_queries": len(selected)}
        for metric in METRICS:
            out[metric] = _mean([r.get(metric) for r in selected])
        return out

    runs = {}
    for label in labels:
        per = {name: aggregate([r for r in rows[label] if r["discipline"] == name])
               for name in disciplines}
        runs[label] = {"overall": aggregate(rows[label]),
                       "disciplines": {n: v for n, v in per.items() if v["n_queries"]},
                       "queries": rows[label]}
    baseline = mapping.get("baseline") or labels[0]
    deltas = {}
    for label in labels:
        if label == baseline:
            continue
        deltas[label] = {
            "overall": {m: _diff(runs[label]["overall"][m], runs[baseline]["overall"][m])
                        for m in METRICS},
            "disciplines": {n: {m: _diff(runs[label]["disciplines"][n][m],
                                        runs[baseline]["disciplines"].get(n, {}).get(m))
                                for m in METRICS}
                            for n in runs[label]["disciplines"]}}
    return {"baseline": baseline, "runs": runs, "deltas_vs_baseline": deltas,
            "definitions": {"p_at_10": "grade>=1 slots in ranks 1-10 / 10; repeats credited once",
                            "ndcg_at_10": "linear gains 0/1/2, ideal = judged union of all runs; "
                                          "undefined (skipped) when nothing was relevant",
                            "mean_grade": "mean credited grade over returned results"}}


def render_comparison_md(card: dict, disciplines: list[str]) -> str:
    labels = list(card["runs"])
    baseline = card["baseline"]
    lines = ["# Blind-judged comparison", "", f"Baseline: **{baseline}**", ""]

    def table(title, picker, delta_picker):
        header = ["metric"] + labels + [f"delta {lb}" for lb in labels if lb != baseline]
        lines.extend([f"## {title}", "", "| " + " | ".join(header) + " |",
                      "|" + "---|" * len(header)])
        for metric in METRICS:
            cells = [_cell(picker(lb).get(metric)) for lb in labels]
            cells += [_cell(delta_picker(lb).get(metric)) for lb in labels if lb != baseline]
            lines.append(f"| {metric} | " + " | ".join(cells) + " |")
        counts = ", ".join(f"{lb}: {picker(lb).get('n_queries')}" for lb in labels)
        lines.extend(["", f"Queries scored: {counts}", ""])

    table("Overall", lambda lb: card["runs"][lb]["overall"],
          lambda lb: card["deltas_vs_baseline"][lb]["overall"])
    for name in disciplines:
        if any(name in card["runs"][lb]["disciplines"] for lb in labels):
            table(name, lambda lb, n=name: card["runs"][lb]["disciplines"].get(n, {}),
                  lambda lb, n=name: card["deltas_vs_baseline"][lb]["disciplines"].get(n, {}))
    return "\n".join(lines)


def cmd_score(args) -> int:
    packets_dir, judgments_dir, out_dir = Path(args.packets), Path(args.judgments), Path(args.out)
    mapping_path = packets_dir / "mapping.json"
    if not mapping_path.exists():
        raise BenchmarkError(f"{mapping_path} not found; run 'packets' first")
    mapping = read_json(mapping_path)
    available = sorted({e["discipline"] for e in mapping["queries"].values()})
    judgments = {}
    for name in available:
        path = judgments_dir / f"{name}.json"
        if path.exists():
            try:
                judgments[name] = read_json(path)
            except ValueError as exc:
                raise BenchmarkError(f"{path}: invalid JSON ({exc})") from exc
    disciplines = [n for n in available if n in judgments] if args.partial else available
    if args.baseline:
        if args.baseline not in [r["label"] for r in mapping["runs"]]:
            raise BenchmarkError(f"--baseline {args.baseline!r} is not one of the packet runs")
        mapping["baseline"] = args.baseline
    errors = validate_judgments(mapping, judgments, disciplines)
    if errors:
        shown = errors[:50] + ([f"... and {len(errors) - 50} more"] if len(errors) > 50 else [])
        raise BenchmarkError("judgments are incomplete or invalid:\n  - " + "\n  - ".join(shown))
    if not disciplines:
        raise BenchmarkError("no judgments to score")
    card = score_judgments(mapping, judgments, disciplines)
    card["generated_at"] = iso(utc_now())
    write_json(out_dir / "comparison.json", card)
    (out_dir / "comparison.md").write_text(render_comparison_md(card, disciplines) + "\n",
                                           encoding="utf-8")
    log(f"scored {len(disciplines)} discipline(s); wrote {out_dir / 'comparison.md'}")
    return 0


# --------------------------------------------------------------------------- CLI

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="execute benchmark tasks and write a scorecard")
    run.add_argument("--spec", required=True)
    run.add_argument("--out", required=True)
    run.add_argument("--label", required=True)
    run.add_argument("--phases", help="comma list of: " + ",".join(PHASES))
    run.add_argument("--disciplines", help="comma list; default all in the spec directory")
    run.add_argument("--service-factory", help="FILE.py:function returning (service, closer)")
    run.add_argument("--news-bodies", choices=("stored-only", "all"), default="stored-only",
                     help="stored-only: scrape article bodies only for outlets with store_body=true; "
                          "all: also read store_body=false outlets for evaluation only")
    run.add_argument("--resume", action="store_true", help="skip tasks whose result file exists")
    run.add_argument("--retry-failed", action="store_true",
                     help="with resume behaviour, also re-run tasks whose result has ok=false")
    run.add_argument("--lenient-counts", action="store_true",
                     help="do not enforce the 5/12/3 task counts (synthetic specs)")
    packets = sub.add_parser("packets", help="build blind judging packets")
    packets.add_argument("--spec", required=True)
    packets.add_argument("--runs", required=True, help="DIR[:LABEL],DIR[:LABEL],...")
    packets.add_argument("--out", required=True)
    packets.add_argument("--disciplines")
    packets.add_argument("--salt", default="rq-bench-v1")
    packets.add_argument("--include-sources", action="store_true",
                         help="show provider names to reviewers (off: may reveal the system version)")
    packets.add_argument("--lenient-counts", action="store_true")
    score = sub.add_parser("score", help="score filled judgments and compare runs")
    score.add_argument("--packets", required=True)
    score.add_argument("--judgments", required=True)
    score.add_argument("--out", required=True)
    score.add_argument("--baseline", help="run label to compare against (default: first run)")
    score.add_argument("--partial", action="store_true",
                       help="score only disciplines that have a judgments file")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "run":
            return asyncio.run(cmd_run(args))
        if args.command == "packets":
            return cmd_packets(args)
        return cmd_score(args)
    except BenchmarkError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
