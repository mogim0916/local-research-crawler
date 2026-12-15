"""Bounded, literal JSON-LD/Open Graph observations, never body evidence.

No context expansion, reference resolution, date repair or role inference occurs.
The caller supplies an lxml HTML root; it is neither changed nor persisted.
"""

from __future__ import annotations

import json
import math

MAX_SCRIPTS = 20
MAX_SCRIPT_BYTES = 256 * 1024
MAX_SCAN_BYTES = 1024 * 1024
MAX_DEPTH = 6
MAX_NODES = 200
MAX_OUTPUT_BYTES = 4096
MAX_META_TAGS = 200

_TYPES = frozenset("""
VideoGame Game Movie MovieSeries TVSeries TVSeason TVEpisode TVClip
MusicRecording MusicAlbum MusicGroup MusicComposition MusicPlaylist MusicRelease
Book BookSeries ComicIssue ComicSeries ComicStory VisualArtwork Painting Sculpture
Photograph ExhibitionEvent Event EducationEvent MusicEvent TheaterEvent ScreeningEvent
Museum ArtGallery Person Organization PerformingGroup CreativeWork CreativeWorkSeries
Article NewsArticle ScholarlyArticle BlogPosting WebPage CollectionPage AboutPage
ImageObject VideoObject AudioObject Place Exhibition
""".split())
_PROPERTIES = frozenset("""
@id @type @value @language name alternateName headline datePublished dateModified
dateCreated startDate endDate creator author director developer actor publisher producer
composer illustrator artist editor contributor translator performer organizer sponsor
genre gamePlatform artMedium artform artworkSurface artEdition material location
contentLocation inLanguage sameAs url identifier isbn isrcCode duration numberOfPages
numberOfEpisodes numberOfSeasons episodeNumber seasonNumber trackNumber position
albumProductionType albumReleaseType byArtist birthDate deathDate foundingDate
address addressLocality addressRegion addressCountry postalCode streetAddress
isPartOf hasPart containedInPlace holdingArchive creditText copyrightHolder copyrightYear
""".split())
_OG_KEYS = frozenset("""
og:title og:type og:url og:description og:site_name og:locale og:locale:alternate
og:image og:image:url og:image:secure_url og:image:type og:image:width og:image:height
og:image:alt og:video og:video:url og:video:secure_url og:video:type
og:audio og:audio:url og:audio:secure_url og:audio:type
article:published_time article:modified_time article:author article:section article:tag
book:author book:isbn book:release_date book:tag
music:duration music:album music:album:disc music:album:track music:musician
music:song music:song:disc music:song:track music:release_date music:creator
video:actor video:actor:role video:director video:writer video:duration
video:release_date video:tag video:series profile:first_name profile:last_name
profile:username profile:gender
""".split())
_OMIT = object()


def _size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False,
                          separators=(",", ":")).encode("utf-8"))


class _Budget:
    def __init__(self, result):
        self.result = result
        self.nodes = 0

    def warn(self, reason, *, truncated=False):
        if reason not in self.result["warnings"]:
            self.result["warnings"].append(reason)
        if truncated:
            self.result["truncated"] = True

    def visit(self, depth):
        if depth > MAX_DEPTH:
            self.warn("json_ld_depth_limit", truncated=True)
            return False
        if self.nodes >= MAX_NODES:
            self.warn("json_ld_node_limit", truncated=True)
            return False
        self.nodes += 1
        return True

    def fits(self):
        # Reserve space for every bounded diagnostic, including later scripts.
        return _size(self.result) <= MAX_OUTPUT_BYTES - 512


def _valid_string(value):
    try:
        value.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def _literal(value, depth, budget):
    """Copy a whole property; limits never turn a list into a partial list."""
    if not budget.visit(depth):
        return _OMIT
    if isinstance(value, str):
        if not _valid_string(value):
            budget.warn("json_ld_invalid_unicode")
            return _OMIT
        return value
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        budget.warn("json_ld_nonfinite_number")
        return _OMIT
    if isinstance(value, list):
        copied = []
        for child in value:
            item = _literal(child, depth + 1, budget)
            if item is _OMIT:
                return _OMIT
            copied.append(item)
        return copied
    if isinstance(value, dict):
        copied = {}
        for key, child in value.items():
            if key not in _PROPERTIES:
                continue
            item = _literal(child, depth + 1, budget)
            if item is _OMIT:
                return _OMIT
            copied[key] = item
        return copied if copied else _OMIT
    return _OMIT


def _recognized_type(value):
    # Recognize schema.org spellings but keep the original literal in output.
    for prefix in ("https://schema.org/", "http://schema.org/", "schema:"):
        if value.startswith(prefix):
            value = value[len(prefix):]
            break
    return value in _TYPES


def _observe(node, pointer, script_index, depth, budget):
    raw_types = node.get("@type")
    types = [raw_types] if isinstance(raw_types, str) else raw_types
    if not isinstance(types, list) or not types:
        return
    if not all(isinstance(item, str) and _valid_string(item) for item in types):
        budget.warn("json_ld_invalid_type")
        return
    if not any(_recognized_type(item) for item in types):
        return
    observation = {"script_index": script_index, "json_pointer": pointer,
                   "types": list(types), "properties": {}}
    observations = budget.result["json_ld"]
    for key, value in node.items():
        if key not in _PROPERTIES or key == "@type":
            continue
        literal = _literal(value, depth + 1, budget)
        if literal is _OMIT:
            continue
        observation["properties"][key] = literal
        if observation not in observations:
            observations.append(observation)
        if not budget.fits():
            del observation["properties"][key]
            if not observation["properties"]:
                observations.remove(observation)
            budget.warn("output_byte_limit", truncated=True)


def _walk(value, pointer, script_index, depth, budget):
    if not budget.visit(depth):
        return
    if isinstance(value, dict):
        _observe(value, pointer, script_index, depth, budget)
        children = value.items()
    elif isinstance(value, list):
        children = enumerate(value)
    else:
        return
    for key, child in children:
        if budget.nodes >= MAX_NODES:
            budget.warn("json_ld_node_limit", truncated=True)
            break
        # RFC 6901 escapes, retaining the actual graph/property path.
        token = str(key).replace("~", "~0").replace("/", "~1")
        if not _valid_string(token):
            budget.warn("json_ld_invalid_unicode")
            continue
        _walk(child, pointer + "/" + token, script_index, depth + 1, budget)


def _reject_constant(value):
    raise ValueError("Non-JSON numeric constant")


def extract_structured_metadata(root, *, script_indices=None) -> dict | None:
    """Observe supported literals without asserting authorship or full text.

    ``script_index`` counts JSON-LD scripts, starting at zero; ``json_pointer``
    locates each object in that decoded script (the root pointer is ``""``).
    Open Graph keys map to ordered lists, preserving duplicate source values.
    Warnings are bounded reason codes. Invalid/oversized values are omitted,
    never repaired. A diagnostics-only result is possible for rejected markup.
    """
    if root is None:
        return None
    result = {"json_ld": [], "open_graph": {}, "warnings": [],
              "truncated": False, "body_evidence": False}
    budget = _Budget(result)
    scripts = scan_bytes = meta_tags = 0
    for element in root.iter("script", "meta"):
        if element.tag == "meta":
            meta_tags += 1
            if meta_tags > MAX_META_TAGS:
                budget.warn("meta_tag_limit", truncated=True)
                continue
            key = element.get("property") or element.get("name") or ""
            if key not in _OG_KEYS or element.get("content") is None:
                continue
            content = element.get("content")
            if not _valid_string(content):
                budget.warn("open_graph_invalid_unicode")
                continue
            if len(content) > MAX_OUTPUT_BYTES:
                budget.warn("output_byte_limit", truncated=True)
                continue
            values = result["open_graph"].setdefault(key, [])
            values.append(content)
            if not budget.fits():
                values.pop()
                if not values:
                    del result["open_graph"][key]
                budget.warn("output_byte_limit", truncated=True)
            continue
        media_type = (element.get("type") or "").split(";", 1)[0].strip().lower()
        if media_type != "application/ld+json":
            continue
        script_index = scripts if script_indices is None else script_indices[element]
        scripts += 1
        if script_index >= MAX_SCRIPTS:
            budget.warn("json_ld_script_limit", truncated=True)
            continue
        if scan_bytes >= MAX_SCAN_BYTES:
            budget.warn("json_ld_scan_byte_limit", truncated=True)
            continue
        raw = element.text or ""
        # A character count cheaply rejects huge strings before encoding them.
        if len(raw) > MAX_SCRIPT_BYTES:
            scan_bytes += min(len(raw), MAX_SCAN_BYTES)
            budget.warn("json_ld_script_byte_limit", truncated=True)
            continue
        try:
            raw_bytes = len(raw.encode("utf-8"))
        except UnicodeEncodeError:
            budget.warn("json_ld_invalid_unicode")
            continue
        scan_bytes += raw_bytes
        if scan_bytes > MAX_SCAN_BYTES:
            budget.warn("json_ld_scan_byte_limit", truncated=True)
            continue
        if raw_bytes > MAX_SCRIPT_BYTES:
            budget.warn("json_ld_script_byte_limit", truncated=True)
            continue
        try:
            value = json.loads(raw, parse_constant=_reject_constant)
        except (ValueError, RecursionError, UnicodeError, OverflowError):
            budget.warn("json_ld_invalid_json")
            continue
        _walk(value, "", script_index, 0, budget)
    return result if result["json_ld"] or result["open_graph"] or result["warnings"] else None
