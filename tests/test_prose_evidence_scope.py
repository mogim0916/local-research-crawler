"""A heading may supply context, but not the answer behind a referral."""

from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler import _prose_evidence
from local_crawler.devdocs import DevDocs, index_sections
from local_crawler.query_intent import build_query_plan


def select(query, text, *, size=500, **hints):
    page = {
        "url": "https://guide.example.test/guide.md",
        "title": "Notes",
        "markdown": text,
        "engine": "markdown-source",
        "devdocs": {"content_sha256": sha256(text.encode()).hexdigest()},
    }
    rows = DevDocs(None, registry=[]).select_sections(
        [page], query, plan=build_query_plan(query, **hints), max_chars_per_section=size
    )["sections"]
    for row in rows:
        left, right = row["char_range"]
        assert 0 < right - left <= size
        assert row["text"] == text[left:right]
        assert row["content_sha256"] == sha256(text.encode()).hexdigest()
    return rows


TOPIC = "별빛 관람 요금"
PROMPTS = [
    (TOPIC, "별빛 관람 요금은 다음 공고문에서 확인해 주세요."),
    (TOPIC, "이 안내에는 별빛 관람 요금이 실려 있지 않습니다."),
    (TOPIC, "별빛 관람 요금과 관련 없는 기사입니다."),
    ("garden hours", "For garden hours, please see the official guide."),
    ("garden hours", "Read more about garden hours."),
    ("garden hours", "This isn’t about garden hours."),
    ("garden hours", "This post isn't about garden hours."),
    (TOPIC, "여기를 클릭하세요."),
    (TOPIC, "별빛 관람 요금에 대한 자세한 내용은 여기를 클릭하세요."),
    (TOPIC, "별빛 관람 요금 자세히 보기."),
    (TOPIC, "이 글은 별빛 관람 요금에 관한 문서가 아닙니다."),
    (TOPIC, "별빛 관람 요금에 관한 글이 아닙니다."),
    (TOPIC, "별빛 관람 요금은 [여기](/details)를 클릭하세요."),
    (TOPIC, "이 글은 별빛 관람 요금을 다루지 않는다."),
    ("garden hours", "Click here for garden hours."),
    ("garden hours", "Click here to read about garden hours."),
    ("garden hours", "This article does not cover garden hours."),
]


@pytest.mark.parametrize("query,prompt", PROMPTS)
@pytest.mark.parametrize("size", [500, 3500])
def test_only_topic_mentions_are_a_referral_or_a_denial(query, prompt, size):
    source = f"# {query}\n\n{prompt} The workshop made wooden spoons."
    assert not select(query, source, size=size)


@pytest.mark.parametrize("query,prompt", PROMPTS)
@pytest.mark.parametrize("size", [500, 3500])
def test_independent_answer_after_a_notice_keeps_the_original_coordinates(query, prompt, size):
    answer = "별빛 관람 요금은 3,200원이 아닙니다." if query == TOPIC else "Garden hours have not changed."
    source = f"# {query}\n\n{prompt} " + "The workshop made wooden spoons. " * 24 + answer
    (row,) = select(query, source, size=size)
    assert answer in row["text"] and prompt not in row["text"]
    assert row["section_char_range"] == [0, len(source)]
    assert row["heading_path"] == [query]


@pytest.mark.parametrize("size", [500, 3500])
def test_decomposed_korean_and_scoped_label_have_independent_source_spans(size):
    prefix = "## 2032학년도 수강료 안내\r\n\r\n수강료 안내는 여기를 클릭하세요.\r\n\r\n"
    fact = "수강료 안내에 따르면 1회당 7천 원입니다."
    source = normalize("NFD", prefix + fact)
    (row,) = select("수강료 안내", source, context="2032학년도", size=size)
    assert row["text"] == normalize("NFD", fact)
    (scope,) = row["scope_evidence"]
    assert source[slice(*scope["char_range"])] == "2032"


@pytest.mark.parametrize(
    "fact",
    [
        "별빛 관람 요금 인상안은 불승인되었습니다.",
        "별빛 관람 요금 인상은 취소되었습니다. 아래 링크에서 확인하세요.",
        "별빛 관람 요금은 무료가 아닙니다.",
        "이 페이지에는 별빛 관람 요금이 실려 있지 않다는 주장은 틀렸습니다.",
        "성인은 5천 원, 미취학 어린이는 무료입니다.",
        "별빛 관람 요금은 인상되지 않았습니다.",
        "별빛 관람 요금을 다룬 첫 기사가 아닙니다.",
        "이 글은 식재료를 다루지 않습니다. 성인은 3천 원입니다.",
        "이 글은 요금 인상을 다루지 않습니다. 성인은 3천 원입니다.",
        "기념품 정보는 여기를 클릭하세요. 성인은 3천 원입니다.",
        "별빛 관람 요금은 무료입니다. 여기를 클릭하세요.",
        "별빛 관람 요금은 5천 원입니다. 여기를 클릭하세요.",
        "별빛 관람 요금은 5천 원입니다. 이 글은 요금 인상의 이유는 다루지 않습니다.",
    ],
)
def test_a_heading_can_supply_subject_for_an_indirect_answer_or_negative_fact(fact):
    source = f"# {TOPIC}\n\n{fact}"
    (row,) = select(TOPIC, source)
    assert row["text"] == source


def test_repeated_notices_are_classified_once_without_reusing_coordinates(monkeypatch):
    plan = build_query_plan(TOPIC)
    pointer = "별빛 관람 요금은 여기를 클릭하세요. "
    answer = "별빛 관람 요금은 4천 원입니다."
    source = f"# {TOPIC}\n\n" + pointer * 2000 + answer
    inspect = _prose_evidence._notice
    calls = []

    def counted(sentence, plan):
        calls.append(sentence)
        return inspect(sentence, plan)

    monkeypatch.setattr(_prose_evidence, "_notice", counted)
    start = _prose_evidence.prose_start(source, 0, len(source), plan)
    assert source[start:] == answer
    assert calls == [pointer[:-2], answer[:-1]]


def test_navigation_request_still_finds_pointer():
    source = f"# {TOPIC}\n\n별빛 관람 요금 링크는 여기를 클릭하세요."
    assert select(TOPIC + " 링크", source)


@pytest.mark.parametrize("bad_first", [True, False])
def test_exclusion_in_the_local_heading_is_not_an_incidental_body_mention(bad_first):
    draft = f"## {TOPIC} 초안\n\n{TOPIC}은 2천 원입니다.\n\n"
    current = f"## 확정본\n\n{TOPIC}은 7천 원입니다.\n\n"
    source = "# 관측회\n\n" + (draft + current if bad_first else current + draft)
    (row,) = select(TOPIC, source, exclude_terms=["초안"])
    assert row["text"] == current


def test_mention_in_prose_or_a_negated_heading_is_not_a_draft():
    body = f"## 초안이 아닌 확정본\n\n{TOPIC}은 초안보다 2천 원 낮습니다."
    assert select(TOPIC, body, exclude_terms=["초안"])


@pytest.mark.parametrize("target,other", [("C++", "C#"), ("C#", "C++")])
@pytest.mark.parametrize("repeat", [True, False])
def test_shared_parent_may_name_both_symbols_without_polluting_the_child(target, other, repeat):
    prefix = other + " " if repeat else ""
    source = (
        f"# {target} and {other} memory\n\n"
        f"## {other}\n\n{prefix}Memory is 3 GiB.\n\n"
        f"## {target}\n\nMemory is 4 GiB."
    )
    (row,) = select(f"{target} memory", source, must_include=[target], exclude_terms=[other])
    assert row["heading_path"] == [f"{target} and {other} memory", target]
    assert "4 GiB" in row["text"]


def test_a_decorated_identifier_is_not_its_bare_sibling():
    source = "# Runtime\n\n## C\n\nMemory is 3 GiB.\n\n## C++\n\nMemory is 4 GiB."
    (row,) = select("C++ memory", source)
    assert "4 GiB" in row["text"]


def test_both_symbols_survive_a_comparison_and_a_body_only_exclusion_still_applies():
    source = "# Memory\n\n## C#\n\nMemory is 3 GiB.\n\n## C++\n\nMemory is 4 GiB."
    rows = select("Compare C++ and C# memory", source)
    assert {s["heading_path"][-1] for s in rows} == {"C++", "C#"}
    biased = source.replace("Memory is 4 GiB.", "C# memory is measured in C#.")
    assert not select("C++ memory", biased, must_include=["C++"], exclude_terms=["C#"])


def test_atx_closing_hashes_do_not_eat_identifier_suffix():
    rows, _ = index_sections("# C# ###\n\n## C#\n\nDetails.")
    assert rows[-1].heading_path == ("C#", "C#")


def test_intervening_subheadings_do_not_erase_an_excluded_parent():
    source = (
        f"# 초안\n\n## {TOPIC}\n\n{TOPIC}은 2천 원입니다.\n\n"
        f"# 확정본\n\n## {TOPIC}\n\n{TOPIC}은 7천 원입니다."
    )
    (row,) = select(TOPIC, source, exclude_terms=["초안"])
    assert "7천 원" in row["text"]


@pytest.mark.parametrize("extra", ["", " 안내"])
def test_parallel_year_headings_narrow_the_requested_year_without_using_posting_dates(extra):
    source = (
        f"# 2027년 및 2028년 {TOPIC}\n\n"
        f"## 2027년{extra}\n\n{TOPIC}은 8천 원입니다.\n\n"
        f"## 2028년{extra}\n\n{TOPIC}은 6천 원입니다. 2027년 12월에 게시했습니다."
    )
    (row,) = select("2028년 " + TOPIC, source)
    assert "6천 원" in row["text"]
    assert {s["heading_path"][-1] for s in select(TOPIC, source)} == {
        "2027년" + extra, "2028년" + extra
    }
