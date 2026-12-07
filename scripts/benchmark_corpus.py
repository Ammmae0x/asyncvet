"""Reproducible benchmark & corpus validation script for `asyncvet`."""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import Any

from asyncvet.analyzer import analyze_paths
from asyncvet.config import AsyncVetConfig


def _discover_default_corpus() -> list[tuple[str, Path, Path]]:
    corpus_root = Path(tempfile.gettempdir()) / "asyncvet-corpus"
    mcp_root = corpus_root / "mcp-python-sdk"
    candidates = [
        ("starlette (pkg)", corpus_root / "starlette" / "starlette", corpus_root / "starlette"),
        ("starlette (all)", corpus_root / "starlette", corpus_root / "starlette"),
        ("httpx (pkg)", corpus_root / "httpx" / "httpx", corpus_root / "httpx"),
        ("httpx (all)", corpus_root / "httpx", corpus_root / "httpx"),
        ("aiosqlite (all)", corpus_root / "aiosqlite", corpus_root / "aiosqlite"),
        ("mcp-python-sdk (src)", mcp_root / "src", mcp_root),
        ("mcp-python-sdk (all)", mcp_root, mcp_root),
    ]
    return [(label, t, r) for label, t, r in candidates if t.exists()]


def benchmark_target(
    label: str,
    target: Path,
    root: Path,
    *,
    repeats: int = 3,
) -> dict[str, Any]:
    """Run `analyze_paths` *repeats* times for wall-clock latency, plus one memory pass."""
    timings_ms: list[float] = []
    last_report = None

    for _ in range(repeats):
        t0 = time.perf_counter()
        report = analyze_paths([target], config=AsyncVetConfig(), root=root)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        timings_ms.append(elapsed_ms)
        last_report = report

    tracemalloc.start()
    try:
        mem_report = analyze_paths([target], config=AsyncVetConfig(), root=root)
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    peak_mib = peak_bytes / (1024 * 1024)
    if last_report is None:
        last_report = mem_report
    median_ms = statistics.median(timings_ms)
    by_rule: dict[str, int] = {}
    sample_diagnostics: list[dict[str, Any]] = []
    for d in last_report.diagnostics:
        by_rule[d.rule_id] = by_rule.get(d.rule_id, 0) + 1
        sample_diagnostics.append(
            {
                "rule_id": d.rule_id,
                "severity": d.severity.value,
                "file": d.location.as_posix_rel(root),
                "line": d.location.line,
                "message": d.message,
            }
        )

    files_per_sec = (last_report.files_scanned / (median_ms / 1000.0)) if median_ms > 0 else 0.0
    return {
        "label": label,
        "files_scanned": last_report.files_scanned,
        "functions_indexed": last_report.functions_indexed,
        "parse_errors": len(last_report.parse_errors),
        "median_ms": round(median_ms, 2),
        "files_per_sec": round(files_per_sec, 1),
        "peak_memory_mib": round(peak_mib, 2),
        "diagnostics_count": len(last_report.diagnostics),
        "by_rule": by_rule,
        "diagnostics": sample_diagnostics,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark asyncvet on local repositories.")
    parser.add_argument(
        "--path",
        type=Path,
        action="append",
        default=None,
        help="Target directory to benchmark (defaults to TEMP/asyncvet-corpus or current repo).",
    )
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    entries: list[tuple[str, Path, Path]]
    if args.path:
        entries = [(p.name, p.resolve(), p.resolve()) for p in args.path if p.exists()]
    else:
        entries = _discover_default_corpus()
        if not entries:
            repo_root = Path(__file__).resolve().parent.parent
            entries = [("asyncvet (self)", repo_root, repo_root)]

    results = [benchmark_target(lbl, t, r, repeats=args.repeats) for lbl, t, r in entries]
    if args.json:
        print(json.dumps(results, indent=2))
        return 0

    for res in results:
        print(
            f"{res['label']}: {res['files_scanned']} files, {res['functions_indexed']} funcs | "
            f"median={res['median_ms']}ms ({res['files_per_sec']} files/s) | "
            f"peak={res['peak_memory_mib']}MiB | diags={res['diagnostics_count']} {res['by_rule']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
