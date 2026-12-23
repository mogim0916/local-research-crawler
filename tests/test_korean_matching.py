"""Lexical spacing equivalences, exact source positions and weighted ranking."""

import hashlib
import unicodedata

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.doc_terms import rank_candidates
from local_crawler.korean_match import auxiliary_matches, auxiliary_terms, AUXILIARY_WEIGHT
from local_crawler.network import FetchResult

ROOT = "https://source.example.test/"
URL = ROOT + "article.md"


class Fetcher:
    def __init__(self, text):
        self.text = text

    async def fetch(self, url, **kwargs):
        return FetchResult(url, self.text.encode(), "text/markdown", 200, {})


@pytest.mark.parametrize("query,source,kind", [
    ("엘든링", "엘든 링", "korean_spacefold"),
    ("엘든 링", "엘든링", "korean_spacefold"),
    ("반 고흐", "반고흐", "korean_spacefold"),
    ("반고흐", "반 고흐", "korean_spacefold"),
    ("조선왕조실록", "조선 왕조 실록", "korean_spacefold"),
    ("조선 왕조 실록", "조선왕조실록", "korean_spacefold"),
    ("사이버펑크2077", "사이버펑크 2077", "letter_digit_boundary"),
    ("사이버펑크 2077", "사이버펑크2077", "letter_digit_boundary"),
    ("FF14", "FF 14", "letter_digit_boundary"),
    ("FF 14", "FF14", "letter_digit_boundary"),
    ("v1.16", "v 1.16", "letter_digit_boundary"),
])
def test_spacing_equivalences_are_bounded_source_observations(query, source, kind):
    matches = auxiliary_matches(source, auxiliary_terms(query))
    assert matches and kind in {match.term.kind for match in matches}
    assert all(source[match.start:match.end] for match in matches)
    assert AUXILIARY_WEIGHT == .65


@pytest.mark.parametrize("query,source", [
    ("엘든링", "엘든. 링"), ("엘든링", "엘든\n링"), ("엘든링", "엘든 다섯 링"),
    ("반고흐", "반     고흐"), ("조선왕조실록", "조선왕조 기록"),
    ("사이버펑크2077", "사이버펑크 20770"), ("사이버펑크2077", "사이버펑크 20 77"),
    ("사이버펑크2077", "사이버펑크 2077.1"), ("사이버펑크2077", "사이버펑크 2077,000"),
    ("FF14", "F F 14"), ("FF14", "FF-14"), ("FF14", "FF 140"),
    ("v1.16", "v 1.160"), ("v1.16", "v1 .16"), ("v1.16", "v 1.17"), ("FF14", "FF 14.1"),
    ("final fantasy", "finalfantasy"), ("--max-context", "--max context"),
    ("-10", "- 10"), ("1.16", "1 .16"),
])
def test_spacing_does_not_change_words_values_punctuation_or_identifiers(query, source):
    assert not auxiliary_matches(source, auxiliary_terms(query))


def test_term_count_length_limits_and_unchanged_exact_forms():
    terms = auxiliary_terms(" ".join(f"제목{number}" for number in range(100)))
    assert len(terms) <= 64
    assert all(2 <= len("".join(term.parts)) <= 32 for term in terms)
    assert not auxiliary_terms("가" * 33)
    assert not auxiliary_matches("엘든링 FF14 v1.16", auxiliary_terms("엘든링 FF14 v1.16"))


@pytest.mark.parametrize("form", ["NFC", "NFD"])
async def test_long_spacing_query_preserves_original_offsets_and_negative_values(form):
    text = unicodedata.normalize(form, "# 원문\n" + "가" * 5000 + " 엘든 링: 보정치 -10%, v1.16. " + "나" * 5000)
    result = await DevDocs(Fetcher(text)).query_docs("엘든링", root_url=ROOT, urls=[URL], max_chars_per_section=500)
    assert len(result["sections"]) == 1
    section = result["sections"][0]
    assert text[slice(*section["char_range"])] == section["text"]
    assert "엘든 링: 보정치 -10%, v1.16." in unicodedata.normalize("NFC", section["text"])
    assert section["content_sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert "korean_spacefold" in section["match_kinds"]


@pytest.mark.parametrize("query,exact,variant", [
    ("엘든링", "엘든링", "엘든 링"), ("반 고흐", "반 고흐", "반고흐"),
    ("사이버펑크2077", "사이버펑크2077", "사이버펑크 2077"),
    ("FF14", "FF14", "FF 14"), ("v1.16", "v1.16", "v 1.16"),
])
async def test_exact_metadata_and_source_rank_above_auxiliary_forms(query, exact, variant):
    rows = [{"url": ROOT + "aaa", "title": variant}, {"url": ROOT + "zzz", "title": exact}]
    assert rank_candidates(rows, query)[0]["title"] == exact
    text = f"# {variant}\n설명\n\n# {exact}\n설명\n"
    result = await DevDocs(Fetcher(text)).query_docs(query, root_url=ROOT, urls=[URL])
    assert result["sections"][0]["heading_path"] == [exact]
    assert "query_terms" in result["sections"][0]["match_kinds"]
    assert any(set(section["match_kinds"]) & {"korean_spacefold", "letter_digit_boundary"} for section in result["sections"])


def test_nfd_helper_positions_cover_complete_original_clusters():
    source = "prefix " + unicodedata.normalize("NFD", "조선 왕조 실록") + " suffix"
    matches = auxiliary_matches(source, auxiliary_terms("조선왕조실록"))
    assert len(matches) == 1
    assert source[matches[0].start:matches[0].end] == unicodedata.normalize("NFD", "조선 왕조 실록")
