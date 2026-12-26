"""The same saved Markdown must back every view of a pinned archive read."""

import hashlib
import json
import os
import subprocess
import sys

import httpx
import pytest
from fastmcp import Client
from pydantic import ValidationError

from local_crawler.config import Settings
from local_crawler.desktop.logs import Redactor
from local_crawler.desktop.proxy import OperationProxy
from local_crawler.desktop.verified_transport import ProxyError
from local_crawler.response_projection import ARCHIVE_RESPONSE_MAX_BYTES
from local_crawler.server import ReadInput, build_mcp, create_http_app
from local_crawler.service import CrawlerService


URL = "https://example.test/가상대"
KEY = "https://example.test/%EA%B0%80%EC%83%81%EB%8C%80"
TOKEN = "offline-archive-content-identity-synthetic-test-only"
MARKDOWN = "🌷\n\n원서 제출\n서류를 제출하지 않아도 됩니다.\n\n별도 확인"
EXPECTED = hashlib.sha256(MARKDOWN.encode("utf-8")).hexdigest()
OTHER = "c" * 64
SECRET = "REPLACEMENT-ONLY-SENTINEL"


class Offline:
    async def fetch(self, *_args, **_kwargs):
        raise AssertionError("archive reads must stay offline")

    async def aclose(self):
        pass


def record(body=MARKDOWN, **changes):
    # Deliberately carry unrelated, stale hashes in the stored metadata.
    return {"url": KEY, "title": "가상대", "markdown": body, "engine": "synthetic",
            "content_sha256": OTHER, "raw_sha256": "a" * 64, "extraction_revision_sha256": "b" * 64,
            "devdocs": {"content_sha256": OTHER}, "details": {"value": "구분"}, **changes}


@pytest.fixture
async def crawler(tmp_path):
    settings = Settings(db_path=tmp_path / "isolated.db", document_root=tmp_path / "inbox",
                        bearer_token=TOKEN)
    service = CrawlerService(settings, fetcher=Offline())
    try:
        service.archive.save(record())
        yield service
    finally:
        await service.aclose()


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def join_view(crawler, digest, view, *, historical=False):
    key = "value_json" if "field" in view else "markdown"
    offset, parts = 0, []
    while True:
        row = crawler.read_archive(URL, **view, offset=offset, max_chars=40000,
                                   expected_content_sha256=digest)
        assert len(compact(row).encode("utf-8")) <= ARCHIVE_RESPONSE_MAX_BYTES
        assert row["offset"] == offset and row["content_sha256"] == digest
        if historical:
            assert row["historical_markdown_sha256"] == digest and row["quote_eligible"] is False
            assert row["quote_omission_reason"] == "legacy_html_visibility_unverified"
            assert "공개 범위가 미확인" in str(row["warnings"])
        if "pages" in view:
            assert row["quote_eligible"] is False
        parts.append(row[key])
        if row["next_offset"] is None:
            assert row["content_chars"] == sum(map(len, parts)) and not row["truncated"]
            return "".join(parts), len(parts)
        assert row["truncated"] and row["next_offset"] == offset + len(parts[-1]) > offset
        offset = row["next_offset"]


@pytest.mark.parametrize("historical", [False, True])
def test_pinned_large_body_nested_json_and_complete_record_keep_the_full_hash(crawler, historical):
    body = '가🌷\x01"\n' * 7000
    nested = {"표": [body[:25000]]}
    crawler.archive.save(record(body, engine="trafilatura" if historical else "text", details=nested))
    before = crawler.archive.get_stored(KEY, 10**12)
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    data, pieces = join_view(crawler, digest, {}, historical=historical)
    assert data == body and pieces > 1
    data, pieces = join_view(crawler, digest, {"field": "/details/표/0"}, historical=historical)
    assert json.loads(data) == nested["표"][0] and pieces > 1
    data, pieces = join_view(crawler, digest, {"field": ""}, historical=historical)
    assert json.loads(data) == before and pieces > 1
    assert crawler.archive.get_stored(KEY, 10**12) == before
    eof = crawler.read_archive(URL, offset=len(body), expected_content_sha256=digest)
    assert eof["markdown"] == "" and eof["next_offset"] is None
    assert eof["content_sha256"] == digest and not eof["truncated"]


@pytest.mark.parametrize("kind,engine", [("page", "pypdf"), ("chapter", "epub")])
def test_pinned_partial_windows_keep_local_offsets_and_missing_units(crawler, kind, engine):
    chapter = "본문🌷" * 13000
    trailer = "그 밖의 주의 사항"
    body = "HEAD\n\n" + chapter + "\n\n" + trailer
    start = body.index(chapter)
    indexes = {"1": [0, 4], "2": [start, start + len(chapter)], "4": [body.index(trailer), len(body)]}
    crawler.archive.save(record(body, engine=engine, **{kind + "_count": 4, kind + "_index": indexes}))
    view = {kind + "s": "2-4"}
    digest = hashlib.sha256(body.encode()).hexdigest()
    data, pieces = join_view(crawler, digest, view)
    assert data == chapter + "\n\n" + trailer and pieces > 1
    row = crawler.read_archive(URL, **view, offset=2, max_chars=100)
    assert row[kind + "_window"] == "2-4" and row["missing_" + kind + "s"] == [3]
    assert row["content_sha256"] == digest and row["markdown"] == chapter[2:102]
    with pytest.raises(ValueError, match="content_sha256"):
        crawler.read_archive(URL, **view, expected_content_sha256=hashlib.sha256(data.encode()).hexdigest())


@pytest.mark.parametrize("engine", ["trafilatura", "text"])
def test_replaced_body_rejected_before_history_fields_or_unit_lookup(crawler, monkeypatch, engine):
    start, end = MARKDOWN.index("서류"), MARKDOWN.index("\n\n별도")
    hint = {"url": URL, "offset": start, "max_chars": max(100, end - start),
            "expected_content_sha256": EXPECTED}
    row = crawler.read_archive(**hint)
    assert row["markdown"][:end-start] == MARKDOWN[start:end]
    assert row["content_sha256"] == EXPECTED
    # Change a different part of the document. The cited characters are identical.
    crawler.archive.save(record(MARKDOWN + SECRET, engine=engine, content_sha256=EXPECTED,
                                devdocs={"content_sha256": EXPECTED}, title=SECRET))
    assert crawler.read_archive(URL)["markdown"].endswith(SECRET)
    monkeypatch.setattr(crawler.archive, "stale_html_contract", lambda _page: pytest.fail("unchecked history"))
    for view in ({}, {"field": ""}, {"field": "/details/value"}, {"field": "/missing"},
                 {"pages": "1"}, {"chapters": "2"}):
        with pytest.raises(ValueError, match="content_sha256") as caught:
            crawler.read_archive(**hint, **view)
        assert SECRET not in str(caught.value)


@pytest.mark.parametrize("bad", ["", "0" * 63, "0" * 65, "A" * 64, "g" * 64, EXPECTED + "\n", 123, False])
def test_bad_digest_rejected_by_python_and_rest_model(crawler, bad):
    with pytest.raises(ValueError, match="expected_content_sha256"):
        crawler.read_archive(URL, expected_content_sha256=bad)
    with pytest.raises(ValidationError):
        ReadInput(url=URL, expected_content_sha256=bad)


async def test_mcp_rest_and_desktop_proxy_authenticate_pinned_reads_before_and_after_replacement(crawler):
    app = create_http_app(crawler.settings, crawler)
    transport = httpx.ASGITransport(app=app)
    proxy = OperationProxy(8765, TOKEN, Redactor([TOKEN]), transport=transport)
    path, auth = "/api/archive/read", {"Authorization": "Bearer " + TOKEN}
    hint = {"url": URL, "expected_content_sha256": EXPECTED, "field": "/details/value"}
    try:
        async with Client(build_mcp(crawler)) as mcp, httpx.AsyncClient(
            transport=transport, base_url="http://localhost", trust_env=False
        ) as rest:
            schema = next(tool.inputSchema for tool in await mcp.list_tools() if tool.name == "read_archive")
            assert "expected_content_sha256" not in schema["required"]
            assert "^[0-9a-f]{64}$" in compact(schema["properties"]["expected_content_sha256"])
            assert (await rest.post(path, json=hint)).status_code == 401
            assert (await rest.post(path, json=hint, headers=auth | {"Origin": "null"})).status_code == 403
            response = await rest.post(path, json=hint, headers=auth)
            data, status = await proxy.call("read_archive", hint)
            via_mcp = (await mcp.call_tool("read_archive", hint)).data
            assert status == response.status_code == 200 and via_mcp == data == response.json()
            assert data["content_sha256"] == EXPECTED and json.loads(data["value_json"]) == "구분"
            bad = hint | {"expected_content_sha256": EXPECTED.upper()}
            assert (await rest.post(path, json=bad, headers=auth)).status_code == 422
            with pytest.raises(ProxyError) as caught:
                await proxy.call("read_archive", bad)
            assert caught.value.status == 422
            assert (await mcp.call_tool("read_archive", bad, raise_on_error=False)).is_error
            crawler.archive.save(record(SECRET, title=SECRET, engine="trafilatura", details={"value": SECRET}))
            failed = await mcp.call_tool("read_archive", hint, raise_on_error=False)
            assert failed.is_error and not failed.structured_content
            assert SECRET not in str(failed.content) and "content_sha256" in str(failed.content)
            response = await rest.post(path, json=hint, headers=auth)
            data, status = await proxy.call("read_archive", hint)
            assert status == response.status_code == 400 and data == response.json()
            assert set(data) == {"error"} and "content_sha256" in data["error"] and SECRET not in response.text
    finally:
        await proxy.aclose()


@pytest.mark.parametrize("reply", [{}, {"content_sha256": OTHER}])
async def test_proxy_does_not_display_unconfirmed_success_from_an_older_backend(reply):
    def handler(request):
        args = json.loads(request.content)
        if "expected_content_sha256" not in args:
            return httpx.Response(200, json={"markdown": MARKDOWN})
        assert args["expected_content_sha256"] == EXPECTED
        return httpx.Response(200, json=reply | {"markdown": SECRET})

    proxy = OperationProxy(8765, TOKEN, Redactor([TOKEN]), transport=httpx.MockTransport(handler))
    try:
        assert (await proxy.call("read_archive", {"url": URL}))[0]["markdown"] == MARKDOWN
        with pytest.raises(ProxyError) as caught:
            await proxy.call("read_archive", {"url": URL, "expected_content_sha256": EXPECTED})
        assert SECRET not in str(caught.value)
    finally:
        await proxy.aclose()


def test_cli_pin_is_optional_and_never_prints_the_replacement(crawler, tmp_path):
    env = os.environ | {"CRAWLER_DB_PATH": str(crawler.settings.db_path), "PYTHONIOENCODING": "utf-8"}
    args = [sys.executable, "-m", "local_crawler.server", "--project-dir", str(tmp_path),
            "read", URL, "--field", "/details/value", "--expected-content-sha256", EXPECTED]
    result = subprocess.run(args, env=env, capture_output=True, encoding="utf-8", timeout=30, check=True)
    data = json.loads(result.stdout)
    assert data["content_sha256"] == EXPECTED and json.loads(data["value_json"]) == "구분"
    crawler.archive.save(record(SECRET, details={"value": SECRET}))
    result = subprocess.run(args, env=env, capture_output=True, encoding="utf-8", timeout=30, check=False)
    assert result.returncode == 1 and not result.stdout
    assert "content_sha256" in result.stderr and SECRET not in result.stderr
