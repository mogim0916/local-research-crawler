"""Bounded, displayable results of a single guarded browser visit."""

from __future__ import annotations

import base64
import json
import re
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from itertools import islice

from lxml import etree

from .browser import BrowserUnavailable, _protocol_debug, detect_challenge
from .config import MIB
from .crawl_contract import PageRead
from .html_dom import ExtractionError
from .html_visibility import _body_access_limited
from .page_changes import PageCopy, invalid_page
from .page_actions import _DETAILS, ActionProblem, ActionResults, parse_actions
from .page_formats import PageOptions, write_page
from .page_privacy import public_url, redact_urls
from .page_reader import _clean_html, _clean_text, _page_facts
from .page_source import ParsedPage
from .render_contract import RenderOptions
from .rendered_page import describe_rendering, flatten
from .signed_state import SignedState

MAX_REPLY = 10 * MIB


class PageProblem(ValueError):
    """Only fixed, displayable messages may cross this boundary."""

    def __init__(self, message, code="bad_request"):
        super().__init__(message)
        self.code = code


@contextmanager
def safe_errors():
    try:
        yield
    except PageProblem:
        raise
    except BrowserUnavailable:
        raise PageProblem("브라우저를 사용할 수 없습니다. 설치와 CRAWLER_BROWSER 설정을 확인해 주세요.") from None
    except TimeoutError:
        raise PageProblem("페이지 작업 시간이 초과되었습니다.") from None
    except Exception as exc:
        code = getattr(exc, "code", None)
        reasons = {
            "challenge": _DETAILS["challenge"], "login": "로그인이 필요한 페이지입니다.",
            "login_required": "로그인이 필요한 페이지입니다.", "timeout": _DETAILS["timeout"],
            "robots_denied": "robots.txt에서 접근을 허용하지 않습니다.",
            "robots_disallowed": "robots.txt에서 접근을 허용하지 않습니다.",
        }
        if type(code) is str and code in reasons:
            raise PageProblem(reasons[code], code) from None
        raise PageProblem("페이지 작업을 마치지 못했습니다. 주소와 접근 권한을 확인해 주세요.") from None


def bounded(data, limit=MAX_REPLY):
    try:
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    except (TypeError, ValueError, RecursionError):
        raise PageProblem("JSON으로 표시할 수 없는 값이 있습니다.") from None
    if len(raw) > limit:
        raise PageProblem("페이지 작업의 데이터 크기 한도를 넘었습니다.")
    return data


def fields(params, required=(), optional=()):
    if not isinstance(params, dict) or set(params) - set(required) - set(optional) or set(required) - params.keys():
        raise PageProblem("필수 항목이 없거나 지원하지 않는 항목이 있습니다.")


def url_of(value):
    try:
        return public_url(value)
    except ValueError:
        raise PageProblem("인증 정보가 없는 공개 http(s) 주소를 입력해 주세요.") from None


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w-]{1,128}", value, re.ASCII):
        raise PageProblem("식별자 형식이 올바르지 않습니다.")
    return value


def seconds(value):
    if type(value) not in (int, float) or not 0 < value <= 300:
        raise PageProblem("페이지 작업 시간은 0초 초과 300초 이하로 지정해 주세요.")
    return value


def options(params, *, private=False):
    actions = params.get("actions", [])
    if not isinstance(actions, list):
        raise PageProblem("actions에 작업 목록을 지정해 주세요.")
    try:
        steps = parse_actions(actions)
    except ActionProblem:
        raise PageProblem("actions의 작업 형식과 입력 범위를 확인해 주세요.") from None
    bounded(actions, 65536)
    if (private or steps) and _protocol_debug():
        raise PageProblem("브라우저 디버그 기록을 끈 뒤 작업해 주세요.")
    if private and any(a.kind in ("executeJavascript", "screenshot", "pdf") for a in steps):
        raise PageProblem("로그인한 페이지에서는 스크립트 실행과 이미지·PDF 출력을 허용하지 않습니다.")
    for name in ("allow_writes", "mobile", "include_frames"):
        if name in params and type(params[name]) is not bool:
            raise PageProblem(f"{name}에 참 또는 거짓을 지정해 주세요.")
    return RenderOptions(actions=steps, allow_writes=params.get("allow_writes", False),
                         mobile=params.get("mobile", False), include_frames=params.get("include_frames", True))


def _media(data, mime):
    return "data:" + mime + ";base64," + base64.b64encode(data).decode("ascii")


@dataclass
class View:
    page: PageRead
    extra: dict

    def result(self):
        page = self.page
        return dict(private=page.private, url=page.final_url, title=page.title, markdown=page.markdown, **self.extra)


def _passages(text):
    text = re.sub(r"\s+", "", text)
    for i in range(len(text) - 23):
        yield text[i:i + 24]


def _restricted(documents):
    for doc in documents:
        nodes = etree.iterwalk(doc.root, events=("start",))
        for _, node in nodes:
            if _body_access_limited(node):
                yield from _passages(node.text_content())
                nodes.skip_subtree()


def _script_returns(returns, documents):
    """Match complete 24-character passages across text nodes, with bounded space even on large pages."""
    values, blocked = set(), set()

    def transform(value):
        if isinstance(value, dict):
            return {transform(k): transform(v) for k, v in value.items()}
        if isinstance(value, list):
            return [transform(v) for v in value]
        if isinstance(value, str) and len(value) >= 24:
            if value in blocked:
                return "구독자에게만 공개된 본문이 포함되어 스크립트 결과를 표시하지 않습니다."
            values.add(value)
        return value

    answers = [{"type": r.type, "value": transform(r.value)} for r in returns]
    fragments = _restricted(documents)
    # Batch across nodes too, so thousands of restricted paragraphs need only one scan of the answers.
    while values and (parts := set(islice(fragments, 262144))):
        blocked.update(value for value in values if not parts.isdisjoint(_passages(value)))
        values -= blocked
    return transform(answers) if blocked else answers


def view(url, rendered, *, sign_in=None, answer=None):
    private = sign_in is not None
    if (rendered.sign_in is not None) != private or getattr(rendered, "private", private) != private:
        raise PageProblem("로그인 상태를 확인할 수 없어 페이지를 표시하지 않습니다.")
    if private:
        state = SignedState(sign_in)
        state.remember(rendered.sign_in)

    def clean(text):
        return redact_urls(state.clean(text)) if private else text

    results = rendered.actions or ActionResults()
    outcomes = [asdict(replace(o, detail=_DETAILS.get(o.problem, "")) if private else o) for o in results.outcomes]
    actions = dict(outcomes=outcomes, screenshots=[], scrapes=[], javascriptReturns=[], pdfs=[])
    documents = []

    def read(raw, address, details=None):
        if not raw:
            return "", None
        doc = ParsedPage(raw, address)
        if doc.root is None:
            return "", None
        if detect_challenge(doc.text, None, {}):
            raise ExtractionError("사람인지 확인하는 화면입니다.", code="challenge")
        if private:
            doc = ParsedPage(clean(doc.text).encode(), address, "text/html; charset=utf-8")
        text = write_page(doc, PageOptions(pictures=False), details=details)["markdown"]
        if results.returns and not private:
            documents.append(doc)
        return clean(text), doc

    url, final = clean(url_of(url)), clean(url_of(rendered.final_url))
    details = {}
    blocked = next((o.problem for o in results.outcomes if o.problem in ("challenge", "login_required", "login")), "")
    text, doc, flattened = "", None, None
    if not blocked:
        try:
            if rendered.html:
                flattened, raw = flatten(rendered)
                text, doc = read(raw, final, details)
            for item in results.scrapes:
                address = clean(url_of(item.url))
                part, snapshot_doc = read(item.html, address)
                snapshot = {"url": address, "markdown": part}
                if not private:
                    snapshot["html"] = snapshot_doc.text if snapshot_doc else ""
                if not part.strip():
                    snapshot["warning"] = "읽을 수 있는 본문이 없습니다."
                actions["scrapes"].append(snapshot)
        except ExtractionError as exc:
            if exc.code not in ("challenge", "login_required"):
                raise
            blocked = exc.code
            text, doc = "", None
            actions["scrapes"].clear()
    if not private and not blocked:
        if sum(len(s.png) for s in results.screenshots) + sum(map(len, results.pdfs)) > MAX_REPLY * 3 // 4:
            raise PageProblem("화면과 PDF의 합계가 출력 한도를 넘었습니다.")
        actions["screenshots"] = [_media(s.png, "image/" + s.format) for s in results.screenshots]
        actions["pdfs"] = [_media(raw, "application/pdf") for raw in results.pdfs]
        actions["javascriptReturns"] = _script_returns(results.returns, documents)

    facts = _page_facts(doc) if doc else {}
    metadata = facts.get("metadata", {})
    title = _clean_text(clean(details.get("title") or metadata.get("title", ""))) if doc else ""
    extra = {"actions": actions}
    if blocked:
        extra["warning"] = _DETAILS["challenge"] if blocked == "challenge" else "로그인이 필요한 페이지입니다."
    elif not text.strip():
        extra["warning"] = "읽을 수 있는 본문이 없습니다."
    elif private and invalid_page(PageCopy(final, text, title)):
        extra["warning"] = "로그인 상태를 확인해 주세요. 다시 로그인해야 할 수 있습니다."

    if private:
        facts, metadata, doc = {}, {}, None
    else:
        for name in ("published_at", "authors", "title"):
            if value := details.get(name):
                metadata.setdefault(name, [_clean_text(v, 200) for v in value[:20]]
                                    if isinstance(value, list) else _clean_text(value))
    warnings = tuple(describe_rendering(details, rendered, flattened)["warnings"]) if doc else ()
    shot = rendered.screenshot if not (private or blocked) else None
    page = PageRead(url, final, 200, title, text, private=private, rendered=True, metadata=metadata,
                    links=tuple(facts.get("links", ())), images=tuple(facts.get("images", ())),
                    canonical_url=facts.get("canonical_url"), robots_directives=frozenset(facts.get("robots", ())),
                    html=_clean_html(doc) if doc else None, raw_html=doc.text if doc else None, document=doc,
                    screenshot_png=shot.png if shot else None, warnings=warnings)
    if answer:
        elements = [asdict(e) for e in answer.elements[:200]] if not (private or blocked) else []
        extra.update(session_id=answer.session_id, expires_in=answer.expires_in, closed=answer.closed, elements=elements)
    result = View(page, extra)
    bounded(result.result())
    return result
