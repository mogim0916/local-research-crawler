"""Tools that clients already use must not disappear when new ones are added."""

from local_crawler import server

ESTABLISHED = {
    "scrape_url", "batch_scrape", "crawl_docs", "search_news", "search_papers", "search_literature",
    "resolve_paper", "read_paper", "search_web", "search_filings", "search_public_documents",
    "search_primary_sources", "parse_document", "search_archive", "read_archive", "read_pdf_page",
    "list_sources", "discover_resources", "monitor_news", "list_news_outlets", "map_docs", "query_docs",
    "export_citations", "explore_citations", "research_web", "read_source_image",
}


def test_established_tools_are_still_offered():
    assert len(ESTABLISHED) == 26
    assert ESTABLISHED <= set(server.TOOL_NAMES)
