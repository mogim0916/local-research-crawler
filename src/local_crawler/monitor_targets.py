"""Compile monitor options without a web server, network access or a model call."""
from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from unicodedata import normalize
from urllib.parse import unquote, urlsplit

from pydantic_core import SchemaError, SchemaValidator, core_schema

from .crawl_contract import ReadOptions
from .extraction_formats import Format, parse_format
from .page_formats import PageOptions, parse_selector
from .page_privacy import public_url
from .urls import url_in_scope


class TargetProblem(ValueError):
    """Messages here never repeat a URL, selector, pattern, schema or prompt."""


def _patterns(values):
    # This layer must not import the crawl scheduler, which builds jobs through the v2 router.
    # The Rust engine bounds matching work even on hostile page links.
    if not isinstance(values, list) or len(values) > 50:
        raise TargetProblem("포함·제외 경로는 각각 정규식 50개까지 목록으로 입력해 주세요.")
    compiled = []
    for pattern in values:
        if (not isinstance(pattern, str) or not pattern.strip() or len(pattern) > 512
                or re.search(r"\)[*+{]", pattern)):
            raise TargetProblem("경로 정규식은 512자 이내로, 반복 그룹 없이 입력해 주세요.")
        try:
            compiled.append(SchemaValidator(core_schema.str_schema(pattern=pattern, regex_engine="rust-regex")))
        except SchemaError:
            raise TargetProblem("포함·제외 경로의 정규식을 확인해 주세요.") from None
    return compiled


class MonitorScope:
    """Public redirects for a single read. Crawls stay on the exact origin and under the given path."""

    def __init__(self, root=None, options=None):
        self.root = root
        if options is None:
            options = {}
        if (not isinstance(options, dict) or options.keys() - {
            "limit", "maxDiscoveryDepth", "maxDepth", "includePaths", "excludePaths", "regexOnFullURL",
        } or ("maxDepth" in options and "maxDiscoveryDepth" in options)
                or type(options.get("regexOnFullURL", False)) is not bool):
            raise TargetProblem("경로 확인은 페이지 수, 탐색 깊이와 포함·제외 경로 설정을 지원합니다.")
        self.include = _patterns(options.get("includePaths", []))
        self.exclude = _patterns(options.get("excludePaths", []))
        self.full = options.get("regexOnFullURL", False)
        if root and self.reason(root):
            raise TargetProblem("시작 주소가 공개 경로인지, 제외 경로와 겹치지 않는지 확인해 주세요.")

    def reason(self, url):
        try:
            clean = public_url(url)
            if not self.root:
                return None
            parts = urlsplit(clean)
            if not url_in_scope(clean, self.root):
                return "outside_path"
            # Check the encoded and decoded spellings before and after path normalization.
            path = parts.path
            forms = {path}
            for _ in range(5):
                decoded = unquote(path, errors="strict")
                if path == decoded:
                    break
                forms.add(decoded)
                path = decoded
            else:
                return "ambiguous_path"
            path = normalize("NFC", posixpath.normpath(path.replace("\\", "/"))) + (
                "/" if path.endswith("/") and path != "/" else "")
            forms.add(path)

            def subject(value):
                return parts._replace(path=value).geturl() if self.full else value

            if any(p.isinstance_python(subject(v)) for p in self.exclude for v in forms):
                return "excluded"
            # Only the explicit seed may be used to find included links outside the include pattern.
            if clean != self.root and self.include and not any(p.isinstance_python(subject(path)) for p in self.include):
                return "not_included"
        except (ValueError, TypeError):
            return "not_public"
        return None


@dataclass(frozen=True)
class MonitorOptions:
    read: ReadOptions
    selection: PageOptions
    markdown: bool
    extraction: Format | None


def _formats(values):
    if not isinstance(values, list) or not 1 <= len(values) <= 3:
        raise TargetProblem("확인할 형식은 Markdown과 JSON을 지원합니다.")
    markdown, extraction, seen = False, None, set()
    for raw in values:
        item = {"type": raw} if isinstance(raw, str) else raw
        kind = item.get("type") if isinstance(item, dict) else None
        if kind not in ("markdown", "json", "changeTracking") or kind in seen:
            raise TargetProblem("확인할 형식은 markdown, json, changeTracking을 한 번씩만 지정하세요.")
        seen.add(kind)
        if kind == "markdown" and len(item) == 1:
            markdown = True
            continue
        if kind == "changeTracking":
            modes = item.get("modes")
            if (not isinstance(modes, list) or not modes or any(m not in ("git-diff", "json") for m in modes)
                    or len(set(modes)) != len(modes)):
                raise TargetProblem("변경 비교 방식은 git-diff 또는 json으로 지정하세요.")
            markdown |= "git-diff" in modes
            item = {k: v for k, v in item.items() if k != "modes"}
            if "json" not in modes and len(item) == 1:
                continue
            if "json" in modes:
                kind = "json"
        if kind != "json" or extraction is not None:
            raise TargetProblem("확인할 형식의 옵션이나 중복된 JSON 설정을 확인해 주세요.")
        try:
            extraction = parse_format("json", item)
            if extraction.schema is not None and extraction.schema.get("type", "object") != "object":
                raise ValueError
        except (ValueError, TypeError, AttributeError, OverflowError, RecursionError):
            raise TargetProblem("JSON 추출에는 유효한 객체 스키마 또는 추출 요청이 필요합니다.") from None
    return markdown, extraction


def page_seconds(options):
    timeout = options.get("timeout", 30000)
    if type(timeout) is not int or not 1 <= timeout <= 30000:
        raise TargetProblem("한 페이지의 시간 제한은 1~30,000밀리초입니다.")
    return timeout / 1000


def monitor_options(options: dict) -> MonitorOptions:
    if not isinstance(options, dict) or options.keys() - {
        "formats", "timeout", "maxAge", "storeInCache", "onlyMainContent", "includeTags", "excludeTags", "includeFrames",
    }:
        raise TargetProblem("지원하지 않는 읽기 옵션입니다. 공개 페이지의 본문과 JSON만 확인할 수 있습니다.")
    age = options.get("maxAge", 0)
    if type(age) is not int or age != 0 or options.get("storeInCache", False) is not False:
        raise TargetProblem("매번 새로 읽으려면 maxAge는 0, storeInCache는 false로 설정하세요.")
    seconds = page_seconds(options)
    main, frames = options.get("onlyMainContent", True), options.get("includeFrames", True)
    if type(main) is not bool or (type(frames) is not bool and frames != "auto"):
        raise TargetProblem("본문과 프레임 포함 여부를 확인해 주세요.")
    include, exclude = options.get("includeTags", []), options.get("excludeTags", [])
    try:
        for selectors in (include, exclude):
            if not isinstance(selectors, list) or len(selectors) > 50:
                raise ValueError
            for selector in selectors:
                if not isinstance(selector, str) or not 1 <= len(selector.strip()) <= 500:
                    raise ValueError
                parse_selector(selector)
    except (ValueError, RecursionError):
        raise TargetProblem("본문에 포함하거나 제외할 선택자를 확인해 주세요.") from None
    markdown, extraction = _formats(options.get("formats", ["markdown"]))
    selection = PageOptions(main, tuple(include), tuple(exclude), frames is not False, pictures=False)
    read = ReadOptions(max_age_seconds=0, store=False, timeout_seconds=seconds, include_frames=selection.frames,
                       keep_tree=selection.narrows or extraction is not None)
    return MonitorOptions(read, selection, markdown, extraction)


def validate_target(target):
    urls = target.get("urls") or [target["url"]]
    if target.keys() - {"id", "type", "url", "urls", "scrapeOptions", "crawlOptions"}:
        raise TargetProblem("대상에 지원하지 않는 설정이 있습니다. 공개 주소와 읽기 옵션을 확인해 주세요.")
    if target["type"] == "scrape":
        if "crawlOptions" in target:
            raise TargetProblem("단일 페이지에는 경로 확인 옵션을 지정할 수 없습니다.")
        scope = MonitorScope()
        if any(scope.reason(url) for url in urls):
            raise TargetProblem("로그인 정보나 비밀 키가 없는 공개 페이지의 주소를 입력해 주세요.")
    else:
        MonitorScope(urls[0], target.get("crawlOptions", {}))
    return monitor_options(target.get("scrapeOptions", {}))


def validate_config(data, changed, model):
    # Pausing must still be possible if a model was disabled since the last run.
    if data["judgeEnabled"] and not (data.get("goal") or "").strip():
        raise TargetProblem("목표 판정에 사용할 목표를 입력해 주세요.")
    if changed.get("judgeEnabled") is True and model is None:
        raise TargetProblem("목표 판정을 사용하려면 언어 모델을 켜 주세요.")
    if "targets" in changed:
        for target in data["targets"]:
            options = validate_target(target)
            if options.extraction and options.extraction.schema is None and model is None:
                raise TargetProblem("스키마 없이 JSON을 추출하려면 언어 모델을 켜 주세요.")
