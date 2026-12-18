"""Korean institution ordering hints and explicit collection record conflicts."""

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
_WORK_PARTICLE = r"(?:에서[는도]?|에[는도만선]?|으로는?|[이가을를은는의])"
_WORK_END = r"(?: |[.?!？]?$)"
_WORK_PREFIX = re.compile(
    r"""(?P<role>작가 )?(?P<artist>[가-힣]{3,6}?|‘[가-힣]{3,6}’|“[가-힣]{3,6}”|"[가-힣]{3,6}"|'[가-힣]{3,6}')"""
    r"(?P<suffix>의| 작가의?)? "
    r"(?P<label>(?:[0-9]{4}년 )?작품 )?"
)
_UNKNOWN_ARTIST = re.compile(
    r"^(?:작자|제작자|성명|이름)?(?:미상|미확인|미정|불명|익명|무명)[인의]?$"
    r"|알수없|작가|화가|소장|미술|전시|대표|설치|조각"
)
_WORK_CAUTION = re.compile(r"없|아닐|또는|그리고|(?:^| )및 |부터|까지|이후|이전")
_WORK_MARK = re.compile(r"""[〈〉《》「」『』‘’“”'"]""")


class WorkQuestion(NamedTuple):
    institution: str | None
    artist: str
    title: str
    literal_artist: str
    literal_title: str


def parse_work_question(raw_query):
    """Parse one creator and one explicitly bounded title, without changing the query."""
    raw = " ".join(unicodedata.normalize("NFC", raw_query).split())
    if _CAUTION.search(raw) or _WORK_CAUTION.search(raw):
        return None
    first, _, rest = raw.partition(" ")
    source = _SOURCE.fullmatch(first)
    if source:
        if not source[1].endswith(("미술관", "박물관")):
            return None
        raw = rest.removeprefix("소장 ")
    name = source[1] if source else None
    prefix = _WORK_PREFIX.match(raw)
    if not prefix or not (text := raw[prefix.end():]):
        return None
    artist = prefix["artist"].strip("‘’“”'\"")
    if _UNKNOWN_ARTIST.search(artist):
        return None
    # A final 의 may be a syllable in a name. Preserve each possible literal
    # when deciding whether the record actually contradicts the question.
    literal_artist = artist + "의" if artist == prefix["artist"] and prefix["suffix"] == "의" else artist
    if close := _WORK_DELIMITERS.get(text[0]):
        stop = text.find(close, 1)
        tail = text[stop + 1:]
        if (not 2 <= stop <= 121 or not text[1:stop].strip() or _WORK_MARK.search(text[1:stop] + tail)
                or not (prefix["label"] or prefix["role"] or prefix["suffix"] or tail.startswith(" 작품"))
                or not re.match(_WORK_PARTICLE + "?" + _WORK_END, tail)):
            return None
        return WorkQuestion(name, artist, text[1:stop], literal_artist, text[1:stop])
    # Split the complete particle before imposing a minimum name length.
    # Otherwise a generic request such as 제작에는 turns into a work named 제작에.
    match = re.match(r"([가-힣]{1,40}?(?: (?:[0-9]{1,4}|[IVXⅠ-Ⅻ]{1,6}))?)" + _WORK_PARTICLE + _WORK_END, text)
    if not prefix["label"] or not match or len(match[1]) < 3 or _WORK_MARK.search(text):
        return None
    work = match[1]
    if work in _GENERIC or work in {"소장품", "전시회", "설명문", "작품명", "재료명", "설명서", "전시실", "시리즈", "후속작"}:
        return None
    return WorkQuestion(name, artist, work, literal_artist, match[0].rstrip(" .?!？"))


def record_mismatch(raw_query, page):
    """Use a labelled title or a corroborated record heading, never a byline or snippet."""
    unit = page.get("source_unit")
    labelled = isinstance(unit, dict) and unit.get("type") == "collection_item"
    if not labelled and (unit or page.get("engine") != "markdownify:generic-authored-body"):
        return None
    if not (request := parse_work_question(raw_query)):
        return None
    titles = (request.title, request.literal_title)
    title = None
    if labelled:
        title = unit.get("record_title")
        if not isinstance(title, str) or not title.strip():
            return None
        title = unicodedata.normalize("NFC", title)
        if title not in titles:
            return "record_title_mismatch"
    # A pre-existing capture can lack a labelled field. Require the complete
    # creator/title/year heading and the same quoted title in its description.
    heading, _, text = unicodedata.normalize("NFC", (page.get("markdown") or "")[:4096]).partition("\n")
    if not (header := re.fullmatch(r"#{1,6} (.{1,512})", heading)):
        return None
    separator = r" *(?:\\?\||[·/—–]) *" if labelled else r" +(?:\\?\||[·/—–]) +"
    parts = re.split(separator, header[1])
    if len(parts) != 3:
        return None
    creator, work, year = parts
    if labelled and creator == title:
        creator, work = work, creator
    if (not re.fullmatch(r"[가-힣]{3,6}", creator) or not re.fullmatch(r"[0-9]{4}", year)
            or not 2 <= len(work) <= 120 or labelled and work != title):
        return None
    quoted = [left + work + right for left, right in _WORK_DELIMITERS.items()
              if (labelled or left in "〈《「『") and left + work + right in text]
    if creator in (request.artist, request.literal_artist):
        if not labelled and quoted and work not in titles:
            return "record_title_mismatch"
    elif work in titles and not _UNKNOWN_ARTIST.search(creator):
        # The heading's first field could also be a department. Require an
        # attribution to this very work, not just another name in the prose.
        credit = rf"(?<!\w){creator}(?: 작가)?(?:의 (?:(?:[가-힣]{{1,8}} )?작품 )?| 작품 )"
        lead = re.split(r"[.!?。\n]", text.lstrip(), 1)[0]
        if not _CAUTION.search(lead) and any(re.search(credit + re.escape(item), lead) for item in quoted):
            return "record_artist_mismatch"
    return None


def record_title_mismatch(raw_query, page):
    return record_mismatch(raw_query, page) == "record_title_mismatch"


_ART_TERM = re.compile(
    r"""(?<!\S)(?=.[가-힣])(?:‘[가-힣 ]{2,24}’|“[가-힣 ]{2,24}”|'[가-힣 ]{2,24}'|"[가-힣 ]{2,24}")"""
    r"(?=이?라는 (?:예술|미술|조형|표현) (?:형식|양식|기법|장르)(?:[을를의]|(?!\w)))"
)


def _article_or_unavailable(url, text):
    path = unquote(url.path + "?" + url.query)
    return (re.search("없|불가|거부|중단|폐지|미운영|미확정|취소|보도|기사|기자|뉴스|후기", text)
            or "//" in path or re.search(r"\b(?:news|article|press|notice)\b", (url.hostname or "") + path, re.I))


def _artist_record(labels, request, snippet, url, titles):
    """A creator's record can diversify reads without identifying a particular work."""
    if (len(titles) != 2 or not request or request.artist == request.title
            or not re.fullmatch(r"[가-힣 ]{2,40}", request.title)):
        return False
    name, artist, work = request.institution, request.artist, request.title
    # Both leads on the repeated host must independently name the same pair.
    for title in titles:
        for left, right in _WORK_DELIMITERS.items():
            title = title.replace(left + work + right, work).replace(left + artist + right, artist)
        if _QUOTES.search(title) or _CAUTION.search(title):
            return False
        if (not _mentions(title, artist) or not _mentions(title, work)
                or re.search(rf"(?<!\w){work} +(?:[0-9]|[IVXⅠ-Ⅻ]+(?!\w)|연작|시리즈|후속작)", title, re.I)):
            return False
    if labels[0] != name:
        labels = labels[::-1]
    if not 3 <= len(labels) <= 4 or labels[0] != name or labels[-1] != "상세":
        return False
    if not set(labels[1:-1]) <= {"소장품", "소장품 검색"}:
        return False
    # Require a direct biography and corroboration in the original address.
    # Do not guess between named works or synthesize another record URL.
    bio = re.match(
        rf"{artist}(?:\s*\([\d–— -]+\))?[은는] [^.!?。]{{1,120}} "
        r"(?:작가|화가|조각가)(?:이다|입니다)[.。]",
        snippet,
    )
    # Permit one quoted art form inside the biographical sentence only.
    if (not bio or _article_or_unavailable(url, snippet)
            or re.search(r"작품|대표작|동명이인|같은 이름|[<>]", snippet)
            or _WORK_MARK.search(_ART_TERM.sub("", bio[0], 1) + snippet[bio.end():])):
        return False
    values = [value for _, value in parse_qsl(url.query) if re.search("[가-힣]", value)]
    return values == [artist]


class GuideQuestion(NamedTuple):
    institution: str
    topic: str
    activity: str | None


def parse_guide_question(raw_query, covered):
    """Identify a single document request or a named venue's programme."""
    raw = " ".join(unicodedata.normalize("NFC", raw_query).split())
    first, _, question = _KOREAN_REQUEST.sub("", raw).rstrip("?？.").partition(" ")
    source = _SOURCE.fullmatch(first)
    if not source or _CAUTION.search(raw) or _WORK_CAUTION.search(raw):
        return None
    card = re.fullmatch(
        r"(?:자료 )?([가-힣]{2,16}(?:증|카드|증서|증명서))[을를] (?:만드는|발급받는|신청하는) "
        r"(?:방법|절차)[은는을를]?(?: (?:어떻게 )?(?:안내|소개)(?:하나요|합니까|해요))?", question,
    )
    venue = re.fullmatch(
        r"([가-힣]{2,16}(?:관|실|장|홀|센터))의 (상영|공연|교육|체험|전시) 프로그램[은는을를]? "
        r"어디(?:에서|서) (?:(?:안내|소개)(?:하나요|합니까|해요)|(?:볼|확인할) 수 있(?:나요|습니까))", question,
    )
    if not (match := card or venue) or _SOURCE.match(match[1]):
        return None
    # Defer only a lead with no distinct topic beyond the name and object.
    subjects = {literal_variants(term)[-1] for term in covered} - _GENERIC - {"절차"}
    if subjects != {source[1], match[1]}:
        return None
    return GuideQuestion(source[1], match[1], venue[2] if venue else None)


def guide_source_title(row, request):
    """Require a guide heading and independent support in the description."""
    url = urlsplit(row["url"])
    host = (url.hostname or "").rstrip(".")
    if not host.endswith((".go.kr", ".ac.kr", ".re.kr")):
        return False
    name, topic, activity = request
    title = unicodedata.normalize("NFC", row["title"])
    snippet = unicodedata.normalize("NFC", row.get("snippet") or "")
    text = title + "\n" + snippet
    if (_CAUTION.search(text) or conflicting_publisher(text, name) or _article_or_unavailable(url, text)
            or not _mentions(snippet, name)):
        return False
    labels = [part.strip() for part in _SEPARATOR.split(title)]
    if not activity:
        action = rf"(?<![\w.-]){topic}[은는을를의]? (?:대리 |직접 )?(?:발급|수령|신청|교부)"
        return (3 <= len(labels) <= 5 and labels[0] == name and labels[-1] == topic + " 발급"
                and all(re.fullmatch(r"(?:[가-힣]+관 )?(?:자료 |시설 )?(?:이용|관람|방문)(?: ?안내| ?정보)?", label)
                        for label in labels[1:-1])
                and bool(re.search(action, snippet)))
    if (len(labels) != 2 or labels[-1] != topic
            or not re.fullmatch(r"(?:전시|시설|관람|이용|공연|교육|체험) ?안내", labels[0])):
        return False
    # Only the venue's own introductory sentence can support the activity.
    lead = re.match(
        rf"{name}의? (?:{topic} )?{topic}(?:[은는이가]|에서는?) ([^.!?。]{{1,180}}[다요])[.!?。]", snippet,
    )
    return bool(lead and (_mentions(lead[1], activity) or activity == "상영"
                          and re.search(r"(?<!\w)(?:영화|영상)[도을를]? (?:관람|상영|감상)", lead[1])))


def named_source_index(
    raw_query: str, query: str, candidates: list[dict], *, repeated_titles=()
) -> int | None:
    """Find a named publication even when discovery has already moved it forward."""
    if query not in (raw_query, _KOREAN_REQUEST.sub("", raw_query)):
        return None
    raw = unicodedata.normalize("NFC", raw_query).strip()
    work = parse_work_question(raw) if repeated_titles else None
    plain = re.fullmatch(r"[가-힣 ]+[?？.]?", raw)
    if (
        not plain and not (work and re.fullmatch(r"[가-힣 ]+[?？.]?", _WORK_MARK.sub("", raw)))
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
        if len(labels) != 2 or not plain:
            if _artist_record(labels, work, snippet, url, repeated_titles):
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
