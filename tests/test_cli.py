"""End-to-end tests for the `asyncvet` CLI subcommands and exit codes."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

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


def test_cli_doctor_text_json_and_invalid_config(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "asyncvet.toml").write_text('ignore = ["AV005"]\n', encoding="utf-8")
    monkeypatch.chdir(proj)

    capsys.readouterr()
    assert main(["doctor"]) == 0
    text_out = capsys.readouterr().out
    assert "asyncvet version" in text_out.lower()
    assert "pytest11" in text_out.lower()

    capsys.readouterr()
    assert main(["doctor", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["asyncvet_version"] == __version__
    assert payload["config_valid"] is True
    assert payload["rules"]["total"] == 12
    assert payload["rules"]["enabled"] == 11
    assert isinstance(payload["pytest11_plugin"], dict)
    assert "hints" in payload

    (proj / "asyncvet.toml").write_text("bad_unknown_key = 1\n", encoding="utf-8")
    capsys.readouterr()
    assert main(["doctor", "--json"]) == 1
    bad_payload = json.loads(capsys.readouterr().out)
    assert bad_payload["config_valid"] is False
    assert bad_payload["hints"]
