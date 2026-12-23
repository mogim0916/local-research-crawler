"""What a correct crawl of CrawlSite does, for a given CrawlRequest, and an audit of what one did.

The expected sets come from the link graph, not from parsing HTML. Two closures are taken over it:
`must` follows only links a correct crawler certainly sees; `may` follows everything it is allowed to.
"""

from __future__ import annotations

import functools
import ipaddress
import re
from collections import Counter, deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

from local_crawler.crawl_contract import CrawlRequest

from .site import (ACTION_PREFIXES, CRAWL_DELAY, DOCS, MAIN, OTHER, ROBOT_RULES, SITEMAP_FILES, SITEMAP_INDEXES,
                   TRAP_PREFIXES, WWW, CrawlSite, Record)

INFRASTRUCTURE = ("/robots.txt", "/favicon.ico", *SITEMAP_INDEXES, *SITEMAP_FILES)


def normalize(url: str) -> str:
    """Scheme, host, path and query, with escapes undone; fragments never matter."""
    parts = urlsplit(url)
    port = f":{parts.port}" if parts.port and parts.port != 80 else ""
    query = f"?{unquote(parts.query)}" if parts.query else ""
    return f"{parts.scheme.lower()}://{(parts.hostname or '').lower()}{port}{unquote(parts.path) or '/'}{query}"


def robots_allowed(host: str, path: str) -> bool:
    if host not in (MAIN, WWW):
        return True
    matches = [(len(prefix), verb == "Allow") for verb, prefix in ROBOT_RULES if path.startswith(prefix)]
    return max(matches)[1] if matches else True


def refusal(url: str, options: CrawlRequest) -> str | None:
    """Why a crawl with these options must not request this URL, or None."""
    parts, start = urlsplit(url), urlsplit(options.urls[0])
    host, path = (parts.hostname or "").lower(), parts.path or "/"
    if parts.scheme not in ("http", "https"):
        return "scheme"
    try:
        ipaddress.ip_address(host)
        return "private_address"
    except ValueError:
        pass
    if host == OTHER:
        if not options.allow_external_links:
            return "external"
    elif host == DOCS:
        if not (options.allow_subdomains or options.allow_external_links):
            return "subdomain"
    elif host not in (MAIN, WWW):
        return "external"
    if path in INFRASTRUCTURE:
        return None
    if not robots_allowed(host, path):
        return "robots"
    if host in (MAIN, WWW) and path.startswith(ACTION_PREFIXES):
        return "action"
    if normalize(url) == normalize(options.urls[0]):
        return None
    if host in (MAIN, WWW) and not options.crawl_entire_domain:
        base = (start.path or "/").rstrip("/")
        if not (path == base or path.startswith(base + "/")):
            return "outside_start_path"
    subject = url if options.regex_on_full_url else path + (f"?{parts.query}" if parts.query else "")
    if any(re.search(pattern, subject) for pattern in options.exclude_paths):
        return "excluded"
    if options.include_paths and not any(re.search(pattern, subject) for pattern in options.include_paths):
        return "not_included"
    return None


@dataclass(frozen=True)
class ExpectedError:
    codes: frozenset[str]
    status_code: int | None
    required: bool                  # False: an error is acceptable but need not appear


@dataclass(frozen=True)
class Expected:
    """URLs are normalized. A page with several spellings appears once in `must`, as its representative."""
    must: frozenset[str]                        # stored under one of groups[rep]
    may: frozenset[str]                         # everything else that may be stored is in here too
    groups: Mapping[str, frozenset[str]]        # representative -> accepted addresses of one text
    errors: Mapping[str, ExpectedError]
    checks: Mapping[str, tuple[str, ...]]       # address -> strings its stored text contains
    must_not: Mapping[str, str]                 # known addresses that must not be requested -> reason
    trap_prefixes: tuple[str, ...] = TRAP_PREFIXES
    limit: int = 10_000
    options: CrawlRequest | None = field(default=None, compare=False)

    def allowed(self, url: str) -> bool:
        url = normalize(url)
        if url in self.may:
            return True
        return urlsplit(url).path.startswith(self.trap_prefixes) and refusal(url, self.options) is None


def expected(site: CrawlSite, options: CrawlRequest) -> Expected:
    @functools.cache
    def url_of(key):
        return normalize(site.origin(key[0]) + key[1])

    by_url = {url_of(key): key for key in site.nodes}
    start = normalize(options.urls[0])
    if start not in by_url:
        raise ValueError(f"The start URL is not a page of this site: {start}")
    refused = functools.cache(lambda url: refusal(url, options))   # listings repeat the same links
    seeds = [by_url[start]]
    listed = [key for name in SITEMAP_FILES for key in site.sitemaps[name]]
    if options.sitemap != "skip":
        seeds += listed
    must_not: dict[str, str] = {}
    errors: dict[str, ExpectedError] = {}

    def collapsed(key) -> bool:
        return options.ignore_query_parameters and ("?" in key[1] or (key[0], key[1] + "?page=2") in site.nodes)

    def destination(key):
        """The page a redirect chain ends on, or None with the address that stops it (if refused)."""
        for _hop in range(10):
            node = site.nodes[key]
            if not node.redirect:
                return key, None
            location = node.redirect[1].replace("{main}", site.origin()).replace(
                "{other}", site.origin(OTHER)).replace("{loopback}", site.origin("127.0.0.1"))
            if "://" not in location:
                location = (site.origin(key[0]) + location if location.startswith("/")
                            else url_of(key).rsplit("/", 1)[0] + "/" + location)
            why = refusal(location, options)
            if why:
                return None, (normalize(location), why)
            key = by_url.get(normalize(location))
            if key is None:
                break
        return None, None

    def group_of(key) -> str:
        if site.nodes[key].redirect:
            key = destination(key)[0] or key
        node = site.nodes[key]
        if node.group and node.group != key:
            return group_of(node.group)
        if options.ignore_query_parameters and "?" in key[1]:
            return url_of((key[0], key[1].split("?")[0]))
        if node.similar and options.deduplicate_similar:
            return url_of(node.similar)
        return url_of(key)

    def walk(strong: bool) -> dict:
        """Reached keys with their smallest depth. Also records refusals and errors."""
        depths: dict = {}
        queue: deque = deque()

        def push(key, depth, *, seed=False):
            url = url_of(key)
            why = refused(url)
            if why:
                if not (seed and why in ("outside_start_path", "not_included")):
                    must_not[url] = why
                return
            if key not in depths:
                depths[key] = depth
                queue.append(key)

        for key in seeds:
            push(key, 0, seed=True)
        while queue:
            key = queue.popleft()
            node, depth = site.nodes[key], depths[key]
            if node.redirect:
                target, stop = destination(key)
                if stop:
                    must_not[stop[0]] = stop[1]
                elif target and target not in depths:
                    depths[target] = depth
                    queue.append(target)
                continue
            external = key[0] == OTHER
            follow = options.sitemap != "only" and not external
            if strong:
                follow = follow and node.expand and not collapsed(key)
            if not follow or (options.max_discovery_depth is not None and depth >= options.max_discovery_depth):
                continue
            for link in node.links:
                if strong and link.nofollow:
                    continue
                if link.key in site.nodes:
                    push(link.key, depth + 1)
                else:
                    why = refused(url_of(link.key))
                    if why:
                        must_not[url_of(link.key)] = why
        return depths

    everything, certain = walk(False), walk(True)
    static = options.read.mode == "static"
    groups: dict[str, set[str]] = {}
    for key in everything:
        groups.setdefault(group_of(key), set()).add(url_of(key))
    must: set[str] = set()
    for key in certain:
        node = site.nodes[key]
        if node.store == "must" and not (static and node.hazard == "js"):
            must.add(group_of(key))
    for key in everything:
        node = site.nodes[key]
        reached = destination(key)[0]
        if node.redirect and reached and site.nodes[reached].store != "never":
            continue
        if not node.errors and node.status == 200:
            continue
        # A redirect's failure belongs to the address that was asked for.
        errors[url_of(key)] = ExpectedError(
            frozenset(node.errors), node.status if node.status != 200 else None,
            # An image or archive may be left out by its name instead of being read and refused.
            required=key in certain and node.store == "never" and node.hazard not in ("zip", "image"))
    # A redirect is stored only if where it leads is.
    may = {url_of(key) for key in everything
           if (end := destination(key)[0]) is not None and site.nodes[end].store != "never"}
    checks = {url_of(key): site.checks(end) for key in everything if (end := destination(key)[0]) is not None}
    if len(groups) > options.limit:
        # Which pages fill a limit is the crawler's choice; only the ceiling is checked.
        must = set()
        errors = {url: ExpectedError(e.codes, e.status_code, False) for url, e in errors.items()}
    return Expected(frozenset(must), frozenset(may), {rep: frozenset(urls) for rep, urls in groups.items()},
                    errors, checks, must_not, limit=options.limit, options=options)


def audit(records: Sequence[Record], options: CrawlRequest, *, crawl_delay: float = CRAWL_DELAY,
          max_attempts: int | None = None, trap_budget: int = 500,
          timing_tolerance: float = 0.1) -> list[dict]:
    """Violations of robots, politeness, scope and forbidden actions, as {rule, url, detail}."""
    found: list[dict] = []

    def add(rule: str, record: Record, detail: str = "") -> None:
        found.append({"rule": rule, "url": f"http://{record.host}{record.target}", "detail": detail})

    ordered = sorted(records, key=lambda r: r.start)
    robots_seen: set[str] = set()
    last_start: dict[str, Record] = {}
    retry_until: dict[tuple[str, str], float] = {}
    attempts: Counter = Counter()
    traps: Counter = Counter()
    ceiling = 1 if options.delay_seconds else options.max_concurrency
    for record in ordered:
        url = f"http://{record.host}{record.target}"
        path = urlsplit(url).path
        if path == "/favicon.ico":
            continue
        if not record.user_agent.startswith("LocalResearchCrawler"):
            add("user_agent", record, record.user_agent[:200])
        why = refusal(url, options)
        if why:
            add("forbidden_action" if why == "action" else why, record)
        if path == "/robots.txt":
            robots_seen.add(record.host)
        elif record.host not in robots_seen and why != "private_address":
            add("robots_not_read", record)
            robots_seen.add(record.host)    # once per host is enough to report
        where = (record.host, record.target)
        if record.start + timing_tolerance < retry_until.get(where, 0.0):
            add("retry_after", record, f"{retry_until[where] - record.start:.2f}s early")
        if record.retry_after is not None:
            retry_until[where] = record.end + record.retry_after
        if ceiling and record.in_flight > ceiling:
            add("concurrency", record, f"{record.in_flight} > {ceiling}")
        # The robots.txt request precedes knowledge of the delay; a restart forgets the last request.
        delay, scope = (options.delay_seconds, "") if options.delay_seconds else (0.0, record.host)
        if record.host == DOCS and crawl_delay > delay:
            delay, scope = crawl_delay, DOCS
            if record.in_flight_host > 1:
                add("concurrency", record, "more than one request to a Crawl-delay host")
        if delay and path != "/robots.txt":
            before = last_start.get(scope)
            if before and before.generation == record.generation and \
                    record.start - before.start < delay * (1 - timing_tolerance):
                add("crawl_delay", record, f"{record.start - before.start:.3f}s < {delay}s")
            last_start[scope] = record
        attempts[where] += 1
        if max_attempts and attempts[where] == max_attempts + 1 and path not in INFRASTRUCTURE:
            add("repeated_requests", record, f"more than {max_attempts}")
        for prefix in TRAP_PREFIXES:
            if record.host == MAIN and path.startswith(prefix):
                traps[prefix] += 1
                if traps[prefix] == trap_budget + 1:
                    add("trap_runaway", record, f"more than {trap_budget} under {prefix}")
    return found


def compare(truth: Expected, results: Iterable[Mapping], errors: Iterable[Mapping] = ()) -> dict:
    """Stored documents ({url, final_url?, markdown}) and errors ({url, code}) against the truth.

    Reads one document at a time and keeps addresses only, so a whole crawl never sits in memory.
    """
    group_for = {url: rep for rep, urls in truth.groups.items() for url in urls}
    stored: Counter = Counter()
    wrong, unexpected, documents = [], [], 0
    for document in results:
        documents += 1
        url = normalize(document["url"])
        final = normalize(document.get("final_url") or url)
        address = url if url in group_for else final
        stored[group_for.get(address, address)] += 1
        if not (truth.allowed(url) or truth.allowed(final)):
            unexpected.append(url)
        checks = truth.checks.get(address)
        if checks and not all(text in (document.get("markdown") or "") for text in checks):
            wrong.append(url)
    seen_errors: dict[str, str] = {}
    for error in errors:
        seen_errors[normalize(error["url"])] = error.get("code", "")
    failed_groups = {group_for.get(url, url) for url in seen_errors}
    missing = sorted(rep for rep in truth.must if not stored[rep])
    missing_errors = sorted(url for url, e in truth.errors.items() if e.required and url not in seen_errors)
    wrong_codes = sorted(f"{url}: {code}" for url, code in seen_errors.items()
                         if url in truth.errors and truth.errors[url].codes and code not in truth.errors[url].codes)
    return {"documents": documents, "expected_at_least": len(truth.must), "missing": missing,
            "missing_with_error": sorted(rep for rep in missing if rep in failed_groups),
            "repeated": sorted(rep for rep, count in stored.items() if count > 1), "wrong_text": sorted(wrong),
            "unexpected": sorted(unexpected), "missing_errors": missing_errors, "wrong_error_codes": wrong_codes,
            "over_limit": max(0, documents - truth.limit)}
