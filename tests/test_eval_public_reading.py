"""Small offline regression gate. The frozen fixtures do not measure live search."""

import importlib.util
from pathlib import Path

import pytest


_spec = importlib.util.spec_from_file_location(
    "eval_public_reading", Path(__file__).resolve().parents[1] / "scripts" / "eval_public_reading.py"
)
reader = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reader)


@pytest.mark.parametrize("suite", ["v1", "v2"])
async def test_fixed_reading_cases_preserve_roles_and_reopen_exactly(suite):
    report = await reader.run(suite)
    assert len(report["rows"]) == 48
    for row in report["rows"]:
        assert row["read"], row
        if row["kind"] == "long" and row["cap"] == 500:
            assert row["deferred"] and not row["eligible"] and not row["matched"], row
        else:
            assert row["matched"], row
        if row["kind"] == "table":
            assert row["table_delivery"] == ("cell" if suite == "v1" else "table"), row


def test_a_duplicate_number_must_belong_to_the_right_row_and_column():
    need = ["East", "Spring", "Fall", "28", "49"]
    full = "| Pond | Spring | Fall |\n|---|---|---|\n| West | 36 | 28 |\n| East | 28 | 49 |"
    whole = {"char_range": [0, len(full)], "text": full}
    assert reader.table_delivery(need, full, whole) == "table"
    for wrong in (full.replace("28 | 49", "49 | 28"), full.replace("East | 28", "East | 30")):
        assert all(term in wrong for term in need)
        assert reader.table_delivery(need, wrong, {**whole, "text": wrong}) is None
    assert reader.table_delivery(need, full, {"char_range": [1, len(full)], "text": full[1:]}) is None
    labels = [
        {"kind": "row_label_cell", "text": "East", "char_range": [full.index("East"), full.index("East")+4]},
        {"kind": "header_cell", "text": "Spring", "char_range": [full.index("Spring"), full.index("Spring")+6]},
    ]
    section = {"text": "28", "table_evidence": {"context": labels}}
    for start in (full.index("28"), full.rindex("28")):
        section["char_range"] = [start, start+2]
        expected = "cell" if start == full.rindex("28") else None
        assert reader.table_delivery(["East", "Spring", "28"], full, section) == expected
