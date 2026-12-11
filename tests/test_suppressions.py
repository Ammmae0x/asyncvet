"""TDD tests for suppression debt tracking and CI governance gates."""

from __future__ import annotations

import json
from pathlib import Path

from asyncvet.cli import main
from asyncvet.config import AsyncVetConfig
from asyncvet.suppressions import (
    SuppressionAuditReport,
    collect_suppressions,
    format_suppressions_json,
    format_suppressions_markdown,
    format_suppressions_text,
)

_FIXTURE = (
    "import asyncio\n"
    "import time\n\n"
    "async def used_suppression() -> None:\n"
    "    time.sleep(1)  # asyncvet: ignore[AV001] -- legacy driver\n\n"
    "async def unused_suppression() -> None:\n"
    "    await asyncio.sleep(0)  # asyncvet: ignore[AV001]\n\n"
    "async def bare_unused() -> None:\n"
    "    await asyncio.sleep(0)  # asyncvet: ignore\n\n"
    "async def multi_rule() -> None:\n"
    "    await asyncio.sleep(0)  # asyncvet: ignore[AV001, AV002]: tracked debt\n"
)


def _project(tmp_path: Path) -> Path:
    src = tmp_path / "app.py"
    src.write_text(_FIXTURE, encoding="utf-8")
    return src


def test_collect_suppressions_classifies_used_unused_and_reasons(tmp_path: Path) -> None:
    src = _project(tmp_path)
    report = collect_suppressions([src], root=tmp_path, config=AsyncVetConfig())
    assert isinstance(report, SuppressionAuditReport)
    assert report.total == 4
    assert report.used == 1
    assert report.unused == 3
    assert report.unexplained == 2

    by_line = {item.line: item for item in report.suppressions}
    assert by_line[5].used is True
    assert by_line[5].has_reason is True
    assert by_line[5].rules == ("AV001",)
    assert by_line[8].used is False
    assert by_line[8].has_reason is False
    assert by_line[11].rules == ("*",)
    assert by_line[14].rules == ("AV001", "AV002")
    assert by_line[14].has_reason is True
    assert report.per_rule["AV001"] == 3
    assert report.per_rule["AV002"] == 1
    assert report.per_rule["*"] == 1


def test_suppressions_formatters(tmp_path: Path) -> None:
    src = _project(tmp_path)
    report = collect_suppressions([src], root=tmp_path, config=AsyncVetConfig())

    payload = json.loads(format_suppressions_json(report))
    assert payload["total"] == 4
    assert payload["used"] == 1
    assert payload["suppressions"][0]["file"].endswith("app.py")

    text = format_suppressions_text(report)
    assert "4 total" in text
    assert "unused" in text
    assert "no-reason" in text

    md = format_suppressions_markdown(report)
    assert "| File | Line | Rules | Used | Reason |" in md
    assert "| `app.py` |" in md


def test_ci_gates_exit_codes(tmp_path: Path, capsys: object) -> None:
    src = _project(tmp_path)
    base = [str(src)]

    assert main(["suppressions", *base, "--fail-on-unused"]) == 1
    assert "unused suppression" in capsys.readouterr().err  # type: ignore[attr-defined]

    assert main(["suppressions", *base, "--fail-on-unexplained"]) == 1
    assert "unexplained suppression" in capsys.readouterr().err  # type: ignore[attr-defined]

    assert main(["suppressions", *base, "--max-suppressions", "3"]) == 1
    assert "exceed --max-suppressions" in capsys.readouterr().err  # type: ignore[attr-defined]

    assert main(["suppressions", *base, "--max-suppressions", "10"]) == 0
    capsys.readouterr()  # type: ignore[attr-defined]

    clean = tmp_path / "clean"
    clean.mkdir()
    (clean / "clean.py").write_text("x = 1\n", encoding="utf-8")
    assert (
        main(
            [
                "suppressions",
                str(clean),
                "--fail-on-unused",
                "--fail-on-unexplained",
                "--max-suppressions",
                "0",
            ]
        )
        == 0
    )
    capsys.readouterr()  # type: ignore[attr-defined]


def test_json_and_markdown_cli_output(tmp_path: Path, capsys: object) -> None:
    src = _project(tmp_path)
    assert main(["suppressions", str(src), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)  # type: ignore[attr-defined]
    assert payload["unused"] == 3

    assert main(["suppressions", str(src), "--markdown"]) == 0
    assert "Suppression Debt" in capsys.readouterr().out  # type: ignore[attr-defined]
