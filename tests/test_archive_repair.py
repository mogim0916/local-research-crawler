import hashlib
import json
from io import BytesIO

import pytest
from pypdf import PdfWriter

from local_crawler.archive import Archive
from local_crawler.archive_repair import metadata_report
from pdf_factory import make_text_pdf


def test_metadata_report_uses_verified_raw_and_does_not_alter_archive(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    archive = Archive(tmp_path / "synthetic.sqlite")
    html = b'<html><head><meta name="author" content="Example Writer"></head><body><article><p>Original.</p></article></body></html>'
    pdf_writer = PdfWriter(clone_from=BytesIO(make_text_pdf(1)))
    pdf_writer.add_metadata({"/Title": "Original research title"})
    with BytesIO() as buffer:
        pdf_writer.write(buffer)
        pdf = buffer.getvalue()
    captures = []
    for filename, payload, fields in (
        ("article.html", html, {"authors": ["authority-control"]}),
        ("document.pdf", pdf, {"title": "document.pdf"}),
        ("different.pdf", pdf, {"title": "different.pdf", "raw_sha256": "0" * 64}),
    ):
        (raw / filename).write_bytes(payload)
        url = f"https://example.org/{filename}"
        sha = hashlib.sha256(payload).hexdigest()
        archive.save({"url": url, "title": "Old record", "markdown": "Unchanged original.",
                      "engine": "text", "raw_sha256": sha, **fields})
        captures.append({"url": url, "raw_path": filename, "raw_sha256": sha})
    manifest = tmp_path / "captures.json"
    manifest.write_text(json.dumps({"captures": captures}), encoding="utf-8")
    output = tmp_path / "review.json"
    dry = metadata_report(archive.path, manifest, raw, output=output)
    assert not output.exists()
    assert dry["counts"] == {"changed": 2, "unverified": 1}
    assert dry["changes"][0]["fields"]["authors"]["after"] == ["Example Writer"]
    assert dry["changes"][1]["fields"]["title"]["after"] == "Original research title"
    assert dry["unverified"][0]["reason"] == "archive_capture_hash_missing_or_different"
    metadata_report(archive.path, manifest, raw, apply=True, output=output)
    with pytest.raises(FileExistsError):
        metadata_report(archive.path, manifest, raw, apply=True, output=output)
    assert json.loads(output.read_text(encoding="utf-8"))["changes"] == dry["changes"]
    for capture in captures:
        record = archive.get(capture["url"], 3600)
        assert record["markdown"] == "Unchanged original."
    assert archive.get(captures[1]["url"], 3600)["title"] == "document.pdf"
