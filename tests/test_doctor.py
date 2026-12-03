import json
import ssl

import pytest

from local_crawler import network, server

PROXY_VARS = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")


def run_doctor(monkeypatch, capsys, *flags, project_dir):
    monkeypatch.chdir(project_dir)  # main() changes directory; restore it after the test
    monkeypatch.setattr("sys.argv", ["local-crawler", "--project-dir", str(project_dir), "doctor", *flags])
    server.main()
    return json.loads(capsys.readouterr().out)


@pytest.fixture(autouse=True)
def tcp_calls(monkeypatch):
    """Never open a real socket: record attempts and fail them unless a test replaces this."""
    calls = []

    async def blocked(address, port):
        calls.append((address, port))
        raise OSError("no TCP in tests")

    async def tls_blocked(host, address, port):
        raise OSError("no TLS in tests")

    monkeypatch.setattr(network, "_tcp_connect", blocked)
    monkeypatch.setattr(network, "_tls_prober", lambda: tls_blocked)
    return calls


@pytest.fixture
def no_real_dns(monkeypatch):
    calls = []

    async def fail(host, port):
        calls.append(host)
        raise OSError("no DNS in tests")

    monkeypatch.setattr(network, "_resolve", fail)
    for name in PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
    return calls


def test_plain_doctor_is_network_free_and_has_no_network_key(monkeypatch, capsys, tmp_path, no_real_dns):
    report = run_doctor(monkeypatch, capsys, project_dir=tmp_path)
    assert "network" not in report and "tools" in report
    assert no_real_dns == []


def test_plain_doctor_reports_scholarly_keys_and_browser_without_network_or_secrets(
        monkeypatch, capsys, tmp_path, no_real_dns):
    for name in ("SEMANTIC_SCHOLAR_API_KEY", "KCI_API_KEY", "CRAWLER_BROWSER", "CRAWLER_BROWSER_EXECUTABLE"):
        monkeypatch.delenv(name, raising=False)
    off = run_doctor(monkeypatch, capsys, project_dir=tmp_path)
    assert off["semantic_scholar_key_configured"] is False and off["kci_key_configured"] is False
    assert off["browser"]["enabled"] is False and off["browser"]["executable_configured"] is False
    monkeypatch.setenv("SEMANTIC_SCHOLAR_API_KEY", "s2-doctor-secret")
    monkeypatch.setenv("KCI_API_KEY", "kci-doctor-secret")
    monkeypatch.setenv("CRAWLER_BROWSER", "on")
    monkeypatch.setenv("CRAWLER_BROWSER_EXECUTABLE", str(tmp_path / "missing-chromium"))
    on = run_doctor(monkeypatch, capsys, project_dir=tmp_path)
    assert on["semantic_scholar_key_configured"] is True and on["kci_key_configured"] is True
    assert on["browser"]["enabled"] is True and on["browser"]["executable_found"] is False
    assert "doctor-secret" not in json.dumps(on)
    assert no_real_dns == []


def test_doctor_network_hosts_cover_the_new_scholarly_apis():
    assert {"api.semanticscholar.org", "api.ies.ed.gov", "open.kci.go.kr"} <= set(server.DOCTOR_DNS_HOSTS)


def test_plain_doctor_reports_download_limit_from_env(monkeypatch, capsys, tmp_path, no_real_dns):
    monkeypatch.delenv("CRAWLER_MAX_DOWNLOAD_MB", raising=False)
    assert run_doctor(monkeypatch, capsys, project_dir=tmp_path)["max_download_mb"] == 10
    monkeypatch.setenv("CRAWLER_MAX_DOWNLOAD_MB", "25")
    assert run_doctor(monkeypatch, capsys, project_dir=tmp_path)["max_download_mb"] == 25


def test_doctor_network_reports_dns_only_and_hides_addresses(monkeypatch, capsys, tmp_path, no_real_dns):
    async def resolve(host, port):
        no_real_dns.append(host)
        if host == "api.crossref.org":
            return ["93.184.216.34"]
        if host == "api.openalex.org":
            return ["10.0.0.1"]
        raise OSError("no DNS in tests")

    monkeypatch.setattr(network, "_resolve", resolve)
    report = run_doctor(monkeypatch, capsys, "--network", project_dir=tmp_path)["network"]
    assert sorted(no_real_dns) == sorted(server.DOCTOR_DNS_HOSTS)
    by_host = {item["host"]: item for item in report["dns"]}
    assert by_host["api.crossref.org"] == {
        "host": "api.crossref.org", "status": "ok", "address_count": 1, "tcp": "failed", "tls": "skipped",
    }
    assert by_host["api.openalex.org"]["status"] == "non_public" and by_host["api.openalex.org"]["tcp"] == "skipped"
    assert by_host["export.arxiv.org"]["status"] == "unresolved" and by_host["export.arxiv.org"]["tcp"] == "skipped"
    assert report["proxy_environment_configured"] is False
    assert "unsupported" not in report["note"]
    assert "93.184.216.34" not in json.dumps(report) and "10.0.0.1" not in json.dumps(report)


def test_doctor_network_explains_unsupported_proxy_without_its_value(monkeypatch, capsys, tmp_path, no_real_dns):
    monkeypatch.setenv("HTTPS_PROXY", "http://user:secret@proxy.invalid:3128")
    report = run_doctor(monkeypatch, capsys, "--network", project_dir=tmp_path)["network"]
    assert report["proxy_environment_configured"] is True
    assert all(item["status"] == "unresolved" for item in report["dns"])
    assert "proxy-only networks are unsupported" in report["note"]
    assert "secret" not in json.dumps(report) and "proxy.invalid" not in json.dumps(report)


def test_doctor_network_all_ok_note_says_no_http(monkeypatch, capsys, tmp_path, no_real_dns, tcp_calls):
    async def resolve(host, port):
        return ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]

    async def connect(address, port):
        tcp_calls.append((address, port))

    async def tls(host, address, port):
        pass

    monkeypatch.setattr(network, "_resolve", resolve)
    monkeypatch.setattr(network, "_tcp_connect", connect)
    monkeypatch.setattr(network, "_tls_prober", lambda: tls)
    report = run_doctor(monkeypatch, capsys, "--network", project_dir=tmp_path)["network"]
    assert all(item["status"] == "ok" and item["tcp"] == "ok" and item["tls"] == "ok" for item in report["dns"])
    assert "TLS handshake verified for every checked host" in report["note"]
    assert "No HTTP request" in report["note"]
    assert len(tcp_calls) == len(server.DOCTOR_DNS_HOSTS)
    assert {call[0] for call in tcp_calls} == {"93.184.216.34"} and {call[1] for call in tcp_calls} == {443}


def test_doctor_network_blocked_tcp_with_proxy_explains_unsupported(monkeypatch, capsys, tmp_path, no_real_dns):
    async def resolve(host, port):
        return ["93.184.216.34"]

    monkeypatch.setattr(network, "_resolve", resolve)
    monkeypatch.setenv("HTTPS_PROXY", "http://user:secret@proxy.invalid:3128")
    report = run_doctor(monkeypatch, capsys, "--network", project_dir=tmp_path)["network"]
    assert all(item["status"] == "ok" and item["tcp"] == "failed" for item in report["dns"])
    assert "direct TCP connections appear blocked" in report["note"]
    assert "proxy-only networks are unsupported" in report["note"]
    assert "TLS handshake verified" not in report["note"]
    assert "secret" not in json.dumps(report) and "proxy.invalid" not in json.dumps(report)


@pytest.mark.parametrize("proxy", [False, True])
def test_doctor_network_untrusted_certificate_explains_interception(monkeypatch, capsys, tmp_path, no_real_dns, proxy):
    async def resolve(host, port):
        return ["93.184.216.34"]

    async def connect(address, port):
        pass

    async def tls(host, address, port):
        raise ssl.SSLCertVerificationError(1, "self-signed certificate in certificate chain")

    monkeypatch.setattr(network, "_resolve", resolve)
    monkeypatch.setattr(network, "_tcp_connect", connect)
    monkeypatch.setattr(network, "_tls_prober", lambda: tls)
    if proxy:
        monkeypatch.setenv("HTTPS_PROXY", "http://user:secret@proxy.invalid:3128")
    report = run_doctor(monkeypatch, capsys, "--network", project_dir=tmp_path)["network"]
    assert all(item["tcp"] == "ok" and item["tls"] == "untrusted_certificate" for item in report["dns"])
    assert "re-sign connections" in report["note"] and "does not trust such certificates" in report["note"]
    assert ("proxy-only networks are unsupported" in report["note"]) is proxy
    assert "self-signed" not in json.dumps(report) and "secret" not in json.dumps(report)


def test_doctor_network_blocked_tcp_without_proxy_has_neutral_note(monkeypatch, capsys, tmp_path, no_real_dns):
    async def resolve(host, port):
        return ["93.184.216.34"]

    monkeypatch.setattr(network, "_resolve", resolve)
    report = run_doctor(monkeypatch, capsys, "--network", project_dir=tmp_path)["network"]
    assert "direct TCP connections failed" in report["note"] and "unsupported" not in report["note"]


def test_doctor_help_describes_dns_tcp_and_tls_option(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["local-crawler", "--help"])
    with pytest.raises(SystemExit):
        server.main()
    assert "--network also checks DNS, TCP and TLS only, no HTTP" in " ".join(capsys.readouterr().out.split())
