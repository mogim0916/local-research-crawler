"""Metadata correctness and concurrency tests, with no outbound requests."""

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from local_crawler import research
from local_crawler.research import ArxivSearch, ArxivSearchError


def atom(entries=""):
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom" '
        'xmlns:arxiv="http://arxiv.org/schemas/atom">'
        f'<title>arXiv Query</title>{entries}</feed>'
    ).encode("utf-8")


def entry(identifier="1706.03762v7", title="Attention Is All You Need"):
    return f"""<entry>
      <id>http://arxiv.org/abs/{identifier}</id>
      <title>{title}</title>
      <summary>  A paper about attention.\n  With useful detail. </summary>
      <author><name>First Author</name></author>
      <author><name>김재희</name></author>
      <published>2017-06-12T17:57:34Z</published>
      <updated>2023-08-02T00:00:00Z</updated>
      <category term="cs.CL"/><category term="cs.LG"/>
      <arxiv:doi>10.1234/example</arxiv:doi>
      <link title="pdf" href="http://arxiv.org/pdf/{identifier}"/>
    </entry>"""


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds
        await asyncio.sleep(0)


class FakeFetcher:
    def __init__(self, body=None):
        self.body = atom(entry()) if body is None else body
        self.urls = []
        self.policies = []

    async def fetch(self, url, *, respect_robots=True):
        self.urls.append(url)
        self.policies.append(respect_robots)
        return SimpleNamespace(content=self.body)


class ArxivSearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.gate = research._RequestGate(clock=self.clock, sleep=self.clock.sleep)
        self.gate_patch = patch.object(research, "_API_GATE", self.gate)
        self.gate_patch.start()
        self.addCleanup(self.gate_patch.stop)

    async def test_metadata_and_canonical_urls_without_pdf_download(self):
        fetcher = FakeFetcher()
        result = await ArxivSearch(fetcher).search("all:transformer", limit=2)
        paper = result["results"][0]
        self.assertEqual(paper, {
            "id": "1706.03762v7",
            "title": "Attention Is All You Need",
            "authors": ["First Author", "김재희"],
            "abstract": "A paper about attention. With useful detail.",
            "published_at": "2017-06-12T17:57:34Z",
            "updated_at": "2023-08-02T00:00:00Z",
            "categories": ["cs.CL", "cs.LG"],
            "abstract_url": "https://arxiv.org/abs/1706.03762v7",
            "pdf_url": "https://arxiv.org/pdf/1706.03762v7",
            "source_engine": "arxiv",
            "doi": "10.1234/example",
        })
        self.assertEqual(result["warnings"], [])
        self.assertEqual(result["attribution"], research.ARXIV_ATTRIBUTION)
        self.assertEqual(len(fetcher.urls), 1)
        self.assertEqual(fetcher.policies, [False])
        self.assertEqual(urlsplit(fetcher.urls[0]).hostname, "export.arxiv.org")
        self.assertEqual(urlsplit(fetcher.urls[0]).path, "/api/query")
        self.assertEqual(parse_qs(urlsplit(fetcher.urls[0]).query), {
            "search_query": ["all:transformer"], "start": ["0"],
            "max_results": ["2"], "sortBy": ["submittedDate"],
            "sortOrder": ["descending"],
        })

    async def test_plain_words_phrases_and_advanced_query(self):
        fetcher = FakeFetcher(atom())
        search = ArxivSearch(fetcher)
        await search.search('quantum "machine learning"', sort_by="relevance")
        self.assertEqual(
            parse_qs(urlsplit(fetcher.urls[-1]).query)["search_query"],
            ['all:"quantum" AND all:"machine learning"'],
        )
        advanced = '(ti:"quantum learning" OR abs:transformer) AND cat:cs.LG'
        await search.search(advanced)
        self.assertEqual(
            parse_qs(urlsplit(fetcher.urls[-1]).query)["search_query"], [advanced]
        )

    async def test_invalid_arguments_do_not_make_requests(self):
        fetcher = FakeFetcher()
        search = ArxivSearch(fetcher)
        for kwargs in (
            {"query": " "}, {"query": "x" * 501}, {"query": '"unclosed'},
            {"query": "x\x00"}, {"query": "x", "limit": 0},
            {"query": "x", "limit": 21}, {"query": "x", "limit": True},
            {"query": "x", "limit": 1.2}, {"query": "x", "sort_by": "date"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                await search.search(**kwargs)
        self.assertEqual(fetcher.urls, [])

    async def test_malformed_and_non_atom_feeds_are_errors(self):
        for body in (b"<feed>", b"<html>Unavailable</html>",
                     b'<!DOCTYPE feed><feed xmlns="http://www.w3.org/2005/Atom"/>'):
            with self.subTest(body=body), self.assertRaises(ArxivSearchError):
                await ArxivSearch(FakeFetcher(body)).search("x")

    async def test_api_error_entry_is_not_a_paper(self):
        error_feed = atom("""<entry>
            <id>http://arxiv.org/api/errors#incorrect_id</id><title>Error</title>
            <summary>incorrect id format</summary></entry>""")
        with self.assertRaisesRegex(ArxivSearchError, "incorrect id format"):
            await ArxivSearch(FakeFetcher(error_feed)).search("all:x")

    async def test_invalid_identifiers_skipped_old_ids_and_title_error_supported(self):
        bad = entry().replace("http://arxiv.org/abs/", "https://arxiv.org.evil/abs/")
        malformed = entry().replace("http://arxiv.org/abs/1706.03762v7", "http://[")
        body = atom(bad + malformed + entry("hep-ex/0307015v1", title="Error"))
        result = await ArxivSearch(FakeFetcher(body)).search("all:x")
        self.assertEqual(len(result["warnings"]), 2)
        self.assertEqual([p["id"] for p in result["results"]], ["hep-ex/0307015v1"])
        self.assertEqual(result["results"][0]["pdf_url"],
                         "https://arxiv.org/pdf/hep-ex/0307015v1")

    async def test_empty_results_and_duplicate_limit(self):
        empty = await ArxivSearch(FakeFetcher(atom())).search("unusual")
        self.assertEqual(empty["results"], [])
        self.assertEqual(empty["warnings"], [])
        body = atom(entry() + entry() + entry("2401.00001v1"))
        limited = await ArxivSearch(FakeFetcher(body)).search("x", limit=1)
        self.assertEqual(len(limited["results"]), 1)

    async def test_missing_or_spoofed_pdf_link_is_not_invented(self):
        body = atom(entry().replace("http://arxiv.org/pdf/", "http://arxiv.org.evil/pdf/"))
        result = await ArxivSearch(FakeFetcher(body)).search("x")
        self.assertIsNone(result["results"][0]["pdf_url"])
        self.assertTrue(result["warnings"])

    async def test_pagination_and_exact_version_resolution(self):
        fetcher = FakeFetcher()
        search = ArxivSearch(fetcher)
        result = await search.search("x", limit=1, start=20)
        self.assertEqual(parse_qs(urlsplit(fetcher.urls[-1]).query)["start"], ["20"])
        self.assertEqual(result["pagination"]["next_start"], 21)
        resolved = await search.resolve("arxiv:1706.03762v7")
        self.assertEqual(parse_qs(urlsplit(fetcher.urls[-1]).query)["id_list"], ["1706.03762v7"])
        self.assertEqual(resolved["results"][0]["id"], "1706.03762v7")
        wrong_version = await search.resolve("arxiv:1706.03762v1")
        self.assertEqual(wrong_version["results"], [])
        self.assertTrue(wrong_version["warnings"])
        with self.assertRaises(ValueError):
            await search.search("x", limit=20, start=29990)

    async def test_global_gate_serializes_instances_and_spaces_requests(self):
        clock = self.clock
        starts, finishes = [], []
        active = 0
        peak = 0

        class SlowFetcher:
            async def fetch(self, url, *, respect_robots=True):
                nonlocal active, peak
                active += 1
                peak = max(peak, active)
                starts.append(clock())
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                finishes.append(clock())
                active -= 1
                return SimpleNamespace(content=atom())

        await asyncio.gather(*(
            ArxivSearch(SlowFetcher()).search(f"word{i}") for i in range(3)
        ))
        self.assertEqual(peak, 1)
        for finish, start in zip(finishes, starts[1:]):
            self.assertGreaterEqual(start - finish, 3.0 - 1e-9)

    async def test_failure_still_spaces_next_request(self):
        class FailedFetcher:
            async def fetch(self, url, *, respect_robots=True):
                raise TimeoutError("upstream timeout")

        with self.assertRaises(TimeoutError):
            await ArxivSearch(FailedFetcher()).search("first")
        finished = self.clock()
        await ArxivSearch(FakeFetcher(atom())).search("next")
        self.assertGreaterEqual(self.clock() - finished, 3)

    async def test_cancelled_request_releases_gate(self):
        started = asyncio.Event()

        class WaitingFetcher:
            async def fetch(self, url, *, respect_robots=True):
                started.set()
                await asyncio.Event().wait()

        pending = asyncio.create_task(ArxivSearch(WaitingFetcher()).search("x"))
        await started.wait()
        pending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending
        result = await ArxivSearch(FakeFetcher(atom())).search("next")
        self.assertEqual(result["results"], [])


if __name__ == "__main__":
    unittest.main()
