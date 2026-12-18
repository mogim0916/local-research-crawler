"""One optional ordering hint for unscoped Korean keyword results, never verification."""

import re
from typing import NamedTuple
import unicodedata
from urllib.parse import parse_qsl, unquote, urlsplit

from ._query_scope import scope_labels
from .query_formulation import _KOREAN_REQUEST, _QUOTES
from .query_language import is_request_word, literal_variants, quoted_literals

_SOURCE = re.compile(
    r"([가-힣]{2,18}(?:박물관|미술관|과학관|기념관|기록관|도서관|연구소|연구원|백과사전)"
    r"|국립[가-힣]{2,14}원)(?:에서는|에서|에|의|이|가|은|는)?"
)
_PUBLIC_BODY = re.compile(r"([가-힣]{2,20}(?:재단|공단|공사))(?:에서는|에서|에|의|이|가|은|는)?")
_CAUTION = re.compile(
    r"아니|아닌|아님|아닙|않|없(?:음|습니다|다|어)|안\s*(?:함|됨)|비공개|미(?:제공|발표|공개|등록|확인)"
    r"|제외|말고|빼고|대신|비교|차이|대조|구별|달리|다른|관련\s*사이트|목록|모음|링크|바로가기|↗|→|://"
    r"|\b(?:안|못|not|unavailable|missing)\b",
    re.I,
)
_GENERIC = frozenset(
    "자료 정보 원문 설명 안내 이유 의미 역할 방법 원리 배경 원인 대한 관련 공식".split()
)
_SEPARATOR = re.compile(r"[|｜<>›»：:]|\s+[-–—]\s+")
_WORD_QUESTION = re.compile(
    r"""((?:[가-힣]{1,40} ){0,8})['"‘“]([가-힣]{1,40})['"’”][은는이가을를의] (?:어떻게 )?"""
    r"(발음|표기|활용|뜻|어원|품사|띄어쓰기)"
    r"(?:(?:하|되)(?:나요|죠)|합니까|됩니까|해요|해야 하나요|[은는이가을를]?(?: 무엇인가요?| 뭐예요| 알려주세요)?)"
    r"[?？.]?"
)
_WORD_QUOTES = re.compile(r"""'[^'\n]*'|‘[^‘’\n]*’|"[^"\n]*"|“[^“”\n]*”|「[^「」\n]*」|『[^『』\n]*』""")


class WordQuestion(NamedTuple):
    word: str
    field: str
    institution: str | None


def conflicting_publisher(text, expected):
    """Nearby attribution can contradict a page title. It cannot certify the publisher."""
    if not expected:
        return False
    for word in re.findall("[가-힣]+", unicodedata.normalize("NFC", text)):
        source = _SOURCE.match(word) or _PUBLIC_BODY.fullmatch(word)
        if source and source[1] != expected:
            return True
    return False


def parse_word_question(query):
    """One explicitly delimited Hangul word followed by a linguistic question."""
    raw = " ".join(unicodedata.normalize("NFC", query).split())
    found = _WORD_QUESTION.fullmatch(raw)
    if (not found or quoted_literals(raw) != [found[2]] or _CAUTION.search(raw)
            or re.search("부터|까지|이후|이전|없|또는|그리고|및|구분|다르게", found[1])):
        return None
    prefix = found[1].split()
    source = prefix and _SOURCE.fullmatch(prefix[0])
    name = source[1] if source and not any(_SOURCE.match(w) for w in prefix[1:]) else None
    return WordQuestion(found[2], found[3], name)


def _word_text(text, word):
    # A particle inside the quotes is part of the cited form. Outside the
    # quotes it can mark the role of the word in the surrounding sentence.
    return _WORD_QUOTES.sub(lambda m: word if m[0][1:-1] == word else "\x00", text)


def mentions_word(text, word):
    if word not in text:
        return False
    return bool(re.search(
        rf"""(?<![\w./?=%&#'"‘“-]){word}(?:[은는이가를을의로에과와]|으로|에서|이?라고)?"""
        r"""(?![\w+#/'"’”-])(?!\s*(?:아니|아닌|아님|아닙|말고|제외|빼고))""",
        _word_text(text, word),
    ))


def word_source_title(row, request, *, require_topic):
    """A title label and host suffix are only sampling hints, never credentials."""
    url = urlsplit(row["url"])
    if (not (url.hostname or "").rstrip(".").endswith((".go.kr", ".ac.kr", ".re.kr"))
            or "//" in unquote(url.path + url.query)):
        return False
    title = unicodedata.normalize("NFC", row["title"])
    snippet = unicodedata.normalize("NFC", row.get("snippet") or "")
    labels = [part.strip() for part in _SEPARATOR.split(title)]
    if (not 2 <= len(labels) <= 4 or request.institution not in (labels[0], labels[-1])
            or _CAUTION.search(title + "\n" + snippet) or "없" in title + snippet
            or any((other := _SOURCE.match(w)) and other[1] != request.institution
                   for w in re.findall(r"\w+", title + "\n" + snippet))):
        return False
    if not require_topic:
        return request.word not in title + "\n" + snippet
    topic = rf"{request.word}(?:의)? +{request.field}(?: (?:질문|문의|답변))?"
    return any(re.fullmatch(rf"(?:{topic}|[가-힣]+ \({topic}\))", _word_text(label, request.word))
               for label in labels)


def _prose(snippet):
    if _QUOTES.search(snippet) or re.search(r"[|｜<>›»]", snippet):
        return ""
    # Ignore clipped trailing text and keyword lists when a description is required.
    prose = " ".join(re.findall(r"[^.!?。]*[가-힣](?:다|요)(?=[.!?。])", snippet[:240]))
    return "" if "없" in prose else prose


def _mentions(prose, word):
    return re.search(rf"(?<![\w.-]){word}(?:[은는이가를을의로에과와]|으로|에서)?(?![\w+#-])", prose)


def _named_article(labels, name, terms, subjects, words, snippet):
    for source, heading in (labels, labels[::-1]):
        # A children's section can follow the publisher, but not a review or another name.
        if unit := re.search(r"\s+(?:어린이|청소년)(박물관|미술관|과학관|도서관)$", source):
            if not name.endswith(unit[1]):
                continue
            source = source[: unit.start()]
        if source.replace(" ", "") != name or "없" in snippet:
            continue
        title_words = set(heading.split())
        if not title_words <= terms or not title_words & subjects:
            continue
        if subjects <= title_words and sum(map(len, subjects)) >= 3:
            return True
        # A short or partial heading must name the requested direct object.
        # The description must also mention it in prose.
        if heading + "을" in words or heading + "를" in words:
            modifiers = {literal_variants(w)[-1] for w in words if w.endswith(("에", "에서", "는"))}
            return subjects <= modifiers | {heading} and bool(_mentions(_prose(snippet), heading))
    return False


_WORK_DELIMITERS = {left: right for left, right in ("〈〉", "《》", "「」", "『』", "‘’", "“”", '""', "''")}
_WORK_PARTICLE = r"(?:에는|에서는?|[에이가을를은는의])"
_WORK_END = r"(?: |[.?!？]?$)"


def _work_request(name, words):
    if (not name.endswith(("미술관", "박물관")) or len(words) < 3 or words[1] != "작품"
            or not re.fullmatch("[가-힣]{3,6}", words[0])):
        return None
    # A case particle or quotation marks delimit the requested work. Leave
    # ambiguous multiword names and generic requests to ordinary relevance.
    text = " ".join(words[2:])
    if close := _WORK_DELIMITERS.get(text[0]):
        stop = text.find(close, 1)
        if (2 <= stop <= 121 and text[0] not in text[1:stop]
                and re.match(_WORK_PARTICLE + "?" + _WORK_END, text[stop + 1:])):
            return text[1:stop]
        return None
    # Split the complete particle before imposing a minimum name length.
    # Otherwise a generic request such as 제작에는 turns into a work named 제작에.
    match = re.match(r"([가-힣]{1,40}?)" + _WORK_PARTICLE + _WORK_END, text)
    if not match or len(match[1]) < 3:
        return None
    work = match[1]
    if work in _GENERIC or work in {"소장품", "전시회", "설명문", "작품명", "재료명"}:
        return None
    return work


def record_title_mismatch(raw_query, page):
    """A repeated artist or material cannot identify a different collection item."""
    raw_query = unicodedata.normalize("NFC", raw_query)
    if "작품" not in raw_query:
        return False
    unit, creator = page.get("source_unit"), None
    if isinstance(unit, dict) and unit.get("type") == "collection_item":
        title = unit.get("record_title")
    elif not unit and page.get("engine") == "markdownify:generic-authored-body":
        # A pre-existing capture can lack a labelled field. Do not refetch or
        # rewrite it. Require both the creator/title/year heading and a second
        # literal occurrence of the title before withholding a conflicting lead.
        heading, _, text = (page.get("markdown") or "")[:4096].partition("\n")
        if len(heading) > 512:
            return False
        parts = re.split(r" +(?:\\?\||[·/—–]) +", heading)
        if (len(parts) != 3 or not re.fullmatch(r"#{1,6} [가-힣]{3,6}", parts[0])
                or not re.fullmatch(r"[0-9]{4}", parts[2]) or not 2 <= len(parts[1]) <= 120
                or not any(left + parts[1] + right in text for left, right in ("〈〉", "《》", "「」", "『』"))):
            return False
        creator, title = parts[0].split()[1], parts[1]
    else:
        return False
    query = " ".join(raw_query.split())
    if not isinstance(title, str) or not title or _CAUTION.search(query):
        return False
    words = query.split()
    if not words or not (source := _SOURCE.fullmatch(words[0])):
        return False
    expected = _work_request(source[1], words[1:])
    if not expected or (creator and creator != words[1]):
        return False
    observed = unicodedata.normalize("NFC", title)
    return expected != observed and words[3] != observed


def _artist_record(labels, name, words, snippet, url, titles):
    """A creator's record can diversify reads without identifying a particular work."""
    if len(titles) != 2 or not (work := _work_request(name, words)):
        return False
    artist = words[0]
    # Both leads on the repeated host must independently name the same pair.
    for title in titles:
        if _QUOTES.search(title) or _CAUTION.search(title):
            return False
        if not _mentions(title, artist) or not _mentions(title, work):
            return False
    if labels[0] != name:
        labels = labels[::-1]
    if not 3 <= len(labels) <= 4 or labels[0] != name or labels[-1] != "상세":
        return False
    if not set(labels[1:-1]) <= {"소장품", "소장품 검색"}:
        return False
    # Require a direct biography and corroboration in the original address.
    # Do not guess between named works or synthesize another record URL.
    if re.search(r"없|작품|대표작|[〈《『「<>]", snippet) or not re.match(
        rf"{artist}(?:\s*\([\d–— -]+\))?[은는] [^.!?。]{{1,120}} "
        r"(?:작가|화가|조각가)(?:이다|입니다)[.。]",
        snippet,
    ):
        return False
    values = [value for _, value in parse_qsl(url.query) if re.search("[가-힣]", value)]
    return values == [artist]


def named_source_index(
    raw_query: str, query: str, candidates: list[dict], *, repeated_titles=()
) -> int | None:
    """Find a named publication even when discovery has already moved it forward."""
    if query not in (raw_query, _KOREAN_REQUEST.sub("", raw_query)):
        return None
    raw = unicodedata.normalize("NFC", raw_query).strip()
    if (
        not re.fullmatch(r"[가-힣 ]+[?？.]?", raw)
        or _CAUTION.search(raw)
        or re.search("부터|까지|이후|이전|없이|없는", raw)
        or any(scope_labels(raw))
    ):
        return None
    first, *words = raw.rstrip("?？.").split()
    if any(len(w) > 40 for w in words):
        return None
    if not (source := _SOURCE.fullmatch(first)) or any(_SOURCE.match(w) for w in words):
        return None
    name = source[1]
    terms = {literal_variants(w)[-1] for w in words if 2 <= len(w) and not is_request_word(w)}
    subjects = terms - _GENERIC
    if not subjects:
        return None
    institute = re.fullmatch(r"국립([가-힣]{2,14})원", name)
    fallback = None
    records = []
    for index, row in enumerate(candidates):
        url = urlsplit(row["url"])
        host = (url.hostname or "").rstrip(".")
        # The host constrains the search prior. It does not authenticate the publisher.
        if not host.endswith((".go.kr", ".ac.kr", ".re.kr")):
            continue
        if "//" in unquote(url.path + url.query):
            continue
        title = unicodedata.normalize("NFC", row.get("title") or "")
        snippet = unicodedata.normalize("NFC", row.get("snippet") or "")
        labels = [part.strip() for part in _SEPARATOR.split(title)]
        if (len(labels) != 2 and not repeated_titles) or _CAUTION.search(title + "\n" + snippet):
            continue
        if any(
            (other := _SOURCE.match(word))
            and other[1] != name
            and other[1] not in title.split()
            for word in re.findall(r"\w+", snippet)
        ):
            continue
        if len(labels) != 2:
            if _artist_record(labels, name, words, snippet, url, repeated_titles):
                records.append(index)
            continue
        if _named_article(labels, name, terms, subjects, words, snippet):
            return index
        # A national institute's subject dictionary may omit the full institute
        # name. Require the whole subject, an entry label and independent prose.
        if (
            fallback is None
            and institute
            and host.endswith(".go.kr")
            and len(subjects) >= 3
            and labels[0] == institute[1] + "사전"
            and labels[1] in {"표제어", "항목", "용어"}
        ):
            prose = _prose(snippet)
            if all(_mentions(prose, word) for word in subjects):
                if index < 2:
                    return index
                fallback = index
    if len(records) == 1:
        return records[0]
    return fallback
