import httpx
import pytest

from monitor_site import MonitorSite


def test_script():
    states = ["content", "noise", "404", "503", "challenge", "login", "content:개정 <표>", "gone"]
    with MonitorSite(states) as site, httpx.Client(base_url=site.url, trust_env=False, timeout=3) as client:
        assert client.get("/robots.txt").status_code == client.head("/watch").status_code == 200
        first = client.get("/watch").text
        assert "조회 30" in first and client.get("/watch").text == first.replace("30", "37")
        assert client.get("/watch").status_code == 404
        assert client.get("/watch").status_code == 503
        assert "challenge-form" in client.get("/watch").text
        assert 'type="password"' in client.get("/watch", follow_redirects=True).text
        assert "개정 &lt;표&gt;" in client.get("/watch").text
        assert [client.get("/watch").status_code for _ in range(3)] == [404] * 3


def test_expired_read_does_not_block_recovery():
    with MonitorSite(["slow", "404"], slow_seconds=20) as site:
        with httpx.Client(base_url=site.url, trust_env=False, timeout=3) as client:
            with pytest.raises(httpx.ReadTimeout):
                client.get("/watch", timeout=httpx.Timeout(3, read=0.2))
            assert client.get("/watch").status_code == 404
            assert client.get("/watch").status_code == 200


@pytest.mark.parametrize("script", [["other"], ["gone", "content"]])
def test_invalid_script(script):
    with pytest.raises(ValueError):
        MonitorSite(script)
