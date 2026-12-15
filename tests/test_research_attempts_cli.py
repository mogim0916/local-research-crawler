"""Exercise research-web CLI parsing and the real recovery budget with synthetic HTTP."""

import json
import sys

import pytest

from local_crawler import server
from test_research_read_recovery import QUERY, URLS, body, fail, stock_service as stock_service, targets


@pytest.fixture
def cli(monkeypatch, stock_service):
    service, wires, searches = stock_service({URLS[0]: fail(), URLS[1]: body()})
    monkeypatch.setattr(server.Settings, "from_env", lambda: service.settings)
    monkeypatch.setattr(server, "CrawlerService", lambda _: service)

    def invoke(*flags):
        monkeypatch.setattr(sys, "argv", [
            "crawler", "research-web", QUERY, "--urls", *URLS[:2], *flags,
        ])
        server.main()

    yield invoke, wires
    assert not searches


@pytest.mark.parametrize("attempts", [None, 1, 2])
def test_research_cli_recovery_is_optional(cli, capsys, attempts):
    invoke, wires = cli
    invoke("--max-pages", "1", *([] if attempts is None else ["--max-read-attempts", str(attempts)]))
    data = json.loads(capsys.readouterr().out)
    assert targets(wires) == URLS[:attempts or 1]
    assert data["limits"]["candidate_reads"] == (attempts or 1)
    assert ("read_recovery" in data) is (attempts is not None)
    if attempts is not None:
        assert data["limits"]["read_attempt_limit"] == attempts
        assert data["limits"]["recovered_page_count"] == attempts - 1


@pytest.mark.parametrize("raw,code", [("2", 1), ("7", 1), (" ", 2), ("3.5", 2)])
def test_research_cli_rejects_invalid_attempts(cli, capsys, raw, code):
    invoke, wires = cli
    with pytest.raises(SystemExit) as exc:
        invoke("--max-read-attempts", raw)
    assert exc.value.code == code
    assert not wires
    assert "max_read_attempts" in capsys.readouterr().err.replace("-", "_")
