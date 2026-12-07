"""End-to-end tests for the `asyncvet` CLI subcommands and exit codes."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from asyncvet import __version__
from asyncvet.cli import main


def test_cli_check_exit_codes_and_output_formats(tmp_path: Path, capsys: object) -> None:
    clean_file = tmp_path / "clean.py"
    clean_file.write_text("async def ok() -> int:\n    return 1\n", encoding="utf-8")
    assert main(["check", str(clean_file)]) == 0

    bad_file = tmp_path / "bad.py"
    bad_file.write_text(
        "import time\nasync def slow() -> None:\n    time.sleep(1)\n", encoding="utf-8"
    )
    assert main(["check", str(bad_file)]) == 1

    sarif_out = tmp_path / "report.sarif"
    rc = main(["check", str(bad_file), "--format", "sarif", "--output", str(sarif_out)])
    assert rc == 1
    sarif_data = json.loads(sarif_out.read_text(encoding="utf-8"))
    assert sarif_data["version"] == "2.1.0"
    assert len(sarif_data["runs"][0]["results"]) == 1


def test_cli_baseline_init_rules_and_explain(tmp_path: Path, capsys: object) -> None:
    target = tmp_path / "svc.py"
    target.write_text(
        "import time\nasync def f() -> None:\n    time.sleep(0.1)\n", encoding="utf-8"
    )
    baseline = tmp_path / "base.json"

    assert main(["baseline", str(tmp_path), "-o", str(baseline)]) == 0
    assert main(["check", str(tmp_path), "--baseline", str(baseline)]) == 0

    cfg_path = tmp_path / "asyncvet.toml"
    assert main(["init", "--output", str(cfg_path)]) == 0
    assert main(["init", "--output", str(cfg_path)]) == 2  # refuses overwrite without --force
    assert main(["init", "--output", str(cfg_path), "--force"]) == 0

    assert main(["rules"]) == 0
    assert main(["explain", "AV002"]) == 0
    assert main(["explain", "AV999"]) == 2
    assert main(["check", str(tmp_path / "nonexistent")]) == 2
    pyproject_version = tomllib.loads(
        (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]["version"]
    assert __version__ == pyproject_version
