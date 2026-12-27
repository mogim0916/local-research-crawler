"""SQLite ownership, cancellation and non-replay against a synthetic investigation."""
import asyncio
from contextlib import aclosing
import sqlite3
import subprocess
import sys
import time

import pytest

from local_crawler.agent_runs import AgentRuns
from local_crawler.config import Settings
from local_crawler.service import CrawlerService


class Investigator:
    def __init__(self):
        self.calls = []
        self.done = []
        self.go = asyncio.Event()

    async def deep_research(self, query, *, progress):
        self.calls.append(query)
        progress({"step": "read", "pages": 3})
        try:
            await self.go.wait()
            return {"status": "evidence", "answer": "", "passages": [query]}
        finally:
            self.done.append(query)


async def until(predicate):
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.02)


async def test_global_queue_no_double_spend_and_cancel_while_waiting(tmp_path):
    service, path = Investigator(), tmp_path / "runs.db"
    async with aclosing(AgentRuns(service, path)) as first, aclosing(AgentRuns(service, path)) as second:
        rows = [owner.start("research", {"query": str(i)}) for i, owner in enumerate([first, second] * 2)]
        await until(lambda: len(service.calls) >= 3)
        assert sorted(service.calls) == ["0", "1", "2"]
        assert second.get(rows[0].id).progress == {"step": "read", "pages": 3}
        assert (await second.wait(rows[-1].id, 0.01)).status == "processing"
        assert first.cancel(rows[1].id).status == "cancelled"
        await until(lambda: "3" in service.calls and "1" in service.done)
        assert len(service.calls) == 4
        more = [first.start("research", {"query": str(j)}) for j in range(4, 204)]
        with pytest.raises(ValueError, match="200"):
            second.start("research", {"query": "가득 참"})
        second.cancel(more[-1].id)
        # Close the queue owner first, before another owner frees a slot.
        await first.aclose()
    assert sorted(service.done) == ["0", "1", "2", "3"]


def child(path, key):
    code = """
import asyncio, os, sys
from local_crawler.agent_runs import AgentRuns
class Owner:
    async def deep_research(self, query, progress):
        progress({"step": "read"})
        os._exit(13)
async def main():
    runs = AgentRuns(Owner(), sys.argv[1])
    if sys.argv[2]:
        assert runs.cancel(sys.argv[2]).status == "cancelled"
        await runs.aclose()
    else:
        key = runs.start("research", {"query":"조사"}).id
        print(key, flush=True)
        await runs.wait(key, 30)
asyncio.run(main())
"""
    return subprocess.run([sys.executable, "-c", code, str(path), key], capture_output=True, timeout=100)


async def test_other_process_cancels_owner_and_crash_expires_once(tmp_path):
    service, path = Investigator(), tmp_path / "runs.db"
    async with aclosing(AgentRuns(service, path)) as runs:
        key = runs.start("agent", {"query": "도시"}).id
        await until(lambda: service.calls)
        stopped = await asyncio.to_thread(child, path, key)
        assert stopped.returncode == 0, stopped.stderr
        await until(lambda: service.done)
        assert runs.get(key).status == "cancelled"
        crashed = await asyncio.to_thread(child, path, "")
        assert crashed.returncode == 13, crashed.stderr
        dead = crashed.stdout.decode().strip()
        assert runs.get(dead).progress["step"] == "read"
        with sqlite3.connect(path) as db:
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            db.execute("UPDATE runs SET updated=? WHERE id=?", (time.time() - 61, dead))
        db.close()
        row = runs.get(dead)
        assert row.status == "failed" and row.error == "프로그램이 종료되어 조사가 중단되었습니다. 다시 시작해 주세요."
        assert service.calls == ["도시"]


async def test_restart_expiry_and_disconnected_waiter(tmp_path):
    service, path = Investigator(), tmp_path / "runs.db"
    async with aclosing(AgentRuns(service, path)) as runs:
        key = runs.start("research", {"query": "서울 北京 🌷"}).id
        waiting = asyncio.create_task(runs.wait(key, 45))
        await until(lambda: service.calls)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert not service.done
        service.go.set()
        row = await runs.wait(key, 5)
        assert row.status == "completed"
    async with aclosing(AgentRuns(service, path)) as reader:
        assert reader.get(key) == row and len(service.calls) == 1
        with sqlite3.connect(path) as db:
            db.execute("UPDATE runs SET expires=0")
        db.close()
        assert reader.get(key) is None and not reader.list()
        assert await reader.wait("bad id", 50) is None


async def test_service_shutdown_and_no_credentials_on_disk(tmp_path):
    fake = Investigator()
    service = CrawlerService(Settings(db_path=tmp_path / "archive.db", bearer_token="private-value-" * 3))
    service.deep_research = fake.deep_research
    path = service.settings.crawl_jobs_path.with_name("agent_runs.db")
    async with aclosing(service):
        runs = service.agent_runs
        value = "a1b2c3d4" * 3
        for question in ("https://user:pw@reports.example", f"https://reports.example/?api_key={value}",
                         f"Authorization: Bearer {value}", f"API_KEY={value}", f'"password": "{value}"', "sk-" + value,
                         service.settings.bearer_token, "文" * 100000):
            with pytest.raises(ValueError):
                runs.start("research", {"query": question})
        assert not runs.list()
        key = runs.start("research", {"query": "읽기"}).id
        await until(lambda: fake.calls)
    assert fake.done == ["읽기"]
    async with aclosing(AgentRuns(fake, path)) as reader:
        assert reader.get(key).status == "cancelled"


async def test_direct_and_saved_questions_have_one_credential_check(tmp_path):
    from local_crawler.deep_research import deep_research

    fake = Investigator()
    fake.settings = Settings(db_path=tmp_path / "archive.db", brave_search_api_key="local-only-key")
    token = "Abc0DEfg" * 3
    async with aclosing(AgentRuns(fake, tmp_path / "runs.db")) as runs:
        for query in (f"Authorization: Bearer {token}", f'{{"api_key":"{token}"}}', f"token={token}",
                      "-----BEGIN RSA PRIVATE KEY-----\nabcdef\n-----END RSA PRIVATE KEY-----",
                      "sk-test-secret-123456", "https://a:b@site.example/", "https://host.example/?access_token=x",
                      "local-only-key", "local%2Donly%2Dkey"):
            with pytest.raises(ValueError, match="인증값") as direct:
                await deep_research(fake, query)
            with pytest.raises(ValueError) as saved:
                runs.start("research", {"query": query})
            assert str(direct.value) == str(saved.value) and query not in str(saved.value)
        assert not runs.list() and not fake.calls


async def test_questions_and_answers_about_keys_are_ordinary_text(tmp_path):
    fake = Investigator()

    async def answer(query, *, progress):
        return {"answer": "Send `Authorization: Bearer YOUR_KEY` [S1].", "passages": [
            "curl https://api.example/v1?api_key=a1b2c3d4e5f6a1b2c3d4e5f6 -H 'Cookie: session=a1b2c3d4e5f6a1b2c3d4e5f6'"]}

    fake.deep_research = answer
    async with aclosing(AgentRuns(fake, tmp_path / "runs.db")) as runs:
        for query in ("What does Authorization: Bearer mean?", "token = 무엇인가요?", "API_KEY=your-key 설정 방법",
                      "Cookie: SameSite=Lax 의미"):
            run = await runs.wait(runs.start("research", {"query": query}).id, 5)
            assert run.status == "completed" and "YOUR_KEY" in run.answer["answer"] and run.answer["passages"]


async def test_an_investigation_goes_on_after_the_computer_has_slept(tmp_path):
    service, path = Investigator(), tmp_path / "runs.db"
    async with aclosing(AgentRuns(service, path)) as runs:
        key = runs.start("research", {"query": "도시"}).id
        await until(lambda: service.calls)
        with sqlite3.connect(path) as db:
            db.execute("UPDATE runs SET updated=updated-3600")
        db.close()
        assert runs.get(key).status == "processing"
        service.go.set()
        assert (await runs.wait(key, 5)).status == "completed"


async def test_reject_sensitive_progress_results_and_errors(tmp_path):
    secret = "synthetic-secret-long-enough"
    fake = Investigator()
    fake.settings = Settings(db_path=tmp_path / "archive.db", brave_search_api_key=secret)

    async def unsafe(query, *, progress):
        progress({"step": "search"})
        progress({"reading": [secret]})
        if query == "결과":
            return {"answer": secret}
        raise ValueError(secret)

    fake.deep_research = unsafe
    async with aclosing(AgentRuns(fake, tmp_path / "runs.db")) as runs:
        for query in ("결과", "오류"):
            key = runs.start("research", {"query": query}).id
            result = await runs.wait(key, 5)
            assert result.status == "failed" and result.progress == {"step": "search"}
            assert secret not in str(result) and result.answer is None


async def test_cancellation_wins_over_late_return(tmp_path):
    fake = Investigator()
    ready = asyncio.Event()

    async def late_answer(**kwargs):
        ready.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            return {"answer": "늦은 결과"}

    fake.deep_research = late_answer
    async with aclosing(AgentRuns(fake, tmp_path / "runs.db")) as runs:
        key = runs.start("agent", {"query": "취소"}).id
        await asyncio.wait_for(ready.wait(), 5)
        runs.cancel(key)
        await asyncio.sleep(0.1)
        result = runs.get(key)
        assert result.status == "cancelled" and result.answer is None
