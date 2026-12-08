"""Deterministic lexical intent alignment, never semantic truth verification.

No network, model, topic blacklist or preferred-site list is used. Contrastive
mentions are local lexical heuristics, not a linguistic safety guarantee.
"""

from dataclasses import dataclass, field
import copy
from itertools import islice
import math
import re
import unicodedata
from urllib.parse import unquote, urlsplit

from .korean_match import auxiliary_terms, _source_ranges

ENTITY_TYPES = frozenset(("any", "film_tv", "game", "book_comics", "music", "art_heritage",
                          "place", "person_org", "concept_event"))
_GRAMMAR = frozenset(("에", "의", "에서", "관련", "대한", "무엇", "알려줘", "설명", "뜻", "정의", "이란", "란",
    "어떻게", "어떤", "있는", "하는", "해주세요", "대해", "및", "그리고", "the", "a", "an", "and", "or", "of",
    "to", "for", "in", "on", "what", "how", "is", "are", "please", "about", "explain")) | frozenset(
    "from with by at as was were be been being do does did which who when where can could would should "
    "i we you your my our me it its this that these those have has had will may into through than then "
    "there specific particular use choose".split())
_TOKEN = re.compile(r"--[\w-]+|[A-Za-z_][\w]*(?:[.:-][\w-]+)*|\d[\d,]*(?:\.\d+)?(?:[MmKk])?|[^\W_]+")
_CONTRAST = re.compile(r"아닌|아니라|뜻하지|의미하지|않습니다|않는다|달리|구별|비해|반면|말고|"
                       r"다른|구분|\b(?:not|unlike|versus|vs|distinguished|rather|instead)\b|rather than|distinct from", re.I)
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
_PARTICLES = ("으로부터", "에게서", "에서는", "으로는", "에서", "에게", "으로", "부터", "까지", "처럼", "보다",
              "은", "는", "이", "가", "을", "를", "의", "에", "와", "과", "도", "만", "로", "란")
_NONREGULAR = frozenset(("series", "species", "news", "means", "corps"))


def _normalized(value):
    return unicodedata.normalize("NFC", value).casefold()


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
    value = re.sub(r"\b1\s+million\b", "1000000", _normalized(value))
    return [match.group() for match in _TOKEN.finditer(value)]


def _core(tokens, maximum, *, preserve=()):
    result, seen = [], set()
    for value in tokens:
        if not isinstance(value, str):
            raise ValueError("tokens must contain strings.")
        value = _normalized(value).strip()
        if not value or value in _GRAMMAR and value not in preserve or len(value) > 80:
            continue
        key = "1000000" if value in {"1m", "1,000,000", "1000000"} else value
        if key not in seen:
            result.append(value)
            seen.add(key)
        if len(result) >= maximum:
            break
    return tuple(result)


def _alias_forms(raw, *, short=False):
    term = _normalized(raw)
    forms = [term]
    if re.fullmatch(r"[가-힣]{3,80}", term) or short and re.fullmatch(r"[가-힣]{2}", term):
        for suffix in _PARTICLES:
            stem = term[:-len(suffix)] if term.endswith(suffix) else ""
            if len(stem) >= 2 or short and len(stem) == 1 and suffix in {"의", "은", "는"}:
                forms.append(stem)
                break
    # Case, digits and identifier punctuation protect proper names and codes.
    if re.fullmatch(r"[a-z]{4,40}", raw) and term not in _NONREGULAR:
        if term.endswith("ies") and len(term) >= 6:
            forms.append(term[:-3] + "y")
        elif term.endswith(("sses", "shes", "ches", "xes", "zes")):
            forms.append(term[:-2])
        elif term.endswith("s") and not term.endswith(("ss", "us", "is", "ics", "ous")):
            forms.append(term[:-1])
        elif not term.endswith(("s", "is", "us", "ics")):
            forms.append(term[:-1] + "ies" if term.endswith("y") and term[-2] not in "aeiou" else (
                term + "es" if term.endswith(("ch", "sh", "x", "z")) else term + "s"))
    return tuple(dict.fromkeys(forms))


def _alias_table(sources):
    rows, protected = {}, set()
    for source in sources:
        source = unicodedata.normalize("NFC", source)
        words = list(islice(_TOKEN.finditer(source), 128))
        quoted = [(match.start(), match.end()) for match in re.finditer(r'''(["'`])(.{1,80}?)\1''', source)]
        for index, match in enumerate(words):
            raw, term = match.group(), _normalized(match.group())
            short = index > 0 and bool(re.fullmatch(r"[가-힣]{2,80}", words[index - 1].group()))
            if re.search(r"[A-Z]", raw) or any(left <= match.start() and match.end() <= right for left, right in quoted):
                protected.add(term)
            rows.setdefault(term, _alias_forms(raw, short=short))
    return tuple((term, (term,) if term in protected else forms)
                 for term, forms in rows.items())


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

    def as_dict(self):
        return {"raw_query": self.raw_query, "core_terms": list(self.core_terms),
            "core_phrases": list(self.core_phrases), "context_terms": list(self.context_terms),
            "must_include": list(self.must_include), "exclude_terms": list(self.exclude_terms),
            "entity_type": self.entity_type, "clarity": self.clarity, "provider_query": self.provider_query,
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
    quoted = [match.group(2) for match in re.finditer(r'''(["'`])(.{1,80}?)\1''', query)]
    explicit_tokens = {term for phrase in quoted for term in _tokens(phrase)}
    core = _core(base, 32, preserve=explicit_tokens)
    if not core and base:
        # Standalone grammar words can also be exact programming identifiers.
        core = tuple(dict.fromkeys(_normalized(term).strip() for term in base
                                   if isinstance(term, str) and 0 < len(term.strip()) <= 80))[:32]
    context_core = _core(_tokens(context or ""), 8)
    must, exclude = _hints(must_include, "must_include", 6), _hints(exclude_terms, "exclude_terms", 8)
    raw_core = [token for token in _tokens(query) if token in core]
    phrases = tuple(dict.fromkeys([*quoted, *(" ".join(pair) for pair in zip(raw_core, raw_core[1:]))]))[:8]
    explicit = bool(context or must or exclude or entity_type != "any" or scoped or quoted)
    clarity = "explicit" if explicit else "multi_term" if len(core) >= 2 else "ambiguous_bare"
    provider = query
    if len(core) == 1 and (context_core or must):
        additions = [term for term in (*context_core, *_core(_tokens(" ".join(must)), 8)) if not _contains(provider, term)]
        for term in dict.fromkeys(additions):
            if len(provider) + len(term) + 1 <= 500:
                provider += " " + term
            if len(provider.split()) - len(query.split()) >= 2:
                break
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
    return QueryPlan(query, core, phrases, context_core, must, exclude, entity_type, clarity, provider,
                     tuple(term_aliases.items()), tuple(profile))


def _pattern(term):
    term = _normalized(term)
    if term in {"1m", "1000000", "1,000,000", "1 million"}:
        return r"(?<!\w)(?:1m|1000000|1,000,000|1\s+million)(?!\w)"
    pattern = r"[ \t]{0,4}".join(re.escape(part) for part in term.split())
    if re.search(r"[a-z0-9]", term) and not re.search(r"[가-힣]", term):
        pattern = r"(?<![a-z0-9_])" + pattern + r"(?![a-z0-9_])"
    return pattern


def _forms(term, plan):
    return dict(plan._term_aliases).get(_normalized(term), (_normalized(term),)) if plan else (_normalized(term),)


def _match_spans(text, term, plan=None, *, limit=32):
    """Shared bounded positions in NFC/casefold text; never source offsets."""
    normalized, found = _normalized(text), set()
    parts = term.split()
    if len(parts) > 1:
        options = ["(?:" + "|".join(re.escape(form) for form in _forms(part, plan)) + ")" for part in parts]
        pattern = r"[ \t]{0,4}".join(options)
        if not re.search(r"[가-힣]", term):
            pattern = r"(?<![a-z0-9_])" + pattern + r"(?![a-z0-9_])"
        found.update((match.start(), match.end()) for match in islice(re.finditer(pattern, normalized), limit))
    for form in _forms(term, plan):
        found.update((match.start(), match.end()) for match in islice(re.finditer(_pattern(form), normalized), limit))
        for auxiliary in auxiliary_terms(form):
            if "".join(auxiliary.literal.split()) != "".join(form.split()):
                continue
            found.update((match.start(), match.end()) for match in islice(re.finditer(auxiliary.pattern, normalized), limit))
    return sorted(found)[:limit]


def _contains(text, term, plan=None):
    return bool(_match_spans(text, term, plan, limit=1))


def _matched(text, terms, plan=None):
    return [term for term in terms if _contains(text, term, plan)]


def matched_query_terms(text, plan, terms=None):
    """Return original concept labels, counting an alias as the same concept."""
    return _matched(text, plan.core_terms if terms is None else terms, plan)


def first_query_match_position(text, plan, terms=None):
    """Return an original character offset, including NFC/NFD source mapping."""
    spans = [span for term in (plan.core_terms if terms is None else terms)
             for span in _match_spans(text, term, plan, limit=1)]
    if not spans:
        return None
    span = min(spans)
    return _source_ranges(text, [span])[0][0]


def _quorum(size):
    return size if size <= 3 else min(6, max(3, math.ceil(size * .6)))


def _enough(matched, plan):
    if len(matched) < _quorum(len(plan.core_terms)):
        return False
    anchor = next((term for term in plan.core_terms if re.search(r"[가-힣a-z]", term)
                   and not re.fullmatch(r"20\d{2}(?:학년도|년도|년)", term)), None)
    return len(plan.core_terms) <= 3 or anchor is None or anchor in matched


def _phrase(text, plan):
    return any(_contains(text, phrase, plan) for phrase in plan.core_phrases)


def _near(text, terms, plan=None):
    normalized = _normalized(text)
    positions = sorted((start, index) for index, term in enumerate(terms)
                       for start, _ in _match_spans(normalized, term, plan))
    required, counts, left = max(2, _quorum(len(terms))), {}, 0
    for position, index in positions:
        counts[index] = counts.get(index, 0) + 1
        while positions[left][0] < position - 80:
            previous = positions[left][1]
            counts[previous] -= 1
            if not counts[previous]:
                del counts[previous]
            left += 1
        if len(counts) >= required:
            return True
    return False


def _exclusions(text, plan):
    normalized, protected, conflicts = _normalized(text), 0, 0
    for term in plan.exclude_terms:
        for start, end in _match_spans(normalized, term, plan):
            local = normalized[max(0, start - 120):end + 120]
            if _CONTRAST.search(local) and (_phrase(local, plan) or _enough(_matched(local, plan.core_terms, plan), plan)):
                protected += 1
            else:
                conflicts += 1
    return conflicts, protected > 0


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


def rank_web_candidates(entries, plan):
    assessed = []
    for index, original in enumerate(entries):
        row = copy.deepcopy(original)
        title = str(row.get("title", ""))[:1000]
        snippet = str(row.get("snippet") or row.get("description") or "")[:2000]
        try:
            path = unquote(urlsplit(str(row.get("url", ""))).path)[:1000]
        except ValueError:
            path = ""
        text = title + "\n" + snippet + "\n" + path
        matched = _matched(text, plan.core_terms, plan)
        missing = [term for term in plan.core_terms if term not in matched]
        missing_must = [term for term in plan.must_include if not _contains(text, term, plan)]
        conflict, contrast = _exclusions(text, plan)
        coverage = len(matched) / max(1, len(plan.core_terms))
        score = 3 * _phrase(text, plan) + 2.5 * coverage + 1.2 * len(_matched(title, plan.core_terms, plan)) / max(1, len(plan.core_terms))
        score += .8 * len(_matched(text, plan.context_terms, plan)) / max(1, len(plan.context_terms))
        score -= 2.5 * bool(conflict)
        generated = row.get("title_generated") is True
        enough = _enough(matched, plan) if plan.core_terms else True
        title_conflict, _ = _exclusions(title, plan)
        hard_conflict = bool(conflict and (not enough or title_conflict or conflict >= 3))
        assessed.append((index, row, {"score": round(score, 4), "eligible": not hard_conflict and enough and not missing_must,
            "reason": "metadata_alignment", "matched_terms": matched, "missing_terms": missing,
            "missing_must_include": missing_must, "contrastive_mention": contrast},
            generated, len(snippet.strip()) < 60 and len(title.strip()) < 120, hard_conflict))
    full = any(alignment["eligible"] for _, _, alignment, _, _, _ in assessed)
    probes, deferred = 0, 0
    for _, row, alignment, generated, sparse, conflict in sorted(assessed, key=lambda item: (-item[2]["score"], item[0])):
        if generated:
            alignment.update(eligible=True, reason="generated_metadata_probe")
        elif conflict:
            alignment.update(eligible=False, reason="excluded_by_intent")
        elif not alignment["eligible"]:
            partial = len(plan.core_terms) in {2, 3} and len(alignment["matched_terms"]) < len(plan.core_terms)
            if sparse and deferred < 5:
                deferred += 1
                alignment.update(probe_eligible=True, probe_rank=deferred,
                    probe_block_reason="missing_must_include" if alignment["missing_must_include"] else "partial_term_only_in_metadata")
            if sparse and probes == 0 and not (partial and full):
                alignment.update(eligible=True, reason="sparse_metadata_probe")
                probes += 1
            elif alignment.get("probe_eligible"):
                alignment.update(eligible=False, reason="sparse_metadata_deferred")
            else:
                alignment.update(eligible=False, reason="missing_must_include" if alignment["missing_must_include"] else "partial_term_only_in_metadata")
        row["intent_alignment"] = alignment
    ordered = sorted(assessed, key=lambda item: (not item[2]["eligible"], item[2]["reason"] == "sparse_metadata_probe", -item[2]["score"], item[0]))
    summary = {"total": len(assessed), "eligible": sum(item[2]["eligible"] for item in assessed), "probes": probes,
        "deferred_probes": sum(item[2]["reason"] == "sparse_metadata_deferred" for item in assessed),
        "skipped_partial_term": sum(item[2]["reason"] == "partial_term_only_in_metadata" for item in assessed),
        "skipped_missing_must": sum(item[2]["reason"] == "missing_must_include" for item in assessed),
        "skipped_excluded_intent": sum(item[2]["reason"] == "excluded_by_intent" for item in assessed)}
    return [item[1] for item in ordered], summary


def evaluate_document_alignment(page, plan):
    title, body = str(page.get("title") or ""), str(page.get("markdown") or "")
    observed = title + "\n" + body
    matched, title_matches, body_matches = (_matched(value, plan.core_terms, plan) for value in (observed, title, body))
    missing = [term for term in plan.core_terms if term not in matched]
    must_missing = [term for term in plan.must_include if not _contains(observed, term, plan)]
    conflict, contrast = _exclusions(observed, plan)
    signal = _entity_signal(page, plan.entity_type)
    phrase, title_phrase = _phrase(body, plan), _phrase(title, plan)
    near = _near(body, plan.core_terms, plan)
    coverage = len(matched) / max(1, len(plan.core_terms))
    context = len(_matched(observed, plan.context_terms, plan)) / max(1, len(plan.context_terms))
    discriminating = tuple(term for term in plan.context_terms if re.search(r"[가-힣a-z]", term))
    context_matches = _matched(observed, discriminating, plan)
    title_excluded, _ = _exclusions(title, plan)
    strong_core = _enough(matched, plan) and (phrase or len(title_matches) >= _quorum(len(plan.core_terms)) and body_matches)
    phrase_count = sum(len(_match_spans(body, value, plan)) for value in plan.core_phrases)
    dominant_exclusion = conflict >= 3 and conflict > max(2, phrase_count * 2)
    hard_exclusion = bool(conflict and (not strong_core or title_excluded and not title_phrase
                                      or dominant_exclusion))
    score = 2.5 * coverage + 3 * phrase + .8 * title_phrase + 1.4 * context
    score += .8 if signal["match"] in {"match", "mixed"} else -.5 if signal["match"] == "conflict" else 0
    eligible, level, reason = True, "medium", "lexical_alignment"
    if must_missing:
        eligible, level, reason = False, "mismatch", "missing_must_include"
    elif hard_exclusion:
        eligible, level, reason = False, "mismatch", "excluded_by_intent"
    elif (len(plan.core_terms) == 1 and discriminating and signal["match"] == "conflict"
          and not context_matches):
        eligible, level, reason = False, "mismatch", "missing_context_alignment"
    elif plan.core_terms and not _enough(matched, plan):
        eligible, level, reason = False, "mismatch", "partial_term_only"
    elif len(plan.core_terms) >= 2 and not body_matches:
        eligible, level, reason = False, "mismatch", "metadata_only_match"
    elif not plan.core_terms:
        level, reason = "weak", "no_core_terms"
    elif phrase:
        level, reason = "strong", "phrase_match"
    elif len(title_matches) >= _quorum(len(plan.core_terms)) and body_matches:
        level, reason = "strong", "title_context"
    elif len(plan.core_terms) == 1:
        level, reason = ("strong", "context_supported") if context else ("medium", "single_term_match")
    elif not near:
        level, reason, score = "weak", "weak_nonadjacent_context", score * .45
    if eligible and len(plan.core_terms) == 1 and discriminating and signal["match"] == "conflict":
        level, reason, score = "medium", "context_type_conflict", score * .7
    if eligible and conflict:
        score *= .8
    return {"eligible": eligible, "level": level, "score": round(max(0, score), 4), "matched_terms": matched,
        "missing_terms": missing, "missing_must_include": must_missing, "reason": reason,
        "contrastive_mention": contrast, "entity_signal": signal,
        "incidental_exclusion_mentions": conflict if eligible else 0}


def section_alignment(text, heading_path, plan, document_alignment, *, token_count=0, protected=False):
    combined = " ".join(heading_path) + "\n" + text
    matched = _matched(combined, plan.core_terms, plan)
    size = len(plan.core_terms)
    phrase, near = _phrase(combined, plan), _near(combined, plan.core_terms, plan)
    exclusion, _ = _exclusions(combined, plan)
    strong = document_alignment.get("eligible") and document_alignment.get("level") == "strong"
    eligible = bool(matched) or not size
    multiplier, bonus, level = 1.0, 0.0, "medium"
    if not document_alignment.get("eligible", True):
        eligible, level = False, "mismatch"
    elif exclusion and not phrase:
        eligible, level = False, "mismatch"
    elif not size:
        multiplier, level = .5, "weak"
    elif not matched:
        multiplier, level = .2, "weak"
    elif phrase or len(matched) >= _quorum(size):
        multiplier, bonus, level = 1.0, 1.2 if phrase else .4 if near else 0, "strong" if phrase else "medium"
    elif strong:
        multiplier, level = .7, "medium"
    else:
        eligible, multiplier, level = False, .25, "weak"
    count = token_count or len(_tokens(text))
    if not protected and count < 20 and len(text.strip()) < 120:
        multiplier *= .55
    if eligible:
        bonus += 1.4 * len(_matched(combined, plan.context_terms, plan)) / max(1, len(plan.context_terms))
        signal = document_alignment.get("entity_signal", {}).get("match")
        bonus += .6 if signal in {"match", "mixed"} else -.2 if signal == "conflict" else 0
    return {"eligible": eligible, "score_multiplier": round(multiplier, 4), "score_bonus": bonus,
        "matched_terms": matched, "level": level}


def intent_diagnostics(plan, candidates, alignments):
    rows = list(candidates)
    alignment_rows = list(alignments.values()) if isinstance(alignments, dict) else list(alignments)
    senses = []
    for alignment in alignment_rows:
        signal = alignment.get("entity_signal", {})
        for kind in signal.get("observed_entity_types", []):
            if kind not in senses:
                senses.append(kind)
    titles = [set(_core(_tokens(str(row.get("title") or "")[:300]), 16)) - set(plan.core_terms) for row in rows[:15]]
    pairs = [len(a & b) / max(1, len(a | b)) for index, a in enumerate(titles) for b in titles[index + 1:] if a or b]
    dispersion = len(senses) >= 2 or (len(titles) >= 4 and pairs and sum(pairs) / len(pairs) < .15)
    bare = plan.clarity == "ambiguous_bare"
    eligible = sum(bool(row.get("intent_alignment", {}).get("eligible", True)) for row in rows)
    confidence = "low" if bare or not alignment_rows else (
        "high" if any(row.get("level") == "strong" and row.get("eligible") for row in alignment_rows) else "medium"
        if any(row.get("eligible") for row in alignment_rows) else "low")
    observations = [{"entity_type": value[:40]} for value in senses[:4]]
    if not observations and dispersion:
        observations = [{"title": str(row.get("title") or "")[:100]} for row in rows[:4]]
    reasons = [row.get("intent_alignment", {}).get("reason") for row in rows
               if row.get("intent_alignment", {}).get("eligible") is False]
    return {"clarity": plan.clarity, "clarification_needed": bool(bare and dispersion), "context_needed": bare,
        "alignment_confidence": confidence, "query_plan": plan.as_dict(),
        "candidate_filter": {"total": len(rows), "eligible": eligible, "skipped": len(rows) - eligible,
            "skipped_partial_term": reasons.count("partial_term_only_in_metadata"),
            "skipped_missing_must": reasons.count("missing_must_include"),
            "skipped_excluded_intent": reasons.count("excluded_by_intent")},
        "observed_senses": observations,
        "note": "Deterministic lexical/structural alignment only, not semantic truth verification. "
                "Bare input leaves context unspecified; observed diversity does not establish intended meaning. "
                "Contrastive exclusions use a bounded local lexical heuristic. "
                "Particle and regular-plural variants are limited index matches, not full morphology."}
