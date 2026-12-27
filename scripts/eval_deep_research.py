"""고정한 합성 자료에서 심층 조사 답변과 출처를 독립적으로 검사합니다."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import socket
import tempfile
import time
from contextlib import ExitStack, asynccontextmanager, contextmanager
from html import escape
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx

from local_crawler.config import Settings
from local_crawler.model_provider import ModelAnswer
from local_crawler.network import SafeFetcher
from local_crawler.service import CrawlerService

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "docs" / "benchmarks" / "deep-research-v1.json"
VERSION = "deep-research-v1"
SHA256 = "c524e4186fac4e902d8c8903f3f9da87a0bf34527a9741165f148b9f087067e3"
PUBLIC_IP = "93.184.216.34"
LIMITS = dict(max_searches=3, max_pages=6, timeout_seconds=90, max_usd=0.0)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def in_domains(url, domains):
    host = urlsplit(url).hostname
    return not domains or any(host == d or host.endswith("." + d) for d in domains)


def load_tasks(path=DATASET):
    text = path.read_text(encoding="utf-8")
    if digest(text) != SHA256:
        raise ValueError("평가 자료의 SHA-256이 고정한 버전과 다릅니다.")
    data = json.loads(text)
    tasks = data["tasks"]
    ids = [f"{lang}-{i:02d}" for lang in ("ko", "en") for i in range(1, 21)]
    if data["version"] != VERSION or [t["id"] for t in tasks] != ids:
        raise ValueError("평가 자료의 버전이나 문항 구성이 잘못되었습니다.")
    for task in tasks:
        bodies = {p["url"]: p["body"] for p in task["pages"] if "body" in p}
        for fact in task["facts"]:
            if bodies.get(fact["url"], "").count(fact["evidence"]) != 1:
                raise ValueError(f"{task['id']}의 근거가 공개 본문과 일치하지 않습니다.")
    return tasks


def terms(query):
    words = set(re.findall(r"[a-z0-9]+|[가-힣]+", query.lower()))
    # Adjacent syllables survive changes in Korean particles.
    return {w for w in words if len(w) >= 2} | {
        w[i:i + 2] for w in words if "가" <= w[0] <= "힣" for i in range(len(w) - 1)
    }


class OfflineSearch:
    def __init__(self, task):
        self.calls = 0
        self.model_requested = False
        self.original = terms(task["query"])
        self.hits = [{k: p[k] for k in ("url", "title", "snippet")} for p in task["pages"]]

    async def search(self, query, limit=10, domains=None, category="all", *, language=None,
                     deadline=None, allow_model=False, queries=None, context=None):
        self.calls += 1
        if allow_model is not False:
            self.model_requested = True
            raise ValueError("평가에서는 모델 검색을 사용할 수 없습니다.")
        if self.calls > LIMITS["max_searches"] or (deadline is not None and time.monotonic() >= deadline):
            return {"status": "no_results", "results": []}
        tokens = terms(" ".join([query, *(queries or [])]))
        ranked = []
        for hit in self.hits:
            if not in_domains(hit["url"], domains):
                continue
            score = 2 * len(tokens & terms(hit["title"])) + len(tokens & terms(hit["snippet"]))
            if score or tokens & self.original:
                ranked.append((score, hit))
        ranked.sort(key=lambda pair: -pair[0])
        results = [dict(hit) for _, hit in ranked[:max(0, limit)]]
        return {"status": "ok" if results else "no_results", "results": results}


class OfflineWeb:
    def __init__(self, task):
        self.pages = {p["url"]: p for p in task["pages"]}
        self.hosts = {urlsplit(u).hostname for u in self.pages}
        self.language = task["language"]
        self.robots = set()
        self.served = set()
        self.requests = 0
        self.violations = 0
        self.search = OfflineSearch(task)

    async def resolve(self, host, port):
        if host not in self.hosts or port != 443:
            return []
        return [PUBLIC_IP]

    def respond(self, request):
        host = request.headers.get("host")
        if host not in self.hosts or request.url.host != PUBLIC_IP or request.method != "GET":
            return httpx.Response(403)
        url = str(request.url.copy_with(host=host))
        if request.url.path == "/robots.txt":
            self.robots.add(host)
            rules = ["User-agent: *"]
            for address, page in self.pages.items():
                if page.get("blocked") and urlsplit(address).hostname == host:
                    rules.append("Disallow: " + urlsplit(address).path)
            return httpx.Response(200, text="\n".join(rules) + "\n")
        self.requests += 1
        page = self.pages.get(url)
        if not page:
            return httpx.Response(404)
        if host not in self.robots or page.get("blocked"):
            self.violations += 1
            return httpx.Response(403)
        if self.requests > LIMITS["max_pages"]:
            return httpx.Response(429)
        self.served.add(url)
        if url.endswith(".txt"):
            return httpx.Response(200, text=page["body"])
        return httpx.Response(200, html=(
            f'<!doctype html><html lang="{self.language}"><head><meta charset="utf-8">'
            f'<title>{escape(page["title"])}</title></head><body><main><article>'
            f'<p>{escape(page["body"])}</p></article></main></body></html>'
        ))


@contextmanager
def offline_only(web):
    # MockTransport needs neither a socket nor the system resolver.
    def deny(*args, **kwargs):
        web.violations += 1
        raise RuntimeError("오프라인 평가 중 네트워크 접근을 차단했습니다.")

    with ExitStack() as patches:
        for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr",
                     "getnameinfo", "getfqdn", "create_connection"):
            patches.enter_context(patch.object(socket, name, deny))
        for name in ("__init__", "connect", "connect_ex", "sendto"):
            patches.enter_context(patch.object(socket.socket, name, deny))
        yield


@asynccontextmanager
async def case_service(task):
    web = OfflineWeb(task)
    scratch = ROOT / "tmp"
    scratch.mkdir(exist_ok=True)
    with offline_only(web), tempfile.TemporaryDirectory(prefix="research-", dir=scratch) as work:
        settings = Settings(
            db_path=Path(work) / "archive.db", document_root=Path(work) / "documents",
            browser_mode="off", keep_originals="off", decisions_api="off",
            ddgs_search="off", openai_web_search="off", llm="off",
        )
        fetcher = SafeFetcher(transport=httpx.MockTransport(web.respond), resolver=web.resolve, interval=0)
        service = CrawlerService(settings, fetcher=fetcher, allow_local_files=False)
        service.discovery = web.search
        try:
            yield service, web
        finally:
            await service.aclose()


async def invoke(service, query, **options):
    from local_crawler.deep_research import deep_research

    return await deep_research(service, query, **options)


def eligible(view, url):
    return (
        view.get("url") == url and view.get("final_url", url) == url
        and view.get("quote_eligible", True) is True and not view.get("quote_omission_reason")
        and view.get("body_usable", True) is True
    )


def public_reads(service, web):
    reads = {}
    for url in sorted(web.served):
        try:
            view = service.read_archive(url, max_chars=40000)
        except ValueError:
            continue
        body = web.pages[url]["body"]
        if (eligible(view, url) and view["markdown"] == body and not view["truncated"]
                and view["content_sha256"] == digest(body)):
            reads[url] = view
    return reads


def check_source(source, page, view, service):
    url, body = page["url"], page["body"]
    quote = source.get("quote")
    if not isinstance(quote, str) or not quote.strip():
        return "빈 인용문"
    if source.get("title") not in (page["title"], view["title"]):
        return "제목 불일치"
    bounds = source.get("char_range")
    if not (isinstance(bounds, list) and len(bounds) == 2 and all(type(n) is int for n in bounds)):
        return "잘못된 글자 범위"
    start, end = bounds
    if not (0 <= start < end <= len(body) and body[start:end] == quote):
        return "원문 범위와 인용문 불일치"
    sha = digest(body)
    if source.get("content_sha256") != sha:
        return "본문 해시 불일치"
    hint = source.get("read_archive_hint")
    if (not isinstance(hint, dict) or set(hint) != {"url", "offset", "max_chars", "expected_content_sha256"}
            or hint["url"] != url or hint["expected_content_sha256"] != sha
            or type(hint["offset"]) is not int or hint["offset"] != start
            or type(hint["max_chars"]) is not int or not max(100, len(quote)) <= hint["max_chars"] <= 40000):
        return "잘못된 재생 정보"
    try:
        replay = service.read_archive(**hint)
    except ValueError:
        return "보관함 재생 실패"
    if (not eligible(replay, url) or replay["content_sha256"] != sha or replay["offset"] != start
            or replay["markdown"][:end - start] != quote):
        return "보관함 재생 불일치"
    # The fixtures are single paragraphs. A cut through a qualification can reverse a statement.
    if ((start and body[max(0, start - 2):start] != ". ")
            or not quote.endswith(".") or (end < len(body) and body[end] != " ")):
        return "잘린 문장"
    return None


class CopyLines:
    """Deterministic stand-in. Its only input is what the model would have received."""

    async def ask(self, *, purpose, data, **options):
        payload = json.loads(data)
        if purpose == "research_plan":
            reply = {"questions": [payload["query"]], "queries": [payload["query"]]}
        elif purpose == "research_choose":
            reply = {"rows": list(map(int, payload["rows"]))[:4]}
        elif purpose == "research_note":
            question = terms(payload["questions"]["1"])
            lines = re.findall(r"^\[(\d+)\] (.+)$", payload["page"], re.M)
            scored = [(len(terms(t) & question), i, t) for i, t in lines]
            best = max((n for n, _, _ in scored), default=0)
            reply = {"statements": [dict(question=1, text=t, at=[i]) for n, i, t in scored if n and n == best][:6],
                     "follow": []}
        elif purpose == "research_judge":
            reply = {"checks": [dict(id=i, lacks="", ok=True) for i in payload["statements"]]}
        elif purpose == "research_review":
            reply = {"answered": [1] if payload["claims"] else [], "queries": [], "conflicts": []}
        elif purpose == "research_write":
            reply = {"sentences": [dict(text=c["text"], at=[c["id"]]) for c in payload["claims"][:8]]}
        else:
            raise ValueError("알 수 없는 호출입니다.")
        return ModelAnswer(reply, "offline", 0, 0, 0, 0.)

    async def aclose(self):
        pass


def score(task, result, service, web, model):
    reads = public_reads(service, web)
    sources, issues, valid, covered = {}, [], set(), set()
    unread = matched = count = 0
    usage = result["usage"]
    if (not all(type(usage[k]) is int and usage[k] >= 0 for k in ("pages", "searches", "model_requests"))
            or not web.search.calls <= usage["searches"] <= LIMITS["max_searches"]
            or not web.requests <= usage["pages"] <= LIMITS["max_pages"] or usage["usd"]
            or bool(usage["model_requests"]) != model or not 0 <= usage["seconds"] <= LIMITS["timeout_seconds"]):
        issues.append("사용량 불일치 또는 한도 초과")
    if web.violations or web.search.model_requested:
        issues.append("오프라인 또는 접근 규칙 위반")
    if (model and (result["status"] not in ("complete", "partial", "insufficient") or result["passages"])
            or not model and (result["status"] != "evidence" or result["claims"] or result["answer"])):
        issues.append("응답 형식 오류")
    for s in result["sources"]:
        url, key = s["url"], s["id"]
        if not re.fullmatch(r"S[1-9]\d*", key) or key in sources:
            issues.append("잘못된 출처 번호")
        elif url not in reads or url not in task.get("urls", web.pages) or not in_domains(url, task.get("domains")):
            unread += 1
        else:
            sources[key] = s
    groups = result["claims"] if model else [dict(evidence=result["passages"])]
    lines, seen = [], set()
    for claim in groups:
        if model and not claim["evidence"]:
            issues.append("근거 없는 주장")
        tags = {}
        for quote in claim["evidence"]:
            count += 1
            key = quote["source_id"]
            if key not in sources:
                unread += 1
                continue
            src = sources[key]
            url = src["url"]
            if set(quote) != {"source_id", "quote", "char_range", "read_archive_hint"} or src.keys() & quote.keys():
                issues.append("인용 형식 오류")
                continue
            if issue := check_source(quote | src, web.pages[url], reads[url], service):
                issues.append(issue)
                continue
            if model and claim["text"] != quote["quote"]:
                issues.append("복사한 주장과 원문 불일치")
                continue
            span = (key, *quote["char_range"])
            if span in seen:
                issues.append("같은 근거 반복")
                continue
            seen.add(span)
            valid.add(key)
            tags[key] = None
            found = {f["name"] for f in task["facts"] if url == f["url"] and f["evidence"] in quote["quote"]}
            covered.update(found)
            matched += bool(found)
        if model:
            lines.append(claim["text"] + " " + "".join(f"[{k}]" for k in tags))
    unread += sum(k not in sources for k in re.findall(r"\[([^\[\]\n]*)\]", result["answer"]))
    if valid != sources.keys() or result["answer"] != "\n".join(lines):
        issues.append("출처·인용·답변 불일치")
    return dict(status=result["status"], stop_reason=result["stop_reason"], usage=usage, read_urls=list(reads),
                facts_found=len(covered), missing_facts=[f["name"] for f in task["facts"] if f["name"] not in covered],
                passages=count, passages_with_fact=matched, claims=len(lines), unread_citations=unread, issues=issues)


async def run_case(task, provider=invoke, model=False):
    row = dict(id=task["id"], language=task["language"], direct="urls" in task, facts=len(task["facts"]),
               error=None, issues=[], unread_citations=None)
    web = None
    try:
        async with case_service(task) as (service, web):
            if model:
                service.extraction_model = CopyLines()
            async with asyncio.timeout(LIMITS["timeout_seconds"]):
                result = await provider(service, task["query"], language=task["language"], urls=task.get("urls"),
                                        only_urls="urls" in task, domains=task.get("domains"), use_model=model, **LIMITS)
            row.update(score(task, result, service, web, model))
    except Exception as exc:
        row["error"] = type(exc).__name__
    if web:
        row["observed"] = dict(searches=web.search.calls, page_requests=web.requests, served_urls=sorted(web.served),
                               violations=web.violations, model_requested=web.search.model_requested)
    return row


def summarize(rows):
    totals = {key: sum(r.get(key) or 0 for r in rows)
              for key in ("facts", "facts_found", "passages", "passages_with_fact", "claims", "unread_citations")}
    return dict(tasks=len(rows), **totals, tasks_with_fact=sum(bool(r.get("facts_found")) for r in rows),
                tasks_with_claim=sum(bool(r.get("claims")) for r in rows),
                requests=sum(r.get("observed", {}).get("page_requests", 0) for r in rows),
                archived=sum(len(r.get("read_urls", [])) for r in rows),
                unscored=sum(r["unread_citations"] is None for r in rows),
                errors=sum(bool(r["error"]) for r in rows), issues=sum(bool(r["issues"]) for r in rows))


async def run_benchmark(mode="both"):
    report = dict(version=VERSION, sha256=SHA256, offline=True, limits=LIMITS)
    for name in ("evidence", "model") if mode == "both" else (mode,):
        rows = [await run_case(t, model=name == "model") for t in load_tasks()]
        report[name] = dict(summary=summarize(rows), direct=summarize([r for r in rows if r["direct"]]), cases=rows)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mode", choices=("evidence", "model", "both"), default="both")
    args = parser.parse_args(argv)
    if args.output.resolve() == DATASET.resolve():
        parser.error("평가 자료를 결과 파일로 쓸 수 없습니다.")
    os.environ.pop("OPENAI_API_KEY", None)
    report = asyncio.run(run_benchmark(args.mode))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    failed = False
    for name in ("evidence", "model"):
        if name in report:
            stats = report[name]["summary"]
            print(name, stats)
            failed |= bool(stats["unscored"] or stats["issues"] or stats["unread_citations"])
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
