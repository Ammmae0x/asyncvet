"""Tests for the self-contained offline interactive HTML engineering dashboard."""

from __future__ import annotations

import re
from pathlib import Path

from asyncvet.analyzer import analyze_paths
from asyncvet.config import AsyncVetConfig
from asyncvet.formatters import format_html
from asyncvet.html_report import render_html_report
from asyncvet.models import AnalysisReport, CallHop, Category, Diagnostic, Location, Severity


def test_html_dashboard_zero_cdn_kpis_controls_and_call_chain(tmp_path: Path) -> None:
    src = tmp_path / "svc.py"
    src.write_text(
        "import time\n\n"
        "def sync_helper() -> None:\n"
        "    time.sleep(0.25)\n\n"
        "async def endpoint() -> None:\n"
        "    sync_helper()  # asyncvet: ignore[AV999] -- stale ignore\n",
        encoding="utf-8",
    )
    report = analyze_paths(
        [tmp_path], config=AsyncVetConfig(warn_unused_ignores=True), root=tmp_path
    )
    doc = render_html_report(
        report,
        report.diagnostics,
        baseline_suppressed=2,
        baseline_resolved=1,
    )

    assert doc.lstrip().startswith("<!DOCTYPE html>")
    assert "prefers-color-scheme" in doc

    # Zero external CDN scripts or stylesheets
    assert not re.search(r"<script[^>]+src=['\"]https?://", doc, re.IGNORECASE)
    assert not re.search(r"<link[^>]+href=['\"]https?://", doc, re.IGNORECASE)

    # KPI cards: files, functions, score & grade, hotspot, suppressions, baseline
    assert "Readiness Score" in doc
    assert "Top Refactor ROI Hotspot" in doc
    assert "Suppression Debt" in doc
    assert "sync_helper" in doc
    assert "2 suppressed" in doc and "1 resolved" in doc

    # Interactive client-side filter controls & grouping toggle
    assert 'id="search-input"' in doc
    assert 'data-severity="all"' in doc
    assert 'data-severity="error"' in doc
    assert 'data-rule-filter="AV002"' in doc or 'data-rule="AV002"' in doc
    assert 'data-group-by="file"' in doc and 'data-group-by="rule"' in doc
    assert "<details" in doc
    assert "call-chain" in doc


def test_html_dashboard_strict_xss_escaping_across_all_fields(tmp_path: Path) -> None:
    evil_file = tmp_path / '<script>alert("path")</script>.py'
    src_file = tmp_path / "app.py"
    src_file.write_text(
        "async def handler() -> None:\n"
        '    payload = "<script>alert(1)</script>"; "><img src=x onerror=alert(1)>\n',
        encoding="utf-8",
    )
    diags = (
        Diagnostic(
            rule_id="AV002",
            rule_name="transitive-blocking-call",
            message='Unsafe call <script>alert(1)</script> "><img src=x onerror=alert(1)>',
            severity=Severity.ERROR,
            category=Category.BLOCKING_IO,
            location=Location(file=src_file, line=2, col=5),
            symbol='<script>alert("sym")</script>',
            enclosing_qualname='mod.<script>alert("fn")</script>',
            suggestion='Wrap "><img src=x onerror=alert(1)> with asyncio.to_thread',
            call_chain=(
                CallHop(
                    symbol='mod.<script>alert("fn")</script>',
                    location=Location(file=evil_file, line=1, col=1),
                    expression='run("<script>alert(1)</script>")',
                    kind="async",
                ),
                CallHop(
                    symbol="time.sleep",
                    location=Location(file=src_file, line=2, col=5),
                    expression='"><img src=x onerror=alert(1)>',
                    kind="blocking",
                ),
            ),
        ),
    )
    report = AnalysisReport(diagnostics=diags, files_scanned=1, functions_indexed=2, root=tmp_path)
    doc = format_html(report, diags)

    assert "<script>alert(1)</script>" not in doc
    assert '<script>alert("path")</script>' not in doc
    assert '<script>alert("sym")</script>' not in doc
    assert '<script>alert("fn")</script>' not in doc
    assert "<img src=x onerror=alert(1)>" not in doc
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in doc
