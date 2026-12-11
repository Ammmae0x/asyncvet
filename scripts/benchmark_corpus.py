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


def _discover_default_corpus(corpus_dir: Path | None = None) -> list[tuple[str, Path, Path]]:
    corpus_root = (
        corpus_dir
        if corpus_dir is not None
        else Path(tempfile.gettempdir()) / "asyncvet-corpus-v060"
    )
    mcp_root = corpus_root / "mcp-python-sdk"
    pydantic_root = corpus_root / "pydantic-ai"
    pydantic_pkg = (
        pydantic_root / "pydantic_ai_slim" / "pydantic_ai"
        if (pydantic_root / "pydantic_ai_slim" / "pydantic_ai").is_dir()
        else pydantic_root / "pydantic_ai"
    )
    candidates = [
        ("starlette (pkg)", corpus_root / "starlette" / "starlette", corpus_root / "starlette"),
        ("httpx (pkg)", corpus_root / "httpx" / "httpx", corpus_root / "httpx"),
        ("aiosqlite (pkg)", corpus_root / "aiosqlite" / "aiosqlite", corpus_root / "aiosqlite"),
        ("aiosqlite (all)", corpus_root / "aiosqlite", corpus_root / "aiosqlite"),
        ("mcp-python-sdk (src)", mcp_root / "src", mcp_root),
        (
            "mcp-python-sdk (test_runner)",
            mcp_root / "tests" / "server" / "test_runner.py",
            mcp_root,
        ),
        ("fastapi (pkg)", corpus_root / "fastapi" / "fastapi", corpus_root / "fastapi"),
        ("uvicorn (pkg)", corpus_root / "uvicorn" / "uvicorn", corpus_root / "uvicorn"),
        ("aiohttp (pkg)", corpus_root / "aiohttp" / "aiohttp", corpus_root / "aiohttp"),
        ("anyio (pkg)", corpus_root / "anyio" / "src" / "anyio", corpus_root / "anyio"),
        ("litestar (pkg)", corpus_root / "litestar" / "litestar", corpus_root / "litestar"),
        ("pydantic-ai (pkg)", pydantic_pkg, pydantic_root),
        ("textual (pkg)", corpus_root / "textual" / "src" / "textual", corpus_root / "textual"),
        ("strawberry (pkg)", corpus_root / "strawberry" / "strawberry", corpus_root / "strawberry"),
        ("asyncpg (pkg)", corpus_root / "asyncpg" / "asyncpg", corpus_root / "asyncpg"),
        (
            "websockets (pkg)",
            corpus_root / "websockets" / "src" / "websockets",
            corpus_root / "websockets",
        ),
        (
            "redis-py (asyncio)",
            corpus_root / "redis-py" / "redis" / "asyncio",
            corpus_root / "redis-py",
        ),
        (
            "sqlalchemy (ext.asyncio)",
            corpus_root / "sqlalchemy" / "lib" / "sqlalchemy" / "ext" / "asyncio",
            corpus_root / "sqlalchemy",
        ),
        ("tornado (pkg)", corpus_root / "tornado" / "tornado", corpus_root / "tornado"),
        ("channels (pkg)", corpus_root / "channels" / "channels", corpus_root / "channels"),
        (
            "python-telegram-bot (pkg)",
            corpus_root / "python-telegram-bot" / "src" / "telegram"
            if (corpus_root / "python-telegram-bot" / "src" / "telegram").is_dir()
            else corpus_root / "python-telegram-bot" / "telegram",
            corpus_root / "python-telegram-bot",
        ),
        ("databases (pkg)", corpus_root / "databases" / "databases", corpus_root / "databases"),
    ]
    return [(label, t, r) for label, t, r in candidates if t.exists()]


def _diag_signature(root: Path, report: Any) -> list[tuple[str, str, str, int, str, str]]:
    return [
        (
            d.rule_id,
            d.severity.value,
            d.location.as_posix_rel(root),
            d.location.line,
            d.symbol,
            d.message,
        )
        for d in report.diagnostics
    ]


def benchmark_target(
    label: str,
    target: Path,
    root: Path,
    *,
    repeats: int = 3,
    include_parallel: bool = True,
) -> dict[str, Any]:
    """Run cold (`jobs=1`), parallel (`jobs='auto'`), and warm `analyze_paths` with parity."""
    cold_timings_ms: list[float] = []
    last_report = None
    cold_cfg = AsyncVetConfig(use_cache=False, jobs=1)

    for _ in range(repeats):
        t0 = time.perf_counter()
        report = analyze_paths([target], config=cold_cfg, root=root)
        cold_timings_ms.append((time.perf_counter() - t0) * 1000.0)
        last_report = report

    parallel_timings_ms: list[float] = []
    parallel_report = None
    if include_parallel:
        par_cfg = AsyncVetConfig(use_cache=False, jobs="auto")
        for _ in range(repeats):
            t0 = time.perf_counter()
            parallel_report = analyze_paths([target], config=par_cfg, root=root)
            parallel_timings_ms.append((time.perf_counter() - t0) * 1000.0)

    warm_timings_ms: list[float] = []
    warm_report = None
    with tempfile.TemporaryDirectory(prefix="asyncvet_bench_cache_") as cache_tmp:
        warm_cfg = AsyncVetConfig(use_cache=True, cache_dir=cache_tmp, jobs=1)
        # Prime the incremental JSON cache once before timed warm runs.
        warm_report = analyze_paths([target], config=warm_cfg, root=root)
        for _ in range(repeats):
            t0 = time.perf_counter()
            warm_report = analyze_paths([target], config=warm_cfg, root=root)
            warm_timings_ms.append((time.perf_counter() - t0) * 1000.0)

    tracemalloc.start()
    try:
        mem_report = analyze_paths([target], config=cold_cfg, root=root)
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    peak_mib = peak_bytes / (1024 * 1024)
    if last_report is None:
        last_report = mem_report
    assert warm_report is not None
    cold_sig = _diag_signature(root, last_report)
    warm_sig = _diag_signature(root, warm_report)
    if cold_sig != warm_sig:
        msg = f"Cache parity mismatch on {label}: cold={len(cold_sig)} vs warm={len(warm_sig)}"
        raise AssertionError(msg)

    parallel_parity = True
    if parallel_report is not None:
        par_sig = _diag_signature(root, parallel_report)
        if cold_sig != par_sig:
            msg = (
                f"Parallel parity mismatch on {label}: "
                f"jobs=1({len(cold_sig)}) vs jobs=auto({len(par_sig)})"
            )
            raise AssertionError(msg)

    cold_median_ms = statistics.median(cold_timings_ms)
    parallel_median_ms = (
        statistics.median(parallel_timings_ms) if parallel_timings_ms else cold_median_ms
    )
    warm_median_ms = statistics.median(warm_timings_ms)
    parallel_speedup = (
        round(cold_median_ms / parallel_median_ms, 2) if parallel_median_ms > 0 else 0.0
    )
    cache_speedup = round(cold_median_ms / warm_median_ms, 2) if warm_median_ms > 0 else 0.0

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
                "symbol": d.symbol,
                "message": d.message,
            }
        )

    files_per_sec = (
        (last_report.files_scanned / (cold_median_ms / 1000.0)) if cold_median_ms else 0.0
    )
    return {
        "label": label,
        "files_scanned": last_report.files_scanned,
        "functions_indexed": last_report.functions_indexed,
        "parse_errors": len(last_report.parse_errors),
        "cold_median_ms": round(cold_median_ms, 2),
        "parallel_median_ms": round(parallel_median_ms, 2),
        "parallel_speedup": parallel_speedup,
        "parallel_parity": parallel_parity,
        "warm_median_ms": round(warm_median_ms, 2),
        "cache_speedup": cache_speedup,
        "cache_parity": True,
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
        help="Target directory to benchmark (defaults to TEMP/asyncvet-corpus-v060 or repo).",
    )
    parser.add_argument(
        "--corpus-dir",
        type=Path,
        default=None,
        help="Directory holding shallow clones of the 20 validation repositories.",
    )
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--no-parallel", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    entries: list[tuple[str, Path, Path]]
    if args.path:
        entries = [(p.name, p.resolve(), p.resolve()) for p in args.path if p.exists()]
    else:
        entries = _discover_default_corpus(args.corpus_dir)
        if not entries:
            repo_root = Path(__file__).resolve().parent.parent
            entries = [("asyncvet (self)", repo_root, repo_root)]

    results = [
        benchmark_target(
            lbl,
            t,
            r,
            repeats=args.repeats,
            include_parallel=not args.no_parallel,
        )
        for lbl, t, r in entries
    ]
    if args.json:
        print(json.dumps(results, indent=2))
        return 0

    for res in results:
        print(
            f"{res['label']}: {res['files_scanned']} files, {res['functions_indexed']} funcs | "
            f"cold={res['cold_median_ms']}ms par={res['parallel_median_ms']}ms "
            f"({res['parallel_speedup']}x) warm={res['warm_median_ms']}ms "
            f"({res['cache_speedup']}x, {res['files_per_sec']} files/s) | "
            f"peak={res['peak_memory_mib']}MiB | diags={res['diagnostics_count']} {res['by_rule']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
