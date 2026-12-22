"""The archive, not a caller-supplied path or body, supplies visual bytes."""

import base64
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import os
import struct
import zlib

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client

from local_crawler.config import Settings
from local_crawler.extraction import extract_html_page
from local_crawler.network import FetchResult
from local_crawler.server import TOOL_NAMES, build_mcp, create_http_app
from local_crawler.service import CrawlerService
from local_crawler.visual_source import MAX_IMAGE_BYTES, PNG_SIGNATURE, image_inventory

URL = "https://visual.example/public"
TOKEN = "private-synthetic-token-only-for-local-tests"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
OBTAINED = datetime(2026, 12, 11, tzinfo=UTC)


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(*, width=1, height=1, extra=b"", stream=None):
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return (PNG_SIGNATURE + chunk(b"IHDR", header) + extra
            + chunk(b"IDAT", stream if stream is not None else zlib.compress(b"\0\0")) + chunk(b"IEND", b""))


def source(data=None, *, container="<figure>{img}<figcaption>Declared caption</figcaption></figure>",
           mime="image/png", more_head="", image_attrs="", unrelated=False):
    data = png() if data is None else data
    encoded = base64.b64encode(data).decode("ascii")
    img = f'<img alt="Declared alt" {image_attrs} src="data:{mime};base64,{encoded}">'
    presented = container.format(img=img)
    if unrelated:
        presented = '<nav>' + presented + '</nav>'
    return (f'<html><head><title>Image research</title>{more_head}</head><body><main><div itemprop="articleBody"><h1>Image research</h1>'
            '<p>Image research checks a source image in an authored public article with enough text.</p>'
            f'<h2>Chart</h2>{presented}</div></main></body></html>').encode("ascii")


class OfflineFetcher:
    def __init__(self, raw=None):
        self.raw = raw

    async def fetch(self, url, **kwargs):
        assert self.raw is not None and url == URL
        return FetchResult(URL, self.raw, "text/html", 200, {})

    async def aclose(self):
        pass


def make_service(tmp_path, raw=None, **settings):
    return CrawlerService(Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox",
                                   bearer_token=TOKEN, **settings), fetcher=OfflineFetcher(raw))


def archive(service, data=None, *, url=URL, final=None, obtained=OBTAINED, sidecar_url=None, mime="text/html"):
    raw = source() if data is None else data
    final = final or url
    stamp = obtained.isoformat()
    page = extract_html_page(raw, final)
    ref = service.originals.save(raw, ".bin", url=sidecar_url or url, final_url=final,
                                 fetched_at=obtained.timestamp(), mime=mime)
    page.update(url=url, final_url=final, fetched_at=stamp, representation="html-extracted", original=ref,
                devdocs={"retrieved_at": stamp, "response_url": final, "raw_sha256": ref["sha256"],
                         "representation": "html-extracted", "content_sha256": sha256(page["markdown"].encode()).hexdigest(),
                         "anchors": {}, "version_label": {"kind": "unknown", "value": None}})
    return service.archive.save_capture(page, fetched_at=obtained.timestamp())


def hint(page, service):
    return image_inventory(page, service.originals, archive_saved=True)["embedded_images"][0][
        "read_source_image_hint"]["arguments"]


async def test_current_registered_png_is_exact_and_read_only(tmp_path):
    service = make_service(tmp_path)
    final = "https://visual.example/final"
    page = archive(service, final=final)
    args = hint(page, service)
    async with Client(build_mcp(service)) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert len(tools) == len(TOOL_NAMES)
        schema = tools["read_source_image"].inputSchema
        assert set(schema["properties"]) == set(schema["required"]) == set(args)
        reply = await client.call_tool("read_source_image", args)
        text, image = reply.content
        assert json.loads(text.text) == reply.structured_content
        assert image.type == "image" and image.mimeType == "image/png"
        assert base64.b64decode(image.data, validate=True) == png()
        meta = reply.structured_content
        assert meta["parent"] == {"requested_url": URL, "final_url": final, "captured_at": OBTAINED.isoformat(),
                                  "raw_sha256": args["capture_sha256"]}
        assert meta["image_sha256"] == sha256(png()).hexdigest()
        assert (meta["width"], meta["height"]) == (1, 1)
        assert meta["heading_path"] == ["Image research", "Chart"]
        assert (meta["declared_alt"], meta["declared_caption"]) == ("Declared alt", "Declared caption")
        assert meta["visual_status"] == "delivered_for_review" and meta["source_text_verified"] is False
        assert meta["locator"] == {"img_ordinal": 1, "line": 1, "attribute": "src"}
        bad = await client.call_tool("read_source_image", args | {"asset_id": "../outside"}, raise_on_error=False)
        assert [item.type for item in bad.content] == ["text"]
        assert bad.structured_content["reason"] == "invalid_asset_id"
        assert service.archive.get_stored(URL, 10**12) == page | {"cached": True}
        assert service.search_archive("Image research")[0]["url"] == URL
        saved = service.read_archive(URL, field="embedded_images")
        assert base64.b64encode(png()).decode("ascii") not in saved["value_json"]
        assert json.loads(saved["value_json"]) == page["embedded_images"]


async def test_authenticated_rest_checks_metadata_without_pixels(tmp_path):
    service = make_service(tmp_path)
    args = hint(archive(service), service)
    with TestClient(create_http_app(service.settings, service)) as client:
        path = "/api/archive/source-image"
        assert client.post(path, json=args).status_code == 401
        assert client.post(path, json=args, headers=AUTH | {"Origin": "https://elsewhere.example"}).status_code == 403
        assert client.post(path, json=args | {"pixels": True}, headers=AUTH).status_code == 422
        response = client.post(path, json=args, headers=AUTH)
        assert response.status_code == 200
        value = response.json()
        assert value["visual_status"] == "metadata_only" and value["pixel_delivery"] == "mcp_only"
        assert value["pixels_delivered"] is False
        assert value["image_sha256"] == sha256(png()).hexdigest()
        assert "data" not in value and "base64" not in response.text
        local = client.post(path, json=args | {"url": "file:///private/inbox/page.html"}, headers=AUTH)
        assert local.json()["reason"] == "invalid_archive_url"


async def test_same_content_other_capture_old_id_changed_raw_and_missing_file(tmp_path):
    service = make_service(tmp_path)
    page = archive(service)
    args = hint(page, service)
    second = archive(service, url="https://visual.example/other")
    second_args = hint(second, service)
    assert second_args["capture_sha256"] == args["capture_sha256"]
    assert second_args["asset_id"] != args["asset_id"]
    received = await service.read_source_image(**(second_args | {"asset_id": args["asset_id"]}))
    assert received.metadata["reason"] == "asset_not_registered"
    newer = archive(service, obtained=OBTAINED + timedelta(seconds=1))
    assert hint(newer, service)["asset_id"] != args["asset_id"]
    assert (await service.read_source_image(**args)).metadata["reason"] == "asset_not_registered"
    args = hint(newer, service)
    raw_path = service.originals._path(args["capture_sha256"], "bin")
    original = raw_path.read_bytes()
    raw_path.write_bytes(b"x" + original[1:])
    assert (await service.read_source_image(**args)).metadata["reason"] == "capture_integrity_failed"
    assert image_inventory(newer, service.originals, archive_saved=True)["visual_status"] == "visual_unavailable"
    raw_path.unlink()
    assert (await service.read_source_image(**args)).metadata["visual_status"] == "visual_unavailable"
    assert "read_source_image_hint" not in str(image_inventory(newer, service.originals, archive_saved=True))
    replacement = archive(service, data=source(image_attrs='width="1"'), obtained=OBTAINED + timedelta(seconds=2))
    assert hint(replacement, service)["capture_sha256"] != args["capture_sha256"]
    assert (await service.read_source_image(**args)).metadata["reason"] == "capture_sha256_mismatch"
    await service.aclose()


async def test_linked_original_and_tampered_manifest_are_unavailable(tmp_path):
    from local_crawler.visual_source import _asset_id

    service = make_service(tmp_path)
    page = archive(service)
    args = hint(page, service)
    path = service.originals._path(args["capture_sha256"], "bin")
    link = tmp_path / "elsewhere.html"
    os.link(path, link)
    result = await service.read_source_image(**args, pixels=True)
    assert result.metadata["reason"] == "raw_unavailable"
    assert [item.type for item in result.mcp_content().content] == ["text"]
    link.unlink()
    row = page["embedded_images"][0]
    row["sha256"] = "a" * 64
    service.archive.save_capture(page, fetched_at=OBTAINED.timestamp())
    args["asset_id"] = _asset_id({"requested_url": URL, "final_url": URL,
                                  "captured_at": OBTAINED.isoformat(), "raw_sha256": args["capture_sha256"]}, row)
    result = await service.read_source_image(**args, pixels=True)
    assert result.metadata["reason"] == "asset_manifest_mismatch"
    assert [item.type for item in result.mcp_content().content] == ["text"]
    await service.aclose()


@pytest.mark.parametrize(("data", "reason"), [
    (source(png(width=4097)), "image_pixel_limit"),
    (source(png(width=2001, height=2000)), "image_pixel_limit"),
    (source(png()[:-1] + b"X"), "invalid_png"),
    (source(png(stream=zlib.compress(b"\0\0\0"))), "invalid_png"),
    (source(png(stream=zlib.compress(b"\x06\0"))), "invalid_png"),
    (source(png(extra=chunk(b"acTL", struct.pack(">II", 1, 1)))), "unsupported_apng"),
    (source(png(extra=chunk(b"zTXt", b"\0" * 10))), "unsupported_png_chunk"),
    (source(png() + b"X" * MAX_IMAGE_BYTES), "image_byte_limit"),
    (source(png(width=256, height=764, stream=zlib.compress(b"\0" * (257 * 764), level=0))), "image_wire_limit"),
    (source(b"GIF89a" + b"x" * 16, mime="image/gif"), "unsupported_image_mime"),
    (source(b"\xff\xd8\xff" + b"x" * 16, mime="image/jpeg"), "unsupported_image_mime"),
    (source(container='<div class="spoiler">{img}</div>'), "unverified_source_scope"),
    (source(image_attrs='srcset="foo.png"'), "unverified_source_scope"),
    (source(container='<picture><source srcset="foo.png">{img}</picture>'), "unverified_source_scope"),
], ids=lambda value: "captured-html" if isinstance(value, bytes) else value)
async def test_invalid_registered_manifest_assets_never_return_image(tmp_path, data, reason):
    from local_crawler.visual_source import _asset_id

    service = make_service(tmp_path)
    page = archive(service, data=data)
    inventory = image_inventory(page, service.originals, archive_saved=True)
    assert inventory["visual_status"] == "visual_unavailable"
    row = page["embedded_images"][0]
    assert inventory["embedded_images"][0]["reason"] == reason
    args = {"url": URL, "capture_sha256": page["original"]["sha256"], "asset_id": _asset_id(
        {"requested_url": URL, "final_url": URL, "captured_at": OBTAINED.isoformat(),
         "raw_sha256": page["original"]["sha256"]}, row)}
    received = await service.read_source_image(**args, pixels=True)
    assert received.metadata["reason"] == reason
    assert [item.type for item in received.mcp_content().content] == ["text"]
    await service.aclose()


@pytest.mark.parametrize("options", [
    {"container": '<div hidden>{img}</div>'},
    {"container": '<div style="filter: blur(3px)">{img}</div>'},
    {"container": '<div aria-hidden="true">{img}</div>'},
    {"container": '<div class="closed-card">{img}</div>',
     "more_head": '<style>.closed-card { display: none }</style>'},
    {"more_head": '<style>IMG { visibility: hidden }</style>'},
    {"container": '<details><summary>Open</summary><div inert>{img}</div></details>'},
    {"container": '<div data-auth-required><details><summary>Open</summary>{img}</details></div>'},
    {"container": '<details><summary>Open</summary><div data-state="closed">{img}</div></details>'},
    {"container": '<details><summary>Open</summary><div style="filter:blur(2px)">{img}</div></details>'},
    {"container": '<details><summary>Open</summary><div class="hide-image">{img}</div></details>',
     "more_head": '<style>.hide-image {display: none}</style>'},
    {"unrelated": True},
    {"mime": "image/svg+xml"},
    {"mime": "text/html"},
])
async def test_hidden_and_unsupported_source_has_no_registered_image(tmp_path, options):
    service = make_service(tmp_path)
    page = archive(service, data=source(**options))
    assert not page.get("embedded_images")
    image = await service.read_source_image(URL, page["original"]["sha256"], "f" * 64, pixels=True)
    assert [item.type for item in image.mcp_content().content] == ["text"]
    await service.aclose()


@pytest.mark.parametrize("details", ['<details class="spoiler">', '<details open>'])
async def test_native_public_disclosure_png_manifest_matches_mcp_revalidation(tmp_path, details):
    service = make_service(tmp_path)
    raw = source(container=details + '<summary>Chart disclosure</summary><figure>{img}'
                 '<figcaption>Collapsed chart<span hidden>Private caption</span></figcaption></figure></details>')
    page = archive(service, data=raw)
    state = None if "open" in details else "collapsed_by_default"
    row, = page["embedded_images"]
    assert row["source"].get("disclosure_state") == state
    assert row["caption"] == "Collapsed chart"
    summary, = image_inventory(page, service.originals, archive_saved=True)["embedded_images"]
    assert summary.get("disclosure_state") == state
    async with Client(build_mcp(service)) as client:
        result = await client.call_tool("read_source_image", hint(page, service))
        assert result.structured_content.get("disclosure_state") == state
        assert result.structured_content["image_sha256"] == sha256(png()).hexdigest()
        info, image = result.content
        assert info.type == "text" and image.type == "image"
        assert base64.b64decode(image.data, validate=True) == png()
    await service.aclose()


@pytest.mark.parametrize("declarations", [
    "display:none",
    "opacity:0;animation-name:reveal;animation-fill-mode:forwards",
    "opacity:0;animation:1s reveal forwards, 1s unknown both",
    "opacity:0;animation:var(--playback)",
])
async def test_hidden_png_legacy_manifest_is_withheld_and_visible_locator_stays_exact(tmp_path, declarations):
    from local_crawler.visual_source import _asset_id

    service = make_service(tmp_path)
    container = ('<div class="stage-red">{img}</div>'
                 '<details class="chart-rise"><summary>Open chart</summary>{img}</details>')
    public = archive(service, data=source(container=container))
    raw = source(container=container, more_head=f"<style>.stage-red img {{{declarations}}}"
                 "@keyframes reveal {0% {opacity:0} 100% {opacity:1}}"
                 ".chart-rise img {opacity:1}</style>")
    page = archive(service, data=raw)
    row, = page["embedded_images"]
    assert row["source"]["img_ordinal"] == 2
    assert row["source"]["disclosure_state"] == "collapsed_by_default"
    assert (await service.read_source_image(**hint(page, service), pixels=True))._png == png()

    hidden = public["embedded_images"][0]
    hidden["source"]["raw_sha256"] = page["original"]["sha256"]
    page["embedded_images"].insert(0, hidden)
    page["embedded_image_count"] = 2
    page["quality"]["html_visibility_revision"] = "static-html-v1"
    service.archive.save_capture(page, fetched_at=OBTAINED.timestamp())
    parent = {"requested_url": URL, "final_url": URL, "captured_at": OBTAINED.isoformat(),
              "raw_sha256": page["original"]["sha256"]}
    old_asset = _asset_id(parent, hidden)
    denied = await service.read_source_image(URL, parent["raw_sha256"], old_asset, pixels=True)
    assert denied.metadata["reason"] == "asset_manifest_mismatch"
    assert [item.type for item in denied.mcp_content().content] == ["text"]
    legacy_manifest = image_inventory(page, service.originals, archive_saved=True)["embedded_images"]
    assert legacy_manifest[0]["reason"] == "asset_manifest_mismatch"
    assert legacy_manifest[1]["read_source_image_hint"]["arguments"]["asset_id"] == _asset_id(parent, row)
    assert service.originals.read(page["original"]) == raw
    assert service.archive.get_stored(URL, 10**12)["embedded_images"] == page["embedded_images"]
    await service.aclose()


def test_closed_disclosure_heading_does_not_label_later_visible_image():
    raw = source(container='<details><summary>{img}</summary><h3>Collapsed heading</h3>{img}</details>'
                 '<p>{img}</p>')
    rows = extract_html_page(raw, URL)["embedded_images"]
    assert [row["source"].get("disclosure_state") for row in rows] == [None, "collapsed_by_default", None]
    assert [row["heading_path"] for row in rows] == [
        ["Image research", "Chart"], ["Image research", "Chart", "Collapsed heading"], ["Image research", "Chart"],
    ]


async def test_provenance_cannot_be_inferred_from_digest_alone(tmp_path):
    service = make_service(tmp_path)
    page = archive(service, sidecar_url="file:///local/inbox/private.html")
    result = image_inventory(page, service.originals, archive_saved=True)
    assert result["visual_reason"] == "unverified_capture"
    result = await service.read_source_image(URL, page["original"]["sha256"], "f" * 64)
    assert result.metadata["reason"] == "unverified_capture"
    for url in ("file:///private", "https://localhost/a", "http://127.0.0.1/doc", "https://a.local/image",
                "data:image/png;base64,AAAA", "https://user:password@visual.example/a"):
        result = await service.read_source_image(url, page["original"]["sha256"], "f" * 64, pixels=True)
        assert result.metadata["reason"] == "invalid_archive_url"
    await service.aclose()


@pytest.mark.parametrize(("save", "keep", "available"), [(True, "documents", True), (True, "off", False),
                                                       (False, "documents", False)])
async def test_research_projects_only_callable_hints(tmp_path, save, keep, available):
    service = make_service(tmp_path, source(), keep_originals=keep)
    output = await service.research_web("Image research", urls=[URL], save_to_archive=save)
    page = output["pages"][0]
    assert page["visual_unread"] is True and page["embedded_image_count"] == 1
    assert len(json.dumps(output, ensure_ascii=False).encode("utf-8")) <= 48 * 1024
    assert base64.b64encode(png()).decode("ascii") not in str(output)
    if available:
        args = page["embedded_images"][0]["read_source_image_hint"]["arguments"]
        result = await service.read_source_image(**args, pixels=True)
        assert result.metadata["visual_status"] == "delivered_for_review"
    else:
        assert "read_source_image_hint" not in str(page)
        assert page["visual_status"] == "visual_unavailable"
        assert page["visual_reason"] == ("raw_unavailable" if save else "capture_not_saved")
    await service.aclose()


async def test_derived_cached_manifest_cannot_offer_hint_for_a_stale_archive(tmp_path, monkeypatch):
    service = make_service(tmp_path)
    fresh = archive(service, obtained=datetime.now(UTC))
    stale = {key: value for key, value in fresh.items() if not key.startswith("embedded_image")}
    service.archive.save_capture(stale, fetched_at=datetime.fromisoformat(fresh["fetched_at"]).timestamp())
    monkeypatch.setattr(service.archive, "get", lambda url, seconds: fresh | {"cached": True})
    output = await service.research_web("Image research", urls=[URL])
    assert output["pages"][0]["visual_reason"] == "current_archive_manifest_unavailable"
    assert "read_source_image_hint" not in str(output)
    await service.aclose()


async def test_research_after_scrape_recaptures_an_image_without_original(tmp_path):
    # scrape_url keeps no HTML original, so its archived copy cannot verify image bytes.
    service = make_service(tmp_path, source())
    calls = []
    fetch = service.fetcher.fetch

    async def counted(url, **kwargs):
        calls.append(url)
        return await fetch(url, **kwargs)

    service.fetcher.fetch = counted
    scraped = await service.scrape_url(URL)
    assert scraped["embedded_images"] and not service.archive.get_stored(URL, 10**12).get("original")
    output = await service.research_web("Image research", urls=[URL])
    args = output["pages"][0]["embedded_images"][0]["read_source_image_hint"]["arguments"]
    result = await service.read_source_image(**args, pixels=True)
    assert result.metadata["visual_status"] == "delivered_for_review"
    assert calls == [URL, URL]
    # A complete capture is reused from the archive without another request.
    again = await service.research_web("Image research", urls=[URL])
    assert again["pages"][0]["embedded_images"][0]["read_source_image_hint"]["arguments"] == args
    assert calls == [URL, URL]
    await service.aclose()
