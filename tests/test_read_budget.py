"""One budget for every kind of read, and one way of the documentation reader through the shared steps."""

import asyncio
from contextlib import aclosing
import json
import time

from lxml import html
import pytest

from local_crawler.errors import CrawlerError, error_code
from local_crawler.network import CrawlerNetworkError, FetchResult, caller_policy
from local_crawler.read_budget import ReadBudget
from local_crawler.universal_research import ResearchBudget
from test_devdocs_refresh import offline as offline, stock_service as stock_service
from test_research_read_recovery import targets

A, B = "https://docs.example.test/guide/", "https://docs.example.test/reference/"
QUERY = "해솔과학관의 개장 시간은 언제인가요?"
TEXT = "해솔과학관의 개장 시간은 매일 오전 9시입니다. 입장 마감 후에는 입장이 불가능합니다. 어린이도 마찬가지입니다."


class Fetcher:
    """Answers from {url: size or exception}. A redirect out of scope is refused before its target is asked."""

    def __init__(self, answers):
        self.answers, self.asked = answers, []

    async def fetch(self, url, *, scope_prefix=None, respect_robots=True, max_bytes=None):
        self.asked.append((url, max_bytes))
        answer = self.answers[url]
        if isinstance(answer, Exception):
            raise answer
        return FetchResult(url, b"x" * answer, "text/plain", 200)


def moved(to, received=3):
    exc = CrawlerNetworkError("Redirect left the scope.", url=to, code="redirect_out_of_scope")
    exc.downloaded_bytes = exc.download_charge_bytes = received
    return exc


def used(budget):
    return budget.calls, budget.received, budget.charged


async def test_a_child_counts_for_itself_and_for_its_parent():
    outer = ReadBudget(Fetcher({A: 4, B: 4}), max_calls=9, max_bytes=20, max_response_bytes=8)
    first, second = (ReadBudget(outer, max_calls=1, max_bytes=6, call_limit="page_request_limit") for _ in range(2))
    await first.fetch(A)
    with pytest.raises(CrawlerError, match="page_request_limit") as stopped:
        await first.fetch(B)
    await second.fetch(B)
    assert error_code(stopped.value) == "budget_exhausted" and first.limits == ["page_request_limit"]
    assert used(first) == used(second) == (1, 4, 4) and used(outer) == (2, 8, 8) and not outer.limits
    assert outer.fetcher.asked == [(A, 6), (B, 6)]


async def test_the_parent_ends_a_child_that_has_room_left_and_names_the_reason_once():
    outer = ReadBudget(Fetcher({A: 5, B: CrawlerNetworkError("size limit", code="too_large")}), max_calls=9, max_bytes=8)
    child = ReadBudget(outer, max_calls=5, max_response_bytes=6)
    await child.fetch(A)
    with pytest.raises(CrawlerNetworkError) as spent:
        await child.fetch(B)
    # The page was within its own bound: what the whole task had left was not enough.
    assert error_code(spent.value) == "download_byte_limit" and outer.limits == ["download_byte_limit"]
    assert used(child) == used(outer) == (2, 5, 8)
    with pytest.raises(CrawlerError, match="download_byte_limit"):
        await child.fetch(A)
    assert len(outer.fetcher.asked) == 2


async def test_a_spent_deadline_asks_nothing():
    budget = ReadBudget(Fetcher({A: 1}), max_calls=5, deadline=time.monotonic() - 1)
    with pytest.raises(CrawlerError, match="total_timeout") as late:
        await budget.fetch(A)
    assert error_code(late.value) == "timeout" and not budget.fetcher.asked and budget.limits == ["total_timeout"]


async def test_a_redirect_into_another_scope_is_asked_there_under_the_same_allowance():
    start = A + "old"
    budget = ReadBudget(Fetcher({start: moved(B + "new"), B + "new": 4}), max_calls=5)
    result = await budget.fetch_within(start, [A, B], max_bytes=10)
    assert result.url == B + "new" and budget.fetcher.asked == [(start, 10), (B + "new", 7)]
    assert (result.downloaded_bytes, result.download_charge_bytes) == (7, 7) and used(budget) == (2, 7, 7)
    with pytest.raises(CrawlerError) as small:
        await budget.fetch_within(start, [A, B], max_bytes=3)
    assert error_code(small.value) == "too_large"


@pytest.mark.parametrize("answers", [
    {A + "1": moved("https://other.example.test/")}, {A + "1": moved("")},
    {A + "1": moved(B + "1"), B + "1": moved(A + "1")},
])
async def test_a_redirect_out_of_every_scope_or_in_a_circle_stays_refused(answers):
    budget = ReadBudget(Fetcher(answers), max_calls=20)
    with pytest.raises(CrawlerError) as refused:
        await budget.fetch_within(A + "1", [A, B])
    assert error_code(refused.value) == "redirect_out_of_scope" and budget.calls == len(answers)


async def test_a_cancelled_request_is_counted_and_leaves_no_policy_behind():
    started = asyncio.Event()

    class Slow:
        async def fetch(self, url, **options):
            assert caller_policy().check_redirect
            started.set()
            await asyncio.Event().wait()

    budget = ReadBudget(Slow(), max_calls=1)
    task = asyncio.create_task(budget.fetch(A))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert budget.stop_reason() == "logical_request_limit" and not budget.failures
    assert caller_policy().check_redirect is None


async def test_the_rules_of_research_hold_on_the_redirects_of_a_child():
    registry = [{"id": "catalog", "scopes": [B], "access_policy": "metadata_only"}]

    class Redirecting:
        async def fetch(self, url, **options):
            caller_policy().check_redirect(B + "record")
            raise AssertionError("the target must not be asked")

    outer = ResearchBudget(Redirecting(), registry, 100, read_recovery=True)
    with pytest.raises(CrawlerNetworkError, match="metadata_only"):
        await ReadBudget(outer, max_calls=2).fetch(A)
    assert not outer.failures and not outer.stopped


# ---- The documentation reader on the shared steps ----

ROOT = "https://museum.example.test/guide/"
START = ROOT + "a"


def page(body=TEXT, head=""):
    raw = f'<html lang="ko"><head><title>해솔과학관</title>{head}</head><body><main><h1>관람</h1><p>{body}</p></main></body></html>'
    return 200, {"content-type": "text/html; charset=utf-8"}, raw.encode()


async def test_a_known_alternate_that_answers_with_a_web_page_is_not_the_document(offline):
    service, wires = offline({START + ".md": page("찾으시는 문서가 없습니다. 주소를 다시 확인해 주세요."), START: page()})
    service.devdocs.registry = [{"id": "museum", "scopes": [ROOT],
                                 "markdown_alternate": {"verified": True, "rule": "append_md"}}]
    async with aclosing(service):
        result = await service.query_docs(QUERY, site="museum", urls=[START])
        assert targets(wires) == [START + ".md", START] and result["pages"][0]["final_url"] == START
        assert any("오전 9시" in section["text"] for section in result["sections"])


@pytest.mark.parametrize("status", [403, 429])
async def test_a_denied_alternate_ends_the_read(offline, status):
    service, wires = offline({START + ".md": (status, {}, b""), START: page()})
    service.devdocs.registry = [{"id": "museum", "scopes": [ROOT],
                                 "markdown_alternate": {"verified": True, "rule": "append_md"}}]
    async with aclosing(service):
        result = await service.query_docs(QUERY, site="museum", urls=[START])
        assert targets(wires) == [START + ".md"] and not result["sections"]


@pytest.mark.parametrize("reader", ["query_docs", "research_web"])
async def test_a_page_is_parsed_once_for_everything_that_is_read_from_it(offline, monkeypatch, reader):
    link = '<link rel="canonical" href="/guide/a"><link rel="alternate" type="text/markdown" href="a.md">'
    service, _ = offline({START + ".md": (404, {}, b""), START: page(TEXT + '<a href="/guide/plan.pdf">전시 계획서</a>', link)})
    parses, parse = [], html.document_fromstring
    monkeypatch.setattr(html, "document_fromstring", lambda raw, *args, **kw: parses.append(raw) or parse(raw, *args, **kw))
    async with aclosing(service):
        result = await getattr(service, reader)(QUERY, **{"root_url": ROOT, "urls": [START]})
    assert result["sections"] and any("Markdown alternate rejected" in text for text in result["pages"][0]["warnings"])
    whole = [raw for raw in parses if b"</html>" in (raw if isinstance(raw, bytes) else raw.encode())]
    assert len(whole) == 1
    if reader == "research_web":
        assert result["pages"][0]["document_links"][0]["url"] == ROOT + "plan.pdf"


@pytest.mark.parametrize(("mime", "raw", "representation"), [
    ("application/json", json.dumps({"안내": TEXT}, ensure_ascii=False).encode(), None),
    ("text/plain; charset=euc-kr", TEXT.encode("euc-kr"), "text-original"),
])
async def test_research_reads_every_kind_the_shared_reader_knows(offline, mime, raw, representation):
    service, _ = offline({START: (200, {"content-type": mime}, raw)})
    async with aclosing(service):
        result = await service.research_web(QUERY, urls=[START])
        got, = result["pages"]
        assert got["status"] == "read" and got["title"] and got["representation"]
        assert representation in (None, got["representation"])
        assert "오전 9시" in service.archive.get_stored(START, 3600)["markdown"]


async def test_a_feed_is_refused_with_its_reason(offline):
    feed = b"<rss version='2.0'><channel><title>N</title></channel></rss>"
    service, _ = offline({START: (200, {"content-type": "application/xml"}, feed)})
    async with aclosing(service):
        result = await service.query_docs(QUERY, root_url=ROOT, urls=[START])
        assert result["pages"][0]["status"] == "unsupported_format" and not result["sections"]
