"""The network audit hook belongs only in the standalone child process."""

import json
import subprocess
import sys
from pathlib import Path


def test_offline_round(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts" / "stress_public_reading.py"
    folder = tmp_path / "new"
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-X",
            "utf8",
            str(script),
            "--rounds",
            "1",
            "--keep-dir",
            str(folder),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf8",
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report == json.loads((folder / "report.json").read_text("utf8"))
    assert report["rounds"] == 1 and report["network_attempts"] == 0
    assert report["rows"] == 5 and report["sqlite"] == "ok"
    assert report["requests"]["/shared"] == 2
