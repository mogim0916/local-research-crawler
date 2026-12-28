"""Offline package-resource/parser checks using only freshly authored bytes."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import asyncio
from datetime import UTC, datetime
import hashlib
from importlib import import_module
from importlib.resources import files
from importlib.util import find_spec
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory, gettempdir
from unittest.mock import patch
from zipfile import ZIP_STORED, ZipFile


def _pdf():
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, TextStringObject
    writer = PdfWriter()
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    for number in (1, 2):
        page = writer.add_blank_page(width=612, height=792)
        literal = BytesIO()
        TextStringObject(f"Synthetic page {number}: 1.25 NOT 12.5").write_to_stream(literal)
        content = DecodedStreamObject()
        content.set_data(b"BT /F1 12 Tf 72 720 Td " + literal.getvalue() + b" Tj ET")
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
        page[NameObject("/Contents")] = content
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def _epub():
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_STORED) as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="book.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        archive.writestr("book.opf", '<package xmlns="http://www.idpf.org/2007/opf" version="3.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Synthetic book</dc:title><dc:language>en</dc:language><dc:identifier>urn:self-test</dc:identifier></metadata><manifest><item id="one" href="one.xhtml" media-type="application/xhtml+xml"/><item id="two" href="two.xhtml" media-type="application/xhtml+xml"/><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/></manifest><spine><itemref idref="two"/><itemref idref="one"/></spine></package>')
        for name in ("one", "two"):
            archive.writestr(name + ".xhtml", f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>{name}</title></head><body><h1>{name}</h1><p>Synthetic {name}: 1.25 NOT 12.5.</p></body></html>')
        archive.writestr("nav.xhtml", '<html xmlns="http://www.w3.org/1999/xhtml"><body><nav><ol><li><a href="two.xhtml">two</a></li><li><a href="one.xhtml">one</a></li></ol></nav></body></html>')
    return output.getvalue()


def _docx():
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_STORED) as archive:
        archive.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        archive.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Synthetic document: 1.25 NOT 12.5.</w:t></w:r></w:p></w:body></w:document>')
    return output.getvalue()


async def _server_configurations(require, folder):
    """Exercise the solo host's own server stack without opening any sockets."""
    import httpx
    import uvicorn
    from ..config import Settings
    from ..monitor_tools import monitors
    from ..service import CrawlerService
    from .host import _backend_app
    from .session import Sessions
    from .ui_app import create_ui_app

    ui = create_ui_app(port=12345, state={}, control_key=b"s" * 32, sessions=Sessions(),
                       proxy=None, get_status=lambda: {}, shutdown=lambda: None)
    config = uvicorn.Config(ui, log_config=None, access_log=False, proxy_headers=False)
    config.load()
    require(config.loaded and not list(folder.iterdir()), "uvicorn_ui_configuration")
    with TemporaryDirectory(prefix="solo-", dir=folder) as tmp:
        settings = Settings(db_path=Path(tmp) / "archive.db", app_sharing="off",
                            bearer_token="synthetic-selftest-token-" * 3)
        service = CrawlerService(settings, allow_local_files=False)
        backend = _backend_app(settings, service, None)
        config = uvicorn.Config(backend, log_config=None, access_log=False, proxy_headers=False)
        config.load()
        require(config.loaded and config.http_protocol_class is not None, "uvicorn_backend_configuration")
        async with backend.router.lifespan_context(backend):
            require(True, "mcp_backend_lifespan")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=backend), trust_env=False,
                                         base_url="http://127.0.0.1:8765",
                                         headers={"Authorization": "Bearer " + settings.bearer_token}) as client:
                jobs = await client.post("/api/crawl-jobs/list", json={})
                require(jobs.status_code == 200 and "jobs" in jobs.json(), "solo_crawl_jobs")
                active = await client.get("/v2/crawl/active")
                require(active.status_code == 200 and active.json()["success"], "solo_v2")
                await asyncio.sleep(0)
                controller = monitors(service)
                scheduler = controller._scheduler
                require(scheduler is not None and not scheduler.done() and controller._runner is not None,
                        "solo_monitor_scheduler")
        require(scheduler.done(), "mcp_backend_shutdown")


def _archive_configuration(require, folder):
    """Exercise shipped archive modules with tiny authored bytes and no service."""
    from ..archive import Archive
    from ..archive_bundle import _normal
    from ..archive_sync_bundle import build_library, restore_library
    from ..fs_paths import path_for_io
    from ..originals import OriginalStore
    from .archive_sync import ArchiveSync
    from .identity import project_fingerprint
    from .library import LibraryStore
    from .profile import export_activation, import_activation_profile, ConnectionSettings

    # The synthetic capture name can exceed MAX_PATH under a version directory.
    # Keep extended-path I/O for TemporaryDirectory's cleanup too.
    with TemporaryDirectory(prefix="archive-", dir=path_for_io(folder)) as temporary:
        root = _normal(temporary)
        db = root / "archive.db"
        archive = Archive(db)
        raw = b"Synthetic original 1.25 NOT 12.5"
        original = OriginalStore(db).save(raw, "pdf", url="https://example.invalid/selftest", fetched_at=1)
        page = {"url": "https://example.invalid/selftest", "title": "Synthetic",
                "markdown": "1.25 NOT 12.5", "engine": "synthetic", "original": original}
        archive.save(page, fetched_at=1)
        archive.close()
        store = LibraryStore(root / "state", db, project_fingerprint(db))
        _, output = store.new_job()
        secret = "A" * 43  # Public synthetic key, never persisted in a user profile.
        publication = build_library(db, output, secret, scratch_root=store.root / "scratch")
        require(publication["changed"] and len(publication["packs"]) == 1, "archive_encrypted_snapshot")
        _, target = store.new_version()
        restore_library(publication["snapshot"]["path"], secret, target,
                        {obj["object_id"]: obj["path"] for obj in publication["packs"]},
                        scratch_root=store.root / "scratch")
        restored = Archive(target / "archive.db").get(page["url"], 10**12)
        require(restored is not None and restored["markdown"] == page["markdown"], "archive_database_restore")
        require(OriginalStore(target / "archive.db").read(original) == raw, "archive_original_restore")
        unchanged = build_library(db, output, secret, previous=publication["manifest"],
                                  scratch_root=store.root / "scratch")
        require(not unchanged["changed"] and not unchanged["packs"], "archive_unchanged_reuses_objects")
        settings = ConnectionSettings("https://synthetic.example.invalid", "s" * 40, "a" * 40,
                                      "tunnel_" + "b" * 32, "t" * 40)
        imported = import_activation_profile(export_activation(settings, "synthetic-test-password",
                                                               archive_secret=secret), "synthetic-test-password")
        require(imported.archive_secret == secret and callable(ArchiveSync.prepare), "archive_v2_activation")


async def _research_configuration(require, folder):
    """Call the shipped MCP reader on an authored cache, then remove its DB."""
    from fastmcp import Client
    from ..archive_bundle import _normal
    from ..config import Settings
    from ..fs_paths import path_for_io
    from ..server import TOOL_NAMES, build_mcp
    from ..service import CrawlerService

    class NoNetwork:
        calls = 0

        async def fetch(self, *_args, **_kwargs):
            self.calls += 1
            raise ValueError("설치 검사의 캐시 읽기는 네트워크를 사용하지 않습니다.")

        async def aclose(self):
            pass

    with TemporaryDirectory(prefix="research-", dir=path_for_io(folder)) as temporary:
        root = _normal(temporary)
        fetcher = NoNetwork()
        service = CrawlerService(Settings(db_path=root / "archive.db", document_root=root / "inbox",
                                          browser=False, keep_originals="off"), fetcher=fetcher)
        url = "https://example.invalid/selftest-research"
        text = "# Synthetic mythology\n\nSynthetic mythology: 1.25 NOT 12.5. This is not a historical source.\n"
        digest = hashlib.sha256(text.encode()).hexdigest()
        service.archive.save({
            "url": url, "final_url": url, "title": "Synthetic mythology", "markdown": text,
            "engine": "synthetic-selftest", "quality": {"body_usable": True}, "warnings": [], "resources": [],
            "devdocs": {"representation": "markdown-original", "retrieved_at": datetime.now(UTC).isoformat(),
                        "content_sha256": digest, "raw_sha256": digest, "anchors": {},
                        "version_label": {"kind": "unknown", "value": None, "alias": False}},
        })
        try:
            async with Client(build_mcp(service)) as client:
                tools = {tool.name: tool for tool in await client.list_tools()}
                require(set(tools) == set(TOOL_NAMES), "research_mcp_catalogue")
                require(tools["research_web"].inputSchema["required"] == ["query"], "research_web_optional_defaults")
                # Omit every optional reading limit: packaged defaults must work.
                result = (await client.call_tool("research_web", {"query": "Synthetic mythology", "urls": [url]})).data
                require(bool(result["sections"]) and not result["failed_urls"], "research_web_body")
                require(all(row["url"] == url and row["content_sha256"] == digest
                            and text[slice(*row["char_range"])] == row["text"]
                            for row in result["sections"]), "research_web_source_offsets")
                require("1.25 NOT 12.5" in " ".join(row["text"] for row in result["sections"]),
                        "research_web_literal_fidelity")
                image = await client.call_tool("read_source_image", {
                    "url": url, "capture_sha256": digest, "asset_id": "0" * 64,
                })
                require(image.structured_content["visual_status"] == "visual_unavailable"
                        and all(item.type == "text" for item in image.content), "source_image_unavailable")
                require(fetcher.calls == result["limits"]["logical_fetch_calls"] == 0
                        and result["limits"]["downloaded_bytes"] == 0, "research_web_no_network")
        finally:
            await service.aclose()


def _run_self_test():
    checks, network = {}, []
    def require(condition, name):
        if not condition:
            raise ValueError("설치 검사 실패: " + name)
        checks[name] = "passed"
    def blocked(*args, **kwargs):
        network.append("attempted")
        raise ValueError("설치 검사는 네트워크를 사용하지 않습니다.")
    def network_guard():
        stack = ExitStack()
        # redis-py otherwise probes IPv6 by binding ::1 during import. The
        # synthetic memory backend does not use TCP; skip that capability probe.
        stack.enter_context(patch("socket.has_ipv6", False))
        for target in ("socket.create_connection", "socket.getaddrinfo", "socket.socket.connect",
                       "socket.socket.connect_ex", "socket.socket.bind", "socket.socket.listen"):
            stack.enter_context(patch(target, blocked))
        return stack

    with network_guard():
        from .. import __version__
        from ..document_formats import FORMATS
        from ..documents import parse_document_bytes
        from ..extraction import extract_html_page
        from ..server import TOOL_NAMES
        from ..watch_schedule import parse_schedule
        from .identity import build_id
        from .packaging import is_frozen
        import certifi
        import feedparser
        import httpx
        import ssl
        root = files("local_crawler")
        for name in ("sources.json", "reviewed_extractions.json", "news_outlets.json", "devdocs_sites.json"):
            require(bool(json.loads(root.joinpath(name).read_text(encoding="utf-8"))), name)
        for name in ("desktop/static/index.html", "desktop/static/app.js", "desktop/static/app.css", "desktop/assets/app.ico"):
            require(bool(root.joinpath(name).read_bytes()), name)
        for name in ("desktop/setup_static/index.html", "desktop/setup_static/app.js", "desktop/setup_static/app.css"):
            require(bool(root.joinpath(name).read_bytes()), name)
        require(len(TOOL_NAMES) == len(set(TOOL_NAMES)) and {
            "research_web", "read_source_image", "read_pdf_page", "batch_scrape", "interact_page", "manage_monitors",
        } <= set(TOOL_NAMES), "tool_catalogue")
        seoul = parse_schedule({"text": "매일 9시", "timezone": "Asia/Seoul"})
        utc = parse_schedule({"cron": "0 0 * * *", "timezone": "UTC"})
        require(seoul.next_after(0) == utc.next_after(0) == 86400, "monitor_timezones")
        context = ssl.create_default_context(cafile=certifi.where())
        require(context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname,
                "verified_tls_context")
        with httpx.Client(trust_env=False) as client:
            require(not client.is_closed, "http_client_configuration")
        require(client.is_closed, "http_client_closed")
        pdf = parse_document_bytes(_pdf(), ".pdf", pages="2")
        require("1.25 NOT 12.5" in pdf["markdown"] and pdf["page_window"] == "2", "pdf")
        parsed = parse_document_bytes(_docx(), ".docx")
        require("1.25 NOT 12.5" in parsed["markdown"], "docx")
        epub = parse_document_bytes(_epub(), ".epub", chapters="1-2")
        require(epub["markdown"].index("Synthetic two") < epub["markdown"].index("Synthetic one"), "epub_spine")
        text = b"<html><head><title>Synthetic</title></head><body><article><h1>Synthetic</h1><p>" + b"Original 1.25 NOT 12.5. " * 100 + b"</p></article></body></html>"
        require("1.25 NOT 12.5" in extract_html_page(text, "https://example.test/synthetic")["markdown"], "html")
        require(bool(feedparser.parse(b"<rss version='2.0'><channel><title>Synthetic</title><item><title>1.25 NOT 12.5</title></item></channel></rss>").entries), "feedparser")
        with open(certifi.where(), "rb") as stream:
            require(b"BEGIN CERTIFICATE" in stream.read(), "certificates")
        require(not is_frozen() or sys.flags.utf8_mode == 1, "utf8")
        runtime_id = build_id()
        require(len(runtime_id) == 64, "build_identity")
        from .profile import ConnectionSettings, export_activation, import_activation
        connection = ConnectionSettings("https://synthetic.example.invalid", "s" * 40, "a" * 40,
                                        "tunnel_" + "b" * 32, "t" * 40)
        require(import_activation(export_activation(connection, "synthetic-test-password"),
                                  "synthetic-test-password") == connection, "activation_crypto")
        _archive_configuration(require, Path.cwd())
        if is_frozen():
            require("xlsx" in FORMATS, "sheets")
            require(all(callable(item.load()) for item in FORMATS.values()), "document_parsers")
            if find_spec("playwright") is not None:         # an optional part, like the next one
                driver = files("playwright") / "driver"
                require((driver / "node.exe").is_file() and (driver / "package/cli.js").is_file(), "browser_driver")
            if find_spec("onnxruntime") is not None:
                from ..ocr import PACKAGES
                require(all(import_module(name) for name in PACKAGES), "text_recognition")
            from .tunnel import bundled_runtime, verify_runtime
            require(verify_runtime(bundled_runtime()).is_file(), "tunnel_runtime_integrity")

    async def lifespan():
        async with asyncio.timeout(10):
            try:
                await _server_configurations(require, Path.cwd())
                await _research_configuration(require, Path.cwd())
            finally:
                from docket._redis_memory import clear_memory_servers
                await clear_memory_servers()
        # Run the packaged child's real input and output pipes. The worker has
        # its own deadline. It receives only a fresh, authored two-page PDF.
        from ..pdf_page import _render
        png, width, height, reduced = await _render(_pdf(), 2, 2)
        require(png.startswith(b"\x89PNG\r\n\x1a\n") and 0 < width < height and not reduced,
                "pdf_page_renderer")

    # Windows' loop creates an internal wakeup socketpair before the test guard.
    # No app listener is served. Native extension socket calls are not observed.
    loop = asyncio.new_event_loop()
    try:
        with network_guard():
            loop.run_until_complete(lifespan())
    finally:
        loop.close()
    require(not network, "network_disabled")
    return {"status": "passed", "version": __version__, "frozen": is_frozen(),
            "utf8_mode": sys.flags.utf8_mode, "build_id": runtime_id,
            "checks": checks, "network_attempts": len(network),
            "guard_scope": "python_socket_api", "child_network_observed": False,
            "event_loop_internal_wakeup_allowed": True,
            "redis_ipv6_probe_disabled": True}


@contextmanager
def _isolated_fastmcp_settings(folder):
    prefixes = ("FASTMCP_", "DOCKET_")
    saved = {name: os.environ[name] for name in tuple(os.environ) if name.upper().startswith(prefixes)}
    try:
        for name in saved:
            del os.environ[name]
        os.environ.update(FASTMCP_ENV_FILE=str(folder / ".env"),
                          FASTMCP_DOCKET_URL="memory://", FASTMCP_HOME=str(folder / "fastmcp"),
                          FASTMCP_CHECK_FOR_UPDATES="off")
        with ExitStack() as stack:
            # Also isolate modules imported before this standalone diagnostic.
            settings_module = sys.modules.get("fastmcp.settings")
            package = sys.modules.get("fastmcp")
            if settings_module is not None:
                stack.enter_context(patch.dict(settings_module.Settings.model_config, {"env_file": None}))
            if package is not None and settings_module is not None:
                safe = settings_module.Settings(
                    _env_file=None, home=folder / "fastmcp", server_auth=None, check_for_updates="off",
                    docket=settings_module.DocketSettings(_env_file=None, url="memory://"),
                    experimental=settings_module.ExperimentalSettings(_env_file=None))
                for name in type(safe).model_fields:
                    stack.enter_context(patch.object(package.settings, name, getattr(safe, name)))
            yield
    finally:
        for name in tuple(os.environ):
            if name.upper().startswith(prefixes):
                del os.environ[name]
        os.environ.update(saved)


def run_self_test():
    """Run only with an isolated cwd, never a user's project or dotenv file."""
    original = Path.cwd()
    with TemporaryDirectory(prefix="lrc-offline-selftest-") as temporary:
        folder = Path(temporary).resolve()
        if folder.parent != Path(gettempdir()).resolve():
            raise ValueError("설치 검사의 임시 폴더를 확인할 수 없습니다.")
        try:
            os.chdir(folder)
            with _isolated_fastmcp_settings(folder):
                result = _run_self_test()
            if list(folder.iterdir()):
                raise ValueError("설치 검사가 검사 폴더에 파일을 남겼습니다.")
            return result
        finally:
            os.chdir(original)
