from codecs import BOM_UTF8
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest

from local_crawler.source_public_text import extract_official_plain_text
from scripts.collect_expansion_corpus import admission


URL = "https://documents1.worldbank.org/curated/en/123/txt/report.txt"
MIME = "text/plain; charset=utf-8"
PAIR = bytes.fromhex("eda0b5edb186")


@pytest.fixture(scope="module")
def replay():
    path = Path(__file__).resolve().parents[1] / "scripts/replay_expansion_corpus.py"
    spec = spec_from_file_location("world_bank_cesu8_replay", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("prefix", "residual", "expected_tail"), [
    (b"", b"", ""),
    (BOM_UTF8, b"\xff", "\ufffd"),
])
def test_scoped_cesu8_repair_keeps_provenance_and_remains_review_held(replay, prefix, residual, expected_tail):
    lead = "Title\r\nOriginal replacement � and pair: "
    raw = prefix + lead.encode() + PAIR + residual
    assert replay.sniff_content(raw, MIME, URL) == "text"
    page = extract_official_plain_text(raw, URL)
    assert page["markdown"] == lead + "\U0001d446" + expected_tail
    assert admission(page, URL, MIME) == (False, "explicit_non_full_text_scope")
    info = page["quality"]["text_decoding"]
    assert info["original_replacement_characters"] == 1
    assert info["invalid_utf8"]["byte_count"] == len(residual)
    assert info["cesu8_surrogate_pairs"]["spans"] == [{
        "byte_offset": len(prefix) + len(lead.encode()), "decoded_char_offset": len(lead),
        "byte_count": len(PAIR), "raw_hex": PAIR.hex(), "scalar": "U+1D446", "output_char_offset": len(lead),
    }]


@pytest.mark.parametrize(("raw", "url", "error"), [
    (PAIR + b"\xff", URL, UnicodeDecodeError),
    (PAIR + PAIR[3:], URL, UnicodeDecodeError),
    (PAIR, URL.replace("/txt/", "/pdf/"), UnicodeDecodeError),
    (PAIR, URL.replace("worldbank.org", "worldbank.org.example"), UnicodeDecodeError),
    (b'{"formula":"' + PAIR + b'"}', URL, ValueError),
    (PAIR + b"\x00", URL, ValueError),
])
def test_replay_rejects_out_of_scope_or_structured_cesu8_bytes(replay, raw, url, error):
    with pytest.raises(error):
        replay.sniff_content(raw, MIME, url)
