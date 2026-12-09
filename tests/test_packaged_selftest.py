"""Run the shipped offline checks from source before freezing."""
from local_crawler.desktop.selftest import run_self_test


def test_shipped_selftest_uses_authored_bytes_and_no_network():
    result = run_self_test()
    assert result["status"] == "passed" and result["network_attempts"] == 0
    assert all(value == "passed" for value in result["checks"].values())
    assert {"pdf", "docx", "epub_spine", "html", "tool_catalogue"} <= result["checks"].keys()
    assert {"archive_encrypted_snapshot", "archive_database_restore", "archive_original_restore",
            "archive_unchanged_reuses_objects", "archive_v2_activation"} <= result["checks"].keys()
