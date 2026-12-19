"""Opt-in, single-address verification of embedded static PNGs."""
import json
from hashlib import sha256
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client

from local_crawler import server
from local_crawler.network import FetchResult, PartialResponseError
from test_visual_source import AUTH, URL, make_service, png, source


def arguments(page):
    return page["embedded_images"][0]["read_source_image_hint"]["arguments"]


@pytest.mark.parametrize("warm", [False, True])
async def test_scrape_once_and_reopen_without_network(tmp_path, warm):
    service = make_service(tmp_path, source())
    fetch = service.fetcher.fetch = AsyncMock(wraps=service.fetcher.fetch)
    if warm:
        for _ in range(2):
            default = await service.scrape_url(URL)
            assert "original" not in default and "read_source_image_hint" not in json.dumps(default)
        assert fetch.await_count == 1
    result = await service.scrape_url(URL, include_source_images=True)
    args = arguments(result)
    assert args["capture_sha256"] == sha256(source()).hexdigest() == result["original"]["sha256"]
    assert "base64" not in json.dumps(result) and str(tmp_path.name) not in json.dumps(result)
    assert arguments(await service.scrape_url(URL, include_source_images=True)) == args
    assert "read_source_image_hint" not in json.dumps(await service.scrape_url(URL))
    assert (await service.read_source_image(**args, pixels=True))._png == png()
    assert [call.args[0] for call in fetch.await_args_list] == [URL] * (1 + warm)
    await service.aclose()


@pytest.mark.parametrize("status,headers", [(206, {}), (200, {"Content-Range": "bytes 0-99/200"})])
async def test_partial_page_cannot_publish_an_embedded_image(tmp_path, status, headers):
    service = make_service(tmp_path, keep_originals="documents")
    fetch = service.fetcher.fetch = AsyncMock(return_value=FetchResult(URL, source(), "text/html", status, headers))
    try:
        with pytest.raises(PartialResponseError) as info:
            await service.scrape_url(URL, include_source_images=True)
        assert info.value.code == "partial_response"
        assert not service.originals.root.exists()
        assert service.archive.get_stored(URL, 3600) is None
        assert not service.search_archive("Declared")
        fetch.assert_awaited_once()
    finally:
        await service.aclose()


@pytest.mark.parametrize("keep,raw", [
    ("off", source()),
    ("documents", source(png()[:-5])),
    ("documents", source(image_attrs='srcset="https://external.example/img"')),
    ("documents", source().replace(b"data:image/png", b"https://external.example/img")),
])
async def test_no_unsupported_capture(tmp_path, keep, raw):
    service = make_service(tmp_path, keep_originals=keep)
    fetch = service.fetcher.fetch = AsyncMock(return_value=FetchResult(URL, raw, "text/html", 200, {}))
    result = await service.scrape_url(URL, include_source_images=True)
    assert "read_source_image_hint" not in json.dumps(result)
    assert not service.originals.root.exists()
    fetch.assert_awaited_once()
    await service.aclose()


def test_scrape_rest_metadata_only(tmp_path):
    service = make_service(tmp_path, source())
    with TestClient(server.create_http_app(service.settings, service)) as client:
        body = {"url": URL, "include_source_images": True}
        assert client.post("/api/scrape", json=body).status_code == 401
        response = client.post("/api/scrape", json=body, headers=AUTH)
        assert response.status_code == 200 and "base64" not in response.text
        checked = client.post("/api/archive/source-image", json=arguments(response.json()), headers=AUTH)
        assert checked.json()["pixels_delivered"] is False


async def test_mcp_scrape_hint(tmp_path):
    service = make_service(tmp_path, source())
    async with Client(server.build_mcp(service)) as client:
        result = await client.call_tool("scrape_url", {"url": URL, "include_source_images": True})
        assert all(item.type == "text" for item in result.content)
        checked = await client.call_tool("read_source_image", arguments(result.structured_content))
        assert checked.content[-1].type == "image"
    await service.aclose()


def test_cli_scrape(tmp_path, monkeypatch, capsys):
    service = make_service(tmp_path, source())
    monkeypatch.setattr(server.Settings, "from_env", lambda: service.settings)
    monkeypatch.setattr(server, "CrawlerService", lambda settings: service)
    monkeypatch.setattr("sys.argv", ["local-crawler", "scrape", URL, "--include-source-images"])
    server.main()
    assert arguments(json.loads(capsys.readouterr().out))["url"] == URL


async def test_rendered_dom_never_becomes_a_static_capture(tmp_path, monkeypatch):
    from local_crawler.browser import RenderedPage

    service = make_service(tmp_path)
    rendered = RenderedPage(source(), URL, True, 0.2, 1, len(source()), {}, ())
    monkeypatch.setattr(service.browser, "require_enabled", lambda: None)
    monkeypatch.setattr(service.browser, "render", AsyncMock(return_value=rendered))
    for mode in ("dynamic", "auto"):
        page = await service.scrape_url(URL, mode=mode, include_source_images=True)
        assert page["rendering"] == "browser" and "read_source_image_hint" not in json.dumps(page)
    assert not service.originals.root.exists()
    await service.aclose()


async def test_corrupt_original_is_not_reused_or_refetched(tmp_path):
    service = make_service(tmp_path, source())
    args = arguments(await service.scrape_url(URL, include_source_images=True))
    service.originals._path(args["capture_sha256"], "bin").write_bytes(b"broken")
    service.fetcher.raw = None
    result = await service.scrape_url(URL, include_source_images=True)
    assert result["visual_status"] == "visual_unavailable"
    assert "read_source_image_hint" not in json.dumps(result)
    await service.aclose()


async def test_refresh_replaces_capture_and_invalidates_previous_hint(tmp_path):
    service = make_service(tmp_path, source())
    args = arguments(await service.scrape_url(URL, include_source_images=True))
    service.fetcher.raw = source().replace(b"Declared alt", b"New alt")
    result = await service.scrape_url(URL, include_source_images=True, ttl_hours=0)
    assert arguments(result)["capture_sha256"] != args["capture_sha256"]
    assert (await service.read_source_image(**args)).metadata["visual_status"] == "visual_unavailable"
    await service.aclose()


async def test_replaced_archive_during_projection(tmp_path, monkeypatch):
    service = make_service(tmp_path, source())
    save = service._save_capture

    def replace(page, *, fetched_at):
        saved = save(page, fetched_at=fetched_at)
        save(dict(page, embedded_images=[]), fetched_at=fetched_at)
        return saved

    monkeypatch.setattr(service, "_save_capture", replace)
    page = await service.scrape_url(URL, include_source_images=True)
    assert "read_source_image_hint" not in json.dumps(page)
    await service.aclose()


async def test_access_denied_html_does_not_create_a_capture(tmp_path):
    service = make_service(tmp_path, source().replace(b"Image research", b"Access Denied"))
    with pytest.raises(ValueError, match="access-denied"):
        await service.scrape_url(URL, include_source_images=True)
    assert not service.originals.root.exists()
    assert service.archive.get_stored(URL, 10**12) is None
    await service.aclose()


async def test_storage_error_does_not_disclose_path(tmp_path, monkeypatch):
    service = make_service(tmp_path, source())
    monkeypatch.setattr(service.originals, "save", Mock(side_effect=OSError(str(tmp_path))))
    with pytest.raises(ValueError, match="preserve") as error:
        await service.scrape_url(URL, include_source_images=True)
    assert str(tmp_path) not in str(error.value)
    await service.aclose()
