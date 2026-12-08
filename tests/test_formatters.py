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
    assert len(run["tool"]["driver"]["rules"]) == 16
    res = run["results"][0]
    assert res["ruleId"] == "AV002"
    assert len(res["codeFlows"][0]["threadFlows"][0]["locations"]) == 2

    # GitHub workflow commands
    gh = format_github(report, report.diagnostics)
    assert gh.startswith(
        "::error file=flow.py,line=8,col=5,title=AV002 (transitive-blocking-call)::"
    )


def test_format_github_escapes_and_maps_all_severities(tmp_path: Path) -> None:
    from asyncvet.models import Category, Diagnostic, Location, Severity, compute_fingerprint

    weird_file = tmp_path / "pkg" / "a,b:c%d.py"
    diags = (
        Diagnostic(
            rule_id="AV001",
            rule_name="direct-blocking-call",
            message="100% slow:\nline2,more\r\nend",
            severity=Severity.ERROR,
            category=Category.BLOCKING_IO,
            location=Location(file=weird_file, line=3, col=4),
            symbol="time.sleep",
            suggestion="use asyncio.sleep(1): safe, fast 50%",
            fingerprint=compute_fingerprint(
                "pkg/a,b:c%d.py", "AV001", "time.sleep", "time.sleep(1)"
            ),
        ),
        Diagnostic(
            rule_id="AV005",
            rule_name="dangling-background-task",
            message="task dropped",
            severity=Severity.WARNING,
            category=Category.TASK_LIFECYCLE,
            location=Location(file=weird_file, line=6, col=1),
        ),
        Diagnostic(
            rule_id="AV006",
            rule_name="unbounded-concurrency-gather",
            message="notice msg",
            severity=Severity.INFO,
            category=Category.CONCURRENCY,
            location=Location(file=weird_file, line=9, col=2),
        ),
    )
    from asyncvet.models import AnalysisReport

    report = AnalysisReport(diagnostics=diags, files_scanned=1, functions_indexed=3, root=tmp_path)
    out = format_github(report, diags).splitlines()
    assert len(out) == 3
    assert out[0].startswith(
        "::error file=pkg/a%2Cb%3Ac%25d.py,line=3,col=4,title=AV001 (direct-blocking-call)::"
    )
    assert "100%25 slow:%0Aline2,more%0D%0Aend use asyncio.sleep(1): safe, fast 50%25" in out[0]
    assert out[1].startswith("::warning file=pkg/a%2Cb%3Ac%25d.py,line=6,col=1,")
    assert out[2].startswith("::notice file=pkg/a%2Cb%3Ac%25d.py,line=9,col=2,")


def test_format_gitlab_schema_and_fingerprints(tmp_path: Path) -> None:
    from asyncvet.formatters import format_gitlab
    from asyncvet.models import AnalysisReport, Category, Diagnostic, Location, Severity

    (tmp_path / "svc.py").write_text(
        "import time\nasync def f(): time.sleep(1)\n", encoding="utf-8"
    )
    report = analyze_paths([tmp_path], root=tmp_path)
    entries = json.loads(format_gitlab(report, report.diagnostics))
    assert isinstance(entries, list)
    assert len(entries) == 1
    item = entries[0]
    assert set(item.keys()) == {"description", "check_name", "fingerprint", "severity", "location"}
    assert item["check_name"] == "AV001 (direct-blocking-call)"
    assert item["fingerprint"] == report.diagnostics[0].fingerprint
    assert item["severity"] == "major"
    assert item["location"] == {"path": "svc.py", "lines": {"begin": 2}}

    # Check warning and info severity mapping + empty array
    extra = (
        Diagnostic(
            rule_id="AV005",
            rule_name="dangling-background-task",
            message="warn msg",
            severity=Severity.WARNING,
            category=Category.TASK_LIFECYCLE,
            location=Location(file=tmp_path / "svc.py", line=4, col=1),
        ),
        Diagnostic(
            rule_id="AV006",
            rule_name="unbounded-concurrency-gather",
            message="info msg",
            severity=Severity.INFO,
            category=Category.CONCURRENCY,
            location=Location(file=tmp_path / "svc.py", line=8, col=1),
        ),
    )
    mapped = json.loads(format_gitlab(AnalysisReport(root=tmp_path), extra))
    assert [m["severity"] for m in mapped] == ["minor", "info"]
    assert all(m["fingerprint"] for m in mapped)
    assert json.loads(format_gitlab(report, ())) == []


def test_format_statistics_sorting_and_json(tmp_path: Path) -> None:
    from asyncvet.formatters import format_statistics, format_statistics_json
    from asyncvet.models import AnalysisReport, Category, Diagnostic, Location, Severity

    f = tmp_path / "m.py"
    diags = (
        Diagnostic(
            rule_id="AV005",
            rule_name="dangling-background-task",
            message="m1",
            severity=Severity.WARNING,
            category=Category.TASK_LIFECYCLE,
            location=Location(file=f, line=1, col=1),
        ),
        Diagnostic(
            rule_id="AV001",
            rule_name="direct-blocking-call",
            message="m2",
            severity=Severity.ERROR,
            category=Category.BLOCKING_IO,
            location=Location(file=f, line=2, col=1),
        ),
        Diagnostic(
            rule_id="AV001",
            rule_name="direct-blocking-call",
            message="m3",
            severity=Severity.ERROR,
            category=Category.BLOCKING_IO,
            location=Location(file=f, line=3, col=1),
        ),
        Diagnostic(
            rule_id="AV002",
            rule_name="transitive-blocking-call",
            message="m4",
            severity=Severity.ERROR,
            category=Category.BLOCKING_IO,
            location=Location(file=f, line=4, col=1),
        ),
    )
    report = AnalysisReport(diagnostics=diags, files_scanned=1, functions_indexed=2, root=tmp_path)
    text = format_statistics(report, diags, baseline_suppressed=3, baseline_resolved=1)
    lines = text.splitlines()
    # AV001 (2) before tie AV002 (1) before tie AV005 (1)
    av1_idx = next(i for i, ln in enumerate(lines) if "AV001" in ln)
    av2_idx = next(i for i, ln in enumerate(lines) if "AV002" in ln)
    av5_idx = next(i for i, ln in enumerate(lines) if "AV005" in ln)
    assert av1_idx < av2_idx < av5_idx
    assert "Baseline: suppressed 3 known issue(s), 1 resolved." in text

    stat_json = json.loads(
        format_statistics_json(report, diags, baseline_suppressed=3, baseline_resolved=1)
    )
    assert [row["rule_id"] for row in stat_json["statistics"]] == ["AV001", "AV002", "AV005"]
    assert [row["count"] for row in stat_json["statistics"]] == [2, 1, 1]
    assert stat_json["summary"]["baselined_suppressed"] == 3
    assert "No diagnostics found" in format_statistics(report, ())


def test_format_markdown_summary_escaping_and_clean_state(tmp_path: Path) -> None:
    from asyncvet.formatters import format_markdown
    from asyncvet.models import AnalysisReport, CallHop, Category, Diagnostic, Location, Severity

    src_file = tmp_path / "weird|file`name.py"
    hop_loc = Location(file=src_file, line=12, col=5)
    diags = (
        Diagnostic(
            rule_id="AV002",
            rule_name="transitive-blocking-call",
            message="Reachable `requests|get` in `handler`",
            severity=Severity.ERROR,
            category=Category.BLOCKING_IO,
            location=Location(file=src_file, line=5, col=3),
            symbol="requests.get",
            call_chain=(
                CallHop(
                    symbol="app.handler",
                    location=Location(file=src_file, line=5, col=3),
                    expression="sync_step()",
                    kind="async",
                ),
                CallHop(
                    symbol="requests.get",
                    location=hop_loc,
                    expression="requests.get(url)",
                    kind="blocking",
                ),
            ),
        ),
    )
    report = AnalysisReport(diagnostics=diags, files_scanned=2, functions_indexed=4, root=tmp_path)
    md = format_markdown(report, diags)
    assert "| Files | Functions | Errors | Warnings | Info |" in md
    assert "| 2 | 4 | 1 | 0 | 0 |" in md
    assert "AV002" in md
    assert "\\|" in md
    assert "app.handler" in md and "requests.get" in md

    clean_md = format_markdown(report, ())
    assert "No diagnostics found" in clean_md


def test_format_html_complete_structure_and_strict_xss_escaping(tmp_path: Path) -> None:
    from asyncvet.formatters import format_html
    from asyncvet.models import AnalysisReport, CallHop, Category, Diagnostic, Location, Severity

    xss_file = tmp_path / '<script>alert("f")</script>.py'
    diags = (
        Diagnostic(
            rule_id="AV002",
            rule_name="transitive-blocking-call",
            message='Bad <script>alert(1)</script> "><img src=x onerror=alert(1)>',
            severity=Severity.ERROR,
            category=Category.BLOCKING_IO,
            location=Location(file=xss_file, line=2, col=5),
            symbol='<script>alert("sym")</script>',
            suggestion='Use `await` instead of "><img src=x onerror=alert(1)>',
            call_chain=(
                CallHop(
                    symbol="<script>alert(1)</script>",
                    location=Location(file=xss_file, line=2, col=5),
                    expression='call("<script>alert(1)</script>")',
                    kind="async",
                ),
                CallHop(
                    symbol="time.sleep",
                    location=Location(file=xss_file, line=6, col=5),
                    expression='"><img src=x onerror=alert(1)>',
                    kind="blocking",
                ),
            ),
        ),
    )
    # Write a malicious line on disk (if valid on platform) or test snippet escaping directly.
    safe_file = tmp_path / "bad_snippet.py"
    safe_file.write_text(
        'async def x() -> None:\n    tag = "<script>alert(1)</script>"; "></script>"\n',
        encoding="utf-8",
    )
    diags_with_file = (
        diags[0],
        Diagnostic(
            rule_id="AV001",
            rule_name="direct-blocking-call",
            message='Snippet xss "><img src=x onerror=alert(1)>',
            severity=Severity.WARNING,
            category=Category.BLOCKING_IO,
            location=Location(file=safe_file, line=2, col=5),
            symbol="time.sleep",
        ),
    )
    report = AnalysisReport(
        diagnostics=diags_with_file, files_scanned=2, functions_indexed=3, root=tmp_path
    )
    doc = format_html(report, diags_with_file)
    assert doc.lstrip().startswith("<!DOCTYPE html>")
    assert "prefers-color-scheme" in doc
    assert "data-severity=" in doc and "data-rule=" in doc
    assert "AV002" in doc and "AV001" in doc
    assert "<script>alert(1)</script>" not in doc
    assert '<script>alert("sym")</script>' not in doc
    assert '<script>alert("f")</script>' not in doc
    assert "<img src=x onerror=alert(1)>" not in doc
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in doc
    assert "&quot;&gt;&lt;img" in doc or "&#x27;" in doc or "&lt;img" in doc
