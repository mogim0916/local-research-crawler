"""Bounded, cancellable investigation of public sources."""

from __future__ import annotations

import asyncio
import re
import time
from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import date

from . import research_steps as steps
from ._parser_workers import run_parser
from .agent_runs import check_question
from .discovery import normalize_domains
from .extraction_formats import OFF
from .model_provider import ModelBudget, ModelProblem, ModelProvider
from .research_pages import checked, host, passages, read, search, terms, web_url
from .structured_extract import check_schema

_PAGE_SECONDS = 25      # to read one page, and before that to wait for another page of the same site
_CHECK_SECONDS = 45     # for the model to find and check its statements


class _Investigation:
    def __init__(self, service, query, language, domains, schema, model, maximum, progress, seconds):
        self.service, self.query, self.language, self.domains = service, query, language, domains
        self.schema, self.model, self.progress = schema, model, progress
        self.today, self.start = date.today().isoformat(), time.monotonic()
        self.end = self.start + seconds
        self.deadline = self.end - (min(15, seconds / 6) if model else min(2, seconds / 6))
        self.slots, self.budget = asyncio.Semaphore(4), ModelBudget(maximum)
        self.questions, self.answered = {1: query}, set()
        self.claims, self.pages, self.extracted = {}, {}, {}
        self.conflicts, self.warnings, self.sentences, self.passages = [], [], [], []
        self.reading, self.seen, self.stopped, self.digests = set(), set(), set(), set()
        self.busy = {}
        self.failure = self.halt = self.pending = None
        self.last = self.searches = self.attempts = self.serial = 0

    @property
    def open(self):
        return {k: v for k, v in self.questions.items() if k not in self.answered}

    def remaining(self):
        return max(0., self.deadline - time.monotonic())

    def update(self, step):
        if self.progress is None:
            return
        if self.pending:
            self.pending.cancel()
        now = time.monotonic()
        if step != "done" and now < self.last + .25:
            self.pending = asyncio.get_running_loop().call_later(self.last + .25 - now, self.update, step)
            return
        self.last = now
        try:
            self.progress(dict(step=step, searches=self.searches, pages=self.attempts, claims=len(self.claims),
                               usd=self.budget.spent, seconds=round(now - self.start, 3), reading=sorted(self.reading)))
        except (Exception, asyncio.CancelledError):
            pass

    def available(self, url):
        return url not in self.seen and host(url) not in self.stopped

    async def ask(self, *, seconds, **kwargs):
        async with self.slots:
            if self.halt:
                raise ModelProblem("모델 호출을 중단했습니다.", code="model_budget")
            try:
                answer = await self.model.ask(seconds=min(seconds, self.remaining()), budget=self.budget, **kwargs)
            except ModelProblem as exc:
                if exc.error_code in {"model_budget", "budget_exhausted", "model_off"}:
                    self.halt = "model_failed" if exc.error_code == "model_off" else "budget"
                    self.warnings.append("모델 설정 또는 비용 한도에 따라 추가 호출을 중단했습니다.")
                raise
            if not isinstance(self.model, ModelProvider):
                self.budget.record(answer.usd, None)
                self.budget.input_tokens += answer.input_tokens
                self.budget.output_tokens += answer.output_tokens
            if answer.usd and not (answer.input_tokens or answer.output_tokens):
                self.warnings.append("사용량을 확인할 수 없는 호출은 예약 비용으로 계산했습니다.")
            self.model_name = answer.model
            return answer

    def problem(self, exc, initial=False):
        if initial and isinstance(exc, ModelProblem) and exc.error_code in {"model_budget", "model_off"}:
            raise exc
        self.failure = "model_failed"

    async def investigate(self, url):
        try:
            page = await read(self, url, _PAGE_SECONDS)
            if page and (digest := page.meta["content_sha256"]) not in self.digests:
                self.digests.add(digest)
                self.pages[page.meta["id"]] = page
                if self.model and not self.halt:
                    async with asyncio.timeout(min(self.remaining(), _CHECK_SECONDS)):
                        claims, links = await steps.judge(self, page)
                    for claim in claims:
                        self.serial += 1
                        key = f"C{self.serial}"
                        self.claims[key] = dict(id=key, **claim)
                    self.update("check")
                    return links
        except TimeoutError:
            self.warnings.append("한 페이지의 처리 시간이 길어 다음 자료를 확인합니다.")
            self.failure = "timeout"
        return {}

    async def collect(self, urls, only_urls, max_searches, max_pages):
        self.max_searches = max_searches
        initial = queries = await steps.plan(self) if self.model else [self.query[:200]]
        direct, pool, asked, idle = list(urls), {}, set(), 0
        while not self.halt:
            room = min(4, max_pages - self.attempts)
            if not room:
                return "page_limit"
            direct = [u for u in direct if self.available(u)]
            pool = {u: row for u, row in pool.items() if self.available(u)}
            if direct:
                batch, direct = direct[:room], direct[room:]
            else:
                remaining = max_searches - self.searches
                if not only_urls and remaining and (self.model or not urls):
                    fresh = {q.casefold(): q for q in queries if q.casefold() not in asked}
                    wanted = list(fresh.values())[:remaining]
                    asked.update(fresh)
                    if wanted:
                        found = await search(self, wanted)
                        if not self.model and not self.failure and len(found) < 5 and self.searches < max_searches:
                            again = " ".join(terms(self.query))[:200]
                            if again and again.casefold() not in asked:
                                found.update(await search(self, [again]))
                        pool = found | pool
                queries = []
                if not pool or self.halt:
                    return self.failure or ("search_limit" if not remaining and not only_urls else "no_progress")
                batch = (await steps.choose(self, pool) if self.model else list(pool))[:room]
            if self.halt:
                break
            before, pages = len(self.claims), len(self.pages)
            links = await asyncio.gather(*(self.investigate(u) for u in batch))
            direct[:0] = [u for u in batch if u in urls and self.available(u)]
            if not self.model or self.halt:
                continue
            if not only_urls:
                pool.update({k: v for more in links for k, v in more.items()})
            # A later read in this round may have changed an earlier capture.
            await self.recheck()
            queries = await steps.review(self)
            if queries is None:
                return "model_failed"
            if not self.open:
                return "answered"
            queries = queries or ([] if asked else initial)
            idle = 0 if len(self.claims) > before else idle + (len(self.pages) > pages)
            if idle >= 2:
                return "no_progress"
        return self.halt

    async def finish(self):
        if not self.model:
            self.passages = await run_parser(self.service._text_sem, passages, list(self.pages.values()), self.query)
        elif not self.halt:
            self.update("write")
            if self.claims:
                self.sentences = await steps.write(self)
            if self.schema is not None and not self.halt:
                await steps.extract(self)

    async def recheck(self, final=False):
        verified = set()
        quotes = defaultdict(list)
        evidence = [e for c in self.claims.values() for e in c["evidence"]]
        for q in evidence or self.passages:
            quotes[q["source_id"]].append(q)
        for key in self.extracted.keys() - quotes.keys():
            quotes[key].append(self.pages[key].quote(0, ""))

        async def verify(key):
            if await checked(self, self.pages[key], quotes[key]):
                verified.add(key)

        try:
            await asyncio.gather(*(verify(k) for k in quotes))
        finally:
            for k in (self.pages.keys() if final else quotes.keys()) - verified:
                self.pages.pop(k, None)
            self.claims = {k: c for k, c in self.claims.items() if c["evidence"][0]["source_id"] in verified}
            self.passages = [q for q in self.passages if q["source_id"] in verified]
            self.answered.intersection_update(c["question"] for c in self.claims.values())

    def result(self, reason):
        if self.open and reason == "answered":
            reason = "read_failed"
        sentences = [(t, ids) for t, ids in self.sentences if self.claims.keys() >= set(ids)]
        if not sentences:
            sentences = [(c["text"], [c["id"]]) for c in sorted(self.claims.values(), key=lambda c: c["question"])][:8]
        answer = []
        for text, ids in sentences:
            refs = dict.fromkeys(e["source_id"] for k in ids for e in self.claims[k]["evidence"])
            answer.append(text + " " + "".join(f"[{k}]" for k in refs))
        if not self.model:
            self.warnings.append("질문과 관련된 원문 구간입니다. 답이 되는지는 직접 확인해 주세요.")
        if reason == "timeout":
            self.warnings.append("제한 시간이 지나 확인을 마친 근거만 남겼습니다.")
        data, sources = steps.merged(self) if self.schema is not None else (None, None)
        status = "complete" if not self.open else "partial" if self.claims else "insufficient"
        budget = self.budget
        usage = dict(searches=self.searches, pages=self.attempts, model_requests=budget.requests,
                     input_tokens=budget.input_tokens, output_tokens=budget.output_tokens, usd=budget.spent,
                     seconds=round(time.monotonic() - self.start, 4), model=getattr(self, "model_name", ""))
        return dict(status=status if self.model else "evidence", stop_reason=reason, answer="\n".join(answer),
                    claims=list(self.claims.values()), sources=[p.meta for p in self.pages.values()],
                    passages=self.passages, questions=[dict(id=k, text=q, answered=k in self.answered)
                                                       for k, q in self.questions.items()],
                    conflicts=[c for c in self.conflicts if self.claims.keys() >= set(c["claims"])],
                    gaps=[f"확인하지 못한 질문: {q}" for q in self.open.values()] if self.model else [],
                    data=data, data_sources=sources, usage=usage, warnings=list(dict.fromkeys(self.warnings)),
                    semantic_truth_verified=False)

    async def run(self, *limits):
        self.update("plan")
        try:
            reason = "timeout"
            try:
                async with asyncio.timeout(self.remaining()):
                    reason = await self.collect(*limits)
            except TimeoutError:
                pass
            self.deadline = self.end - min(1, (self.end - self.start) / 20)
            try:
                async with asyncio.timeout(self.remaining()):
                    await self.finish()
            except TimeoutError:
                reason = "timeout"
            try:
                async with asyncio.timeout(self.end - time.monotonic()):
                    await self.recheck(final=True)
            except TimeoutError:
                reason = "timeout"
            result = self.result(self.halt or reason)
            self.update("done")
            return result
        finally:
            if self.pending:
                self.pending.cancel()


async def deep_research(service, query: str, *, urls: list[str] | None = None, only_urls: bool = False,
                        domains: list[str] | None = None, language: str | None = None, schema: Mapping | None = None,
                        max_searches: int = 6, max_pages: int = 10, timeout_seconds: float = 180,
                        use_model: bool = False, max_usd: float = 0.10,
                        progress: Callable[[dict], None] | None = None) -> dict:
    check_question(query, getattr(service, "settings", None))
    if language is not None and (type(language) is not str or not re.fullmatch(r"[a-z]{2,3}(-[A-Za-z]{2})?", language)):
        raise ValueError("언어 힌트는 ko, en, en-US처럼 입력해 주세요.")
    try:
        if domains is not None and (type(domains) is not list or len(domains) > 10
                                    or any(type(d) is not str or len(d) > 254 for d in domains)):
            raise ValueError
        domains = normalize_domains(domains)
    except ValueError:
        raise ValueError("도메인은 주소 경로 없이 최대 10개까지 목록으로 입력해 주세요.") from None
    if (urls is not None or only_urls) and (type(urls) is not list or not 1 <= len(urls) <= 20):
        raise ValueError("공개 웹페이지 주소를 1~20개 목록으로 입력해 주세요.")
    direct = list(dict.fromkeys(web_url(u, domains) for u in urls or []))
    for name, value, low, high in (("검색 횟수", max_searches, 0, 12), ("읽기 횟수", max_pages, 1, 24)):
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{name} 한도는 {low}~{high} 사이의 정수로 입력해 주세요.")
    if type(timeout_seconds) not in (int, float) or not 10 <= timeout_seconds <= 600:
        raise ValueError("제한 시간은 10~600초로 입력해 주세요.")
    if type(max_usd) not in (int, float) or not 0 <= max_usd <= 5:
        raise ValueError("모델 비용 한도는 0~5달러로 입력해 주세요.")
    if type(use_model) is not bool or type(only_urls) is not bool:
        raise ValueError("모델 사용 여부와 지정 주소만 읽을지는 참 또는 거짓으로 입력해 주세요.")
    if progress is not None and not callable(progress):
        raise ValueError("진행 상황을 받을 함수를 지정해 주세요.")
    if schema is not None:
        if not use_model or not isinstance(schema, Mapping):
            raise ValueError("스키마는 모델 사용을 켜고 JSON 객체로 지정해 주세요.")
        check_schema(schema)
    model = service.extraction_model if use_model else None
    if use_model and model is None:
        raise ModelProblem(OFF, code="model_off")
    if isinstance(model, ModelProvider) and (problem := model._obstacle()):
        raise problem
    run = _Investigation(service, query, language, domains, schema, model, max_usd, progress, timeout_seconds)
    return await run.run(direct, only_urls, max_searches, max_pages)
