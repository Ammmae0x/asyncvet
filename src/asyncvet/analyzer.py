"""Main static analysis pipeline running rules `AV001` through `AV013`."""

from __future__ import annotations

import ast
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

from asyncvet.callgraph import (
    find_transitive_blocking_calls,
    is_nested_loop_call,
    resolve_blocking_signature,
    resolve_project_callees,
)
from asyncvet.config import AsyncVetConfig, load_config
from asyncvet.indexer import (
    CallSite,
    FunctionInfo,
    ModuleInfo,
    ProjectIndex,
    discover_python_files,
    expr_to_dotted,
    extract_snippet,
    index_project,
    save_uncached_modules_to_cache,
)
from asyncvet.models import (
    AnalysisReport,
    CallHop,
    Diagnostic,
    Location,
    RawIntraDiagnostic,
    compute_fingerprint,
)
from asyncvet.rules import RULE_MAP
from asyncvet.signatures import BLOCKING_ITERATOR_CALLS, SYNC_LOCK_TYPES


def analyze_paths(
    targets: Sequence[Path],
    *,
    config: AsyncVetConfig | None = None,
    root: Path | None = None,
    source_overrides: dict[Path, str] | None = None,
) -> AnalysisReport:
    """Analyze Python files and directories under *targets* and return `AnalysisReport`."""
    started = time.perf_counter()
    resolved_targets = tuple(t.resolve() for t in targets) if targets else (Path.cwd().resolve(),)

    if root is not None:
        project_root = root.resolve()
    elif len(resolved_targets) == 1:
        first = resolved_targets[0]
        project_root = first.parent if first.is_file() else first
    else:
        project_root = Path.cwd().resolve()

    active_config = config if config is not None else load_config(project_root)
    files = discover_python_files(resolved_targets, project_root, active_config)
    if source_overrides:
        known = {f.resolve() for f in files}
        for override_path in sorted(source_overrides, key=lambda p: p.as_posix()):
            resolved_override = override_path.resolve()
            if resolved_override.suffix != ".py" or resolved_override in known:
                continue
            if not resolved_override.is_relative_to(project_root):
                continue
            rel = resolved_override.relative_to(project_root).as_posix()
            if active_config.is_excluded(rel, resolved_override.name):
                continue
            known.add(resolved_override)
            files.append(override_path)
        files.sort(key=lambda p: p.as_posix())

    index = index_project(
        files,
        project_root,
        active_config,
        source_overrides=source_overrides,
    )

    diagnostics = _run_all_rules(index, active_config)
    diagnostics.sort(key=lambda d: d.sort_key())
    save_uncached_modules_to_cache(index, active_config)

    duration_ms = (time.perf_counter() - started) * 1000.0
    return AnalysisReport(
        diagnostics=tuple(diagnostics),
        files_scanned=index.files_scanned,
        functions_indexed=len(index.functions),
        parse_errors=tuple(index.parse_errors),
        duration_ms=duration_ms,
        root=project_root,
        _index=index,
    )


def _emit(
    diagnostics: list[Diagnostic],
    *,
    rule_id: str,
    mod: ModuleInfo,
    line: int,
    col: int,
    end_line: int | None,
    end_col: int | None,
    message: str,
    symbol: str | None,
    suggestion: str | None,
    expression: str,
    config: AsyncVetConfig,
    call_chain: tuple[CallHop, ...] = (),
    enclosing_qualname: str = "",
    noreturn_call_groups: tuple[tuple[str, ...], ...] = (),
    occ_tracker: dict[tuple[str, str, str, str, str], int] | None = None,
    raw_sink: list[RawIntraDiagnostic] | None = None,
) -> None:
    if raw_sink is not None:
        raw_sink.append(
            RawIntraDiagnostic(
                rule_id=rule_id,
                line=line,
                col=col,
                end_line=end_line,
                end_col=end_col,
                message=message,
                symbol=symbol,
                suggestion=suggestion,
                expression=expression,
                enclosing_qualname=enclosing_qualname,
                noreturn_call_groups=noreturn_call_groups,
            )
        )
        return

    if not config.is_rule_enabled(rule_id, mod.rel_posix):
        return
    if mod.suppressions.is_suppressed(line, rule_id):
        return

    norm_expr = " ".join(expression.split())
    occ_index = 0
    if occ_tracker is not None:
        occ_key = (mod.rel_posix, enclosing_qualname, rule_id, symbol or "", norm_expr)
        occ_index = occ_tracker.get(occ_key, 0)
        occ_tracker[occ_key] = occ_index + 1

    spec = RULE_MAP[rule_id]
    loc = Location(
        file=mod.file,
        line=line,
        col=col,
        end_line=end_line,
        end_col=end_col,
    )
    fingerprint = compute_fingerprint(
        mod.rel_posix,
        rule_id,
        symbol,
        expression,
        enclosing_qualname=enclosing_qualname,
        occurrence_index=occ_index,
    )
    diagnostics.append(
        Diagnostic(
            rule_id=spec.id,
            rule_name=spec.name,
            message=message,
            severity=spec.severity,
            category=spec.category,
            location=loc,
            symbol=symbol,
            suggestion=suggestion,
            call_chain=call_chain,
            fingerprint=fingerprint,
            enclosing_qualname=enclosing_qualname,
            occurrence_index=occ_index,
        )
    )


def analyze_index(
    index: ProjectIndex,
    config: AsyncVetConfig,
    *,
    target_rel_paths: set[str] | None = None,
) -> tuple[Diagnostic, ...]:
    """Run static rules on *index* (optionally scoped to *target_rel_paths*) and return sorted."""
    diagnostics: list[Diagnostic] = []
    extra_blocking = frozenset(config.extra_blocking_calls)
    safe_calls = frozenset(config.safe_calls)
    occ_tracker: dict[tuple[str, str, str, str, str], int] = {}

    for mod in index.modules.values():
        in_scope = target_rel_paths is None or mod.rel_posix in target_rel_paths
        if not in_scope:
            continue
        if mod.cached_intra_diagnostics is None:
            raw_intra: list[RawIntraDiagnostic] = []
            mod_sync_lock_vars = frozenset(
                name for name, typ in mod.module_var_types.items() if typ in SYNC_LOCK_TYPES
            )
            has_import_create_task = any(v == "asyncio.create_task" for v in mod.imports.values())
            has_import_gather = any(v == "asyncio.gather" for v in mod.imports.values())
            for fn in mod.functions:
                if not fn.is_async or fn.node is None:
                    continue
                (
                    scope_nodes,
                    has_gather_hint,
                    has_create_task_hint,
                    has_with,
                    has_async_with,
                    has_try,
                    has_for_or_comp,
                    has_acquire_call,
                    has_sync_lock_ctor,
                ) = _scan_own_scope_summary(
                    fn.node,
                    has_import_create_task=has_import_create_task,
                    has_import_gather=has_import_gather,
                )
                has_limiter = _has_async_limiter_for_fn(mod, fn)
                if not has_limiter and has_gather_hint:
                    _check_unbounded_gather(
                        diagnostics,
                        mod,
                        fn,
                        has_limiter,
                        config,
                        scope_nodes=scope_nodes,
                        occ_tracker=occ_tracker,
                        raw_sink=raw_intra,
                    )
                _check_sync_locks_and_iterators_and_tasks(
                    diagnostics,
                    mod,
                    fn,
                    config,
                    scope_nodes=scope_nodes,
                    mod_sync_lock_vars=mod_sync_lock_vars,
                    has_with=has_with,
                    has_for_or_comp=has_for_or_comp,
                    has_acquire_call=has_acquire_call,
                    has_sync_lock_ctor=has_sync_lock_ctor,
                    has_create_task_hint=has_create_task_hint,
                    occ_tracker=occ_tracker,
                    raw_sink=raw_intra,
                )
                if has_try or has_with or has_async_with:
                    _check_cancellation_and_retries(
                        diagnostics,
                        mod,
                        fn,
                        config,
                        scope_nodes=scope_nodes,
                        occ_tracker=occ_tracker,
                        raw_sink=raw_intra,
                    )
            mod.cached_intra_diagnostics = raw_intra

        for raw in mod.cached_intra_diagnostics:
            if (
                raw.rule_id == "AV007"
                and raw.noreturn_call_groups
                and _all_groups_noreturn(raw.noreturn_call_groups, index)
            ):
                continue
            _emit(
                diagnostics,
                rule_id=raw.rule_id,
                mod=mod,
                line=raw.line,
                col=raw.col,
                end_line=raw.end_line,
                end_col=raw.end_col,
                message=raw.message,
                symbol=raw.symbol,
                suggestion=raw.suggestion,
                expression=raw.expression,
                config=config,
                enclosing_qualname=raw.enclosing_qualname,
                occ_tracker=occ_tracker,
            )

        for fn in mod.functions:
            if not fn.is_async:
                continue
            _check_direct_calls(
                diagnostics,
                mod,
                fn,
                index,
                config,
                extra_blocking=extra_blocking,
                safe_calls=safe_calls,
                occ_tracker=occ_tracker,
            )

    # Inter-procedural rules AV002 & transitive AV004.
    blk_hits, loop_hits = find_transitive_blocking_calls(
        index,
        max_depth=config.max_depth,
        extra_blocking=extra_blocking,
        safe_calls=safe_calls,
        async_rel_filter=target_rel_paths,
    )
    for hit in blk_hits:
        mod = index.modules[hit.async_fn.module_name]
        suggestion = (
            hit.signature.suggestion
            if hit.signature is not None
            else "Offload synchronous work using `await asyncio.to_thread(...)`."
        )
        _emit(
            diagnostics,
            rule_id="AV002",
            mod=mod,
            line=hit.entry_call.line,
            col=hit.entry_call.col,
            end_line=hit.entry_call.end_line,
            end_col=hit.entry_call.end_col,
            message=(
                f"Transitive blocking call `{hit.blocking_name}` reachable from "
                f"`{hit.async_fn.name}` via `{hit.entry_call.callee_raw}`"
            ),
            symbol=hit.blocking_name,
            suggestion=suggestion,
            expression=f"{hit.entry_call.expression}->{hit.blocking_name}",
            config=config,
            call_chain=hit.chain,
            enclosing_qualname=hit.async_fn.qualname,
            occ_tracker=occ_tracker,
        )

    for loop_hit in loop_hits:
        mod = index.modules[loop_hit.async_fn.module_name]
        _emit(
            diagnostics,
            rule_id="AV004",
            mod=mod,
            line=loop_hit.entry_call.line,
            col=loop_hit.entry_call.col,
            end_line=loop_hit.entry_call.end_line,
            end_col=loop_hit.entry_call.end_col,
            message=(
                f"Nested event-loop call `{loop_hit.loop_call_name}` reachable from "
                f"`{loop_hit.async_fn.name}` via `{loop_hit.entry_call.callee_raw}`"
            ),
            symbol=loop_hit.loop_call_name,
            suggestion="Await the underlying coroutine directly instead of starting a new loop.",
            expression=f"{loop_hit.entry_call.expression}->{loop_hit.loop_call_name}",
            config=config,
            call_chain=loop_hit.chain,
            enclosing_qualname=loop_hit.async_fn.qualname,
            occ_tracker=occ_tracker,
        )

    diagnostics.sort(key=lambda d: d.sort_key())
    return tuple(diagnostics)


def _run_all_rules(index: ProjectIndex, config: AsyncVetConfig) -> list[Diagnostic]:
    return list(analyze_index(index, config))


def _has_async_limiter_for_fn(mod: ModuleInfo, fn: FunctionInfo) -> bool:
    cls_info = mod.classes.get(fn.class_qualname) if fn.class_qualname else None
    nested_prefix = f"{fn.qualname}.<locals>."
    has_nested_limiter = any(
        other.has_async_limiter and other.qualname.startswith(nested_prefix)
        for other in mod.functions
    )
    return (
        fn.has_async_limiter
        or has_nested_limiter
        or (cls_info.has_async_limiter if cls_info else False)
    )


def _check_direct_calls(
    diagnostics: list[Diagnostic],
    mod: ModuleInfo,
    fn: FunctionInfo,
    index: ProjectIndex,
    config: AsyncVetConfig,
    *,
    extra_blocking: frozenset[str],
    safe_calls: frozenset[str],
    occ_tracker: dict[tuple[str, str, str, str, str], int],
) -> None:
    for call in fn.calls:
        if call.is_offloaded:
            continue

        # AV004 direct nested event loop call
        loop_name = is_nested_loop_call(call, index)
        if loop_name is not None:
            _emit(
                diagnostics,
                rule_id="AV004",
                mod=mod,
                line=call.line,
                col=call.col,
                end_line=call.end_line,
                end_col=call.end_col,
                message=f"Nested event-loop call `{loop_name}` inside async function `{fn.name}`",
                symbol=loop_name,
                suggestion="Use `await ...` directly instead of starting an event loop.",
                expression=call.expression,
                config=config,
                enclosing_qualname=fn.qualname,
                occ_tracker=occ_tracker,
            )
            continue

        # AV001 direct blocking call (avoid double-firing with AV012 when it's a for-iter call)
        if not (call.in_for_iter and _matches_blocking_iterator(call)):
            blk = resolve_blocking_signature(call, extra_blocking, safe_calls)
            if blk is not None:
                matched_name, sig = blk
                detail = sig.summary if sig else "performs blocking work on the event loop"
                suggestion = (
                    sig.suggestion
                    if sig
                    else "Wrap blocking work with `await asyncio.to_thread(...)`."
                )
                _emit(
                    diagnostics,
                    rule_id="AV001",
                    mod=mod,
                    line=call.line,
                    col=call.col,
                    end_line=call.end_line,
                    end_col=call.end_col,
                    message=f"Direct blocking call `{matched_name}` ({detail}) in `{fn.name}`",
                    symbol=matched_name,
                    suggestion=suggestion,
                    expression=call.expression,
                    config=config,
                    enclosing_qualname=fn.qualname,
                    occ_tracker=occ_tracker,
                )

        # AV011 unawaited coroutine call (bare statement calling project async def)
        if call.is_bare_stmt and not call.is_awaited and not call.is_returned:
            for target_fn in resolve_project_callees(call, index):
                if (
                    target_fn.is_async
                    and not target_fn.is_async_generator
                    and not target_fn.is_async_context_manager
                ):
                    _emit(
                        diagnostics,
                        rule_id="AV011",
                        mod=mod,
                        line=call.line,
                        col=call.col,
                        end_line=call.end_line,
                        end_col=call.end_col,
                        message=(
                            f"Coroutine `{target_fn.qualname}` called without `await` "
                            "or task scheduling"
                        ),
                        symbol=target_fn.qualname,
                        suggestion=(
                            f"Await `{call.callee_raw}(...)` or schedule it via "
                            "`asyncio.create_task(...)`."
                        ),
                        expression=call.expression,
                        config=config,
                        enclosing_qualname=fn.qualname,
                        occ_tracker=occ_tracker,
                    )
                    break


def _matches_blocking_iterator(call: CallSite) -> str | None:
    for cand in call.resolved_candidates:
        if cand in BLOCKING_ITERATOR_CALLS:
            return cand
    return None


def _is_small_constant_range_starred(arg: ast.Starred) -> bool:
    """Return True for bounded `range(N)` comprehensions with N <= 20."""
    val = arg.value
    generators: list[ast.comprehension] | None = None
    if isinstance(val, (ast.ListComp, ast.GeneratorExp)):
        generators = val.generators
    if not generators or len(generators) != 1:
        return False
    it = generators[0].iter
    return bool(
        isinstance(it, ast.Call)
        and isinstance(it.func, ast.Name)
        and it.func.id == "range"
        and len(it.args) == 1
        and isinstance(it.args[0], ast.Constant)
        and isinstance(it.args[0].value, int)
        and 0 <= it.args[0].value <= 20
    )


def _check_unbounded_gather(
    diagnostics: list[Diagnostic],
    mod: ModuleInfo,
    fn: FunctionInfo,
    has_limiter: bool,
    config: AsyncVetConfig,
    *,
    scope_nodes: list[ast.AST],
    occ_tracker: dict[tuple[str, str, str, str, str], int] | None = None,
    raw_sink: list[RawIntraDiagnostic] | None = None,
) -> None:
    if has_limiter:
        return

    for node in scope_nodes:
        if not isinstance(node, ast.Call):
            continue
        raw = expr_to_dotted(node.func)
        if not raw:
            continue
        resolved = _resolve_dotted_in_mod(raw, mod)
        if resolved != "asyncio.gather":
            continue

        # Only flag dynamic `*starred` fan-outs that aren't small constant `range(N)`.
        starred_args = [
            arg
            for arg in node.args
            if isinstance(arg, ast.Starred) and not _is_small_constant_range_starred(arg)
        ]
        if not starred_args:
            continue

        expr = extract_snippet(mod.lines, node, raw)
        _emit(
            diagnostics,
            rule_id="AV006",
            mod=mod,
            line=node.lineno,
            col=node.col_offset + 1,
            end_line=getattr(node, "end_lineno", None),
            end_col=getattr(node, "end_col_offset", None),
            message=(
                f"Unbounded `asyncio.gather` fan-out in `{fn.name}` without a "
                "`Semaphore` or `CapacityLimiter`"
            ),
            symbol="asyncio.gather",
            suggestion="Guard dynamic fan-out with `asyncio.Semaphore(limit)` or a worker pool.",
            expression=expr,
            config=config,
            enclosing_qualname=fn.qualname,
            occ_tracker=occ_tracker,
            raw_sink=raw_sink,
        )


def _check_sync_locks_and_iterators_and_tasks(
    diagnostics: list[Diagnostic],
    mod: ModuleInfo,
    fn: FunctionInfo,
    config: AsyncVetConfig,
    *,
    scope_nodes: list[ast.AST],
    mod_sync_lock_vars: frozenset[str] | None = None,
    has_with: bool = True,
    has_for_or_comp: bool = True,
    has_acquire_call: bool = True,
    has_sync_lock_ctor: bool = True,
    has_create_task_hint: bool = True,
    occ_tracker: dict[tuple[str, str, str, str, str], int] | None = None,
    raw_sink: list[RawIntraDiagnostic] | None = None,
) -> None:
    cls_info = mod.classes.get(fn.class_qualname) if fn.class_qualname else None
    sync_lock_vars: set[str] = (
        set(mod_sync_lock_vars)
        if mod_sync_lock_vars is not None
        else {name for name, typ in mod.module_var_types.items() if typ in SYNC_LOCK_TYPES}
    )
    sync_lock_attrs: set[str] = set()
    blocking_iter_vars: set[str] = set()

    for name, typ in fn.local_types.items():
        if typ in SYNC_LOCK_TYPES:
            sync_lock_vars.add(name)
        else:
            sync_lock_vars.discard(name)
            if typ in {"builtins.open", "io.open"}:
                blocking_iter_vars.add(name)
    if cls_info is not None:
        visited_cls: set[str] = set()
        cls_queue: deque[str] = deque([cls_info.qualname])
        while cls_queue:
            cqual = cls_queue.popleft()
            if cqual in visited_cls:
                continue
            visited_cls.add(cqual)
            cobj = mod.classes.get(cqual)
            if cobj is None:
                continue
            for attr, typ in cobj.attr_types.items():
                if typ in SYNC_LOCK_TYPES:
                    sync_lock_attrs.add(attr)
            cls_queue.extend(cobj.bases)

    def _is_sync_lock_expr(expr: ast.AST) -> str | None:
        if isinstance(expr, ast.Name) and expr.id in sync_lock_vars:
            return expr.id
        if (
            isinstance(expr, ast.Attribute)
            and isinstance(expr.value, ast.Name)
            and expr.value.id == "self"
            and expr.attr in sync_lock_attrs
        ):
            return f"self.{expr.attr}"
        if isinstance(expr, ast.Call):
            dotted = expr_to_dotted(expr.func)
            if dotted:
                head = dotted.split(".")[0]
                resolved = (
                    ".".join([mod.imports[head], *dotted.split(".")[1:]])
                    if head in mod.imports
                    else dotted
                )
                if resolved in SYNC_LOCK_TYPES:
                    return resolved
        return None

    if has_for_or_comp:
        for node in scope_nodes:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                raw = expr_to_dotted(node.value.func)
                if raw in {"open", "io.open", "builtins.open"}:
                    for target in node.targets:
                        if isinstance(target, ast.Name):
                            blocking_iter_vars.add(target.id)
            elif isinstance(node, ast.With):
                for item in node.items:
                    if (
                        isinstance(item.context_expr, ast.Call)
                        and expr_to_dotted(item.context_expr.func)
                        in {"open", "io.open", "builtins.open"}
                        and isinstance(item.optional_vars, ast.Name)
                    ):
                        blocking_iter_vars.add(item.optional_vars.id)

    has_lock_candidates = bool(sync_lock_vars or sync_lock_attrs or has_sync_lock_ctor)
    if (
        (has_with and has_lock_candidates)
        or (has_acquire_call and has_lock_candidates)
        or has_for_or_comp
    ):
        for node in scope_nodes:
            if isinstance(node, ast.With) and has_lock_candidates:
                for item in node.items:
                    lock_name = _is_sync_lock_expr(item.context_expr)
                    if lock_name is not None:
                        _emit(
                            diagnostics,
                            rule_id="AV003",
                            mod=mod,
                            line=item.context_expr.lineno,
                            col=item.context_expr.col_offset + 1,
                            end_line=getattr(item.context_expr, "end_lineno", None),
                            end_col=getattr(item.context_expr, "end_col_offset", None),
                            message=(
                                f"Synchronous lock `{lock_name}` acquired via `with` in "
                                f"async function `{fn.name}`"
                            ),
                            symbol=lock_name,
                            suggestion=(
                                "Replace `threading.Lock` with `asyncio.Lock` + `async with`."
                            ),
                            expression=f"with {lock_name}",
                            config=config,
                            enclosing_qualname=fn.qualname,
                            occ_tracker=occ_tracker,
                            raw_sink=raw_sink,
                        )
            elif isinstance(node, ast.Call) and has_acquire_call and has_lock_candidates:
                if (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "acquire"
                    and (lock_name := _is_sync_lock_expr(node.func.value)) is not None
                ):
                    _emit(
                        diagnostics,
                        rule_id="AV003",
                        mod=mod,
                        line=node.lineno,
                        col=node.col_offset + 1,
                        end_line=getattr(node, "end_lineno", None),
                        end_col=getattr(node, "end_col_offset", None),
                        message=(
                            f"Synchronous lock `{lock_name}.acquire()` called inside "
                            f"async function `{fn.name}`"
                        ),
                        symbol=lock_name,
                        suggestion="Use `async with asyncio.Lock():` instead.",
                        expression=f"{lock_name}.acquire()",
                        config=config,
                        enclosing_qualname=fn.qualname,
                        occ_tracker=occ_tracker,
                        raw_sink=raw_sink,
                    )
            elif isinstance(node, (ast.For, ast.comprehension)):
                _check_blocking_for_iter(
                    diagnostics,
                    mod,
                    fn,
                    node.iter,
                    blocking_iter_vars,
                    config,
                    occ_tracker=occ_tracker,
                    raw_sink=raw_sink,
                )

    if has_lock_candidates and (has_with or has_acquire_call):
        _check_sync_lock_held_across_await(
            diagnostics,
            mod,
            fn,
            config,
            is_sync_lock_expr=_is_sync_lock_expr,
            occ_tracker=occ_tracker,
            raw_sink=raw_sink,
        )
    if has_create_task_hint:
        _check_dangling_tasks(
            diagnostics,
            mod,
            fn,
            config,
            occ_tracker=occ_tracker,
            raw_sink=raw_sink,
        )


def _check_sync_lock_held_across_await(
    diagnostics: list[Diagnostic],
    mod: ModuleInfo,
    fn: FunctionInfo,
    config: AsyncVetConfig,
    *,
    is_sync_lock_expr: Callable[[ast.AST], str | None],
    occ_tracker: dict[tuple[str, str, str, str, str], int] | None = None,
    raw_sink: list[RawIntraDiagnostic] | None = None,
) -> None:
    """Detect `await`, `async with`, or `async for` executed while holding a threading lock."""
    if fn.node is None:
        return
    resolve_lock = is_sync_lock_expr
    emitted: set[tuple[str, int, int]] = set()

    def _emit_suspension(node: ast.AST, lock_name: str, action: str) -> None:
        line = getattr(node, "lineno", fn.line)
        col = getattr(node, "col_offset", 0) + 1
        key = (lock_name, line, col)
        if key in emitted:
            return
        emitted.add(key)
        expr = extract_snippet(mod.lines, node, action)
        _emit(
            diagnostics,
            rule_id="AV013",
            mod=mod,
            line=line,
            col=col,
            end_line=getattr(node, "end_lineno", None),
            end_col=getattr(node, "end_col_offset", None),
            message=(
                f"Synchronous lock `{lock_name}` held across `{action}` in "
                f"async function `{fn.name}` (deadlock risk)"
            ),
            symbol=lock_name,
            suggestion=(
                "Release the threading lock strictly before awaiting, or switch to `asyncio.Lock`."
            ),
            expression=expr,
            config=config,
            enclosing_qualname=fn.qualname,
            occ_tracker=occ_tracker,
            raw_sink=raw_sink,
        )

    def _match_lock_method(expr: ast.AST, method: str) -> str | None:
        if (
            isinstance(expr, ast.Call)
            and isinstance(expr.func, ast.Attribute)
            and expr.func.attr == method
        ):
            res = resolve_lock(expr.func.value)
            return str(res) if isinstance(res, str) else None
        return None

    def _scan_expr(
        node: ast.AST,
        with_locks: tuple[str, ...],
        acquired: set[str],
    ) -> set[str]:
        """Inspect *node* for suspension points & explicit acquire/release, returning new state."""
        cur_acquired = set(acquired)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            return cur_acquired

        if isinstance(node, ast.Await):
            cur_acquired = _scan_expr(node.value, with_locks, cur_acquired)
            for lock_name in dict.fromkeys([*with_locks, *sorted(cur_acquired)]):
                _emit_suspension(node, lock_name, "await")
            return cur_acquired

        if isinstance(node, ast.comprehension):
            cur_acquired = _scan_expr(node.iter, with_locks, cur_acquired)
            if node.is_async:
                for lock_name in dict.fromkeys([*with_locks, *sorted(cur_acquired)]):
                    _emit_suspension(node.target, lock_name, "async for")
            for elt in (node.target, *node.ifs):
                cur_acquired = _scan_expr(elt, with_locks, cur_acquired)
            return cur_acquired

        if isinstance(node, ast.Call):
            for child in node.args:
                cur_acquired = _scan_expr(child, with_locks, cur_acquired)
            for kw in node.keywords:
                cur_acquired = _scan_expr(kw.value, with_locks, cur_acquired)
            if isinstance(node.func, ast.Attribute) and not isinstance(node.func.value, ast.Name):
                cur_acquired = _scan_expr(node.func.value, with_locks, cur_acquired)
            acq = _match_lock_method(node, "acquire")
            if acq is not None:
                cur_acquired.add(acq)
            rel = _match_lock_method(node, "release")
            if rel is not None:
                cur_acquired.discard(rel)
            return cur_acquired

        for sub_node in ast.iter_child_nodes(node):
            cur_acquired = _scan_expr(sub_node, with_locks, cur_acquired)
        return cur_acquired

    def _scan_stmts(
        stmts: Sequence[ast.stmt],
        with_locks: tuple[str, ...],
        acquired: set[str],
    ) -> tuple[set[str], bool]:
        """Walk *stmts*, returning `(exit_acquired_locks, terminates_always)`."""
        cur = set(acquired)
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(stmt, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
                if isinstance(stmt, ast.Return) and stmt.value is not None:
                    cur = _scan_expr(stmt.value, with_locks, cur)
                elif isinstance(stmt, ast.Raise):
                    if stmt.exc is not None:
                        cur = _scan_expr(stmt.exc, with_locks, cur)
                    if stmt.cause is not None:
                        cur = _scan_expr(stmt.cause, with_locks, cur)
                return cur, True

            if isinstance(stmt, ast.With):
                inner_with = list(with_locks)
                for item in stmt.items:
                    cur = _scan_expr(item.context_expr, with_locks, cur)
                    lock_name = resolve_lock(item.context_expr)
                    if isinstance(lock_name, str):
                        inner_with.append(lock_name)
                cur, body_term = _scan_stmts(stmt.body, tuple(inner_with), cur)
                if body_term:
                    return cur, True
                continue

            if isinstance(stmt, ast.AsyncWith):
                active_locks = list(dict.fromkeys([*with_locks, *sorted(cur)]))
                for item in stmt.items:
                    cur = _scan_expr(item.context_expr, with_locks, cur)
                for lock_name in active_locks:
                    _emit_suspension(stmt, lock_name, "async with")
                cur, body_term = _scan_stmts(stmt.body, with_locks, cur)
                if body_term:
                    return cur, True
                continue

            if isinstance(stmt, ast.AsyncFor):
                cur = _scan_expr(stmt.iter, with_locks, cur)
                for lock_name in dict.fromkeys([*with_locks, *sorted(cur)]):
                    _emit_suspension(stmt, lock_name, "async for")
                body_after, _ = _scan_stmts(stmt.body, with_locks, cur)
                else_after, _ = _scan_stmts(stmt.orelse, with_locks, body_after)
                cur &= body_after
                if stmt.orelse:
                    cur &= else_after
                continue

            if isinstance(stmt, ast.If):
                acq_test = _match_lock_method(stmt.test, "acquire")
                if acq_test is None:
                    cur = _scan_expr(stmt.test, with_locks, cur)
                    body_start = set(cur)
                else:
                    body_start = set(cur)
                    body_start.add(acq_test)
                body_after, body_term = _scan_stmts(stmt.body, with_locks, body_start)
                else_after, else_term = _scan_stmts(stmt.orelse, with_locks, set(cur))
                if body_term and else_term:
                    return set(), True
                if body_term:
                    cur = else_after
                elif else_term:
                    cur = body_after
                else:
                    cur = body_after & else_after
                continue

            if isinstance(stmt, (ast.For, ast.While)):
                cur = _scan_expr(
                    stmt.iter if isinstance(stmt, ast.For) else stmt.test,
                    with_locks,
                    cur,
                )
                body_after, _ = _scan_stmts(stmt.body, with_locks, set(cur))
                else_after, _ = _scan_stmts(stmt.orelse, with_locks, set(cur))
                cur = (cur & body_after) if stmt.body else cur
                if stmt.orelse:
                    cur &= else_after
                continue

            if isinstance(stmt, (ast.Try, ast.TryStar)):
                body_after, body_term = _scan_stmts(stmt.body, with_locks, set(cur))
                else_after, else_term = _scan_stmts(stmt.orelse, with_locks, set(body_after))
                handler_results: list[tuple[set[str], bool]] = []
                for handler in stmt.handlers:
                    handler_results.append(_scan_stmts(handler.body, with_locks, set(cur)))

                normal_exits: list[set[str]] = []
                if not body_term:
                    if stmt.orelse:
                        if not else_term:
                            normal_exits.append(else_after)
                    else:
                        normal_exits.append(body_after)
                for h_after, h_term in handler_results:
                    if not h_term:
                        normal_exits.append(h_after)

                if normal_exits:
                    post_try = set(normal_exits[0])
                    for branch_set in normal_exits[1:]:
                        post_try &= branch_set
                    all_term = False
                else:
                    # Run finally cleanup using locks held entering/exiting body for diagnostics.
                    post_try = cur | body_after
                    all_term = True

                if stmt.finalbody:
                    fin_start = set(post_try)
                    if not all_term:
                        # Include locks acquired before `finally:` if released inside `finally:`.
                        fin_start |= body_after & cur
                    fin_after, fin_term = _scan_stmts(stmt.finalbody, with_locks, fin_start)
                    if fin_term or all_term:
                        return fin_after, True
                    cur = fin_after
                elif all_term:
                    return set(), True
                else:
                    cur = post_try
                continue

            if isinstance(stmt, ast.Match):
                cur = _scan_expr(stmt.subject, with_locks, cur)
                fallthroughs: list[set[str]] = []
                for case in stmt.cases:
                    c_after, c_term = _scan_stmts(case.body, with_locks, set(cur))
                    if not c_term:
                        fallthroughs.append(c_after)
                if fallthroughs and len(fallthroughs) == len(stmt.cases):
                    merged = set(fallthroughs[0])
                    for branch_set in fallthroughs[1:]:
                        merged &= branch_set
                    cur = merged
                elif not fallthroughs and stmt.cases:
                    return set(), True
                continue

            # Leaf / simple statement (Expr, Assign, AnnAssign, AugAssign, Delete, Assert, ...)
            for child in ast.iter_child_nodes(stmt):
                cur = _scan_expr(child, with_locks, cur)
        return cur, False

    _scan_stmts(fn.node.body, (), set())


def _check_blocking_for_iter(
    diagnostics: list[Diagnostic],
    mod: ModuleInfo,
    fn: FunctionInfo,
    iter_expr: ast.AST,
    blocking_iter_vars: set[str],
    config: AsyncVetConfig,
    *,
    occ_tracker: dict[tuple[str, str, str, str, str], int] | None = None,
    raw_sink: list[RawIntraDiagnostic] | None = None,
) -> None:
    if isinstance(iter_expr, ast.Call):
        for call in fn.calls:
            if call.line == iter_expr.lineno and call.col == iter_expr.col_offset + 1:
                if call.is_offloaded:
                    return
                matched = _matches_blocking_iterator(call)
                if matched is not None:
                    _emit(
                        diagnostics,
                        rule_id="AV012",
                        mod=mod,
                        line=call.line,
                        col=call.col,
                        end_line=call.end_line,
                        end_col=call.end_col,
                        message=f"Blocking iterator `{matched}` traversed in `{fn.name}`",
                        symbol=matched,
                        suggestion=BLOCKING_ITERATOR_CALLS[matched],
                        expression=call.expression,
                        config=config,
                        enclosing_qualname=fn.qualname,
                        occ_tracker=occ_tracker,
                        raw_sink=raw_sink,
                    )
                return
    elif isinstance(iter_expr, ast.Name) and iter_expr.id in blocking_iter_vars:
        _emit(
            diagnostics,
            rule_id="AV012",
            mod=mod,
            line=iter_expr.lineno,
            col=iter_expr.col_offset + 1,
            end_line=getattr(iter_expr, "end_lineno", None),
            end_col=getattr(iter_expr, "end_col_offset", None),
            message=f"Blocking file/stream iterator `{iter_expr.id}` traversed in `{fn.name}`",
            symbol=iter_expr.id,
            suggestion=BLOCKING_ITERATOR_CALLS["builtins.open"],
            expression=iter_expr.id,
            config=config,
            enclosing_qualname=fn.qualname,
            occ_tracker=occ_tracker,
            raw_sink=raw_sink,
        )


_EVENT_LOOP_CONSTRUCTORS: frozenset[str] = frozenset(
    {
        "asyncio.get_running_loop",
        "asyncio.get_event_loop",
        "asyncio.new_event_loop",
        "asyncio.AbstractEventLoop",
        "asyncio.BaseEventLoop",
        "AbstractEventLoop",
    }
)

_ASYNC_TASK_CONSUMERS: frozenset[str] = frozenset(
    {
        "asyncio.gather",
        "asyncio.wait",
        "asyncio.wait_for",
        "asyncio.shield",
        "asyncio.as_completed",
    }
)

_COLLECTION_MUTATORS: frozenset[str] = frozenset(
    {"add", "append", "extend", "insert", "put", "put_nowait", "setdefault", "update"}
)


def _resolve_dotted_in_mod(dotted: str, mod: ModuleInfo) -> str:
    parts = dotted.split(".")
    head = parts[0]
    if head in mod.imports:
        base = mod.imports[head]
        return ".".join([base, *parts[1:]]) if len(parts) > 1 else base
    return dotted


def _is_task_group_type(type_name: str | None) -> bool:
    if not type_name:
        return False
    tail = type_name.rsplit(".", maxsplit=1)[-1]
    return tail == "TaskGroup"


def _is_event_loop_type(type_name: str | None) -> bool:
    if not type_name:
        return False
    return type_name in _EVENT_LOOP_CONSTRUCTORS or type_name.endswith("AbstractEventLoop")


def _is_create_task_call(
    node: ast.AST,
    mod: ModuleInfo,
    fn: FunctionInfo,
    tg_vars: set[str],
) -> bool:
    if not isinstance(node, ast.Call):
        return False
    if isinstance(node.func, ast.Name):
        resolved = mod.imports.get(node.func.id)
        return resolved == "asyncio.create_task"
    if not (isinstance(node.func, ast.Attribute) and node.func.attr == "create_task"):
        return False

    recv = node.func.value
    if isinstance(recv, ast.Name):
        name = recv.id
        if name in tg_vars:
            return False
        imported = mod.imports.get(name)
        if imported in {"asyncio", "asyncio.tasks"}:
            return True
        var_type = fn.local_types.get(name) or mod.module_var_types.get(name)
        if var_type is not None:
            if _is_task_group_type(var_type):
                return False
            return _is_event_loop_type(var_type)
        return name in {"loop", "event_loop", "_loop"}

    if isinstance(recv, ast.Call):
        dotted = expr_to_dotted(recv.func)
        if not dotted:
            return False
        resolved = _resolve_dotted_in_mod(dotted, mod)
        return resolved.endswith(("get_running_loop", "get_event_loop", "new_event_loop"))

    if (
        isinstance(recv, ast.Attribute)
        and isinstance(recv.value, ast.Name)
        and recv.value.id == "self"
    ):
        cls_info = mod.classes.get(fn.class_qualname) if fn.class_qualname else None
        attr_type = cls_info.attr_types.get(recv.attr) if cls_info else None
        if attr_type is not None:
            if _is_task_group_type(attr_type):
                return False
            return _is_event_loop_type(attr_type)
        return recv.attr in {"loop", "event_loop", "_loop"}

    return False


_LoopNode = ast.For | ast.AsyncFor | ast.While
_BranchPath = tuple[tuple[int, int], ...]


def _paths_mutually_exclusive(p1: _BranchPath, p2: _BranchPath) -> bool:
    """Return True if *p1* and *p2* diverge into mutually exclusive `If`/`Match` arms."""
    for (nid1, br1), (nid2, br2) in zip(p1, p2, strict=False):
        if nid1 == nid2 and br1 != br2:
            return True
    return False


def _collect_scope_events_ordered(
    root: ast.AST,
) -> list[tuple[ast.AST, _LoopNode | None, _BranchPath]]:
    """Preorder walk of *root* statements/expressions with enclosing loop and branch path."""
    events: list[tuple[ast.AST, _LoopNode | None, _BranchPath]] = []

    def _visit(node: ast.AST, loop: _LoopNode | None, branch: _BranchPath) -> None:
        if node is not root and isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
        ):
            return
        events.append((node, loop, branch))
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            for child in ast.iter_child_nodes(node):
                _visit(child, node if child in node.body else loop, branch)
        elif isinstance(node, ast.If):
            _visit(node.test, loop, branch)
            for child in node.body:
                _visit(child, loop, (*branch, (id(node), 0)))
            for child in node.orelse:
                _visit(child, loop, (*branch, (id(node), 1)))
        elif isinstance(node, ast.Match):
            _visit(node.subject, loop, branch)
            for case_idx, case in enumerate(node.cases):
                if case.guard is not None:
                    _visit(case.guard, loop, (*branch, (id(node), case_idx)))
                for child in case.body:
                    _visit(child, loop, (*branch, (id(node), case_idx)))
        else:
            for child in ast.iter_child_nodes(node):
                _visit(child, loop, branch)

    for stmt in getattr(root, "body", ()):
        _visit(stmt, None, ())
    return events


def _extract_assigned_names(target: ast.AST) -> list[str]:
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        names: list[str] = []
        for elt in target.elts:
            names.extend(_extract_assigned_names(elt))
        return names
    return []


def _collect_task_bindings(
    events: list[tuple[ast.AST, _LoopNode | None, _BranchPath]],
    mod: ModuleInfo,
    fn: FunctionInfo,
    tg_vars: set[str],
) -> tuple[
    list[tuple[str, ast.Call, int, _LoopNode | None, _BranchPath]],
    list[tuple[str, ast.Call, int, _LoopNode | None, _BranchPath]],
]:
    """Return `(var_task_bindings, container_literal_bindings)` in source order."""
    var_bindings: list[tuple[str, ast.Call, int, _LoopNode | None, _BranchPath]] = []
    container_bindings: list[tuple[str, ast.Call, int, _LoopNode | None, _BranchPath]] = []

    def _inspect_rhs(
        target: ast.AST,
        value: ast.AST | None,
        idx: int,
        loop: _LoopNode | None,
        branch: _BranchPath,
    ) -> None:
        if value is None:
            return
        if isinstance(value, ast.Call) and _is_create_task_call(value, mod, fn, tg_vars):
            for name in _extract_assigned_names(target):
                var_bindings.append((name, value, idx, loop, branch))
            return
        if isinstance(target, ast.Name) and isinstance(
            value, (ast.List, ast.Set, ast.Tuple, ast.Dict)
        ):
            sub_values = value.values if isinstance(value, ast.Dict) else value.elts
            for item in sub_values:
                if isinstance(item, ast.Call) and _is_create_task_call(item, mod, fn, tg_vars):
                    container_bindings.append((target.id, item, idx, loop, branch))
            return
        if (
            isinstance(target, (ast.Tuple, ast.List))
            and isinstance(value, (ast.Tuple, ast.List))
            and len(target.elts) == len(value.elts)
        ):
            for sub_t, sub_v in zip(target.elts, value.elts, strict=True):
                _inspect_rhs(sub_t, sub_v, idx, loop, branch)

    for idx, (node, loop, branch) in enumerate(events):
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                _inspect_rhs(tgt, node.value, idx, loop, branch)
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
            _inspect_rhs(node.target, node.value, idx, loop, branch)

    return var_bindings, container_bindings


def _check_dangling_tasks(
    diagnostics: list[Diagnostic],
    mod: ModuleInfo,
    fn: FunctionInfo,
    config: AsyncVetConfig,
    *,
    occ_tracker: dict[tuple[str, str, str, str, str], int] | None = None,
    raw_sink: list[RawIntraDiagnostic] | None = None,
) -> None:
    if fn.node is None:
        return
    events = _collect_scope_events_ordered(fn.node)

    # Identify TaskGroup contexts and typed TaskGroup variables/parameters.
    tg_vars: set[str] = {name for name, typ in fn.local_types.items() if _is_task_group_type(typ)}
    global_nonlocal: set[str] = set()
    for node, _, _ in events:
        if isinstance(node, ast.AsyncWith):
            for item in node.items:
                if (
                    isinstance(item.context_expr, ast.Call)
                    and (expr_to_dotted(item.context_expr.func) or "").endswith("TaskGroup")
                    and isinstance(item.optional_vars, ast.Name)
                ):
                    tg_vars.add(item.optional_vars.id)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            global_nonlocal.update(node.names)

    # 1. Bare `asyncio.create_task(...)` statements.
    for node, _, _ in events:
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and _is_create_task_call(node.value, mod, fn, tg_vars)
        ):
            _emit(
                diagnostics,
                rule_id="AV005",
                mod=mod,
                line=node.value.lineno,
                col=node.value.col_offset + 1,
                end_line=getattr(node.value, "end_lineno", None),
                end_col=getattr(node.value, "end_col_offset", None),
                message=(
                    f"Dangling `create_task` in `{fn.name}`: Task reference is discarded "
                    "and may be garbage-collected"
                ),
                symbol="asyncio.create_task",
                suggestion=(
                    "Store tasks in a set (`tasks.add(t); t.add_done_callback(tasks.discard)`), "
                    "await them, or use `asyncio.TaskGroup`."
                ),
                expression=extract_snippet(mod.lines, node.value, "create_task(...)"),
                config=config,
                enclosing_qualname=fn.qualname,
                occ_tracker=occ_tracker,
                raw_sink=raw_sink,
            )

    var_bindings, container_bindings = _collect_task_bindings(events, mod, fn, tg_vars)

    # Map every loop AST node id -> index range of nodes inside that loop.
    loop_node_indices: dict[int, set[int]] = {}
    for idx, (_node, loop, _branch) in enumerate(events):
        if loop is not None:
            loop_node_indices.setdefault(id(loop), set()).add(idx)

    # 2. Variable-bound create_task calls (Assign, AnnAssign, NamedExpr, Tuple unpack).
    for var_name, call_node, bind_idx, enclosing_loop, origin_branch in var_bindings:
        if var_name in global_nonlocal or var_name in mod.module_var_types:
            continue
        if enclosing_loop is not None:
            allowed_indices = loop_node_indices.get(id(enclosing_loop), set())
            end_idx = max(allowed_indices) + 1 if allowed_indices else bind_idx + 1
            retained = _is_task_var_retained(
                var_name,
                events,
                start_idx=bind_idx + 1,
                end_idx=end_idx,
                mod=mod,
                global_nonlocal=global_nonlocal,
                in_loop=True,
                origin_branch=origin_branch,
            )
        else:
            next_rebind = _find_next_rebind_idx(var_name, var_bindings, bind_idx, origin_branch)
            retained = _is_task_var_retained(
                var_name,
                events,
                start_idx=bind_idx + 1,
                end_idx=next_rebind,
                mod=mod,
                global_nonlocal=global_nonlocal,
                in_loop=False,
                origin_branch=origin_branch,
            )

        if not retained:
            detail = (
                f"Task `{var_name}` overwritten in loop without saving/awaiting"
                if enclosing_loop is not None
                else f"Task `{var_name}` is never awaited or retained in a strong reference"
            )
            _emit(
                diagnostics,
                rule_id="AV005",
                mod=mod,
                line=call_node.lineno,
                col=call_node.col_offset + 1,
                end_line=getattr(call_node, "end_lineno", None),
                end_col=getattr(call_node, "end_col_offset", None),
                message=f"{detail} in `{fn.name}`",
                symbol="asyncio.create_task",
                suggestion=(
                    "Keep a strong reference (`tasks.add(task)`) or await the task before "
                    "reassignment."
                ),
                expression=f"{var_name} = create_task(...)",
                config=config,
                enclosing_qualname=fn.qualname,
                occ_tracker=occ_tracker,
                raw_sink=raw_sink,
            )

    # 3. Direct container literals holding tasks assigned to a local variable.
    for container_name, call_node, bind_idx, _enclosing_loop, origin_branch in container_bindings:
        if not _is_local_container_live(
            container_name,
            events,
            start_idx=bind_idx + 1,
            mod=mod,
            global_nonlocal=global_nonlocal,
            origin_branch=origin_branch,
        ):
            _emit(
                diagnostics,
                rule_id="AV005",
                mod=mod,
                line=call_node.lineno,
                col=call_node.col_offset + 1,
                end_line=getattr(call_node, "end_lineno", None),
                end_col=getattr(call_node, "end_col_offset", None),
                message=(
                    f"Task inside local container `{container_name}` is never awaited or "
                    f"retained beyond `{fn.name}`"
                ),
                symbol="asyncio.create_task",
                suggestion="Await the tasks (`await asyncio.gather(*tasks)`) or store on `self`.",
                expression=f"{container_name} = [create_task(...)]",
                config=config,
                enclosing_qualname=fn.qualname,
                occ_tracker=occ_tracker,
                raw_sink=raw_sink,
            )


def _find_next_rebind_idx(
    var_name: str,
    var_bindings: list[tuple[str, ast.Call, int, _LoopNode | None, _BranchPath]],
    current_bind_idx: int,
    origin_branch: _BranchPath,
) -> int | None:
    for name, _call, idx, _loop, target_branch in var_bindings:
        if (
            name == var_name
            and idx > current_bind_idx
            and not _paths_mutually_exclusive(origin_branch, target_branch)
        ):
            return idx
    return None


def _is_asyncio_consumer_call(call: ast.Call, mod: ModuleInfo) -> bool:
    dotted = expr_to_dotted(call.func)
    if not dotted:
        return False
    resolved = _resolve_dotted_in_mod(dotted, mod)
    return resolved in _ASYNC_TASK_CONSUMERS


def _has_discard_done_callback(
    container_name: str,
    events: list[tuple[ast.AST, _LoopNode | None, _BranchPath]],
    start_idx: int,
    origin_branch: _BranchPath,
) -> bool:
    for node, _, node_branch in events[start_idx:]:
        if _paths_mutually_exclusive(origin_branch, node_branch):
            continue
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_done_callback"
            and node.args
        ):
            cb = node.args[0]
            if (
                isinstance(cb, ast.Attribute)
                and isinstance(cb.value, ast.Name)
                and cb.value.id == container_name
                and cb.attr in {"discard", "remove"}
            ):
                return True
    return False


def _is_local_container_live(
    container_name: str,
    events: list[tuple[ast.AST, _LoopNode | None, _BranchPath]],
    *,
    start_idx: int,
    mod: ModuleInfo,
    global_nonlocal: set[str],
    origin_branch: _BranchPath = (),
) -> bool:
    if container_name in global_nonlocal or container_name in mod.module_var_types:
        return True
    if _has_discard_done_callback(container_name, events, start_idx, origin_branch):
        return True

    for node, _, node_branch in events[start_idx:]:
        if _paths_mutually_exclusive(origin_branch, node_branch):
            continue
        if isinstance(node, (ast.Await, ast.Return, ast.Yield, ast.YieldFrom)):
            val = node.value
            if val is not None and _contains_name(val, container_name):
                return True
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, (ast.Attribute, ast.Subscript)) and _contains_name(
                    node.value, container_name
                ):
                    return True
        elif isinstance(node, ast.Call) and _is_asyncio_consumer_call(node, mod):
            if any(_contains_name(a, container_name) for a in node.args):
                return True
            if any(_contains_name(kw.value, container_name) for kw in node.keywords):
                return True
        elif isinstance(node, ast.For) and _contains_name(node.iter, container_name):
            # Iterating over the container (e.g. `for t in tasks: await t`)
            return True
    return False


def _is_task_var_retained(
    var_name: str,
    events: list[tuple[ast.AST, _LoopNode | None, _BranchPath]],
    *,
    start_idx: int,
    end_idx: int | None,
    mod: ModuleInfo,
    global_nonlocal: set[str],
    in_loop: bool,
    origin_branch: _BranchPath = (),
) -> bool:
    window = events[start_idx:end_idx]
    for node, _, node_branch in window:
        if _paths_mutually_exclusive(origin_branch, node_branch):
            continue
        if isinstance(node, ast.Await):
            if _contains_name(node.value, var_name):
                return True
        elif isinstance(node, (ast.Return, ast.Yield, ast.YieldFrom)) and not in_loop:
            if node.value is not None and _contains_name(node.value, var_name):
                return True
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, (ast.Attribute, ast.Subscript)) and _contains_name(
                    node.value, var_name
                ):
                    return True
                if (
                    isinstance(target, ast.Name)
                    and (target.id in global_nonlocal or target.id in mod.module_var_types)
                    and _contains_name(node.value, var_name)
                ):
                    return True
        elif isinstance(node, ast.Call):
            if _is_asyncio_consumer_call(node, mod):
                if any(_contains_name(a, var_name) for a in node.args) or any(
                    _contains_name(kw.value, var_name) for kw in node.keywords
                ):
                    return True
                continue
            if isinstance(node.func, ast.Attribute) and node.func.attr in _COLLECTION_MUTATORS:
                passed_var = any(_contains_name(a, var_name) for a in node.args) or any(
                    _contains_name(kw.value, var_name) for kw in node.keywords
                )
                if not passed_var:
                    continue
                recv = node.func.value
                if isinstance(recv, (ast.Attribute, ast.Subscript)):
                    return True
                if isinstance(recv, ast.Name) and _is_local_container_live(
                    recv.id,
                    events,
                    start_idx=start_idx,
                    mod=mod,
                    global_nonlocal=global_nonlocal,
                    origin_branch=origin_branch,
                ):
                    return True
    return False


def _contains_name(node: ast.AST, target: str) -> bool:
    return any(isinstance(n, ast.Name) and n.id == target for n in ast.walk(node))


def _match_holder_test(test: ast.expr, holders: set[str]) -> str | None:
    if isinstance(test, ast.Name) and test.id in holders:
        return test.id
    if (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id in holders
        and len(test.ops) == 1
        and len(test.comparators) == 1
        and isinstance(test.ops[0], ast.IsNot)
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value is None
    ):
        return test.left.id
    if (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Constant)
        and test.left.value is None
        and len(test.ops) == 1
        and len(test.comparators) == 1
        and isinstance(test.ops[0], ast.IsNot)
        and isinstance(test.comparators[0], ast.Name)
        and test.comparators[0].id in holders
    ):
        return test.comparators[0].id
    return None


def _block_always_raises_holder(stmts: list[ast.stmt], holders: set[str]) -> bool:
    """Return True if every execution path through *stmts* raises one of *holders*."""
    if not stmts:
        return False
    for stmt in stmts:
        if isinstance(stmt, ast.Raise):
            return stmt.exc is None or (isinstance(stmt.exc, ast.Name) and stmt.exc.id in holders)
        if isinstance(stmt, (ast.Return, ast.Break, ast.Continue)):
            return False
        if isinstance(stmt, ast.If):
            if (
                stmt.orelse
                and _block_always_raises_holder(stmt.body, holders)
                and _block_always_raises_holder(stmt.orelse, holders)
            ):
                return True
            if _contains_early_exit(stmt):
                return False
            continue
        if isinstance(stmt, (ast.Try, ast.TryStar)):
            body_ok = _block_always_raises_holder(stmt.body, holders)
            handlers_ok = all(_block_always_raises_holder(h.body, holders) for h in stmt.handlers)
            if body_ok and handlers_ok:
                return True
            if _contains_early_exit(stmt):
                return False
            continue
        if _contains_early_exit(stmt):
            return False
    return False


def _stmt_can_exit_outer_flow(stmt: ast.stmt) -> bool:
    """Return True if *stmt* may execute Return, or Break/Continue targeting an enclosing block."""
    stack: list[tuple[ast.AST, bool]] = [(stmt, False)]
    while stack:
        cur, in_inner_loop = stack.pop()
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(cur, ast.Return):
            return True
        if not in_inner_loop and isinstance(cur, (ast.Break, ast.Continue)):
            return True
        next_in_loop = in_inner_loop or isinstance(cur, (ast.For, ast.AsyncFor, ast.While))
        for child in ast.iter_child_nodes(cur):
            stack.append((child, next_in_loop))
    return False


def _collect_store_or_del_names(stmts: list[ast.stmt]) -> set[str]:
    names: set[str] = set()
    for stmt in stmts:
        for node in _walk_own_scope(stmt):
            if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
                names.add(node.id)
    return names


def _is_candidate_noreturn(cand: str, index: ProjectIndex) -> bool:
    fn = index.functions.get(cand)
    if fn is not None:
        return fn.is_noreturn
    if "." not in cand:
        return False
    cls_qual, method_name = cand.rsplit(".", maxsplit=1)
    cls_info = index.classes.get(cls_qual)
    if cls_info is None:
        return False
    visited: set[str] = {cls_qual}
    queue: deque[str] = deque(cls_info.bases)
    while queue:
        base_qual = queue.popleft()
        if base_qual in visited:
            continue
        visited.add(base_qual)
        base_cls = index.classes.get(base_qual)
        if base_cls is None:
            continue
        if method_name in base_cls.methods:
            base_fn = index.functions.get(base_cls.methods[method_name])
            if base_fn is not None:
                return base_fn.is_noreturn
        queue.extend(base_cls.bases)
    return False


def _all_groups_noreturn(
    groups: tuple[tuple[str, ...], ...],
    index: ProjectIndex,
) -> bool:
    return bool(groups) and all(
        any(_is_candidate_noreturn(cand, index) for cand in group) for group in groups
    )


def _call_target_candidates_in_fn(
    call: ast.Call,
    mod: ModuleInfo,
    fn: FunctionInfo,
) -> tuple[str, ...]:
    cands: list[str] = []
    if isinstance(call.func, ast.Name):
        name = call.func.id
        resolved = _resolve_dotted_in_mod(name, mod)
        for cand in (
            resolved,
            f"{mod.module_name}.{name}",
            f"{fn.qualname}.<locals>.{name}",
        ):
            if cand not in cands:
                cands.append(cand)
        return tuple(cands)
    if isinstance(call.func, ast.Attribute):
        attr = call.func.attr
        if isinstance(call.func.value, ast.Name):
            recv_name = call.func.value.id
            if recv_name in {"self", "cls"} and fn.class_qualname is not None:
                return (f"{fn.class_qualname}.{attr}",)
            if recv_name in fn.local_type_union:
                return tuple(f"{t}.{attr}" for t in fn.local_type_union[recv_name])
        raw = expr_to_dotted(call.func)
        if raw:
            res = _resolve_dotted_in_mod(raw, mod)
            if res != raw:
                return (res,)
            return (res, f"{mod.module_name}.{raw}")
    return ()


def _stmt_direct_call(stmt: ast.stmt) -> ast.Call | None:
    if isinstance(stmt, ast.Expr):
        if isinstance(stmt.value, ast.Call):
            return stmt.value
        if isinstance(stmt.value, ast.Await) and isinstance(stmt.value.value, ast.Call):
            return stmt.value.value
    return None


def _collect_block_noreturn_groups(
    stmts: list[ast.stmt],
    mod: ModuleInfo,
    fn: FunctionInfo,
    *,
    allow_any_raise: bool = True,
) -> tuple[bool, tuple[tuple[str, ...], ...]]:
    """Return `(possible_termination, required_noreturn_call_groups)` for *stmts*."""
    if not stmts:
        return False, ()

    seq_cands: list[str] = []
    for stmt in stmts:
        if isinstance(stmt, ast.Raise):
            if allow_any_raise:
                return True, ()
            return (bool(seq_cands), (tuple(dict.fromkeys(seq_cands)),) if seq_cands else ())
        if isinstance(stmt, (ast.Return, ast.Break, ast.Continue)):
            if seq_cands:
                return True, (tuple(dict.fromkeys(seq_cands)),)
            return False, ()

        direct_call = _stmt_direct_call(stmt)
        if direct_call is not None:
            seq_cands.extend(_call_target_candidates_in_fn(direct_call, mod, fn))
            continue

        if isinstance(stmt, ast.If):
            if stmt.orelse:
                body_ok, body_groups = _collect_block_noreturn_groups(
                    stmt.body, mod, fn, allow_any_raise=allow_any_raise
                )
                else_ok, else_groups = _collect_block_noreturn_groups(
                    stmt.orelse, mod, fn, allow_any_raise=allow_any_raise
                )
                if body_ok and else_ok:
                    return True, (*body_groups, *else_groups)
            if _contains_early_exit(stmt):
                if seq_cands:
                    return True, (tuple(dict.fromkeys(seq_cands)),)
                return False, ()
            continue

        if isinstance(stmt, (ast.Try, ast.TryStar)):
            body_ok, body_groups = _collect_block_noreturn_groups(
                stmt.body, mod, fn, allow_any_raise=allow_any_raise
            )
            handler_res = [
                _collect_block_noreturn_groups(h.body, mod, fn, allow_any_raise=allow_any_raise)
                for h in stmt.handlers
            ]
            if body_ok and all(ok for ok, _ in handler_res):
                merged = [*body_groups]
                for _, hg in handler_res:
                    merged.extend(hg)
                return True, tuple(merged)
            if _contains_early_exit(stmt):
                if seq_cands:
                    return True, (tuple(dict.fromkeys(seq_cands)),)
                return False, ()
            continue

        if isinstance(stmt, (ast.With, ast.AsyncWith)) and not any(
            _suppress_cancels_arg(item.context_expr, mod) is not None for item in stmt.items
        ):
            with_ok, with_groups = _collect_block_noreturn_groups(
                stmt.body, mod, fn, allow_any_raise=allow_any_raise
            )
            if with_ok:
                return True, with_groups
            if _contains_early_exit(stmt):
                if seq_cands:
                    return True, (tuple(dict.fromkeys(seq_cands)),)
                return False, ()
            continue

        if _contains_early_exit(stmt):
            if seq_cands:
                return True, (tuple(dict.fromkeys(seq_cands)),)
            return False, ()

    if seq_cands:
        return True, (tuple(dict.fromkeys(seq_cands)),)
    return False, ()


def _deferred_reraise_termination(
    handler: ast.ExceptHandler,
    trailing_slices: tuple[list[ast.stmt], ...],
    mod: ModuleInfo,
    fn: FunctionInfo,
    *,
    finalbody: list[ast.stmt] = (),  # type: ignore[assignment]
    external_names: frozenset[str] = frozenset(),
) -> tuple[bool, tuple[tuple[str, ...], ...]]:
    """Return `(deferred_ok, required_noreturn_groups)` for a catch-and-save handler."""
    if any(_stmt_can_exit_outer_flow(s) for s in handler.body):
        return False, ()

    aliases: set[str] = {handler.name} if handler.name else set()
    if not aliases:
        return False, ()

    for h_stmt in handler.body:
        if isinstance(h_stmt, ast.Assign) and len(h_stmt.targets) == 1:
            tgt = h_stmt.targets[0]
            if isinstance(tgt, ast.Name):
                if isinstance(h_stmt.value, ast.Name) and h_stmt.value.id in aliases:
                    aliases.add(tgt.id)
                elif tgt.id in aliases:
                    aliases.discard(tgt.id)
        elif isinstance(h_stmt, ast.AnnAssign) and isinstance(h_stmt.target, ast.Name):
            if (
                h_stmt.value is not None
                and isinstance(h_stmt.value, ast.Name)
                and h_stmt.value.id in aliases
            ):
                aliases.add(h_stmt.target.id)
            elif h_stmt.target.id in aliases:
                aliases.discard(h_stmt.target.id)

    outer_holders = aliases - ({handler.name} if handler.name else set()) - external_names
    if not outer_holders:
        return False, ()

    if finalbody:
        if any(_stmt_can_exit_outer_flow(s) for s in finalbody):
            return False, ()
        outer_holders -= _collect_store_or_del_names(finalbody)
        if not outer_holders:
            return False, ()

    for block in trailing_slices:
        for stmt in block:
            if (
                isinstance(stmt, ast.Raise)
                and isinstance(stmt.exc, ast.Name)
                and stmt.exc.id in outer_holders
            ):
                return True, ()
            if (
                isinstance(stmt, ast.If)
                and _match_holder_test(stmt.test, outer_holders) is not None
            ):
                if _block_always_raises_holder(stmt.body, outer_holders):
                    return True, ()
                nr_ok, nr_groups = _collect_block_noreturn_groups(
                    stmt.body, mod, fn, allow_any_raise=False
                )
                if nr_ok and nr_groups:
                    return True, nr_groups
            if isinstance(stmt, ast.Assign):
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name) and tgt.id in outer_holders:
                        outer_holders.discard(tgt.id)
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                outer_holders.discard(stmt.target.id)
            elif isinstance(stmt, ast.Delete):
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        outer_holders.discard(tgt.id)
            if not outer_holders or _stmt_can_exit_outer_flow(stmt):
                return False, ()
    return False, ()


def _suppress_cancels_arg(expr: ast.expr, mod: ModuleInfo) -> str | None:
    if not isinstance(expr, ast.Call):
        return None
    raw = expr_to_dotted(expr.func)
    if not raw:
        return None
    resolved = _resolve_dotted_in_mod(raw, mod)
    if resolved != "contextlib.suppress":
        return None
    for arg in expr.args:
        arg_dotted = expr_to_dotted(arg)
        if not arg_dotted:
            continue
        arg_res = _resolve_dotted_in_mod(arg_dotted, mod)
        if arg_dotted in {
            "BaseException",
            "CancelledError",
            "asyncio.CancelledError",
        } or arg_res in {
            "BaseException",
            "asyncio.CancelledError",
            "asyncio.exceptions.CancelledError",
        }:
            return arg_dotted
    return None


def _check_cancellation_and_retries(
    diagnostics: list[Diagnostic],
    mod: ModuleInfo,
    fn: FunctionInfo,
    config: AsyncVetConfig,
    *,
    scope_nodes: list[ast.AST],
    occ_tracker: dict[tuple[str, str, str, str, str], int] | None = None,
    raw_sink: list[RawIntraDiagnostic] | None = None,
) -> None:
    external_names = frozenset(
        name
        for node in scope_nodes
        if isinstance(node, (ast.Global, ast.Nonlocal))
        for name in node.names
    )
    if fn.node is None:
        return
    _check_cancellation_block(
        diagnostics,
        list(fn.node.body),
        mod,
        fn,
        config,
        trailing_slices=(),
        external_names=external_names,
        occ_tracker=occ_tracker,
        raw_sink=raw_sink,
    )


def _check_cancellation_block(
    diagnostics: list[Diagnostic],
    stmts: list[ast.stmt],
    mod: ModuleInfo,
    fn: FunctionInfo,
    config: AsyncVetConfig,
    *,
    trailing_slices: tuple[list[ast.stmt], ...],
    external_names: frozenset[str] = frozenset(),
    occ_tracker: dict[tuple[str, str, str, str, str], int] | None = None,
    raw_sink: list[RawIntraDiagnostic] | None = None,
) -> None:
    try_types = (ast.Try, ast.TryStar)
    for idx, node in enumerate(stmts):
        after = stmts[idx + 1 :]
        next_trailing = (after, *trailing_slices) if after else trailing_slices

        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                bad_exc = _suppress_cancels_arg(item.context_expr, mod)
                if bad_exc is not None:
                    _emit(
                        diagnostics,
                        rule_id="AV007",
                        mod=mod,
                        line=item.context_expr.lineno,
                        col=item.context_expr.col_offset + 1,
                        end_line=getattr(item.context_expr, "end_lineno", None),
                        end_col=getattr(item.context_expr, "end_col_offset", None),
                        message=(
                            f"Async handler `{fn.name}` suppresses `{bad_exc}` via "
                            "`contextlib.suppress`, breaking task cancellation"
                        ),
                        symbol=bad_exc,
                        suggestion="Do not suppress `CancelledError` or `BaseException`.",
                        expression=extract_snippet(mod.lines, item.context_expr, "suppress(...)"),
                        config=config,
                        enclosing_qualname=fn.qualname,
                        occ_tracker=occ_tracker,
                        raw_sink=raw_sink,
                    )
            _check_cancellation_block(
                diagnostics,
                node.body,
                mod,
                fn,
                config,
                trailing_slices=next_trailing,
                external_names=external_names,
                occ_tracker=occ_tracker,
                raw_sink=raw_sink,
            )
            continue

        if isinstance(node, ast.If):
            _check_cancellation_block(
                diagnostics,
                node.body,
                mod,
                fn,
                config,
                trailing_slices=next_trailing,
                external_names=external_names,
                occ_tracker=occ_tracker,
                raw_sink=raw_sink,
            )
            _check_cancellation_block(
                diagnostics,
                node.orelse,
                mod,
                fn,
                config,
                trailing_slices=next_trailing,
                external_names=external_names,
                occ_tracker=occ_tracker,
                raw_sink=raw_sink,
            )
            continue

        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            _check_cancellation_block(
                diagnostics,
                node.body,
                mod,
                fn,
                config,
                trailing_slices=(),
                external_names=external_names,
                occ_tracker=occ_tracker,
                raw_sink=raw_sink,
            )
            _check_cancellation_block(
                diagnostics,
                node.orelse,
                mod,
                fn,
                config,
                trailing_slices=next_trailing,
                external_names=external_names,
                occ_tracker=occ_tracker,
                raw_sink=raw_sink,
            )
            continue

        if isinstance(node, ast.Match):
            for case in node.cases:
                _check_cancellation_block(
                    diagnostics,
                    case.body,
                    mod,
                    fn,
                    config,
                    trailing_slices=next_trailing,
                    external_names=external_names,
                    occ_tracker=occ_tracker,
                    raw_sink=raw_sink,
                )
            continue

        if isinstance(node, try_types):
            # AV009: return/break/continue inside finally (ignore break/continue for local loops).
            for fin_stmt in node.finalbody:
                for inner in _walk_finally_control_flow(fin_stmt):
                    if isinstance(inner, (ast.Return, ast.Break, ast.Continue)):
                        kw = type(inner).__name__.lower()
                        _emit(
                            diagnostics,
                            rule_id="AV009",
                            mod=mod,
                            line=inner.lineno,
                            col=inner.col_offset + 1,
                            end_line=getattr(inner, "end_lineno", None),
                            end_col=getattr(inner, "end_col_offset", None),
                            message=(
                                f"`{kw}` inside `finally` block of async function `{fn.name}` "
                                "silently suppresses `CancelledError`"
                            ),
                            symbol=kw,
                            suggestion=f"Move `{kw}` outside `finally` so exceptions propagate.",
                            expression=kw,
                            config=config,
                            enclosing_qualname=fn.qualname,
                            occ_tracker=occ_tracker,
                            raw_sink=raw_sink,
                        )
                    elif fn.is_async_generator and isinstance(inner, (ast.Yield, ast.YieldFrom)):
                        _emit(
                            diagnostics,
                            rule_id="AV010",
                            mod=mod,
                            line=inner.lineno,
                            col=inner.col_offset + 1,
                            end_line=getattr(inner, "end_lineno", None),
                            end_col=getattr(inner, "end_col_offset", None),
                            message=(
                                f"`yield` inside `finally` of async generator `{fn.name}` "
                                "breaks `aclose()` cleanup"
                            ),
                            symbol="yield",
                            suggestion="Perform non-yielding cleanup in `finally`.",
                            expression="yield",
                            config=config,
                            enclosing_qualname=fn.qualname,
                            occ_tracker=occ_tracker,
                            raw_sink=raw_sink,
                        )

            for handler in node.handlers:
                catches_cancel = _handler_catches_cancellation(handler, mod)
                if (
                    catches_cancel
                    and not _block_always_terminates_by_raise(handler.body)
                    and not (
                        isinstance(node, ast.Try)
                        and (
                            _is_task_cancelling_cleanup(handler, mod, fn)
                            or _is_contextmanager_exit_bridge(node, handler)
                        )
                    )
                ):
                    def_ok, def_groups = _deferred_reraise_termination(
                        handler,
                        next_trailing,
                        mod,
                        fn,
                        finalbody=list(node.finalbody),
                        external_names=external_names,
                    )
                    if def_ok and not def_groups:
                        pass
                    else:
                        nr_ok, nr_groups = _collect_block_noreturn_groups(handler.body, mod, fn)
                        req_groups = def_groups if def_ok else (nr_groups if nr_ok else ())
                        exc_label = (
                            extract_snippet(mod.lines, handler.type, "CancelledError")
                            if handler.type
                            else "BaseException"
                        )
                        _emit(
                            diagnostics,
                            rule_id="AV007",
                            mod=mod,
                            line=handler.lineno,
                            col=handler.col_offset + 1,
                            end_line=getattr(handler, "end_lineno", None),
                            end_col=getattr(handler, "end_col_offset", None),
                            message=(
                                f"Async handler `{fn.name}` catches `{exc_label}` without "
                                "unconditionally re-raising"
                            ),
                            symbol=exc_label,
                            suggestion="Always end cancellation handlers with `raise`.",
                            expression=f"except {exc_label}",
                            config=config,
                            enclosing_qualname=fn.qualname,
                            noreturn_call_groups=req_groups,
                            occ_tracker=occ_tracker,
                            raw_sink=raw_sink,
                        )

                if catches_cancel and fn.is_async_generator:
                    for h_stmt in handler.body:
                        for inner in [h_stmt, *_walk_own_scope(h_stmt)]:
                            if isinstance(inner, (ast.Yield, ast.YieldFrom)):
                                _emit(
                                    diagnostics,
                                    rule_id="AV010",
                                    mod=mod,
                                    line=inner.lineno,
                                    col=inner.col_offset + 1,
                                    end_line=getattr(inner, "end_lineno", None),
                                    end_col=getattr(inner, "end_col_offset", None),
                                    message=(
                                        f"`yield` inside cancellation handler of async generator "
                                        f"`{fn.name}`"
                                    ),
                                    symbol="yield",
                                    suggestion="Clean up and `raise` instead of yielding.",
                                    expression="yield",
                                    config=config,
                                    enclosing_qualname=fn.qualname,
                                    occ_tracker=occ_tracker,
                                    raw_sink=raw_sink,
                                )

                # AV008: recursive self-await inside except block
                for h_stmt in handler.body:
                    for inner in [h_stmt, *_walk_own_scope(h_stmt)]:
                        if (
                            isinstance(inner, ast.Await)
                            and isinstance(inner.value, ast.Call)
                            and _is_self_recursive_call(inner.value, fn)
                        ):
                            _emit(
                                diagnostics,
                                rule_id="AV008",
                                mod=mod,
                                line=inner.lineno,
                                col=inner.col_offset + 1,
                                end_line=getattr(inner, "end_lineno", None),
                                end_col=getattr(inner, "end_col_offset", None),
                                message=(
                                    f"Recursive `await {fn.name}(...)` retry inside `except` "
                                    "can exhaust the coroutine stack"
                                ),
                                symbol=fn.qualname,
                                suggestion=(
                                    "Replace recursive retries with an iterative `while` / "
                                    "`for attempt in range(max_retries):` loop."
                                ),
                                expression=extract_snippet(
                                    mod.lines, inner, f"await {fn.name}(...)"
                                ),
                                config=config,
                                enclosing_qualname=fn.qualname,
                                occ_tracker=occ_tracker,
                                raw_sink=raw_sink,
                            )

                _check_cancellation_block(
                    diagnostics,
                    handler.body,
                    mod,
                    fn,
                    config,
                    trailing_slices=next_trailing,
                    external_names=external_names,
                    occ_tracker=occ_tracker,
                    raw_sink=raw_sink,
                )

            _check_cancellation_block(
                diagnostics,
                node.body,
                mod,
                fn,
                config,
                trailing_slices=next_trailing,
                external_names=external_names,
                occ_tracker=occ_tracker,
                raw_sink=raw_sink,
            )
            _check_cancellation_block(
                diagnostics,
                node.orelse,
                mod,
                fn,
                config,
                trailing_slices=next_trailing,
                external_names=external_names,
                occ_tracker=occ_tracker,
                raw_sink=raw_sink,
            )
            _check_cancellation_block(
                diagnostics,
                node.finalbody,
                mod,
                fn,
                config,
                trailing_slices=(),
                external_names=external_names,
                occ_tracker=occ_tracker,
                raw_sink=raw_sink,
            )


def _binds_guard_name(node: ast.AST, dotted: str) -> bool:
    """Check bindings that can change the meaning of an imported guard alias."""
    name = dotted.partition(".")[0]
    if isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, (ast.Store, ast.Del)):
        target = expr_to_dotted(node)
        if target is not None and (dotted == target or dotted.startswith(target + ".")):
            return True
    if isinstance(node, ast.arg):
        return node.arg == name
    if isinstance(
        node,
        (
            ast.FunctionDef,
            ast.AsyncFunctionDef,
            ast.ClassDef,
            ast.ExceptHandler,
            ast.MatchAs,
            ast.MatchStar,
        ),
    ):
        return node.name == name
    if isinstance(node, ast.MatchMapping):
        return node.rest == name
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return name in node.names
    return False


def _guard_refers_to_import(
    expr: ast.expr,
    names: frozenset[str],
    mod: ModuleInfo,
    fn: FunctionInfo,
) -> bool:
    if not isinstance(expr, (ast.Name, ast.Attribute)):
        return False
    dotted = expr_to_dotted(expr)
    if dotted is None or _resolve_dotted_in_mod(dotted, mod) not in names:
        return False
    head = dotted.partition(".")[0]
    if (
        head not in mod.imports
        or mod.tree is None
        or fn.node is None
        or ".<locals>." in fn.qualname
    ):
        return False
    for node in _walk_own_scope(fn.node):
        if _binds_guard_name(node, dotted):
            return False
        if isinstance(node, (ast.Import, ast.ImportFrom)) and any(
            (alias.asname or alias.name.partition(".")[0]) == head for alias in node.names
        ):
            return False
    return not any(_binds_guard_name(node, dotted) for node in _walk_own_scope(mod.tree))


def _zero_arg_call(expr: ast.expr) -> ast.Call | None:
    if isinstance(expr, ast.Call) and not expr.args and not expr.keywords:
        return expr
    return None


def _is_task_cancelling_cleanup(
    handler: ast.ExceptHandler, mod: ModuleInfo, fn: FunctionInfo
) -> bool:
    """Recognize the two narrow current-task reraise forms used during async cleanup."""
    if len(handler.body) != 1 or not isinstance(guard := handler.body[0], ast.If):
        return False
    if guard.orelse or len(guard.body) != 1 or not isinstance(reraise := guard.body[0], ast.Raise):
        return False
    if reraise.cause is not None or (
        reraise.exc is not None
        and not (isinstance(reraise.exc, ast.Name) and reraise.exc.id == handler.name)
    ):
        return False

    test = guard.test
    assignment: ast.NamedExpr | None = None
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And) and len(test.values) == 2:
        first, test = test.values
        if not isinstance(first, ast.NamedExpr):
            return False
        assignment = first
    probe = _zero_arg_call(test)
    if (
        probe is None
        or not isinstance(probe.func, ast.Attribute)
        or probe.func.attr != "cancelling"
    ):
        return False
    receiver = probe.func.value
    if assignment is not None:
        if not (
            isinstance(assignment.target, ast.Name)
            and isinstance(receiver, ast.Name)
            and receiver.id == assignment.target.id
            and receiver.id != handler.name
        ):
            return False
        receiver = assignment.value
    current = _zero_arg_call(receiver)
    return (
        current is not None
        and handler.type is not None
        and _guard_refers_to_import(
            handler.type,
            frozenset({"asyncio.CancelledError", "asyncio.exceptions.CancelledError"}),
            mod,
            fn,
        )
        and _guard_refers_to_import(current.func, frozenset({"asyncio.current_task"}), mod, fn)
    )


def _is_contextmanager_exit_bridge(node: ast.Try, handler: ast.ExceptHandler) -> bool:
    """Recognize direct delegation of exception suppression to the entered manager."""
    if handler.name is None:
        return False

    match handler.body:
        case [
            ast.If(
                test=ast.UnaryOp(op=ast.Not(), operand=exit_expr),
                body=[ast.Raise(exc=None, cause=None)],
                orelse=[],
            )
        ]:
            pass
        case _:
            return False

    match node.body:
        case [ast.Expr(value=ast.Yield(value=enter_expr))] if enter_expr is not None:
            pass
        case _:
            return False

    if isinstance(enter_expr, ast.Await) and isinstance(exit_expr, ast.Await):
        enter_expr, exit_expr = enter_expr.value, exit_expr.value
        enter_name, exit_name = "__aenter__", "__aexit__"
    else:
        enter_name, exit_name = "__enter__", "__exit__"

    enter = _zero_arg_call(enter_expr)
    if not (
        enter is not None
        and isinstance(enter.func, ast.Attribute)
        and enter.func.attr == enter_name
        and isinstance(enter.func.value, ast.Name)
        and isinstance(exit_expr, ast.Call)
        and isinstance(exit_expr.func, ast.Attribute)
        and exit_expr.func.attr == exit_name
        and isinstance(exit_expr.func.value, ast.Name)
        and enter.func.value.id == exit_expr.func.value.id != handler.name
        and not exit_expr.keywords
    ):
        return False

    match exit_expr.args:
        case [
            ast.Call(func=ast.Name(id="type"), args=[ast.Name(id=type_arg)], keywords=[]),
            ast.Name(id=value_arg),
            ast.Attribute(value=ast.Name(id=traceback_arg), attr="__traceback__"),
        ]:
            return type_arg == value_arg == traceback_arg == handler.name
        case _:
            return False


def _handler_catches_cancellation(handler: ast.ExceptHandler, mod: ModuleInfo) -> bool:
    if handler.type is None:
        return True  # bare `except:` catches BaseException including CancelledError
    nodes = list(handler.type.elts) if isinstance(handler.type, ast.Tuple) else [handler.type]
    for exc_node in nodes:
        dotted = expr_to_dotted(exc_node)
        if not dotted:
            continue
        if dotted in {"BaseException", "CancelledError", "asyncio.CancelledError"}:
            return True
        head = dotted.split(".")[0]
        if head in mod.imports:
            resolved = ".".join([mod.imports[head], *dotted.split(".")[1:]])
            if resolved in {"asyncio.CancelledError", "asyncio.exceptions.CancelledError"}:
                return True
    return False


def _contains_early_exit(node: ast.AST) -> bool:
    for inner in [node, *_walk_own_scope(node)]:
        if isinstance(inner, (ast.Return, ast.Break, ast.Continue)):
            return True
    return False


def _block_always_terminates_by_raise(stmts: list[ast.stmt]) -> bool:
    """Return True if every execution path through *stmts* ends with `raise`."""
    if not stmts:
        return False
    for stmt in stmts:
        if isinstance(stmt, ast.Raise):
            return True
        if isinstance(stmt, (ast.Return, ast.Break, ast.Continue)):
            return False
        if isinstance(stmt, ast.If):
            if (
                stmt.orelse
                and _block_always_terminates_by_raise(stmt.body)
                and _block_always_terminates_by_raise(stmt.orelse)
            ):
                return True
            if _contains_early_exit(stmt):
                return False
            continue
        if isinstance(stmt, (ast.Try, ast.TryStar)):
            body_ok = _block_always_terminates_by_raise(stmt.body)
            handlers_ok = all(_block_always_terminates_by_raise(h.body) for h in stmt.handlers)
            if body_ok and handlers_ok:
                return True
            if _contains_early_exit(stmt):
                return False
            continue
        if _contains_early_exit(stmt):
            return False
    return False


def _is_self_recursive_call(call: ast.Call, fn: FunctionInfo) -> bool:
    if fn.class_qualname is None:
        return isinstance(call.func, ast.Name) and call.func.id == fn.name
    return (
        isinstance(call.func, ast.Attribute)
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id in {"self", "cls"}
        and call.func.attr == fn.name
    )


_LEAF_AST_TYPES: tuple[type[ast.AST], ...] = (
    ast.Constant,
    ast.expr_context,
    ast.operator,
    ast.unaryop,
    ast.boolop,
    ast.cmpop,
)
_SYNC_LOCK_BASENAMES: frozenset[str] = frozenset(
    {"Lock", "RLock", "Semaphore", "BoundedSemaphore", "Condition"}
)


def _scan_own_scope_summary(
    root: ast.AST,
    *,
    has_import_create_task: bool,
    has_import_gather: bool,
) -> tuple[list[ast.AST], bool, bool, bool, bool, bool, bool, bool, bool]:
    """Walk *root* once, returning scope nodes and lightweight rule-dispatch hints."""
    visited: list[ast.AST] = []
    has_gather = False
    has_create_task = False
    has_with = False
    has_async_with = False
    has_try = False
    has_for = False
    has_acquire = False
    has_lock_ctor = False

    stack: list[ast.AST] = list(ast.iter_child_nodes(root))
    while stack:
        current = stack.pop()
        if isinstance(current, _LEAF_AST_TYPES):
            continue
        visited.append(current)
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(current, ast.With):
            has_with = True
        elif isinstance(current, ast.AsyncWith):
            has_async_with = True
        elif isinstance(current, (ast.Try, ast.TryStar)):
            has_try = True
        elif isinstance(current, (ast.For, ast.comprehension)):
            has_for = True
        elif isinstance(current, ast.Call):
            fn_expr = current.func
            if isinstance(fn_expr, ast.Attribute):
                attr = fn_expr.attr
                if attr == "gather":
                    has_gather = True
                elif attr == "create_task":
                    has_create_task = True
                elif attr == "acquire":
                    has_acquire = True
                elif attr in _SYNC_LOCK_BASENAMES:
                    has_lock_ctor = True
            elif isinstance(fn_expr, ast.Name):
                nid = fn_expr.id
                if nid == "gather" or has_import_gather:
                    has_gather = True
                if nid == "create_task" or has_import_create_task:
                    has_create_task = True
                if nid in _SYNC_LOCK_BASENAMES:
                    has_lock_ctor = True
        for field_name in current._fields:
            val = getattr(current, field_name)
            if isinstance(val, ast.AST):
                if not isinstance(val, _LEAF_AST_TYPES):
                    stack.append(val)
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, ast.AST) and not isinstance(item, _LEAF_AST_TYPES):
                        stack.append(item)
    return (
        visited,
        has_gather,
        has_create_task,
        has_with,
        has_async_with,
        has_try,
        has_for,
        has_acquire,
        has_lock_ctor,
    )


def _walk_own_scope(root: ast.AST) -> list[ast.AST]:
    """Yield AST nodes within the current function scope without entering nested defs/classes."""
    visited: list[ast.AST] = []
    stack: list[ast.AST] = list(ast.iter_child_nodes(root))
    while stack:
        current = stack.pop()
        if isinstance(current, _LEAF_AST_TYPES):
            continue
        visited.append(current)
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for field_name in current._fields:
            val = getattr(current, field_name)
            if isinstance(val, ast.AST):
                if not isinstance(val, _LEAF_AST_TYPES):
                    stack.append(val)
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, ast.AST) and not isinstance(item, _LEAF_AST_TYPES):
                        stack.append(item)
    return visited


def _walk_finally_control_flow(stmt: ast.stmt) -> Iterator[ast.AST]:
    """Yield Return/Yield and unenclosed Break/Continue nodes inside a `finally:` statement."""

    def _walk(node: ast.AST, in_local_loop: bool) -> Iterator[ast.AST]:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            return
        if isinstance(node, (ast.Return, ast.Yield, ast.YieldFrom)) or (
            isinstance(node, (ast.Break, ast.Continue)) and not in_local_loop
        ):
            yield node
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            for child in ast.iter_child_nodes(node):
                yield from _walk(child, in_local_loop or child in node.body)
            return
        for child in ast.iter_child_nodes(node):
            yield from _walk(child, in_local_loop)

    yield from _walk(stmt, False)
