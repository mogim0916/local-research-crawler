"""Loopback chat-completions fixture, shared by the HTTP and official SDK checks."""
from __future__ import annotations

import json
import re
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

URL = "https://books.example/start"
SCHEMA = {"type": "object", "properties": {"name": {"type": "string"}}}
JSON = {"type": "json", "schema": SCHEMA}
QUESTION = {"type": "question", "question": "도시 이름은?"}
QUOTES = {"type": "highlights", "query": "도시"}


def html(name="서울", links=""):
    return (f'<!doctype html><html lang="ko"><head><title>도시 안내</title>'
            f'<script type="application/ld+json">{{"@type":"Product","name":"{name}"}}</script></head>'
            f'<body><nav>메뉴 전용 문구</nav><main><article><h1>도시 안내</h1><p>도시 {name}</p>'
            '<p hidden>숨긴내용</p><div style="display:none">보이지않음</div>'
            '<p class="paywall">회원전용글</p><p>' + '오늘 소개하는 지역의 특징과 교통을 알아봅시다. ' * 15
            + f'</p>{links}</article></main><footer>꼬리말</footer></body></html>')


class Replies:
    def __init__(self):
        self.requests = []
        self.mode = ""
        self.active = self.peak = 0
        self.lock = threading.Lock()

    def answer(self, request):
        desc = request["response_format"]["json_schema"]
        data = request["messages"][1]["content"]
        kind = desc["name"]
        with self.lock:
            self.requests.append((kind, data, request["messages"][0]["content"]))
            self.active += 1
            self.peak = max(self.active, self.peak)
        try:
            if self.mode == "hang" or "잠시대기" in data:
                time.sleep(30 if "잠시대기" in data else 3)
            if self.mode == "slow":
                time.sleep(0.15)
            if self.mode == "fail":
                return 403, {}
            match = re.search(r"^\[(\d+)\] .*?도시 ([^\s.]+)", data.replace("도시 안내", "안내"), re.M)
            at, name = match.groups() if match else (None, None)
            if kind.startswith("research_"):
                payload = json.loads(data)
                result = {
                    "research_plan": {"questions": ["도시 이름은?"], "queries": ["도시 안내"]},
                    "research_choose": {"rows": [1]},
                    "research_note": {"statements": [
                        {"question": 1, "text": line, "at": [mark]}
                        for mark, line in re.findall(r"^\[(\d+)\] (도시 \S+)$", payload.get("page", ""), re.M)
                    ], "follow": []},
                    "research_judge": {"checks": [dict(id=i, lacks="", ok=True) for i in payload.get("statements", {})]},
                    "research_review": {"answered": [1], "queries": [], "conflicts": []},
                    "research_write": {"sentences": [{"text": c["text"], "at": [c["id"]]}
                                                      for c in payload.get("claims", [])]},
                }[kind]
            elif kind == "schema":
                result = {"fields": [{"name": "name", "type": "string", "description": "도시", "columns": []}]}
            elif kind == "extract":
                result = {key: {"v": name if key == "name" else "근거없는말", "at": at}
                          for key in desc["schema"]["properties"]}
            elif kind == "quotes":
                result = {"lines": [at]}
            else:
                result = {"sentences": [{"text": name, "at": [at]}]}
            message = {"refusal": "no"} if self.mode == "refuse" else {"content": json.dumps(result)}
            return 200, {"choices": [{"message": message}], "usage": {"prompt_tokens": 20, "completion_tokens": 5}}
        finally:
            with self.lock:
                self.active -= 1


@contextmanager
def model_server():
    replies = Replies()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                return self.send_error(404)
            status, payload = replies.answer(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            try:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())
            except OSError:
                pass    # cancelled request

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as http:
        replies.url = f"http://127.0.0.1:{http.server_port}/v1"
        thread = threading.Thread(target=http.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield replies
        finally:
            http.shutdown()
            thread.join(2)


def synthetic_service(folder, model, *, enabled=True):
    import asyncio
    import httpx
    from local_crawler.config import Settings
    from local_crawler.network import SafeFetcher
    from local_crawler.service import CrawlerService

    settings = Settings(db_path=folder / "archive.db", document_root=folder,
                        bearer_token=getattr(model, "token", "x" * 40),
                        llm="on" if enabled else "off", llm_base_url=model.url, crawl_interval_ms=1)

    async def public(host, port):
        return ["93.184.216.34"]

    async def fetch(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        if getattr(model, "hold", "") == request.url.path:
            await asyncio.sleep(90)
        model.visits.append(request.url.path)
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"},
                              content=model.pages.get(request.url.path, html()).encode())

    fetcher = SafeFetcher(transport=httpx.MockTransport(fetch), resolver=public, interval=0)
    return CrawlerService(settings, fetcher=fetcher)


def agent_fixture(service, model):
    async def search(*args, **kwargs):
        return {"status": "ok", "results": [{"url": URL, "title": "도시 안내"}]}

    service.discovery.search = search
    model.hold = "/slow"
    model.pages["/start"] = "<html><main><h1>도시 안내</h1><p>도시 서울</p></main></html>"


if __name__ == "__main__":
    import os
    from pathlib import Path
    import sys

    import uvicorn
    from local_crawler import server
    from local_crawler.crawl_manager import create_manager

    assert Path(server.__file__).resolve().parent == Path(__file__).resolve().parents[1] / "src" / "local_crawler"
    with model_server() as model:
        model.token = os.environ["MCP_BEARER_TOKEN"]
        model.visits, model.pages = [], {"/second": html("東京")}
        service = synthetic_service(Path.cwd(), model)
        if "--pages" in sys.argv[2:]:
            from page_fixture import install_browser_fixture

            install_browser_fixture(service)
            for path, place in (("/east", "동쪽"), ("/west", "서쪽")):
                model.pages[path] = f"<html><main><h1>{place} 도서관</h1><p>" + "이번 주에는 매일 문을 엽니다. " * 30 + "</p></main></html>"
        manager = create_manager(service.settings, service)
        if "--agent" in sys.argv[2:]:
            agent_fixture(service, model)
        app = server.create_http_app(service.settings, service, manager=manager)
        uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
