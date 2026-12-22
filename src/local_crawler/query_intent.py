"""Deterministic lexical intent alignment, never semantic truth verification.

No network, model, topic blacklist or preferred-site list is used. Contrastive
mentions are local lexical heuristics, not a linguistic safety guarantee.
"""

from dataclasses import dataclass, field
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import date
from functools import cached_property, lru_cache
import copy
from itertools import islice
import math
import re
import string
import unicodedata
from urllib.parse import unquote, urlsplit

from .html_tree import parse_decoded_html
from ._korean_activity import activity_conflict, deadline_time_conflict, marked_notices
from ._korean_claim import eligibility_conflict, event_quote_claim, marked_quote_conflict
from ._korean_passages import (
    _ASSERTION, _DENIAL_REQUEST, _NUMERIC_TILDE, _protected_ranges, korean_passage, visible_work_passage,
)
from ._korean_institution import (
    _WORK_MARK, conflicting_publisher, guide_source_title, mentions_word, named_source_index, parse_guide_question,
    parse_word_question, parse_work_question, record_mismatch, word_source_title,
)
from ._korean_work_credit import WorkEvidence, author_lookup, marked_credits, protected_work_title, work_evidence
from ._korean_year_table import TableEvidence, year_table_evidence
from ._korean_table_grounding import COMPARE_RECORD, may_select_record
from .korean_match import auxiliary_terms, compiled_aux_pattern, _source_ranges
from .query_language import (
    _LIGHT_VERB_ENDINGS, query_tokens, quoted_literals, is_request_word, literal_variants,
)
from .query_polarity import denied_spans, MAX_DENIED_SPANS
from ._navigation_evidence import requests_navigation, text_navigation_only
from ._query_scope import observed_scope, resolve_scope, scope_labels as scope_labels
from ._research_handoff import add_read_hints

ENTITY_TYPES = frozenset(("any", "film_tv", "game", "book_comics", "music", "art_heritage",
                          "place", "person_org", "concept_event"))
_GRAMMAR = frozenset(("에", "의", "에서", "관련", "대한", "무엇", "알려줘", "설명", "뜻",
    "어떻게", "어떤", "있는", "하는", "되는", "않아도", "해주세요", "대해", "및", "그리고", "the", "a", "an", "and", "or", "of",
    "to", "for", "in", "on", "what", "how", "is", "are", "please", "about", "explain")) | frozenset(
    "from with by at as was were be been being do does did which who when where can could would should "
    "i we you your my our me it its this that these those have has had will may into through than then "
    "there specific particular use choose".split())
_DEFINITION_MARKERS = frozenset(("뜻", "의미", "무엇", "설명", "알려줘", "뭐"))
_TOKEN = re.compile(r"--[\w-]+|[A-Za-z_][\w]*(?:[.:-][\w-]+)*|\d[\d,]*(?:\.\d+)?(?:[MmKk])?|[^\W_]+")
_SYMBOL_LITERAL = re.compile(rf"[{re.escape(string.punctuation)}]")
_MARKUP = re.compile(r"[\\&<\x60~$*_\[\]|]|(?m:^(?: {4}|\t| {0,3}[#>+=-]| {0,3}[0-9]{1,9}[.)]))")
_COMPLEX_INLINE = re.compile(r"[\\&<>\x60~$*_\[\]|\x00-\x09\x0b-\x1f\ud800-\udfff\ufffe\uffff]")
_BLOCK_START = re.compile(r"(?:[ #+=-]|[0-9]{1,9}[.)])")
_SIMPLE_ATX = re.compile(r"#{1,6} +")
_TABLE_TAG = re.compile(r"<table(?=[\s/>])", re.I)
_NON_PROSE_TAGS = frozenset(("code", "pre", "math", "sup", "sub", "script", "style",
                             "template", "textarea", "head", "iframe", "img"))
_HEADING_TAGS = frozenset(f"h{level}" for level in range(1, 7))
_BLOCK_TAGS = _HEADING_TAGS | {"p", "div", "article", "section", "details", "summary", "aside",
                              "li", "dt", "dd", "blockquote", "figure", "figcaption"}
_HIDDEN_STYLE = re.compile(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.I)
_PROTECTED_TEX = re.compile(
    r"\\\((?:(?!\\[()])[^\n])+\\\)|\\\[[ \t]*\n(?:(?!\\[\[\]])[\s\S])*\\\]"
    r"|\$\$(?:(?!\$\$)[\s\S])+\$\$|(?<![\w$])\$[^\n$]{1,2000}\$(?![\w$])"
)
_SHORT_HANGUL = re.compile(r"[가-힣]{1,2}\Z")
_SHORT_HANGUL_2 = re.compile(r"[가-힣]{2}")
_HANGUL_2_80_RE = re.compile(r"[가-힣]{2,80}")
_CONTRACTION_RE = re.compile(r"\b[A-Za-z]+n['’]t\b")
_HAS_ASCII_ALNUM_RE = re.compile(r"[a-z0-9]")
_HAS_HANGUL_RE = re.compile(r"[가-힣]")
_COMPARISON_RE = re.compile(r"비교|차이|구별|대조|다른\s*점|\b(?:compare|comparison|differences?|versus|vs)\b")
_HEADING_LINE_RE = re.compile(r"(?m)^ {0,3}\#{1,6}[^\n]*")
# ATX closing hashes need preceding whitespace. In "## C#" the hash is
# part of the literal, whereas "## C# ###" has a closing sequence as well.
_ATX_HEADING_RE = re.compile(r"(?m)^ {0,3}(#{1,6})[ \t]++([^\r\n]*?[^ \t\r\n])(?:[ \t]++#+)?[ \t]*+\r?$")
_YEAR_NUMBER = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
_YEAR_LABEL = re.compile(
    r"(?<!\S)(?P<year>(?:19|20)\d{2})(?:년도?(?:에는?|의|은)?)?(?=\s|$|[.,?？](?:\s|$))"
)
_YEAR_REFERENCE = re.compile(
    r"\b(?:published|publication|posted|updated|issued|effective|released|copyright"
    r"|academic|edition|model|code|id|named|titled)\b|게시|발행|발효|시행|적용|공고일|등록일"
    r"|모델|코드|명칭|학년도|\d{1,2}월|[©“”‘’《》『』\x22\x60\[\]]|(?<!\w)'"
)
_YEAR_RANGE_OR_EXCLUSION = re.compile(
    r"\b(?:since|before|after|until|through|onwards?|except|excluding)\b"
    r"|\bnot(?: in)?\s+(?=(?:19|20)\d{2})"
    r"|이전|이후|부터|까지|제외|말고|빼고"
)
_SYMBOL_LABEL = re.compile(r"(?<!\w)(?P<stem>[a-z][a-z0-9_]{0,31})[#+]{1,3}(?![a-z0-9_#+])")
_LABEL_MARKER = re.compile(_YEAR_LABEL.pattern + "|" + _SYMBOL_LABEL.pattern)
# A negated or unavailable label cannot earn extra ranking credit.
# This only disables a bonus and never rejects a candidate.
_UNCONFIRMED_LABEL = re.compile(
    r"아님|아니|아닌|아닙|아냐|없[음는어습다]|않[음는아습다]|미(?:제공|발표|공개|등록|확정|발행)"
    r"|안\s*(?:함|됨)|\b(?:unavailable|missing|not)\b"
)
# Conservative evidence strength only, not morphological rewriting. In
# particular 인/적/장/화 are not endings here: 사회인/사회적/운동장/운동화
# must remain discoverable without certifying 사회/운동 as whole concepts.
_SOURCE_PARTICLES = (r"(?:들)?(?:으로부터|로부터|에게서|한테서|으로서|으로써|로서|로써|"
    r"께서|께|에게|한테|에서|에선|까지|부터|보다|처럼|으로|로|에|을|를|이|가|와|과|랑|의)?"
    r"(?:은|는|도|만|부터|까지|조차|마저|라도){0,2}(?:의)?")
_SOURCE_PREDICATES = (r"이라는|이란|라는|란|이다|입니다|이었다|였다|이고|이며|이지만|이라고|이라면|"
    r"이나|이든|인지|인가|하다|한다|하는|하며|하고|하지만|해서|했다|해요|하세요")
_RIGHT_END = rf"(?=$|[^\w]|(?:{_SOURCE_PARTICLES}|{_SOURCE_PREDICATES})(?!\w))"
_SCHEMA_TYPES = {
    "movie": "film_tv", "tvseries": "film_tv", "tvepisode": "film_tv", "video.movie": "film_tv",
    "videogame": "game", "videogameseries": "game", "book": "book_comics", "comicseries": "book_comics",
    "comicstory": "book_comics", "musicgroup": "music", "musicalbum": "music", "musicrecording": "music",
    "musiccomposition": "music", "visualartwork": "art_heritage", "painting": "art_heritage",
    "sculpture": "art_heritage", "place": "place", "localbusiness": "place", "touristattraction": "place",
    "person": "person_org", "organization": "person_org", "event": "concept_event", "definedterm": "concept_event",
    "museum": "art_heritage", "artgallery": "art_heritage", "exhibitionevent": "art_heritage",
    "exhibition": "art_heritage", "photograph": "art_heritage", "game": "game", "movieseries": "film_tv",
    "tvseason": "film_tv", "comicissue": "book_comics", "bookseries": "book_comics",
    "musicrelease": "music", "musicplaylist": "music", "performinggroup": "music",
    "music.album": "music", "music.song": "music", "music.musician": "music", "music.playlist": "music",
    "video.tv_show": "film_tv", "video.episode": "film_tv", "met.collection_record": "art_heritage"}
# WebDiscovery assigns one-based ranks. Structured discovery batches assign
# their own zero-based ranks before they are merged with web candidates.
_FIRST_PROVIDER_RANK = {"ddgs": 1, "searxng": 1, "openai_web_search": 1,
                        "met": 0, "loc": 0, "internetarchive": 0, "site_map": 0}
_QUOTED_PROSE = re.compile(r'(?m)^[ \t]{0,3}>[^\n]*|"[^"\n]*"|“[^”\n]*”|‘[^’\n]*’|(?<!\w)\'[^\'\n]*\'(?!\w)')
_DOCUMENT_NON_COVERAGE = re.compile(
    r"(?m)(?:^|(?<=[.!?。]))[^\S\n]*"
    r"(?:this[ \t]+(?:article|document|guide|page|report|paper)[ \t]+"
    r"(?:does[ \t]+not|doesn['’]t|will[ \t]+not)[ \t]+"
    r"(?:cover|discuss|explain|address|include|describe|teach)\b[ \t]+(?P<en>[^\n.!?。]{1,160})|"
    r"(?:이|본|해당)(?:(?:[ \t]+[가-힣a-z0-9_]{1,20}){1,2}[ \t]+|[ \t]*)"
    r"(?:안내서?|글|문서|자료|설명|장|절|수업|페이지|보고서|기사|리뷰|가이드|포스트|블로그|칼럼|강의|영상|콘텐츠|해설)"
    r"(?:에서는|은|는)[ \t]+(?P<ko>[^\n.!?。]{1,160}?)"
    r"(?:[ \t]+(?:(?:전혀|일절|별로|그다지|따로|별도로|결코|아예)[ \t]+){0,2}"
    r"(?:다루지|설명하지|해설하지|논하지|포함하지|제공하지|언급하지)[ \t]+않"
    r"(?!(?:(?:는|았|었)?다고[ \t]+(?:볼|할|말할|단정할|보기|말하기)[ \t]*(?:수는?[ \t]*없|어렵|힘들)|"
    r"(?:는|았|었)?다는[ \t]+(?:말|주장|지적|해석|판단)(?:은|는|이|가)[ \t]*(?:사실이[ \t]*아[니닙]|틀[리렸]|맞지[ \t]*않|어렵)|"
    r"는[ \t]+(?:것|건|거)(?:은|는|이|가)?[ \t]*아[니닙]))|"
    r"(?:과|와)(?:는|도)?[ \t]+(?:(?:전혀|아무런?|별|크게|직접적인?)[ \t]+){0,2}"
    r"(?:(?:관계(?:가|는|도)?|관련(?:이|은|도)?)[ \t]*없(?:습니다|어요|아요|다|으며|으나|고|음)|"
    r"무관(?:합니다|해요|하다|하며|하고|함))(?=$|[\s.,;!?。])))"
)


def _normalized(value):
    return unicodedata.normalize("NFC", value).casefold()


def _protected_tex(state, silent):
    match = _PROTECTED_TEX.match(state.src, state.pos, state.posMax)
    if match is None:
        return False
    if not silent:
        state.push("code_inline", "code", 0)
    state.pos = match.end()
    return True


@lru_cache(maxsize=1)
def _literal_parser():
    # Supplied in the runtime by FastMCP's Rich requirement and pinned in
    # the Windows lock. No request text lives on the shared parser.
    from markdown_it import MarkdownIt

    parser = MarkdownIt("commonmark")
    parser.inline.ruler.before("escape", "crawler_protected_tex", _protected_tex)
    return parser


def _simple_visible_markdown(text):
    # A sequence of standalone, single-line paragraphs and ATX headings has
    # no continuation or inline parsing. Match the rendered HTML's block
    # boundaries exactly. Leave everything outside this subset to CommonMark.
    # Stay below libxml's text-node size limit even at four UTF-8 bytes/char.
    if len(text) > 1_000_000 or _COMPLEX_INLINE.search(text):
        return None
    parts, heading_lines = [], set()
    for block in text.rstrip(" \n").lstrip("\n").split("\n\n"):
        heading = _SIMPLE_ATX.match(block)
        prose = (block[heading.end():] if heading else block).rstrip(" ")
        if (not prose or "\n" in prose or "#" in prose or prose != prose.strip()
                or _BLOCK_START.match(prose)):
            return None
        if heading:
            heading_lines.add(1 + 3 * len(parts))
        parts.append(prose)
    return "\n" + "\n\n\n".join(parts) + "\n\n", heading_lines


def _visible_markdown(text, *, reference_url="", references=None, scope_only=False,
                      table_requirements=False, schedule=False):
    """Project authored prose and independent visible cells for literal matching."""
    # Schedule matching distinguishes separate paragraphs from list siblings.
    simple = None if schedule else _simple_visible_markdown(text)
    if simple is not None:
        return simple
    parser = _literal_parser()
    has_tables = "<" in text and _TABLE_TAG.search(text)
    if has_tables:
        env = {}
        tokens = parser.parse(text, env)
        for token in tokens:
            for child in token.children or ():
                if child.type == "html_inline" and _TABLE_TAG.match(child.content):
                    # An inline markup example is not an authored table block.
                    child.content = child.content[:6] + " hidden " + child.content[6:]
        rendered = parser.renderer.render(tokens, parser.options, env)
    else:
        rendered = parser.render(text)
    tree = parse_decoded_html(rendered)
    if tree is None or tree.body is None:
        return "", set()
    parts, heading_lines, line, column = [], set(), 0, 0
    table_visibility = None

    def append(value):
        nonlocal line, column
        if value:
            parts.append(value)
            newlines = value.count("\n")
            line += newlines
            if references is not None:
                column = len(value.rsplit("\n", 1)[-1]) if newlines else column + len(value)

    def append_table(node, public):
        from ._table_source import MAX_TABLE_MARKDOWN_CHARS, TableVisibility, visible_cells

        nonlocal table_visibility
        append("\n\x00\n")
        # Document scope is resolved separately from source-bound cells and
        # their applicable labels. Literal requirements still see cells only.
        if public and not scope_only and len(text) <= MAX_TABLE_MARKDOWN_CHARS:
            if table_visibility is None:
                table_visibility = TableVisibility(tree, text, parser, _PROTECTED_TEX)
            for cell in visible_cells(node, _PROTECTED_TEX, table_visibility):
                append(cell)
                append("\n\x00\n")

    def visit(node, paragraph=None, public=True):
        tag = node.tag
        # A table's heading can establish scope, but is not a required literal
        # in its data. A standalone link elsewhere establishes neither.
        if (table_requirements and tag in _HEADING_TAGS
                or (table_requirements or scope_only and has_tables) and tag == "a"
                and paragraph is not None and len(paragraph) == 1 and paragraph[0] is node
                and not (paragraph.text or "").strip() and not (node.tail or "").strip()):
            append("\n")
            return
        if schedule and (tag == "a" or node.get("aria-hidden", "").lower() == "true"):
            append("\x00")
            return
        if scope_only and tag in {"nav", "footer", "aside", "blockquote"}:
            append("\x00" if schedule else "\n")
            return
        if tag == "table":
            append_table(node, public)
            return
        if tag in _NON_PROSE_TAGS or "hidden" in node.attrib or _HIDDEN_STYLE.search(node.get("style", "")):
            # A match cannot cross a protected element.
            append("\x00")
            return
        if tag == "p":
            paragraph = node
        public = public and tag not in {"nav", "footer", "aside"}
        if tag == "a" and public and paragraph is not None and references is not None:
            symbol = _inline_api_reference(node, paragraph, reference_url)
            if symbol:
                references.setdefault(symbol, []).append((node.get("href", ""), line, column))
                append(symbol)
                return
        if tag in _BLOCK_TAGS or tag in {"br", "hr"}:
            append("\n")
        if tag in _HEADING_TAGS:
            heading_lines.add(line)
        if tag == "details" and "open" not in node.attrib:
            summary = node.find("summary")
            if summary is not None:
                visit(summary, paragraph, public)
            for table in node.xpath(".//table[not(ancestor::summary) and not(ancestor::table)]"):
                append_table(table, public)
        else:
            append(node.text)
            for child in node:
                visit(child, paragraph, public)
                append(child.tail)
        if tag in _BLOCK_TAGS:
            append("\n")
        if schedule and tag in {"p", "hr"}:
            append("\x00\n")

    visit(tree.body)
    return "".join(parts), heading_lines


_API_SYMBOL = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*\Z", re.ASCII)
_VERSION_PATH = re.compile(r"/(?:v)?(\d+\.\d+(?:\.\d+)?)(?=/|$)")


def _inline_api_reference(node, paragraph, source_url):
    """A linked code identifier to its own anchor in this version's docs."""
    if len(node) != 1 or node.text or node[0].tag != "code" or node[0].tail or len(node[0]):
        return None
    code = node[0]
    symbol = code.text or ""
    if ("hidden" in code.attrib or _HIDDEN_STYLE.search(code.get("style", ""))
            or not _API_SYMBOL.fullmatch(symbol)):
        return None
    try:
        source = urlsplit(source_url)
        target = urlsplit(node.get("href", ""))
    except ValueError:
        return None
    version = _VERSION_PATH.search(source.path)
    target_version = _VERSION_PATH.search(target.path)
    if (source.scheme != "https" or source.netloc != target.netloc
            or source.scheme != target.scheme or not version or not target_version
            or source.path[:version.end()] != target.path[:target_version.end()]
            or target.query or target.fragment not in {symbol, "class-" + symbol, "function-" + symbol}):
        return None
    # Standalone label/linked code and headings do not establish a proposition.
    prose = " ".join([paragraph.text or "", *(child.tail or "" for child in paragraph)])
    if len(_tokens(prose)) < 5 or not re.search(r"[.!?。！？]\s*$", prose):
        return None
    return symbol


def inline_api_evidence(text, source_url, terms):
    if not terms or not _VERSION_PATH.search(source_url) or "[`" not in text:
        return {}
    references = {}
    visible, headings = _visible_markdown(text, reference_url=source_url, references=references)
    view = PreparedText(visible, heading_lines=headings)
    lines = visible.split("\n")
    starts, cursor = [], 0
    for line in view.normalized.split("\n"):
        starts.append(cursor)
        cursor += len(line) + 1
    evidence = {}
    for term in terms:
        for symbol, links in references.items():
            if _normalized(symbol) != _normalized(term):
                continue
            for url, number, column in links:
                start = starts[number] + len(_normalized(lines[number][:column]))
                if not view.denied(start, start + len(symbol)):
                    evidence[term] = url
                    break
    return evidence


def _validated(value, name, maximum, *, query_whitespace=False):
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum or len(value) > maximum
            or any(unicodedata.category(char) in {"Cc", "Cf", "Cs"}
                   and not (query_whitespace and char in "\r\n\t") for char in value)):
        raise ValueError(f"{name} must contain 1..{maximum} characters without control characters.")
    return value


def _hints(value, name, maximum):
    if value is None:
        return ()
    if not isinstance(value, list) or not 1 <= len(value) <= maximum:
        raise ValueError(f"{name} must contain 1..{maximum} strings.")
    return tuple(dict.fromkeys(_validated(item, name, 80).strip() for item in value))


def _tokens(value):
    return query_tokens(value)


def _core(tokens, maximum, *, preserve=()):
    candidates = []
    has_marker = False
    for value in tokens:
        if not isinstance(value, str):
            raise ValueError("tokens must contain strings.")
        value = _normalized(value).strip()
        if not value:
            continue
        variants = literal_variants(value)
        request_word = is_request_word(value)
        has_marker |= request_word or any(form in _DEFINITION_MARKERS for form in variants)
        if len(value) > 80:
            continue
        functional = (value in _GRAMMAR or request_word
                      or any(form in _GRAMMAR or is_request_word(form) for form in variants[1:]))
        if not functional or value in preserve:
            definition = value not in preserve and (value == "정의" or "정의" in variants[1:])
            candidates.append((value, definition))
    other_content = any(not definition for _, definition in candidates)
    result, seen = [], set()
    for index, (value, definition) in enumerate(candidates):
        if definition and other_content:
            if has_marker or (index == len(candidates) - 1 and index >= 2 and candidates[index - 1][0].endswith("의")):
                continue
        key = "1000000" if value in {"1m", "1,000,000", "1000000"} else value
        if key not in seen:
            result.append(value)
            seen.add(key)
        if len(result) >= maximum:
            break
    return tuple(result)


def _alias_forms(raw, *, short=False, protected=False):
    forms = list(literal_variants(raw, protected=protected))
    # A one-syllable stem is allowed only in an adjacent multiword Hangul
    # phrase, e.g. 엘든 링의. Bare names keep the conservative language rules.
    term = _normalized(raw)
    if not protected and short and _SHORT_HANGUL_2.fullmatch(term) and term[-1] in "의은는":
        forms.append(term[:-1])
    return tuple(dict.fromkeys(forms))


def _alias_table(sources):
    rows = {}
    for source in sources:
        source = unicodedata.normalize("NFC", source)
        raw_words = list(islice(_TOKEN.finditer(source), 128))
        raw_by_token = {token: match.group() for match in raw_words for token in query_tokens(match.group())}
        explicit = {token for literal in quoted_literals(source) for token in query_tokens(literal)}
        words = query_tokens(source)
        for index, term in enumerate(words):
            raw = raw_by_token.get(term, term)
            short = index > 0 and bool(_HANGUL_2_80_RE.fullmatch(words[index - 1]))
            rows.setdefault(term, _alias_forms(raw, short=short, protected=term in explicit))
        if "not" in words:
            for match in islice(_CONTRACTION_RE.finditer(source), 8):
                original = match.group().casefold()
                rows["not"] = tuple(dict.fromkeys((*rows.get("not", ("not",)),
                    original.replace("’", "'"), original.replace("'", "’"))))
    return tuple(rows.items())


@dataclass(frozen=True)
class QueryPlan:
    raw_query: str
    core_terms: tuple[str, ...]
    core_phrases: tuple[str, ...]
    context_terms: tuple[str, ...]
    must_include: tuple[str, ...]
    exclude_terms: tuple[str, ...]
    entity_type: str
    clarity: str
    provider_query: str
    _term_aliases: tuple = field(default=(), repr=False)
    profile_aliases: tuple = field(default=(), repr=False)
    provider_query_whitespace_folded: bool = False
    provider_query_too_long: bool = False
    _context_text: str = field(default="", repr=False)
    _scoped: bool = field(default=False, repr=False)

    @cached_property
    def navigation_requested(self):
        return requests_navigation(self.raw_query, self._context_text)

    @cached_property
    def comparison_requested(self):
        return bool(_COMPARISON_RE.search(_normalized(self.raw_query)))

    @cached_property
    def _passage_cache(self):
        # Per reading request only. Never serialize or globally cache source text.
        return {}

    @cached_property
    def _work_windows(self):
        # Keep required offsets even when the ordinary scan cache is full.
        return {}

    def _work_window(self, body, expired):
        # A precomputed alignment can be reused with a new query plan.
        if body not in self._work_windows:
            _work_reading(self.raw_query, body, plan=self, expired=expired)
        return self._work_windows.get(body)

    @cached_property
    def scope_request(self):
        # Keep the complete validated context locally. Its token budget is for ranking only.
        return resolve_scope(self.raw_query, self._context_text, self.must_include,
                             self.exclude_terms, _comparison_query(self))

    @cached_property
    def word_question(self):
        if (self.clarity == "explicit" and not self.profile_aliases and not _PREDICATE_HOLD.search(self.raw_query)
                and not self.scope_request.kinds and not self.scope_request.conflicts
                and not _comparison_query(self)):
            return parse_word_question(self.raw_query)
        return None

    @cached_property
    def _weekday_request(self):
        # Only a simple question about one weekday and an explicit time field.
        # Keep quoted literals, dates, ranges and intent constraints unchanged.
        if not any("요일" in term for term in self.core_terms):
            return None
        query = _normalized(self.raw_query)
        if (self.must_include or self.exclude_terms or self._context_text or self.profile_aliases
                or self.entity_type != "any" or self.scope_request.kinds or _comparison_query(self)
                or not re.fullmatch(r"[가-힣\s?？]+", query) or query.count("요일") != 1
                or _YEAR_RANGE_OR_EXCLUSION.search(query) or _PREDICATE_HOLD.search(query)
                or _SCHEDULE_HOLD.search(query)):
            return None
        day = next((t for t in self.core_terms if re.fullmatch(r"[월화수목금토일]요일(?:에는?|은|의)?", t)), None)
        if not day or self.navigation_requested:
            return None
        for i, term in enumerate(self.core_terms):
            for form in _forms(term, self):
                fields = (term,)
                if form in {"시간", "시간표"} and i and self.core_terms[i - 1] != day:
                    fields = (self.core_terms[i - 1], term)
                    form = fields[0] + form
                if label := re.fullmatch(r"([가-힣]{2,12})(시간표?)", form):
                    return day, fields, re.compile(
                        rf"(?<![\w.-]){label[1]}[ \t]{{0,4}}{label[2]}(?:은|는)?(?:[ \t]*[:：]|(?=\s|$))"
                    )
        return None

    @cached_property
    def _alias_lookup(self):
        return _alias_map(self._term_aliases)

    @cached_property
    def _symbol_phrases(self):
        return frozenset(term for term in quoted_literals(self.raw_query) if _SYMBOL_LITERAL.search(term))

    def as_dict(self):
        return {"raw_query": self.raw_query, "core_terms": list(self.core_terms),
            "core_phrases": list(self.core_phrases), "context_terms": list(self.context_terms),
            "must_include": list(self.must_include), "exclude_terms": list(self.exclude_terms),
            "entity_type": self.entity_type, "clarity": self.clarity, "provider_query": self.provider_query,
            "provider_query_whitespace_folded": self.provider_query_whitespace_folded,
            "provider_query_too_long": self.provider_query_too_long,
            **({"profile_aliases": {term: list(values) for term, values in self.profile_aliases}}
               if self.profile_aliases else {})}


def build_query_plan(query, *, context=None, must_include=None, exclude_terms=None,
                     entity_type="any", scoped=False, tokens=None, aliases=None) -> QueryPlan:
    """Plan raw independent concepts; compatibility ``tokens`` adds no concepts.

    ``aliases`` is a caller-owned profile contract, not an inferred ontology.
    Matching inflections and aliases never change the query or source text.
    """
    query = _validated(query, "query", 2000, query_whitespace=True)
    if context is not None:
        context = _validated(context, "context", 200)
    if not isinstance(entity_type, str) or entity_type not in ENTITY_TYPES:
        raise ValueError("entity_type is not supported.")
    if type(scoped) is not bool:
        raise ValueError("scoped must be a boolean.")
    if tokens is not None and not isinstance(tokens, (list, tuple, set, frozenset)):
        raise ValueError("tokens must be a bounded sequence of strings.")
    if tokens is not None and any(not isinstance(item, str) for item in islice(tokens, 128)):
        raise ValueError("tokens must contain strings.")
    # Compatibility-only argument: ranker expansions are not independent ideas.
    base = _tokens(query)[:128]
    quoted = quoted_literals(query)
    explicit_tokens = {term for phrase in quoted for term in _tokens(phrase)}
    core = _core(base, 32, preserve=explicit_tokens)
    if not core and base:
        # Standalone grammar words can also be exact programming identifiers.
        non_request = tuple(dict.fromkeys(_normalized(term).strip() for term in base
                                          if isinstance(term, str) and 0 < len(term.strip()) <= 80
                                          and not is_request_word(term)))[:32]
        core = non_request or tuple(dict.fromkeys(_normalized(term).strip() for term in base
                                                if isinstance(term, str) and 0 < len(term.strip()) <= 80))[:32]
    context_core = _core(_tokens(context or ""), 8)
    must, exclude = _hints(must_include, "must_include", 6), _hints(exclude_terms, "exclude_terms", 8)
    raw_core = [token for token in _tokens(query) if token in core]
    phrases = tuple(dict.fromkeys([*quoted, *(" ".join(pair) for pair in zip(raw_core, raw_core[1:]))]))[:8]
    explicit = bool(context or must or exclude or entity_type != "any" or scoped or quoted)
    clarity = "explicit" if explicit else "multi_term" if len(core) >= 2 else "ambiguous_bare"
    provider = " ".join(query.split())
    whitespace_folded = provider != query
    if len(core) == 1 and (context_core or must):
        additions = [term for term in (*context_core, *_core(_tokens(" ".join(must)), 8)) if not _contains(provider, term)]
        for term in list(dict.fromkeys(additions))[:2]:
            provider += " " + term
    term_aliases = dict(_alias_table((query, context or "", *must, *exclude)))
    profile = []
    if aliases is not None:
        if not isinstance(aliases, dict) or len(aliases) > 8:
            raise ValueError("aliases must be a dictionary of at most 8 concepts.")
        for term, values in aliases.items():
            term = _normalized(_validated(term, "alias concept", 80))
            if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= 4:
                raise ValueError("Each alias concept must have 1..4 literal aliases.")
            values = tuple(dict.fromkeys(_normalized(_validated(value, "literal alias", 80)) for value in values))
            term_aliases[term] = tuple(dict.fromkeys((*term_aliases.get(term, (term,)), *values)))
            profile.append((term, values))
    # Profile aliases chain through the same single-concept inflection forms.
    if profile:
        for concept in dict.fromkeys((*core, *context_core, *must, *exclude)):
            forms = term_aliases.get(concept, (concept,))
            expanded = [alias for key, values in profile if key in forms for alias in values]
            if expanded:
                term_aliases[concept] = tuple(dict.fromkeys((*forms, *expanded)))
    return QueryPlan(query, core, phrases, context_core, must, exclude, entity_type, clarity, provider,
        tuple(term_aliases.items()), tuple(profile), whitespace_folded, len(provider) > 500,
        _context_text=context or "", _scoped=scoped)


@lru_cache(maxsize=256)
def _alias_map(term_aliases: tuple) -> dict[str, tuple[str, ...]]:
    return dict(term_aliases)


@lru_cache(maxsize=1024)
def _pattern(term):
    term = _normalized(term)
    if term in {"1m", "1000000", "1,000,000", "1 million"}:
        return r"(?<!\w)(?:1m|1000000|1,000,000|1\s+million)(?!\w)"
    pattern = r"[ \t]{0,4}".join(re.escape(part) for part in term.split())
    if _HAS_ASCII_ALNUM_RE.search(term) and not _HAS_HANGUL_RE.search(term):
        pattern = r"(?<![a-z0-9_])" + pattern + r"(?![a-z0-9_])"
    if term.startswith("\\"):
        pattern = r"(?<!\\)" + pattern
    if term.endswith("\\"):
        pattern += r"(?!\\)"
    return pattern


@lru_cache(maxsize=1024)
def _compiled_pattern(term):
    return re.compile(_pattern(term))


@lru_cache(maxsize=1024)
def _compiled_right_pattern(pattern):
    return re.compile("(?:" + pattern + ")" + _RIGHT_END)


def _forms(term, plan):
    normalized = _normalized(term)
    return plan._alias_lookup.get(normalized, (normalized,)) if plan else (normalized,)


def _patterns(term, plan, *, right_bounded=False):
    parts = term.split()
    part_forms = tuple(_forms(part, plan) for part in parts) if len(parts) > 1 else ()
    return _compiled_patterns(_forms(term, plan), part_forms, bool(_HAS_HANGUL_RE.search(term)), right_bounded)


@lru_cache(maxsize=1024)
def _compiled_patterns(forms, part_forms, hangul, right_bounded):
    # Keys contain only the exact term and component forms, never input text.
    patterns = []
    if part_forms:
        options = ["(?:" + "|".join(re.escape(form) for form in variants) + ")" for variants in part_forms]
        pattern = r"[ \t]{0,4}".join(options)
        if not hangul and not right_bounded:
            pattern = r"(?<![a-z0-9_])" + pattern + r"(?![a-z0-9_])"
        if forms[0].startswith("\\"):
            pattern = r"(?<!\\)" + pattern
        if forms[0].endswith("\\"):
            pattern += r"(?!\\)"
        patterns.append(_compiled_right_pattern(pattern) if right_bounded else re.compile(pattern))
    compile_aux = _compiled_right_pattern if right_bounded else compiled_aux_pattern
    for form in forms:
        patterns.append(_compiled_right_pattern(_pattern(form)) if right_bounded else _compiled_pattern(form))
        compact = "".join(form.split())
        patterns.extend(compile_aux(aux.pattern) for aux in auxiliary_terms(form)
                        if "".join(aux.literal.split()) == compact)
    return tuple(dict.fromkeys(patterns))


def _match_spans(text, term, plan=None, *, limit=32, normalized=False, right_bounded=False):
    """Shared bounded positions in NFC/casefold text; never source offsets."""
    normalized = text if normalized else _normalized(text)
    patterns = _patterns(term, plan, right_bounded=right_bounded)
    if limit == 1:
        first = min((match.span() for pattern in patterns if (match := pattern.search(normalized))), default=None)
        return [first] if first is not None else []
    found = {match.span() for pattern in patterns for match in islice(pattern.finditer(normalized), limit)}
    return sorted(found)[:limit]


def _contains(text, term, plan=None, *, normalized=False):
    text = text if normalized else _normalized(text)
    return any(pattern.search(text) for pattern in _patterns(term, plan))


def _must_match_term(term):
    """Use outer quotes as delimiters while preserving the caller's term."""
    closing_quote = {'"': '"', "'": "'", "“": "”", "‘": "’"}.get(term[0])
    if closing_quote and term.endswith(closing_quote) and (inner := term[1:-1].strip()):
        return inner
    return term


def _matched(text, terms, plan=None, *, normalized=False):
    text = text if normalized else _normalized(text)
    return [term for term in terms if _contains(text, term, plan, normalized=True)]


def _right_bounded_match(text, term, plan):
    return any(pattern.search(text) for pattern in _patterns(term, plan, right_bounded=True))


def _weak_short_terms(text, terms, plan, *, normalized=False):
    """Short prefix-only matches keep recall but cannot certify topic support."""
    short = [term for term in terms if any(_SHORT_HANGUL.fullmatch(form) for form in _forms(term, plan))]
    if not short:
        return []
    if not normalized:
        text = _normalized(text)
    weak = [term for term in short if _contains(text, term, plan, normalized=True)
            and not _right_bounded_match(text, term, plan)]
    if not weak:
        return []
    # Exact compact multi-concept phrases (사회운동, 엘든링, 등운동) retain
    # strength. A different matched pair cannot excuse an unrelated prefix.
    whole = " ".join(plan.core_terms)
    context_phrases = [" ".join(plan.context_terms), *plan.must_include]
    context_phrases.extend(" ".join(pair) for pair in zip(plan.context_terms, plan.context_terms[1:]))
    for term in weak:
        for core in plan.core_terms[:8]:
            if core != term:
                context_phrases.extend((term + " " + core, core + " " + term))
    for phrase in dict.fromkeys([whole, *plan.core_phrases, *context_phrases]):
        if len(_tokens(phrase)) < 2:
            continue
        contained = [term for term in weak if _contains(phrase, term, plan)]
        if contained and _right_bounded_match(text, phrase, plan):
            weak = [term for term in weak if term not in contained]
        if not weak:
            break
    return weak


_SOURCE_WORD_END = r"(?=\s|$|[.,!?。！？](?!\S))"
_SOURCE_LIGHT_VERB = re.compile(
    r"(?<!\S)([가-힣]{2})(?:" + "|".join(_LIGHT_VERB_ENDINGS) + ")" + _SOURCE_WORD_END
)
# Some negative constructions describe facts outside the topical denial detector.
_PREDICATE_HOLD = re.compile(
    r"않|없|아니|아닌|아님|아닙|(?:하|되)지(?!\w)|(?<!\w)(?:안|못)(?:[되됐됩돼하했합해]|(?!\w))"
)


_CORRECTION = re.compile(r"정정|수정(?!일)|오류|오타|무효|폐기|철회|잘못|틀렸|보류|미정|미확정|단위|환산|예시|참고용")
_STATEMENT_REF = re.compile(
    r"(?<!\w)(?:위|아래|앞|뒤|해당|상기|전술|기존|이전|이|그) *(?:의 *)?(?:내용|안내|설명|표|문구|정보|사항|것)"
)
_TIME_CUE = re.compile(r"요일|시간|시각|일정|운영|영업|적용|개[관장방]|폐[관장]|휴[관무장점]|오[전후]|\d{1,2} *[:시]")


def _independent_denials(view, plan, *, schedule=False):
    """Only a separate, unrelated paragraph may contain a topical denial.

    Check complete source paragraphs in the denial index's own coordinates.
    Never make a positive sentence by erasing the denied object.
    """
    if not view.complete or _STATEMENT_REF.search(view.denied_text):
        return False
    cursor = 0
    for end in re.finditer(r"\n[ \t\r]*\n|\Z", view.normalized):
        paragraph = view.normalized[cursor:end.start()]
        denied = view.denied(cursor, end.start())
        cursor = end.end()
        if denied:
            if (_MARKUP.search(paragraph) or _matched(paragraph, plan.core_terms, plan, normalized=True)
                    or schedule and _TIME_CUE.search(paragraph)):
                return False
        elif _PREDICATE_HOLD.search(paragraph):
            return False
        if _CORRECTION.search(paragraph):
            return False
    return True


def _predicate_sentences(prose):
    # The ordinary short-term index also sees code, headings and quotations.
    if _MARKUP.search(prose):
        prose, headings = _visible_markdown(prose, scope_only=True, schedule=True)
        if headings:
            prose = "\n".join("\x00" if i in headings else line for i, line in enumerate(prose.split("\n")))
        prose = prose.replace("\n\x00\n", "\n\n")
    for paragraph in re.split(r"\n[ \t]*\n", _QUOTED_PROSE.sub("\x00", prose)):
        if not re.search(r"""["'“”‘’《》『』「」|\x00]""", paragraph):
            yield from re.split(r"(?<=[.!?。！？])\s+", paragraph)


def _weak_source_terms(text, terms, plan, source):
    """A freestanding predicate needs an independent concept in the same prose sentence."""
    weak = _weak_short_terms(text, terms, plan, normalized=True)
    # Keep the supplementary match out of metadata, literal requirements,
    # context, comparisons and queries carrying identifiers or scope labels.
    if (not weak or source is None or len(terms) < 2
            or plan.must_include or plan.exclude_terms or plan._context_text or plan.profile_aliases
            or plan.entity_type != "any" or plan.scope_request.kinds or _comparison_query(plan)
            or not re.fullmatch(r"[가-힣\s?!。！？]+", _normalized(plan.raw_query))):
        return weak
    stems = {term: form for term in weak for form in _forms(term, plan)
             if _SHORT_HANGUL_2.fullmatch(form)}
    nouns = set(stems.values())
    prose = source.normalized
    if (not nouns or len(prose) > 256_000
            or not any(m[1] in nouns for m in _SOURCE_LIGHT_VERB.finditer(prose))
            or source.ranges and not _independent_denials(source, plan)):
        return weak
    anchors = [compiled_aux_pattern(r"(?<!\S)" + re.escape(form) + _SOURCE_PARTICLES + _SOURCE_WORD_END)
               for term in terms if term not in weak and nouns.isdisjoint(_forms(term, plan))
               for form in _forms(term, plan) if len(form) >= 2]
    if not anchors:
        return weak
    for sentence in _predicate_sentences(prose):
        hits = {m[1] for m in _SOURCE_LIGHT_VERB.finditer(sentence) if m[1] in nouns}
        if (hits and not _PREDICATE_HOLD.search(sentence) and any(p.search(sentence) for p in anchors)
                and (not source.ranges or all(_contains(sentence, t, plan, normalized=True) for t in plan.core_terms))):
            weak = [term for term in weak if stems.get(term) not in hits]
            if not weak:
                break
    return weak


def _comparison_query(plan):
    return plan.comparison_requested


def requested_section_scope(plan):
    """Independent scope sets for the reader. Preserve correlated targets on the plan."""
    requested = {kind: set(values) for kind, values in plan.scope_request.wanted.items()}
    pairs = re.findall(r"《([^》\n]{3,100})》|『([^』\n]{3,100})』", plan.raw_query)
    if len(pairs) == 2 and (_comparison_query(plan) or re.search(r"판본|발매|editions?", plan.raw_query, re.I)):
        requested["title"] = {_scope_title(one or other) for one, other in pairs}
        if re.search(r"음반|\balbums?\b|\bLP\b", " ".join((plan.raw_query, *plan.context_terms)), re.I):
            requested["record_format"] = {"album"}
    return requested


def _scope_title(text):
    return " ".join(re.findall(r"[^\W_]+", _normalized(text)))


def scope_title_matches(label, titles):
    text = " " + _scope_title(label) + " "
    return {title for title in titles if " " + title + " " in text}


class PreparedText:
    """Request-local normalized index with sparse denial/heading coordinates.

    No global text cache and no replacement of the preserved source. Positive
    masking is lazy; support checks need neither a prose nor a denied copy.
    """
    def __init__(self, text, *, markdown=False, heading_lines=None, literal_source=None, _observations=None):
        self.normalized = _normalized(text)
        self._markdown = literal_source if literal_source is not None else text if markdown else None
        self._heading_lines = heading_lines
        observations = denied_spans(self.normalized) if _observations is None else _observations
        self.ranges = []
        self.non_coverage_ranges = []
        self.sense_negation_ranges = []
        for left, right, kind in observations:
            if self.ranges and left <= self.ranges[-1][1]:
                self.ranges[-1] = (self.ranges[-1][0], max(right, self.ranges[-1][1]))
            else:
                self.ranges.append((left, right))
            target = self.non_coverage_ranges if kind == "non_coverage" else self.sense_negation_ranges
            if target and left <= target[-1][1]:
                target[-1] = (target[-1][0], max(right, target[-1][1]))
            else:
                target.append((left, right))
        self._ends = [right for _, right in self.ranges]
        self.complete = len(observations) < MAX_DENIED_SPANS
        self._sense_relaxed = False

    def relax_sense_negation_spans(self, allowed_spans):
        if not self.sense_negation_ranges or not allowed_spans:
            return self
        obs = [(left, right, "non_coverage") for left, right in self.non_coverage_ranges]
        removed = 0
        for left, right in self.sense_negation_ranges:
            if any(left < a_right and a_left < right for a_left, a_right in allowed_spans):
                removed += 1
            else:
                obs.append((left, right, "sense_negation"))
        if not removed:
            return self
        obs.sort(key=lambda item: (item[0], item[1]))
        view = PreparedText(
            self.normalized,
            heading_lines=self._heading_lines,
            literal_source=self._markdown,
            _observations=obs,
        )
        view.complete = self.complete
        view._sense_relaxed = True
        return view

    @cached_property
    def headings(self):
        if self._heading_lines is None:
            return [match.span() for match in _HEADING_LINE_RE.finditer(self.normalized)]
        offset, headings = 0, []
        for number, visible in enumerate(self.normalized.split("\n")):
            if number in self._heading_lines:
                headings.append((offset, offset + len(visible)))
            offset += len(visible) + 1
        return headings

    @property
    def literal_view(self):
        return self._rendered_literal_view or self

    @cached_property
    def _rendered_literal_view(self):
        if self._markdown is None or not _MARKUP.search(self._markdown):
            return None
        visible, headings = _visible_markdown(self._markdown)
        return PreparedText(visible, heading_lines=headings)

    @cached_property
    def schedule_prose(self):
        return _visible_markdown(self.normalized, scope_only=True, schedule=True)

    @cached_property
    def _heading_starts(self):
        return [left for left, _ in self.headings]

    def denied(self, start, end):
        index = bisect_right(self._ends, start)
        return index < len(self.ranges) and self.ranges[index][0] < end

    def heading(self, start, end):
        index = bisect_left(self._heading_starts, end) - 1
        return index >= 0 and self.headings[index][1] > start

    @cached_property
    def positive(self):
        if not self.ranges:
            return self.normalized
        fragments, cursor = [], 0
        for left, right in self.ranges:
            fragments.extend((self.normalized[cursor:left], " " * (right - left)))
            cursor = right
        fragments.append(self.normalized[cursor:])
        return "".join(fragments)

    @cached_property
    def prose_positive(self):
        if not self.headings:
            return self.positive
        return _HEADING_LINE_RE.sub(lambda match: " " * len(match.group()), self.positive)

    @cached_property
    def denied_text(self):
        return "\n\x00\n".join(self.normalized[left:right] for left, right in self.ranges)

    @cached_property
    def authored_denial_ranges(self):
        return self._authored_subset(self.ranges)

    @cached_property
    def authored_non_coverage_ranges(self):
        return self._authored_subset(self.non_coverage_ranges)

    @cached_property
    def authored_sense_negation_ranges(self):
        return self._authored_subset(self.sense_negation_ranges)

    def _authored_subset(self, span_list):
        ranges = iter(span_list)
        current = next(ranges, None)
        authored = []
        for quote in _QUOTED_PROSE.finditer(self.normalized):
            while current and current[0] < quote.end():
                # A quoted name can be the object of the author's own denial.
                if not (quote.start() + 1 < current[0] and current[1] <= quote.end()):
                    authored.append(current)
                current = next(ranges, None)
            if current is None:
                break
        if current is not None:
            authored.append(current)
            authored.extend(ranges)
        return authored

    def __getitem__(self, name):
        return getattr(self, name)


def _polarity_view(text, *, markdown=False):
    return text if isinstance(text, PreparedText) else PreparedText(text, markdown=markdown)


def _support(view, terms, plan):
    if not view.ranges:
        return _matched(view.normalized, terms, plan, normalized=True), []
    positive, denied_only = [], []
    for term in terms:
        spans = _match_spans(view.normalized, term, plan, normalized=True)
        affirmative = [span for span in spans if not view.denied(*span)]
        # A homonym heading alone cannot cancel a prose topic denial.
        if any(not view.heading(*span) for span in affirmative):
            positive.append(term)
        elif _contains(view.denied_text, term, plan, normalized=True):
            # A capped positional sample must not hide a later affirmative
            # definition after many denials or repeated headings.
            if _contains(view.prose_positive, term, plan, normalized=True):
                positive.append(term)
            else:
                denied_only.append(term)
        elif affirmative:
            positive.append(term)
    return positive, denied_only


# Match the entire list and its own interval, never the isolated syllable 수.
# A second interval may follow an admission cutoff in the same paragraph.
_CLOCK = (r"(?:오[전후][ \t]*(?:0?[1-9]|1[0-2])|[01]?[0-9]|2[0-3])"
          r"(?::[0-5][0-9]|시(?:[ \t]?[0-5]?[0-9]분)?)")
_CLOCK_INTERVAL = re.compile(rf"{_CLOCK}[ \t]*(?:[-~∼～–—]|부터)[ \t]*{_CLOCK}")
_WEEKDAY_NAMES = re.compile(r"(?P<days>[월화수목금토일](?:[ \t]{0,3}[,，·ㆍ、][ \t]{0,3}[월화수목금토일]){0,6})요일")
_WEEKDAY_ROW = re.compile(
    r"(?:매주[ \t]+)?" + _WEEKDAY_NAMES.pattern + r"(?:에는?|은|마다)?(?:[ \t]*[:：][ \t]*|[ \t]+)"
    + _CLOCK_INTERVAL.pattern + r"(?:까지)?(?:입니다|이다)?(?=$|[\s(.,;!?])"
    r"[ \t]*(?:\([^()]{1,32}\))?[ \t,;]*"
)
_SCHEDULE_CLOSED = re.compile(r"제외|말고|빼고|휴관|휴무|중단|취소|불가|미운영|미개방|휴점|닫음")
_SCHEDULE_HOLD = re.compile(_SCHEDULE_CLOSED.pattern + r"""|[|\x00"'“”‘’《》『』「」]""")


_ORDINAL_QUESTION = re.compile(
    r"(?P<source>[가-힣]{3,32}) (?P<field>[가-힣]{2,12}?)(?:[을를] (?:살펴)?보면|에 따르면|에서) "
    r"(?P<term>(?P<number>제[1-9][0-9]{0,2})(?P<name>[가-힣]{2,24})[은는]) "
    r"언제 (?:[가-힣]{1,10}[을를] )?[가-힣]{1,16}(?:나요|습니까|어요|죠|나|니|는가)[?？]?"
)
_HISTORY_HOLD = re.compile(
    r"단위|미정|보류|예정|정정|무산|철거|폐[관쇄장업]|닫|중지|연기|가정|예시|[※†‡]"
    r"|[0-9]{4}년?\s*[-~∼～–—]\s*[0-9]{2,4}"
)
_HISTORY_DATE = re.compile(r"([0-9]{4})\. ?([0-9]{1,2})\. ?([0-9]{1,2})\.? (.{1,120})")


def ordinal_history_question(plan, title):
    """A named source and a single ordinal subject, never a general particle alias."""
    if (plan.must_include or plan.exclude_terms or plan._context_text or plan.profile_aliases
            or plan.entity_type != "any" or plan.scope_request.kinds or plan.scope_request.conflicts):
        return None
    question = _ORDINAL_QUESTION.fullmatch(" ".join(_normalized(plan.raw_query).split()))
    if (question and question["term"] in plan.core_terms and question["source"] == _normalized(title)
            and not plan.navigation_requested and not _comparison_query(plan)):
        return question


def ordinal_history_term(question, value, context):
    """Read repeated dated entries in one visible cell without inferring which date answers 'when'."""
    if conflicting_publisher(context, question["source"]):
        return None
    value = _normalized(value)
    text = "\n".join((question[0], value, _normalized(context)))
    if any(pattern.search(text) for pattern in (
            _PREDICATE_HOLD, _UNCONFIRMED_LABEL, _COMPARISON_RE, _YEAR_RANGE_OR_EXCLUSION,
            _SCHEDULE_HOLD, _HISTORY_HOLD)):
        return None
    event = re.compile(rf"(?:([가-힣]{{2,32}}) )?{question['number']} ?{question['name']} "
                       r"([가-힣]{2,24}(?: [가-힣]{1,24}){0,5})")
    dates, actions = set(), set()
    for line in filter(None, value.splitlines()):
        entry = _HISTORY_DATE.fullmatch(line)
        if not entry:
            return None
        try:
            day = date(int(entry[1]), int(entry[2]), int(entry[3]))
        except ValueError:
            return None
        # Keep an unrelated preliminary milestone in the original row, but
        # never join a date to another line, ordinal, identifier or unit.
        if re.fullmatch(r"[가-힣 ]+(?:\([0-9]{1,2}[가-힣]{1,4}\)[가-힣 ]+)?", entry[4]):
            continue
        hit = event.fullmatch(entry[4])
        if (not hit or hit[1] and not question["source"].startswith(hit[1])
                or re.search(r"(?<!\w)(?:미|안 |못 |계획)", hit[2]) or hit[2] in actions):
            return None
        dates.add(day)
        actions.add(hit[2])
    if len(dates) >= 2:
        return question["term"]


_SCHEDULE_DATE = re.compile(r"[0-9]{1,4} *(?:년|월|일)|[0-9]{4}[./-][0-9]|지난해|작년|올해|내년|이번 *주|다음 *주")
_SCHEDULE_CONDITION = re.compile(
    r"[※†‡]|(?<!\w)(?:단[ ,，]|다만|예외)|입장|출입|관람|방문|접수|이용|예약|폐쇄|평일|주말|공휴일"
)
_OTHER_CLOSURE = re.compile(
    r"(?:매주\s+)?([월화수목금토일])요일(?:은|에는?)?\s*[:：]?\s*(?:휴관|휴무|휴점)(?:입니다)?"
)


def _schedule_conflict(prose, day):
    # A second reference may narrow or override the first interval, even in
    # a later paragraph. Do not resolve precedence or attach an exception.
    groups = [m["days"] for m in _WEEKDAY_NAMES.finditer(prose) if day in m["days"]]
    if len(groups) != 1:
        return True
    for sentence in re.split(r"[\x00\n]|[.!?。！？](?:\s|$)", prose):
        sentence = sentence.strip()
        if not sentence:
            continue
        if (len(_CLOCK_INTERVAL.findall(sentence)) > len(_WEEKDAY_NAMES.findall(sentence))
                or _CORRECTION.search(sentence)):
            return True
        timing = _TIME_CUE.search(sentence)
        reference = _STATEMENT_REF.search(sentence)
        # 불가 can concern a separate payment or service. An actual closure
        # or cancellation still applies without a repeated subject.
        if (closed := _SCHEDULE_CLOSED.search(sentence)) and (
                closed[0] != "불가" or not closed.start() or timing or reference
                or _SCHEDULE_CONDITION.search(sentence)):
            other = _OTHER_CLOSURE.fullmatch(sentence)
            if not other or other[1] in groups[0]:
                return True
        if reference and _PREDICATE_HOLD.search(sentence) and not _DOCUMENT_NON_COVERAGE.search(sentence):
            return True
        if timing and (_PREDICATE_HOLD.search(sentence) or _UNCONFIRMED_LABEL.search(sentence)
                       or _COMPARISON_RE.search(sentence) or _SCHEDULE_DATE.search(sentence)
                       or re.search(r"변경|예외|중지|연기|휴장|폐쇄|닫습|분으로", sentence)):
            return True
    return False


def _unrelated_schedule_tables(tables, prose, plan):
    if tables is None or any(t.withheld or t.quoted or not t.rows for t in tables):
        return False
    cells = [cell.text for table in tables for row in table.rows for cell in row.cells]
    cells.extend(table.caption.text for table in tables if table.caption)
    cells.extend(line for line in prose.splitlines() if "|" in line)
    value = _normalized("\n".join(cells))
    return not (_TIME_CUE.search(value) or _CORRECTION.search(value) or _SCHEDULE_CLOSED.search(value)
                or _PREDICATE_HOLD.search(value) or _matched(value, plan.core_terms, plan, normalized=True))


def weekday_schedule_term(view, plan, matched, *, tables=()):
    """Supplement a reader's local time-field hit without changing literal matching."""
    if (not plan._weekday_request or len(view.normalized) > 256_000
            or "요일" not in view.normalized):
        return None
    day, required, field = plan._weekday_request
    if (not all(term in matched for term in required)
            or view.ranges and not _independent_denials(view, plan, schedule=True)):
        return None
    prose, headings = view.schedule_prose
    has_tables = tables is None or bool(tables) or "|" in prose
    if (_schedule_conflict(prose, day[0])
            or has_tables and not _unrelated_schedule_tables(tables, prose, plan)):
        return None
    local = set(plan.core_terms) - {day, *required} if has_tables or view.ranges else set()
    remaining = 0
    for i, raw in enumerate(prose.split("\n")):
        line = raw.rstrip()
        if i in headings and (_SCHEDULE_DATE.search(line) or _COMPARISON_RE.search(line)):
            return None
        sentence = re.split(r"[.!?。！？](?:\s|$)", line, maxsplit=1)[0]
        label = field.search(sentence) if "시간" in sentence else None
        if not line or not (remaining or label):
            remaining = max(0, remaining - len(raw) - 1)
            continue
        # A label can introduce adjacent schedule rows only. A heading alone
        # never supplies the time, and a different field ends the local group.
        if (len(sentence) > 400 or _PREDICATE_HOLD.search(sentence)
                or _UNCONFIRMED_LABEL.search(sentence) or _SCHEDULE_HOLD.search(sentence)):
            remaining = 0
            continue
        pos = 0
        if label:
            if not all(any(_bounded_label(re.escape(form)).search(sentence[:label.start()])
                           for form in _forms(term, plan)) for term in local):
                remaining = 0
                continue
            remaining = label.start() + 80
            pos = label.end()
        while pos < len(sentence) and sentence[pos].isspace():
            pos += 1
        while i not in headings and pos < remaining and (row := _WEEKDAY_ROW.match(sentence, pos)):
            days = re.findall(r"[월화수목금토일]", row["days"])
            if len(set(days)) != len(days):
                break
            if day[0] in days[:-1]:
                return day
            pos = row.end()
        remaining = max(0, remaining - len(raw) - 1) if pos == len(line) else 0
    return None


def _reader_support(view, plan, *, protected=False, tables=(), role_term=None):
    matched, denied = _support(view, plan.core_terms, plan)
    if (request := plan.word_question) and request.word in matched:
        # Headings, link destinations and protected markup cannot supply the
        # requested literal. Keep the original text and its offsets untouched.
        prose = view.positive
        if view._markdown is not None and _MARKUP.search(view.normalized):
            visible, headings = view.schedule_prose
            prose = PreparedText("\n".join(line for i, line in enumerate(visible.split("\n"))
                                            if i not in headings)).positive
        if not mentions_word(prose, request.word):
            matched.remove(request.word)
    weekday = None if protected else weekday_schedule_term(view, plan, matched, tables=tables)
    if weekday or role_term:
        matched = [term for term in plan.core_terms
                   if term in matched or term == weekday or (term == role_term and term not in denied)]
    return matched, denied, weekday


def _required_evidence(view, term, plan):
    """Only an affirmative occurrence can satisfy a required term."""
    if not view.ranges:
        return _contains(view.normalized, term, plan, normalized=True)
    heading_match = denied_match = False
    for pattern in _patterns(term, plan):
        for match in pattern.finditer(view.normalized):
            if view.denied(*match.span()):
                denied_match = True
            elif view.heading(*match.span()):
                heading_match = True
            else:
                return True
    return heading_match and not denied_match


def positive_index_text(text, plan, *, view=None):
    """Same-length NFC view for scoring; not a source replacement."""
    if _comparison_query(plan):
        if view is not None:
            return view.normalized
        return text.normalized if isinstance(text, PreparedText) else _normalized(text)
    return (view if view is not None else _polarity_view(text))["positive"]


def matched_query_terms(text, plan, terms=None, *, view=None):
    """Original concept labels supported outside topical-denial-only text."""
    terms = plan.core_terms if terms is None else terms
    if _comparison_query(plan):
        if view is not None:
            return _matched(view.normalized, terms, plan, normalized=True)
        if isinstance(text, PreparedText):
            return _matched(text.normalized, terms, plan, normalized=True)
        return _matched(text, terms, plan)
    return _support(view if view is not None else _polarity_view(text), terms, plan)[0]


def first_query_match_position(text, plan, terms=None):
    """Original source offset of positive evidence, including NFC/NFD maps."""
    indexed = positive_index_text(text, plan)
    spans = [span for term in (plan.core_terms if terms is None else terms)
             for span in _match_spans(indexed, term, plan, limit=1, normalized=True)]
    return _source_ranges(text, [min(spans)])[0][0] if spans else None


def _quorum(size):
    return min(2, size)


def _enough(matched, plan):
    # Minimum positive lexical evidence, never an arbitrary first-word gate.
    return len(matched) >= _quorum(len(plan.core_terms)) and (
        len(plan.core_terms) < 3 or any(char.isalpha() for term in matched for char in term))


def _phrase(view, plan, *, weak_terms):
    return any(not any(_contains(phrase, term, plan) for term in weak_terms)
               and (_required_evidence(view.literal_view, phrase, plan) if phrase in plan._symbol_phrases
                    else _contains(view.positive, phrase, plan, normalized=True)) for phrase in plan.core_phrases)


def _all_short_hangul(terms, plan=None):
    return len(terms) >= 2 and all(
        any(_SHORT_HANGUL.fullmatch(form) for form in _forms(term, plan)) for term in terms)


def _near(text, terms, plan=None, *, weak_terms=None, window=80, normalized=False):
    if not normalized:
        text = _normalized(text)
    weak_terms = _weak_short_terms(text, terms, plan, normalized=True) if weak_terms is None and plan else weak_terms or []
    terms = [term for term in terms if term not in weak_terms]
    if len(terms) < 2:
        return False
    positions = sorted((start, index) for index, term in enumerate(terms)
                       for start, _ in _match_spans(text, term, plan, normalized=True))
    counts, left = {}, 0
    for position, index in positions:
        counts[index] = counts.get(index, 0) + 1
        while positions[left][0] <= position - window:
            previous = positions[left][1]
            counts[previous] -= 1
            if not counts[previous]:
                del counts[previous]
            left += 1
        if len(counts) >= max(2, _quorum(len(terms))):
            return True
    return False


def _exclusions(text, plan, view=None, *, positive=None):
    if not plan.exclude_terms:
        return 0, False
    view = view or _polarity_view(text)
    has_positive = (
        bool(_support(view, (*plan.core_terms, *plan.context_terms), plan)[0])
        if positive is None
        else bool(positive)
    )
    protected, active = 0, 0
    for term in plan.exclude_terms:
        literal = bool(_SYMBOL_LITERAL.search(term))
        term_view = view.literal_view if literal else view
        for start, end in _match_spans(term_view.normalized, term, plan, normalized=True):
            # Only a syntactically denied/comparative object is protected.
            # Ordinary 'other exercises'/'do not arch your back' is unrelated.
            if has_positive and (term_view.denied(start, end) if literal
                                 else any(left <= start and end <= right for left, right in term_view.ranges)):
                protected += 1
            else:
                active += 1
    return active, protected > 0


def _compact_hangul_topic(plan):
    if len(plan.core_terms) == 1 and re.fullmatch(r"[가-힣]{3,}", plan.core_terms[0]):
        return plan.core_terms[0]
    return None


def _phrase_evidence_count(view, plan, compact_topic):
    """Count overlapping phrase hits as one occurrence of wanted evidence."""
    # Use one coordinate system even if Markdown links carry a visible literal.
    positive = view.literal_view.positive if plan._symbol_phrases else view.positive
    spans = sorted(span for phrase in plan.core_phrases for span in _match_spans(positive, phrase, plan, normalized=True))
    if compact_topic and not spans:
        spans = _match_spans(positive, compact_topic, plan, normalized=True, right_bounded=True)
    count = right = 0
    for start, end in spans:
        count += start >= right
        right = max(right, end)
    return count


def _author_disclaims_topic(view, denied, plan):
    """An explicit author scope statement may name just one requested topic."""
    if not plan.core_terms or len(denied) != len(plan.core_terms):
        return False
    prose = view.normalized
    authored = view.authored_denial_ranges
    if not authored:
        return False

    def authored_match(left, right):
        index = bisect_right(authored, (left, len(prose))) - 1
        return index >= 0 and right <= authored[index][1]

    for match in _DOCUMENT_NON_COVERAGE.finditer(prose):
        group = "en" if match.group("en") is not None else "ko"
        start, end = match.span(group)
        if all(any(authored_match(start + left, start + right)
                   for left, right in _match_spans(prose[start:end], term, plan, normalized=True))
               for term in denied):
            return True
    return False


def _authored_denial_conflict(view, plan, matched, context, denied, denied_context):
    if len(denied) + len(denied_context) < 2 or not view.authored_denial_ranges:
        return False
    # Only the wanted terms inside authored denial ranges count toward the
    # hard gate. Quoted denials remain observable in the alignment output.
    authored_text = "\n\x00\n".join(view.normalized[left:right] for left, right in view.authored_denial_ranges)
    core_count = len(_matched(authored_text, denied, plan, normalized=True))
    denial_count = core_count + len(_matched(authored_text, denied_context, plan, normalized=True))
    ratio = denial_count / max(1, len(matched) + len(context) + denial_count)
    return denial_count >= 2 and (core_count >= len(matched) or ratio >= .35 and not context)


def _entity_signal(page, requested):
    observed, pending, count = [], [(page.get("structured_metadata", {}), 0)], 0
    while pending and count < 2000:
        value, depth = pending.pop()
        count += 1
        if depth > 8:
            continue
        if isinstance(value, dict):
            for key, child in list(value.items())[:64]:
                if isinstance(key, str) and key.casefold() in {"@type", "type", "types", "schema_type", "entity_type", "og:type"}:
                    observed.extend(item[:80] for item in (child if isinstance(child, list) else [child]) if isinstance(item, str))
                if key in {"property", "name"} and child == "og:type" and isinstance(value.get("value"), str):
                    observed.append(value["value"][:80])
                if isinstance(child, (dict, list)):
                    pending.append((child, depth + 1))
        elif isinstance(value, list):
            pending.extend((item, depth + 1) for item in value[:64])
    observed = list(dict.fromkeys(observed))[:8]
    record = page.get("structured_record") or {}
    if isinstance(record, dict) and record.get("provider") == "met":
        observed = ["met.collection_record", *observed][:8]
    kinds = sorted({_SCHEMA_TYPES[key] for item in observed
                    if (key := item.rsplit("/", 1)[-1].casefold()) in _SCHEMA_TYPES})
    status = "unspecified" if requested == "any" else "unknown" if not kinds else (
        "mixed" if requested in kinds and len(kinds) > 1 else "match" if requested in kinds else "conflict")
    return {"requested": requested, "observed_types": observed, "observed_entity_types": kinds, "match": status}


def _bounded_label(pattern):
    """Require a whole name or identifier, preserving particles but not extensions."""
    return _compiled_right_pattern(r"(?<![\w.-])(?:" + pattern + r")(?![+#]|[.,:-][a-z0-9])")


def _metadata_compound_hits(text, plan, weak, *, min_words=3):
    """An independently bounded group can move within a title or snippet."""
    if _UNCONFIRMED_LABEL.search(text):
        return set()
    hits = set()
    # Tokenization drops meaningful suffixes in C++ and C#. A compound match
    # must not promote a different language, numbered model or edition.
    labels = [m[0] for m in _SYMBOL_LABEL.finditer(_normalized(plan.raw_query))]
    spaced = set()
    for group in auxiliary_terms(plan.raw_query):
        parts = group.parts
        # A matching name must not promote an unrelated model or version.
        if group.kind == "letter_digit_boundary" and group.literal.isascii():
            identifier = len(parts) == 1 or (
                len(parts) == 2 and parts[0].isalpha() and parts[1][0].isdigit()
                and not _YEAR_NUMBER.fullmatch(parts[1])
            )
            if identifier and all(part in plan.core_terms for part in parts):
                if not _bounded_label(group.pattern).search(text):
                    return set()
                spaced.update(parts)
        if (len(parts) < min_words or not any(term in weak for term in parts)
                or not all(term in plan.core_terms and _HANGUL_2_80_RE.fullmatch(term) for term in parts)):
            continue
        # Only the last word may shed a query ending. Require both outer
        # boundaries so a prefix of a longer name cannot strengthen the group.
        for tail in _forms(parts[-1], plan):
            if len(tail) < 2 or not parts[-1].startswith(tail):
                continue
            word = "".join(parts[:-1]) + tail
            if word in text and _bounded_label(word).search(text):
                hits.update(parts)
                break
    if hits:
        labels.extend(t for t in plan.core_terms if t not in spaced and any(c.isdigit() for c in t))
        for label in labels:
            # Reuse only a plan-approved identifier without its Korean particle.
            # Keep the strict version and extension boundaries below.
            if not label.isascii() and re.match(r"[a-z_]", label):
                label = next((form for form in _forms(label, plan)
                              if form.isascii() and label.startswith(form)
                              and re.fullmatch("[가-힣]+", label[len(form):])), label)
            year = _YEAR_LABEL.fullmatch(label)
            value = year["year"] + r"(?:년도?)?" if year else re.escape(label)
            if not _bounded_label(value).search(text):
                return set()
    return hits


def _complete_year_title(title, plan):
    # Ordinary lexical hits include substrings. Only an independently bounded
    # term or complete compound can distinguish the requested year's title.
    partial = {term for term in plan.core_terms if not _YEAR_LABEL.fullmatch(term)
               and not any(_bounded_label(p.pattern).search(title) for p in _patterns(term, plan))}
    # Two-word compounds already count as lexical hits. Accept them here
    # without changing the higher threshold for promoting a weak match.
    return not partial or partial <= _metadata_compound_hits(title, plan, partial, min_words=2)


def _named_guide_lead(plan, name, title, snippet):
    """Keep a provider lead for a named guide without counting a partial topic as a hit."""
    query = _normalized(plan.raw_query)
    # Keep scope and identifiers, including symbols dropped by tokenization,
    # under the existing ranking rules.
    if (plan.scope_request.kinds or plan.scope_request.conflicts
            or not re.fullmatch(r"[가-힣\s?？]+", query) or _YEAR_RANGE_OR_EXCLUSION.search(query)):
        return False
    title = _normalized(title).strip()
    labels = [part.strip() for part in re.split(r"[>›»→|｜]", title)]
    if (len(labels) < 2 or not re.fullmatch(r"[가-힣]{4,}", labels[0])
            or labels[0] not in literal_variants(name)):
        return False
    # Require a standalone topic in the final menu item and the snippet.
    # A shared prefix in an unrelated compound is insufficient.
    leaf = re.fullmatch(r"([가-힣]{2,})\s+(?:안내|정보)(?:\s+[-–—]\s+\S+)?", labels[-1])
    if not leaf:
        return False
    fields = {leaf[1] + suffix for suffix in ("시간", "기간", "일정", "요금", "비용", "방법", "절차")}
    if not any(fields.intersection(literal_variants(term)) for term in plan.core_terms if term != name):
        return False
    topic = _compiled_right_pattern(r"(?<!\w)" + leaf[1])
    mentions = [part for part in re.split(r"[.!?。;\n]", _normalized(snippet)) if topic.search(part)]
    relevant = "\n".join((query, title, *mentions))
    return bool(mentions and not _UNCONFIRMED_LABEL.search(relevant)
                and not _COMPARISON_RE.search(relevant) and not re.search(r"제외|말고|빼고", relevant))


def rank_web_candidates(entries, plan, *, use_provider_prior=True):
    """Unread metadata is a ranked lead, not evidence for hard rejection."""
    if type(use_provider_prior) is not bool:
        raise ValueError("use_provider_prior must be a boolean.")
    must_terms = [(term, _must_match_term(term)) for term in plan.must_include]
    scope = plan.scope_request
    rows = []
    for index, original in enumerate(entries):
        row = copy.deepcopy(original)
        title = str(row.get("title", ""))[:1000]
        snippet = str(row.get("snippet") or row.get("description") or "")[:2000]
        try:
            path = unquote(urlsplit(str(row.get("url", ""))).path)[:1000]
        except ValueError:
            path = ""
        text = title + "\n" + snippet + "\n" + path
        view = _polarity_view(text)
        matched, denied = _support(view, plan.core_terms, plan)
        context = _support(view, plan.context_terms, plan)[0]
        active, contrast = _exclusions(text, plan, view, positive=bool(matched or context))
        title_hits = matched_query_terms(title, plan)
        rows.append((index, row, view, matched, denied, context, active, contrast, title_hits))
    df = Counter(term for _, _, _, matched, _, _, _, _, _ in rows for term in matched)
    weights = {term: math.log(1 + (len(rows) + .5) / (df[term] + .5)) for term in plan.core_terms}
    total = sum(weights.values()) or 1
    korean = (len(plan.core_terms) >= 3 and any(_HAS_HANGUL_RE.search(term) for term in plan.core_terms)
              and not quoted_literals(plan.raw_query) and not _comparison_query(plan))
    year = None
    if (korean and not scope.kinds and not scope.conflicts
            and any(_YEAR_LABEL.fullmatch(term) for term in plan.core_terms)):
        fields = (plan.raw_query, plan._context_text, *plan.must_include)
        year = _single_year_label(_normalized(" ".join(fields)))
    title_years = {}

    # Compare only parallel titles that differ in the suffix of one symbol.
    # A bare stem, a mixed title or a mention in a URL is ambiguous.
    def single_symbol(text):
        marks = list(_SYMBOL_LABEL.finditer(text))
        if (len(marks) != 1 or _UNCONFIRMED_LABEL.search(text) or _COMPARISON_RE.search(text)
                or _YEAR_RANGE_OR_EXCLUSION.search(text) or _YEAR_NUMBER.search(text)
                or quoted_literals(text)):
            return None
        mark = marks[0]
        if ((not mark.start() or text[mark.start() - 1].isspace())
                and re.match(r"(?:의|은|는|을|를|이|가|로|으로)?(?:\s|$)", text[mark.end():])):
            return mark
        return None

    symbol = None
    if (korean and not scope.kinds and not scope.conflicts and not plan._context_text
            and not must_terms and not plan.exclude_terms and ("+" in plan.raw_query or "#" in plan.raw_query)):
        symbol = single_symbol(_normalized(plan.raw_query))
    parallel_lead = None
    exact_titles = set()
    named_guide = None
    for index, row, view, matched, denied, context, active, contrast, title_hits in rows:
        positive_text = view["positive"]
        coverage = sum(weights[term] for term in matched) / total
        weak_short = _weak_short_terms(positive_text, matched, plan, normalized=True)
        weak_context = _weak_short_terms(positive_text, context, plan, normalized=True)
        missing_must = [original for original, term in must_terms if not _required_evidence(view, term, plan)]
        title = str(row.get("title") or "")[:1000]
        snippets = str(row.get("snippet") or row.get("description") or "")[:2000]
        refine = (korean and not row.get("title_generated") and not view.ranges and not active
                  and not missing_must and not weak_context and len(context) == len(plan.context_terms))
        if (index == 0 and use_provider_prior and refine and len(matched) == 1 and not weak_short
                and _named_guide_lead(plan, matched[0], title, snippets)):
            named_guide = row
        if refine and weak_short:
            hits = _metadata_compound_hits(_normalized(title + "\n" + snippets), plan, weak_short)
            weak_short = [term for term in weak_short if term not in hits]
        request = plan.word_question
        word_hit = not request or mentions_word(_polarity_view(title + "\n" + snippets).positive, request.word)
        phrase = _phrase(view, plan, weak_terms=weak_short if word_hit else [*weak_short, request.word])
        score = 1.2 * phrase + 2.5 * coverage
        score += 1.2 * sum(weights[term] for term in title_hits) / total
        score += .8 * len([term for term in context if term not in weak_context]) / max(1, len(plan.context_terms))
        score += 1.2 * (len(must_terms) - len(missing_must)) / max(1, len(must_terms))
        score -= .6 * len(denied) + .8 * active + .6 * len(weak_short)
        missing = [term for term in plan.core_terms if term not in matched]
        strong = word_hit and not denied and not active and not weak_short and len(plan.core_terms) >= 2 and (
            len(matched) == len(plan.core_terms) or len(plan.core_terms) >= 3 and coverage >= .6 or phrase)
        row["meta_tier"] = "demoted_meta" if active or denied and len(denied) >= max(1, len(matched)) else (
            "strong_meta" if strong else "neutral_meta")
        if (year and refine and strong
                and all(term in title_hits or _YEAR_LABEL.fullmatch(term) for term in plan.core_terms)
                and not _UNCONFIRMED_LABEL.search(_normalized(title + "\n" + snippets))
                and (label := _single_year_label(_normalized(title)))
                and (label != year or _complete_year_title(_normalized(title), plan))
                and all(value == label for value in _YEAR_NUMBER.findall(snippets))):
            title_years[index] = label
        if (symbol and (index == 0 or parallel_lead) and refine and strong
                and len(title_hits) == len(plan.core_terms)):
            heading = " ".join(_normalized(title).split())
            mark = single_symbol(heading + "\n" + _normalized(snippets))
            if mark and mark.end() <= len(heading) and mark["stem"] == symbol["stem"]:
                key = (heading[:mark.start()], heading[mark.end():])
                if index == 0 and mark[0] != symbol[0]:
                    parallel_lead = key
                elif key == parallel_lead and mark[0] == symbol[0]:
                    exact_titles.add(index)
        scope_fit = None
        if scope.kinds and not scope.conflicts and not row.get("title_generated"):
            # A matching title can displace a known conflicting lead. Sparse metadata
            # and mixed editions remain available under the normal provider prior.
            labels = observed_scope(title + "\n" + snippets, scope.kinds)
            if scope.mismatches(labels):
                scope_fit = "mismatch"
                score -= 2
                row["meta_tier"] = "demoted_meta"
            elif (scope.wanted and not active and not denied and not weak_short
                  and all(len(labels.get(k, ())) == 1 and labels[k] <= values
                          for k, values in scope.wanted.items())):
                scope_fit = "match"
                score += 2
        row["intent_alignment"] = {"score": round(score, 4), "eligible": True,
            "reason": "unread_metadata_soft_rank", "matched_terms": matched, "missing_terms": missing,
            **({"scope_fit": scope_fit} if scope_fit else {}),
            "missing_must_include": missing_must,
            "denied_only_terms": denied, "contrastive_mention": contrast,
            "weak_short_terms": weak_short,
            "weak_context_terms": weak_context,
            "metadata_is_body_evidence": False, "deprioritized_partial": bool(missing)}
    # A different year matters only alongside an otherwise complete title
    # for the requested year. It never creates a hard source-scope conflict.
    has_requested_year = year and year in title_years.values()
    has_strong = any(row[1]["meta_tier"] == "strong_meta" for row in rows)
    for index, row, _, matched, _, context, _, _, _ in rows:
        alignment = row["intent_alignment"]
        if index in exact_titles:
            # Clear the 1.8 lead threshold even with a 0.8 provider advantage.
            alignment["score"] += 2.61
        if has_requested_year and title_years.get(index, year) != year:
            alignment["score"] -= 2
        if (has_strong and (alignment["weak_short_terms"]
                or len(plan.core_terms) >= 2 and len(matched) <= 1
                and not context and len(alignment["missing_must_include"]) == len(must_terms)
                and len(str(row.get("snippet") or row.get("description") or "")) >= 60
                and row is not named_guide)):
            row["meta_tier"] = "demoted_meta"
        row["provider_rank"] = index
        raw_local = row.get("provider_local_rank")
        has_local_rank = type(raw_local) is int and raw_local >= 0
        local_rank = raw_local if has_local_rank else index
        if row.get("source_engine") in _FIRST_PROVIDER_RANK and not has_local_rank:
            row.pop("provider_local_rank", None)
        else:
            row["provider_local_rank"] = local_rank
        prior = .8 / (1 + .5 * local_rank) if use_provider_prior else 0
        row["intent_alignment"]["provider_prior"] = round(prior, 4)
        row["intent_alignment"]["score"] = round(row["intent_alignment"]["score"] + prior, 4)
    ordered = sorted(rows, key=lambda item: (-item[1]["intent_alignment"]["score"], item[0]))
    summary = {"total": len(rows), "eligible": len(rows), "probes": 0, "deferred_probes": 0,
        "skipped_partial_term": 0, "skipped_missing_must": 0, "skipped_excluded_intent": 0,
        "deprioritized_partial_term": sum(bool(row[1]["intent_alignment"]["missing_terms"]) for row in rows)}
    return [item[1] for item in ordered], summary


def has_active_candidate_exclusion(row, plan) -> bool:
    """Return True when unread candidate metadata contains an active excluded term."""
    if row.get("intent_alignment", {}).get("scope_fit") == "mismatch":
        return True
    if not getattr(plan, "exclude_terms", None):
        return False
    title = str(row.get("title", ""))[:1000]
    snippet = str(row.get("snippet") or row.get("description") or "")[:2000]
    try:
        path = unquote(urlsplit(str(row.get("url", ""))).path)[:1000]
    except ValueError:
        path = ""
    text = title + "\n" + snippet + "\n" + path
    view = _polarity_view(text)
    active, _ = _exclusions(text, plan, view)
    return bool(active)


def _readable_title(row, read_stop):
    title = row.get("title") or ""
    # The reader caps candidate titles at 600 characters.
    return (bool(title.strip()) and len(title) < 600 and not row.get("title_generated")
            and (read_stop is None or not read_stop(row["url"])))


def _read_host(row):
    return (urlsplit(row["url"]).hostname or "").removeprefix("m.")


def _sample_named_source(ordered, provider, limit, plan, read_stop):
    """Sample the requested publication, keeping both lead slots."""
    if (plan is None or not 3 <= limit < len(ordered) or plan._scoped
            or plan.profile_aliases or plan.scope_request.kinds or plan.scope_request.conflicts
            or not _HAS_HANGUL_RE.search(_normalized(plan.raw_query))
            or not all(r.get("source_engine") in {"ddgs", "searxng"} and r.get("url") for r in ordered)):
        return

    last = ordered[limit - 1]
    work = (not plan.must_include and not plan.exclude_terms and not plan._context_text
            and plan.entity_type == "any" and parse_work_question(plan.raw_query))

    def topics(row):
        alignment = row["intent_alignment"]
        return set(alignment["matched_terms"]) - set(alignment["weak_short_terms"])

    def readable(row):
        alignment = row["intent_alignment"]
        # An explicit title can make another lead strong and demote both
        # otherwise neutral rows for a weak counter such as 장 in 소장품.
        weak_work = (work and work.institution and last["meta_tier"] == "demoted_meta"
                     and alignment["weak_short_terms"] and "decision_score" not in alignment)
        return (alignment["eligible"] and not alignment["denied_only_terms"]
                and (row["meta_tier"] != "demoted_meta" or weak_work) and _readable_title(row, read_stop))

    if request := plan.word_question:
        # Prefer a direct word question to a general page of the same
        # institution. A weak prefix elsewhere in the snippet stays weak.
        if (not request.institution or plan.must_include or plan.exclude_terms
                or plan._context_text or plan.entity_type != "any" or not readable(last)
                or last["meta_tier"] != "neutral_meta" or not word_source_title(last, request, require_topic=False)):
            return
        for row in ordered[limit:]:
            alignment = row["intent_alignment"]
            if (_read_host(row) != _read_host(last) or not _readable_title(row, read_stop)
                    or not alignment["eligible"] or alignment["denied_only_terms"]
                    or row["meta_tier"] == "demoted_meta" and not alignment["weak_short_terms"]
                    or request.word not in topics(row) or not word_source_title(row, request, require_topic=True)
                    or _polarity_view(row["title"] + "\n" + (row.get("snippet") or "")).ranges):
                continue
            ordered.remove(row)
            ordered.insert(limit - 1, row)
            break
        return
    if plan.clarity != "multi_term" and not work:
        return
    covered = topics(last)
    if len(covered) < 2 or not readable(last):
        return
    if not work and (guide := parse_guide_question(plan.raw_query, covered)):
        earlier = ordered[:limit - 1]
        anchors = {guide.institution, guide.topic}

        def supports(row):
            return readable(row) and anchors <= {literal_variants(term)[-1] for term in topics(row)}

        if (not all(supports(row) for row in earlier)
                or any(guide_source_title(row, guide) for row in ordered[:limit])):
            return
        # Keep distinct leads unless every earlier result already covers more
        # and a strong guide can take the slot without losing any terms.
        repeated = any(_read_host(row) == _read_host(last) for row in earlier)
        strong_required = not repeated or last["meta_tier"] == "strong_meta"
        if strong_required and not all(topics(row) > covered for row in earlier):
            return
        hosts = {_read_host(row) for row in ordered[:limit]}
        guides = [row for row in ordered[limit:]
                  if _read_host(row) not in hosts and supports(row)
                  and (not strong_required or row["meta_tier"] == "strong_meta" and topics(row) >= covered)
                  and guide_source_title(row, guide)
                  and not _polarity_view(row["title"] + "\n" + (row.get("snippet") or "")).ranges]
        if len(guides) == 1:
            ordered.remove(guides[0])
            ordered.insert(limit - 1, guides[0])
        return
    # A different address on the same host can contribute a new topic. Only
    # defer it if an earlier, higher-scoring lead covers its non-weak terms.
    if last["meta_tier"] == "strong_meta":
        return
    peer = next((row for row in ordered[:limit - 1]
                 if _read_host(row) == _read_host(last) and topics(row) >= covered
                 and row["intent_alignment"]["score"] > last["intent_alignment"]["score"]
                 and readable(row)), None)
    if peer is None:
        return
    index = named_source_index(plan.raw_query, plan.provider_query, provider,
                               repeated_titles=(_normalized(peer["title"]), _normalized(last["title"])))
    if index is None:
        return
    lead = provider[index]
    if (len(topics(lead)) < 2 or not readable(lead)
            or any(_read_host(row) == _read_host(lead) for row in ordered[:limit])
            or _polarity_view(lead["title"] + "\n" + (lead.get("snippet") or "")).ranges):
        return
    # Keep every original address and the relative order of the recovery tail.
    ordered.remove(lead)
    ordered.insert(limit - 1, lead)


def select_candidates_for_read(candidates, max_pages, *, plan=None, initial_pages=None, read_stop=None):
    """Share the existing read slots between provider order and intent leads.

    Metadata never certifies a body. No extra read slots or hidden retries are
    introduced; every unselected lead remains actionable to the caller.
    """
    if type(max_pages) is not int or max_pages < 1:
        raise ValueError("max_pages must be a positive integer.")
    rows = list(candidates)
    provider = sorted(rows, key=lambda row: row["provider_rank"])
    for row in rows:
        row["selection_reason"] = "not_read_demoted_metadata" if row["meta_tier"] == "demoted_meta" else "not_read_page_limit"
    if not provider:
        return []
    def score(row):
        return row.get("intent_alignment", {}).get("score", 0)
    strong = sorted((row for row in rows if row["meta_tier"] == "strong_meta"), key=score, reverse=True)
    ordinary = [row for row in provider if row["meta_tier"] != "demoted_meta"]
    head = provider[0]
    better = strong[0] if strong else ordinary[0] if ordinary else head
    scoped = [row for row in ordinary if row.get("intent_alignment", {}).get("scope_fit") == "match"]
    head_fit = head.get("intent_alignment", {}).get("scope_fit")
    scoped_lead = max(scoped, key=score, default=None)
    prefer_scoped = scoped_lead is not None and head_fit != "match" and (
        head_fit == "mismatch" or score(scoped_lead) - score(head) >= 1.8)
    if prefer_scoped:
        better = scoped_lead
    intent_first = (head["meta_tier"] == "demoted_meta" and better is not head
                    or prefer_scoped
                    or strong and strong[0] is not head and score(strong[0]) - score(head) >= 1.8)
    first = better if intent_first else head
    selected = [first]
    first["selection_reason"] = "selected_intent_top" if intent_first else "selected_provider_guard"
    multi_provider = len({row.get("source_engine") for row in rows if row.get("source_engine")}) > 1
    if not multi_provider:
        if max_pages >= 2:
            remaining = [row for row in ordinary if row is not first]
            alternatives = [row for row in strong if row is not first]
            second = alternatives[0] if first is head and alternatives else remaining[0] if remaining else None
            if second is not None:
                selected.append(second)
                second["selection_reason"] = "selected_intent_top" if first is head and alternatives else "selected_provider_guard"
        rest = sorted((row for row in rows if not any(row is picked for picked in selected)),
                      key=lambda row: (row["meta_tier"] == "demoted_meta", -score(row), row["provider_rank"]))
        ordered = selected + rest
        # Recovery needs every address, but only the initial sample competes
        # for a read slot. Matching titles do not establish URL or body identity.
        limit = initial_pages or max_pages
        if (plan is not None and 1 < limit < len(ordered) and plan.clarity == "multi_term"
                and not plan.scope_request.kinds and not plan.scope_request.conflicts
                and not _comparison_query(plan) and not plan.profile_aliases
                and not _YEAR_RANGE_OR_EXCLUSION.search(_normalized(plan.raw_query))
                and re.fullmatch(r"[가-힣\s?？]+", _normalized(plan.raw_query))
                and all(row.get("source_engine") == "ddgs" and row.get("url") for row in ordered)
                and any(urlsplit(row["url"]).netloc.startswith("m.") for row in ordered[:limit])):
            seen, repeats = {}, []
            for row in ordered[:limit]:
                if not _readable_title(row, read_stop):
                    continue
                url = urlsplit(row["url"])
                key = (url.scheme, url.netloc.removeprefix("m."), url.path, url.query,
                       url.fragment, row["title"])
                # Only the actual provider head needs protection. When that
                # head was demoted, its replacement may duplicate the first pick.
                if key in seen and seen[key] != url.netloc and row is not head:
                    repeats.append(row)
                seen[key] = url.netloc

            def related(row):
                alignment = row["intent_alignment"]
                matches = len(alignment["matched_terms"])
                missing = len(alignment["missing_terms"])
                if (not _readable_title(row, read_stop) or not alignment["eligible"] or alignment["denied_only_terms"]
                        or matches < missing or (matches == missing and matches < 3)
                        or row["meta_tier"] == "demoted_meta" and not alignment["weak_short_terms"]):
                    return False
                title = _normalized(row["title"])
                text = title + "\n" + _normalized(row.get("snippet") or "")
                if _polarity_view(text).ranges or _UNCONFIRMED_LABEL.search(text):
                    return False
                # A weak prefix elsewhere cannot supply either title match.
                hits = set()
                for term in alignment["matched_terms"]:
                    for form in _forms(term, plan):
                        pattern = _compiled_right_pattern(r"(?<!\w)" + re.escape(form))
                        if len(form) >= 2 and (match := pattern.search(title)):
                            hits.add(match.start())
                            break
                return len(hits) >= 2

            hosts = {_read_host(row) for row in ordered[:limit]}
            for offset, repeated in enumerate(repeats):
                replacement = next((row for row in ordered[limit:]
                                    if _read_host(row) not in hosts and related(row)), None)
                if replacement is None:
                    break
                hosts.add(_read_host(replacement))
                ordered.remove(replacement)
                ordered.remove(repeated)
                ordered.insert(limit - 1, replacement)
                ordered.insert(limit + offset, repeated)
                if repeated is selected[-1]:
                    selected.pop()
                    repeated["selection_reason"] = "not_read_page_limit"
        _sample_named_source(ordered, provider, limit, plan, read_stop)
        for row in ordered[len(selected):max_pages]:
            row["selection_reason"] = "selected_hybrid"
        return ordered[:max_pages]
    represented = {first.get("source_engine")} if first.get("source_engine") else set()
    while len(selected) < max_pages:
        if len(selected) == 1:
            remaining = [row for row in ordinary if not any(row is picked for picked in selected)]
            alternatives = [row for row in strong if not any(row is picked for picked in selected)]
            default_next = alternatives[0] if first is head and alternatives else remaining[0] if remaining else None
            if default_next is None:
                pool = sorted((row for row in rows if not any(row is picked for picked in selected)),
                              key=lambda row: (row["meta_tier"] == "demoted_meta", -score(row), row["provider_rank"]))
                default_next = pool[0] if pool else None
        else:
            pool = sorted((row for row in rows if not any(row is picked for picked in selected)),
                          key=lambda row: (row["meta_tier"] == "demoted_meta", -score(row), row["provider_rank"]))
            default_next = pool[0] if pool else None
        if default_next is None:
            break
        picked = default_next
        if default_next.get("source_engine") in represented:
            unrepresented = [
                row for row in rows
                if not any(row is picked_row for picked_row in selected)
                and row["meta_tier"] != "demoted_meta"
                and row.get("source_engine")
                and row.get("source_engine") not in represented
                and (score(row) >= score(default_next) - 1.5
                     or row["meta_tier"] == "strong_meta"
                     or (type(row.get("provider_local_rank")) is int
                         and row["provider_local_rank"] == _FIRST_PROVIDER_RANK.get(row["source_engine"])))
            ]
            if unrepresented:
                unrepresented.sort(key=lambda row: (
                    -score(row),
                    row["provider_local_rank"] if type(row.get("provider_local_rank")) is int and row["provider_local_rank"] >= 0 else row["provider_rank"],
                    row["provider_rank"],
                ))
                picked = unrepresented[0]
        if len(selected) == 1:
            picked["selection_reason"] = (
                "selected_intent_top" if picked["meta_tier"] == "strong_meta" and first is head else "selected_provider_guard"
            )
        else:
            picked["selection_reason"] = "selected_hybrid"
        selected.append(picked)
        if picked.get("source_engine"):
            represented.add(picked["source_engine"])
    return selected


_WEAK_EXCERPT_REASONS = frozenset({"short_compound_only", "bare_meaning_unverified",
    "partial_meaning_support", "weak_nonadjacent_context"})
_GAP_EXCERPT_REASONS = frozenset({"partial_term_only", "metadata_only_match"})


def can_excerpt_unverified(alignment):
    """Allow only lexical gaps or explicitly weak eligible sources, never hard conflicts."""
    if alignment.get("navigation_only"):
        return False
    return bool(alignment.get("eligible") and alignment.get("support_level") == "weak_unverified"
        and alignment.get("reason") in _WEAK_EXCERPT_REASONS or not alignment.get("eligible")
        and alignment.get("reason") in _GAP_EXCERPT_REASONS)


def _parsed_tables(markdown):
    if "<" not in markdown or not _TABLE_TAG.search(markdown):
        return ()
    from ._table_source import source_tables

    return source_tables(markdown, _literal_parser(), _PROTECTED_TEX)


def _restricted_table_ranges(markdown, tables, *, whole_table=False):
    if tables is None:
        return ((0, len(markdown)),)
    return tuple(sorted(span for table in tables if table.withheld
                        for span in ((table.span,) if whole_table else table.withheld)))


def _mask_ranges(markdown, ranges):
    if not ranges:
        return markdown
    parts, cursor = [], 0
    for start, end in ranges:
        if end > cursor:
            parts.append(markdown[cursor:start])
            # Keep positions and line boundaries of the stored representation.
            parts.append(re.sub(r"[^\r\n]", " ", markdown[max(cursor, start):end]))
            cursor = end
    parts.append(markdown[cursor:])
    return "".join(parts)


_HIDDEN_HTML_FAST_RE = re.compile(
    r"<(?:template|noscript)\b|hidden\b|display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)"
    r"|opacity\s*:\s*0(?:\.0+)?\s*(?:[;!'\">\s]|$)|content-visibility\s*:\s*hidden|\binert\b",
    re.I,
)
_EXTRA_HIDDEN_STYLE = re.compile(
    r"(?:^|;)\s*(?:visibility\s*:\s*collapse|content-visibility\s*:\s*hidden"
    r"|opacity\s*:\s*0(?:\.0+)?\s*(?:[;!]|$))\b",
    re.I,
)
_ENDS_PARAGRAPH = frozenset((
    "address", "article", "aside", "blockquote", "details", "div", "dl", "fieldset", "figure", "footer", "form",
    "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "main", "menu", "nav", "ol", "p", "pre", "section",
    "table", "ul"))
_LITERAL_HTML_TAGS = frozenset(("code", "pre", "math", "textarea", "script", "style"))


def _is_hidden_html_tag(tag, attrs):
    if tag in {"template", "noscript"}:
        return True
    if not attrs:
        return False
    attr_map = {}
    for name, value in attrs:
        key = name.lower()
        if key not in attr_map:
            attr_map[key] = value or ""
    if "hidden" in attr_map or "inert" in attr_map:
        return True
    if attr_map.get("aria-hidden", "").strip().lower() == "true":
        return True
    style = attr_map.get("style", "")
    return bool(style and (_HIDDEN_STYLE.search(style) or _EXTRA_HIDDEN_STYLE.search(style)))


def _blank_code_examples_for_scan(scan):
    """Blank Markdown fenced/indented code blocks and inline backticks in a same-length scanner copy."""
    lines = scan.splitlines(keepends=True)
    if lines:
        parser = _literal_parser()
        blocks = []
        parser.block.parse(scan, parser, {}, blocks)
        blanked = False
        for token in blocks:
            if token.type in {"fence", "code_block"} and token.map:
                left, right = token.map
                for idx in range(max(0, left), min(len(lines), right)):
                    lines[idx] = re.sub(r"[^\n]", " ", lines[idx])
                    blanked = True
        if blanked:
            scan = "".join(lines)
    # A Markdown escape shows the character itself: "\\<template>" is text about a tag, not a tag.
    if "\\<" in scan:
        scan = re.sub(r"(?<!\\)((?:\\\\)*)\\<", r"\1  ", scan)
    if "`" not in scan:
        return scan
    n = len(scan)
    para = [0] * n
    p_idx = 0
    pos = 0
    while pos < n:
        nl = scan.find("\n", pos)
        end = n if nl == -1 else nl + 1
        if not scan[pos:end].strip():
            p_idx += 1
        for k in range(pos, end):
            para[k] = p_idx
        pos = end
    no_more_quote = {"'": n, '"': n}
    runs = {}
    i = 0
    while i < n:
        ch = scan[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "<" and i + 1 < n and ((scan[i + 1].isascii() and scan[i + 1].isalpha()) or scan[i + 1] == "/"):
            j = i + 1
            if scan[j] == "/":
                j += 1
            name_start = j
            while j < n and scan[j].isascii() and (scan[j].isalnum() or scan[j] == "-"):
                j += 1
            if j > name_start and (j == n or scan[j] in " \t\n>/"):
                gt = -1
                last_non_ws = ""
                cur_para = para[i]
                k = j
                while k < n and para[k] == cur_para:
                    sc = scan[k]
                    if sc in ('"', "'") and last_non_ws == "=":
                        if k + 1 >= no_more_quote[sc]:
                            break
                        close_q = scan.find(sc, k + 1)
                        if close_q == -1:
                            no_more_quote[sc] = min(no_more_quote[sc], k + 1)
                            break
                        if para[close_q] != cur_para:
                            break
                        last_non_ws = sc
                        k = close_q + 1
                        continue
                    if sc == ">":
                        gt = k
                        break
                    if sc == "<":
                        break
                    if not sc.isspace():
                        last_non_ws = sc
                    k += 1
                if gt != -1:
                    i = gt + 1
                    continue
        if ch == "`":
            r_end = i
            while r_end < n and scan[r_end] == "`":
                r_end += 1
            runs.setdefault(r_end - i, []).append((i, para[i]))
            i = r_end
            continue
        i += 1
    out = list(scan)
    for r_len, group in runs.items():
        c = 0
        while c + 1 < len(group):
            start_pos, start_para = group[c]
            end_pos, end_para = group[c + 1]
            if start_para == end_para:
                if out[start_pos] == "`":
                    for k in range(start_pos, end_pos + r_len):
                        if out[k] != "\n":
                            out[k] = " "
                c += 2
            else:
                c += 1
    return "".join(out)


def _hidden_html_ranges(markdown):
    """Locate outer-table statically hidden HTML blocks while preserving literal code examples."""
    if "<" not in markdown or not _HIDDEN_HTML_FAST_RE.search(markdown):
        return ()
    if len(markdown) > 2 * 1024 * 1024:
        return ((0, len(markdown)),)
    from html.parser import HTMLParser

    # Replace CR with space so HTMLParser.getpos() aligns 1:1 with LF offsets;
    # _mask_ranges still masks the original markdown and keeps all \r/\n intact.
    scan = _blank_code_examples_for_scan(markdown.replace("\r\n", " \n").replace("\r", " "))
    offsets = [0, *(m.end() for m in re.finditer(r"\n", scan))]

    class _HiddenMarkup(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.ranges = []
            self.hidden_stack = []
            self.hidden_start = 0
            self.literal_stack = []

        def _offset(self):
            line, column = self.getpos()
            return offsets[line - 1] + column

        def _close_paragraph(self, tag, start):
            """An open <p> ends where the next block starts, even without </p>."""
            if self.hidden_stack and self.hidden_stack[0] == "p" and tag in _ENDS_PARAGRAPH:
                self.ranges.append((self.hidden_start, start))
                self.hidden_stack.clear()

        def handle_starttag(self, tag, attrs):
            tag = tag.lower()
            start = self._offset()
            self._close_paragraph(tag, start)
            raw_tag = self.get_starttag_text() or ""
            if self.hidden_stack:
                if tag not in _HTML_VOID:
                    self.hidden_stack.append(tag)
                return
            if self.literal_stack:
                if tag not in _HTML_VOID:
                    self.literal_stack.append(tag)
                return
            if _is_hidden_html_tag(tag, attrs):
                if tag in _HTML_VOID:
                    self.ranges.append((start, start + len(raw_tag)))
                else:
                    self.hidden_stack.append(tag)
                    self.hidden_start = start
                return
            if tag in _LITERAL_HTML_TAGS and tag not in _HTML_VOID:
                self.literal_stack.append(tag)

        def handle_startendtag(self, tag, attrs):
            tag = tag.lower()
            self._close_paragraph(tag, self._offset())
            if self.hidden_stack or self.literal_stack:
                return
            if _is_hidden_html_tag(tag, attrs):
                start = self._offset()
                raw_tag = self.get_starttag_text() or ""
                if tag in _HTML_VOID:
                    self.ranges.append((start, start + len(raw_tag)))
                else:
                    # HTML5 non-void tags do not self-close on '/>'.
                    self.hidden_stack.append(tag)
                    self.hidden_start = start

        def handle_endtag(self, tag):
            tag = tag.lower()
            if self.hidden_stack:
                if tag in self.hidden_stack:
                    while self.hidden_stack.pop() != tag:
                        pass
                    if not self.hidden_stack:
                        start = self._offset()
                        gt = scan.find(">", start)
                        end = len(scan) if gt == -1 else gt + 1
                        self.ranges.append((self.hidden_start, end))
                return
            if self.literal_stack and tag in self.literal_stack:
                while self.literal_stack.pop() != tag:
                    pass

    parser = _HiddenMarkup()
    parser.feed(scan)
    parser.close()
    if parser.hidden_stack:
        end = len(scan)
        if parser.hidden_stack[0] == "p" and (blank := re.compile(r"\n[ \t]*\n").search(scan, parser.hidden_start)):
            end = blank.start()   # never closed: the next Markdown paragraph is a new <p>
        parser.ranges.append((parser.hidden_start, end))
    return tuple(parser.ranges)


def automatic_table_preview(markdown):
    """A same-length preview index with known restricted table and hidden HTML ranges masked."""
    if "<" not in markdown:
        return markdown
    ranges = list(_restricted_table_ranges(markdown, _parsed_tables(markdown)))
    ranges.extend(_hidden_html_ranges(markdown))
    return _mask_ranges(markdown, sorted(ranges))


def build_unverified_excerpt(page, alignment, plan, *, archive_saved=False, omission_reason=None):
    """Expose an omitted source for a separate reading decision, not citation."""
    if not can_excerpt_unverified(alignment):
        return None
    text = str(page.get("markdown") or "")
    if not text:
        return None
    restricted = _restricted_table_ranges(text, _parsed_tables(text), whole_table=True)
    position = first_query_match_position(_mask_ranges(text, restricted), plan)
    start = max(0, (position or 0) - 200)
    end = min(len(text), start + 1200)
    for left, right in restricted:
        if left >= end:
            break
        if right <= start:
            continue
        if position is not None and left < position:
            start = max(start, right)
        else:
            end = min(end, left)
    if start >= end or not text[start:end].strip():
        return None
    matched, missing = alignment["matched_terms"], alignment["missing_terms"]
    if (not alignment.get("table_row_key")
            and page.get("content_kind") not in {"metadata_observation", "collection_record"}
            and (focus := korean_passage(plan, text, alignment))):
        # A lexical preview must not undo subject selection. An elliptical
        # credit needs the separate title context supplied only by sections.
        if (focus.title or focus.implicit_subject or focus.end - focus.start > 1200 or alignment.get("work_condition")
                and not start <= focus.start < focus.end <= end):
            return None
        start, end = focus.start, focus.end
        matched = matched_query_terms(text[start:end], plan)
        missing = [term for term in plan.core_terms if term not in matched]
    if alignment.get("work_condition"):
        # Mask the whole source before clipping. The start can be inside a
        # fenced sample whose opening delimiter precedes the preview.
        prose = text if page.get("content_kind") == "plain_text" else _work_prose(text)
        if prose is None or not work_evidence(plan.raw_query, prose[start:end]).bound:
            return None
    if table_key := alignment.get("table_row_key"):
        from ._korean_table_grounding import contains_record
        if not contains_record(plan.raw_query, text[start:end], table_key,
                               source=alignment.get("table_record"), span=(start, end)):
            return None
    weak = bool(alignment.get("eligible"))
    excerpt = {"url": page["url"], "title": page.get("title", ""), "text": text[start:end],
        "final_url": page.get("final_url", page["url"]), "retrieved_at": page["devdocs"]["retrieved_at"],
        "char_range": [start, end], "content_sha256": page["devdocs"]["content_sha256"],
        "raw_sha256": page["devdocs"].get("raw_sha256"), "reason": alignment["reason"],
        "support_level": "weak_unverified" if weak else "unverified_lexical_gap", "semantic_truth_verified": False,
        **({"omission_reason": omission_reason, "weak_short_terms": alignment.get("weak_short_terms", [])} if weak else {}),
        "matched_terms": matched, "missing_terms": missing,
        "archive_saved": archive_saved, "verification_warning": (
            "Weak lexical/structural support; omitted from selected sections. Read the source and verify the intended meaning before citing."
            if weak else "Not an aligned passage. Read the source and verify the intended meaning before citing."),
        "escalation_hint": {"tool": "scrape_url", "url": page["url"]}}
    add_read_hints(excerpt, len(text), excerpt=True)
    return excerpt


def _document_mismatches(plan, body, page, tables):
    """Use complete, visible source labels, never a search title or a prefix of a long capture."""
    scope = plan.scope_request
    if (not scope.kinds or not body or len(body) > 256_000
            or page.get("content_kind") == "metadata_observation"):
        return []
    headings = set()
    if page.get("content_kind") != "plain_text" and _MARKUP.search(body):
        if "academic_year" in scope.wanted and "|" in body and "---" in body and "<" not in body:
            from ._section_notes import academic_pipe_tables

            bound = tuple(academic_pipe_tables(body, _literal_parser().parse(body), plan))
            if bound:
                # Compare row-specific years separately from independent prose.
                # Requirements and literal source coordinates keep the original.
                tables = (*tables, *bound)
                body = _mask_ranges(body, [table.span for table in bound])
        body, headings = _visible_markdown(body, scope_only=True)
    labels = observed_scope(body, scope.kinds)
    blocked = set()
    if tables:
        from ._table_focus import table_scope_labels

        fields, subjects = table_scope_labels(tables, plan)
        # A general heading by itself cannot rescue an explicitly conflicting
        # table. Retain the possibility of independent authored prose, though.
        conflicts = {kind for kind, values in fields.items() if not values and kind in scope.wanted}
        conflicts.update(scope.mismatches(fields))
        if conflicts:
            prose = "\n".join(line for i, line in enumerate(body.split("\n")) if i not in headings)
            if not matched_query_terms(prose, plan, subjects):
                blocked.update(conflicts)
        for kind, values in fields.items():
            labels.setdefault(kind, set()).update(values)
    return sorted(blocked.union(scope.mismatches(labels)))


def _section_mismatches(scope, text, headings):
    # The reader already checks each requested axis. Here we retain correlations
    # between axes and resolve explicit exclusions even on an unscoped query.
    if not (scope.pairs or scope.excluded):
        return False
    labels = {}
    for heading in headings:
        labels.update(observed_scope(heading, scope.kinds))
    labels.update(observed_scope(text, scope.kinds))
    return bool(scope.mismatches(labels))


def _single_year_label(text):
    """Only a freestanding, unambiguous year can distinguish parallel headings."""
    mark = _YEAR_LABEL.search(text)
    if (mark and len(set(_YEAR_NUMBER.findall(text))) == 1
            and not _YEAR_RANGE_OR_EXCLUSION.search(text) and not _YEAR_REFERENCE.search(text)):
        return mark["year"]


def _opposed_heading(heading, alternatives, view, plan, *, ancestor=False):
    target = alternatives.get(_normalized(heading))
    if not target:
        return False
    if (year := _single_year_label(target)) and year not in heading:
        # A different year's section may discuss the requested observations.
        # A posting date on its own is not such a discussion.
        if year not in view.prose_positive:
            return True
        topics = [term for term in plan.core_terms if year not in term]
        return not any(
            year in sentence and not _YEAR_REFERENCE.search(sentence)
            and any(m["year"] == year for m in _YEAR_LABEL.finditer(sentence))
            and _matched(sentence, topics, plan, normalized=True)
            for sentence in re.split(r"[.!?。]\s+|\n", view.prose_positive)
        )
    return (ancestor and bool(_SYMBOL_LABEL.search(target))) or not _right_bounded_match(
        view.positive, target, plan
    )


def _alternative_headings(body, plan):
    """Disambiguate parallel labels only in simple, authored Markdown."""
    if len(body) > 64_000 or "# " not in body or _comparison_query(plan):
        return {}
    korean = ("## " in body and not plan.scope_request.kinds and _HAS_HANGUL_RE.search(plan.raw_query)
              and _simple_visible_markdown(body) is not None)
    fields = (plan.raw_query, plan._context_text, *plan.must_include)
    if not korean and not any("+" in v or "#" in v or _YEAR_NUMBER.search(v) for v in fields):
        return {}
    clues = [_polarity_view(value).positive for value in fields if value]
    markers = {mark[0]: mark["stem"] for clue in clues for mark in _SYMBOL_LABEL.finditer(clue)}
    if (not any(k.endswith("_year") for k in plan.scope_request.kinds)
            and (year := _single_year_label(_normalized(" ".join(fields))))
            and any(year in clue for clue in clues)):
        markers[year] = None
    if not korean and (not markers or any(mark in body for mark in ("<", ">", "`", "~~~"))):
        return {}
    # Group by the actual parent, level and shared noun. A repeated heading in
    # another part of the document is ambiguous and cannot be suppressed here.
    groups, counts, stack = {}, Counter(), []
    for match in _ATX_HEADING_RE.finditer(body):
        level = len(match[1])
        label = _normalized(match[2])
        while stack and stack[-1][0] >= level:
            stack.pop()
        counts[label] += 1
        if stack and korean and (pair := re.fullmatch(r"[가-힣]{2,12} ([가-힣]{2,12})", label)):
            groups.setdefault((stack[-1], level, pair[1]), []).append((label, None))
        if markers and len(label) <= 100 and "](" not in label:
            # Exactly one differing year or symbol, in otherwise identical
            # child headings. A joint parent and dates in prose cannot vote.
            labels = list(_LABEL_MARKER.finditer(label))
            if len(labels) == 1:
                marker, = labels
                value = _single_year_label(label) if marker["year"] else marker[0]
                key = (marker["stem"], label[:marker.start()], label[marker.end():]) if value else None
            elif not labels and label in markers.values():
                key, value = (label, "", ""), label
            else:
                key = None
            if key is not None:
                parent = stack[-1] if stack else None
                groups.setdefault((parent, level, key), []).append((label, value))
        stack.append((level, match.start()))
    if not groups or len(groups) > 64:
        return {}
    contrasts = {}
    for titles in groups.values():
        annual = _YEAR_NUMBER.fullmatch(titles[0][1] or "")
        if len(titles) < 2 or (len(titles) > 2 and not annual):
            continue
        if len(contrasts) + len(titles) - 1 > 4 or any(counts[title] != 1 for title, _ in titles):
            continue
        if titles[0][1] is not None:
            wanted = [title for title, marker in titles if marker in markers]
        else:
            wanted = [title for title, _ in titles
                      if any(_right_bounded_match(clue, title, plan) for clue in clues)]
        if len(wanted) == 1:
            contrasts.update((title, wanted[0]) for title, _ in titles if title != wanted[0])
            if len(contrasts) == 4:
                break
    return contrasts


def _isolated_alternative(view, plan, alternatives, title, title_active):
    """Count a joint header and an unwanted sibling as a single competing topic."""
    if not alternatives or len(plan.exclude_terms) != 1:
        return False
    excluded = _normalized(plan.exclude_terms[0])
    wanted = alternatives.get(excluded)
    # A bare number never relaxes a document-level exclusion.
    explicit = _SYMBOL_LABEL.fullmatch(excluded) or re.fullmatch(r"(?:19|20)\d{2}년", excluded)
    if not wanted or not explicit or title_active and not _contains(title, wanted, plan):
        return False
    # Do not forgive excluded terms in prose preceding the sibling, in its
    # descendants, or in the wanted passage. Require local positive evidence.
    ignored = []
    supported = False
    for index, (left, right) in enumerate(view.headings):
        label = _ATX_HEADING_RE.fullmatch(view.normalized, left, right)
        if not label:
            continue
        end = view.headings[index + 1][0] if index + 1 < len(view.headings) else len(view.normalized)
        if label[2] == excluded:
            ignored.append((left, end))
        elif label[2] == wanted:
            supported = bool(_matched(view.positive[right:end], plan.core_terms, plan, normalized=True))
        elif wanted in label[2] and excluded in label[2]:
            ignored.append((left, right))
    return supported and not _contains(
        _mask_ranges(view.positive, ignored), excluded, plan, normalized=True)


_REFUTATION_QUERY_RE = re.compile(
    _DENIAL_REQUEST + r"|반론|반례|바로잡(?:아|는|을|기|으려|고|을\s*수)|틀렸(?:으면|는지)|잘못됐는지|"
    r"정정(?:해|하(?:는|고|려)|\s*요청(?:해|하(?:려고|고|려|겠|는)|할)|할)|"
    r"오류(?:를|가|인지)?\s*(?:반박|정정|바로잡|지적|검증)"
)
_NEGATED_REFUTATION_RE = re.compile(
    r"정정할\s*(?:부분|내용|것|게|필요)(?:이|가)?\s*없|정정(?:해|하)\s*달라는\s*(?:게|것이)\s*아[니님]|"
    r"정정\s*요청(?:과|은|는)\s*(?:무관|별개|아니)|정정\s*없이|"
    r"반박(?:할|해\s*달라는)\s*(?:게|것이)\s*아[니님]|"
    r"반박할\s*필요(?:는|가)?\s*없|"
    r"반박\s*말고|반박(?:은|이|을)?\s*(?:필요\s*없|원하지\s*않|하지\s*(?:말|마)|없이)|"
    r"반론(?:은|이|을)?\s*(?:필요\s*없|원하지\s*않|하지\s*(?:말|마)|없이)|"
    r"반박이\s*아니라|반박의\s*여지가\s*없|"
    r"반박할\s*수\s*(?:가\s*)?없|반박\s*불가(?!능한지|능할|인지|한지|능한|능하다는)|"
    r"반박하는\s*(?:글|문서|내용|자료)(?:이|가)\s*아니|"
    r"반박하는\s*(?:게|것이)\s*아[니님]"
)
_STRONG_REFUTATION_RE = re.compile(_DENIAL_REQUEST + r"|반론|반례|바로잡|틀렸(?:으면|는지)|잘못됐는지")
_EXPLICIT_CORRECTION_RE = re.compile(r"정정(?:해|하(?:는|고|려)|\s*요청|할)")
_REFUTATION_SOURCE_RE = re.compile(
    r"정정(?:해\s*둔\s*|\s*(?:요청\s*)?(?:접수\s*)?)"
    r"(?:공지(?:글)?|안내(?:문)?|문서?|자료(?:실)?|게시판|게시글|게시물|페이지|보도|기사|글|건)(?:에서|에|의)|"
    r"정정\s*요청서(?:에서|에|의)"
)
_GENERIC_NOTICE_TITLE_RE = re.compile(r"(?:안내|공지|소식|목록|보고서|자료집|보도자료)$")
_LEAD_WORK_TOPIC_RE = re.compile(
    r"^\s*([〈《「『])([^〈〉《》「」『』\n]{1,80})([〉》」』])(?:의|은|는|에서는|에서)\s+"
)
_PRONOUN_WORK_RE = re.compile(r"(?:이|해당|본)\s*(?:작품|책|도서|소설)")
_NEUTRAL_CHECK_RE = re.compile(
    r"(?<=[가-힣0-9])인지\s*(?:아닌지|확인|알아|궁금|맞)|맞는지|사실인지|사실인가요|사실이야|"
    r"진짜(?:야|인가|인지)|근거가\s*있는지"
)
_SUPPORT_REQUEST_RE = re.compile(r"근거|뒷받침|증거|인용|발췌|그대로|원문|따\s*줘|복사해|옮겨\s*(?:줘|주|적|담)")
_TITLE_QUOTE_TAIL_RE = re.compile(
    r"(?:(?:의|에 (?:대한|관한)|관련(?:된|한)?) )?"
    r"(?:(?:내용|부분|문장|구절|대목|설명|언급)(?: ?(?:을|를))? )?"
    r"(?:원문(?:을|으로)? )?(?:그대로 )?"
    r"(?:(?:인용|발췌)(?: ?(?:해|하여))?|옮겨) ?(?:줘|주세요|줄래요?|주실래요?)[.!。]?"
)
_RAW_HTML_BLOCK_TAGS = frozenset(
    ("script", "style", "code", "pre", "table", "template", "textarea", "iframe", "svg", "math", "head", "noscript")
)
_ASCII_LOWER_TRANS = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_GFM_SEP_LINE_RE = re.compile(
    r"^ {0,3}(?:\|[ \t]*)?:?-{1,}:?(?:[ \t]*\|[ \t]*:?-{1,}:?)*(?:[ \t]*\|)?[ \t]*$"
)
_SETEXT_UNDERLINE_RE = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
_ATX_SKIP_RE = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
_NUM_LIST_START_RE = re.compile(r"^ {0,3}\d+[.)][ \t]")
_REF_LINK_DEF_RE = re.compile(r"^ {0,3}\[[^\]\n]{1,200}\]:[ \t]*(?:(?:<[^>\n]+>|[^ \t\r\n]+)[ \t]*)?$")
_LINK_ONLY_LIST_RE = re.compile(r"^ {0,3}(?:[-*+]|\d+[.)])[ \t]+\[[^\]\n]+\](?:\[[^\]\n]*\])?[ \t]*$")
_CONTRAST_AFTER_TITLE_RE = re.compile(
    r"^\s*(?:(?:과|와)(?:는|도)?\s*(?:달리|달라|다르게|구별|구분|별개|비교|대조|반대)|"
    r"에\s*비(?:해|하면|하여)|보다|대조적으로|반대로|비교해)"
)
_NEW_CLAUSE_TOPIC_RE = re.compile(
    r"(?:[,，]|지만|으나|는데|그러나|반면|다만|(?<=[가-힣])(?:고|며))\s+"
    r"(?!(?:이|그|해당|본)\s*(?:작품|책|도서|소설)(?:은|는|에는|로는)?(?:\s|$))"
    r"(?:(?:사실|실제|원래|보통|지금|현재|아직|최근|이번|대신|결국|이는|다만|이건|그건)\s+)?"
    r"(?!(?:사실|실제|원래|보통|지금|현재|아직|최근|이번|대신|결국|이는|다만|이건|그건)(?:은|는|에는|로는)?(?:\s|$))"
    r"(?:[가-힣0-9]{1,8}\s+)?[가-힣0-9]{2,12}[은는](?:\s|$)"
)
_MARKED_TITLE_RE = re.compile(r"([〈《「『])([^〈〉《》「」『』\n]{1,120})([〉》」』])")
_MARKED_PAIR = {"〈": "〉", "《": "》", "「": "」", "『": "』"}
_QUOTED_SUBJECT_RE = re.compile(r"([‘“])([^’”\n]{2,60})([’”])(?=[은는이가의을를])")
_QUOTED_SUBJECT_PAIR = {"‘": "’", "“": "”"}
_SENTENCE_SPLIT_RE = re.compile(r"[\r\n]+|(?<=[.!?。！？])\s+")


def _strip_marked_titles(text: str) -> str:
    return _MARKED_TITLE_RE.sub(
        lambda m: " " if _MARKED_PAIR.get(m[1]) == m[3] else m[0],
        text,
    )


_NESTABLE_RAW_HTML_TAGS = frozenset(("template",))
_HTML_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())


def _mask_prose_markup_linear(text: str, *, _fail_on_budget: bool = False,
                              _work: bool = False) -> str | None:
    """True O(N) masking of HTML comments/tags/blocks, backtick spans, image alt text, and MD link destinations."""
    n = len(text)
    if n == 0:
        return text
    # Length-preserving ASCII-only lowercase (avoids Unicode len('İ') != len('İ'.lower()) index drift).
    lower_ascii = text.translate(_ASCII_LOWER_TRANS)
    # Precompute paragraph index per char (whitespace-only lines separate paragraphs) & backtick runs in one O(N) pass.
    para_of = [0] * n
    p_idx = 0
    line_start = 0
    while line_start < n:
        nl = text.find("\n", line_start)
        line_end = n if nl == -1 else nl + 1
        if not text[line_start:line_end].strip():
            p_idx += 1
        for k in range(line_start, line_end):
            para_of[k] = p_idx
        line_start = line_end
    bt_runs: dict[int, list[tuple[int, int]]] = {}
    bt_cursor: dict[int, int] = {}
    scan_i = 0
    while scan_i < n:
        if text[scan_i] == "\\" and scan_i + 1 < n:
            scan_i += 2
            continue
        if text[scan_i] == "`":
            r_end = scan_i
            while r_end < n and text[r_end] == "`":
                r_end += 1
            bt_runs.setdefault(r_end - scan_i, []).append((scan_i, para_of[scan_i]))
            scan_i = r_end
            continue
        scan_i += 1

    mask_spans: list[tuple[int, int]] = []
    outer = ""
    outer_start = nesting = 0
    open_parens: list[tuple[int, bool]] = []
    bracket_depth = 0
    cur_para = 0
    no_more_quote = {"'": n, '"': n}
    failed_tag_scan = 0
    failed_tag_budget = 4 * n
    i = 0
    while i < n:
        if para_of[i] != cur_para:
            cur_para = para_of[i]
            open_parens.clear()
            bracket_depth = 0
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "<":
            if text.startswith("<!--", i):
                end = text.find("-->", i + 4)
                stop = n if end == -1 else end + 3
                mask_spans.append((i, stop))
                i = stop
                continue
            if i + 1 < n and ((text[i + 1].isascii() and text[i + 1].isalpha()) or text[i + 1] in "/!?"):
                j = i + 1
                is_close = text[j] == "/"
                is_decl = text[j] in "!?"
                if is_close:
                    j += 1
                name_start = j
                while j < n and text[j].isascii() and (text[j].isalnum() or text[j] == "-"):
                    j += 1
                tag_name = lower_ascii[name_start:j]
                boundary_ok = bool(tag_name) and (j == n or text[j] in " \t\r\n>/")
                if is_decl:
                    boundary_ok = True
                if boundary_ok and failed_tag_scan < failed_tag_budget:
                    scan = j
                    gt = -1
                    last_non_ws = ""
                    is_known_decl = False
                    if is_decl:
                        for kw in ("<!doctype", "<?xml"):
                            if lower_ascii.startswith(kw, i):
                                kw_end = i + len(kw)
                                if kw_end == n or text[kw_end] in " \t\r\n>":
                                    is_known_decl = True
                                    break
                    allow_cross_para = _work or tag_name in _RAW_HTML_BLOCK_TAGS or is_known_decl
                    while scan < n:
                        sc = text[scan]
                        if sc in ('"', "'") and (last_non_ws == "=" or is_known_decl):
                            if scan + 1 >= no_more_quote[sc]:
                                break
                            close_q = text.find(sc, scan + 1)
                            if close_q == -1:
                                no_more_quote[sc] = min(no_more_quote[sc], scan + 1)
                                failed_tag_scan += n - (scan + 1)
                                break
                            if para_of[close_q] != cur_para and not allow_cross_para:
                                failed_tag_scan += close_q - scan
                                break
                            last_non_ws = sc
                            scan = close_q + 1
                            continue
                        if para_of[scan] != cur_para and not allow_cross_para:
                            break
                        if sc == ">":
                            gt = scan
                            break
                        if sc == "<":
                            break
                        if not sc.isspace():
                            last_non_ws = sc
                        scan += 1
                    if gt != -1:
                        self_closing = gt > i and text[gt - 1] == "/"
                        # An attribution requires ordinary Markdown prose. Any
                        # paired HTML element can hide content across blocks.
                        # Use parsed tags, never closing-tag text in an attribute.
                        if (_work and tag_name and tag_name not in _HTML_VOID
                                and tag_name not in {"script", "style", "textarea", "iframe"}):
                            if not outer and not is_close:
                                outer, outer_start = tag_name, i
                            if tag_name == outer:
                                nesting += -1 if is_close else 1
                                if not nesting:
                                    mask_spans.append((outer_start, gt + 1))
                                    outer = ""
                            i = gt + 1
                            continue
                        if not is_close and (_work or not self_closing) and tag_name in _RAW_HTML_BLOCK_TAGS:
                            close_needle = f"</{tag_name}"
                            open_needle = f"<{tag_name}"
                            nestable = tag_name in _NESTABLE_RAW_HTML_TAGS
                            depth = 1
                            search_at = gt + 1
                            block_end = n
                            found_close = -2
                            found_open = -2
                            while True:
                                if found_close != -1 and found_close < search_at:
                                    found_close = lower_ascii.find(close_needle, search_at)
                                if found_close == -1:
                                    break
                                if nestable:
                                    if found_open != -1 and found_open < search_at:
                                        found_open = lower_ascii.find(open_needle, search_at)
                                    if found_open != -1 and found_open < found_close:
                                        oa = found_open + len(open_needle)
                                        if oa < n and text[oa] in " \t\r\n>/":
                                            # HTML5 non-void elements (including <template>) do not self-close on '/>'.
                                            depth += 1
                                        search_at = oa
                                        continue
                                after = found_close + len(close_needle)
                                ws_after = after
                                while ws_after < n and text[ws_after] in " \t\r\n":
                                    ws_after += 1
                                if ws_after < n and text[ws_after] == ">":
                                    depth -= 1
                                    if depth <= 0:
                                        block_end = ws_after + 1
                                        break
                                    search_at = ws_after + 1
                                    continue
                                search_at = found_close + 1
                            mask_spans.append((i, block_end))
                            i = block_end
                            continue
                        mask_spans.append((i, gt + 1))
                        i = gt + 1
                        continue
                    failed_tag_scan += max(1, scan - j)
                    if _fail_on_budget and failed_tag_scan >= failed_tag_budget:
                        return None
            i += 1
            continue
        if ch == "`":
            run_end = i
            while run_end < n and text[run_end] == "`":
                run_end += 1
            run_len = run_end - i
            runs = bt_runs.get(run_len) or ()
            cur = bt_cursor.get(run_len, 0)
            while cur < len(runs) and runs[cur][0] <= i:
                cur += 1
            if cur < len(runs) and runs[cur][1] == cur_para:
                matched_end = runs[cur][0] + run_len
                bt_cursor[run_len] = cur + 1
                mask_spans.append((i, matched_end))
                i = matched_end
                continue
            bt_cursor[run_len] = cur
            i = run_end
            continue
        if ch == "!" and i + 1 < n and text[i + 1] == "[":
            alt_end = text.find("]", i + 2, min(n, i + 512))
            if alt_end != -1 and para_of[alt_end] == cur_para and alt_end + 1 < n:
                nxt = text[alt_end + 1]
                if nxt == "(":
                    mask_spans.append((i, alt_end + 1))
                    open_parens.append((alt_end + 1, True))
                    i = alt_end + 2
                    continue
                if nxt == "[":
                    ref_end = text.find("]", alt_end + 2, min(n, alt_end + 258))
                    if ref_end != -1 and para_of[ref_end] == cur_para:
                        mask_spans.append((i, ref_end + 1))
                        i = ref_end + 1
                        continue
                    mask_spans.append((i, alt_end + 1))
                    i = alt_end + 1
                    continue
        if ch == "[":
            bracket_depth += 1
            i += 1
            continue
        if ch == "]" and i + 1 < n and text[i + 1] == "(":
            if bracket_depth > 0:
                bracket_depth -= 1
                open_parens.append((i + 1, True))
                i += 2
                continue
            i += 1
            continue
        if ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
            i += 1
            continue
        if ch == "(":
            if open_parens:
                open_parens.append((i, False))
            i += 1
            continue
        if ch == ")" and open_parens:
            start_idx, is_link = open_parens.pop()
            if is_link:
                mask_spans.append((start_idx, i + 1))
            i += 1
            continue
        i += 1

    if outer:
        mask_spans.append((outer_start, n))
    if not mask_spans:
        return text
    # Difference-array single pass: strictly O(N) even for deeply nested link destinations.
    delta = [0] * (n + 1)
    for start, end in mask_spans:
        if 0 <= start < end <= n:
            delta[start] += 1
            delta[end] -= 1
    out = list(text)
    depth = 0
    for idx in range(n):
        depth += delta[idx]
        if depth > 0 and out[idx] not in "\r\n":
            out[idx] = " "
    return "".join(out)


def _work_prose(body, *, numeric_range=False):
    """Keep intact top-level prose blocks at their original source offsets."""
    if len(body) > 64_000 or (not _MARKUP.search(_HEADING_LINE_RE.sub("", body))
                              and not any(_protected_ranges(body, None, nested_titles=True))):
        return body
    # Block maps exclude list continuations, fenced code and lazy quotations.
    # Raw HTML may span several blocks. Compare the original lines to the mask
    # instead of turning text on opposite sides of a hidden span into a claim.
    text = body.replace("\r\n", "\n").replace("\r", "\n")
    parser = _literal_parser()
    blocks = []
    parser.block.parse(text, parser, {}, blocks)
    lines = safe = text.split("\n")
    if "<" in text:
        # An opening tag inside a Markdown example cannot hide later prose.
        for token in blocks:
            if not token.level and token.type in {"code_block", "fence", "blockquote_open"}:
                left, right = token.map
                lines[left:right] = [""] * (right - left)
        visible = _mask_prose_markup_linear("\n".join(lines), _fail_on_budget=True, _work=True)
        if visible is None:
            return None
        safe = visible.split("\n")
    starts = [0, *(m.end() for m in re.finditer(r"\r\n?|\n", body)), len(body)]
    hidden, cursor = [], 0
    for token in blocks:
        if token.level or token.type not in {"paragraph_open", "heading_open"}:
            continue
        left, right = token.map
        if lines[left:right] != safe[left:right]:
            continue
        block = "\n".join(lines[left:right])
        if token.type == "heading_open":
            if not token.markup.startswith("#") or _MARKUP.search(block.lstrip(" #")):
                continue
        # A single numeric range is prose even when the extractor escaped
        # its tilde. Check every other delimiter and keep the original bytes.
        elif (_MARKUP.search(_NUMERIC_TILDE.sub(" ", block, count=1) if numeric_range and "~" in block else block)
              or any(_protected_ranges(block, None, nested_titles=True))):
            continue
        hidden.append((cursor, starts[left]))
        cursor = starts[right]
    hidden.append((cursor, len(body)))
    return _mask_ranges(body, hidden)


def _work_reading(query, body, *, headings=(), markdown=True, plan=None, expired=None):
    checking = plan is not None and _refutation_or_check_query(plan)
    if checking and not (markdown and "<" in body):
        return WorkEvidence()
    if markdown and len(body) > 64_000 and _MARKUP.search(body):
        return WorkEvidence()
    prose = _work_prose(body) if markdown else body
    if prose is None:
        return WorkEvidence(bound=False)
    evidence = WorkEvidence() if checking else work_evidence(query, prose, headings=headings)
    if prose is body:
        return evidence
    question = unicodedata.normalize("NFC", query)
    if scope := protected_work_title(_ASSERTION.sub(r"\1", question), body, prose, checking):
        target, omitted = scope
        if omitted and not checking and not evidence.bound:
            # Repeated mentions in links and quotes can coexist with one
            # visible possessive credit. Only the latter may be a weak lead.
            if (evidence == WorkEvidence() and _NUMERIC_TILDE.search(body) and author_lookup(" ".join(question.split()))
                    and (expanded := _work_prose(body, numeric_range=True))
                    and (lead := visible_work_passage(body, expanded, target, expired, author=True))):
                if plan is not None:
                    plan._work_windows[body] = lead
                elif (lead.start, lead.end) != (0, len(body)):
                    return WorkEvidence(bound=False)  # Never fall back to a larger, mixed section.
                return WorkEvidence(bound=True)
            return WorkEvidence(bound=False)
        # A hidden block may name a different work or no work at all.
        if plan is not None and "<" in body and not evidence.conflict:
            if not (visible := visible_work_passage(body, prose, target, expired)):
                return WorkEvidence(bound=False)
            plan._work_windows[body] = visible
    return evidence


def _prose_only_for_title_quote(body: str, tables, *, markdown: bool = True) -> str | None:
    if len(body) > 64_000:
        return None
    if not markdown:
        return body
    if tables is None:
        return None
    from ._korean_claim import strip_fenced_and_blockquotes
    all_table_spans = tuple(sorted(table.span for table in tables))
    no_tables = _mask_ranges(body, all_table_spans) if all_table_spans else body
    cleaned = strip_fenced_and_blockquotes(no_tables, markdown=True)
    # Remove ATX heading lines before raw-HTML block scanning so "## <script>" cannot swallow body prose.
    pre_lines = cleaned.splitlines()
    for idx, line in enumerate(pre_lines):
        if _ATX_SKIP_RE.match(line):
            pre_lines[idx] = ""
    cleaned = _mask_prose_markup_linear("\n".join(pre_lines), _fail_on_budget=True)
    if cleaned is None:
        return None
    lines = cleaned.splitlines()
    drop = [False] * len(lines)
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if _ATX_SKIP_RE.match(line) or _LINK_ONLY_LIST_RE.match(line):
            drop[idx] = True
            idx += 1
            continue
        if _REF_LINK_DEF_RE.match(line):
            drop[idx] = True
            if line.rstrip().endswith(":") and idx + 1 < len(lines) and lines[idx + 1].strip():
                drop[idx + 1] = True
            idx += 1
            continue
        if idx > 0 and _SETEXT_UNDERLINE_RE.match(line) and lines[idx - 1].strip():
            prev = lines[idx - 1].lstrip(" \t")
            is_list = prev.startswith(("-", "*", "+")) or bool(_NUM_LIST_START_RE.match(lines[idx - 1]))
            if not drop[idx - 1] and not (line.lstrip().startswith("-") and is_list):
                drop[idx] = True
                up = idx - 1
                while up >= 0 and not drop[up] and lines[up].strip():
                    p_up = lines[up].lstrip(" \t")
                    if p_up.startswith(("-", "*", "+")) or _NUM_LIST_START_RE.match(lines[up]):
                        break
                    drop[up] = True
                    up -= 1
                idx += 1
                continue
        if "|" in line and _GFM_SEP_LINE_RE.match(line):
            drop[idx] = True
            if idx > 0 and not drop[idx - 1] and "|" in lines[idx - 1]:
                drop[idx - 1] = True
            dn = idx + 1
            while dn < len(lines) and not drop[dn] and lines[dn].strip() and not _ATX_SKIP_RE.match(lines[dn]):
                drop[dn] = True
                dn += 1
            idx = dn
            continue
        idx += 1
    return "\n".join("" if drop[i] else line for i, line in enumerate(lines))


def _refutation_or_check_query(plan) -> bool:
    """True only for explicit Korean refutation, correction, or neutral-check requests."""
    if _comparison_query(plan):
        return False
    query = _normalized(plan.raw_query)
    if not _HAS_HANGUL_RE.search(query):
        return False
    query_no_titles = _strip_marked_titles(query)
    # Mask negated refutation phrases instead of aborting so a trailing neutral check still qualifies.
    unnegated = _NEGATED_REFUTATION_RE.sub(" ", query_no_titles)
    if _NEUTRAL_CHECK_RE.search(unnegated):
        return True
    if _REFUTATION_SOURCE_RE.search(unnegated) and not _STRONG_REFUTATION_RE.search(unnegated):
        return False
    if _REFUTATION_QUERY_RE.search(unnegated):
        return True
    if re.search(r"여부(?!\s*관련)", unnegated) and not _SUPPORT_REQUEST_RE.search(unnegated):
        return True
    return False


def _marked_work_titles(text: str) -> tuple[str, ...]:
    titles = []
    for match in _MARKED_TITLE_RE.finditer(_normalized(text)):
        if _MARKED_PAIR.get(match[1]) == match[3]:
            compact = "".join(match[2].split())
            if compact:
                titles.append(compact)
    return tuple(dict.fromkeys(titles))


def _marked_title_pairs(text: str) -> tuple[tuple[str, str], ...]:
    pairs = []
    for match in _MARKED_TITLE_RE.finditer(_normalized(text)):
        if _MARKED_PAIR.get(match[1]) == match[3]:
            compact = "".join(match[2].split())
            if compact:
                pairs.append((match[1], compact))
    return tuple(dict.fromkeys(pairs))


def _marked_title_quote_terms(plan) -> tuple[str, ...]:
    """Return title core terms only for a bare single marked-title quote request."""
    if (plan.must_include or plan.exclude_terms or plan._context_text or plan.profile_aliases
            or plan.word_question or plan.entity_type != "any"
            or _comparison_query(plan) or _refutation_or_check_query(plan)):
        return ()
    query = _normalized(plan.raw_query).strip()
    titles = [match for match in _MARKED_TITLE_RE.finditer(query) if _MARKED_PAIR.get(match[1]) == match[3]]
    if len(titles) != 1 or titles[0].start() != 0:
        return ()
    tail = " ".join(query[titles[0].end():].split())
    if not tail or len(tail) > 80 or not _TITLE_QUOTE_TAIL_RE.fullmatch(tail):
        return ()
    title_tokens = {_normalized(tok) for tok in _tokens(titles[0][2])}
    if not title_tokens:
        return ()
    terms = tuple(term for term in plan.core_terms if term in title_tokens)
    return terms if terms and len(terms) == len(title_tokens) else ()


def _non_generic_work_titles(text: str) -> tuple[str, ...]:
    titles = _marked_work_titles(text)
    if len(titles) <= 1:
        return titles
    filtered = tuple(
        title for title in titles
        if not _GENERIC_NOTICE_TITLE_RE.search(title)
    )
    return filtered or titles


def _quoted_subject_titles(text: str) -> tuple[str, ...]:
    titles = []
    for match in _QUOTED_SUBJECT_RE.finditer(_normalized(text)):
        if _QUOTED_SUBJECT_PAIR.get(match[1]) == match[3]:
            compact = "".join(match[2].split())
            if compact:
                titles.append(compact)
    return tuple(dict.fromkeys(titles))


def _sentence_spans(text: str):
    start = 0
    for match in _SENTENCE_SPLIT_RE.finditer(text):
        if match.start() > start:
            yield start, match.start()
        start = match.end()
    if start < len(text):
        yield start, len(text)


def _sentence_topic_marks(sentence: str) -> list[tuple[int, int, str]]:
    """Collect marked work-title spans in sentence outside curly or ASCII quotes."""
    marks: list[tuple[int, int, str]] = []
    in_dq = 0
    in_sq = 0
    in_ascii_dq = False
    in_ascii_sq = False
    quote_positions = set()
    slen = len(sentence)
    for idx, ch in enumerate(sentence):
        if ch == "“":
            in_dq += 1
        elif ch == "”" and in_dq > 0:
            in_dq -= 1
        elif ch == "‘":
            in_sq += 1
        elif ch == "’" and in_sq > 0:
            in_sq -= 1
        elif ch == '"':
            in_ascii_dq = not in_ascii_dq
        elif ch == "'":
            prev_alnum = idx > 0 and sentence[idx - 1].isascii() and sentence[idx - 1].isalnum()
            next_alnum = idx + 1 < slen and sentence[idx + 1].isascii() and sentence[idx + 1].isalnum()
            if not (prev_alnum and next_alnum):
                in_ascii_sq = not in_ascii_sq
        if in_dq or in_sq or in_ascii_dq or in_ascii_sq:
            quote_positions.add(idx)
    for m in _MARKED_TITLE_RE.finditer(sentence):
        if _MARKED_PAIR.get(m[1]) == m[3] and m.start() not in quote_positions:
            compact = "".join(m[2].split())
            if compact:
                marks.append((m.start(), m.end(), compact))
    return marks


def _span_binds_to_req_titles(
    sentence: str,
    local_start: int,
    local_end: int,
    req_titles: tuple[str, ...],
    topic_marks: list[tuple[int, int, str]],
) -> bool:
    """Bind a negation span inside a sentence to its nearest preceding non-quoted work title."""
    # Reject if any non-requested title starts inside the negation span itself.
    for m in _MARKED_TITLE_RE.finditer(sentence):
        if (_MARKED_PAIR.get(m[1]) == m[3]
                and local_start <= m.start() < local_end
                and "".join(m[2].split()) not in req_titles):
            return False
    preceding = [mark for mark in topic_marks if mark[0] < local_end]
    if not preceding:
        return False
    prev_start, prev_end, prev_title = preceding[-1]
    if prev_title not in req_titles:
        return False
    if _CONTRAST_AFTER_TITLE_RE.match(sentence[prev_end:]):
        return False
    between = sentence[prev_end:local_start] if prev_end < local_start else ""
    if between and (
        between.count("‘") > between.count("’")
        or between.count("“") > between.count("”")
        or between.count('"') % 2 == 1
        or between.count("'") % 2 == 1
        or _NEW_CLAUSE_TOPIC_RE.search(between)
    ):
        return False
    return True


def _allowed_sense_negation_spans(view, plan) -> list[tuple[int, int]]:
    """Return authored sense_negation spans eligible for refutation/check relaxation.

    Only spans inside sentences that name every requested work title (or quoted
    subject) qualify, preventing document-wide relaxation from leaking corrections
    about a different work or unrelated sentence.
    """
    if not _refutation_or_check_query(plan) or not view.authored_sense_negation_ranges:
        return []
    if _non_coverage_hits_marked_title(view, plan):
        return []
    req_titles = _non_generic_work_titles(plan.raw_query)
    quoted_subjects = () if req_titles else _quoted_subject_titles(plan.raw_query)
    allowed: list[tuple[int, int]] = []
    for s_left, s_right in _sentence_spans(view.normalized):
        local = [
            span for span in view.authored_sense_negation_ranges
            if span[0] < s_right and s_left < span[1]
        ]
        if not local:
            continue
        sentence = view.normalized[s_left:s_right]
        if req_titles:
            sentence_titles = set(_marked_work_titles(sentence))
            if not all(title in sentence_titles for title in req_titles):
                continue
            topic_marks = _sentence_topic_marks(sentence)
            local = [
                span for span in local
                if _span_binds_to_req_titles(
                    sentence, max(0, span[0] - s_left), min(len(sentence), span[1] - s_left),
                    req_titles, topic_marks,
                )
            ]
            if not local:
                continue
        elif quoted_subjects:
            compact_sentence = "".join(sentence.split())
            if not all(subj in compact_sentence for subj in quoted_subjects):
                continue
        else:
            subject_terms = [
                term for term in plan.core_terms
                if not is_request_word(term) and term not in _GRAMMAR
            ]
            if not subject_terms:
                continue
            matched_subjs = [term for term in subject_terms if _contains(sentence, term, plan, normalized=True)]
            if len(matched_subjs) < len(subject_terms) and len(matched_subjs) < 2:
                continue
        allowed.extend(local)
    return list(dict.fromkeys(allowed))


def _non_coverage_hits_marked_title(view, plan) -> bool:
    """Reject when authored non_coverage names a requested work title with no body coverage."""
    authored = view.authored_non_coverage_ranges
    if not authored:
        return False
    req_titles = _marked_work_titles(plan.raw_query)
    if not req_titles:
        return False
    non_cov_titles = {
        title
        for left, right in authored
        for title in _marked_work_titles(view.normalized[left:right])
    }
    if not non_cov_titles:
        return False
    masked = sorted([*authored, *view.headings])
    outside = _mask_ranges(view.normalized, masked)
    outside_titles = set(_marked_work_titles(outside))
    # Allow a narrow sub-aspect disclaimer only when the immediately following sentence
    # supplies a pronoun correction with no intervening other work title
    # (e.g. "『A』의 줄거리는 다루지 않습니다. 이 작품은 장편이 아니라 연작입니다.").
    subaspect_only = all(
        (stripped := _MARKED_TITLE_RE.sub("", view.normalized[left:right]))
        and re.search(r"의\s+[가-힣]+", stripped)
        and not re.search(r"여부|전체|전반|전부|내용", stripped)
        for left, right in authored
    )
    if subaspect_only and view.authored_sense_negation_ranges:
        spans = list(_sentence_spans(view.normalized))
        for idx, (s_left, s_right) in enumerate(spans):
            if not any(left < s_right and s_left < right for left, right in authored):
                continue
            if idx + 1 >= len(spans):
                continue
            n_left, n_right = spans[idx + 1]
            if not any(left < n_right and n_left < right for left, right in view.authored_sense_negation_ranges):
                continue
            nxt_text = view.normalized[n_left:n_right]
            nxt_titles = _marked_work_titles(nxt_text)
            if _PRONOUN_WORK_RE.search(nxt_text) and not any(t not in req_titles for t in nxt_titles):
                return False
    return any(title in non_cov_titles and title not in outside_titles for title in req_titles)


def _support_sense_negation_conflict(view, plan, body_positive, denied) -> bool:
    """Block affirmative support quotation requests when the same sentence negates a requested term."""
    if (_comparison_query(plan) or _refutation_or_check_query(plan) or not view.complete
            or not view.authored_sense_negation_ranges):
        return False
    query = _normalized(plan.raw_query)
    if not _HAS_HANGUL_RE.search(query) or not _SUPPORT_REQUEST_RE.search(query):
        return False
    req_titles = _non_generic_work_titles(plan.raw_query)
    query_view = PreparedText(plan.raw_query)
    # Include both denied terms and quotation-ending core-term stems (e.g., 500명이라는 -> 500명)
    # as long as the stem is not negated in the query itself or affirmed outside denied ranges.
    # Do not strip single-syllable particles like 이/가 (avoids 소설가->소설, 고양이->고양).
    candidates = list(dict.fromkeys(denied))
    for term in plan.core_terms:
        stem = re.sub(r"이?라(?:는|고)$", "", term)
        if (stem != term and len(stem) >= 2 and not is_request_word(stem) and stem not in _GRAMMAR
                and not _contains(view.positive, stem, plan, normalized=True)):
            candidates.append(stem)
    if not candidates:
        return False
    query_denied = set(_support(query_view, candidates, plan)[1])
    meaningful_denied = [
        term for term in dict.fromkeys(candidates)
        if term not in query_denied and not is_request_word(term) and term not in _GRAMMAR
        and any(len(form) >= 2 for form in _forms(term, plan))
    ]
    if not meaningful_denied:
        return False
    anchor_core = [
        term for term in plan.core_terms
        if term not in meaningful_denied and term not in denied
        and not is_request_word(term) and term not in _GRAMMAR
    ]
    for s_left, s_right in _sentence_spans(view.normalized):
        local_spans = [(max(s_left, left), min(s_right, right))
                       for left, right in view.authored_sense_negation_ranges if left < s_right and s_left < right]
        if not local_spans:
            continue
        sentence = view.normalized[s_left:s_right]
        if req_titles:
            if not all(title in set(_marked_work_titles(sentence)) for title in req_titles):
                continue
            topic_marks = _sentence_topic_marks(sentence)
            local_spans = [
                span for span in local_spans
                if _span_binds_to_req_titles(
                    sentence, span[0] - s_left, span[1] - s_left,
                    req_titles, topic_marks,
                )
            ]
            if not local_spans:
                continue
        else:
            if not anchor_core:
                continue
            matched_anchors = [
                term for term in anchor_core
                if _contains(sentence, term, plan, normalized=True)
                or (len(term) >= 3 and term[-1] in "이가은는을를"
                    and _contains(sentence, term[:-1], plan, normalized=True))
            ]
            if len(matched_anchors) < len(anchor_core) and len(matched_anchors) < 2:
                continue
        if not any(_contains(sentence, term, plan, normalized=True) for term in body_positive):
            continue
        # Strip only a leading valid bracketed work-title topic + particle so a title
        # topic leak cannot block a corrected alternative, while "『A』가 아니라 『B』" stays caught.
        cleaned_locals = []
        for left, right in local_spans:
            seg = view.normalized[left:right]
            topic = _LEAD_WORK_TOPIC_RE.match(seg)
            tail = seg[topic.end():].strip() if topic else ""
            if (topic and _MARKED_PAIR.get(topic[1]) == topic[3] and tail
                    and tail not in view.normalized[right:]):
                seg = seg[topic.end():]
            cleaned_locals.append(seg)
        local_denied = "\n\x00\n".join(cleaned_locals)
        if _matched(local_denied, meaningful_denied, plan, normalized=True):
            return True
    return False


# A positive lexical or semantic match must not overrule an explicit conflict.
QUOTATION_CONFLICTS = frozenset({
    "record_title_mismatch", "record_artist_mismatch", "quotation_attribute_mismatch",
    "activity_weekday_mismatch", "activity_time_mismatch", "activity_topic_mismatch",
    "activity_eligibility_mismatch",
    "table_status_mismatch", "table_unit_mismatch", "table_row_mismatch", "table_value_mismatch",
})


def _quotation_conflict(plan, body, *, markdown, tables, title_positive, body_positive):
    """Check narrow literal requests only where the observed body can contradict them."""
    query = plan.raw_query
    if not plan._context_text and not plan.profile_aliases and not (set(title_positive) - set(body_positive)):
        if reason := activity_conflict(query, body):
            return reason
        if reason := deadline_time_conflict(query, body, markdown=markdown):
            return reason
        if reason := eligibility_conflict(query, body, markdown=markdown):
            return reason
        if (not tables and not plan.must_include and not plan.exclude_terms and _WORK_MARK.search(query)
                and len(body) <= 64_000 and not _MARKUP.search(_HEADING_LINE_RE.sub("", body))):
            return marked_quote_conflict(query, body, marked_credits, marked_notices)
    return None


def evaluate_document_alignment(page, plan, *, expired=None):
    title, body = str(page.get("title") or ""), str(page.get("markdown") or "")
    markdown = page.get("content_kind") != "plain_text"
    tables = _parsed_tables(body) if markdown else ()
    navigation_only = (page.get("content_kind") not in {"metadata_observation", "collection_record"}
                       and (page.get("quality", {}).get("navigation_only")
                            or not tables and text_navigation_only(body, title=title)))
    hold_navigation = navigation_only and not plan.navigation_requested
    indexed_body = _mask_ranges(body, _restricted_table_ranges(body, tables))
    scope = plan.scope_request
    mismatches = _document_mismatches(plan, indexed_body, page, tables)
    body_view = PreparedText(indexed_body, literal_source=body if markdown else None)
    raw_body_view = body_view
    title_view = _polarity_view(title)
    comparison = _comparison_query(plan)
    protected = bool(navigation_only or page.get("content_kind") in {"metadata_observation", "collection_record"})
    refutation_sense = False
    check_quote = (not comparison and body_view.complete and not protected
                   and _HAS_HANGUL_RE.search(_normalized(plan.raw_query)) is not None)
    check_work = check_quote and _WORK_MARK.search(plan.raw_query)
    credit = (_work_reading(plan.raw_query, indexed_body, markdown=markdown, plan=plan, expired=expired)
              if check_work else WorkEvidence())
    role_term = credit.role_term
    # Only an exact assignment in ordinary prose supports an inflected role.
    # Do not add particle variants to global term matching or to caller hints.
    if role_term and (plan._context_text or plan.profile_aliases or plan.exclude_terms or body_view.ranges
                      or role_term not in plan.core_terms or markdown and _MARKUP.search(
                          _HEADING_LINE_RE.sub("", indexed_body))):
        role_term = None
    body_positive, denied, weekday = _reader_support(
        body_view, plan, tables=tables, protected=protected, role_term=role_term)
    if plan.word_question and page.get("content_kind") == "metadata_observation":
        body_positive = [term for term in body_positive if term != plan.word_question.word]
    body_context, denied_context = _support(body_view, plan.context_terms, plan)
    title_positive = _support(title_view, plan.core_terms, plan)[0]
    title_context = _support(title_view, plan.context_terms, plan)[0]
    matched = list(dict.fromkeys([term for term in (*title_positive, *body_positive)
                                 if comparison or term not in denied]))
    context = list(dict.fromkeys([term for term in (*title_context, *body_context)
                                 if comparison or term not in denied_context]))
    if comparison:
        matched = list(dict.fromkeys([*matched, *denied]))
    # Only relax matching authored sense_negation spans for a refutation/check query
    # when those spans would otherwise cause a topical_denial_conflict; never downgrade
    # queries that already pass with ordinary positive evidence.
    allowed_sense_spans = (
        _allowed_sense_negation_spans(raw_body_view, plan)
        if (not comparison and not protected and body_view.complete
            and (_authored_denial_conflict(body_view, plan, matched, context, denied, denied_context)
                 or not body_context and _author_disclaims_topic(body_view, denied, plan)))
        else []
    )
    if allowed_sense_spans and not _non_coverage_hits_marked_title(raw_body_view, plan):
        candidate_view = raw_body_view.relax_sense_negation_spans(allowed_sense_spans)
        c_bp, c_denied, c_weekday = _reader_support(
            candidate_view, plan, tables=tables, protected=protected, role_term=role_term)
        if plan.word_question and page.get("content_kind") == "metadata_observation":
            c_bp = [term for term in c_bp if term != plan.word_question.word]
        c_bc, c_dc = _support(candidate_view, plan.context_terms, plan)
        c_matched = list(dict.fromkeys([term for term in (*title_positive, *c_bp) if term not in c_denied]))
        c_context = list(dict.fromkeys([term for term in (*title_context, *c_bc) if term not in c_dc]))
        still_denied = (
            _authored_denial_conflict(candidate_view, plan, c_matched, c_context, c_denied, c_dc)
            or not c_bc and _author_disclaims_topic(candidate_view, c_denied, plan)
        )
        if not still_denied:
            refutation_sense = True
            body_view = candidate_view
            body_positive, denied, weekday = c_bp, c_denied, c_weekday
            body_context, denied_context = c_bc, c_dc
            matched, context = c_matched, c_context
    needs_joined = any(_SHORT_HANGUL.fullmatch(form)
        for term in (*matched, *context) for form in _forms(term, plan))
    observed_positive = title_view["positive"] + "\n" + body_view["positive"] if needs_joined else ""
    weak_context = _weak_short_terms(observed_positive, context, plan, normalized=True) if observed_positive else []
    context = [term for term in context if term not in weak_context]
    # The metadata fallback renders JSON as Markdown even when no body was read.
    must_terms = [(term, _must_match_term(term)) for term in plan.must_include]
    must_view = None
    if must_terms and not hold_navigation and page.get("content_kind") != "metadata_observation":
        if tables:
            visible, headings = _visible_markdown(body, table_requirements=True)
            must_view = PreparedText(visible, heading_lines=headings)
        else:
            must_view = body_view.literal_view
            if refutation_sense and must_view is not body_view:
                must_allowed = _allowed_sense_negation_spans(must_view, plan)
                if must_allowed:
                    must_view = must_view.relax_sense_negation_spans(must_allowed)
    must_missing = [original for original, term in must_terms if must_view is None
                    or term in denied or term in denied_context or not _required_evidence(must_view, term, plan)]
    references = inline_api_evidence(
        body, str(page.get("final_url") or page.get("url") or ""),
        [term for original, term in must_terms if original in must_missing and term not in (*denied, *denied_context)],
    ) if must_view is not None else {}
    if references:
        must_missing = [original for original, term in must_terms if original in must_missing and term not in references]
    active, contrast = _exclusions(body, plan, body_view, positive=bool(body_positive or body_context))
    title_active = _exclusions(title, plan, title_view, positive=bool(title_positive or title_context))[0]
    active += title_active
    signal = _entity_signal(page, plan.entity_type)
    source = None if page.get("content_kind") in {"metadata_observation", "collection_record"} else body_view
    weak_short = _weak_source_terms(observed_positive, matched, plan, source) if observed_positive else []
    phrase = _phrase(body_view, plan, weak_terms=weak_short)
    coverage = len(matched) / max(1, len(plan.core_terms))
    compact_topic = _compact_hangul_topic(plan) if active else None
    compact_match = compact_topic and _right_bounded_match(body_view.positive, compact_topic, plan)
    phrase_count = _phrase_evidence_count(body_view, plan, compact_topic) if active >= 2 and not comparison else 0
    discriminating = [term for term in plan.context_terms if any(char.isalpha() for char in term)
                      and not any(_contains(term, core, plan) and _contains(core, term, plan) for core in plan.core_terms)]
    context_ok = bool(set(context) & set(discriminating))
    must_extra = any(original not in must_missing
        and not _weak_short_terms(must_view.positive, _tokens(term), plan, normalized=True)
        and any(word not in plan.core_terms and word not in _GRAMMAR for word in _tokens(term))
        for original, term in must_terms)
    strong_exclusion_context = (len(plan.core_terms) >= 2 and _enough(matched, plan)
                                or compact_match or context_ok or must_extra or signal["match"] in {"match", "mixed"})
    alternatives = _alternative_headings(body, plan) if markdown and plan.exclude_terms else {}
    repeated = (not comparison and active >= 2 and active > max(1, phrase_count + len(context))
                and not _isolated_alternative(body_view, plan, alternatives, title, title_active))
    hard_exclusion = bool(active and (not strong_exclusion_context
        or title_active and not compact_match and len(title_positive) < max(1, len(plan.core_terms) / 2)
        or repeated
        or refutation_sense
        or (_refutation_or_check_query(plan) and bool(raw_body_view.authored_sense_negation_ranges))))
    refutation_missing_title = False
    if (not comparison and body_view["complete"] and _refutation_or_check_query(plan)
            and raw_body_view.authored_sense_negation_ranges):
        req_titles = _non_generic_work_titles(plan.raw_query)
        if req_titles:
            prose_text = _mask_ranges(raw_body_view.normalized, raw_body_view.headings)
            prose_compact = "".join(prose_text.split())
            sense_other_title = False
            for s_left, s_right in _sentence_spans(prose_text):
                if any(left < s_right and s_left < right for left, right in raw_body_view.authored_sense_negation_ranges):
                    if any(t not in req_titles for t in _marked_work_titles(prose_text[s_left:s_right])):
                        sense_other_title = True
                        break
            if sense_other_title and not any(title in prose_compact for title in req_titles):
                refutation_missing_title = True
    # In "〈... 풀〉은 A가 아니라 B다" the negation window can start
    # inside the title. Keep the actual denied value and any non-coverage
    # checks, but do not count the title and its particle against B.
    title_only = (credit.bound and denied and not denied_context and not body_view.authored_non_coverage_ranges
                  and any(_WORK_MARK.search(body_view.normalized, start, end)
                          for start, end in body_view.authored_sense_negation_ranges)
                  and any(all(term in {"은", "는", "이", "가"} or term in name for term in denied)
                          for name in _marked_work_titles(plan.raw_query)))
    denial_conflict = bool(not comparison and body_view["complete"] and (
        not title_only and _authored_denial_conflict(body_view, plan, matched, context, denied, denied_context)
        or not body_context and _author_disclaims_topic(body_view, denied, plan)
        or (_refutation_or_check_query(plan) and _non_coverage_hits_marked_title(raw_body_view, plan))
        or refutation_missing_title
        or (not refutation_sense and _support_sense_negation_conflict(raw_body_view, plan, body_positive, denied))))
    eligible, level, reason = True, "medium", "positive_lexical_support"
    compare_record = comparison and body_view.complete and not protected and COMPARE_RECORD.search(plan.raw_query)
    table = (year_table_evidence(plan.raw_query, indexed_body, tables=tables, title=title)
             if (check_quote or compare_record) and markdown else TableEvidence())
    corroborated_three = (
        len(plan.core_terms) == 3 and len(matched) >= 2 and phrase
        and not denied and not weak_short and signal["match"] != "conflict"
        and (context_ok or must_extra or signal["match"] == "match")
    )
    short_pair_guard = _all_short_hangul(plan.core_terms, plan) and not (context_ok or must_extra or signal["match"] == "match")
    title_context_ok = (
        len(title_positive) == len(plan.core_terms)
        and bool(body_positive or body_context or must_extra)
        and (not short_pair_guard
             or _phrase(title_view, plan, weak_terms=weak_short)
             or _near(title_view["positive"], plan.core_terms, plan, weak_terms=weak_short, window=16, normalized=True))
    )
    near_window = 32 if len(plan.core_terms) == 2 and short_pair_guard else 160
    paragraph_multi_ok = (
        len(matched) >= 3 and len(body_positive) >= 3
        and not weak_short and not denied and signal["match"] != "conflict"
    )
    if scope.conflicts:
        eligible, level, reason = False, "mismatch", "conflicting_scope"
    elif must_missing:
        eligible, level, reason = False, "mismatch", "missing_must_include"
    elif hard_exclusion:
        eligible, level, reason = False, "mismatch", "excluded_by_intent"
    elif denial_conflict:
        eligible, level, reason = False, "mismatch", "topical_denial_conflict"
    elif mismatches:
        eligible, level, reason = False, "mismatch", "scope_mismatch"
    elif not comparison and (conflict := record_mismatch(plan.raw_query, page)):
        eligible, level, reason = False, "mismatch", conflict
    elif credit.bound is False:
        # A neighbouring title, role or edition does not answer this
        # quotation request. This is not a claim-stance contradiction.
        eligible, level, reason = False, "mismatch", "work_condition_unbound"
    elif (check_quote and (conflict := credit.conflict or table.conflict or _quotation_conflict(
              plan, indexed_body, markdown=markdown, tables=tables,
              title_positive=title_positive, body_positive=body_positive))):
        eligible, level, reason = False, "mismatch", conflict
    elif hold_navigation:
        # Distinct from a lexical gap. A positive semantic rerank cannot
        # establish any body evidence on the other end of a link.
        eligible, level, reason = False, "mismatch", "navigation_only"
    elif len(plan.core_terms) == 1 and discriminating and not context_ok and not must_extra and signal["match"] not in {"match", "mixed"}:
        eligible, level, reason = False, "mismatch", "unverified_bare_context"
    elif plan.core_terms and not body_positive and not body_context and not must_extra and not comparison:
        eligible, level, reason = False, "mismatch", "metadata_only_match"
    elif plan.core_terms and not _enough(matched, plan):
        title_terms = _marked_title_quote_terms(plan)
        req_pairs = _marked_title_pairs(plan.raw_query) if title_terms else ()
        prose_hit = False
        if (title_terms and body_view["complete"] and not protected and not denied
                and all(term in body_positive for term in title_terms)
                and len(req_pairs) == 1):
            prose_only = _prose_only_for_title_quote(body, tables, markdown=markdown)
            if prose_only is not None:
                prose_view = PreparedText(prose_only, markdown=markdown)
                prose_hit = prose_view.complete and req_pairs[0] in _marked_title_pairs(prose_view.positive)
        if prose_hit:
            level, reason = "weak", "partial_meaning_support"
        else:
            eligible, level, reason = False, "mismatch", "partial_term_only"
    elif plan.word_question and plan.word_question.word not in body_positive:
        level, reason = "weak", "partial_meaning_support"
    elif weak_short:
        level, reason = "weak", "short_compound_only"
    elif len(plan.core_terms) == 1 and not context_ok and not must_extra and signal["match"] not in {"match", "mixed"}:
        level, reason = "weak", "bare_meaning_unverified"
    # A type mismatch describes metadata and can coexist with relevant prose.
    elif denied or signal["match"] == "conflict" or (len(plan.core_terms) <= 3 and coverage < 1 and not corroborated_three):
        level, reason = "weak", "partial_meaning_support"
    elif (coverage == 1 if len(plan.core_terms) <= 3 else coverage >= .65) and (phrase or title_context_ok):
        level, reason = ("weak", "refutation_sense_negation") if refutation_sense else (
            "strong", "phrase_match" if phrase else "title_context")
    elif (not phrase and not weekday and not role_term and not paragraph_multi_ok
          and not _near(body_view.positive, plan.core_terms, plan, weak_terms=weak_short, window=near_window, normalized=True)
          and not context_ok and not must_extra):
        level, reason = "weak", "weak_nonadjacent_context"
    if eligible and refutation_sense and level in {"strong", "medium"}:
        level, reason = "weak", "refutation_sense_negation"
    elif (eligible and not refutation_sense and not comparison and not protected
          and body_view["complete"]
          and (allowed_extra := _allowed_sense_negation_spans(raw_body_view, plan))
          and (level == "weak" and denied or _non_generic_work_titles(plan.raw_query))):
        # Re-evaluate exclusions and support fields on the relaxed view so
        # exclude_terms cannot be bypassed by a delayed sense_negation relaxation.
        resolved_view = raw_body_view.relax_sense_negation_spans(allowed_extra)
        r_bp, r_denied, r_weekday = _reader_support(
            resolved_view, plan, tables=tables, protected=protected, role_term=role_term)
        if plan.word_question and page.get("content_kind") == "metadata_observation":
            r_bp = [term for term in r_bp if term != plan.word_question.word]
        r_bc, r_dc = _support(resolved_view, plan.context_terms, plan)
        r_matched = list(dict.fromkeys([term for term in (*title_positive, *r_bp) if term not in r_denied]))
        r_context = list(dict.fromkeys([term for term in (*title_context, *r_bc) if term not in r_dc]))
        r_active, r_contrast = _exclusions(body, plan, resolved_view, positive=bool(r_bp or r_bc))
        r_active += title_active
        if r_active:
            eligible, level, reason = False, "mismatch", "excluded_by_intent"
            active = r_active
            contrast = r_contrast
            body_positive, denied, weekday = r_bp, r_denied, r_weekday
            body_context, denied_context = r_bc, r_dc
            matched, context = r_matched, r_context
            coverage = len(matched) / max(1, len(plan.core_terms))
            phrase = _phrase(resolved_view, plan, weak_terms=weak_short)
        elif not (_authored_denial_conflict(resolved_view, plan, r_matched, r_context, r_denied, r_dc)
                  or not r_bc and _author_disclaims_topic(resolved_view, r_denied, plan)):
            refutation_sense = True
            body_view = resolved_view
            body_positive, denied, weekday = r_bp, r_denied, r_weekday
            body_context, denied_context = r_bc, r_dc
            matched, context = r_matched, r_context
            contrast = r_contrast
            if needs_joined:
                r_obs_pos = title_view["positive"] + "\n" + resolved_view["positive"]
                weak_context = _weak_short_terms(r_obs_pos, context, plan, normalized=True)
                context = [term for term in context if term not in weak_context]
                weak_short = _weak_source_terms(r_obs_pos, matched, plan, None if protected else resolved_view)
            coverage = len(matched) / max(1, len(plan.core_terms))
            phrase = _phrase(body_view, plan, weak_terms=weak_short)
            if level in {"strong", "medium"} or (
                not r_denied and reason == "partial_meaning_support"
                and (len(plan.core_terms) > 3 or coverage == 1 or corroborated_three)
            ):
                level, reason = "weak", "refutation_sense_negation"
    if eligible and table.unresolved:
        # A figure in another year, column or population can be a useful
        # lead. It cannot establish the requested claim, even on a phrase hit.
        level, reason = "weak", "table_condition_unbound"
    # An explicit fee or closing time on another programme is a lexical
    # distractor. Keep the requested programme's own description as a lead.
    previewable = eligible or reason in _GAP_EXCERPT_REASONS
    check_correction = (reason == "topical_denial_conflict" and "몇" in plan.raw_query
                        and raw_body_view.authored_sense_negation_ranges
                        and not raw_body_view.authored_non_coverage_ranges and not mismatches)
    check_limit = (reason == "topical_denial_conflict" and len(raw_body_view.authored_non_coverage_ranges) == 1
                   and not (active or mismatches or plan.scope_request.kinds or raw_body_view.authored_sense_negation_ranges))
    # A bound pipe record has already checked its own notes, just like an HTML table.
    focus = (korean_passage(plan, indexed_body, expired=expired)
             if check_quote and (previewable or check_correction or check_limit) and not tables
             and not table.row_key and not table.unresolved and not credit.bound else None)
    if credit.bound and "~" in indexed_body and _NUMERIC_TILDE.search(indexed_body):
        focus = plan._work_windows.get(indexed_body)
    if focus and (check_correction and focus.local_match != "quantity_correction"
                  or check_limit and focus.local_match != "record_limit"):
        focus = None
    if focus and focus.withhold:
        eligible, level, reason = False, "mismatch", "passage_condition_unbound"
    elif focus and focus.local_match == "record_limit":
        eligible, level, reason = True, "weak", "passage_condition_unbound"
    elif eligible and focus and focus.unbound:
        level, reason = "weak", "passage_condition_unbound"
    elif (focus and focus.local_match and (check_correction or reason == "partial_term_only" and not denied)
          and not (active or plan.scope_request.kinds)
          and matched_query_terms(indexed_body[focus.start:focus.end], plan)):
        # A single statement supplies the named subject and its condition.
        # Retain it for checking without treating aliases as verified support.
        eligible, level, reason = True, "weak", "partial_meaning_support"
    elif (focus and not focus.ranked and raw_body_view.authored_sense_negation_ranges
          and event_quote_claim(" ".join(_normalized(plan.raw_query).split()))):
        # "Free" in an adjacent session can mask "not free" on the one
        # requested. Apply the same support-only guard to the actual span.
        local = PreparedText(indexed_body[focus.start:focus.end])
        if _support_sense_negation_conflict(local, plan, *_support(local, plan.core_terms, plan)):
            eligible, level, reason = False, "mismatch", "topical_denial_conflict"
    if (eligible and markdown and not tables and len(body) > 500
            and page.get("content_kind") not in {"metadata_observation", "collection_record"}):
        from ._prose_evidence import heading_lead
        if lead := heading_lead(body, 0, len(body), plan):
            level, reason = "weak", "heading_only_match"
            body_positive = lead.body_terms
    score = 3 * coverage + 2.5 * phrase + .8 * len(title_positive) / max(1, len(plan.core_terms))
    score += 1.4 * len(context) / max(1, len(plan.context_terms))
    score += .8 if signal["match"] in {"match", "mixed"} else -.5 if signal["match"] == "conflict" else 0
    score -= 1.5 * len(denied) + .8 * active
    if eligible and markdown and not plan.exclude_terms:
        alternatives = _alternative_headings(body, plan)
    elif not eligible:
        alternatives = {}
    support_level = {"strong": "strong", "medium": "moderate", "weak": "weak_unverified", "mismatch": "mismatch"}[level]
    return {"eligible": eligible, "level": level, "support_level": support_level,
        "score": 0.0 if hold_navigation else round(max(0, score), 4), "matched_terms": matched,
        "missing_terms": [term for term in plan.core_terms if term not in matched],
        "positive_body_terms": [] if navigation_only else body_positive, "positive_context_terms": context,
        **({"navigation_only": True} if navigation_only else {}),
        **({"weekday_list": weekday} if weekday else {}),
        **({"work_credit": role_term} if role_term else {}),
        **({"work_condition": True} if credit.bound else {}),
        **({"table_condition_unbound": table.unresolved} if table.unresolved and previewable else {}),
        **({"passage_condition_unbound": True} if focus and focus.unbound else {}),
        **({"table_row_key": table.row_key, "table_record": table.location}
           if eligible and table.row_key and may_select_record(plan) else {}),
        **({"refutation_sense_negation": True} if refutation_sense else {}),
        "weak_short_terms": weak_short,
        "weak_context_terms": weak_context,
        "denied_only_terms": denied, "denied_only_context_terms": denied_context,
        "topic_analysis_complete": body_view["complete"], "missing_must_include": must_missing,
        **({"scope_mismatches": mismatches} if mismatches else {}),
        **({"alternative_headings": alternatives} if alternatives else {}),
        **({"inline_api_references": references} if references else {}),
        "reason": reason, "contrastive_mention": contrast, "entity_signal": signal,
        "incidental_exclusion_mentions": active if eligible else 0,
        "semantic_truth_verified": False}


def section_alignment(text, heading_path, plan, document_alignment, *, token_count=0, protected=False, view=None,
                      source_span=None, table_evidence=None):
    # A literal or word question may require a visible Markdown index.
    if view is None or (view._markdown is None and (
            plan.word_question or plan._symbol_phrases or any(_SYMBOL_LITERAL.search(term) for term in plan.exclude_terms))):
        view = _polarity_view(text, markdown=True)
    if not protected and view._sense_relaxed:
        refutation_sense = True
    else:
        allowed_section_spans = (
            _allowed_sense_negation_spans(view, plan)
            if not protected and document_alignment.get("refutation_sense_negation")
            else []
        )
        refutation_sense = bool(allowed_section_spans)
        if refutation_sense:
            view = view.relax_sense_negation_spans(allowed_section_spans)
    check_work = document_alignment.get("work_credit") or document_alignment.get("work_condition")
    # A section can contain both an unrelated table/fence and a complete
    # paragraph. Only recheck an intact mixed block, never an isolated cell.
    mixed = (check_work and protected and source_span and not table_evidence
             and source_span[1] - source_span[0] == len(text)
             and _MARKUP.search(_HEADING_LINE_RE.sub("", text)))
    credit = (_work_reading(plan.raw_query, text, headings=tuple(heading_path)) if check_work and (not protected or mixed)
              else WorkEvidence())
    if not document_alignment.get("work_credit") and credit.role_term:
        credit = credit._replace(role_term=None)
    body_matched, denied, weekday = _reader_support(
        view, plan, protected=protected or not document_alignment.get("weekday_list"), role_term=credit.role_term)
    headings = _matched(" ".join(heading_path), plan.core_terms, plan)
    comparison = _comparison_query(plan)
    matched = list(dict.fromkeys([*body_matched, *(term for term in headings if comparison or term not in denied)]))
    if comparison:
        matched = list(dict.fromkeys([*matched, *denied]))
    section_context = _support(view, plan.context_terms, plan)[0]
    active, _ = _exclusions(text, plan, view, positive=bool(body_matched or section_context))
    positive_text = view["positive"]
    source = view if not protected and document_alignment.get("level") in {"strong", "medium"} else None
    weak_short = _weak_source_terms(positive_text, matched, plan, source)
    phrase = _phrase(view, plan, weak_terms=weak_short)
    strong_document = document_alignment.get("level") == "strong"
    eligible = bool(document_alignment.get("eligible", True) and (matched or not plan.core_terms))
    # An exact credit elsewhere cannot license a different role in this excerpt.
    if document_alignment.get("work_credit") and not credit.role_term:
        eligible = False
    if document_alignment.get("work_condition") and not credit.bound:
        eligible = False
    if table_key := document_alignment.get("table_row_key"):
        from ._korean_table_grounding import contains_record
        if not protected or not contains_record(plan.raw_query, text, table_key,
                source=document_alignment.get("table_record"), span=source_span, evidence=table_evidence):
            eligible = False
    if plan.word_question and plan.word_question.word not in body_matched:
        eligible = False
    if (eligible and not protected and not plan.navigation_requested
            and text_navigation_only(text, heading=heading_path[-1] if heading_path else "")):
        eligible = False
    if plan.scope_request.conflicts or _section_mismatches(plan.scope_request, text, heading_path):
        eligible = False
    if eligible and heading_path and plan.exclude_terms and not protected and not comparison:
        # A subject label is stronger than a passing mention in the body.
        # An ancestor can list all the options, including the excluded one.
        label = PreparedText(heading_path[-1], markdown=True).literal_view.positive
        ancestors = {_normalized(heading) for heading in heading_path[:-1]}
        if any(_normalized(term) in ancestors or _right_bounded_match(label, term, plan)
               for term in plan.exclude_terms):
            eligible = False
    if heading_path and (alternatives := document_alignment.get("alternative_headings")):
        if _opposed_heading(heading_path[-1], alternatives, view, plan):
            eligible = False
    if not comparison and denied and not matched:
        eligible = False
    if (not protected and document_alignment.get("refutation_sense_negation")
            and not refutation_sense and view.authored_sense_negation_ranges):
        eligible = False
    # A compact Korean concept can have exact body evidence without a bigram.
    compact_topic = _compact_hangul_topic(plan) if active >= 2 and not phrase else None
    compact_match = compact_topic and _right_bounded_match(view.positive, compact_topic, plan)
    if active >= 2 and not (phrase or compact_match or comparison and len(body_matched) >= 2):
        eligible = False
    coverage = len(matched) / max(1, len(plan.core_terms))
    multiplier = coverage ** 1.5 if plan.core_terms else .5
    if strong_document and matched:
        multiplier = max(multiplier, .7)
    if active:
        multiplier *= .6
    if weak_short:
        multiplier *= .35
    if not protected and (token_count or len(_tokens(text))) < 15 and coverage < 1:
        multiplier *= .45
    section_window = (
        32 if len(plan.core_terms) == 2 and _all_short_hangul(plan.core_terms, plan)
        and not document_alignment.get("positive_context_terms") and not plan.must_include
        and document_alignment.get("entity_signal", {}).get("match") != "match" else 80
    )
    near = bool(weekday or credit.role_term) or _near(positive_text, plan.core_terms, plan, weak_terms=weak_short,
                                  window=section_window, normalized=True)
    bonus = 2.5 * phrase + 1.0 * near
    weak_context = _weak_short_terms(positive_text, section_context, plan, normalized=True)
    bonus += .6 * len([term for term in section_context if term not in weak_context]) / max(1, len(plan.context_terms))
    signal = document_alignment.get("entity_signal", {}).get("match")
    bonus += .6 if signal in {"match", "mixed"} else -.2 if signal == "conflict" else 0
    level = "mismatch" if not eligible else "weak" if weak_short or refutation_sense else "strong" if coverage == 1 and not denied else "medium" if strong_document else "weak"
    if eligible and (mixed or document_alignment.get("table_condition_unbound")
                     or document_alignment.get("passage_condition_unbound")
                     or document_alignment.get("refutation_sense_negation")
                     or document_alignment.get("reason") == "refutation_sense_negation"
                     or document_alignment.get("decision_contradiction_unresolved")) and level in {"strong", "medium"}:
        level = "weak"
    return {"eligible": eligible, "score_multiplier": round(multiplier, 4), "score_bonus": round(bonus, 4),
            **({"weekday_list": weekday} if weekday else {}),
            "matched_terms": matched, "denied_only_terms": denied, "weak_short_terms": weak_short, "level": level}


def _candidate_title_terms(candidates, plan, candidate_terms):
    core_terms = set(plan.core_terms)
    for row in candidates[:15]:
        title = str(row.get("title") or "")[:300]
        snippet = str(row.get("snippet") or "")[:300]
        key = (title, snippet)
        terms = candidate_terms.get(key) if candidate_terms is not None else None
        if terms is None:
            terms = frozenset(_core(_tokens(title + " " + snippet), 16))
            if candidate_terms is not None and len(candidate_terms) < 30:
                candidate_terms[key] = terms
        yield terms - core_terms


def intent_diagnostics(plan, candidates, alignments, *, candidate_terms=None):
    """Compute diagnostics, optionally sharing title/snippet terms within a request."""
    rows = list(candidates)
    alignment_rows = list(alignments.values()) if isinstance(alignments, dict) else list(alignments)
    senses = []
    for alignment in alignment_rows:
        signal = alignment.get("entity_signal", {})
        for kind in signal.get("observed_entity_types", []):
            if kind not in senses:
                senses.append(kind)
    titles = list(_candidate_title_terms(rows, plan, candidate_terms))
    pairs = [len(a & b) / max(1, len(a | b)) for index, a in enumerate(titles) for b in titles[index + 1:] if a or b]
    dispersion = (len(senses) >= 2 or len(titles) >= 2 and pairs and sum(pairs) / len(pairs) < .12
                  or any(row.get("reason") == "topical_denial_conflict" for row in alignment_rows))
    bare = plan.clarity == "ambiguous_bare"
    conflicts = plan.scope_request.conflicts
    eligible = sum(bool(row.get("intent_alignment", {}).get("eligible", True)) for row in rows)
    confidence = "low" if bare or conflicts or not alignment_rows else (
        "high" if any(row.get("level") == "strong" and row.get("eligible") for row in alignment_rows) else "medium"
        if any(row.get("eligible") for row in alignment_rows) else "low")
    observations = [{"entity_type": value[:40]} for value in senses[:4]]
    if not observations and dispersion:
        observations = [{"title": str(row.get("title") or "")[:100]} for row in rows[:4]]
    reasons = [row.get("intent_alignment", {}).get("reason") for row in rows
               if row.get("intent_alignment", {}).get("eligible") is False]
    return {"clarity": plan.clarity, "clarification_needed": bool(conflicts or bare and dispersion),
        "context_needed": bare or bool(conflicts),
        **({"scope_conflicts": copy.deepcopy(conflicts)} if conflicts else {}),
        "alignment_confidence": confidence, "confidence_kind": "lexical_structural_support",
        "query_plan": plan.as_dict(),
        "candidate_filter": {"total": len(rows), "eligible": eligible, "skipped": len(rows) - eligible,
            "skipped_partial_term": reasons.count("partial_term_only_in_metadata"),
            "skipped_missing_must": reasons.count("missing_must_include"),
            "skipped_excluded_intent": reasons.count("excluded_by_intent"),
            "deprioritized_partial_term": sum(bool(row.get("intent_alignment", {}).get("missing_terms")) for row in rows)},
        "observed_senses": observations,
        "caller_handoff": {"semantic_truth_verified": False, "verification_required": True,
            "reasons": list(dict.fromkeys([*( ["unspecified_bare_context"] if bare else []),
                *( ["conflicting_scope"] if conflicts else []),
                *( ["scope_mismatch"] if any(row.get("scope_mismatches") for row in alignment_rows) else []),
                *(row["reason"] for row in alignment_rows
                  if row.get("reason") in QUOTATION_CONFLICTS
                  or row.get("reason") in {"decision_claim_contradiction", "work_condition_unbound"}),
                *( ["navigation_only"] if any(row.get("navigation_only") for row in alignment_rows) else []),
                *( ["partial_term_coverage"] if any(row.get("missing_terms") for row in alignment_rows) else []),
                *( ["topical_denial_observed"] if any(row.get("denied_only_terms") or row.get("denied_only_context_terms")
                    for row in alignment_rows) else [])])),
            "action_hint": ("Clarify the conflicting source conditions in scope_conflicts before citing."
                            if conflicts else
                            "Before citing, read the exact source passages and check the user's intended meaning; "
                            "discard off-sense passages or refine the query without losing context.")},
        "note": "Deterministic lexical/structural alignment only, not semantic truth verification. "
                "Bare input leaves context unspecified; observed diversity does not establish intended meaning. "
                "Contrastive exclusions use a bounded local lexical heuristic. "
                "Particle and regular-plural variants are limited index matches, not full morphology."}
