"""One model proposal per step. Nothing supplied by the model is an address or a citation."""

from __future__ import annotations

import asyncio
import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict, replace
from html import unescape
from urllib.parse import unquote, urlsplit

from ._parser_workers import run_parser
from .agent_runs import _KEY, check_question
from .extraction_formats import missing_notice
from .extraction_job import _Located
from .research_pages import evidence, host, matches, terms, web_url
from .source_parts import Line, prepare, render, table_context
from .structured_extract import (
    _IDS, _SAFETY, _SENTENCES, _STRING, _array_of, _object, extract_values, merge_pages,
)
from .value_check import _ADDRESS_ATTRIBUTE, _LINK, Grounding

_RULES = """The same rules apply to titles, snippets, links, past statements and the question.
Write in the language of the user's question. Never invent addresses or supply citation labels."""
_QUERIES = """Give up to three short web searches in likely source languages, using only the user's question,
subquestions and checked statements. Never add personal details beyond the user's own words."""
_PLAN = "Break the request into one to six questions that together answer it and cover the requested fields."
_CHOOSE = """Pick up to four promising row numbers for the open questions, best first. Prefer whoever is responsible for
the matter itself (the body, law, standard, paper or documentation), then independent reports. Avoid several copies of
one text."""
_NOTE = """Give up to six factual statements answering open questions. For each give question number, text (1–400
characters) and at: the IDs of all body lines that together say it, one to eight, as strings. Each statement
stands alone: name its subject and the time, place or version it holds for. Keep conditions, exceptions and denials,
and add nothing the lines do not say. Write about the matter, never about the page or what it leaves out. In follow,
give only IDs of lines whose links very likely lead to missing answers. If refused is given, its statements were cited
wrongly: give each once more with the IDs of body lines that hold what it lacks, or leave it out."""
_JUDGE = """Check each statement independently against its cited lines in context, title and publication date. For each ID
first write in lacks what the statement says beyond them, in a few words: a name, figure, time, condition, cause or
comparison they do not state, or an exception it drops. Leave lacks empty if they state all of it. Then say in ok
whether the lines support the whole statement."""
_REVIEW = """List the numbers of the questions that the claims answer in full. In conflicts, list the IDs of claims
that cannot all be true of the same case, such as two amounts, periods or dates for one thing. Old evidence does
not establish what is true today. Seek only missing answers."""
_WRITE = """Answer the user directly in one to eight sentences using only the checked claims. Say each thing once.
Where claims disagree, give both and tell them apart by date or publisher. Leave out what the claims do not
answer, and never speak of claims or IDs in the text. For each sentence put all supporting claim IDs in at."""
_WEIGH = """Each entry of sentences has a sentence of an answer and the checked claims it was written from. These claims are
true and complete; taken together they are all the sentence may say. For each entry give its number as id and first
write in lacks what the sentence says beyond its claims or unlike them, in a few words: a name, figure, time,
condition, cause, comparison or disagreement that none of them states, or a condition or exception it drops so that
it becomes wrong. Leaving out other details is fine. Leave lacks empty if there is nothing. Then say in ok whether
the claims support the whole sentence."""

# The figures by which an address names its document: rfc9309, /2026/12/26/, /3.12/. Shorter ones are places in a list.
_NAMING = re.compile(r"(?:19|20)\d\d(?:[/.-]\d{1,2}){1,2}(?!\d)|\d+(?:\.\d+)+|\d{3,}")
# "The page gives no price", "이 페이지는 가격을 명시하지 않습니다": a remark on the source, not on the matter.
_OMISSION = re.compile(
    r"\b(?:(?:page|article|source|text|excerpt|passage|document|section)s?|(?:the|these|available|provided|given|checked) (?:claims|information|details))\b.*"
    r"(?:\b(?:gives?|lists?|states?|names?|mentions?|shows?|contains?|includes?|provides?|specif(?:y|ies)) (?:no|neither)\b|(?:\b(?:does|do|did) not|n['’]t) "
    r"(?:\w+ )?(?:state|give|specify|mention|say|provide|list|name|explain|identify|indicate|describe|distinguish|include|show|address)\b)|"
    r"(?:페이지|본문|문서|기사|글|자료|사이트|안내문|(?:확인된|제공된|주어진) (?:주장|정보|근거))\S{0,3} .*(?:명시|언급|표시|구분|안내|제시|설명|기재|확인|나와|적혀|밝히|포함)[가-힣 ]{0,8}(?:않|없|못)",
    re.I | re.S)
_CLOSED = re.compile(r"[.!?:;。！？：；][\"'”’)\]*_]*\s*$")
_BLOCK = re.compile(r"\s*(?:[#|<]|[-*+>] |\d{1,3}[.)] |```|~~~|!\[)")
_INT = {"type": "integer"}
_NUMBERS = _array_of(_INT)
_STATEMENT = _object(question=_INT, text=_STRING, at=_IDS)
_CHECK = _object(id=_STRING, lacks=_STRING, ok={"type": "boolean"})
_CONFLICT = _object(about=_STRING, claims=_IDS)


def _items(data, key, limit):
    items = data.get(key) if isinstance(data, dict) else None
    return items[:limit] if isinstance(items, list) else []


def _text(value, limit=400):
    return isinstance(value, str) and len(value) <= limit and value.strip() and value.isprintable() and evidence(value)


def _passed(data, limit):
    """The IDs that a check left without a reservation, and those with one. Some models write "none" for nothing."""
    passed, doubted = set(), set()
    for check in _items(data, "checks", limit):
        if isinstance(check, dict) and isinstance(lacks := check.get("lacks"), str):
            good = check.get("ok") is True and lacks.strip(" .-\"'").casefold() in {"", "none", "nothing", "n/a", "없음"}
            (passed if good else doubted).add(str(check.get("id")))
    return passed - doubted, doubted


def _line(value):
    """A no-break space or a line end in a sentence of a model is a space."""
    return " ".join(value.split()) if isinstance(value, str) else value


def _quotable(row):
    return row.intact and len(row.line.text) <= 40_000 and evidence(row.line.text)


def _named(ground, mark):
    """The row a model names as 12 or "[12]", if it can be quoted."""
    row = ground.cited(mark)
    return row if row and row.line.mark == str(mark).strip().strip("[]").upper() and _quotable(row) else None


def _passage(part, at):
    """A line with the rest of its sentence, in a text whose paragraphs are broken into lines."""
    def runs_on(i):
        line, after = part[i], part[i + 1]
        return (line.start is not None and after.number == line.number + 1 and len(line.text) > 40
                and not (_CLOSED.search(line.text) or _BLOCK.match(after.text) or line.text.startswith(("#", "|", "<"))))

    first = last = at
    while first > max(0, at - 5) and runs_on(first - 1):
        first -= 1
    while last < min(len(part) - 1, at + 5) and runs_on(last):
        last += 1
    return part[first:last + 1]


def _cited(ground, part, at):
    """The lines a model names, in the order of the page. Nothing if one of them cannot be quoted."""
    lines = {}
    for mark in at if isinstance(at, list) and len(at) <= 8 else ():
        if not (row := _named(ground, mark)):
            return []
        if row.line.start is not None:      # a title or a declared fact has no place in the archived text
            i = part.index(row.line)
            whole, head = table_context(part, i)
            if len(whole) == 1 and not head:
                whole = _passage(part, i)
            if len(whole) > 40 or not all(_quotable(ground.by_mark[s.mark]) for s in whole):
                whole = [row.line]
            lines.update((s.number, s) for s in whole)
    return [lines[n] for n in sorted(lines)]


def _links(ground, mark, page):
    """The addresses in a line. A declared fact can itself be an address that the page links to."""
    if row := _named(ground, mark):
        text = row.line.text
        found = [m[2] for m in _LINK.finditer(text)] + [unescape(m[1]) for m in _ADDRESS_ATTRIBUTE.finditer(text)]
        if row.line.start is None:
            found = [text]
        for target in found if len(found) <= 5 else ():
            if target in page.links:
                yield target, row.line.content[:200]


def _quotes(page, lines):
    """Neighbouring lines are one passage: many pages break their paragraphs into lines."""
    body, spans = page.source.markdown, []
    for line in lines:
        end = line.start + len(line.text)
        if spans and not body[spans[-1][1]:line.start].strip():
            spans[-1][1] = end
        else:
            spans.append([line.start, end])
    return [page.quote(start, body[start:end]) for start, end in spans]


async def _call(run, step, task, schema, tokens, **data):
    try:
        answer = await run.ask(
            purpose="research_" + step, instructions="\n".join((_SAFETY, _RULES, task)),
            data=json.dumps({"today": run.today, **data}, ensure_ascii=False),
            schema=schema, max_output_tokens=tokens, seconds=run.remaining())
        if isinstance(answer.data, dict) and all(isinstance(answer.data.get(k), list) for k in schema["required"]):
            return answer.data
    except Exception as exc:
        run.problem(exc, initial=step == "plan")
    run.warnings.append("모델 응답을 확인하지 못해 해당 단계의 제안을 사용하지 않았습니다.")
    return {}


def _queries(run, data):
    # Only the plan, before receiving any web content, can introduce translations.
    known = " ".join([run.query, *run.questions.values(), *(c["text"] for c in run.claims.values())])
    allowed = set(re.findall(r"\w+", known.casefold()))
    queries = []
    for q in _items(data, "queries", 3):
        if not _text(q, 200) or _KEY.search(q) or re.search(r"(?i)://|www\.|@|\b[\w-]+\.[a-z]{2,}\b", q):
            continue
        try:
            check_question(q, run.service.settings)
        except ValueError:
            continue
        words = set(re.findall(r"\w+", q.casefold()))
        if words and ("answered" not in data or words <= allowed):
            queries.append(q.strip())
    return queries


async def plan(run):
    data = await _call(run, "plan", _PLAN + "\n" + _QUERIES, _object(questions=_IDS, queries=_IDS), 1200,
                       query=run.query, language=run.language, fields=run.schema)
    questions = list(dict.fromkeys(q.strip() for q in _items(data, "questions", 6) if _text(q)))
    if not questions:
        run.warnings.append("세부 질문을 만들지 못해 입력한 질문을 사용합니다.")
    run.questions = {i: q for i, q in enumerate(questions or [run.query], 1)}
    return _queries(run, data) or [run.query[:200]]


async def choose(run, candidates):
    rows = {i: {"host": host(u), **v} for i, (u, v) in enumerate(candidates.items(), 1)}
    data = await _call(run, "choose", _CHOOSE, _object(rows=_NUMBERS), 1024, questions=run.open, rows=rows)
    urls = list(candidates)
    chosen = dict.fromkeys(urls[i - 1] for i in _items(data, "rows", 4) if type(i) is int and i in rows)
    return list(chosen) or urls[:4]


def _stated(text):
    return _text(text) and not text.rstrip().endswith(("?", "？", "؟"))


def _frame(part, line):
    """What a line of a page takes for granted: the headings over it, and the lines beside it. For a row of a table these
    are the head of the table, the note under it and the text over it."""
    at = part.index(line)
    whole, head = table_context(part, at)
    yield from head
    level, last = 7, None
    for i in reversed(range(at)):
        depth = len(part[i].text) - len(part[i].text.lstrip("#"))
        if 0 < depth < level or depth == level and i + 1 == last:       # "# RFC 9309" right over "# Robots Exclusion Protocol"
            level, last = depth, i
            yield part[i]
    beside = ()
    if head:
        end = at + 1
        while end < len(part) and (part[end].text.startswith("|") if head[0].text.startswith("|") else "</table" not in part[end - 1].text):
            end += 1
        beside = end, part.index(head[0]) - 1
    elif len(whole) == 1:
        beside = at - 1, at + 1, at - 2, at + 2
    yield from (part[i] for i in beside if 0 <= i < len(part))


def _support(text, lines, part, ground, page):
    """The cited lines, together with those around them that hold a figure or date the statement adds, and the figures
    and dates that none of them holds."""
    # What stands with every source of an answer: its title, date and address, which can hold the number of a standard.
    beside = [Line(0, page.source.title, None), Line(1, page.meta["published_at"] or "", None),
              Line(2, " ; ".join(_NAMING.findall(unquote(urlsplit(page.source.url).path))), None)]
    left, tried = Grounding(lines + beside, "").missing(text), {line.number for line in lines}
    for line in list(lines):
        for near in _frame(part, line) if left else ():
            if near.start is not None and near.number not in tried and _quotable(ground.by_mark[near.mark]):
                tried.add(near.number)
                fewer = Grounding([*lines, near, *beside], "").missing(text)
                if len(fewer) < len(left):
                    lines, left = [*lines, near], fewer
                    if not left:
                        break
    return sorted(lines, key=lambda s: s.number), left


def _parts(source, questions, warnings):
    words = terms(" ".join(questions.values()))
    parts = prepare(source, warnings)
    return sorted(filter(bool, parts), key=lambda p: -len(set().union(*(matches(words, s.text) for s in p))))[:2]


def _sorted(run, page, part, ground, items):
    """The proposed statements that their lines hold, with these lines, and those that were cited wrongly."""
    good, refused = {}, []
    for item in items:
        q, text = (item.get("question"), _line(item.get("text"))) if isinstance(item, dict) else (None, None)
        if type(q) is not int or q not in run.open or not _stated(text) or _OMISSION.search(text):
            continue
        lines, lacks = _cited(ground, part, item.get("at")), ["body lines"]
        if lines:
            lines, lacks = _support(text, lines, part, ground, page)
        if lacks:
            refused.append(dict(question=q, text=text, lacks=lacks[:5]))
        else:
            good[q, text] = lines
    return good, refused


async def note(run, page):
    parts = await run_parser(run.service._text_sem, _parts, page.source, run.open, run.warnings)
    schema = _object(statements=_array_of(_STATEMENT), follow=_IDS)
    statements, links, context = {}, {}, {}

    async def one(part):
        ground = Grounding(part, page.source.url)
        asked = dict(questions=run.open, page=render(part, page.source), published_at=page.meta["published_at"])
        data = await _call(run, "note", _NOTE, schema, 2048, **asked)
        good, refused = _sorted(run, page, part, ground, _items(data, "statements", 6))
        if refused and run.remaining() > 10 and not run.halt:
            again = await _call(run, "note", _NOTE, schema, 2048, **asked, refused=refused)
            good.update(_sorted(run, page, part, ground, _items(again, "statements", 6))[0])
        for mark in _items(data, "follow", 5):
            for target, title in _links(ground, mark, page):
                try:
                    links[web_url(target, run.domains)] = {"title": title}
                except ValueError:
                    pass
        return part, good

    for part, good in await asyncio.gather(*map(one, parts)):
        statements.update(good)
        for line in (line for lines in good.values() for line in lines):
            context.update({s.number: s for s in (*_frame(part, line), line) if s is line or len(s.text) <= 2000})
    return statements, [context[k] for k in sorted(context)], links


async def judge(run, page):
    statements, context, links = await note(run, page)
    if not statements:
        return [], links
    run.update("check")
    proposed, claims = {}, {}
    for i, ((q, text), lines) in enumerate(statements.items(), 1):
        proposed[str(i)] = dict(text=text, at=[s.mark for s in lines])
        claims[str(i)] = dict(text=text, question=q, evidence=_quotes(page, lines))
    data = await _call(run, "judge", _JUDGE, _object(checks=_array_of(_CHECK)), 1500, statements=proposed,
                       page=render(context, page.source), published_at=page.meta["published_at"])
    passed, _ = _passed(data, len(claims))
    return [c for k, c in claims.items() if k in passed], links


def _statements(run):
    for c in run.claims.values():
        page = run.pages[c["evidence"][0]["source_id"]]
        yield dict(id=c["id"], text=c["text"], question=c["question"], host=host(page.meta["url"]),
                   published_at=page.meta["published_at"])


def _ids(item, name, claims):
    ids = item.get(name) if isinstance(item, dict) else None
    if isinstance(ids, list) and 0 < len(ids) <= 12 and all(type(k) is str and k in claims for k in ids):
        return list(dict.fromkeys(ids))
    return []


async def review(run):
    data = await _call(run, "review", _REVIEW + "\n" + _QUERIES,
                       _object(answered=_NUMBERS, conflicts=_array_of(_CONFLICT), queries=_IDS), 1200,
                       questions=run.questions, claims=list(_statements(run)))
    if not data:
        return None
    covered = {c["question"] for c in run.claims.values()}
    run.answered = {i for i in _items(data, "answered", 6) if type(i) is int and i in covered}
    run.conflicts = [dict(about=c["about"], claims=ids) for c in _items(data, "conflicts", 12)
                     if len(ids := _ids(c, "claims", run.claims)) >= 2 and _text(c.get("about"))]
    return _queries(run, data)


async def _weigh(run, sentences, claims):
    """The sentences, without the text of those that say more than their claims or something else. The model overlooks
    that while it writes, and sees it when it is asked about each sentence."""
    asked = {str(i): dict(sentence=text, claims=[{k: claims[c][k] for k in ("text", "host", "published_at")} for c in ids])
             for i, (text, ids) in enumerate(sentences, 1) if text and text not in {claims[c]["text"] for c in ids}}
    if not asked or run.halt or run.remaining() < 8:
        return sentences
    try:
        async with asyncio.timeout(run.remaining() - 3):
            data = await _call(run, "weigh", _WEIGH, _object(checks=_array_of(_CHECK)), 1500, sentences=asked)
    except TimeoutError:
        return sentences
    _, doubted = _passed(data, len(asked))
    return [(None if str(i) in doubted else text, ids) for i, (text, ids) in enumerate(sentences, 1)]


async def write(run):
    known = {c["id"]: c for c in _statements(run)}
    data = await _call(run, "write", _WRITE, _SENTENCES, 2048, query=run.query, questions=run.questions,
                       claims=list(known.values()), conflicts=run.conflicts)
    sentences = []
    for item in _items(data, "sentences", 8):
        if ids := _ids(item, "at", run.claims):
            claims = [run.claims[k] for k in ids]
            texts = [c["text"] for c in claims] + [e["quote"] for c in claims for e in c["evidence"]]
            text = _line(item.get("text"))
            good = _stated(text) and not _OMISSION.search(text) and Grounding([Line(i, t, i) for i, t in enumerate(texts)], "").supported(text)
            sentences.append((text if good else None, ids))
    sentences = await _weigh(run, sentences, known)
    # A sentence that says more than its claims gives way to those of them that no other sentence uses.
    used, answer = {k for text, ids in sentences if text for k in ids}, []
    for text, ids in sentences:
        if text:
            answer.append((text, ids))
        else:
            answer.extend((run.claims[k]["text"], [k]) for k in ids if k not in used)
            used.update(ids)
    return answer[:12]


async def extract(run):
    counts = Counter(c["evidence"][0]["source_id"] for c in run.claims.values())

    async def one(page):
        try:
            result = await extract_values(run, page.source, schema=run.schema, seconds=run.remaining())
            url = page.meta["url"]
            located = tuple(_Located(**asdict(e), url=url) for e in result.evidence)
            run.extracted[page.meta["id"]] = (url, replace(result, evidence=located))
        except Exception as exc:
            run.problem(exc)
            run.warnings.append("일부 페이지에서 요청한 필드를 추출하지 못했습니다.")

    run.extracted = dict.fromkeys(sorted(counts or run.pages, key=lambda k: -counts[k])[:8])
    await asyncio.gather(*(one(run.pages[k]) for k in run.extracted))


def merged(run):
    result = merge_pages(run.schema, [result for k, result in run.extracted.items() if result and k in run.pages])
    run.warnings.extend(result.warnings)
    if result.missing:
        run.warnings.append(missing_notice(result.missing))
    urls = defaultdict(list)
    for e in result.evidence:
        urls[e.path].append(e.url)
    return result.data, {k: list(dict.fromkeys(v)) for k, v in urls.items()}
