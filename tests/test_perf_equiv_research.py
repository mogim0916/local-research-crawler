"""Exact compact JSON accounting in research response projection."""
from copy import deepcopy
import json

import pytest

from local_crawler.universal_research import RESPONSE_BYTES, _bounded


def _encoded(result):
    return json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _response():
    return {
        "status": "ok", "truncated": False, "warnings": [],
        "pages": [], "sections": [], "unverified_excerpts": [], "candidates": [],
        "intent_diagnostics": {"caller_handoff": {}, "observed_senses": []},
        "rejected_pages": [], "discovery": {"recovered_scope_checks": []}, "failed_urls": [],
        "limits": {}, "padding": "",
    }


@pytest.mark.parametrize("difference", [-1, 0, 1])
def test_response_limit_counts_utf8_and_json_escapes(difference):
    response = _response()
    response["candidates"] = [{"snippet": '\u0001"\\\r\n생태🙂', "confidence": 0.1}]
    initialized = _bounded(deepcopy(response))
    response["padding"] = "x" * (RESPONSE_BYTES - len(_encoded(initialized)) + difference)
    output = _bounded(response)

    if difference <= 0:
        initialized["padding"] = response["padding"]
        assert _encoded(output) == _encoded(initialized)
        assert len(_encoded(output)) == RESPONSE_BYTES + difference
    else:
        assert output["candidates"] == []
        assert output["truncated"] and output["status"] == "partial"
        assert output["warnings"] == ["response_byte_limit"]
        assert len(_encoded(output)) < RESPONSE_BYTES


def _low_priority_rows(response):
    return (
        response["unverified_excerpts"], response["candidates"],
        response["intent_diagnostics"]["observed_senses"], response["rejected_pages"],
        response["discovery"]["recovered_scope_checks"], response["failed_urls"],
    )


@pytest.mark.parametrize("removed_count", range(1, 13))
def test_each_low_priority_pop_has_exact_size_and_preserves_order(removed_count):
    response = _response()
    text = '한글 🙂 "\\\t' * 20
    for index, rows in enumerate(_low_priority_rows(response)):
        rows.extend([{"url": f"https://{index}.example.test/{row}", "text": text} for row in range(2)])
    response["limits"]["unverified_excerpts_total"] = 12

    expected = deepcopy(response)
    for _ in range(removed_count):
        next(rows for rows in _low_priority_rows(expected) if rows).pop()
    expected["status"] = "partial"
    expected["truncated"] = True
    expected["warnings"].append("response_byte_limit")
    expected = _bounded(expected)
    expected["padding"] = response["padding"] = "x" * (RESPONSE_BYTES - len(_encoded(expected)))

    output = _bounded(response)
    assert _encoded(output) == _encoded(expected)
    assert len(_encoded(output)) == RESPONSE_BYTES


@pytest.mark.parametrize("archive_saved", [False, True])
def test_trimming_preserves_page_sha_and_source_offsets(archive_saved):
    response = _response()
    url = "https://a.example.test/guide"
    response["pages"] = [
        {"url": url, "content_sha256": digest, "intent_alignment": {"eligible": True},
         "source": f"source {digest}"}
        for digest in ("a" * 64, "b" * 64, "c" * 64)
    ]
    response["sections"] = [
        {"url": url, "content_sha256": page["content_sha256"], "archive_saved": archive_saved,
         "text": text, "char_range": [offset, offset + len(text)]}
        for page, text, offset in zip(response["pages"][:2], ("근거", '🙂 "한글"\n' * 8000), (11, 34), strict=True)
    ]
    kept = deepcopy(response["sections"][0])
    response["continue"] = {"url": url, "offset": 902, "reader": "source_url"}
    response["warnings"] = ["old_warning", "response_byte_limit"]
    response["pages"][1]["section_omission_reason"] = "existing_reason"
    response["pages"][2]["source"] = "x" * RESPONSE_BYTES

    output = _bounded(response)
    assert [page["content_sha256"] for page in output["pages"]] == ["a" * 64, "b" * 64]
    assert output["sections"] == [kept]
    assert output["continue"] == {"url": url, "offset": 34,
                                  "reader": "read_archive" if archive_saved else "source_url"}
    assert output["warnings"] == ["old_warning", "response_byte_limit"]
    assert output["pages"][1]["section_omission_reason"] == "existing_reason"
    assert len(_encoded(output)) <= RESPONSE_BYTES


def test_nonremovable_metadata_over_budget_still_fails():
    response = _response()
    del response["unverified_excerpts"]
    response["discovery"] = {}
    response["padding"] = "생태🙂" * RESPONSE_BYTES
    with pytest.raises(ValueError, match=r"^Research metadata exceeds the response budget\.$"):
        _bounded(response)
