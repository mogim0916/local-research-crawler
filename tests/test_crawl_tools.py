"""Crawl-job tools, routes, CLI and settings against an in-memory CrawlManager."""
import asyncio
import json
from dataclasses import replace
import re
import sys
import uuid

from fastapi.testclient import TestClient
import pytest

from local_crawler import server
from local_crawler.config import Settings
from local_crawler.crawl_contract import CrawlRequest, JobCounts, JobRecord, ResultPage, TaskError
from local_crawler.crawl_tools import CrawlTools, MAX_ANSWER_BYTES, build_manager, export_job, safe_name
from local_crawler.service import CrawlerService

TOKEN = "synthetic-crawl-test-bearer-with-more-than-32-characters"


class FakeManager:
    """Cursor = number of documents already returned, like a store sequence."""

    def __init__(self, documents=(), errors=(), status="scraping", notes=None):
        self.documents, self.failures = list(documents), list(errors)
        self.notes, self.initial = notes or {}, status
        self.jobs, self.requests, self.calls = {}, [], []
        self.resumed = self.closed = 0

    def add(self, status=None, job_id=None, urls=("https://example.org/",), created=1.0):
        job_id = job_id or str(uuid.uuid4())
        self.jobs[job_id] = JobRecord(
            job_id, "crawl", status or self.initial, {"urls": list(urls)}, created, created, created + 10,
            JobCounts(total=len(self.documents) + len(self.failures), completed=len(self.documents),
                      failed=len(self.failures)), notes=self.notes)
        return self.jobs[job_id]

    async def start(self, request):
        self.requests.append(request)
        return self.add(urls=request.urls)

    async def status(self, job_id):
        return self.jobs.get(job_id)

    async def results(self, job_id, *, after=0, limit=100):
        self.calls.append((after, limit))
        page = self.documents[after:after + limit]
        end = after + len(page)
        return ResultPage(tuple(page), end if end < len(self.documents) else None)

    async def errors(self, job_id):
        return self.failures

    async def active(self):
        return [j for j in self.jobs.values() if j.status in ("scraping", "paused")]

    async def recent(self, limit=100):
        return sorted(self.jobs.values(), key=lambda j: -j.created_at)[:limit]

    async def purge_expired(self):
        return 0

    async def cancel(self, job_id):
        job = self.jobs.get(job_id)
        if job and job.status in ("scraping", "paused"):
            job = self.jobs[job_id] = replace(job, status="cancelled")
        return job

    async def wait(self, job_id, timeout_seconds):
        job = self.jobs[job_id] = replace(self.jobs[job_id], status="completed")
        return job

    async def resume_interrupted(self, job_id=None):
        self.resumed += 1
        return 0

    async def discover(self, request, *, search=None):
        return [], []

    async def aclose(self):
        self.closed += 1


class NoNetwork:
    async def fetch(self, *_a, **_k):
        raise AssertionError("no network")

    async def aclose(self):
        pass


def doc(i, markdown="본문 " * 10, title=None):
    return {"markdown": markdown, "metadata": {"title": title or f"제목 {i}", "sourceURL": f"https://example.org/{i}"}}


def settings_at(tmp_path, **kwargs):
    return Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox", bearer_token=TOKEN, **kwargs)


def size(value):
    return len(json.dumps(value, ensure_ascii=False).encode())


async def test_unavailable_without_manager():
    tools = CrawlTools(None)
    for call in (tools.start_crawl(url="https://example.org/"), tools.crawl_status(job_id="x"),
                 tools.cancel_crawl(job_id="x"), tools.list_crawl_jobs()):
        assert (await call)["code"] == "unavailable"


async def test_start_maps_options_and_reports_progress_hint():
    manager = FakeManager()
    result = await CrawlTools(manager, ttl_seconds=7200).start_crawl(
        url="  https://예시.한국/문서  ", include_paths=["^/문서/"], limit=100_000, max_discovery_depth=0,
        allow_subdomains=True, sitemap="only", incremental=True, delay_seconds=2)
    request = manager.requests[0]
    assert (request.kind, request.urls, request.limit, request.ttl_seconds) == (
        "crawl", ("https://예시.한국/문서",), 100_000, 7200)
    assert request.include_paths == ("^/문서/",) and request.max_discovery_depth == 0
    assert request.allow_subdomains and request.incremental and request.delay_seconds == 2.0
    assert CrawlRequest.from_json(request.to_json()) == request
    assert result["job_id"] in result["message"] and "crawl_status" in result["message"]


async def test_batch_deduplicates_and_skips_sitemap():
    manager = FakeManager()
    await CrawlTools(manager).start_crawl(urls=["https://a.example/", "https://a.example/", "http://b.example/x"])
    request = manager.requests[0]
    assert (request.kind, len(request.urls), request.limit, request.sitemap) == ("batch", 2, 2, "skip")


@pytest.mark.parametrize("arguments", [
    {}, {"url": "https://a.example/", "urls": ["https://a.example/"]}, {"url": "ftp://a.example/"},
    {"url": "https://user:pw@a.example/"}, {"url": "https:///x"}, {"url": "https://a.example:99999/"},
    {"url": "https://a.example/a b"}, {"url": "https://a.example/\ud800"}, {"url": "https://a.example/" + "a" * 5000},
    {"url": "https://[oops/"}, {"urls": []}, {"urls": ["https://a.example/", "javascript:alert(1)"]},
    {"urls": ["https://a.example/"], "include_paths": ["x"]},
    {"url": "https://a.example/", "include_paths": ["("]}, {"url": "https://a.example/", "exclude_paths": [""]},
    {"url": "https://a.example/", "exclude_paths": ["a" * 501]}, {"url": "https://a.example/", "include_paths": ["a"] * 51},
    {"url": "https://a.example/", "limit": 0}, {"url": "https://a.example/", "limit": 100_001},
    {"url": "https://a.example/", "limit": True}, {"url": "https://a.example/", "max_discovery_depth": 101},
    {"url": "https://a.example/", "delay_seconds": float("nan")}, {"url": "https://a.example/", "sitemap": "all"},
])
async def test_start_rejects_bad_input_without_touching_the_engine(arguments):
    manager = FakeManager()
    result = await CrawlTools(manager).start_crawl(**arguments)
    assert result["code"] == "invalid_request" and result["error"]
    assert manager.requests == []


async def test_engine_errors_are_stable_and_private():
    class Broken(FakeManager):
        async def start(self, request):
            raise ValueError("공개 주소만 읽을 수 있습니다.")

        async def status(self, job_id):
            raise RuntimeError("C:/secret/jobs.db is locked")

    tools = CrawlTools(Broken())
    assert await tools.start_crawl(url="https://a.example/") == {
        "error": "공개 주소만 읽을 수 있습니다.", "code": "invalid_request"}
    result = await tools.crawl_status(job_id=str(uuid.uuid4()))
    assert result["code"] == "internal" and "secret" not in result["error"]


async def test_cancellation_is_not_swallowed():
    class Slow(FakeManager):
        async def status(self, job_id):
            await asyncio.sleep(30)

    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await CrawlTools(Slow()).crawl_status(job_id=str(uuid.uuid4()))


@pytest.mark.parametrize("job_id", ["", "abc", "../x", "1" * 100, None])
async def test_bad_job_ids(job_id):
    assert (await CrawlTools(FakeManager()).crawl_status(job_id=job_id))["code"] == "invalid_request"


async def test_unknown_job():
    tools = CrawlTools(FakeManager())
    assert (await tools.crawl_status(job_id=str(uuid.uuid4())))["code"] == "job_not_found"
    assert (await tools.cancel_crawl(job_id=str(uuid.uuid4())))["code"] == "job_not_found"


async def test_status_groups_failures_and_labels_notes():
    errors = [TaskError(f"https://a.example/{i}", "robots_denied", "거부", 1.0) for i in range(5)]
    errors.append(TaskError("https://a.example/c", "challenge", "확인 화면", 1.0, status_code=403))
    manager = FakeManager([doc(1)], errors, notes={"duplicate": 3, "engine_new_reason": 1})
    result = await CrawlTools(manager).crawl_status(job_id=manager.add().id)
    first, second = result["failures"]
    assert (first["code"], first["count"], len(first["examples"])) == ("robots_denied", 5, 3)
    assert "robots.txt" in first["label"] and "우회하지 않음" in second["label"]
    assert [n["label"] for n in result["notes"]] == ["같은 내용의 페이지", "engine_new_reason"]
    assert result["results"][0] == {"title": "제목 1", "url": "https://example.org/1", "chars": 30,
                                    "excerpt": ("본문 " * 10).strip()}


async def test_huge_answers_stay_under_the_cap_and_paging_loses_nothing():
    documents = [doc(i, "한" * 100_000, "긴제목" * 500) for i in range(130)]
    for i, item in enumerate(documents):
        item["metadata"]["sourceURL"] = f"https://example.org/{i}/" + "주" * 3000
    errors = [TaskError("https://a.example/" + "x" * 5000, f"code{i}", "m" * 5000, 1.0) for i in range(200)]
    manager = FakeManager(documents, errors, notes={f"r{i}" * 30: i for i in range(200)})
    tools, job_id = CrawlTools(manager), manager.add().id
    seen, after = [], 0
    while after is not None:
        result = await tools.crawl_status(job_id=job_id, after=after, limit=100)
        assert size(result) <= MAX_ANSWER_BYTES
        assert result["results"]
        seen += [row["url"].split("/")[3] for row in result["results"]]
        after = result["next_after"]
    assert seen == [str(i) for i in range(130)]


async def test_progress_only_and_odd_documents():
    manager = FakeManager([{}, {"markdown": 5, "metadata": "no"}, {"markdown": "깨짐\ud800", "url": "https://a.example/"}])
    tools, job_id = CrawlTools(manager), manager.add().id
    assert "results" not in await tools.crawl_status(job_id=job_id, limit=0)
    assert manager.calls == []
    rows = (await tools.crawl_status(job_id=job_id))["results"]
    assert [row["chars"] for row in rows] == [0, 0, 3]
    json.dumps(rows, ensure_ascii=False).encode("utf-8")


async def test_documents_and_page_reader():
    documents = [doc(i, "가" * 700_000) for i in range(4)] + [doc(4, "나" * 90_000)]
    manager = FakeManager(documents)
    tools, job_id = CrawlTools(manager), manager.add().id
    urls, after = [], 0
    while after is not None:
        page = await tools.crawl_documents(job_id=job_id, after=after)
        assert size(page["documents"]) <= 3 * 1024 * 1024
        urls += [d["url"] for d in page["documents"]]
        after = page["next_after"]
    assert urls == [f"https://example.org/{i}" for i in range(5)]

    class Short(FakeManager):
        async def results(self, job_id, *, after=0, limit=100):
            return await super().results(job_id, after=after, limit=1)    # a store byte limit cut the page

    manager = Short(documents)
    tools, job_id = CrawlTools(manager), manager.add().id
    page = await tools.crawl_page(job_id=job_id, index=4, url="https://example.org/4", offset=80_000)
    assert page["markdown"] == "나" * 10_000 and page["next"] is None and page["total_chars"] == 90_000
    assert (await tools.crawl_page(job_id=job_id, index=9))["code"] == "page_not_found"
    assert (await tools.crawl_page(job_id=job_id, index=0, url="https://else.example/"))["code"] == "page_not_found"


async def test_cancel_is_idempotent_and_list_remembers_finished_jobs():
    manager = FakeManager()
    tools = CrawlTools(manager)
    job_id = (await tools.start_crawl(url="https://a.example/"))["job_id"]
    other = manager.add(status="paused", created=2.0).id
    first = await tools.cancel_crawl(job_id=job_id)
    second = await tools.cancel_crawl(job_id=job_id)
    assert first["status"] == second["status"] == "cancelled" and "이미" in second["message"]
    listed = await tools.list_crawl_jobs()
    assert [j["job_id"] for j in listed["jobs"]] == [other, job_id]
    del manager.jobs[job_id]        # expired
    assert [j["job_id"] for j in (await tools.list_crawl_jobs())["jobs"]] == [other]


@pytest.mark.parametrize("title", ["CON", "a<b>:c\"/d\\e|f?g*h", "...", "  ", "끝에 점. ", "가" * 500,
                                   "x\x00\x1f\u202ey", "\ud800", "../../etc/passwd"])
def test_safe_names_work_on_this_file_system(tmp_path, title):
    name = safe_name(7, title, "https://a.example/path?q=1")
    assert name.startswith("000007-") and name.endswith(".md") and len(name.encode()) <= 200
    assert not re.search(r'[<>:"/\\|?*\x00-\x1f]', name) and not name[:-3].endswith((".", " "))
    (tmp_path / name).write_text("ok", encoding="utf-8")
    assert (tmp_path / name).parent == tmp_path


async def test_export_markdown_and_jsonl_never_overwrite(tmp_path):
    documents = [doc(i, title="같은 제목: <x>") for i in range(120)]
    documents[0]["markdown"] = "손상\ud800"
    documents[1]["metadata"]["title"] = 'a"\n---\ninjected: 1'
    manager = FakeManager(documents, status="completed")
    tools, job_id = CrawlTools(manager), manager.add().id
    result = await export_job(tools, job_id, tmp_path / "out")
    files = sorted((tmp_path / "out").iterdir())
    assert result["pages"] == len(files) == 120 and result["partial"] is False
    assert files[1].read_text(encoding="utf-8").split("\n")[1] == 'title: "a\\"\\n---\\ninjected: 1"'
    with pytest.raises(ValueError, match="비어 있는"):
        await export_job(tools, job_id, tmp_path / "out")
    await export_job(tools, job_id, tmp_path / "all.jsonl", "jsonl")
    lines = (tmp_path / "all.jsonl").read_text(encoding="utf-8").split("\n")[:-1]
    assert len(lines) == 120 and json.loads(lines[5])["metadata"]["sourceURL"] == "https://example.org/5"
    with pytest.raises(ValueError, match="덮어쓰지"):
        await export_job(tools, job_id, tmp_path / "all.jsonl", "jsonl")


async def test_failed_jsonl_export_leaves_no_partial_file(tmp_path):
    class Failing(FakeManager):
        async def results(self, job_id, *, after=0, limit=100):
            if after:
                raise OSError("disk")
            return await super().results(job_id, after=after, limit=limit)

    manager = Failing([doc(i) for i in range(80)])
    with pytest.raises(OSError):
        await export_job(CrawlTools(manager), manager.add().id, tmp_path / "x.jsonl", "jsonl")
    assert not (tmp_path / "x.jsonl").exists()


def test_settings_defaults_bounds_and_env(tmp_path, monkeypatch):
    settings = settings_at(tmp_path)
    assert settings.crawl_jobs_path == tmp_path / "jobs.db"
    assert replace(settings, db_path=tmp_path / "other" / "a.db").crawl_jobs_path == tmp_path / "other" / "jobs.db"
    monkeypatch.chdir(tmp_path)
    for name, value in {"CRAWLER_JOBS_PATH": "q/j.db", "CRAWLER_MAX_CONCURRENCY": "64",
                        "CRAWLER_PER_HOST_CONCURRENCY": "1", "CRAWLER_JOB_TTL_HOURS": "720"}.items():
        monkeypatch.setenv(name, value)
    loaded = Settings.from_env()
    assert (loaded.crawl_jobs_path, loaded.max_concurrency, loaded.per_host_concurrency,
            loaded.job_ttl_hours) == (tmp_path / "q/j.db", 64, 1, 720)
    for name, value in [("CRAWLER_MAX_CONCURRENCY", "65"), ("CRAWLER_PER_HOST_CONCURRENCY", "0"),
                        ("CRAWLER_JOB_TTL_HOURS", "1.5"), ("CRAWLER_JOB_TTL_HOURS", "9" * 5000)]:
        monkeypatch.setenv(name, value)
        with pytest.raises(ValueError, match=name):
            Settings.from_env()
        monkeypatch.setenv(name, "1")
    with pytest.raises(ValueError, match="differ"):
        settings_at(tmp_path, jobs_path=tmp_path / "archive.db")


def test_build_manager_without_engine_or_with_a_broken_one(tmp_path, monkeypatch):
    module = type(sys)("local_crawler.crawl_manager")
    monkeypatch.setitem(sys.modules, "local_crawler.crawl_manager", module)
    assert build_manager(None, None) is None                      # no factory

    def broken(settings, service):
        raise OSError("corrupt")

    module.create_manager = broken
    assert build_manager(None, None) is None
    module.create_manager = lambda settings, service: ("manager", settings, service)
    assert build_manager(1, 2) == ("manager", 1, 2)


def test_rest_and_mcp_share_the_manager_and_its_lifecycle(tmp_path):
    settings = settings_at(tmp_path, job_ttl_hours=2)
    manager = FakeManager([doc(1)])
    app = server.create_http_app(settings, CrawlerService(settings, fetcher=NoNetwork()), manager=manager)
    headers = {"Authorization": "Bearer " + TOKEN}
    with TestClient(app, base_url="http://localhost", headers=headers) as client:
        started = client.post("/api/crawl-jobs/start", json={"url": "https://a.example/"})
        assert started.status_code == 200 and manager.requests[0].ttl_seconds == 7200
        job_id = started.json()["job_id"]
        assert client.post("/api/crawl-jobs/status", json={"job_id": job_id}).json()["results"]
        assert client.post("/api/crawl-jobs/list", json={}).json()["total_listed"] == 1
        assert client.post("/api/crawl-jobs/cancel", json={"job_id": job_id}).json()["status"] == "cancelled"
        assert client.post("/api/crawl-jobs/documents", json={"job_id": job_id}).json()["documents"]
        assert client.post("/api/crawl-jobs/page", json={"job_id": job_id}).status_code == 200
        assert client.post("/api/crawl-jobs/status", json={"job_id": str(uuid.uuid4())}).status_code == 404
        assert client.post("/api/crawl-jobs/start", json={"url": "ftp://x"}).status_code == 400
        for body in ({"url": "https://a.example/", "surprise": 1}, {"url": "https://a.example/", "limit": "5"}):
            assert client.post("/api/crawl-jobs/start", json=body).status_code == 422
        assert client.post("/api/crawl-jobs/list", json={}, headers={"Authorization": "Bearer no"}).status_code == 401
        assert set(server.CRAWL_TOOL_NAMES) <= set(client.get("/health").json()["tools"])
    assert (manager.resumed, manager.closed) == (1, 1)


def test_rest_without_manager_is_503(tmp_path):
    settings = settings_at(tmp_path)
    app = server.create_http_app(settings, CrawlerService(settings, fetcher=NoNetwork()))
    with TestClient(app, base_url="http://localhost", headers={"Authorization": "Bearer " + TOKEN}) as client:
        response = client.post("/api/crawl-jobs/list", json={})
        assert response.status_code == 503 and response.json()["code"] == "unavailable"


async def test_mcp_tools_schema_and_calls(tmp_path):
    from fastmcp import Client

    manager = FakeManager([doc(1)])
    service = CrawlerService(settings_at(tmp_path), fetcher=NoNetwork())
    async with Client(server.build_mcp_with_jobs(service, CrawlTools(manager))) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert len(tools) == 35 and set(tools) == set(server.TOOL_NAMES)
        assert {"interact_page", "manage_monitors", "deep_research"} <= tools.keys()
        extract = tools["extract_data"]
        assert "null" in extract.description and "missing" in extract.description
        assert extract.inputSchema["properties"]["urls"]["maxItems"] == 10
        job = await client.call_tool("extract_data", {"urls": ["https://a.example/"], "prompt": "가격",
                                                       "max_seconds": 0})
        assert job.data["job_id"] in manager.jobs
        start = tools["start_crawl"]
        assert "crawl_docs" in start.description and start.annotations.openWorldHint is True
        assert tools["crawl_status"].annotations.readOnlyHint is True
        assert start.inputSchema["properties"]["limit"]["anyOf"][0]["maximum"] == 100_000
        result = await client.call_tool("start_crawl", {"url": "https://a.example/", "limit": 100_000})
        assert result.data["job_id"] in manager.jobs
        with pytest.raises(Exception):
            await client.call_tool("start_crawl", {"url": "https://a.example/", "unknown": 1})
        with pytest.raises(Exception):
            await client.call_tool("crawl_status", {"job_id": result.data["job_id"], "limit": 101})
    assert (manager.resumed, manager.closed) == (1, 1)


async def test_failing_resume_does_not_break_startup_or_shutdown(tmp_path):
    from fastmcp import Client

    class Bad(FakeManager):
        async def resume_interrupted(self):
            raise OSError("jobs.db damaged")

    manager = Bad()
    service = CrawlerService(settings_at(tmp_path), fetcher=NoNetwork())
    async with Client(server.build_mcp_with_jobs(service, CrawlTools(manager))) as client:
        await asyncio.sleep(0.05)
        assert await client.list_tools()
    assert manager.closed == 1


def run_cli(monkeypatch, tmp_path, manager, *argv):
    monkeypatch.setattr(server, "build_manager", lambda settings, service: manager)
    monkeypatch.setattr(sys, "argv", ["local-crawler", "--project-dir", str(tmp_path), *argv])
    monkeypatch.setenv("CRAWLER_DB_PATH", str(tmp_path / "archive.db"))
    server.main()


def test_cli_start_wait_list_cancel_export(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    manager = FakeManager([doc(1)])
    run_cli(monkeypatch, tmp_path, manager, "crawl", "start", "https://a.example/", "--include", "^/a", "--limit", "7")
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "completed" and manager.requests[0].limit == 7 and manager.closed == 1
    assert manager.resumed == 0                              # a server may own the other jobs
    job_id = out["job_id"]
    (tmp_path / "urls.txt").write_text("\ufeffhttps://a.example/1\n\nhttps://a.example/2\n", encoding="utf-8")
    run_cli(monkeypatch, tmp_path, manager, "crawl", "start", "--urls-file", "urls.txt", "--no-wait")
    assert manager.requests[1].kind == "batch" and "서버" in json.loads(capsys.readouterr().out)["message"]
    run_cli(monkeypatch, tmp_path, manager, "crawl", "list")
    assert json.loads(capsys.readouterr().out)["jobs"]
    run_cli(monkeypatch, tmp_path, manager, "crawl", "status", job_id)
    assert json.loads(capsys.readouterr().out)["results"]
    run_cli(monkeypatch, tmp_path, manager, "crawl", "export", job_id, "--output", "pages")
    assert json.loads(capsys.readouterr().out)["pages"] == 1 and len(list((tmp_path / "pages").iterdir())) == 1
    run_cli(monkeypatch, tmp_path, manager, "crawl", "cancel", job_id)
    capsys.readouterr()
    with pytest.raises(SystemExit) as failed:
        run_cli(monkeypatch, tmp_path, manager, "crawl", "status", "nope")
    assert failed.value.code == 1 and "job_id" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        run_cli(monkeypatch, tmp_path, None, "crawl", "list")
    assert "사용할 수 없습니다" in capsys.readouterr().err


@pytest.mark.parametrize("argv,expected", [
    (["crawl", "start", "u"], ["crawl-job", "start", "u"]),
    (["--project-dir", "crawl", "crawl", "list"], ["--project-dir", "crawl", "crawl-job", "list"]),
    (["--project-dir=x", "crawl", "export", "i"], ["--project-dir=x", "crawl-job", "export", "i"]),
    (["crawl", "https://a.example/"], ["crawl", "https://a.example/"]),
    (["search", "crawl", "status"], ["search", "crawl", "status"]),
    (["crawl"], ["crawl"]),
])
def test_cli_keeps_the_old_crawl_command(argv, expected):
    assert server._crawl_job_argv(argv) == expected
