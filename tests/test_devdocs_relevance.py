"""General metadata/section relevance; names and flags are synthetic."""

import json

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.doc_terms import rank_candidates
from local_crawler.network import CrawlerNetworkError, FetchResult

ROOT = "https://manual.example.test/guide/"


def entry(path, title, description):
    return {"url": ROOT + path, "title": title, "description": description, "source": "llms"}


class Fetcher:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    async def fetch(self, url, **kwargs):
        self.calls.append(url)
        value = self.rows.get(url)
        if value is None:
            raise CrawlerNetworkError("Missing synthetic endpoint", status_code=404)
        return value


def page(url, text, mime="text/markdown"):
    return FetchResult(url, text.encode("utf-8"), mime, 200)


def test_question_grammar_does_not_crowd_out_topic_metadata():
    target = entry("precision.md", "Precision configuration", "Choose floating point precision for the runtime.")
    noise = [entry(f"unrelated-{i}.md", "General workflow", "How do I choose a specific item with the application and use it?") for i in range(12)]
    ranked = rank_candidates(noise + [target], "How do I choose a specific precision with --precision?")
    assert ranked[0] == target


def test_compound_phrase_in_description_matches_separate_query_words():
    target = entry("memory.md", "Runtime settings", "Configure the memory-cache window and retention period.")
    noise = [entry(f"unrelated-{i}.md", "Configure a workflow", "Set the task to run with this mode or another one.") for i in range(12)]
    ranked = rank_candidates(noise + [target], "Set the memory cache window to 2M with --memory-cache")
    assert ranked[0] == target


def test_path_spellings_are_deferred_without_asserting_canonical_identity():
    markdown = entry("precision.md", "Precision", "Precision option")
    html = entry("precision", "Precision", "Precision option")
    other = entry("precision-examples.md", "Precision examples", "Precision example")
    ranked = rank_candidates([markdown, html, other], "precision")
    assert len(ranked) == 3 and ranked[1] == other
    assert {row["url"] for row in ranked} == {markdown["url"], html["url"], other["url"]}


async def test_discovery_finds_identifier_page_amid_conversational_descriptions():
    urls = [entry(f"unrelated-{i}.md", "General workflow", "How do I choose a specific item with the application and use it?") for i in range(12)]
    target = entry("precision.md", "Precision configuration", "Choose floating point precision for the runtime.")
    urls.append(target)
    llms = "# Index\n" + "\n".join(f'- [{r["title"]}]({r["url"]}): {r["description"]}' for r in urls)
    rows = {ROOT + "llms.txt": page(ROOT + "llms.txt", llms, "text/plain")}
    for row in urls:
        text = "# General workflow\nHow do I choose a specific item with the application and use it?\n"
        if row == target:
            text = "# Precision configuration\n\n## Select precision\nSet `--precision float64` to choose the runtime precision.\n"
        rows[row["url"]] = page(row["url"], text)
    fetcher = Fetcher(rows)
    docs = DevDocs(fetcher)
    result = await docs.query_docs("How do I choose a specific precision with --precision?", root_url=ROOT, max_pages=1)
    assert result["pages"][0]["url"] == target["url"]
    assert result["sections"] and "--precision float64" in result["sections"][0]["text"]
    assert result["limits"]["page_requests"] == 1


async def test_compound_section_matching_retains_original_source_and_flag_case():
    url = ROOT + "memory.md"
    text = "# Runtime\n\n## Memory-cache window\n\nSet `RUNTIME_MEMORY_CACHE=2000000` or `--memory-cache 2M`.\n"
    docs = DevDocs(Fetcher({url: page(url, text)}))
    result = await docs.query_docs("memory cache window", root_url=ROOT, urls=[url])
    assert result["sections"]
    section = result["sections"][0]
    assert text[slice(*section["char_range"])] == section["text"]
    assert "RUNTIME_MEMORY_CACHE" in section["text"]
    assert "memory" in result["query_normalization"]["tokens"]
    assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) <= 49152


async def test_section_ranking_keeps_exact_flag_ahead_of_question_grammar():
    url = ROOT + "options.md"
    noise = "".join(f"\n## Workflow {i}\nHow do I choose a specific item with a runtime?\n" for i in range(20))
    text = "# Runtime\n" + noise + "\n## Precision option\nSet --precision float64 for precision control.\n"
    docs = DevDocs(Fetcher({url: page(url, text)}))
    result = await docs.query_docs("How do I choose a specific precision with --precision?", root_url=ROOT, urls=[url], max_sections=1)
    assert "--precision float64" in result["sections"][0]["text"]


@pytest.mark.parametrize("keyword", ["is", "and", "or"])
async def test_standalone_language_keywords_are_not_discarded_as_grammar(keyword):
    url = ROOT + "operators.md"
    text = "# Language reference\n\n" + "".join(
        f"## `{word}`\nThe `{word}` operator has documented behavior.\n\n" for word in ["is", "and", "or"])
    docs = DevDocs(Fetcher({url: page(url, text)}))
    result = await docs.query_docs(keyword, root_url=ROOT, urls=[url], max_sections=1)
    assert keyword in result["query_normalization"]["tokens"]
    assert result["sections"] and f"`{keyword}`" in result["sections"][0]["heading_path"][-1]
    assert text[slice(*result["sections"][0]["char_range"])] == result["sections"][0]["text"]


async def test_backtick_operator_preserves_exact_keyword_amid_question_grammar():
    url = ROOT + "operators.md"
    text = ("# Language reference\n\n## Generic operator\nHow do I use an operator? Operator syntax and operator examples.\n\n"
            "## Identity\nThe `is` operator tests object identity.\n")
    docs = DevDocs(Fetcher({url: page(url, text)}))
    result = await docs.query_docs("How do I use the `is` operator?", root_url=ROOT, urls=[url], max_sections=1)
    assert "is" in result["query_normalization"]["tokens"]
    assert result["sections"][0]["heading_path"][-1] == "Identity"
    assert "`is`" in result["sections"][0]["text"]


def test_explicit_keyword_also_matches_unquoted_discovery_metadata():
    identity = entry("identity.md", "Identity operator", "The is operator tests object identity.")
    generic = entry("operators.md", "Generic operator", "How do I use an operator? Operator examples.")
    assert rank_candidates([generic, identity], "is")[0] == identity
    assert rank_candidates([generic, identity], "How do I use the `is` operator?")[0] == identity


async def test_quoted_query_identifier_matches_unquoted_source_without_rewriting():
    url = ROOT + "identity.md"
    text = "# Identity\n\nThe is operator tests object identity.\n"
    docs = DevDocs(Fetcher({url: page(url, text)}))
    result = await docs.query_docs('The "is" operator', root_url=ROOT, urls=[url])
    assert "is" in result["query_normalization"]["tokens"]
    assert result["sections"] and text[slice(*result["sections"][0]["char_range"])] == result["sections"][0]["text"]
