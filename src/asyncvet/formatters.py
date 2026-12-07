"""Output formatters: human-readable text, JSON, SARIF 2.1.0, and GitHub Actions."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from asyncvet import __version__
from asyncvet.models import AnalysisReport, Diagnostic, Severity
from asyncvet.rules import RULES

SARIF_SCHEMA_URL = "https://json.schemastore.org/sarif-2.1.0.json"


def _supports_utf8() -> bool:
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    return "utf" in encoding.lower()


def _read_source_line(
    file_path: Path,
    line_no: int,
    cache: dict[Path, list[str] | None],
) -> str | None:
    if file_path not in cache:
        try:
            cache[file_path] = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            cache[file_path] = None
    lines = cache[file_path]
    if lines is not None and 1 <= line_no <= len(lines):
        return lines[line_no - 1]
    return None


def format_text(
    report: AnalysisReport,
    diagnostics: tuple[Diagnostic, ...],
    *,
    ascii_only: bool | None = None,
    baseline_suppressed: int | None = None,
    baseline_resolved: int | None = None,
) -> str:
    """Format diagnostics in a clear, compiler-style human-readable report."""
    use_unicode = (not ascii_only) if ascii_only is not None else _supports_utf8()
    mid_branch = "├─▶" if use_unicode else "|->"
    end_branch = "└─▶" if use_unicode else "+->"
    arrow = "──▶" if use_unicode else "-->"

    line_cache: dict[Path, list[str] | None] = {}
    parts: list[str] = []
    for diag in diagnostics:
        rel = diag.location.as_posix_rel(report.root)
        parts.append(
            f"{rel}:{diag.location.line}:{diag.location.col}: "
            f"{diag.rule_id} [{diag.severity.value}] {diag.message}"
        )

        src_line = _read_source_line(diag.location.file, diag.location.line, line_cache)
        if src_line is not None:
            line_str = str(diag.location.line)
            pad = " " * len(line_str)
            parts.append(f"  {line_str} | {src_line}")
            caret_offset = max(diag.location.col - 1, 0)
            span_len = 1
            if (
                diag.location.end_line == diag.location.line
                and diag.location.end_col is not None
                and diag.location.end_col > diag.location.col - 1
            ):
                span_len = max(1, diag.location.end_col - (diag.location.col - 1))
            parts.append(f"  {pad} | {' ' * caret_offset}{'^' * min(span_len, 40)}")

        if diag.call_chain:
            parts.append("  call chain:")
            last_idx = len(diag.call_chain) - 1
            for idx, hop in enumerate(diag.call_chain):
                connector = end_branch if idx == last_idx else mid_branch
                hop_rel = hop.location.as_posix_rel(report.root)
                parts.append(
                    f"    {connector} [{hop.kind}] {hop.symbol} "
                    f"({hop_rel}:{hop.location.line}) {arrow} {hop.expression}"
                )

        if diag.suggestion:
            parts.append(f"  help: {diag.suggestion}")
        parts.append("")

    counts = {s.value: 0 for s in Severity}
    for diag in diagnostics:
        counts[diag.severity.value] += 1

    parts.append(
        f"Checked {report.files_scanned} file(s), indexed {report.functions_indexed} function(s) "
        f"in {report.duration_ms:.1f}ms: "
        f"{counts['error']} error(s), {counts['warning']} warning(s), {counts['info']} info."
    )
    if baseline_suppressed is not None:
        resolved = baseline_resolved or 0
        parts.append(
            f"Baseline: suppressed {baseline_suppressed} known issue(s), {resolved} resolved."
        )

    if report.parse_errors:
        parts.append(f"Skipped {len(report.parse_errors)} file(s) due to read/syntax errors:")
        for err_path, reason in report.parse_errors:
            parts.append(f"  - {err_path}: {reason}")

    return "\n".join(parts)


def format_json(
    report: AnalysisReport,
    diagnostics: tuple[Diagnostic, ...],
    *,
    baseline_suppressed: int | None = None,
    baseline_resolved: int | None = None,
) -> str:
    """Format diagnostics as deterministic JSON."""
    counts = {s.value: 0 for s in Severity}
    for diag in diagnostics:
        counts[diag.severity.value] += 1

    summary: dict[str, object] = {
        "files_scanned": report.files_scanned,
        "functions_indexed": report.functions_indexed,
        "parse_errors": len(report.parse_errors),
        "duration_ms": round(report.duration_ms, 2),
        "counts": counts,
        "total_diagnostics": len(diagnostics),
    }
    if baseline_suppressed is not None:
        summary["baselined_suppressed"] = baseline_suppressed
        summary["baselined_resolved"] = baseline_resolved or 0

    payload = {
        "schema_version": "1.0",
        "tool": {"name": "asyncvet", "version": __version__},
        "summary": summary,
        "diagnostics": [
            {
                "rule_id": d.rule_id,
                "rule_name": d.rule_name,
                "severity": d.severity.value,
                "category": d.category.value,
                "message": d.message,
                "symbol": d.symbol,
                "suggestion": d.suggestion,
                "fingerprint": d.fingerprint,
                "location": {
                    "file": d.location.as_posix_rel(report.root),
                    "line": d.location.line,
                    "col": d.location.col,
                    "end_line": d.location.end_line,
                    "end_col": d.location.end_col,
                },
                "call_chain": [
                    {
                        "symbol": hop.symbol,
                        "kind": hop.kind,
                        "file": hop.location.as_posix_rel(report.root),
                        "line": hop.location.line,
                        "col": hop.location.col,
                        "expression": hop.expression,
                    }
                    for hop in d.call_chain
                ],
            }
            for d in diagnostics
        ],
        "parse_errors": [{"file": p.as_posix(), "error": err} for p, err in report.parse_errors],
    }
    return json.dumps(payload, indent=2)


def format_sarif(report: AnalysisReport, diagnostics: tuple[Diagnostic, ...]) -> str:
    """Format diagnostics as SARIF 2.1.0 with rule metadata and call-chain codeFlows."""
    rules_payload = [
        {
            "id": rule.id,
            "name": rule.name,
            "shortDescription": {"text": rule.summary},
            "fullDescription": {"text": rule.explanation},
            "help": {
                "text": (
                    f"{rule.explanation}\n\nBad:\n{rule.bad_example}\n\nGood:\n{rule.good_example}"
                )
            },
            "defaultConfiguration": {"level": rule.severity.sarif_level()},
            "properties": {"category": rule.category.value, "tags": ["async", "python"]},
        }
        for rule in RULES
    ]

    results_payload = []
    for diag in diagnostics:
        rel = diag.location.as_posix_rel(report.root)
        region: dict[str, int] = {
            "startLine": diag.location.line,
            "startColumn": diag.location.col,
        }
        if diag.location.end_line is not None:
            region["endLine"] = diag.location.end_line
        if diag.location.end_col is not None:
            region["endColumn"] = max(diag.location.end_col + 1, diag.location.col)

        result_obj: dict[str, object] = {
            "ruleId": diag.rule_id,
            "level": diag.severity.sarif_level(),
            "message": {
                "text": (
                    f"{diag.message} Suggestion: {diag.suggestion}"
                    if diag.suggestion
                    else diag.message
                )
            },
            "locations": [
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": rel, "uriBaseId": "%SRCROOT%"},
                        "region": region,
                    }
                }
            ],
            "partialFingerprints": {"primaryLocationLineHash": diag.fingerprint},
        }

        if diag.call_chain:
            thread_locations = [
                {
                    "location": {
                        "physicalLocation": {
                            "artifactLocation": {
                                "uri": hop.location.as_posix_rel(report.root),
                                "uriBaseId": "%SRCROOT%",
                            },
                            "region": {
                                "startLine": hop.location.line,
                                "startColumn": hop.location.col,
                            },
                        },
                        "message": {"text": f"[{hop.kind}] {hop.symbol}: {hop.expression}"},
                    }
                }
                for hop in diag.call_chain
            ]
            result_obj["codeFlows"] = [{"threadFlows": [{"locations": thread_locations}]}]

        results_payload.append(result_obj)

    sarif = {
        "$schema": SARIF_SCHEMA_URL,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "asyncvet",
                        "version": __version__,
                        "informationUri": "https://github.com/Ammmae0x/asyncvet",
                        "rules": rules_payload,
                    }
                },
                "results": results_payload,
            }
        ],
    }
    return json.dumps(sarif, indent=2)


def _escape_github_data(value: str) -> str:
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_github_prop(value: str) -> str:
    return _escape_github_data(value).replace(":", "%3A").replace(",", "%2C")


def format_github(report: AnalysisReport, diagnostics: tuple[Diagnostic, ...]) -> str:
    """Format diagnostics as GitHub Actions workflow annotation commands."""
    lines: list[str] = []
    for diag in diagnostics:
        level = (
            "error"
            if diag.severity is Severity.ERROR
            else ("warning" if diag.severity is Severity.WARNING else "notice")
        )
        rel = _escape_github_prop(diag.location.as_posix_rel(report.root))
        title = _escape_github_prop(f"{diag.rule_id} ({diag.rule_name})")
        msg = _escape_github_data(
            f"{diag.message} {diag.suggestion}" if diag.suggestion else diag.message
        )
        lines.append(
            f"::{level} file={rel},line={diag.location.line},"
            f"col={diag.location.col},title={title}::{msg}"
        )
    return "\n".join(lines)
