"""Output formatters: human-readable text, JSON, SARIF, GitHub, GitLab, Markdown, and HTML."""

from __future__ import annotations

import html
import json
import sys
from pathlib import Path

from asyncvet import __version__
from asyncvet.models import AnalysisReport, Diagnostic, Severity, compute_fingerprint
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


def _gitlab_severity(severity: Severity) -> str:
    if severity is Severity.ERROR:
        return "major"
    if severity is Severity.WARNING:
        return "minor"
    return "info"


def format_gitlab(report: AnalysisReport, diagnostics: tuple[Diagnostic, ...]) -> str:
    """Format diagnostics as a GitLab Code Quality JSON array."""
    entries: list[dict[str, object]] = []
    for diag in diagnostics:
        rel = diag.location.as_posix_rel(report.root).replace("\\", "/")
        fingerprint = diag.fingerprint or compute_fingerprint(
            rel,
            diag.rule_id,
            diag.symbol,
            diag.message,
            enclosing_qualname=diag.enclosing_qualname,
            occurrence_index=diag.occurrence_index,
        )
        description = (
            f"{diag.message} {diag.suggestion}".strip() if diag.suggestion else diag.message
        )
        entries.append(
            {
                "description": description,
                "check_name": f"{diag.rule_id} ({diag.rule_name})",
                "fingerprint": fingerprint,
                "severity": _gitlab_severity(diag.severity),
                "location": {
                    "path": rel,
                    "lines": {"begin": diag.location.line},
                },
            }
        )
    return json.dumps(entries, indent=2)


def _collect_rule_statistics(
    diagnostics: tuple[Diagnostic, ...],
) -> list[dict[str, object]]:
    grouped: dict[tuple[str, str, str], int] = {}
    for diag in diagnostics:
        key = (diag.rule_id, diag.rule_name, diag.severity.value)
        grouped[key] = grouped.get(key, 0) + 1
    rows = [
        {"rule_id": rule_id, "rule_name": rule_name, "severity": severity, "count": count}
        for (rule_id, rule_name, severity), count in sorted(
            grouped.items(), key=lambda item: (-item[1], item[0][0])
        )
    ]
    return rows


def format_statistics(
    report: AnalysisReport,
    diagnostics: tuple[Diagnostic, ...],
    *,
    baseline_suppressed: int | None = None,
    baseline_resolved: int | None = None,
) -> str:
    """Format a sorted per-rule diagnostic frequency summary for terminal display."""
    rows = _collect_rule_statistics(diagnostics)
    lines: list[str] = []
    if not rows:
        lines.append("No diagnostics found.")
    else:
        lines.append(f"{'Rule':<7} {'Severity':<9} {'Count':>5}  Name")
        lines.append(f"{'-' * 7} {'-' * 9} {'-' * 5}  {'-' * 30}")
        for row in rows:
            lines.append(
                f"{row['rule_id']:<7} {row['severity']:<9} {row['count']:>5}  {row['rule_name']}"
            )
    lines.append("")
    lines.append(
        f"Checked {report.files_scanned} file(s), indexed {report.functions_indexed} function(s) "
        f"in {report.duration_ms:.1f}ms: "
        f"{len(diagnostics)} total diagnostic(s) across {len(rows)} rule(s)."
    )
    if baseline_suppressed is not None:
        resolved = baseline_resolved or 0
        lines.append(
            f"Baseline: suppressed {baseline_suppressed} known issue(s), {resolved} resolved."
        )
    return "\n".join(lines)


def format_statistics_json(
    report: AnalysisReport,
    diagnostics: tuple[Diagnostic, ...],
    *,
    baseline_suppressed: int | None = None,
    baseline_resolved: int | None = None,
) -> str:
    """Format sorted per-rule diagnostic frequency statistics as JSON."""
    rows = _collect_rule_statistics(diagnostics)
    summary: dict[str, object] = {
        "files_scanned": report.files_scanned,
        "functions_indexed": report.functions_indexed,
        "duration_ms": round(report.duration_ms, 2),
        "total_diagnostics": len(diagnostics),
        "unique_rules": len(rows),
    }
    if baseline_suppressed is not None:
        summary["baselined_suppressed"] = baseline_suppressed
        summary["baselined_resolved"] = baseline_resolved or 0
    payload = {
        "schema_version": "1.0",
        "tool": {"name": "asyncvet", "version": __version__},
        "summary": summary,
        "statistics": rows,
    }
    return json.dumps(payload, indent=2)


def _md_escape(text: str) -> str:
    cleaned = " ".join(text.replace("\r", " ").replace("\n", " ").split())
    return cleaned.replace("|", "\\|").replace("`", "\\`")


def format_markdown(
    report: AnalysisReport,
    diagnostics: tuple[Diagnostic, ...],
    *,
    baseline_suppressed: int | None = None,
    baseline_resolved: int | None = None,
) -> str:
    """Format diagnostics and executive summary as GitHub-Flavored Markdown."""
    counts = {s.value: 0 for s in Severity}
    for diag in diagnostics:
        counts[diag.severity.value] += 1

    lines: list[str] = [
        f"## asyncvet Audit Report (`v{__version__}`)",
        "",
        "| Files | Functions | Errors | Warnings | Info |",
        "| ---: | ---: | ---: | ---: | ---: |",
        (
            f"| {report.files_scanned} | {report.functions_indexed} | "
            f"{counts['error']} | {counts['warning']} | {counts['info']} |"
        ),
        "",
    ]
    if baseline_suppressed is not None:
        resolved = baseline_resolved or 0
        lines.append(
            f"- **Baseline**: suppressed `{baseline_suppressed}` known issue(s), "
            f"`{resolved}` resolved."
        )
        lines.append("")

    if not diagnostics:
        lines.append("No diagnostics found.")
        return "\n".join(lines)

    rule_rows = _collect_rule_statistics(diagnostics)
    lines.extend(
        [
            "### Rule Breakdown",
            "",
            "| Rule | Name | Severity | Count |",
            "| :--- | :--- | :--- | ---: |",
        ]
    )
    for row in rule_rows:
        lines.append(
            f"| `{row['rule_id']}` | `{_md_escape(str(row['rule_name']))}` | "
            f"`{row['severity']}` | {row['count']} |"
        )

    lines.extend(
        [
            "",
            "### Diagnostics",
            "",
            "| Severity | Rule | Location | Message / Call Chain |",
            "| :--- | :--- | :--- | :--- |",
        ]
    )
    for diag in diagnostics:
        rel = _md_escape(diag.location.as_posix_rel(report.root))
        loc = f"`{rel}:{diag.location.line}:{diag.location.col}`"
        msg = _md_escape(diag.message)
        if diag.call_chain:
            hops = " -> ".join(_md_escape(h.symbol) for h in diag.call_chain)
            msg = f"{msg}<br>Chain: `{hops}`"
        lines.append(f"| `{diag.severity.value}` | `{diag.rule_id}` | {loc} | {msg} |")
    return "\n".join(lines)


def _read_source_context(
    file_path: Path,
    line_no: int,
    cache: dict[Path, list[str] | None],
    *,
    radius: int = 2,
) -> list[tuple[int, str]]:
    if file_path not in cache:
        try:
            cache[file_path] = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            cache[file_path] = None
    file_lines = cache[file_path]
    if not file_lines or line_no < 1 or line_no > len(file_lines):
        return []
    start = max(1, line_no - radius)
    end = min(len(file_lines), line_no + radius)
    return [(idx, file_lines[idx - 1]) for idx in range(start, end + 1)]


def format_html(
    report: AnalysisReport,
    diagnostics: tuple[Diagnostic, ...],
    *,
    baseline_suppressed: int | None = None,
    baseline_resolved: int | None = None,
) -> str:
    """Format diagnostics as a single-file, offline, XSS-hardened HTML5 audit report."""
    counts = {s.value: 0 for s in Severity}
    for diag in diagnostics:
        counts[diag.severity.value] += 1
    rule_rows = _collect_rule_statistics(diagnostics)
    max_rule_count = max((int(r["count"]) for r in rule_rows), default=1)  # type: ignore[call-overload]

    def esc(v: object) -> str:
        return html.escape(str(v), quote=True)

    line_cache: dict[Path, list[str] | None] = {}

    bar_parts: list[str] = []
    filter_pills: list[str] = ['<button class="pill active" data-rule-filter="all">All</button>']
    for row in rule_rows:
        rid = str(row["rule_id"])
        rcnt = int(row["count"])  # type: ignore[call-overload]
        pct = max(4, round((rcnt / max(max_rule_count, 1)) * 100))
        rsev = str(row["severity"])
        bar_parts.append(
            f'<div class="bar-row">'
            f'<span class="bar-label"><code>{esc(rid)}</code> {esc(row["rule_name"])}</span>'
            f'<div class="bar-track"><div class="bar-fill sev-{esc(rsev)}" '
            f'style="width:{pct}%"></div></div>'
            f'<span class="bar-num">{rcnt}</span>'
            f"</div>"
        )
        filter_pills.append(
            f'<button class="pill" data-rule-filter="{esc(rid)}">{esc(rid)} ({rcnt})</button>'
        )

    card_parts: list[str] = []
    for diag in diagnostics:
        rel = diag.location.as_posix_rel(report.root)
        loc_text = f"{rel}:{diag.location.line}:{diag.location.col}"
        sev = diag.severity.value
        search_blob = (
            f"{diag.rule_id} {diag.rule_name} {rel} {diag.message} {diag.symbol or ''}".lower()
        )

        ctx_rows: list[str] = []
        for lnum, ltext in _read_source_context(diag.location.file, diag.location.line, line_cache):
            cls_name = "code-line target" if lnum == diag.location.line else "code-line"
            ctx_rows.append(
                f'<div class="{cls_name}"><span class="lno">{lnum}</span>'
                f"<code>{esc(ltext)}</code></div>"
            )
        snippet_html = (
            f'<details class="snippet"><summary>Source snippet ({esc(loc_text)})</summary>'
            f'<div class="code-box">{"".join(ctx_rows)}</div></details>'
            if ctx_rows
            else ""
        )

        chain_html = ""
        if diag.call_chain:
            hops_html = "".join(
                f'<span class="hop-pill hop-{esc(h.kind)}">'
                f"<b>[{esc(h.kind)}]</b> {esc(h.symbol)} "
                f"({esc(h.location.as_posix_rel(report.root))}:{h.location.line})</span>"
                for h in diag.call_chain
            )
            chain_html = f'<div class="chain">{hops_html}</div>'

        sugg_html = (
            f'<div class="help"><strong>Fix hint:</strong> {esc(diag.suggestion)}</div>'
            if diag.suggestion
            else ""
        )

        card_parts.append(
            f'<article class="diag-card" data-severity="{esc(sev)}" '
            f'data-rule="{esc(diag.rule_id)}" data-search="{esc(search_blob)}">'
            f'<header class="diag-head">'
            f'<span class="badge sev-{esc(sev)}">{esc(sev.upper())}</span>'
            f'<span class="rule-tag">{esc(diag.rule_id)} &middot; {esc(diag.rule_name)}</span>'
            f'<span class="loc">{esc(loc_text)}</span>'
            f"</header>"
            f'<p class="msg">{esc(diag.message)}</p>'
            f"{chain_html}{sugg_html}{snippet_html}"
            f"</article>"
        )

    baseline_html = (
        f'<div class="baseline-note">Baseline: suppressed {baseline_suppressed} known issue(s), '
        f"{baseline_resolved or 0} resolved.</div>"
        if baseline_suppressed is not None
        else ""
    )
    empty_html = '<div class="empty">No diagnostics found. Event loop checks look clean!</div>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>asyncvet Audit Report ({esc(__version__)})</title>
<style>
:root {{
  --bg: #f8fafc; --fg: #0f172a; --muted: #475569; --card: #ffffff;
  --border: #e2e8f0; --code-bg: #f1f5f9; --hit: #fef2f2;
  --err: #dc2626; --warn: #d97706; --info: #2563eb; --accent: #0f766e;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg: #0b1120; --fg: #e2e8f0; --muted: #94a3b8; --card: #111827;
    --border: #1e293b; --code-bg: #0f172a; --hit: #3f1d24;
    --err: #f87171; --warn: #fbbf24; --info: #60a5fa; --accent: #2dd4bf;
  }}
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
  background: var(--bg); color: var(--fg); line-height: 1.5; }}
.wrap {{ max-width: 1100px; margin: 0 auto; padding: 24px 16px 48px; }}
h1 {{ margin: 0 0 4px; font-size: 1.6rem; }}
.sub {{ color: var(--muted); font-size: 0.92rem; margin-bottom: 18px; }}
.kpis {{
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 12px;
  margin-bottom: 20px;
}}
.kpi {{
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px 14px;
}}
.kpi .val {{ font-size: 1.5rem; font-weight: 700; }}
.kpi .lbl {{
  color: var(--muted);
  font-size: 0.8rem;
  text-transform: uppercase;
  letter-spacing: 0.04em;
}}
.panel {{
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px;
  margin-bottom: 18px;
}}
.bar-row {{
  display: grid;
  grid-template-columns: 230px 1fr 44px;
  align-items: center;
  gap: 10px;
  margin: 6px 0;
  font-size: 0.88rem;
}}
.bar-track {{ background: var(--code-bg); border-radius: 6px; height: 10px; overflow: hidden; }}
.bar-fill {{ height: 100%; border-radius: 6px; }}
.bar-fill.sev-error, .badge.sev-error {{ background: var(--err); color: #fff; }}
.bar-fill.sev-warning, .badge.sev-warning {{ background: var(--warn); color: #111; }}
.bar-fill.sev-info, .badge.sev-info {{ background: var(--info); color: #fff; }}
.bar-num {{ text-align: right; font-variant-numeric: tabular-nums; color: var(--muted); }}
.controls {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 16px; }}
.search {{ flex: 1 1 240px; padding: 8px 12px; border-radius: 8px; border: 1px solid var(--border);
  background: var(--card); color: var(--fg); }}
.pill {{ border: 1px solid var(--border); background: var(--card); color: var(--fg);
  padding: 6px 10px; border-radius: 999px; cursor: pointer; font-size: 0.82rem; }}
.pill.active {{
  background: var(--accent);
  color: #042f2e;
  border-color: var(--accent);
  font-weight: 600;
}}
.diag-card {{ background: var(--card); border: 1px solid var(--border); border-radius: 10px;
  padding: 14px 16px; margin-bottom: 12px; }}
.diag-card.hidden {{ display: none; }}
.diag-head {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 6px; }}
.badge {{ padding: 2px 8px; border-radius: 6px; font-size: 0.74rem; font-weight: 700; }}
.rule-tag {{ font-weight: 600; font-size: 0.9rem; }}
.loc {{
  color: var(--muted);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 0.84rem;
  margin-left: auto;
}}
.msg {{ margin: 4px 0 8px; }}
.chain {{ display: flex; flex-wrap: wrap; gap: 6px; margin: 8px 0; }}
.hop-pill {{
  background: var(--code-bg);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 2px 8px;
  font-size: 0.8rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}}
.help {{ font-size: 0.88rem; color: var(--muted); margin-top: 4px; }}
details.snippet summary {{
  cursor: pointer;
  font-size: 0.84rem;
  color: var(--muted);
  margin-top: 6px;
}}
.code-box {{
  background: var(--code-bg);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px;
  margin-top: 6px;
  overflow-x: auto;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 0.82rem;
}}
.code-line {{ white-space: pre; padding: 1px 6px; }}
.code-line.target {{ background: var(--hit); border-left: 3px solid var(--err); }}
.lno {{ display: inline-block; width: 38px; color: var(--muted); user-select: none; }}
.empty, .baseline-note {{
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px;
  margin-bottom: 14px;
}}
</style>
</head>
<body>
<main class="wrap">
  <h1>asyncvet Audit Report</h1>
  <div class="sub">
    v{esc(__version__)} &middot; {report.files_scanned} files scanned &middot;
    {report.functions_indexed} functions indexed &middot; {report.duration_ms:.1f}ms
  </div>
  <section class="kpis">
    <div class="kpi"><div class="val">{report.files_scanned}</div><div class="lbl">Files</div></div>
    <div class="kpi">
      <div class="val">{report.functions_indexed}</div>
      <div class="lbl">Functions</div>
    </div>
    <div class="kpi"><div class="val">{counts["error"]}</div><div class="lbl">Errors</div></div>
    <div class="kpi"><div class="val">{counts["warning"]}</div><div class="lbl">Warnings</div></div>
    <div class="kpi"><div class="val">{counts["info"]}</div><div class="lbl">Info</div></div>
  </section>
  {baseline_html}
  {f'<section class="panel">{"".join(bar_parts)}</section>' if bar_parts else ""}
  <section class="controls">
    <input
      class="search"
      id="searchBox"
      type="search"
      placeholder="Filter by rule, file, symbol, or message..."
    >
    <button class="pill active" data-sev-filter="all">All Severities</button>
    <button class="pill" data-sev-filter="error">Errors</button>
    <button class="pill" data-sev-filter="warning">Warnings</button>
    <button class="pill" data-sev-filter="info">Info</button>
    {"".join(filter_pills)}
  </section>
  <section id="diagList">
    {"".join(card_parts) if card_parts else empty_html}
  </section>
</main>
<script>
(function () {{
  var sevFilter = "all";
  var ruleFilter = "all";
  var query = "";
  var cards = Array.prototype.slice.call(document.querySelectorAll(".diag-card"));
  function applyFilters() {{
    cards.forEach(function (card) {{
      var okSev = sevFilter === "all" || card.dataset.severity === sevFilter;
      var okRule = ruleFilter === "all" || card.dataset.rule === ruleFilter;
      var hay = card.dataset.search || "";
      var okSearch = !query || hay.indexOf(query) !== -1;
      card.classList.toggle("hidden", !(okSev && okRule && okSearch));
    }});
  }}
  document.getElementById("searchBox").addEventListener("input", function (e) {{
    query = (e.target.value || "").trim().toLowerCase();
    applyFilters();
  }});
  document.querySelectorAll("[data-sev-filter]").forEach(function (btn) {{
    btn.addEventListener("click", function () {{
      document.querySelectorAll("[data-sev-filter]").forEach(function (b) {{
        b.classList.remove("active");
      }});
      btn.classList.add("active");
      sevFilter = btn.dataset.sevFilter || "all";
      applyFilters();
    }});
  }});
  document.querySelectorAll("[data-rule-filter]").forEach(function (btn) {{
    btn.addEventListener("click", function () {{
      document.querySelectorAll("[data-rule-filter]").forEach(function (b) {{
        b.classList.remove("active");
      }});
      btn.classList.add("active");
      ruleFilter = btn.dataset.ruleFilter || "all";
      applyFilters();
    }});
  }});
}})();
</script>
</body>
</html>"""
