"""Bounded language indexing contracts, not morphology or semantic evaluation."""

import unicodedata

import pytest

from local_crawler.query_language import query_tokens, quoted_literals, is_request_word, literal_variants


@pytest.mark.parametrize("text,expected", [
    ("What's a social movement?", ["what", "a", "social", "movement"]),
    ("Mozart’s symphony", ["mozart", "symphony"]),
    ("we're they've I'll you'd I'm", ["we", "they", "i", "you", "i"]),
    ("don't won't can't", ["do", "not", "will", "not", "can", "not"]),
    ("Python's 'is' operator", ["python", "is", "operator"]),
    ("2027학년도 2026년 2027년도", ["2027학년도", "2026년", "2027년도"]),
    ("1M 1million 1 million 1000000 1,000,000", ["1000000"] * 5),
    ("OpenAI의 FF14의 Python의 MIT의", ["openai의", "ff14의", "python의", "mit의"]),
    ("--flags package.options v1.16 26.23 2.1", ["--flags", "package.options", "v1.16", "26.23", "2.1"]),
    ("FF14's v1.16’s", ["ff14", "v1.16"]),
    ("-10 -1M 1.0M", ["-10", "-1m", "1.0m"]),
])
def test_query_tokens_keep_independent_concepts_without_apostrophe_fragments(text, expected):
    assert query_tokens(text) == expected


def test_quotes_distinguish_word_apostrophes_from_actual_literals():
    text = 'How do I use Python\'s \'is\' operator and `--flags` or "package.options"?'
    assert quoted_literals(text) == ["is", "--flags", "package.options"]
    assert quoted_literals("Mozart's symphony and students' notes") == []
    assert quoted_literals("``a ` marker`` and ‘is’") == ["a ` marker", "is"]
    assert query_tokens("`it's`") == ["it's"]
    assert query_tokens("`it’s`") == ["it’s"]


@pytest.mark.parametrize("word", [
    "알려주세요", "설명해줘", "정리해줄래", "찾아주세요", "무엇인가", "무엇인지", "뭐야", "무엇인가요",
])
def test_request_forms_are_whole_words(word):
    assert is_request_word(word)


@pytest.mark.parametrize("word", ["정리정돈", "설명서", "알려주는사람들", "무엇인가의기록", "정의당", "찾아가는길"])
def test_domain_words_are_not_removed_as_request_substrings(word):
    assert not is_request_word(word)


@pytest.mark.parametrize("raw,stem", [
    ("OpenAI의", "openai"), ("FF14의", "ff14"), ("Python의", "python"), ("MIT의", "mit"),
    ("운동의", "운동"), ("운동이란", "운동"), ("운동이라는", "운동"), ("운동라는", "운동"),
    ("정의는", "정의"), ("설명은", "설명"), ("2027학년도", "2027"), ("2026년", "2026"),
])
def test_literal_variants_keep_the_original_and_one_bounded_stem(raw, stem):
    result = literal_variants(raw)
    assert result[0] == unicodedata.normalize("NFC", raw).casefold()
    assert stem in result and len(result) <= 4


@pytest.mark.parametrize(("raw", "stem"), [
    ("map과", "map"), ("vec2와", "vec2"), ("Python으로", "python"), ("JSON이", "json"),
    ("Java가", "java"), ("HTML로", "html"), ("XR-20과", "xr-20"), ("v1.16과", "v1.16"),
    ("공모전에는", "공모전"), ("공모전에도", "공모전"), ("공모전에만", "공모전"),
    ("자료실에선", "자료실"), ("고정하려면", "고정"), ("선발되려면", "선발"),
])
def test_mixed_identifiers_and_korean_questions_have_a_bounded_search_form(raw, stem):
    for word in (raw, unicodedata.normalize("NFD", raw)):
        assert literal_variants(word) == (raw.casefold(), stem)
        assert literal_variants(word, protected=True) == (raw.casefold(),)


@pytest.mark.parametrize("raw", ["가로", "국가", "작가", "사과", "대화", "통과", "진화", "학과",
                                  "하나로", "무지개", "디자이너", "NET", "v2.1", "길이"])
def test_particle_matching_does_not_split_ordinary_korean_names(raw):
    assert literal_variants(raw) == (raw.casefold(),)


@pytest.mark.parametrize("raw", ["임진왜란", "고양이", "카이로", "스파이", "Dark", "Souls", "FF14", "v1.16", "--flags", "package.options"])
def test_names_and_codes_do_not_gain_truncated_or_plural_aliases(raw):
    assert literal_variants(raw) == (raw.casefold(),)


def test_quoted_literals_and_capitalized_latin_particles_have_separate_protection():
    assert literal_variants("Python의", protected=True) == ("python의",)
    assert literal_variants("Python의") == ("python의", "python")
    assert literal_variants("classes", protected=True) == ("classes",)
    assert "class" in literal_variants("classes")
    assert literal_variants("Mozart’s", protected=True) == ("mozart’s",)
    assert literal_variants("Mozart’s") == ("mozart’s", "mozart")


def test_normalized_index_values_do_not_rewrite_raw_query_and_are_bounded():
    raw = unicodedata.normalize("NFD", "운동의 정의는?")
    before = raw
    assert query_tokens(raw) == ["운동의", "정의는"]
    assert raw == before
    assert len(query_tokens("word " * 1000)) == 128
    assert all(len(word) <= 80 for word in query_tokens("x" * 81 + " safe"))
