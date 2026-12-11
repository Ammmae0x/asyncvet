"""Inline-suppression debt tracking and CI governance gates."""

from __future__ import annotations

import io
import json
import re
import tokenize
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from asyncvet.analyzer import analyze_paths
from asyncvet.config import AsyncVetConfig
from asyncvet.models import AnalysisReport

_IGNORE_RE = re.compile(r"asyncvet:\s*ignore\b(?:\s*\[([^\]]*)\])?")
_RULE_ID_RE = re.compile(r"AV\d{3}")
_REASON_MARKERS = ("--", ":")


@dataclass(frozen=True, slots=True)
class Suppression:
    """One inline `# asyncvet: ignore` directive."""

    file: str
    line: int
    rules: tuple[str, ...]
    used: bool
    has_reason: bool
    text: str


@dataclass(frozen=True, slots=True)
class SuppressionAuditReport:
    """Aggregate suppression debt for a project."""

    suppressions: tuple[Suppression, ...] = ()
    per_rule: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        """Return the total number of suppression directives."""
        return len(self.suppressions)

    @property
    def used(self) -> int:
        """Return the number of suppressions that hid at least one diagnostic."""
        return sum(1 for s in self.suppressions if s.used)

    @property
    def unused(self) -> int:
        """Return the number of stale suppressions."""
        return sum(1 for s in self.suppressions if not s.used)

    @property
    def unexplained(self) -> int:
        """Return the number of suppressions without an inline rationale."""
        return sum(1 for s in self.suppressions if not s.has_reason)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation."""
        return {
            "schema_version": "1.0",
            "total": self.total,
            "used": self.used,
            "unused": self.unused,
            "unexplained": self.unexplained,
            "per_rule": dict(sorted(self.per_rule.items())),
            "suppressions": [
                {
                    "file": s.file,
                    "line": s.line,
                    "rules": list(s.rules),
                    "used": s.used,
                    "has_reason": s.has_reason,
                    "text": s.text,
                }
                for s in self.suppressions
            ],
        }


def _parse_comment(comment: str) -> tuple[tuple[str, ...], bool] | None:
    match = _IGNORE_RE.search(comment)
    if match is None:
        return None
    bracket = match.group(1)
    if bracket is None:
        rules: tuple[str, ...] = ("*",)
    else:
        found = tuple(sorted({rid.upper() for rid in _RULE_ID_RE.findall(bracket)}))
        rules = found or ("*",)
    rest = comment[match.end() :].strip()
    has_reason = bool(rest) and rest.startswith(_REASON_MARKERS) and bool(rest.strip("-: "))
    return rules, has_reason


def _scan_source(source: str) -> list[tuple[int, tuple[str, ...], bool, str]]:
    out: list[tuple[int, tuple[str, ...], bool, str]] = []
    if "asyncvet" not in source:
        return out
    try:
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        for tok in tokens:
            if tok.type != tokenize.COMMENT:
                continue
            parsed = _parse_comment(tok.string)
            if parsed is None:
                continue
            rules, has_reason = parsed
            out.append((tok.start[0], rules, has_reason, tok.string.strip()))
    except (tokenize.TokenError, IndentationError):
        return out
    return out


def collect_suppressions(
    targets: Sequence[Path],
    *,
    config: AsyncVetConfig | None = None,
    root: Path | None = None,
    jobs: int | str | None = None,
    report: AnalysisReport | None = None,
) -> SuppressionAuditReport:
    """Collect every inline suppression and mark stale ones with the real engine."""
    base_config = config if config is not None else AsyncVetConfig()
    gate_config = replace(base_config, warn_unused_ignores=True)
    if report is None or not base_config.warn_unused_ignores:
        report = analyze_paths(targets, config=gate_config, root=root, jobs=jobs)
    index = report._index
    if index is None:
        return SuppressionAuditReport()

    stale: set[tuple[str, int, str]] = set()
    for diag in report.diagnostics:
        if diag.rule_id != "unused-ignore":
            continue
        try:
            rel = diag.location.file.resolve().relative_to(report.root.resolve()).as_posix()
        except ValueError:
            rel = diag.location.file.as_posix()
        stale.add((rel, diag.location.line, diag.symbol or "*"))

    items: list[Suppression] = []
    per_rule: dict[str, int] = defaultdict(int)
    for mod in index.modules.values():
        source = mod.source
        if not source:
            try:
                source = mod.file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
        for line, rules, has_reason, text in _scan_source(source):
            used = not any((mod.rel_posix, line, rule) in stale for rule in rules)
            items.append(
                Suppression(
                    file=mod.rel_posix,
                    line=line,
                    rules=rules,
                    used=used,
                    has_reason=has_reason,
                    text=text,
                )
            )
            for rule in rules:
                per_rule[rule] += 1
    items.sort(key=lambda s: (s.file, s.line, s.rules))
    return SuppressionAuditReport(suppressions=tuple(items), per_rule=dict(per_rule))


# ---------------------------------------------------------------------------
# Formatters
# ---------------------------------------------------------------------------


def format_suppressions_text(report: SuppressionAuditReport) -> str:
    """Render a compact human-readable suppression summary."""
    lines = [
        f"Suppressions: {report.total} total, {report.used} used, "
        f"{report.unused} unused, {report.unexplained} unexplained",
    ]
    if report.per_rule:
        lines.append("Per rule:")
        for rule, count in sorted(report.per_rule.items()):
            lines.append(f"  {rule}: {count}")
    for item in report.suppressions:
        flags = []
        if not item.used:
            flags.append("unused")
        if not item.has_reason:
            flags.append("no-reason")
        suffix = f"  [{', '.join(flags)}]" if flags else ""
        lines.append(f"  {item.file}:{item.line} {','.join(item.rules)}{suffix}")
    return "\n".join(lines)


def format_suppressions_json(report: SuppressionAuditReport) -> str:
    """Render the suppression audit as JSON."""
    return json.dumps(report.to_dict(), indent=2)


def format_suppressions_markdown(report: SuppressionAuditReport) -> str:
    """Render the suppression audit as a Markdown table."""
    lines = [
        "# Suppression Debt",
        "",
        f"**Total:** {report.total} | **Used:** {report.used} | "
        f"**Unused:** {report.unused} | **Unexplained:** {report.unexplained}",
        "",
        "| File | Line | Rules | Used | Reason |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in report.suppressions:
        lines.append(
            f"| `{item.file}` | {item.line} | `{','.join(item.rules)}` | "
            f"{'yes' if item.used else 'no'} | {'yes' if item.has_reason else 'no'} |"
        )
    if not report.suppressions:
        lines.append("| — | — | — | — | — |")
    return "\n".join(lines)


def format_suppressions(report: SuppressionAuditReport, fmt: str) -> str:
    """Render *report* in `text`, `json`, or `markdown` format."""
    if fmt == "json":
        return format_suppressions_json(report)
    if fmt == "markdown":
        return format_suppressions_markdown(report)
    return format_suppressions_text(report)
