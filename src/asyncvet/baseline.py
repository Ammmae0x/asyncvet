"""Baseline serialization and debt-filtering helpers."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from asyncvet.models import Diagnostic


@dataclass(frozen=True, slots=True)
class BaselineEntry:
    """One recorded diagnostic entry inside a baseline file."""

    fingerprint: str
    rule_id: str
    file: str
    symbol: str | None
    enclosing_qualname: str = ""
    occurrence_index: int = 0


@dataclass(frozen=True, slots=True)
class BaselineFilterResult:
    """Result of applying a baseline filter, including suppressed and resolved counts."""

    remaining: tuple[Diagnostic, ...]
    suppressed_count: int
    resolved_count: int


class BaselineError(ValueError):
    """Raised when a baseline file cannot be read or parsed."""


def write_baseline(
    path: Path,
    diagnostics: Sequence[Diagnostic],
    *,
    root: Path,
) -> int:
    """Write a deterministic JSON baseline file for *diagnostics* and return entry count."""
    seen: set[str] = set()
    entries: list[dict[str, str | int | None]] = []

    for diag in sorted(diagnostics, key=lambda d: d.sort_key()):
        if not diag.fingerprint or diag.fingerprint in seen:
            continue
        seen.add(diag.fingerprint)
        entries.append(
            {
                "fingerprint": diag.fingerprint,
                "rule_id": diag.rule_id,
                "file": diag.location.as_posix_rel(root),
                "enclosing_qualname": diag.enclosing_qualname,
                "symbol": diag.symbol,
                "occurrence_index": diag.occurrence_index,
            }
        )

    entries.sort(
        key=lambda item: (
            str(item["file"] or ""),
            str(item["rule_id"] or ""),
            str(item["enclosing_qualname"] or ""),
            int(item["occurrence_index"] or 0),
            str(item["fingerprint"] or ""),
        )
    )
    payload = {
        "schema_version": "1.0",
        "entries": entries,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return len(entries)


def load_baseline(path: Path) -> frozenset[str]:
    """Load baseline fingerprints from *path*."""
    if not path.is_file():
        raise BaselineError(f"Baseline file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BaselineError(f"Failed to parse baseline {path}: {exc}") from exc

    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise BaselineError(f"Invalid baseline schema in {path}.")

    fingerprints: set[str] = set()
    for entry in data["entries"]:
        if isinstance(entry, dict) and isinstance(entry.get("fingerprint"), str):
            fingerprints.add(entry["fingerprint"])
    return frozenset(fingerprints)


def filter_by_baseline_detailed(
    diagnostics: Sequence[Diagnostic],
    baseline_fingerprints: frozenset[str],
) -> BaselineFilterResult:
    """Filter *diagnostics* against *baseline_fingerprints* and count suppressed/resolved items."""
    remaining: list[Diagnostic] = []
    matched_fps: set[str] = set()
    suppressed = 0
    for diag in diagnostics:
        if diag.fingerprint in baseline_fingerprints:
            suppressed += 1
            matched_fps.add(diag.fingerprint)
        else:
            remaining.append(diag)
    resolved = max(0, len(baseline_fingerprints) - len(matched_fps))
    return BaselineFilterResult(
        remaining=tuple(remaining),
        suppressed_count=suppressed,
        resolved_count=resolved,
    )


def filter_by_baseline(
    diagnostics: Sequence[Diagnostic],
    baseline_fingerprints: frozenset[str],
) -> tuple[Diagnostic, ...]:
    """Return diagnostics not present in *baseline_fingerprints*."""
    return filter_by_baseline_detailed(diagnostics, baseline_fingerprints).remaining
