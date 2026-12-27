"""The difficult-page site and its truth table are sound. No browser and no internet."""

import base64
import hashlib
import importlib.util
import json
import socket
import threading
import time
from collections import Counter
from html import unescape
from pathlib import Path

import httpx
import pytest
from render_site.cases import CASES, ROUTES
from render_site.server import MAX_POST_BYTES, Route, Site

from local_crawler.render_contract import RenderOptions

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "smoke_browser.py"
spec = importlib.util.spec_from_file_location("smoke_browser", SCRIPT)
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


def markers(case):
    return (*case.must_contain, *case.must_not_contain, *case.either, *case.out_of_reach)


def source_texts():
    """Every route as the reader's eye would decode it: with its real encoding, and JSON/JS unescaped."""
    texts = []
    for route in ROUTES.values():
        if isinstance(route.body, str):
            # Routes are stored as text; encoding them proves the declared codec can hold the markers.
            text = route.body.encode(route.encoding).decode(route.encoding)
            texts.append(unescape(text))
    return "\n".join(texts)


@pytest.fixture(scope="module")
def site():
    with Site(ROUTES) as running:
        yield running


@pytest.fixture(scope="module")
def client():
    with httpx.Client(trust_env=False, timeout=5) as http:
        yield http


def test_case_table_is_large_and_varied():
    assert len(CASES) >= 150
    assert len({case.category for case in CASES}) >= 20
    for name in ("id", "path"):
        repeated = [value for value, count in Counter(getattr(case, name) for case in CASES).items() if count > 1]
        assert not repeated, repeated


def test_every_case_states_a_checkable_truth():
    for case in CASES:
        assert case.expect in {"content", "refusal"}, case.id
        assert case.path in ROUTES, case.id
        if case.expect == "refusal":
            assert case.refusal_any and not case.must_contain, case.id
        else:
            assert case.must_contain or case.out_of_reach, case.id
        RenderOptions(**case.options)  # rejects a misspelled or out-of-range option


def test_markers_are_unique_and_never_part_of_one_another():
    every = [smoke.normalize(marker) for case in CASES for marker in markers(case)]
    assert len(every) == len(set(every))
    joined = "\x00".join(every)
    assert [marker for marker in every if joined.count(marker) != 1] == []


def test_every_marker_is_present_in_a_source_or_script():
    text = smoke.normalize(source_texts())
    missing = [(case.id, marker) for case in CASES for marker in markers(case)
               if smoke.normalize(marker) not in text]
    assert missing == []


def test_legacy_encoded_pages_really_use_their_bytes(site, client):
    seen = set()
    for case in CASES:
        route = ROUTES[case.path]
        if case.category != "encoding":
            continue
        body = client.get(site.local_url(case.path)).content
        assert case.must_contain[0] in body.decode(route.encoding), case.id
        if route.encoding in {"cp949", "euc-kr", "shift_jis"}:
            with pytest.raises(UnicodeDecodeError):
                body.decode("utf-8")
        seen.add(route.encoding)
    assert {"cp949", "euc-kr", "shift_jis", "utf-8", "utf-16"} <= seen


def test_all_routes_are_served_with_their_status(site):
    """Delays and streams are checked separately; here each ordinary route must answer as declared."""
    wrong = []
    with httpx.Client(trust_env=False, timeout=5) as http:
        for path, route in ROUTES.items():
            if route.delay or route.stall or route.kind != "page":
                continue
            response = http.get(site.local_url(path))
            if response.status_code != route.status or b"{{A" in response.content or b"{{B}}" in response.content:
                wrong.append((path, response.status_code))
    assert wrong == []


def test_two_origins_on_distinct_loopback_ports(site):
    ports = site.ports
    assert ports["a"] != ports["b"]
    assert all(server.server_address[0] == "127.0.0.1" for server in site._servers.values())
    assert site.url("/x") == f"http://site-a.test:{ports['a']}/x"
    assert site.origins["B"].startswith("http://site-b.test:")
    assert site.origins["A2"] == f"http://site-a.test:{ports['b']}"


def test_robots_and_unknown_paths(site, client):
    for origin in ("a", "b"):
        robots = client.get(site.local_url("/robots.txt", origin))
        assert robots.status_code == 200 and "Disallow: /private/" in robots.text
    assert client.get(site.local_url("/no-such-page")).status_code == 404
    assert client.get(site.local_url("/../server.py")).status_code == 404


def test_placeholders_in_redirect_headers_are_filled(site, client):
    locations = [client.get(site.local_url(case.path), follow_redirects=False).headers.get("location", "")
                 for case in CASES if case.category == "redirect"]
    assert any(value.startswith("http://site-b.test:") for value in locations)
    assert not any("{{" in value for value in locations)


def test_post_is_answered_and_oversize_post_refused(site, client):
    path = next(p for p, r in ROUTES.items() if p.startswith("/fetch/") and p.endswith("data.json") and not r.delay)
    assert client.post(site.local_url(path), content=b"q=1").json()["items"]
    with socket.create_connection(("127.0.0.1", site.ports["a"]), timeout=5) as raw:
        raw.sendall(f"POST {path} HTTP/1.1\r\nHost: x\r\nContent-Length: {MAX_POST_BYTES + 1}\r\n\r\n".encode())
        assert b" 413 " in raw.recv(200)


def test_event_stream_and_websocket(site, client):
    sse = next(path for path, route in ROUTES.items() if route.kind == "sse")
    with client.stream("GET", site.local_url(sse)) as response:
        line = next(response.iter_lines())
    assert line.startswith("data: Beacon")
    key = base64.b64encode(b"0123456789abcdef").decode()
    accept = base64.b64encode(hashlib.sha1(
        (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
    ws = next(path for path, route in ROUTES.items() if route.kind == "websocket")
    with socket.create_connection(("127.0.0.1", site.ports["a"]), timeout=5) as raw:
        raw.sendall(f"GET {ws} HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                    f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\n\r\n".encode())
        received = b""
        while b"socket connected" not in received:
            chunk = raw.recv(1024)
            assert chunk, received
            received += chunk
    assert received.startswith(b"HTTP/1.1 101") and accept in received


def test_stop_releases_slow_and_stalled_requests_and_is_idempotent():
    site = Site({"/slow": Route("late", delay=60), "/stall": Route("x" * 100, stall=60)})
    site.start()
    with pytest.raises(RuntimeError):
        site.start()
    urls = [site.local_url("/slow"), site.local_url("/stall")]
    finished = []

    def get(url):
        try:
            finished.append(len(httpx.get(url, trust_env=False, timeout=50).content))
        except httpx.HTTPError:
            finished.append(None)

    threads = [threading.Thread(target=get, args=(url,)) for url in urls]
    for thread in threads:
        thread.start()
    time.sleep(0.3)
    started = time.monotonic()
    site.stop()
    site.stop()
    for thread in threads:
        thread.join(20)
    assert time.monotonic() - started < 30 and len(finished) == 2
    assert all(size != 100 for size in finished)  # the stalled half never arrived
    with pytest.raises(httpx.HTTPError):
        httpx.get(urls[0], trust_env=False, timeout=2)


def test_the_site_can_restart():
    site = Site({"/x": Route("ok")})
    for _ in range(2):
        with site:
            assert httpx.get(site.local_url("/x"), trust_env=False).text == "ok"


# ---- the scoring script, without a browser ---------------------------------------------------

def case_like(**values):
    from render_site.cases import Case

    return Case(**{"id": "x", "path": "/x", "category": "c", "must_contain": ("seen one",),
                   "must_not_contain": ("hidden two",)} | values)


def test_score_outcomes():
    case = case_like()
    assert smoke.score(case, "a seen\n  one b", None)["outcome"] == "pass"
    assert smoke.score(case, "nothing", None)["missing"] == ["seen one"]
    leaked = smoke.score(case, "hidden two", None)
    assert leaked["outcome"] == "leaked" and leaked["missing"] == ["seen one"]
    assert smoke.score(case, None, ValueError("no"))["outcome"] == "error"
    refusal = case_like(must_contain=(), expect="refusal", refusal_any=("robots",))
    assert smoke.score(refusal, None, ValueError("robots.txt disallows"))["outcome"] == "pass"
    assert smoke.score(refusal, None, ValueError("timed out"))["outcome"] == "wrong"
    assert smoke.score(refusal, "a page", None)["outcome"] == "wrong"
    assert smoke.score(refusal, None, KeyError("robots"))["outcome"] == "error"

    class BrowserUnavailable(ValueError):
        pass

    assert smoke.score(refusal, None, BrowserUnavailable("robots"))["outcome"] == "error"


def test_unknown_case_name_is_rejected():
    with pytest.raises(SystemExit, match="nope"):
        smoke.select_cases(["nope"])
    assert {case.category for case in smoke.select_cases(["rtl", "timer-01"])} == {"rtl", "timer"}


async def test_static_run_reaches_the_site_only_through_the_injected_doubles():
    chosen = smoke.select_cases(["static-article-01", "redirect-03", "robots-01", "error-shell-01", "timer-01"])
    report = await smoke.run(chosen, ("static",))
    outcomes = {row["id"]: row["outcome"] for row in report["rows"]}
    assert outcomes == {"static-article-01": "pass", "redirect-03": "pass", "robots-01": "pass",
                        "error-shell-01": "pass", "timer-01": "leaked"}, json.dumps(report["rows"])
    assert report["modes"]["static"]["total"]["total"] == 5


async def test_fixture_transport_refuses_every_other_destination():
    transport = smoke.LocalTransport([1234])
    try:
        for host in ("example.com:1234", "site-a.test:80", "site-a.test", "127.0.0.1:1234"):
            with pytest.raises(httpx.ConnectError):
                await transport.handle_async_request(httpx.Request("GET", "http://93.184.216.34/", headers={"Host": host}))
    finally:
        await transport.aclose()
    with pytest.raises(OSError):
        await smoke.resolve_fixture("example.com", 80)
