"""Inbox/UI boundary regressions using temporary files, PDF bytes and no network."""

import asyncio
import os
import time

from fastapi.testclient import TestClient
import pytest

from local_crawler.archive import Archive
from local_crawler.config import Settings
from local_crawler.desktop import local_actions
from local_crawler.desktop.local_actions import LocalActions
from local_crawler.desktop.verified_transport import ProxyError
from local_crawler.desktop.session import Sessions
from local_crawler.desktop.ui_app import create_ui_app
from local_crawler.document_base import DocumentParseError
from local_crawler.errors import CrawlerNetworkError
from pdf_factory import make_text_pdf


@pytest.fixture
def inbox(tmp_path):
    root = tmp_path / "inbox"
    root.mkdir()
    settings = Settings(db_path=tmp_path / "isolated.db", document_root=root,
                        browser=False, keep_originals="off")
    return LocalActions(settings, tmp_path / "logs")


def document(inbox, name="sample.pdf"):
    path = inbox.settings.document_root / name
    path.write_bytes(make_text_pdf(1, lambda _: "Synthetic inbox boundary marker"))
    return path


async def test_inbox_list_has_only_top_level_supported_file_names(inbox):
    root = inbox.settings.document_root
    for name in ("B.PDF", "a.docx", "c.epub"):
        (root / name).write_bytes(b"Synthetic listing only; not parsed")
    for name in ("ignored.txt", "ignored.pdf.tmp", "no-extension"):
        (root / name).write_text("ignored", encoding="utf-8")
    (root / "folder.pdf").mkdir()
    (root / "nested").mkdir()
    (root / "nested" / "secret.pdf").write_bytes(b"not top level")
    result = await inbox("inbox_list", {})
    assert result["files"] == ["a.docx", "B.PDF", "c.epub"]
    assert result["limit"] == 1000
    assert str(root) not in str(result)
    assert not inbox.settings.db_path.exists()


async def test_inbox_absent_directory_is_empty_without_creating_it(inbox):
    inbox.settings.document_root.rmdir()
    assert (await inbox("inbox_list", {}))["files"] == []
    assert not inbox.settings.document_root.exists()


async def test_allowed_pdf_is_really_parsed_archived_and_never_fetches_network(inbox, monkeypatch):
    path = document(inbox)
    created = []

    class ObservedNoNetwork:
        def __init__(self):
            self.fetches, self.closed = [], False
            created.append(self)

        async def fetch(self, *args, **kwargs):
            self.fetches.append((args, kwargs))
            raise AssertionError("Local PDF parsing must not fetch a URL")

        async def aclose(self):
            self.closed = True

    monkeypatch.setattr(local_actions, "_NoNetwork", ObservedNoNetwork)
    result = await inbox("inbox_parse", {"name": path.name})
    assert result["engine"] == "pypdf"
    assert "Synthetic inbox boundary marker" in result["markdown"]
    assert result["url"] == path.as_uri()
    assert len(created) == 1 and created[0].fetches == [] and created[0].closed
    saved = Archive(inbox.settings.db_path).get(path.as_uri(), 3600)
    assert saved and "Synthetic inbox boundary marker" in saved["markdown"]


@pytest.mark.parametrize("name", [
    "../outside.pdf", "..\\outside.pdf", "nested/file.pdf", "nested\\file.pdf",
    "C:outside.pdf", "C:\\outside.pdf", "sample.pdf:stream", "sample.pdf::$DATA",
    "sample\x00.pdf", "/absolute.pdf", "\\absolute.pdf", "\\\\server\\share\\outside.pdf",
    "https://example.test/outside.pdf", "", None, 4, ["sample.pdf"], {"name": "sample.pdf"},
])
async def test_invalid_names_rejected_before_service_or_archive(inbox, name, monkeypatch):
    import local_crawler.service

    def forbidden_service(*args, **kwargs):
        raise AssertionError("Invalid input reached the document service")

    monkeypatch.setattr(local_crawler.service, "CrawlerService", forbidden_service)
    with pytest.raises(ProxyError) as failure:
        await inbox("inbox_parse", {"name": name})
    assert failure.value.status == 422
    assert not inbox.settings.db_path.exists()


async def test_absolute_existing_file_outside_inbox_rejected(inbox, tmp_path):
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(make_text_pdf(1))
    with pytest.raises(ProxyError) as failure:
        await inbox("inbox_parse", {"name": str(outside)})
    assert failure.value.status == 422
    assert outside.read_bytes().startswith(b"%PDF")
    assert not inbox.settings.db_path.exists()


@pytest.mark.parametrize("name", ["missing.pdf", "ignored.txt", "nested", ".", ".."])
async def test_unlisted_or_missing_names_are_not_parse_targets(inbox, name):
    (inbox.settings.document_root / "ignored.txt").write_text("ignored", encoding="utf-8")
    (inbox.settings.document_root / "nested").mkdir()
    with pytest.raises(ProxyError) as failure:
        await inbox("inbox_parse", {"name": name})
    assert failure.value.status == 404
    assert not inbox.settings.db_path.exists()


async def test_file_removed_after_listing_is_rejected(inbox):
    path = document(inbox)
    assert path.name in (await inbox("inbox_list", {}))["files"]
    path.unlink()
    with pytest.raises(ProxyError) as failure:
        await inbox("inbox_parse", {"name": path.name})
    assert failure.value.status == 404
    assert not inbox.settings.db_path.exists()


@pytest.mark.parametrize("target_inside", [False, True])
async def test_file_symlinks_are_omitted_even_when_target_is_inside(inbox, tmp_path, target_inside):
    target = document(inbox, "original.pdf") if target_inside else tmp_path / "outside.pdf"
    if not target_inside:
        target.write_bytes(make_text_pdf(1))
    link = inbox.settings.document_root / "linked.pdf"
    try:
        link.symlink_to(target)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"File symlink unavailable for this account/platform: {type(exc).__name__}; winerror={getattr(exc, 'winerror', None)}")
    assert link.is_symlink()
    assert link.name not in (await inbox("inbox_list", {}))["files"]
    with pytest.raises(ProxyError) as failure:
        await inbox("inbox_parse", {"name": link.name})
    assert failure.value.status == 404
    assert not inbox.settings.db_path.exists()


async def test_directory_junction_or_symlink_is_not_traversed(inbox, tmp_path):
    target = tmp_path / "outside-directory"
    target.mkdir()
    (target / "outside.pdf").write_bytes(make_text_pdf(1))
    link = inbox.settings.document_root / "linked.pdf"
    try:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
    except (AttributeError, NotImplementedError, OSError) as exc:
        pytest.skip(f"Directory junction/symlink unavailable: {type(exc).__name__}")
    try:
        assert link.is_dir()
        assert (await inbox("inbox_list", {}))["files"] == []
        with pytest.raises(ProxyError) as failure:
            await inbox("inbox_parse", {"name": link.name})
        assert failure.value.status == 404
        assert (target / "outside.pdf").exists()
    finally:
        # Remove the link itself; never recurse into its target.
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()


@pytest.mark.parametrize("operation,body", [
    ("inbox_list", {"path": "outside"}), ("inbox_parse", {"name": "sample.pdf", "url": "https://example.test"}),
    ("inbox_parse", {"name": "sample.pdf", "document_root": "outside"}),
    ("open_logs", {"path": "outside"}), ("open_inbox", {"name": "outside"}),
])
async def test_extra_input_is_rejected_without_native_open(inbox, monkeypatch, operation, body):
    opened = []
    monkeypatch.setattr(os, "startfile", lambda path: opened.append(path), raising=False)
    with pytest.raises(ProxyError) as failure:
        await inbox(operation, body)
    assert failure.value.status == 422 and not opened
    assert not inbox.settings.db_path.exists()


@pytest.mark.parametrize("operation", ["open_logs", "open_inbox"])
async def test_open_operations_only_use_configured_fixed_directory(inbox, monkeypatch, operation):
    opened = []
    monkeypatch.setattr(os, "startfile", lambda path: opened.append(path), raising=False)
    result = await inbox(operation, {})
    expected = inbox.logs if operation == "open_logs" else inbox.settings.document_root
    if os.name == "nt":
        assert result["status"] == "opened" and opened == [str(expected)]
    else:
        assert result["status"] == "unsupported" and opened == []


@pytest.fixture
def inbox_ui(inbox):
    class ForbiddenProxy:
        async def call(self, *args, **kwargs):
            raise AssertionError("Inbox operations must never use the network proxy")

    sessions, local_calls = Sessions(), []

    async def observed_local(operation, body):
        local_calls.append((operation, body))
        return await inbox(operation, body)

    app = create_ui_app(port=8766, state={"instance_id": "a" * 32, "build_id": "b" * 64},
                        control_key=b"synthetic-inbox-test-control-key!!", sessions=sessions,
                        proxy=ForbiddenProxy(), get_status=lambda: {}, shutdown=lambda: None,
                        local_action=observed_local)
    token = sessions.consume(sessions.issue())
    with TestClient(app, base_url="http://127.0.0.1:8766", client=("127.0.0.1", 50001)) as client:
        yield client, token, local_calls


def test_authenticated_ui_lists_and_parses_the_actual_temp_pdf(inbox, inbox_ui):
    path = document(inbox)
    client, token, calls = inbox_ui
    headers = {"Origin": "http://127.0.0.1:8766", "X-LRC-Session": token}
    assert client.post("/ui/api/inbox_list", json={}, headers=headers).json()["files"] == [path.name]
    response = client.post("/ui/api/inbox_parse", json={"name": path.name}, headers=headers)
    assert response.status_code == 200
    assert "Synthetic inbox boundary marker" in response.json()["markdown"]
    assert calls == [("inbox_list", {}), ("inbox_parse", {"name": path.name})]


@pytest.mark.parametrize("operation,body", [("inbox_list", {"extra": True}),
                                           ("inbox_parse", {"name": "sample.pdf", "url": "file:///outside"}),
                                           ("open_logs", {"path": "outside"}),
                                           ("open_inbox", {"path": "outside"})])
def test_ui_extra_inputs_rejected_without_native_open(inbox_ui, monkeypatch, operation, body):
    opened = []
    monkeypatch.setattr(os, "startfile", lambda path: opened.append(path), raising=False)
    client, token, calls = inbox_ui
    response = client.post(f"/ui/api/{operation}", json=body,
                           headers={"Origin": "http://127.0.0.1:8766", "X-LRC-Session": token})
    assert response.status_code == 422 and not opened
    assert calls == [(operation, body)]


@pytest.mark.parametrize("body", [[], "sample.pdf", 1, None])
def test_ui_requires_object_input_before_local_action(inbox_ui, body):
    client, token, calls = inbox_ui
    response = client.post("/ui/api/inbox_parse", json=body,
                           headers={"Origin": "http://127.0.0.1:8766", "X-LRC-Session": token})
    assert response.status_code in {400, 415}
    assert not calls


@pytest.mark.parametrize("operation", ["inbox_list", "inbox_parse", "open_logs", "open_inbox"])
@pytest.mark.parametrize("kind,expected", [("missing_origin", 403), ("wrong_origin", 403), ("null_origin", 403),
                                           ("missing_session", 401), ("wrong_session", 401)])
def test_ui_rejects_origin_or_session_before_local_action(inbox_ui, operation, kind, expected):
    client, token, calls = inbox_ui
    headers = {"Origin": "http://127.0.0.1:8766", "X-LRC-Session": token}
    if kind == "missing_origin":
        headers.pop("Origin")
    elif kind == "wrong_origin":
        headers["Origin"] = "http://evil.example"
    elif kind == "null_origin":
        headers["Origin"] = "null"
    elif kind == "missing_session":
        headers.pop("X-LRC-Session")
    else:
        headers["X-LRC-Session"] = "invalid-session"
    result = client.post(f"/ui/api/{operation}", json={"name": "sample.pdf"} if operation == "inbox_parse" else {}, headers=headers)
    assert result.status_code == expected
    assert calls == []


def ocr_with(monkeypatch, *, missing=(), ready=False):
    state = {"ready": ready, "reason": "설치: pip install x", "missing_packages": list(missing), "models": [{"size": 45_000_000}]}
    monkeypatch.setattr(local_actions, "ocr_state", lambda: state)
    return state


async def test_ocr_models_are_downloaded_only_on_the_button_and_once(inbox, monkeypatch):
    state, runs = ocr_with(monkeypatch), []

    def download():
        runs.append(1)
        time.sleep(0.2)
        state["ready"] = True

    monkeypatch.setattr(local_actions.ocr_models, "download", download)
    seen = await inbox("ocr_status", {})
    assert seen["can_install"] and "45 MB" in seen["message"] and not runs
    first = asyncio.create_task(inbox("ocr_install", {}))
    await asyncio.sleep(0.05)
    with pytest.raises(ProxyError) as busy:
        await inbox("ocr_install", {})
    assert busy.value.status == 409
    assert (await first)["ready"] and runs == [1]
    assert (await inbox("ocr_install", {}))["ready"] and runs == [1]


async def test_the_app_says_when_its_build_cannot_recognise_text(inbox, monkeypatch):
    ocr_with(monkeypatch, missing=["onnxruntime"])
    monkeypatch.setattr(local_actions.ocr_models, "download", lambda: pytest.fail("Nothing may be downloaded"))
    assert "pip install x" in (await inbox("ocr_status", {}))["message"]
    monkeypatch.setattr(local_actions, "is_frozen", lambda: True)
    seen = await inbox("ocr_status", {})
    assert not seen["can_install"] and "배포본" in seen["message"] and "pip" not in seen["message"]
    with pytest.raises(ProxyError) as refused:
        await inbox("ocr_install", {})
    assert refused.value.status == 409


@pytest.mark.parametrize(("failure", "told"), [
    (CrawlerNetworkError("x", status_code=403, code="robots_unavailable"), r"사이트가 요청을 받지 않았습니다\(HTTP 403\)"),
    (CrawlerNetworkError("x", code="dns_error"), "인터넷 연결을 확인"),
    (DocumentParseError("x", code="unsupported_format"), "공개된 모델과 달라"),
    (PermissionError(13, "x"), "저장하지 못했습니다"),
])
async def test_a_failed_download_tells_the_reason(inbox, monkeypatch, failure, told):
    def download():
        raise failure

    ocr_with(monkeypatch)
    monkeypatch.setattr(local_actions.ocr_models, "download", download)
    with pytest.raises(ProxyError, match=told) as failed:
        await inbox("ocr_install", {})
    assert failed.value.status == 502


async def test_the_pdf_mode_is_checked_before_reading(inbox):
    path = document(inbox)
    with pytest.raises(ProxyError) as refused:
        await inbox("inbox_parse", {"name": path.name, "pdf_mode": "best"})
    assert refused.value.status == 422
    assert "marker" in (await inbox("inbox_parse", {"name": path.name, "pdf_mode": "fast"}))["markdown"]
