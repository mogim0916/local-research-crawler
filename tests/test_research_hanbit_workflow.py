"""Synthetic Korean admissions question through in-process MCP and the offline archive."""

from contextlib import closing
from hashlib import sha256
import json
import sqlite3
import sys
from types import SimpleNamespace

from fastmcp import Client
import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.extraction import extract_html_page
from local_crawler.network import SafeFetcher
from local_crawler.server import build_mcp
from local_crawler.service import CrawlerService
from pdf_factory import make_text_pdf


QUERY = "가상 한빛대 2027학년도 수시에서 제출하지 않아도 되는 서류는?"
SNIPPET = "검색 요약 전용 문구"
EXCEPTION = "※ 단, 온라인 제공에 동의하지 않은 지원자는 학교생활기록부를 제출해야 합니다."
BLOCKED = "https://blocked.example.test/admission"
PRIOR = "https://prior.example.test/guide"
NOTICE = "https://notice.example.test/date"
GUIDE = "https://school.example.test/guide"
PDF = "https://pdf.example.test/guide.pdf"


def handbook(year, document, note):
    return f"""<!doctype html><html lang="ko"><head><meta charset="utf-8">
    <title>가상 한빛대 {year}학년도 수시 모집요강</title></head>
    <body><article>
    <h1>가상 한빛대 {year}학년도 수시 모집요강</h1>
    <p>먼저 지원 자격과 전형 일정을 확인하세요. 원서 접수 기간은 입학처에서 별도로 공지합니다.</p>
    <h2>가상 한빛대 {year}학년도 수시 지원자의 제출 서류 및 면제 기준</h2>
    <table><thead><tr><th>지원 대상</th><th>제출 면제 서류</th></tr></thead>
    <tbody><tr><td>국내 고교 졸업예정자</td><td>{document}※</td></tr></tbody></table>
    <p>{note}</p>
    </article></body></html>""".encode()


async def tool_text(client, name, **arguments):
    result = await client.call_tool(name, arguments)
    (block,) = result.content
    assert block.type == "text"
    payload = json.loads(block.text)
    assert payload == result.structured_content
    return payload


@pytest.fixture
async def hanbit(tmp_path, monkeypatch):
    routes = {
        BLOCKED: (403, "text/html", b"denied"),
        PRIOR: (
            200,
            "text/html",
            handbook(2026, "졸업예정증명서", "※ 전년도 졸업예정자에 한합니다."),
        ),
        NOTICE: (
            200,
            "text/html",
            b'<html><head><meta property="og:title" content="2026-09-12"></head><body></body></html>',
        ),
        GUIDE: (200, "text/html", handbook(2027, "학교생활기록부", EXCEPTION)),
        PDF: (
            200,
            "application/pdf",
            make_text_pdf(1, lambda _: "Hanbit 2027 - visual check required."),
        ),
    }
    searches, requests = [], []

    def search(query, **kwargs):
        searches.append(query)
        # Identical leads keep the provider order. Only the fetched documents disclose the year.
        return [
            dict(title="가상 한빛대 수시 제출 서류 안내", href=url, body=SNIPPET) for url in routes
        ]

    monkeypatch.setitem(
        sys.modules, "ddgs", SimpleNamespace(DDGS=lambda **_: SimpleNamespace(text=search))
    )

    async def resolver(_host, _port):
        return ["93.184.216.34"]

    def respond(request):
        url = str(request.url.copy_with(host=request.headers["host"]))
        requests.append(url)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        status, mime, raw = routes[url]
        return httpx.Response(status, headers={"content-type": mime}, content=raw)

    service = CrawlerService(
        Settings(
            db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox", decisions_api="off"
        ),
        fetcher=SafeFetcher(interval=0, transport=httpx.MockTransport(respond), resolver=resolver),
        allow_local_files=False,
    )
    monkeypatch.setattr(
        service.discovery, "_health_identity", lambda provider: f"hanbit:{provider}"
    )
    async with Client(build_mcp(service)) as client:
        yield client, service, routes, searches, requests


async def research(hanbit, expected_reads, **options):
    client, _, routes, searches, requests = hanbit
    result = await tool_text(client, "research_web", query=QUERY, **options)
    (attempt,) = result["discovery"]["attempts"]
    assert attempt["request_dispatched"] is True
    assert searches == result["routing"]["provider_queries"] == [attempt["effective_query"]]
    assert result["query"] == QUERY and "2027학년도" in searches[0]
    targets = list(routes)[:expected_reads]
    assert requests == [
        url for target in targets for url in (str(httpx.URL(target).join("/robots.txt")), target)
    ]
    assert result["limits"]["candidate_reads"] == expected_reads
    assert result["limits"]["pages_read"] == expected_reads - 1
    assert any(
        row["url"] == BLOCKED and row["status"] == "http_403" for row in result["failed_urls"]
    )
    unread = [row["url"] for row in result["candidates"] if not row.get("read_attempted")]
    assert set(unread) == set(routes) - set(targets)
    handoff = result["intent_diagnostics"]["caller_handoff"]
    assert handoff["unread_candidates_count"] == len(unread)
    pages = {page["url"]: page for page in result["pages"]}
    assert set(pages) == set(targets) - {BLOCKED}
    assert pages[NOTICE]["evidence_kind"] == "metadata_observation"
    assert not pages[NOTICE]["full_text"] and pages[NOTICE]["title"] == "2026-09-12"
    for url, page in pages.items():
        assert page["raw_sha256"] == sha256(routes[url][2]).hexdigest()
    assert all(section["url"] == GUIDE for section in result["sections"])
    assert all(
        SNIPPET not in item["text"] for item in result["sections"] + result["unverified_excerpts"]
    )
    return result, pages


async def test_default_read_budget_leaves_answer_unopened(hanbit):
    result, _ = await research(hanbit, 3)
    assert not result["sections"] and EXCEPTION not in json.dumps(result, ensure_ascii=False)
    assert "page_selection_limit" in result["limits"]["limits_reached"]


@pytest.mark.parametrize("save", [True, False])
@pytest.mark.parametrize("separate_note", [False, True])
async def test_recovered_answer_matches_source_and_archive(hanbit, save, separate_note):
    client, service, routes, _, requests = hanbit
    if separate_note:
        status, mime, raw = routes[GUIDE]
        routes[GUIDE] = (
            status,
            mime,
            raw.replace("<p>※".encode(), "<h3>유의 사항</h3><p>※".encode()),
        )
    result, pages = await research(hanbit, 4, max_read_attempts=6, save_to_archive=save)
    assert result["limits"]["read_attempt_limit"] == 6
    assert result["limits"]["recovered_page_count"] == 1
    assert result["limits"]["failed_candidate_reads"] == 1
    receipts = {row["url"]: row for row in result["read_recovery"]["receipts"]}
    assert receipts[GUIDE]["status"] == "captured"
    assert not receipts[PDF]["read_attempted"] and receipts[PDF]["status"] == "page_selection_limit"
    page = pages[GUIDE]
    assert page["archive_saved"] is page["raw_original_stored"] is save
    sections = result["sections"]
    (answer,) = [s for s in sections if "학교생활기록부※" in s["text"]]
    assert "| 지원 대상 | 제출 면제 서류 |" in answer["text"]
    assert "| 국내 고교 졸업예정자 | 학교생활기록부※ |" in answer["text"]
    assert EXCEPTION in answer["text"] and "2027학년도" in answer["text"]
    if separate_note:
        assert answer["text"].index("학교생활기록부※") < answer["text"].index("### 유의 사항")
        assert answer["text"].index("### 유의 사항") < answer["text"].index(EXCEPTION)
    # Re-extract independently of MCP and SQLite, including when nothing should be persisted.
    markdown = extract_html_page(routes[GUIDE][2], GUIDE)["markdown"]
    assert sha256(markdown.encode()).hexdigest() == page["content_sha256"]
    for section in sections:
        start, end = section["char_range"]
        assert 0 <= start < end <= len(markdown)
        assert markdown[start:end] == section["text"]
        assert section["archive_saved"] is save
        for key in ("content_sha256", "raw_sha256", "retrieved_at", "final_url"):
            assert section[key] == page[key]
    start, end = answer["char_range"]
    assert start > 0

    if not save:
        with closing(sqlite3.connect(service.archive.path)) as db:
            assert db.execute("SELECT count(*) FROM archive_pages").fetchone() == (0,)
            assert db.execute("SELECT count(*) FROM archive_fts").fetchone() == (0,)
        assert not service.originals.root.exists()
        for row in [*pages.values(), *sections, *result["unverified_excerpts"]]:
            assert not row["archive_saved"] and "read_archive_hint" not in row
        assert (
            "read_archive"
            not in result["intent_diagnostics"]["caller_handoff"]["suggested_next_tools"]
        )
        return

    before = requests.copy()
    full = await tool_text(client, "read_archive", url=GUIDE)
    assert service.originals.read(full["original"]) == routes[GUIDE][2]
    assert full["original"]["sha256"] == page["raw_sha256"]
    assert full["markdown"] == markdown and full["fetched_at"] == page["retrieved_at"]
    excerpt = await tool_text(
        client, "read_archive", url=GUIDE, offset=start, max_chars=end - start
    )
    assert excerpt["offset"] == start and excerpt["markdown"] == answer["text"]
    assert requests == before


async def test_fetched_pdf_still_requires_visual_verification(hanbit):
    result, pages = await research(hanbit, 5, max_pages=4, max_read_attempts=6)
    assert result["limits"]["pdf_extractions_withheld"] == 1
    assert pages[PDF]["section_omission_reason"] == "pdf_visual_fidelity_unverified"
    assert pages[PDF]["evidence_kind"] == "pdf_extracted_unverified"
    assert not any(row["url"] == PDF for row in result["sections"] + result["unverified_excerpts"])
    (candidate,) = [row for row in result["candidates"] if row["url"] == PDF]
    assert candidate["fetched"] and not candidate["snippet"]
