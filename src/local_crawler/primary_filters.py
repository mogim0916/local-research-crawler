"""Shared, source-independent validation for primary-source metadata searches."""

from __future__ import annotations

import unicodedata

# Canonical language names also match LoC facets. Internet Archive uses these
# explicit metadata aliases in a bounded OR group, without translating queries.
PRIMARY_LANGUAGE_VALUES = {
    "arabic": ("ara", "ar", "arabic"), "chinese": ("chi", "zho", "zh", "chinese"),
    "english": ("eng", "en", "english"), "french": ("fre", "fra", "fr", "french"),
    "german": ("ger", "deu", "de", "german"), "italian": ("ita", "it", "italian"),
    "japanese": ("jpn", "ja", "japanese"), "korean": ("kor", "ko", "korean"),
    "portuguese": ("por", "pt", "portuguese"), "russian": ("rus", "ru", "russian"),
    "spanish": ("spa", "es", "spanish"), "dutch": ("dut", "nld", "nl", "dutch"),
    "latin": ("lat", "la", "latin"), "greek": ("gre", "ell", "el", "greek"),
    "hebrew": ("heb", "he", "hebrew"), "hindi": ("hin", "hi", "hindi"),
    "polish": ("pol", "pl", "polish"), "swedish": ("swe", "sv", "swedish"),
    "turkish": ("tur", "tr", "turkish"), "ukrainian": ("ukr", "uk", "ukrainian"),
    "vietnamese": ("vie", "vi", "vietnamese"), "persian": ("per", "fas", "fa", "persian"),
    "danish": ("dan", "da", "danish"), "finnish": ("fin", "fi", "finnish"),
    "hungarian": ("hun", "hu", "hungarian"), "norwegian": ("nor", "no", "norwegian"),
    "thai": ("tha", "th", "thai"),
}
_LANGUAGE_ALIASES = {alias: name for name, aliases in PRIMARY_LANGUAGE_VALUES.items() for alias in aliases}
_LANGUAGE_ALIASES.update({"한국어": "korean", "영어": "english", "일본어": "japanese", "중국어": "chinese"})
PRIMARY_MATERIALS = ("text", "book", "manuscript", "newspaper", "map", "photo", "audio")
_MATERIAL_ALIASES = {name: name for name in PRIMARY_MATERIALS}
_MATERIAL_ALIASES.update({
    "texts": "text", "mixed material": "manuscript", "manuscript/mixed material": "manuscript",
    "photograph": "photo", "photo/print/drawing": "photo", "photo, print, drawing": "photo",
    "sound recording": "audio", "audio recording": "audio",
})


def _space_separators(value):
    return "".join(" " if unicodedata.category(char) == "Zs" else char for char in value)


def _filter(value, aliases, name, supported):
    message = f"{name} must select a supported value: {', '.join(supported)} (or None)."
    if value is None:
        return None
    if not isinstance(value, str) or not 1 <= len(value) <= 80:
        raise ValueError(message)
    value = _space_separators(value)
    if not value.isprintable():
        raise ValueError(message)
    key = unicodedata.normalize("NFC", value).strip().casefold()
    if key not in aliases:
        raise ValueError(message)
    return aliases[key]


def validate_primary_search(query, limit=10, language=None, material_type=None,
                            year_from=None, year_to=None) -> dict:
    """Validate before selecting providers or launching any metadata requests."""
    if not isinstance(query, str):
        raise ValueError("query must contain 1 to 500 printable characters.")
    query = _space_separators(query)
    if not query.isprintable():
        raise ValueError("query must contain 1 to 500 printable characters.")
    query = unicodedata.normalize("NFC", query).strip()
    if not 1 <= len(query) <= 500:
        raise ValueError("query must contain 1 to 500 printable characters.")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("limit must be an integer from 1 to 20.")
    for year in (year_from, year_to):
        if year is not None and (type(year) is not int or not 1000 <= year <= 2100):
            raise ValueError("Year bounds must be integers from 1000 to 2100.")
    if year_from is not None and year_to is not None and year_from > year_to:
        raise ValueError("year_from must not exceed year_to.")
    return {"query": query, "limit": limit,
            "language": _filter(language, _LANGUAGE_ALIASES, "language", PRIMARY_LANGUAGE_VALUES),
            "material_type": _filter(material_type, _MATERIAL_ALIASES, "material_type", PRIMARY_MATERIALS),
            "year_from": year_from, "year_to": year_to}
