"""One translation between requested page formats, public text and checked answers."""
from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from .crawl_contract import PageRead, is_private
from .html_dom import ExtractionError
from .model_provider import ModelProblem, ModelProvider
from .page_facts import page_facts
from .page_formats import PageOptions, write_page
from .structured_extract import (
    Extraction, Source, answer_question, check_schema, extract_values, pick_quotes, write_summary,
)

_FIELDS = {
    "json": {"schema", "prompt"}, "summary": set(), "question": {"question"}, "highlights": {"query"},
    "query": {"prompt", "mode"},
}
MODEL_FORMATS = frozenset(_FIELDS)
OFF = "언어 모델이 꺼져 있습니다. 쓰려면 .env에 CRAWLER_LLM=on을 넣으세요."
_SLOTS = threading.BoundedSemaphore(4)     # shared even across services on different event loops


class ExtractionModel(ModelProvider):
    async def ask(self, *, seconds, **kwargs):
        deadline = time.monotonic() + seconds
        async with asyncio.timeout(seconds):
            while not _SLOTS.acquire(blocking=False):
                await asyncio.sleep(0.025)
            try:
                return await super().ask(seconds=deadline - time.monotonic(), **kwargs)
            finally:
                _SLOTS.release()


def prompt_text(value: Any, name: str, *, required: bool = False) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or len(value) > 12_000 or (required and not value.strip()):
        raise ValueError(f"'{name}'에 1~12,000자의 문장을 넣어 주세요.")
    return value.strip()


@dataclass(frozen=True)
class Format:
    kind: str
    prompt: str = ""
    schema: Mapping | None = None
    quote: bool = False

    @property
    def key(self) -> str:
        return "answer" if self.kind in ("question", "query") else self.kind

    async def run(self, model, source, *, seconds, instructions=""):
        if self.kind == "json":
            return await extract_values(model, source, schema=self.schema, prompt=self.prompt,
                                        instructions=instructions, seconds=seconds)
        if self.kind == "summary":
            return await write_summary(model, source, seconds=seconds)
        if self.quote:
            return await pick_quotes(model, source, self.prompt, seconds=seconds)
        return await answer_question(model, source, self.prompt, seconds=seconds)


def parse_format(kind: str, options: Mapping) -> Format:
    if extra := options.keys() - _FIELDS[kind] - {"type"}:
        raise ValueError(f"'{kind}'에 알 수 없는 필드가 있습니다. {', '.join(sorted(extra))}")
    schema = options.get("schema")
    if schema is not None:
        check_schema(schema)
    name = {"question": "question", "highlights": "query"}.get(kind, "prompt")
    prompt = prompt_text(options.get(name), f"{kind}.{name}", required=kind != "summary" and schema is None)
    mode = options.get("mode")
    if mode not in (None, "freeform", "directQuote"):
        raise ValueError("'query.mode'는 freeform 또는 directQuote여야 합니다.")
    return Format(kind, prompt, schema, kind == "highlights" or mode == "directQuote")


def check_enabled(formats: tuple[Format, ...], model) -> None:
    if model is None:
        for fmt in formats:
            if fmt.schema is None:
                raise ModelProblem(f"{fmt.kind} 형식에 모델이 필요합니다. {OFF}", code="model_off")


def sources(page: PageRead, options: Mapping, formats: tuple[Format, ...]) -> dict[str, Source]:
    """The reader already wrote the main text. Write a different selection at most once per view."""
    if is_private(page):
        raise ValueError("로그인한 페이지는 추출 자료로 사용할 수 없습니다.")
    tree = page.document
    facts = page_facts(tree) if tree is not None else ()
    include, exclude = tuple(options.get("includeTags") or ()), tuple(options.get("excludeTags") or ())
    views, result = {}, {}
    for fmt in formats:
        default_main = fmt.kind in ("summary", "highlights") or bool(include or exclude)
        main = options.get("onlyMainContent", default_main)
        if main not in views:
            choice = PageOptions(main, include, exclude, frames=options.get("includeFrames") is not False,
                                 pictures=False)
            markdown = page.markdown
            if tree is not None and choice.narrows:
                markdown = write_page(tree, choice)["markdown"]
            elif tree is None and (include or exclude) and page.content_type.startswith("text/html"):
                raise ModelProblem("저장한 사본에 HTML이 없어 요청한 범위를 고르지 못했습니다.")
            views[main] = Source(markdown, page.final_url, page.title, facts)
        result[fmt.key] = views[main]
    return result


def missing_notice(missing) -> str:
    names = ", ".join((item.path or "/")[:120] for item in missing[:5])
    return f"근거를 확인하지 못한 필드 {len(missing)}개를 비웠습니다({names})."


def add_warning(data: dict, *warnings: str) -> None:
    if any(warnings):
        data["warning"] = "; ".join(dict.fromkeys(filter(None, (data.get("warning"), *warnings))))


def timeout_problem() -> ModelProblem:
    return ModelProblem("모델이 정해진 시간 안에 답하지 않았습니다.", code="timeout")


async def add_answers(data: dict, page: PageRead, options: Mapping, formats: tuple[Format, ...],
                      model, deadline: float, *, job: bool = False) -> ModelProblem | None:
    """An answered page can still carry a warning. A job also keeps pages with no answers."""
    if not formats:
        return None
    problem = None
    views = {}
    answered = job or bool(data.keys() - {"metadata", "warning"})
    try:
        async with asyncio.timeout(deadline - time.monotonic()):
            views = await asyncio.to_thread(sources, page, options, formats)
    except TimeoutError:
        problem = timeout_problem()
    except (ExtractionError, ValueError) as exc:
        problem = ModelProblem(f"공개된 내용을 고르지 못했습니다. {exc}")

    for fmt in formats:
        try:
            if problem and (not views or problem.code in ("model_budget", "timeout")):
                raise problem
            if model is None and fmt.schema is None:
                raise ModelProblem(OFF, code="model_off")
            if time.monotonic() >= deadline:
                raise timeout_problem()
            async with asyncio.timeout(deadline - time.monotonic()):
                value = await fmt.run(model, views[fmt.key], seconds=deadline - time.monotonic())
            if isinstance(value, Extraction):
                if model is None and (value.missing or not value.evidence):
                    raise ModelProblem(OFF, code="model_off")
                data[fmt.key] = value.data
                data["metadata"].update(evidence=[asdict(e) for e in value.evidence],
                                        missing=[asdict(m) for m in value.missing])
                if value.missing:
                    add_warning(data, missing_notice(value.missing))
            else:
                data[fmt.key] = value.text
            add_warning(data, *value.warnings)
            answered = True
            continue
        except TimeoutError:
            problem = timeout_problem()
        except ModelProblem as exc:
            problem = timeout_problem() if time.monotonic() >= deadline else exc
        data[fmt.key] = None
        add_warning(data, f"{fmt.kind} 형식을 만들지 못했습니다. {problem}")
    if problem and (not answered or (not job and problem.code == "model_off")):
        raise problem
    return problem


BUDGET_NOTICE = "오늘 모델 사용 한도에 도달해 나머지 페이지는 모델 없이 읽었습니다."


class JobBudget:
    """Stop new calls as soon as the first page hits the limit, including calls on other pages."""

    def __init__(self, provider, notes, on_limit):
        self._provider = provider
        self._on_limit = on_limit
        self.exhausted = bool(notes.get("model_budget"))

    @property
    def model(self):
        return self if self._provider is not None else None

    async def ask(self, **options):
        if self.exhausted:
            raise ModelProblem(BUDGET_NOTICE, code="model_budget")
        try:
            return await self._provider.ask(**options)
        except ModelProblem as exc:
            if exc.code == "model_budget" and not self.exhausted:
                self.exhausted = True
                self._on_limit()
            raise


class JobExtraction:
    """One job's validated formats. Status reads never invoke the model."""

    def __init__(self, formats, options, budget: JobBudget, write):
        self.formats = formats
        self.options = options
        self.budget = budget
        self.write = write

    async def add(self, doc, page, deadline):
        await asyncio.to_thread(self.write, doc, page)
        if self.budget.exhausted:
            doc.update({fmt.key: None for fmt in self.formats})
            return
        await add_answers(doc, page, self.options, self.formats, self.budget.model, deadline, job=True)
