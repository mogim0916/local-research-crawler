from hashlib import sha256

import httpx
import pytest

from local_crawler import network, ocr_models
from local_crawler.document_base import DocumentParseError
from local_crawler.ocr_models import Model, install_models, models_folder

BODY = b"network" * 100


@pytest.fixture
def one_model(monkeypatch):
    model = Model("a.onnx", "test", "https://example.org/a.onnx", len(BODY), sha256(BODY).hexdigest())
    monkeypatch.setattr(ocr_models, "MODELS", (model,))
    return model


def test_a_good_download_is_installed_once(tmp_path, one_model):
    asked = []

    def fetch(address, most):
        asked.append((address, most))
        return BODY

    folder = tmp_path / "새 폴더" / "models"
    assert install_models(folder, fetch=fetch) == [folder / "a.onnx"]
    install_models(folder, fetch=fetch)
    assert asked == [(one_model.address, len(BODY))]
    assert [path.name for path in folder.iterdir()] == ["a.onnx"]


@pytest.mark.parametrize("body", [b"", BODY[:-1], BODY + b"x", b"x" * len(BODY)])
def test_a_wrong_download_never_gets_the_name(tmp_path, one_model, body):
    with pytest.raises(DocumentParseError):
        install_models(tmp_path, fetch=lambda address, most: body)
    assert list(tmp_path.iterdir()) == []


def test_a_damaged_file_is_seen_and_replaced(tmp_path, one_model):
    (tmp_path / "a.onnx").write_bytes(b"x" * len(BODY))
    assert "SHA-256" in one_model.problem(tmp_path)
    install_models(tmp_path, fetch=lambda address, most: BODY)
    assert one_model.problem(tmp_path) == ""


def test_a_failed_download_leaves_nothing(tmp_path, one_model):
    def fetch(address, most):
        raise OSError("cut off")
    with pytest.raises(OSError):
        install_models(tmp_path, fetch=fetch)
    assert list(tmp_path.iterdir()) == []


def test_the_real_list_is_complete_and_official():
    for model in ocr_models.MODELS:
        assert model.address.startswith("https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/")
        assert model.address.endswith("/" + model.name) and len(model.sha256) == 64 and "Apache-2.0" in model.licence


def test_the_folder_can_be_chosen(monkeypatch, tmp_path):
    monkeypatch.setenv("CRAWLER_OCR_MODELS", str(tmp_path))
    assert models_folder() == tmp_path
    monkeypatch.delenv("CRAWLER_OCR_MODELS")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert models_folder() == tmp_path / "LocalResearchCrawler" / "ocr-models"


@pytest.mark.parametrize("rules", ["User-agent: *\nDisallow: /private\n", "User-agent: *\nDisallow: /\n"])
def test_the_publishers_rules_count_and_its_file_store_needs_none(tmp_path, one_model, monkeypatch, rules):
    """The store of the published files answers 403 to every address but the signed one, robots.txt included."""
    asked = []

    def answer(request):
        asked.append(request.headers["host"] + request.url.path)
        if request.headers["host"] == "example.org":
            return (httpx.Response(200, text=rules) if request.url.path == "/robots.txt" else
                    httpx.Response(302, headers={"location": "https://store.example.net/objects/1?signature=ok"}))
        return httpx.Response(200, content=BODY) if request.url.query == b"signature=ok" else httpx.Response(403)

    async def public(host, port):
        return ["93.184.216.34"]

    real = network.SafeFetcher
    monkeypatch.setattr(network, "SafeFetcher", lambda **options: real(
        transport=httpx.MockTransport(answer), resolver=public, interval=0, **options))
    monkeypatch.setenv("CRAWLER_OCR_MODELS", str(tmp_path))
    if "/private" in rules:
        assert ocr_models.download() == [tmp_path / "a.onnx"] and (tmp_path / "a.onnx").read_bytes() == BODY
        assert "store.example.net/robots.txt" not in asked
    else:
        assert ocr_models.main() == 1 and asked == ["example.org/robots.txt"] and not list(tmp_path.iterdir())
