"""Core data models for static diagnostics, call chains, and analysis reports."""

from __future__ import annotations

import contextlib
import hashlib
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any


class Severity(StrEnum):
    """Severity levels ordered from lowest to highest impact."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"

    @property
    def rank(self) -> int:
        """Return a numeric rank suitable for threshold comparisons."""
        return _SEVERITY_RANK[self]

    def sarif_level(self) -> str:
        """Map severity to a SARIF 2.1.0 defaultConfiguration level."""
        if self is Severity.ERROR:
            return "error"
        if self is Severity.WARNING:
            return "warning"
        return "note"


_SEVERITY_RANK: dict[Severity, int] = {
    Severity.INFO: 1,
    Severity.WARNING: 2,
    Severity.ERROR: 3,
}


class Category(StrEnum):
    """High-level diagnostic category."""

    BLOCKING_IO = "blocking-io"
    CONCURRENCY = "concurrency"
    CANCELLATION = "cancellation"
    TASK_LIFECYCLE = "task-lifecycle"
    EVENT_LOOP = "event-loop"


@dataclass(frozen=True, slots=True)
class Location:
    """Source code location for a diagnostic or call hop."""

    file: Path
    line: int
    col: int
    end_line: int | None = None
    end_col: int | None = None

    def as_posix_rel(self, root: Path | None = None) -> str:
        """Return a normalized POSIX relative path string when possible."""
        target = self.file
        if root is not None:
            with contextlib.suppress(ValueError):
                target = target.resolve().relative_to(root.resolve())
        return target.as_posix()


@dataclass(frozen=True, slots=True)
class CallHop:
    """One step in an inter-procedural call chain."""

    symbol: str
    kind: str  # "async" | "sync" | "blocking"
    location: Location
    expression: str


@dataclass(frozen=True, slots=True)
class RuleSpec:
    """Metadata and documentation for an asyncvet static rule."""

    id: str
    name: str
    severity: Severity
    category: Category
    summary: str
    explanation: str
    bad_example: str
    good_example: str


@dataclass(frozen=True, slots=True)
class RawIntraDiagnostic:
    """Unfiltered intra-procedural diagnostic cached independently of rule filters."""

    rule_id: str
    line: int
    col: int
    end_line: int | None
    end_col: int | None
    message: str
    symbol: str | None
    suggestion: str | None
    expression: str
    enclosing_qualname: str
    noreturn_call_groups: tuple[tuple[str, ...], ...] = ()


@dataclass(frozen=True, slots=True)
class Diagnostic:
    """A single static analysis finding."""

    rule_id: str
    rule_name: str
    message: str
    severity: Severity
    category: Category
    location: Location
    symbol: str | None = None
    suggestion: str | None = None
    call_chain: tuple[CallHop, ...] = ()
    fingerprint: str = ""
    enclosing_qualname: str = ""
    occurrence_index: int = 0

    def sort_key(self) -> tuple[str, int, int, str]:
        """Return a deterministic sorting key."""
        return (
            self.location.file.as_posix(),
            self.location.line,
            self.location.col,
            self.rule_id,
        )


@dataclass(frozen=True, slots=True)
class AnalysisReport:
    """Complete result of analyzing one or more Python targets."""

    diagnostics: tuple[Diagnostic, ...] = ()
    files_scanned: int = 0
    functions_indexed: int = 0
    parse_errors: tuple[tuple[Path, str], ...] = ()
    duration_ms: float = 0.0
    root: Path = field(default_factory=Path.cwd)
    _index: Any = field(default=None, repr=False, compare=False)

    def filtered_by_severity(self, min_severity: Severity) -> tuple[Diagnostic, ...]:
        """Return diagnostics whose severity meets or exceeds *min_severity*."""
        threshold = min_severity.rank
        return tuple(d for d in self.diagnostics if d.severity.rank >= threshold)

    def counts_by_severity(self) -> dict[str, int]:
        """Return counts keyed by severity name."""
        counts = {s.value: 0 for s in Severity}
        for diag in self.diagnostics:
            counts[diag.severity.value] += 1
        return counts


def compute_fingerprint(
    rel_posix_path: str,
    rule_id: str,
    symbol: str | None,
    expression: str,
    *,
    enclosing_qualname: str = "",
    occurrence_index: int = 0,
) -> str:
    """Compute a stable, line-number-tolerant SHA-256 fingerprint for baselines."""
    parts = [
        rel_posix_path.replace("\\", "/"),
        rule_id,
        symbol or "",
        " ".join(expression.split()),
    ]
    if enclosing_qualname or occurrence_index > 0:
        parts.append(enclosing_qualname)
        parts.append(str(occurrence_index))
    payload = "|".join(parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]
