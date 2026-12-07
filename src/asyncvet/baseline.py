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
    entries: list[dict[str, str | None]] = []

    for diag in sorted(diagnostics, key=lambda d: d.sort_key()):
        if not diag.fingerprint or diag.fingerprint in seen:
            continue
        seen.add(diag.fingerprint)
        entries.append(
            {
                "fingerprint": diag.fingerprint,
                "rule_id": diag.rule_id,
                "file": diag.location.as_posix_rel(root),
                "symbol": diag.symbol,
            }
        )

    entries.sort(
        key=lambda item: (item["file"] or "", item["rule_id"] or "", item["fingerprint"] or "")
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


def filter_by_baseline(
    diagnostics: Sequence[Diagnostic],
    baseline_fingerprints: frozenset[str],
) -> tuple[Diagnostic, ...]:
    """Return diagnostics not present in *baseline_fingerprints*."""
    return tuple(d for d in diagnostics if d.fingerprint not in baseline_fingerprints)
