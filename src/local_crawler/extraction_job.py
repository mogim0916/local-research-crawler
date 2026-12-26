"""A single schema and a single checked answer for an ordered set of pages."""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict, dataclass, replace

from .checked_values import total_usage
from .crawl_contract import MAX_RESULT_BYTES, CrawlRequest, JobRecord, JobStore, ReadOptions
from .extraction_formats import BUDGET_NOTICE, OFF, Format, JobBudget, missing_notice, parse_format, prompt_text, sources
from .model_provider import ModelProblem
from .structured_extract import Evidence, Extraction, Missing, merge_pages, plan_schema

MAX_EXTRACT_PAGES = 100


def extract_request(urls, *, schema=None, prompt="", system_prompt="", show_sources=False, external=False,
                    options=None, read=ReadOptions(), partial=False, ttl_seconds=86400) -> CrawlRequest:
    fmt = parse_format("json", {"schema": schema, "prompt": prompt})
    instructions = prompt_text(system_prompt, "systemPrompt")
    if not 1 <= len(urls) <= MAX_EXTRACT_PAGES:
        raise ValueError(f"추출할 주소를 1~{MAX_EXTRACT_PAGES}개 넣어 주세요.")
    roots = [url[:-1] for url in urls if url.endswith("/*")]
    targets = tuple(url[:-1] if url.endswith("/*") else url for url in urls)
    return CrawlRequest(
        kind="extract", urls=targets, limit=MAX_EXTRACT_PAGES, sitemap="skip", deduplicate_similar=False,
        allow_external_links=external, read=replace(read, keep_tree=True), ttl_seconds=ttl_seconds,
        extra={"scrapeOptions": options or {}, "roots": roots, "schema": fmt.schema,
               "prompt": fmt.prompt, "systemPrompt": instructions, "showSources": show_sources, "partial": partial})


@dataclass(frozen=True)
class _Located(Evidence):
    # The merger rewrites pointers as it joins lists. Carry the URL along with the winning evidence.
    url: str


class ExtractJob:
    def __init__(self, record: JobRecord, budget: JobBudget, store: JobStore):
        self.job_id = record.id
        self.store = store
        self.budget = budget
        self.model = budget.model
        self.options = record.request["extra"]
        self.plan = dict(record.extraction)
        self.schema = self.options["schema"] or self.plan.get("schema")
        self.lock = asyncio.Lock()

    async def _fields(self, source, deadline):
        async with self.lock:
            if self.schema is None and not self.plan:
                try:
                    schema, usage = await plan_schema(
                        self.model, source, prompt=self.options["prompt"], instructions=self.options["systemPrompt"],
                        seconds=deadline - time.monotonic())
                    self.plan = {"schema": schema, "usage": usage}
                    self.schema = schema
                except (ValueError, TimeoutError) as exc:
                    self.plan = {"error": str(exc) or "스키마를 정할 시간이 부족했습니다."}
                    raise
                finally:
                    if self.plan and not self.store.save_extraction(self.job_id, self.plan):
                        raise asyncio.CancelledError
        if self.schema is None:
            raise ModelProblem(self.plan["error"])

    async def add(self, doc, page, deadline):
        if self.budget.exhausted:
            return
        fmt = Format("json", self.options["prompt"], self.schema)
        try:
            async with asyncio.timeout(deadline - time.monotonic()):
                source = (await asyncio.to_thread(sources, page, self.options["scrapeOptions"], (fmt,)))["json"]
                if self.schema is None:
                    if self.model is None:
                        raise ModelProblem(OFF, code="model_off")
                    await self._fields(source, deadline)
                    fmt = replace(fmt, schema=self.schema)
                result = await fmt.run(self.model, source, seconds=deadline - time.monotonic(),
                                       instructions=self.options["systemPrompt"])
            doc["extraction"] = asdict(result)
        except TimeoutError:
            doc["warning"] = "모델이 정해진 시간 안에 답하지 않았습니다."
        except ValueError as exc:
            doc["warning"] = str(exc)

    def finish(self) -> str | None:
        """Run off the scheduler. The committed page answers are enough to repeat this after a crash."""
        record = self.store.get(self.job_id)
        if not record or record.status not in ("scraping", "paused"):
            return None
        if "answer" in record.extraction:
            return record.extraction.get("error")
        rows, warnings = [], []
        if record.counts.failed:
            warnings.append(f"페이지 {record.counts.failed}개를 읽지 못했습니다.")
        if self.budget.exhausted:
            warnings.append(BUDGET_NOTICE)
        after, remaining = 0, MAX_RESULT_BYTES
        while after is not None:
            batch = self.store.results(self.job_id, after=after, limit=MAX_EXTRACT_PAGES)
            for doc in batch.documents:
                if doc.get("warning"):
                    warnings.append(doc["warning"][:500])
                item = doc.get("extraction")
                if item is None:
                    continue
                remaining -= len(json.dumps(item, ensure_ascii=False).encode("utf-8"))
                if remaining < 0:
                    return "합칠 추출 결과가 저장 한도를 넘었습니다. 주소나 필드를 줄여 주세요."
                url = doc["url"]
                result = Extraction(item["data"], tuple(_Located(**e, url=url) for e in item["evidence"]),
                                    tuple(Missing(**m) for m in item["missing"]), tuple(item["warnings"]), item["usage"])
                rows.append((doc["order"], url, result))
            after = batch.next_after
        error = None
        if self.model is None:
            warnings.append(OFF)
        if self.schema is not None:
            merged = merge_pages(self.schema, [(u, r) for _, u, r in sorted(rows)])
            answer = asdict(merged)
            warnings.extend(merged.warnings)
            if merged.missing:
                warnings.append(missing_notice(merged.missing))
        else:
            answer = {"data": {}, "evidence": [], "missing": [], "usage": {}}
        if not rows and not (self.options["partial"] and self.model is None):
            error = self.plan.get("error") or next(iter(warnings), "답을 얻은 페이지가 없습니다.")
        if self.model is None and not self.options["partial"] and (answer["missing"] or not answer["evidence"]):
            error = OFF
        answer["usage"] = total_usage([self.plan.get("usage", {}), answer["usage"]])
        answer["warnings"] = list(dict.fromkeys(warnings))
        self.store.save_extraction(self.job_id, {"answer": answer, "error": error})
        return error


def client_answer(job: JobRecord) -> dict:
    answer = job.extraction.get("answer", {})
    usage = answer.get("usage", {})
    result = {"tokensUsed": usage.get("input_tokens", 0) + usage.get("output_tokens", 0), "creditsUsed": 0}
    if job.error:
        result["error"] = job.error
    if answer.get("warnings"):
        result["warnings"] = answer["warnings"]
        result["warning"] = "; ".join(answer["warnings"])
    if job.status == "completed":
        result["data"] = answer["data"]
        if job.request["extra"]["showSources"]:
            result["sources"] = {e["path"]: [e["url"]] for e in answer["evidence"]}
    return result
