"""Preserved document evidence survives later non-document refreshes."""
import pytest

from local_crawler.archive import Archive
from local_crawler.documents import parse_document_bytes
from test_documents import make_pdf
from test_r2_document_regressions import document_service as document_service


@pytest.mark.parametrize("keep", ["documents", "off"])
async def test_extensionless_document_then_repeated_html_keeps_evidence(document_service, keep):
    crawler, fetcher = document_service(keep=keep)
    url = "https://example.org/files/123"
    original = make_pdf("Original document 1.25 NOT 12.5")
    fetcher.add(url, original, "application/pdf")
    await crawler.scrape_url(url)
    first = crawler.archive.get(url, 10**12)
    for number in range(3):
        html = (f"<html><head><title>HTML replacement {number}</title></head><body><article>"
                f"<h1>HTML replacement {number}</h1><p>" + "Synthetic article keeps 1.25 NOT 12.5. " * 40
                + "</p></article></body></html>")
        fetcher.add(url, html.encode(), "text/html")
        await crawler.scrape_url(url, ttl_hours=0)
        current = crawler.archive.get(url, 10**12)
        assert "original" not in current
        assert current["previous_originals"] == [first["original"]]
        assert len(current["document_captures"]) == 1
        assert current["document_captures"][0]["capture"]["markdown"] == first["markdown"]
        assert not current.get("document_revisions")
    if keep == "documents":
        assert crawler.originals.read(current["previous_originals"][0]) == original


@pytest.mark.parametrize("reviewed", [False, True])
def test_same_bytes_blank_heading_transition_keeps_only_needed_review(tmp_path, reviewed):
    archive = Archive(tmp_path / "archive.db")
    raw = make_pdf("One", None, "Three")
    original = {"sha256": "a" * 64, "stored": False}
    first = parse_document_bytes(raw, ".pdf", pages="1-3")
    first.update(url="https://example.org/blank.pdf", original=original)
    if reviewed:
        first["quality"]["reviewed_extraction_findings"] = [{"reason": "Synthetic hash-bound review"}]
    before = archive.merge_document_window(first, fetched_at=100)
    full = parse_document_bytes(raw, ".pdf")
    full.update(url=first["url"], original=original)
    current = archive.save_capture(full, fetched_at=200)
    assert current["markdown"] == full["markdown"]
    if reviewed:
        assert current["document_revisions"][-1]["markdown"] == before["markdown"]
        assert current["document_revisions"][-1]["quality"]["reviewed_extraction_findings"]
    else:
        assert not current.get("document_revisions")


def test_same_bytes_metadata_refresh_does_not_snapshot_identical_text(tmp_path):
    archive = Archive(tmp_path / "archive.db")
    page = {"url": "https://example.org/a.docx", "title": "Old title", "engine": "python-docx",
            "markdown": "Source text 1.25 NOT 12.5", "original": {"sha256": "b" * 64}}
    archive.save_capture(page, fetched_at=100)
    current = archive.save_capture(page | {"title": "New metadata title"}, fetched_at=200)
    assert current["markdown"] == page["markdown"] and not current.get("document_revisions")
