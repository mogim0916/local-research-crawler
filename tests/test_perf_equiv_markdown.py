"""Preserve Markdown source parsing across the fence matcher change."""

import pytest

from local_crawler.markdown_source import parse_markdown_source

URL = "https://docs.example.test/fences.md"
MIME = "text/markdown; charset=utf-8"
COMPONENT_WARNING = "MDX component tags retained literally; components were not executed."


@pytest.mark.parametrize(
    "text,title,warnings",
    [
        pytest.param(
            "먼저 나온 제목\r\n===\r\n   ~~~~lang\r\n# fenced\r"
            "````\n# wrong marker did not close\r\n~~~\n# short marker did not close\n"
            "    ~~~~~\n# excessive indentation did not close\n"
            "   ~~~~~closing suffix\r\n## 실제 제목 ###\n본문  \r\n<Component.Item />",
            "실제 제목",
            [COMPONENT_WARNING],
            id="atx-wins-and-fence-closes-only-with-compatible-marker",
        ),
        pytest.param(
            "   ```python\r\n# fenced\r\n<InsideFence />\r\n"
            "   ```\r\nSetext title\r\n   ---\r\n",
            "Setext title",
            [COMPONENT_WARNING],
            id="setext-and-warning-for-literal-content-in-fence",
        ),
        pytest.param(
            "    ```not a fence\n\t~~~not a fence\n~~not a fence\n# Visible",
            "Visible",
            [],
            id="non-fence-prefixes-do-not-hide-heading",
        ),
    ],
)
@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"], ids=["plain-utf8", "bom"])
def test_fence_scan_preserves_full_source_representation(text, title, warnings, bom):
    original = bom + text.encode("utf-8")
    assert parse_markdown_source(original, MIME, URL) == {
        "url": URL,
        "title": title,
        "markdown": text,
        "engine": "markdown-source",
        "authors": [],
        "published_at": None,
        "links": [],
        "warnings": warnings,
        "representation": "markdown-source",
    }


@pytest.mark.parametrize(
    "content,error",
    [
        pytest.param(b"   ~~~~\r\n~~~\r\n# Still fenced",
                     "markdown_heading_missing", id="unclosed-after-short-run"),
        pytest.param(b"\xef\xbb\xbf```md\r# Still fenced\r~~~",
                     "markdown_heading_missing", id="unclosed-after-other-marker"),
        pytest.param(b"\xef\xbb\xbf```md\n\xff\n```\n# Title",
                     "markdown_invalid_utf8", id="invalid-utf8-inside-fence"),
        pytest.param(b"\xef\xbb\xbf~~~\n\x00\n~~~\n# Title",
                     "markdown_empty_or_binary", id="nul-inside-fence"),
    ],
)
def test_malformed_markdown_preserves_exact_error(content, error):
    with pytest.raises(ValueError, match=f"^{error}$"):
        parse_markdown_source(content, MIME, URL)
