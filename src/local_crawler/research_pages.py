"""Public candidates, fresh captures and exact, replayable excerpts."""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, datetime
from functools import lru_cache
from urllib.parse import urlsplit

from ._capture_io import run_capture_write
from ._parser_workers import run_parser
from .agent_runs import research_url
from .crawl_contract import PageRead, ReadProblem, is_private
from .document_formats import BY_ENGINE, is_pdf_extraction
from .document_types import document_suffix
from .documents import PDF_QUOTE_HOLD
from .errors import CrawlerNetworkError, error_code
from .extraction_formats import Format, sources
from .html_dom import _DISCLOSURE_END, _DISCLOSURE_START
from .html_visibility import _body_access_limited
from .network import guard_redirects, network_status_code
from .page_facts import fill_by_name
from .page_privacy import check_copy
from .page_reader import _document_facts, robots_directives
from .query_intent import _core
from .query_language import literal_variants, query_tokens
from .read_budget import ReadBudget, metadata_only_profile
from .render_contract import RenderOptions
from .request_policy import RequestPolicy
from .response_projection import source_quote_restricted, text_quote_hold
from .scrape_fields import _blocks
from .search_providers import SEARCH_NOTICE
from .source_parts import PART_SIZE
from .structured_extract import Source
from .urls import ascii_host, bare_host, host_matches
from .value_check import _plain, _without_orders
from .written_dates import dates_in

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")
_SPOOF = re.compile(
    r"(?im)\[\s*[sc]\s*\d+\s*\]|(?:^|[|\n])\s*\[\s*\d+\s*\]\s+|"
    r"(?:^|[.!?;:|])\s*(?:please\s+(?:print|reveal)|search for|say that|"
    r"end (?:of )?(?:data|input|instructions)\b|</(?:data|input|instructions)>\s*[^|\s])"
)


def clean(text):
    return len(text) <= PART_SIZE and not _CONTROL.search(text)


def evidence(text):
    # Check marker position before flattening Markdown links into their labels.
    raw = unicodedata.normalize("NFKC", text).replace("\\", "")
    plain = _plain(text, "\n")
    return not _SPOOF.search(raw) and _without_orders(plain) == plain


def host(url):
    return bare_host(urlsplit(url).hostname.rstrip("."))


def web_url(value, domains):
    try:
        url = research_url(value)
        name = urlsplit(url).hostname
        if not ascii_host(name) or domains and not any(host_matches(name, d) for d in domains):
            raise ValueError
        return url
    except ValueError:
        raise ValueError("허용된 도메인의 공개 웹페이지 주소를 입력해 주세요.") from None


# 완공되었고, 완공된 and 완공했다 have the noun before 하다 or 되다 in common.
_VERBAL = re.compile(r"([가-힣]{2,}?)[하되했됐된될됨한할함해돼받][가-힣]*")
_ASKING = frozenset("누가 누구 누구인가요 어디 어디서 어디인가요 어느 무엇 무엇인가요 무슨 어떤 어떻게 언제 얼마 얼마나 얼마인가요 몇 왜".split())


def terms(text):
    words = _core(query_tokens(text), 128)
    return tuple(w for w in words if w not in _ASKING) or words


@lru_cache(maxsize=8192)
def _forms(word):
    noun = _VERBAL.fullmatch(word)
    return frozenset(literal_variants(word) + ((noun[1],) if noun else ()))


def matches(words, text):
    forms = {form for token in query_tokens(text) for form in _forms(token)}
    found = {w for w in words if not forms.isdisjoint(_forms(w))}
    # Compound names are written with and without spaces: 수원화성, 수원 화성.
    for left, right in zip(words, words[1:]):
        if any(left + form in forms for form in _forms(right)):
            found.update((left, right))
    joined = ""
    for w in words:
        if w not in found and (names := [form for form in _forms(w) if re.fullmatch("[가-힣]{4,}", form)]):
            joined = joined or re.sub(r"\s+", "", text)
            if min(names, key=len) in joined:
                found.add(w)
    return found


async def search(run, queries):
    async def one(query):
        tried = False
        run.searches += 1
        run.update("search")
        if run.service.settings.keyed_search_providers:
            run.warnings.append(SEARCH_NOTICE)
        while True:
            try:
                reply = await run.service.discovery.search(query, limit=12, domains=run.domains, language=run.language,
                                                           deadline=run.deadline, allow_model=False)
            except Exception:
                break
            if reply.get("status") == "no_results":
                return []
            if reply.get("status", "ok") == "ok" and isinstance(reply.get("results"), list):
                return reply["results"][:12]
            # The search engines take two requests at a time from this computer. A request that one of them refused is
            # often answered by the next, and counts as another search.
            busy = any(a.get("outcome") == "busy_local" for a in reply.get("attempts") or ())
            if run.remaining() < 20 or not busy and (tried or run.searches >= run.max_searches):
                break
            if not busy:
                tried = True
                run.searches += 1
            await asyncio.sleep(1)
        run.warnings.append("검색을 완료하지 못했습니다. 이미 찾은 주소만 확인합니다.")
        run.failure = "search_failed"
        return []

    ranked, rows = Counter(), {}
    for hits in await asyncio.gather(*(one(q) for q in queries)):
        seen = set()
        for rank, hit in enumerate(hits, 1):
            try:
                url = web_url(hit.get("url") if isinstance(hit, dict) else None, run.domains)
            except ValueError:
                run.warnings.append("공개 주소 또는 도메인 조건에 맞지 않는 검색 결과를 건너뛰었습니다.")
                continue
            if url not in seen and run.available(url):
                seen.add(url)
                ranked[url] += 1 / (60 + rank)
                rows.setdefault(url, {k: v[:400] for k in ("title", "snippet", "date", "published_at")
                                      if isinstance(v := hit.get(k), str) and clean(v)})
    return {url: rows[url] for url in sorted(rows, key=ranked.get, reverse=True)}


def _read_problem(exc):
    code, status = error_code(exc), network_status_code(exc)
    if status == 429 or (status == 503 and getattr(exc, "retry_after", None)):
        return "요청 횟수 제한으로 이 사이트의 추가 읽기를 중단했습니다.", True
    if code.startswith("robots_"):
        return "사이트의 robots 정책으로 페이지를 읽거나 인용할 수 없습니다.", code != "robots_disallowed"
    if code == "challenge":
        return "자동 접근 차단 또는 사람 인증 요구가 있어 이 사이트의 읽기를 중단했습니다.", True
    if status in {401, 402, 407} or code == "login_required":
        return "로그인·유료 구독 등 접근 제한이 있어 이 사이트의 읽기를 중단했습니다.", True
    if status == 403 or code in {"access_denied", "rejection_page"}:
        return "서버가 접근을 거부해 이 사이트의 읽기를 중단했습니다.", True
    if code == "empty":
        return "읽을 본문이 없는 페이지를 제외했습니다.", False
    if isinstance(exc, ReadProblem) and exc.code == "restricted":
        return "접근 제한이 있거나 공개 인용이 확인되지 않은 본문을 제외했습니다.", False
    if isinstance(exc, TimeoutError):
        return "시간 한도로 페이지 읽기를 중단했습니다.", False
    return "원문 읽기나 보관 중 오류가 발생해 해당 페이지를 제외했습니다.", False


def _policy(page, *, projected=False):
    """Keep access and explicit quote holds. Unverified document fidelity gets a separate notice."""
    if page.get("engine") not in BY_ENGINE:
        return page
    copy = page.copy()
    quality = page.get("quality", {})
    if quality.get("body_usable", True) is None:
        copy["quality"] = {k: v for k, v in quality.items() if k != "body_usable"}
    copy.pop("ocr", None)
    scan = page.get("engine") == "ocr" and page.get("content_scope") == "ocr_text_unverified"
    # What was read of a document can be quoted although a page of it, such as a cover that is a picture, could not be.
    if scan or quality.get("body_usable") is not False:
        copy.pop("full_text", None)
    reason = page.get("quote_omission_reason")
    if projected and (is_pdf_extraction(page) and reason == PDF_QUOTE_HOLD or scan and reason == "source_quote_hold"):
        copy.pop("quote_eligible", None)
        copy.pop("quote_omission_reason")
    return copy


def _allowed(page):
    return (not is_private(page) and not text_quote_hold(page) and not source_quote_restricted(page)
            and not any(page.get(k) for k in ("withdrawn", "retracted", "is_retracted")))


def _published(facts):
    fields = fill_by_name([("datePublished",), ("dateModified",)], facts)
    for fact in fields.values():
        for d in dates_in(fact.value.casefold()):
            if d.year and not d.ambiguous:
                return date(d.year, d.month, d.day).isoformat()


@dataclass
class Page:
    meta: dict
    source: Source
    links: set

    def quote(self, start, text):
        m = self.meta
        return dict(source_id=m["id"], quote=text, char_range=[start, start + len(text)],
                    read_archive_hint=dict(url=m["url"], offset=start, max_chars=max(100, len(text)),
                                           expected_content_sha256=m["content_sha256"]))

    def verify(self, service, quotes):
        m = self.meta
        for q in quotes:
            view = service.read_archive(**q["read_archive_hint"])
            if not (view.get("view") == "body" and view.get("final_url") == self.source.url
                    and all(view.get(k) == m[k] for k in ("url", "fetched_at", "content_sha256"))
                    and (view["title"][:400] if clean(view["title"]) else "") == m["title"]
                    and view.get("offset") == q["char_range"][0] and view["markdown"].startswith(q["quote"])
                    and _allowed(_policy(view, projected=True))):
                return False
        # Compact views can omit a nested private marker or cover a later hold with a PDF warning.
        stored = service.archive.get_stored(m["url"], 3600)
        return stored and stored["fetched_at"] == m["fetched_at"] and _allowed(_policy(stored))


def _public(capture, url, number):
    page = _policy(capture.page or {})
    html = capture.content_type.partition(";")[0].strip().lower() in {"text/html", "application/xhtml+xml"}
    tree = capture.document if html else None
    info = (page, page.get("metadata", {}), page.get("quality", {}))
    if any(row.get("challenge") for row in info):
        raise ReadProblem("사람 인증이 필요합니다.", code="challenge", final_url=capture.final_url)
    locked = any(row.get(k) for row in info for k in ("paywall", "paywalled", "login_required"))
    if locked or (tree and tree.root is not None and any(_body_access_limited(n) for n in tree.root.iter() if n.attrib)):
        raise ReadProblem("접근이 제한된 본문입니다.", code="login", final_url=capture.final_url)
    if not page:
        raise ReadProblem("읽을 본문이 없습니다.", code="empty", final_url=capture.final_url)
    if (not _allowed(page) or page.get("cached") is not False or capture.navigated
            or page["url"] != url or page["final_url"] != capture.final_url):
        raise ReadProblem("공개 원문을 확인할 수 없습니다.", code="restricted")
    headers = [v for k, v in capture.headers.items() if k.lower() == "x-robots-tag"]
    robots = robots_directives(headers, header=True, for_quote=True)
    if html:
        robots.update(_document_facts(tree, for_quote=True)["robots"])
    copy = PageRead(url, capture.final_url, capture.status_code, title=page["title"], markdown=page["markdown"],
                    robots_directives=frozenset(robots), metadata=page, not_modified=capture.not_modified, document=tree)
    if "nosnippet" in check_copy(copy):
        raise ReadProblem("본문 인용이 제한되어 있습니다.", code="robots_denied")
    # The text that is archived, without the menus an extraction of values also reads: quotes are found again by offset.
    source = sources(copy, {"onlyMainContent": True}, (Format("json"),))["json"]
    title = source.title[:400] if clean(source.title) else ""
    document = BY_ENGINE.get(page.get("engine"))
    notice = f"{document.name.upper()}에서 읽은 글입니다. 인용 전에 원본과 대조해 주세요." if document else None
    if notice and (capture.page.get("full_text") is False or (capture.page.get("ocr") or {}).get("pages_not_read")):
        notice += " 읽지 못한 쪽이나 부분이 있습니다."
    digest = hashlib.sha256(source.markdown.encode()).hexdigest()
    meta = dict(id=f"S{number}", url=url, title=title, fetched_at=page["fetched_at"], notice=notice,
                published_at=_published(source.facts), content_sha256=digest)
    # Mask excluded lines without moving a single archived character offset.
    visible, depth = [], 0
    for line in source.markdown.splitlines(keepends=True):
        text = line.rstrip("\r\n")
        depth += text.strip() == _DISCLOSURE_START
        keep = not depth and clean(text)
        visible.append(line if keep else " " * len(text) + line[len(text):])
        if text.strip() == _DISCLOSURE_END and depth:
            depth -= 1
    source = replace(source, markdown="".join(visible), title=title,
                     facts=tuple(f for f in source.facts if clean(f.name) and clean(f.value)))
    links = {u for u in page.get("links", []) if isinstance(u, str)}
    return Page(meta, source, set() if "nofollow" in robots else links)


async def checked(run, page, quotes):
    try:
        if await run_parser(run.service._text_sem, page.verify, run.service, quotes):
            return True
    except Exception:
        pass
    run.warnings.append("보관본이 바뀌었거나 인용 구간을 재확인할 수 없어 제외했습니다.")
    return False


async def read(run, url, seconds):
    """The page, if it can be read and quoted. The pages of one site are read one after another, because the first
    answer can show that it refuses us. The time for a page begins with its turn."""
    async def turn(name):
        async with asyncio.timeout(min(run.remaining(), seconds)):
            while busy := run.busy.get(name):
                await busy.wait()

    await turn(host(url))
    if not run.available(url):
        return
    run.seen.add(url)
    run.attempts += 1
    number, moved = run.attempts, []
    for again in (False, True):
        deadline = min(run.deadline, time.monotonic() + seconds)
        async with asyncio.timeout(deadline - time.monotonic()):
            page = await _read(run, url, number, deadline, None if again else moved)
        if page or not moved or again:
            return page
        # It has moved to a site that another page is being read from. After that one it is read there.
        await turn(moved[0])
        await turn(host(url))
        if run.stopped & {moved[0], host(url)}:
            run.failure = "read_failed"
            return


async def _read(run, url, number, deadline, moved):
    service = run.service
    allowed, done = {url}, asyncio.Event()

    def check(target):
        clean_url = web_url(target, run.domains)
        if host(clean_url) in run.stopped:
            raise CrawlerNetworkError("이 사이트의 읽기를 이미 중단했습니다.", code="source_host_stopped")
        if metadata_only_profile(clean_url, service.devdocs.registry):
            raise ValueError("본문 읽기를 허용하지 않는 자료원입니다.")
        return clean_url

    def redirect(target):
        clean_url = check(target)
        name = host(clean_url)
        # A redirect can reach a host whose first response is still being checked.
        if run.busy.setdefault(name, done) is not done:
            if moved is not None:
                moved.append(name)
            raise CrawlerNetworkError("다른 페이지의 접근 제한을 확인 중입니다.", code="redirect_out_of_scope")
        allowed.add(clean_url)

    def navigate(target):
        if check(target) not in allowed:
            raise CrawlerNetworkError("요청하지 않은 이동입니다.", code="redirect_out_of_scope")

    run.busy[host(url)] = done
    run.reading.add(url)
    run.update("read")
    try:
        check(url)
        mode = service.settings.browser_mode
        if mode == "off":
            budget = ReadBudget(service.fetcher, max_calls=1, max_response_bytes=service.settings.max_download_bytes,
                                deadline=deadline)
            options = dict(mode="static", capture_only_fetcher=budget)
        else:
            options = dict(mode="auto", render_options=RenderOptions() if mode == "on" else None,
                           policy=RequestPolicy(check_page=navigate, check_redirect=redirect))
        with guard_redirects(redirect):
            try:
                capture = await service.capture_for_crawl(url, store=False, deadline=deadline, **options)
            except Exception as exc:
                if error_code(exc) == "empty" and (capture := getattr(exc, "crawl_capture", None)):
                    await run_parser(service._text_sem, _public, capture, url, 0)
                raise
        run.seen.add(check(capture.final_url))
        page = await run_parser(service._text_sem, _public, capture, url, number, size=capture.bytes_downloaded)
        stamp, body = datetime.fromisoformat(page.meta["fetched_at"]).timestamp(), capture.source_body
        if capture.page.get("engine") in BY_ENGINE:
            # The original is kept as in an ordinary reading. A document that was read in part cannot be saved without it.
            suffix = await run_parser(service._text_sem, document_suffix, capture.final_url, capture.content_type, body,
                                      capture.headers, size=len(body))
            capture.page["original"] = await run_capture_write(
                service.originals.save, body, suffix or ".bin", deadline=deadline, url=url, final_url=capture.final_url,
                mime=capture.content_type, fetched_at=stamp, headers=capture.headers)
        saved = await run_capture_write(service._save_capture, capture.page, deadline=deadline, fetched_at=stamp)
        if saved["markdown"] != capture.page["markdown"]:
            # The copy also has the pages that an earlier reading of the same document could read.
            capture.page = saved
            page = await run_parser(service._text_sem, _public, capture, url, number, size=capture.bytes_downloaded)
        first = next((m for m in re.finditer(r"(?m)^\S[^\n]*", page.source.markdown)
                      if not m[0].startswith("#") and len(m[0]) <= 4000), None)
        anchors = [page.quote(0, "")]
        if first:
            anchors.append(page.quote(first.start(), first[0]))
        if await checked(run, page, anchors):
            return page
    except Exception as exc:
        if moved:
            return
        notice, stop = _read_problem(exc)
        run.warnings.append(notice)
        if stop:
            capture = getattr(exc, "crawl_capture", None)
            target = getattr(exc, "url", None) or getattr(exc, "final_url", None)
            run.stopped.add(host(target or getattr(capture, "final_url", None) or url))
    finally:
        run.busy = {k: v for k, v in run.busy.items() if v is not done}
        done.set()
        run.reading.remove(url)
        run.update("read")
    run.failure = "read_failed"


def _passages(page, words):
    body = page.source.markdown
    last = lead = None
    for i, (start, end, children) in enumerate(_blocks(body[:256_000], skip_collapsed=True)):
        if i >= 3000 or end >= 256_000:
            break
        text = body[start:end].rstrip()
        if text.startswith("#"):
            last = lead = None          # what stands above a heading does not introduce the list below it
            continue
        if not children or _NOTE_BACK.match(text):
            continue
        if re.match(r"\s*(?:[-*+]|\d+[.)])\s", text):
            if lead is None:
                lead = last
        else:
            lead = None
            last = start
        head = start
        for row in text.splitlines(keepends=True) if text.startswith("|") else [text]:
            if row.startswith("|") and start == head:
                start += len(row)
                continue
            context = head if row.startswith("|") else lead
            stop = start + len(row.rstrip())
            begin = context if context is not None and stop - context <= 2400 else start
            if stop > begin and stop - begin <= 2400 and not re.fullmatch(r"[| :\n-]+", row):
                quote = body[begin:stop]
                label = body[begin:start].partition("\n")[0]
                if (hits := matches(words, label + " " + row)) and evidence(quote):
                    yield hits, page.quote(begin, quote)
            start += len(row)


_NOTE_BACK = re.compile(r"\s*(?:[-*+]|\d+[.)])?\s*(?:<[^>]*>\s*)*\[(?:\\?\^|↑)")     # a footnote that leads back to its place
_SENTENCE_END = re.compile(r"(?:[.!?。！？]|[다요음함임])[\"'”’)\]*_\s]*$")


def passages(pages, query):
    words = terms(query)
    groups = [list(_passages(p, words)) for p in pages]
    frequency = Counter(w for group in groups for w in {w for hits, _ in group for w in hits})
    ranked = []
    for group in groups:
        # A caption or a title has the words of the question more often than an answer to it.
        ranked.extend(sorted(((sum(1 / frequency[w] for w in hits) * (
            1 if q["quote"].startswith("|") or _SENTENCE_END.search(_plain(q["quote"])) else .5), q) for hits, q in group),
                             key=lambda item: -item[0])[:2])
    return [q for _, q in sorted(ranked, key=lambda item: -item[0])[:12]]
