"""Subprocess execution harness for `asyncvet trace`."""

from __future__ import annotations

import asyncio
import json
import os
import runpy
import sys
import traceback
from pathlib import Path
from typing import Any

from asyncvet.profiler import EventLoopTracer


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if len(raw_args) < 4:
        print(
            "usage: _trace_runner <report_json> <threshold_ms> "
            "<sample_interval_ms> <mode> <target> [args...]",
            file=sys.stderr,
        )
        return 2

    report_path = Path(raw_args[0])
    threshold_ms = float(raw_args[1])
    sample_interval_ms = float(raw_args[2])
    mode = raw_args[3]
    rest = raw_args[4:]
    if not rest:
        print("error: missing target script or module", file=sys.stderr)
        return 2

    target = rest[0]
    target_args = rest[1:]
    tracer = EventLoopTracer(
        threshold_ms=threshold_ms,
        sample_interval_ms=sample_interval_ms,
    )

    orig_base_run = asyncio.BaseEventLoop.run_until_complete
    active_depth = 0

    def _wrapped_base_run(self_loop: asyncio.BaseEventLoop, future: Any) -> Any:
        nonlocal active_depth
        if active_depth == 0:
            tracer.start(self_loop, reset=False)
        active_depth += 1
        try:
            return orig_base_run(self_loop, future)
        finally:
            active_depth -= 1
            if active_depth == 0:
                tracer.stop()

    asyncio.BaseEventLoop.run_until_complete = _wrapped_base_run  # type: ignore[method-assign, assignment]
    saved_argv = list(sys.argv)
    saved_sys_path = list(sys.path)
    exit_code = 0
    try:
        try:
            if mode == "module":
                cwd = os.getcwd()
                if not sys.path or sys.path[0] != cwd:
                    sys.path.insert(0, cwd)
                sys.argv = [target, *target_args]
                runpy.run_module(target, run_name="__main__", alter_sys=True)
            else:
                target_path = Path(target).resolve()
                sys_dir = str(target_path.parent)
                if sys.path:
                    sys.path[0] = sys_dir
                else:
                    sys.path.insert(0, sys_dir)
                sys.argv = [target, *target_args]
                runpy.run_path(str(target_path), run_name="__main__")
        except SystemExit as exc:
            if isinstance(exc.code, int):
                exit_code = exc.code
            elif exc.code is not None:
                print(exc.code, file=sys.stderr)
                exit_code = 1
        except Exception:
            traceback.print_exc()
            exit_code = 1
    finally:
        sys.argv = saved_argv
        sys.path[:] = saved_sys_path
        asyncio.BaseEventLoop.run_until_complete = orig_base_run  # type: ignore[method-assign]
        tracer.stop()
        report_path.write_text(json.dumps(tracer.report.to_dict()), encoding="utf-8")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
