"""Exercise the desktop boundary without starting a host or contacting a service."""

import json
from unittest.mock import Mock

import httpx
import pytest

from local_crawler import server
from local_crawler.config import Settings
from local_crawler.desktop.host import DesktopHost
from local_crawler.desktop.logs import Redactor
from local_crawler.desktop.proxy import OperationProxy, ProxyError


@pytest.mark.parametrize(("keys", "names"), [
    ({}, []),
    ({"naver_client_id": "synthetic-id"}, []),
    ({"naver_client_id": "synthetic-id", "naver_client_secret": "synthetic-secret",
      "kakao_rest_api_key": "synthetic-kakao", "brave_search_api_key": "synthetic-brave"},
     ["naver", "kakao", "brave"]),
])
def test_desktop_discloses_only_configured_provider_names(tmp_path, keys, names):
    settings = Settings(db_path=tmp_path / "archive.db", **keys)
    host = DesktopHost(settings, tmp_path, b"x" * 32, Mock(), Mock(), open_mode="none")
    status = host.status()
    assert status["keyed_search_providers"] == names and status["llm_enabled"] is False
    assert all(value not in json.dumps(status) for value in keys.values())


def test_desktop_discloses_model_availability_without_configuration(tmp_path):
    settings = Settings(db_path=tmp_path / "archive.db", llm="on", llm_base_url="http://127.0.0.1:1/v1")
    host = DesktopHost(settings, tmp_path, b"x" * 32, Mock(), Mock(), open_mode="none")
    status = host.status()
    assert status["llm_enabled"] and settings.llm_base_url not in json.dumps(status)


async def test_deep_proxy_uses_form_and_bounded_presets(monkeypatch):
    calls = []

    def handle(request):
        calls.append(json.loads(request.content))
        assert request.method == "POST" and request.url.path == "/api/deep-research"
        assert request.extensions["timeout"]["read"] == 15
        return httpx.Response(200, json={"status": "running"})

    tools = tuple(name for name in server.TOOL_NAMES if name != "deep_research")
    monkeypatch.setattr(server, "TOOL_NAMES", tools)
    proxy = OperationProxy(8765, "synthetic", Redactor([]), transport=httpx.MockTransport(handle))
    try:
        query = {"query": "공개 자료"}
        with pytest.raises(ProxyError, match="지원하지 않는"):
            await proxy.call("deep_research", query)
        monkeypatch.setattr(server, "TOOL_NAMES", (*tools, "deep_research"))
        for extra in ({"max_searches": 7}, {"use_model": 1}, {"max_usd": 2}, {"other": "synthetic"}, {"schema": {}},
                      {"run_id": "x"}, {"cancel": True}, {"effort": "custom"}, {"wait_seconds": 55}):
            with pytest.raises(ProxyError, match="입력"):
                await proxy.call("deep_research", query | extra)
        assert not calls
        for effort, limits in [("low", (3, 5, 90, 0.05)), ("medium", (6, 10, 180, 0.10)), ("high", (10, 20, 360, 0.30))]:
            await proxy.call("deep_research", query | {"effort": effort, "use_model": True})
            assert calls[-1] == dict(query="공개 자료", max_searches=limits[0], max_pages=limits[1],
                                     timeout_seconds=limits[2], max_usd=limits[3], use_model=True, wait_seconds=0)
        await proxy.call("deep_research", {"run_id": "x", "cancel": True})
        assert calls[-1] == {"run_id": "x", "cancel": True, "wait_seconds": 0}
    finally:
        await proxy.aclose()
