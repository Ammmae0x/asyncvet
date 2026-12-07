"""Safe, deterministic JSON per-file index and AST diagnostic cache."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

CACHE_SCHEMA_VERSION = "2.1"


def compute_source_sha256(data: bytes) -> str:
    """Return hex SHA-256 digest for raw source bytes."""
    return hashlib.sha256(data).hexdigest()


def make_cache_config_key(
    *,
    tool_version: str,
    extra_offloads: tuple[str, ...],
) -> str:
    """Compute a deterministic cache invalidation key covering version, Python, and offloads."""
    py_minor = f"{sys.version_info.major}.{sys.version_info.minor}"
    payload = json.dumps(
        {
            "schema": CACHE_SCHEMA_VERSION,
            "version": tool_version,
            "python": py_minor,
            "offloads": sorted(extra_offloads),
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def cache_entry_path(cache_root: Path, rel_posix: str) -> Path:
    """Map a relative POSIX path to a deterministic cache JSON file inside *cache_root*."""
    digest = hashlib.sha256(rel_posix.encode("utf-8")).hexdigest()[:24]
    return cache_root / f"{digest}.json"


def load_cached_payload(
    cache_root: Path,
    rel_posix: str,
    file_sha256: str,
    config_key: str,
) -> dict[str, Any] | None:
    """Return validated JSON payload for *rel_posix* or `None` on miss/corruption."""
    entry = cache_entry_path(cache_root, rel_posix)
    try:
        if not entry.is_file():
            return None
        data = json.loads(entry.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if (
        data.get("schema_version") != CACHE_SCHEMA_VERSION
        or data.get("rel_posix") != rel_posix
        or data.get("file_sha256") != file_sha256
        or data.get("config_key") != config_key
    ):
        return None
    module_data = data.get("module")
    if not isinstance(module_data, dict):
        return None
    return data


def write_cached_payload(
    cache_root: Path,
    rel_posix: str,
    payload: dict[str, Any],
) -> None:
    """Atomically write *payload* as UTF-8 JSON inside *cache_root*."""
    target = cache_entry_path(cache_root, rel_posix)
    tmp_path: Path | None = None
    try:
        cache_root.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(payload, separators=(",", ":"))
        fd, tmp_name = tempfile.mkstemp(
            prefix=".tmp-",
            suffix=".json",
            dir=str(cache_root),
        )
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(serialized)
        os.replace(tmp_path, target)
    except OSError:
        if tmp_path is not None and tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()
