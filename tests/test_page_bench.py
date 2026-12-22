"""Offline checks of the page-reading comparison harness. No internet, no real Firecrawl."""

import asyncio
import importlib.util
import json
from pathlib import Path
import sys

import httpx
import pytest

from local_crawler.browser import BrowserRenderError, BrowserUnavailable
from local_crawler.network import CrawlerNetworkError, SafeFetcher

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


bench = _load("_page_bench")
cli = _load("bench_page_reading")

KOREAN = "\n\n".join(f"{i}번째 문단은 국립중앙도서관의 자료 이용 방법과 열람 시간을 설명합니다." for i in range(12))
KEY = "fc-SECRET-0123456789abcdef"


class Clock:
    def __init__(self):
        self.now, self.slept = 100.0, []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


def item(identifier, url, stratum="news", language="ko"):
    return {"id": identifier, "url": url, "stratum": stratum, "language": language, "source": "test"}


async def allow(url):
    return None


def arm(text=KOREAN, calls=None):
    async def read(url):
        if calls is not None:
            calls.append(url)
        return {"markdown": text, "final_url": url}
    return read


def make_runner(out, arms, precheck=allow, **options):
    clock = options.pop("fake", None) or Clock()
    return bench.Runner(out, arms, precheck, clock=clock, sleep=clock.sleep, **options)


def rows(out):
    return bench.load_results(out)


# -------- input, shards

def test_tsv_accepts_bom_crlf_korean_and_rejects_damage(tmp_path):
    path = tmp_path / "urls.tsv"
    head = "id\turl\tstratum\tlanguage\tsource\n"
    path.write_bytes(("\ufeff" + head + "a\thttps://예시.kr/글\t뉴스\tko\t수동\n\n").replace("\n", "\r\n").encode())
    assert bench.load_urls(path)[0]["stratum"] == "뉴스"
    for bad in (head + "a\thttps://x.org\tn\tko\n", head + "a\tu\tn\tko\ts\na\tv\tn\tko\ts\n",
                head + "\thttps://x.org\tn\tko\ts\n", "id\turl\n"):
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(bench.BenchError):
            bench.load_urls(path)
    path.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(bench.BenchError):
        bench.load_urls(path)


def test_shards_partition_by_host():
    urls = [f"https://host{i % 37}.example.org/p{i}" for i in range(400)]
    parts = [{u for u in urls if bench.in_shard(u, (i, 5))} for i in range(1, 6)]
    assert set().union(*parts) == set(urls) and sum(map(len, parts)) == len(urls)
    hosts = [{bench.host_of(u) for u in part} for part in parts]
    assert sum(map(len, hosts)) == 37  # no host is split between shards
    for bad in ("0/2", "3/2", "1", "a/b", "1/0"):
        with pytest.raises(bench.BenchError):
            bench.parse_shard(bad)


# -------- status mapping

def net(code=None, status=None, message="x"):
    return CrawlerNetworkError(message, code=code, status_code=status)


@pytest.mark.parametrize("error,status", [
    (net("robots_disallowed"), "robots_denied"), (net("robots_unavailable", 500), "robots_denied"),
    (net("dns_error"), "dns"), (net("tls_error"), "tls"), (net("timeout"), "timeout"),
    (net("http_error", 404), "http_4xx"), (net("http_error", 403), "http_4xx"),
    (net("http_error", 401), "login"), (net("http_error", 503), "http_5xx"),
    (net("non_public_destination"), "refused"), (net("too_large"), "refused"),
    (net("network_error"), "network_error"), (net(message="Request exceeded its total time limit."), "timeout"),
    (ValueError("Recognized bot challenge/access-denied page; no article was extracted."), "challenge"),
    (ValueError("Unsupported content type: video/mp4"), "unsupported_type"),
    (ValueError("unsupported_document_format:hwp: nope"), "unsupported_type"),
    (ValueError("추출할 본문이 없습니다. 빈 문서는 저장하지 않았습니다."), "thin"),
    (ValueError("This XML contains metadata or an abstract, not a full article body."), "parse_error"),
    (BrowserRenderError("HTTP 429 while rendering page."), "http_4xx"),
    (BrowserRenderError("렌더링이 30초 한도를 넘겨 중단했습니다."), "timeout"),
    (BrowserRenderError("봇 확인/차단 페이지로 보여 중단했습니다(x)."), "challenge"),
    (BrowserRenderError("브라우저가 페이지를 열지 못했습니다."), "render_error"),
    (BrowserUnavailable("no"), "render_error"), (TimeoutError(), "timeout"),
    (KeyError("page text"), "internal_error"), (RecursionError(), "internal_error"),
])
def test_status_mapping(error, status):
    assert bench.classify_error(error)[0] == status
    assert status in bench.STATUSES


def test_text_status_thin_login_challenge():
    url = "https://x.org/article"
    assert bench.classify_text(KOREAN, url, url, 200)[0] == "ok"
    assert bench.classify_text("로딩 중\n" * 200, url, url, 200)[0] == "thin"
    assert bench.classify_text("", url, url, 200)[0] == "thin"
    assert bench.classify_text("로그인이 필요한 서비스입니다.", url, url, 200)[0] == "login"
    assert bench.classify_text("Welcome back", url, "https://x.org/login?next=a", 200)[0] == "login"
    assert bench.classify_text("Just a moment...", url, url, 200)[0] == "challenge"
    # A long article that merely mentions these words stays ok.
    assert bench.classify_text(KOREAN * 5 + " 로그인이 필요 Just a moment", url, url, 200)[0] == "ok"


async def test_internal_error_keeps_type_and_location_without_page_text(tmp_path):
    async def broken(url):
        raise KeyError("PRIVATE PAGE TEXT")

    await make_runner(tmp_path, {"static": broken}).run([item("a", "https://x.org/1")])
    row = rows(tmp_path)["a", "static"]
    assert row["status"] == "internal_error" and row["error_type"] == "KeyError"
    assert "test_page_bench.py:" in row["error_location"] and "broken" in row["error_location"]
    assert "PRIVATE" not in (tmp_path / "results-1of1.jsonl").read_text()


# -------- measures and coverage

def test_measures_korean_markdown():
    text = ("# 제목\n\n## 소제목\n\n|항목|값|\n|---|---|\n|가|1|\n\n[자세히 보기](https://a.kr/x_(y)) 본문입니다 "
            "![그림](https://a.kr/i.png) \ufffd Loading... 로딩 중\n```\n# 코드\n```\n"
            "같은 줄이 여러 번 반복됩니다\n같은 줄이 여러 번 반복됩니다\n")
    value = bench.measure(text)
    assert (value["headings"], value["tables"], value["links"]) == (2, 1, 1)
    assert value["placeholders"] == 2 and value["replacement_characters"] == 1
    assert value["repeated_lines"] == 1 and 0 < value["link_text_share"] < 0.5
    assert bench.measure("")["link_text_share"] == 0.0
    assert bench.measure("가" * (bench.MAX_MEASURE_CHARS + 5))["measure_truncated"]


def test_hostile_markup_is_measured_quickly():
    import time
    start = time.monotonic()
    for text in ("[" * 200_000, "[a](" * 50_000, "![" * 100_000, "|-" * 100_000, "<a" * 100_000):
        bench.measure(text)
        bench.coverage(text, text)
    assert time.monotonic() - start < 20


def test_coverage_is_robust_to_spacing_and_markdown_for_korean():
    plain = "도서관은 평일 오전 9시에 문을 엽니다. 주말에는 오후 5시까지 운영합니다."
    marked = "## 안내\n\n- **도서관은**  평일 오전 [9시](https://a.kr)에\n\n> 주말에는 오후 5시까지 *운영*합니다!"
    assert bench.coverage(plain, "도서관은 평일 오전 9시에 문을 엽니다 주말에는 오후5시까지 운영합니다") == 1.0
    assert bench.coverage(plain, marked) == 0.5  # "문을 엽니다" is really missing from `marked`
    assert bench.coverage(plain, "전혀 다른 내용입니다.") == 0.0
    assert bench.coverage("짧음", plain) is None and bench.coverage("", "") is None
    decomposed = __import__("unicodedata").normalize("NFD", plain)
    assert bench.coverage(plain, decomposed) == 1.0
    assert bench.coverage("비율은 3.5 퍼센트 증가했다", "비율은 35 퍼센트 증가했다") == 0.0


# -------- pacing

async def test_pacer_serialises_one_host_with_gap_and_leaves_others_alone():
    clock = Clock()
    pacer = bench.HostPacer(1.5, clock=clock, sleep=clock.sleep)
    events, active = [], set()

    async def visit(host, takes):
        async with pacer.slot(host):
            assert host not in active
            active.add(host)
            events.append((host, "start", clock.now))
            await asyncio.sleep(0)
            clock.now += takes
            events.append((host, "end", clock.now))
            active.discard(host)

    await asyncio.gather(*(visit("a", 2.0) for _ in range(3)))
    starts = [t for h, k, t in events if k == "start"]
    ends = [t for h, k, t in events if k == "end"]
    assert all(start - end >= 1.5 - 1e-9 for start, end in zip(starts[1:], ends))
    before = len(clock.slept)
    await visit("b", 0)
    assert len(clock.slept) == before


async def test_pacer_still_spaces_after_a_failure():
    clock = Clock()
    pacer = bench.HostPacer(1.5, clock=clock, sleep=clock.sleep)
    with pytest.raises(RuntimeError):
        async with pacer.slot("a"):
            raise RuntimeError
    async with pacer.slot("a"):
        assert clock.now == pytest.approx(101.5)


async def test_runner_paces_precheck_and_arms_on_one_host(tmp_path):
    clock, times = Clock(), []

    async def seen(url):
        times.append(clock.now)
        return {"markdown": KOREAN, "final_url": url}

    async def check(url):
        times.append(clock.now)

    await make_runner(tmp_path, {"static": seen, "auto": seen}, check, fake=clock).run(
        [item("a", "https://x.org/1"), item("b", "https://X.org./2")])
    assert len(times) == 6 and all(b - a >= 1.5 - 1e-9 for a, b in zip(times, times[1:]))
    with pytest.raises(bench.BenchError):
        make_runner(tmp_path, {"static": seen}, interval=0.5)


async def test_global_concurrency_is_capped(tmp_path):
    live, peak = 0, 0

    async def slow(url):
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        await asyncio.sleep(0.01)
        live -= 1
        return {"markdown": KOREAN, "final_url": url}

    await make_runner(tmp_path, {"static": slow}, concurrency=2).run(
        [item(str(i), f"https://h{i}.org/") for i in range(8)])
    assert peak == 2


# -------- denominator, caps, timeouts, interrupt, resume

async def test_every_selected_url_and_arm_ends_in_exactly_one_status(tmp_path):
    calls = []

    async def check(url):
        if "blocked" in url:
            raise net("robots_disallowed")

    items = [item(str(i), f"https://x.org/{i}") for i in range(4)] + [item("r", "https://blocked.org/")]
    summary = await make_runner(tmp_path, {"static": arm(calls=calls), "auto": arm(calls=calls)}, check,
                                per_host_cap=2).run(items)
    assert summary["rows"] == 10 and summary["statuses"] == {"ok": 4, "not_attempted": 4, "robots_denied": 2}
    assert not any("blocked" in url for url in calls)  # robots refusal: no reader was called
    report = bench.build_report(tmp_path)
    for arm_name in ("static", "auto"):
        data = report["arms"][arm_name]["all"]
        assert data["selected"] == 5 == sum(data["statuses"].values()) and data["ok_share"] == 0.4
    text = bench.render_markdown(report)
    assert "robots_denied" in text and "not_attempted" in text


async def test_report_counts_rows_lost_by_a_hard_kill(tmp_path):
    await make_runner(tmp_path, {"static": arm()}).run([item("a", "https://x.org/"), item("b", "https://y.org/")])
    path = tmp_path / "results-1of1.jsonl"
    path.write_text(path.read_text().splitlines()[0] + "\n")
    assert bench.build_report(tmp_path)["arms"]["static"]["all"]["statuses"] == {"ok": 1, "not_attempted": 1}


async def test_resume_after_kill_in_the_middle_of_a_line(tmp_path):
    items = [item(str(i), f"https://h{i}.org/") for i in range(3)]
    await make_runner(tmp_path, {"static": arm()}).run(items)
    path = tmp_path / "results-1of1.jsonl"
    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(lines[0] + lines[1][:25])  # killed while writing the second row
    calls = []
    await make_runner(tmp_path, {"static": arm(calls=calls)}).run(items)
    assert len(calls) == 2
    assert [row["status"] for row in rows(tmp_path).values()] == ["ok"] * 3
    calls.clear()
    await make_runner(tmp_path, {"static": arm(calls=calls)}).run(items)
    assert calls == []
    with pytest.raises(bench.BenchError):
        await make_runner(tmp_path, {"static": arm()}).run([item("0", "https://changed.org/")])


async def test_timeout_and_time_budget(tmp_path):
    async def hang(url):
        await asyncio.sleep(30)

    await make_runner(tmp_path / "a", {"static": hang}, timeout=0.05).run([item("a", "https://x.org/")])
    assert rows(tmp_path / "a")["a", "static"]["status"] == "timeout"
    clock = Clock()

    async def long(url):
        clock.now += 100
        return {"markdown": KOREAN, "final_url": url}

    summary = await make_runner(tmp_path / "b", {"static": long}, fake=clock, budget=50).run(
        [item("1", "https://x.org/1"), item("2", "https://x.org/2")])
    assert summary["statuses"] == {"ok": 1, "not_attempted": 1}
    assert rows(tmp_path / "b")["2", "static"]["detail"] == "time_budget"


async def test_cancel_writes_not_attempted_and_resumes(tmp_path):
    started, cleaned = asyncio.Event(), []

    async def hang(url):
        started.set()
        try:
            await asyncio.sleep(30)
        finally:
            cleaned.append(url)

    items = [item("1", "https://x.org/1"), item("2", "https://x.org/2")]
    task = asyncio.create_task(make_runner(tmp_path, {"static": hang}).run(items))
    await started.wait()
    task.cancel()
    summary = await task
    assert summary["interrupted"] and summary["statuses"] == {"not_attempted": 2} and cleaned
    await make_runner(tmp_path, {"static": arm()}).run(items)
    assert {row["status"] for row in rows(tmp_path).values()} == {"ok"}


# -------- storage, review

async def test_pages_are_hashed_ignored_and_review_is_blind_and_seeded(tmp_path):
    items = [item(str(i), f"https://h{i}.org/") for i in range(6)]
    hostile = KOREAN + "\n~~~~\n# 탈출"
    await make_runner(tmp_path, {"static": arm(hostile), "auto": arm(KOREAN[:300])}).run(items)
    row = rows(tmp_path)["0", "static"]
    assert bench.load_page(tmp_path, row["markdown_sha256"]) == hostile
    assert (tmp_path / "pages" / ".gitignore").read_text() == "*\n"
    assert "도서관" not in (tmp_path / "results-1of1.jsonl").read_bytes().decode("unicode_escape", "ignore")
    assert bench.write_review(tmp_path, seed=7, samples=4) == 4
    review = (tmp_path / "review" / "review.md").read_text(encoding="utf-8")
    key = (tmp_path / "review-key.json").read_text(encoding="utf-8")
    assert "static" not in review and "auto" not in review and "~~~~~" in review
    bench.write_review(tmp_path, seed=7, samples=4)
    assert (tmp_path / "review-key.json").read_text(encoding="utf-8") == key
    orders = {tuple(v.values()) for v in json.loads(key)["items"].values()}
    bench.write_review(tmp_path, seed=1, samples=6)
    assert orders <= {("static", "auto"), ("auto", "static")}
    pair = bench.build_report(tmp_path)["pairs"][0]
    assert pair["both_ok"] == 6 and pair["second_in_first"]["mean"] > pair["first_in_second"]["mean"]
    assert len(pair["worst"]) == 6
    (tmp_path / "pages" / f"{row['markdown_sha256']}.md").write_text("tampered")
    assert bench.load_page(tmp_path, row["markdown_sha256"]) is None


# -------- external readers

def fake_binary(tmp_path, body):
    script = tmp_path / "fake.py"
    script.write_text(body, encoding="utf-8")
    return bench.LocalBinaryArm([sys.executable, str(script)])


async def test_local_binary_env_output_and_failures(tmp_path, monkeypatch):
    monkeypatch.setenv("FIRECRAWL_API_KEY", KEY)
    echo = fake_binary(tmp_path, "import os,sys\nprint(os.environ['FIRECRAWL_CLOUD'], "
                                 "os.environ.get('FIRECRAWL_API_KEY'), sys.argv[1:])")
    out = await echo("https://x.org/?a=1&b=%22")
    assert out["markdown"].startswith("off None") and "a=1&b=%22" in out["markdown"]
    cases = {
        "print('{\"data\":{\"markdown\":\"m\",\"metadata\":{\"statusCode\":404}}}')": "http_4xx",
        "import sys; sys.exit('robots.txt disallows')": "robots_denied",
        "import sys; sys.exit('something odd')": "render_error",
        "print('{broken')": "parse_error",
        f"print('a' * {bench.MAX_OUTPUT_BYTES + 100})": "refused",
    }
    for body, status in cases.items():
        with pytest.raises(bench.ArmFailure) as caught:
            await fake_binary(tmp_path, body)("https://x.org/")
        assert caught.value.status == status, body
    with pytest.raises(bench.BenchError):
        bench.LocalBinaryArm(["wrapper.cmd"])


async def test_local_binary_is_killed_on_timeout(tmp_path):
    marker = tmp_path / "survived"
    slow = fake_binary(tmp_path, f"import time,pathlib\ntime.sleep(3)\npathlib.Path(r'{marker}').touch()")
    await make_runner(tmp_path / "out", {"firecrawl-local": slow}, timeout=0.5).run(
        [item("a", "https://x.org/")])
    assert rows(tmp_path / "out")["a", "firecrawl-local"]["status"] == "timeout"
    await asyncio.sleep(3.2)
    assert not marker.exists()


async def test_cloud_cap_and_no_key_anywhere(tmp_path):
    seen = []

    def respond(request):
        seen.append(request)
        payload = json.loads(request.content)
        assert payload["proxy"] == "basic" and payload["maxAge"] == 0
        if "echo" in payload["url"]:
            return httpx.Response(500, json={"success": False, "error": KEY})
        return httpx.Response(200, json={"success": True, "data": {
            "markdown": KOREAN + KEY, "metadata": {"statusCode": 200, "creditsUsed": 1}}})

    ledger = bench.CreditLedger(tmp_path, "1of1", 7)
    cloud = bench.CloudArm(KEY, ledger, transport=httpx.MockTransport(respond))
    items = [item("1", "https://a.org/"), item("2", "https://b.org/echo"), item("3", "https://c.org/")]
    try:
        await make_runner(tmp_path, {"firecrawl-cloud": cloud}, concurrency=1).run(items)
    finally:
        await cloud.aclose()
    result = rows(tmp_path)
    assert result["1", "firecrawl-cloud"]["credits"] == 1
    assert result["2", "firecrawl-cloud"]["status"] == "render_error"
    # 1 spent + 5 kept for the failed call leaves less than one worst case: the third is never sent.
    assert result["3", "firecrawl-cloud"]["detail"] == "credit_cap" and len(seen) == 2
    assert bench.CreditLedger(tmp_path, "2of2", 7).spent == 6  # the cap survives a restart
    bench.build_report(tmp_path)
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert KEY.encode() not in path.read_bytes(), path


async def test_cloud_account_refusal_is_not_a_page_failure(tmp_path):
    seen = []

    def respond(request):
        seen.append(request)
        return httpx.Response(402, json={"error": "pay"})

    cloud = bench.CloudArm(KEY, bench.CreditLedger(tmp_path, "1of1", 100),
                           transport=httpx.MockTransport(respond))
    await make_runner(tmp_path, {"firecrawl-cloud": cloud}).run(
        [item("1", "https://a.org/"), item("2", "https://a.org/2")])
    await cloud.aclose()
    assert len(seen) == 1
    assert {row["status"] for row in rows(tmp_path).values()} == {"not_attempted"}
    with pytest.raises(bench.BenchError):
        bench.CloudArm("", None)


def test_cli_guards(tmp_path, capsys):
    parse = cli.parser().parse_args
    assert cli.selected_arms(parse(["run"])) == ["static", "auto"]
    assert cli.selected_arms(parse(["run", "--arms", "static,firecrawl-local"])) == ["static"]
    for extra in (["--arms", "firecrawl-cloud"], ["--firecrawl-cloud"], ["--arms", "bogus"],
                  ["--arms", "dynamic", "--no-browser"]):
        with pytest.raises(bench.BenchError):
            cli.selected_arms(parse(["run", *extra]))
    assert cli.main(["report", "--out", str(tmp_path / "none")]) == 2
    assert "오류" in capsys.readouterr().err


# -------- the real service behind a mock network

async def test_real_service_end_to_end_with_full_text_and_robots(tmp_path):
    from local_crawler.config import Settings
    from local_crawler.service import CrawlerService

    long_body = "".join(f"<p>{i}번 문단: 공개 자료를 안정적으로 읽는지 확인하는 긴 본문입니다.</p>" for i in range(2500))
    hits = []

    def respond(request):
        path = request.url.path
        hits.append(path)
        if path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private")
        if path == "/missing":
            return httpx.Response(404, text="no")
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"},
                              content=f"<html><title>t</title><body><article><h1>제목</h1>{long_body}"
                                      "</article></body></html>".encode())

    async def resolve(host, port):
        return ["127.0.0.1"] if host == "inner.example.org" else ["93.184.216.34"]

    settings = Settings(db_path=tmp_path / "db" / "a.db", document_root=tmp_path / "inbox",
                        keep_originals="off", decisions_api="off")

    async with httpx.MockTransport(respond) as transport:
        service = CrawlerService(settings, fetcher=SafeFetcher(interval=0, transport=transport, resolver=resolve),
                                 allow_local_files=False)
        try:
            clock = Clock()
            summary = await make_runner(tmp_path / "out", {"static": bench.ServiceArm(service, "static")},
                                        service.fetcher.check_robots, fake=clock).run([
                item("ok", "https://a.example.org/page"), item("no", "https://a.example.org/private"),
                item("gone", "https://a.example.org/missing"), item("lan", "https://inner.example.org/x")])
        finally:
            await service.aclose()
    result = rows(tmp_path / "out")
    assert {k[0]: v["status"] for k, v in result.items()} == {
        "ok": "ok", "no": "robots_denied", "gone": "http_4xx", "lan": "refused"}, summary
    assert result["ok", "static"]["measures"]["characters"] > 60_000  # not the 60k response window
    assert "/private" not in hits and "/x" not in hits


async def test_cli_run_wires_the_real_service_without_reading_env_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("CRAWLER_BROWSER=nonsense\n", encoding="utf-8")
    urls = tmp_path / "urls.tsv"
    # Literal loopback addresses are refused before any connection is opened.
    urls.write_text("id\turl\tstratum\tlanguage\tsource\na\thttp://127.0.0.1:9/\tn\tko\ts\n",
                    encoding="utf-8")
    args = cli.parser().parse_args(["run", "--urls", str(urls), "--out", str(tmp_path / "out"),
                                    "--arms", "static"])
    summary = await cli.run(args)
    assert summary["statuses"] == {"refused": 1} and not summary["interrupted"]
    assert json.loads((tmp_path / "out" / "runs.jsonl").read_text())["arms"] == ["static"]
    cli.report(cli.parser().parse_args(["report", "--out", str(tmp_path / "out")]))
    assert (tmp_path / "out" / "report.md").is_file()


async def test_cli_stops_when_the_browser_cannot_start(tmp_path):
    closed = []

    class Service:
        class browser:
            @staticmethod
            async def probe():
                return {"available": False}

        async def aclose(self):
            closed.append(True)

    urls = tmp_path / "urls.tsv"
    urls.write_text("id\turl\tstratum\tlanguage\tsource\n", encoding="utf-8")
    args = cli.parser().parse_args(["run", "--urls", str(urls), "--out", str(tmp_path / "out")])
    with pytest.raises(bench.BenchError):
        await cli.run(args, service_factory=lambda *unused: Service())
    assert closed == [True]


async def test_exhausted_budget_does_not_keep_pacing(tmp_path):
    clock = Clock()

    async def long(url):
        clock.now += 100
        return {"markdown": KOREAN, "final_url": url}

    await make_runner(tmp_path, {"static": long}, fake=clock, budget=50).run(
        [item(str(i), f"https://x.org/{i}") for i in range(10)])
    assert len(clock.slept) == 1  # only between the first robots check and the first read
