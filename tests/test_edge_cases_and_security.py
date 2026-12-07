"""Edge-case, malformed input, and security safety tests for static analysis."""

from __future__ import annotations

from pathlib import Path

from asyncvet.analyzer import analyze_paths
from asyncvet.cli import main
from asyncvet.config import AsyncVetConfig


def test_scanned_code_is_never_executed_or_imported(tmp_path: Path) -> None:
    side_effect_file = tmp_path / "malicious_top_level.py"
    marker = tmp_path / "pwned.txt"
    side_effect_file.write_text(
        f"""
import pathlib
pathlib.Path({str(marker)!r}).write_text("executed", encoding="utf-8")
raise SystemExit("Must never execute scanned files")
""",
        encoding="utf-8",
    )

    report = analyze_paths([tmp_path], root=tmp_path)
    assert report.files_scanned == 1
    assert not marker.exists()


def test_malformed_syntax_and_invalid_utf8_handled_gracefully(tmp_path: Path) -> None:
    (tmp_path / "broken_syntax.py").write_text("async def oops(:\n    pass\n", encoding="utf-8")
    (tmp_path / "binary_junk.py").write_bytes(b"\xff\xfe\x00\x00invalid")
    (tmp_path / "empty.py").write_text("", encoding="utf-8")
    (tmp_path / "valid.py").write_text("import time\nasync def f():\n    time.sleep(1)\n")

    report = analyze_paths([tmp_path], root=tmp_path)
    assert report.files_scanned == 2  # empty.py + valid.py
    assert len(report.parse_errors) == 2
    assert [d.rule_id for d in report.diagnostics] == ["AV001"]

    # --strict-parse fails with exit code 2
    assert main(["check", str(tmp_path), "--strict-parse"]) == 2


def test_oversized_files_are_skipped_by_size_limit(tmp_path: Path) -> None:
    big = tmp_path / "generated.py"
    big.write_text("x = 1\n" * 500, encoding="utf-8")

    report = analyze_paths(
        [tmp_path],
        config=AsyncVetConfig(max_file_size_bytes=256),
        root=tmp_path,
    )
    assert report.files_scanned == 0
    assert len(report.parse_errors) == 1
