"""Tests for text, JSON, SARIF 2.1.0, and GitHub Actions formatters."""

from __future__ import annotations

import json
from pathlib import Path

from asyncvet.analyzer import analyze_paths
from asyncvet.formatters import format_github, format_json, format_sarif, format_text


def test_formatters_emit_valid_schemas_and_code_flows(tmp_path: Path) -> None:
    (tmp_path / "flow.py").write_text(
        """
import time

def helper() -> None:
    time.sleep(0.1)

async def endpoint() -> None:
    helper()
""",
        encoding="utf-8",
    )

    report = analyze_paths([tmp_path], root=tmp_path)
    assert len(report.diagnostics) == 1

    # Text (both UTF-8 and cp1252-safe ASCII)
    txt_unicode = format_text(report, report.diagnostics, ascii_only=False)
    txt_ascii = format_text(report, report.diagnostics, ascii_only=True)
    assert "AV002 [error]" in txt_unicode
    assert "call chain:" in txt_unicode
    txt_ascii.encode("cp1252")  # Must encode cleanly on Windows cp1252 consoles

    # JSON
    parsed_json = json.loads(format_json(report, report.diagnostics))
    assert parsed_json["schema_version"] == "1.0"
    assert parsed_json["summary"]["counts"]["error"] == 1
    assert len(parsed_json["diagnostics"][0]["call_chain"]) == 2

    # SARIF 2.1.0
    sarif = json.loads(format_sarif(report, report.diagnostics))
    assert sarif["version"] == "2.1.0"
    run = sarif["runs"][0]
    assert len(run["tool"]["driver"]["rules"]) == 12
    res = run["results"][0]
    assert res["ruleId"] == "AV002"
    assert len(res["codeFlows"][0]["threadFlows"][0]["locations"]) == 2

    # GitHub workflow commands
    gh = format_github(report, report.diagnostics)
    assert gh.startswith(
        "::error file=flow.py,line=8,col=5,title=AV002 (transitive-blocking-call)::"
    )
