import json

import pytest

from local_crawler import network, server

PROXY_VARS = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy")


def run_doctor(monkeypatch, capsys, *flags, project_dir):
    monkeypatch.chdir(project_dir)  # main() changes directory; restore it after the test
    monkeypatch.setattr("sys.argv", ["local-crawler", "--project-dir", str(project_dir), "doctor", *flags])
    server.main()
    return json.loads(capsys.readouterr().out)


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
    assert by_host["api.crossref.org"] == {"host": "api.crossref.org", "status": "ok", "address_count": 1}
    assert by_host["api.openalex.org"]["status"] == "non_public"
    assert by_host["export.arxiv.org"]["status"] == "unresolved"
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


def test_doctor_help_describes_dns_only_option(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["local-crawler", "--help"])
    with pytest.raises(SystemExit):
        server.main()
    assert "--network also checks DNS only" in " ".join(capsys.readouterr().out.split())
