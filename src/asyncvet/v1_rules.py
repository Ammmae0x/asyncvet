"""Flagship v1.0.0 async safety and concurrency rules (`AV026`-`AV031`).

* ``AV026`` nested ``asyncio.run`` / ``anyio.run`` / ``trio.run`` inside ``async def``.
* ``AV027`` zero-delay ``while`` spin loops (only ``await sleep(0)``).
* ``AV028`` ``asyncio.shield(coro())`` wrapping a raw coroutine call expression.
* ``AV029`` swallowing ``CancelledError`` / ``BaseException`` without re-raising.
* ``AV030`` module-level mutable state mutated across ``await`` without a lock.
* ``AV031`` unbounded ``asyncio.Queue`` instantiated in a producer/worker loop.
"""

from __future__ import annotations

import ast
from collections import deque
from collections.abc import Callable, Iterable, Sequence

from asyncvet.cfg import ControlFlowGraph, build_cfg, detect_back_edges, reachable_blocks
from asyncvet.config import AsyncVetConfig
from asyncvet.indexer import (
    FunctionInfo,
    ModuleInfo,
    ProjectIndex,
    _is_coroutine_producer,
    expr_to_dotted,
    extract_snippet,
)
from asyncvet.models import (
    Category,
    Diagnostic,
    Location,
    RawIntraDiagnostic,
    RuleSpec,
    Severity,
    compute_fingerprint,
)

V1_RULE_SPECS: tuple[RuleSpec, ...] = (
    RuleSpec(
        id="AV026",
        name="asyncio-run-in-async",
        severity=Severity.ERROR,
        category=Category.EVENT_LOOP,
        summary="`asyncio.run()`, `anyio.run()`, or `trio.run()` called inside `async def`.",
        explanation=(
            "Calling `asyncio.run()`, `anyio.run()`, or `trio.run()` from an active coroutine "
            "raises `RuntimeError: asyncio.run() cannot be called from a running event loop`. "
            "Await the target coroutine directly instead."
        ),
        bad_example=("async def handler() -> int:\n    return asyncio.run(compute())"),
        good_example=("async def handler() -> int:\n    return await compute()"),
    ),
    RuleSpec(
        id="AV027",
        name="busy-wait-sleep-zero-loop",
        severity=Severity.WARNING,
        category=Category.CONCURRENCY,
        summary="`while` loop in `async def` yields only via `await sleep(0)` without real I/O.",
        explanation=(
            "Polling inside a `while` loop whose only `await` is `asyncio.sleep(0)`, "
            "`anyio.sleep(0)`, or `trio.sleep(0)` spins on every event-loop tick and burns "
            "100% of a CPU core. Wait on an `asyncio.Event`/`Condition`/`Queue`, or add real "
            "backoff (`sleep(delay)` with `delay > 0`)."
        ),
        bad_example=(
            "async def wait_ready(state) -> None:\n"
            "    while not state.ready:\n"
            "        await asyncio.sleep(0)"
        ),
        good_example=(
            "async def wait_ready(ready_event: asyncio.Event) -> None:\n"
            "    await ready_event.wait()"
        ),
    ),
    RuleSpec(
        id="AV028",
        name="shield-raw-coroutine",
        severity=Severity.WARNING,
        category=Category.TASK_LIFECYCLE,
        summary="`asyncio.shield()` wraps a raw coroutine call instead of a retained `Task`.",
        explanation=(
            "Passing a raw coroutine expression `await asyncio.shield(coro())` creates an "
            "anonymous internal task without returning a handle to the caller. If the outer "
            "coroutine is cancelled, `shield()` raises `CancelledError` while the inner "
            "coroutine continues running orphaned with no handle to await or cancel."
        ),
        bad_example=("async def save() -> None:\n    await asyncio.shield(flush_metrics())"),
        good_example=(
            "async def save() -> None:\n"
            "    task = asyncio.create_task(flush_metrics())\n"
            "    try:\n"
            "        await asyncio.shield(task)\n"
            "    except asyncio.CancelledError:\n"
            "        await task\n"
            "        raise"
        ),
    ),
    RuleSpec(
        id="AV029",
        name="swallowed-cancelled-error",
        severity=Severity.WARNING,
        category=Category.CANCELLATION,
        summary="`CancelledError` or `BaseException` handler exits normally without `raise`.",
        explanation=(
            "In Python 3.8+, `asyncio.CancelledError` inherits from `BaseException`. Catching "
            "`CancelledError` or `BaseException` and exiting with `pass`, `return`, `break`, "
            "`continue`, or falling off the end breaks structured concurrency and hangs task "
            "cancellation."
        ),
        bad_example=(
            "async def worker() -> None:\n"
            "    try:\n"
            "        await step()\n"
            "    except asyncio.CancelledError:\n"
            "        pass"
        ),
        good_example=(
            "async def worker() -> None:\n"
            "    try:\n"
            "        await step()\n"
            "    except asyncio.CancelledError:\n"
            "        await cleanup()\n"
            "        raise"
        ),
    ),
    RuleSpec(
        id="AV030",
        name="shared-global-mutation-across-await",
        severity=Severity.WARNING,
        category=Category.CONCURRENCY,
        summary="Module-level mutable global read/checked before `await` and mutated afterward.",
        explanation=(
            "Reading or checking a module-level mutable container (`dict`, `list`, `set`) or "
            "`global` variable before an `await` and mutating it after the `await` without an "
            "enclosing async lock allows concurrent coroutines to interleave during the suspension "
            "and corrupt shared state."
        ),
        bad_example=(
            "CACHE: dict[str, int] = {}\n\n"
            "async def get_value(key: str) -> int:\n"
            "    if key not in CACHE:\n"
            "        CACHE[key] = await fetch(key)\n"
            "    return CACHE[key]"
        ),
        good_example=(
            "CACHE: dict[str, int] = {}\n"
            "_CACHE_LOCK = asyncio.Lock()\n\n"
            "async def get_value(key: str) -> int:\n"
            "    async with _CACHE_LOCK:\n"
            "        if key not in CACHE:\n"
            "            CACHE[key] = await fetch(key)\n"
            "        return CACHE[key]"
        ),
    ),
    RuleSpec(
        id="AV031",
        name="unbounded-async-queue",
        severity=Severity.INFO,
        category=Category.CONCURRENCY,
        summary="`asyncio.Queue()` instantiated without `maxsize` in a producer/worker loop.",
        explanation=(
            "An `asyncio.Queue`, `LifoQueue`, or `PriorityQueue` with `maxsize=0` (the default) "
            "never applies backpressure on `.put()` or `.put_nowait()`. When producers outpace "
            "consumers in a loop or worker pipeline, memory grows without bound."
        ),
        bad_example=(
            "async def process(items: list[int]) -> None:\n"
            "    q = asyncio.Queue()\n"
            "    for item in items:\n"
            "        await q.put(item)"
        ),
        good_example=(
            "async def process(items: list[int]) -> None:\n"
            "    q: asyncio.Queue[int] = asyncio.Queue(maxsize=100)\n"
            "    for item in items:\n"
            "        await q.put(item)"
        ),
    ),
)

_V1_RULE_MAP: dict[str, RuleSpec] = {spec.id: spec for spec in V1_RULE_SPECS}

_NESTED_SCOPE_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
_NESTED_DEF_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_LEAF_HINT_NODES = (
    ast.Constant,
    ast.Name,
    ast.Load,
    ast.Store,
    ast.Del,
    ast.operator,
    ast.unaryop,
    ast.cmpop,
    ast.boolop,
)
_SKIP_HINT_NODES = _LEAF_HINT_NODES + _NESTED_SCOPE_NODES

_EVENT_LOOP_RUN_TARGETS: frozenset[str] = frozenset(
    {
        "asyncio.run",
        "asyncio.runners.run",
        "anyio.run",
        "anyio._core._eventloop.run",
        "trio.run",
        "trio._core._run.run",
    }
)
_SLEEP_TARGETS: frozenset[str] = frozenset(
    {
        "asyncio.sleep",
        "asyncio.tasks.sleep",
        "anyio.sleep",
        "trio.sleep",
    }
)
_SHIELD_TARGETS: frozenset[str] = frozenset({"asyncio.shield", "asyncio.tasks.shield"})
_TASK_WRAPPER_NAMES: frozenset[str] = frozenset(
    {"create_task", "ensure_future", "gather", "wait_for", "shield", "as_completed"}
)
_QUEUE_CONSTRUCTORS: frozenset[str] = frozenset(
    {
        "asyncio.Queue",
        "asyncio.LifoQueue",
        "asyncio.PriorityQueue",
        "asyncio.queues.Queue",
        "asyncio.queues.LifoQueue",
        "asyncio.queues.PriorityQueue",
    }
)
_QUEUE_BASENAMES: frozenset[str] = frozenset({"Queue", "LifoQueue", "PriorityQueue"})
_MUTABLE_GLOBAL_CONSTRUCTORS: frozenset[str] = frozenset(
    {
        "dict",
        "builtins.dict",
        "list",
        "builtins.list",
        "set",
        "builtins.set",
        "collections.defaultdict",
        "collections.OrderedDict",
        "collections.Counter",
        "collections.deque",
        "defaultdict",
        "OrderedDict",
        "Counter",
        "deque",
    }
)
_MUTATING_METHODS: frozenset[str] = frozenset(
    {
        "append",
        "extend",
        "insert",
        "pop",
        "popitem",
        "remove",
        "discard",
        "clear",
        "add",
        "update",
        "setdefault",
        "sort",
        "reverse",
    }
)
_READ_CONTAINER_METHODS: frozenset[str] = frozenset(
    {"get", "keys", "values", "items", "copy", "index", "count"}
)
_ASYNC_LOCK_CTORS: frozenset[str] = frozenset(
    {
        "asyncio.Lock",
        "asyncio.locks.Lock",
        "anyio.Lock",
        "anyio._core._synchronization.Lock",
        "trio.Lock",
        "trio._sync.Lock",
    }
)
_ASYNC_SEMAPHORE_CTORS: frozenset[str] = frozenset(
    {
        "asyncio.Semaphore",
        "asyncio.BoundedSemaphore",
        "asyncio.locks.Semaphore",
        "asyncio.locks.BoundedSemaphore",
        "anyio.Semaphore",
        "anyio._core._synchronization.Semaphore",
        "trio.Semaphore",
        "trio._sync.Semaphore",
    }
)
_ASYNC_CAPACITY_LIMITER_CTORS: frozenset[str] = frozenset(
    {
        "anyio.CapacityLimiter",
        "anyio._core._synchronization.CapacityLimiter",
        "trio.CapacityLimiter",
        "trio._sync.CapacityLimiter",
    }
)


# ---------------------------------------------------------------------------
# Lazy pre-gating helpers
# ---------------------------------------------------------------------------


def _load_source(mod: ModuleInfo) -> str:
    if not mod.source:
        try:
            mod.source = mod.file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return ""
    return mod.source


def _ensure_tree(mod: ModuleInfo) -> bool:
    if mod.tree is not None and all(fn.node is not None for fn in mod.functions):
        return True
    source = _load_source(mod)
    if not source:
        return False
    try:
        tree = ast.parse(source, filename=str(mod.file))
    except SyntaxError:
        return False
    mod.tree = tree
    mod.lines = tuple(source.splitlines())
    fn_by_key: dict[tuple[int, str], ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn_by_key[(node.lineno, node.name)] = node
    for fn in mod.functions:
        if fn.node is None:
            fn.node = fn_by_key.get((fn.line, fn.name))
    return True


def module_may_have_v1_hits(mod: ModuleInfo) -> tuple[bool, bool, bool, bool, bool, bool]:
    """Return `(may_av026..may_av031)` using a fast source byte scan."""
    source = _load_source(mod)
    if "async def" not in source:
        return False, False, False, False, False, False
    may026 = "run(" in source
    may027 = "while " in source and "sleep(" in source
    may028 = "shield(" in source
    may029 = "except" in source
    may030 = "await" in source or "async with" in source or "async for" in source
    may031 = "Queue(" in source
    return may026, may027, may028, may029, may030, may031


def has_v1_rule_hints(
    func_node: ast.AsyncFunctionDef,
    *,
    mod: ModuleInfo | None = None,
    scope_nodes: Sequence[ast.AST] | None = None,
) -> tuple[bool, bool, bool, bool, bool, bool]:
    """Return `(may_av026..may_av031)` via a fast own-scope AST check."""
    _ = mod
    may026 = False
    may027 = False
    may028 = False
    may029 = False
    may030 = False
    may031 = False

    has_while = False
    has_sleep_call = False
    has_suspension = False
    has_global_stmt = False

    if scope_nodes is not None:
        nodes: Iterable[ast.AST] = scope_nodes
    else:
        collected: list[ast.AST] = []
        stack: list[ast.AST] = list(func_node.body)
        while stack:
            cur = stack.pop()
            if isinstance(cur, _SKIP_HINT_NODES):
                continue
            collected.append(cur)
            for child in ast.iter_child_nodes(cur):
                if not isinstance(child, _LEAF_HINT_NODES):
                    stack.append(child)
        nodes = collected

    for node in nodes:
        if isinstance(node, (ast.Await, ast.AsyncWith, ast.AsyncFor)) or (
            isinstance(node, ast.comprehension) and node.is_async
        ):
            has_suspension = True
        elif isinstance(node, ast.While):
            has_while = True
        elif isinstance(node, (ast.Try, ast.TryStar)):
            may029 = True
        elif isinstance(node, ast.Global):
            has_global_stmt = True
        elif isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
            if name == "run":
                may026 = True
            elif name == "sleep":
                has_sleep_call = True
            elif name == "shield":
                may028 = True
            elif name in _QUEUE_BASENAMES:
                may031 = True

    may027 = has_while and has_sleep_call and has_suspension
    may030 = has_suspension and (has_global_stmt or mod is None or _module_has_mutable_globals(mod))
    return may026, may027, may028, may029, may030, may031


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _resolve_dotted_in_mod(raw: str, mod: ModuleInfo) -> str:
    parts = raw.split(".")
    head = parts[0]
    if head in mod.imports:
        base = mod.imports[head]
        return ".".join([base, *parts[1:]]) if len(parts) > 1 else base
    return raw


def _scope_nodes(func_node: ast.AST) -> Iterable[ast.AST]:
    stack: list[ast.AST] = list(getattr(func_node, "body", ()))
    while stack:
        cur = stack.pop()
        if isinstance(cur, _NESTED_SCOPE_NODES):
            continue
        yield cur
        stack.extend(ast.iter_child_nodes(cur))


def _make_raw(
    rule_id: str,
    node: ast.AST,
    mod: ModuleInfo,
    fn: FunctionInfo,
    *,
    message: str,
    symbol: str | None,
    suggestion: str,
    fallback_expr: str,
    noreturn_call_groups: tuple[tuple[str, ...], ...] = (),
) -> RawIntraDiagnostic:
    expr = extract_snippet(mod.lines, node, fallback_expr).splitlines()[0]
    return RawIntraDiagnostic(
        rule_id=rule_id,
        line=getattr(node, "lineno", fn.line),
        col=getattr(node, "col_offset", 0) + 1,
        end_line=getattr(node, "end_lineno", None),
        end_col=getattr(node, "end_col_offset", None),
        message=message,
        symbol=symbol,
        suggestion=suggestion,
        expression=expr,
        enclosing_qualname=fn.qualname,
        noreturn_call_groups=noreturn_call_groups,
    )


def _raw_to_diagnostics(
    raw_items: Sequence[RawIntraDiagnostic],
    mod: ModuleInfo,
    rel_path: str,
    config: AsyncVetConfig | None = None,
    *,
    index: ProjectIndex | None = None,
) -> list[Diagnostic]:
    from asyncvet import analyzer as _analyzer

    rel_posix = rel_path.replace("\\", "/") if rel_path else mod.rel_posix
    occ_tracker: dict[tuple[str, str, str, str, str], int] = {}
    out: list[Diagnostic] = []
    for raw in raw_items:
        if (
            raw.rule_id == "AV029"
            and raw.noreturn_call_groups
            and index is not None
            and _analyzer._all_groups_noreturn(raw.noreturn_call_groups, index)
        ):
            continue
        if config is not None and not config.is_rule_enabled(raw.rule_id, rel_posix):
            continue
        if mod.suppressions.is_suppressed(raw.line, raw.rule_id):
            continue
        spec = _V1_RULE_MAP[raw.rule_id]
        norm_expr = " ".join(raw.expression.split())
        occ_key = (rel_posix, raw.enclosing_qualname, raw.rule_id, raw.symbol or "", norm_expr)
        occ_index = occ_tracker.get(occ_key, 0)
        occ_tracker[occ_key] = occ_index + 1
        fingerprint = compute_fingerprint(
            rel_posix,
            raw.rule_id,
            raw.symbol,
            raw.expression,
            enclosing_qualname=raw.enclosing_qualname,
            occurrence_index=occ_index,
        )
        out.append(
            Diagnostic(
                rule_id=spec.id,
                rule_name=spec.name,
                message=raw.message,
                severity=spec.severity,
                category=spec.category,
                location=Location(
                    file=mod.file,
                    line=raw.line,
                    col=raw.col,
                    end_line=raw.end_line,
                    end_col=raw.end_col,
                ),
                symbol=raw.symbol,
                suggestion=raw.suggestion,
                call_chain=(),
                fingerprint=fingerprint,
                enclosing_qualname=raw.enclosing_qualname,
                occurrence_index=occ_index,
            )
        )
    out.sort(key=lambda d: d.sort_key())
    return out


# ---------------------------------------------------------------------------
# AV026: asyncio.run / anyio.run / trio.run inside async def
# ---------------------------------------------------------------------------


def _collect_av026_raw(
    func_node: ast.AsyncFunctionDef,
    fn: FunctionInfo,
    mod: ModuleInfo,
) -> list[RawIntraDiagnostic]:
    out: list[RawIntraDiagnostic] = []
    for node in _scope_nodes(func_node):
        if not isinstance(node, ast.Call):
            continue
        raw = expr_to_dotted(node.func)
        if not raw:
            continue
        resolved = _resolve_dotted_in_mod(raw, mod)
        if resolved not in _EVENT_LOOP_RUN_TARGETS:
            continue
        out.append(
            _make_raw(
                "AV026",
                node,
                mod,
                fn,
                message=(
                    f"`{resolved}()` called inside async function `{fn.name}` "
                    "will raise `RuntimeError` when an event loop is already running"
                ),
                symbol=resolved,
                suggestion=(
                    "Await the underlying coroutine directly instead of starting a new loop."
                ),
                fallback_expr=f"{resolved}(...)",
            )
        )
    return out


# ---------------------------------------------------------------------------
# AV027: busy-wait sleep(0) spin loop
# ---------------------------------------------------------------------------


def _is_zero_sleep_call(expr: ast.AST, mod: ModuleInfo) -> str | None:
    if not isinstance(expr, ast.Call):
        return None
    raw = expr_to_dotted(expr.func)
    if not raw:
        return None
    resolved = _resolve_dotted_in_mod(raw, mod)
    if resolved not in _SLEEP_TARGETS:
        return None
    delay_node: ast.AST | None = expr.args[0] if expr.args else None
    if delay_node is None:
        for kw in expr.keywords:
            if kw.arg == "delay":
                delay_node = kw.value
                break
    if (
        isinstance(delay_node, ast.Constant)
        and isinstance(delay_node.value, (int, float))
        and not isinstance(delay_node.value, bool)
        and delay_node.value == 0
    ):
        return resolved
    return None


def _loop_has_non_sleep0_suspension(
    loop_stmt: ast.While, mod: ModuleInfo
) -> tuple[bool, str | None]:
    """Return `(is_sleep_zero_only, sleep_symbol)` for *loop_stmt*."""
    saw_sleep_zero: str | None = None
    stack: list[ast.AST] = [loop_stmt.test, *loop_stmt.body]
    while stack:
        cur = stack.pop()
        if isinstance(cur, _NESTED_SCOPE_NODES):
            continue
        if isinstance(cur, (ast.AsyncWith, ast.AsyncFor)) or (
            isinstance(cur, ast.comprehension) and cur.is_async
        ):
            return False, None
        if isinstance(cur, ast.Await):
            sleep_sym = _is_zero_sleep_call(cur.value, mod)
            if sleep_sym is None:
                return False, None
            saw_sleep_zero = sleep_sym
            continue
        stack.extend(ast.iter_child_nodes(cur))
    return (saw_sleep_zero is not None), saw_sleep_zero


def _collect_av027_raw(
    func_node: ast.AsyncFunctionDef,
    fn: FunctionInfo,
    cfg: ControlFlowGraph,
    mod: ModuleInfo,
) -> list[RawIntraDiagnostic]:
    reach = reachable_blocks(cfg)
    back_edges = detect_back_edges(cfg)
    looping_headers = {dst for src, dst in back_edges if src in reach and dst in reach}
    if not looping_headers:
        return []

    out: list[RawIntraDiagnostic] = []
    seen: set[tuple[int, int]] = set()
    for header_id, (loop_stmt, _after_id) in cfg.loop_headers.items():
        if not isinstance(loop_stmt, ast.While) or header_id not in looping_headers:
            continue
        is_spin, sleep_sym = _loop_has_non_sleep0_suspension(loop_stmt, mod)
        if not is_spin or sleep_sym is None:
            continue
        key = (loop_stmt.lineno, loop_stmt.col_offset + 1)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            _make_raw(
                "AV027",
                loop_stmt,
                mod,
                fn,
                message=(
                    f"`while` loop in `{fn.name}` only awaits `{sleep_sym}(0)`, "
                    "spinning the event loop without real I/O or backoff"
                ),
                symbol=sleep_sym,
                suggestion=(
                    "Await an `asyncio.Event` / `Condition` / `Queue` or sleep with a positive "
                    "backoff duration."
                ),
                fallback_expr=f"while ...: await {sleep_sym}(0)",
            )
        )
    return out


# ---------------------------------------------------------------------------
# AV028: asyncio.shield() wrapping raw coroutine
# ---------------------------------------------------------------------------


def _collect_av028_raw(
    func_node: ast.AsyncFunctionDef,
    fn: FunctionInfo,
    mod: ModuleInfo,
    index: ProjectIndex | None,
) -> list[RawIntraDiagnostic]:
    out: list[RawIntraDiagnostic] = []
    for node in _scope_nodes(func_node):
        if not isinstance(node, ast.Call):
            continue
        raw = expr_to_dotted(node.func)
        if not raw:
            continue
        resolved = _resolve_dotted_in_mod(raw, mod)
        if resolved not in _SHIELD_TARGETS or not node.args:
            continue
        arg = node.args[0]
        if not isinstance(arg, ast.Call):
            continue
        arg_raw = expr_to_dotted(arg.func) or ""
        arg_resolved = _resolve_dotted_in_mod(arg_raw, mod) if arg_raw else ""
        arg_base = arg_resolved.rsplit(".", maxsplit=1)[-1]
        if arg_base in _TASK_WRAPPER_NAMES:
            continue
        if index is not None and arg_raw:
            target_fn = index.functions.get(arg_resolved)
            if target_fn is None and "." not in arg_raw:
                target_fn = index.functions.get(f"{mod.module_name}.{arg_raw}")
            if target_fn is None and fn.class_qualname and arg_raw.startswith("self."):
                method_name = arg_raw.split(".", maxsplit=1)[1]
                target_fn = index.functions.get(f"{fn.class_qualname}.{method_name}")
            if target_fn is not None and not _is_coroutine_producer(target_fn):
                continue

        out.append(
            _make_raw(
                "AV028",
                node,
                mod,
                fn,
                message=(
                    f"`asyncio.shield()` in `{fn.name}` wraps raw coroutine call "
                    f"`{arg_raw or '...'}` without a retained `Task` handle"
                ),
                symbol="asyncio.shield",
                suggestion=(
                    "Create and retain `task = asyncio.create_task(...)` before passing `task` to "
                    "`asyncio.shield(task)`."
                ),
                fallback_expr=f"asyncio.shield({arg_raw or '...'})",
            )
        )
    return out


# ---------------------------------------------------------------------------
# AV029: swallowing CancelledError / BaseException without raise
# ---------------------------------------------------------------------------


def _aexit_handler_returns_only_falsy(stmts: Sequence[ast.stmt]) -> bool:
    """Return True when inside `__aexit__` and all returns in *stmts* are falsy (`None`/`False`)."""
    stack: list[ast.AST] = list(stmts)
    while stack:
        cur = stack.pop()
        if isinstance(cur, _NESTED_DEF_NODES):
            continue
        if isinstance(cur, ast.Return):
            val = cur.value
            if val is None:
                continue
            if isinstance(val, ast.Constant) and (val.value is None or val.value is False):
                continue
            return False
        stack.extend(ast.iter_child_nodes(cur))
    return True


def _collect_av029_raw(
    func_node: ast.AsyncFunctionDef,
    fn: FunctionInfo,
    mod: ModuleInfo,
) -> list[RawIntraDiagnostic]:
    from asyncvet import analyzer as _analyzer

    out: list[RawIntraDiagnostic] = []
    is_aexit = fn.name == "__aexit__"
    external_names = frozenset(
        name
        for node in _scope_nodes(func_node)
        if isinstance(node, (ast.Global, ast.Nonlocal))
        for name in node.names
    )

    def _walk_stmts(
        stmts: Sequence[ast.stmt],
        trailing_slices: tuple[list[ast.stmt], ...],
        entered_cm_vars: dict[str, tuple[str, bool]] | None = None,
    ) -> None:
        local_entered_cms: dict[str, tuple[str, bool]] = dict(entered_cm_vars or {})
        for idx, node in enumerate(stmts):
            after = list(stmts[idx + 1 :])
            next_trailing = (after, *trailing_slices) if after else trailing_slices
            _analyzer._update_entered_cm_vars(node, local_entered_cms)
            if isinstance(node, (ast.With, ast.AsyncWith)):
                _walk_stmts(node.body, next_trailing, local_entered_cms)
            elif isinstance(node, ast.If):
                _walk_stmts(node.body, next_trailing, local_entered_cms)
                _walk_stmts(node.orelse, next_trailing, local_entered_cms)
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
                _walk_stmts(node.body, (), local_entered_cms)
                _walk_stmts(node.orelse, next_trailing, local_entered_cms)
            elif isinstance(node, ast.Match):
                for case in node.cases:
                    _walk_stmts(case.body, next_trailing, local_entered_cms)
            elif isinstance(node, (ast.Try, ast.TryStar)):
                for handler in node.handlers:
                    if is_aexit and _aexit_handler_returns_only_falsy(handler.body):
                        _walk_stmts(handler.body, next_trailing, local_entered_cms)
                        continue
                    unsafe = _analyzer._evaluate_cancellation_handler(
                        node,
                        handler,
                        next_trailing,
                        mod,
                        fn,
                        finalbody=list(node.finalbody),
                        external_names=external_names,
                        entered_cm_vars=local_entered_cms,
                    )
                    if unsafe is not None:
                        exc_label, req_groups = unsafe
                        out.append(
                            _make_raw(
                                "AV029",
                                handler,
                                mod,
                                fn,
                                message=(
                                    f"Handler in `{fn.name}` swallows `{exc_label}` "
                                    "without re-raising"
                                ),
                                symbol=exc_label,
                                suggestion=(
                                    "Re-raise with `raise` after cleanup so cancellation "
                                    "propagates."
                                ),
                                fallback_expr=f"except {exc_label}:",
                                noreturn_call_groups=req_groups,
                            )
                        )
                    _walk_stmts(handler.body, next_trailing)
                _walk_stmts(node.body, next_trailing)
                _walk_stmts(node.orelse, next_trailing)
                _walk_stmts(node.finalbody, ())

    _walk_stmts(func_node.body, ())
    return out


# ---------------------------------------------------------------------------
# AV030: module-level mutable state mutated across await
# ---------------------------------------------------------------------------


def _is_mutable_container_expr(expr: ast.AST | None, mod: ModuleInfo) -> bool:
    if expr is None:
        return False
    if isinstance(expr, (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)):
        return True
    if isinstance(expr, ast.Call):
        raw = expr_to_dotted(expr.func)
        if not raw:
            return False
        resolved = _resolve_dotted_in_mod(raw, mod)
        return raw in _MUTABLE_GLOBAL_CONSTRUCTORS or resolved in _MUTABLE_GLOBAL_CONSTRUCTORS
    return False


def _is_mutable_container_annotation(ann: ast.AST) -> bool:
    for sub in ast.walk(ann):
        name = sub.attr if isinstance(sub, ast.Attribute) else getattr(sub, "id", "")
        if name in {
            "dict",
            "Dict",
            "list",
            "List",
            "set",
            "Set",
            "defaultdict",
            "deque",
            "MutableMapping",
            "MutableSequence",
            "MutableSet",
        }:
            return True
    return False


def _module_mutable_globals(mod: ModuleInfo) -> dict[str, bool]:
    """Return `{var_name: is_upper_snake}` for module-level mutable containers."""
    if mod.tree is None:
        return {}
    out: dict[str, bool] = {}
    for stmt in mod.tree.body:
        if isinstance(stmt, ast.Assign):
            if _is_mutable_container_expr(stmt.value, mod):
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        out[tgt.id] = (tgt.id.isupper() and "_" in tgt.id) or tgt.id.isupper()
        elif (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and (
                _is_mutable_container_expr(stmt.value, mod)
                or _is_mutable_container_annotation(stmt.annotation)
            )
        ):
            name = stmt.target.id
            out[name] = name.isupper()
    return out


def _module_has_mutable_globals(mod: ModuleInfo) -> bool:
    if mod.tree is not None:
        return bool(_module_mutable_globals(mod))
    return bool(mod.module_var_types)


def _static_int_value(node: ast.AST, int_consts: dict[str, int]) -> int | None:
    if isinstance(node, ast.Constant):
        return node.value if type(node.value) is int else None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        inner = _static_int_value(node.operand, int_consts)
        if inner is None:
            return None
        return inner if isinstance(node.op, ast.UAdd) else -inner
    if isinstance(node, ast.Name):
        return int_consts.get(node.id)
    return None


def _resolve_mutex_call(
    call: ast.Call,
    mod: ModuleInfo,
    int_consts: dict[str, int],
) -> bool:
    if any(isinstance(arg, ast.Starred) for arg in call.args):
        return False
    if any(kw.arg is None for kw in call.keywords):
        return False
    raw = expr_to_dotted(call.func)
    if not raw:
        return False
    resolved = _resolve_dotted_in_mod(raw, mod)
    if resolved in _ASYNC_LOCK_CTORS:
        return not call.args and not call.keywords
    if resolved in _ASYNC_SEMAPHORE_CTORS:
        if not call.args and not call.keywords:
            return True
        if len(call.args) > 1:
            return False
        cap_node: ast.AST | None = call.args[0] if call.args else None
        for kw in call.keywords:
            if kw.arg not in {"value", "initial_value"} or cap_node is not None:
                return False
            cap_node = kw.value
        return cap_node is not None and _static_int_value(cap_node, int_consts) == 1
    if resolved in _ASYNC_CAPACITY_LIMITER_CTORS:
        if len(call.args) > 1:
            return False
        cap_node = call.args[0] if call.args else None
        for kw in call.keywords:
            if kw.arg != "total_tokens" or cap_node is not None:
                return False
            cap_node = kw.value
        return cap_node is not None and _static_int_value(cap_node, int_consts) == 1
    return False


def _resolve_lock_annotation(ann: ast.AST, mod: ModuleInfo) -> bool:
    dotted = expr_to_dotted(ann)
    if not dotted:
        return False
    return _resolve_dotted_in_mod(dotted, mod) in _ASYNC_LOCK_CTORS


def _target_names(target: ast.AST) -> set[str]:
    names: set[str] = set()
    stack: list[ast.AST] = [target]
    while stack:
        cur = stack.pop()
        if isinstance(cur, ast.Name):
            names.add(cur.id)
        elif isinstance(cur, (ast.Tuple, ast.List, ast.Starred)):
            stack.extend(ast.iter_child_nodes(cur))
    return names


def _collect_module_int_consts(mod: ModuleInfo) -> dict[str, int]:
    if mod.tree is None:
        return {}
    consts: dict[str, int] = {}
    tainted: set[str] = set()

    def _invalidate_branch(stmts: Sequence[ast.stmt]) -> None:
        for st in stmts:
            for sub in ast.walk(st):
                if isinstance(sub, ast.Assign):
                    for tgt in sub.targets:
                        tainted.update(_target_names(tgt))
                elif isinstance(sub, (ast.AnnAssign, ast.AugAssign)):
                    tainted.update(_target_names(sub.target))

    for stmt in mod.tree.body:
        if isinstance(stmt, ast.Assign):
            val = _static_int_value(stmt.value, consts)
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name) and val is not None and tgt.id not in tainted:
                    consts[tgt.id] = val
                else:
                    for name in _target_names(tgt):
                        consts.pop(name, None)
                        tainted.add(name)
        elif isinstance(stmt, ast.AnnAssign):
            if stmt.value is not None:
                val = _static_int_value(stmt.value, consts)
                if (
                    isinstance(stmt.target, ast.Name)
                    and val is not None
                    and stmt.target.id not in tainted
                ):
                    consts[stmt.target.id] = val
                else:
                    for name in _target_names(stmt.target):
                        consts.pop(name, None)
                        tainted.add(name)
        elif isinstance(stmt, ast.AugAssign):
            for name in _target_names(stmt.target):
                consts.pop(name, None)
                tainted.add(name)
        elif isinstance(
            stmt, (ast.If, ast.Try, ast.TryStar, ast.Match, ast.For, ast.AsyncFor, ast.While)
        ):
            _invalidate_branch([stmt])
            for name in list(consts):
                if name in tainted:
                    consts.pop(name, None)
    return consts


def _eval_module_mutex_expr(
    expr: ast.AST,
    env: dict[str, bool],
    mod: ModuleInfo,
    int_consts: dict[str, int],
) -> bool:
    if isinstance(expr, ast.Call):
        return _resolve_mutex_call(expr, mod, int_consts)
    if isinstance(expr, ast.Name):
        return env.get(expr.id, False)
    if isinstance(expr, ast.IfExp):
        return _eval_module_mutex_expr(expr.body, env, mod, int_consts) and _eval_module_mutex_expr(
            expr.orelse, env, mod, int_consts
        )
    return False


def _merge_mutex_envs(envs: Sequence[dict[str, bool]]) -> dict[str, bool]:
    if not envs:
        return {}
    keys: set[str] = set()
    for e in envs:
        keys.update(e)
    return {k: all(e.get(k, False) for e in envs) for k in keys}


def _collect_stmt_target_names(stmts: Sequence[ast.stmt]) -> set[str]:
    names: set[str] = set()
    for st in stmts:
        stack: list[ast.AST] = [st]
        while stack:
            cur = stack.pop()
            if isinstance(cur, _NESTED_SCOPE_NODES):
                continue
            if isinstance(cur, ast.Assign):
                for tgt in cur.targets:
                    names.update(_target_names(tgt))
            elif isinstance(cur, (ast.AnnAssign, ast.AugAssign)):
                names.update(_target_names(cur.target))
            elif isinstance(cur, ast.Delete):
                for tgt in cur.targets:
                    names.update(_target_names(tgt))
            elif isinstance(cur, (ast.For, ast.AsyncFor)):
                names.update(_target_names(cur.target))
            elif isinstance(cur, (ast.With, ast.AsyncWith)):
                for item in cur.items:
                    if item.optional_vars is not None:
                        names.update(_target_names(item.optional_vars))
            elif isinstance(cur, ast.ExceptHandler) and cur.name:
                names.add(cur.name)
            elif isinstance(cur, ast.NamedExpr) and isinstance(cur.target, ast.Name):
                names.add(cur.target.id)
            stack.extend(ast.iter_child_nodes(cur))
    return names


def _collect_module_mutex_state(
    mod: ModuleInfo,
    int_consts: dict[str, int],
) -> tuple[set[str], dict[str, set[str]]]:
    if mod.tree is None:
        return set(), {}

    def _walk_block(stmts: Sequence[ast.stmt], env: dict[str, bool]) -> dict[str, bool]:
        cur_env = dict(env)
        for stmt in stmts:
            if isinstance(stmt, ast.Assign):
                is_mutex = _eval_module_mutex_expr(stmt.value, cur_env, mod, int_consts)
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        cur_env[tgt.id] = is_mutex
                    else:
                        for name in _target_names(tgt):
                            cur_env[name] = False
            elif isinstance(stmt, ast.AnnAssign):
                if stmt.value is not None:
                    is_mutex = _eval_module_mutex_expr(stmt.value, cur_env, mod, int_consts)
                    if isinstance(stmt.target, ast.Name):
                        cur_env[stmt.target.id] = is_mutex
                    else:
                        for name in _target_names(stmt.target):
                            cur_env[name] = False
                elif (
                    isinstance(stmt.target, ast.Name)
                    and _resolve_lock_annotation(stmt.annotation, mod)
                    and stmt.target.id not in cur_env
                ):
                    # Bare annotation `lock: asyncio.Lock` only qualifies when not reassigned later.
                    cur_env[stmt.target.id] = True
            elif isinstance(stmt, ast.AugAssign):
                for name in _target_names(stmt.target):
                    cur_env[name] = False
            elif isinstance(stmt, ast.Delete):
                for tgt in stmt.targets:
                    for name in _target_names(tgt):
                        cur_env[name] = False
            elif isinstance(stmt, ast.If):
                then_env = _walk_block(stmt.body, cur_env)
                else_env = _walk_block(stmt.orelse, cur_env) if stmt.orelse else dict(cur_env)
                cur_env = _merge_mutex_envs([then_env, else_env])
            elif isinstance(stmt, (ast.Try, ast.TryStar)):
                branches = [
                    _walk_block([*stmt.body, *stmt.orelse], cur_env),
                    *(_walk_block(h.body, cur_env) for h in stmt.handlers),
                ]
                merged = _merge_mutex_envs(branches)
                cur_env = _walk_block(stmt.finalbody, merged) if stmt.finalbody else merged
            elif isinstance(stmt, ast.Match):
                has_wildcard = any(
                    isinstance(case.pattern, ast.MatchAs)
                    and case.pattern.pattern is None
                    and case.guard is None
                    for case in stmt.cases
                )
                branches = [_walk_block(case.body, cur_env) for case in stmt.cases]
                if not has_wildcard:
                    branches.append(dict(cur_env))
                cur_env = _merge_mutex_envs(branches)
            elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
                for name in _collect_stmt_target_names([stmt]):
                    cur_env[name] = False
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    if item.optional_vars is not None:
                        for name in _target_names(item.optional_vars):
                            cur_env[name] = False
                cur_env = _walk_block(stmt.body, cur_env)
        return cur_env

    module_env = _walk_block(mod.tree.body, {})
    module_mutexes = {k for k, v in module_env.items() if v}

    class_mutex_attrs: dict[str, set[str]] = {}
    for stmt in mod.tree.body:
        if not isinstance(stmt, ast.ClassDef):
            continue
        cls_env = _walk_block(stmt.body, {})
        attrs = {k for k, v in cls_env.items() if v}
        # Drop any class attribute reassigned via self/cls/ClassName inside methods.
        for member in stmt.body:
            if not isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in _scope_nodes(member):
                targets: list[ast.AST] = []
                if isinstance(node, ast.Assign):
                    targets.extend(node.targets)
                elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
                    targets.append(node.target)
                elif isinstance(node, ast.Delete):
                    targets.extend(node.targets)
                for tgt in targets:
                    if (
                        isinstance(tgt, ast.Attribute)
                        and isinstance(tgt.value, ast.Name)
                        and tgt.value.id in {"self", "cls", stmt.name}
                    ):
                        attrs.discard(tgt.attr)
        if attrs:
            class_mutex_attrs[stmt.name] = attrs

    return module_mutexes, class_mutex_attrs


def _find_enclosing_class_name(func_node: ast.AsyncFunctionDef, mod: ModuleInfo) -> str | None:
    if mod.tree is None:
        return None
    target_id = id(func_node)
    stack: list[tuple[ast.AST, str | None]] = [(mod.tree, None)]
    while stack:
        cur, cls_name = stack.pop()
        if id(cur) == target_id:
            return cls_name
        next_cls = cur.name if isinstance(cur, ast.ClassDef) else cls_name
        for child in ast.iter_child_nodes(cur):
            stack.append((child, next_cls))
    return None


def _expr_is_shared_mutex(
    expr: ast.AST,
    env: dict[str, bool],
    class_mutex_attrs: dict[str, set[str]],
    enclosing_class: str | None,
) -> bool:
    if isinstance(expr, ast.Name):
        return env.get(expr.id, False)
    if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
        owner = expr.value.id
        if owner in {"self", "cls"} and enclosing_class is not None:
            return expr.attr in class_mutex_attrs.get(enclosing_class, set())
        if owner in class_mutex_attrs:
            return expr.attr in class_mutex_attrs[owner]
        return False
    if isinstance(expr, ast.IfExp):
        return _expr_is_shared_mutex(
            expr.body, env, class_mutex_attrs, enclosing_class
        ) and _expr_is_shared_mutex(expr.orelse, env, class_mutex_attrs, enclosing_class)
    return False


def _is_async_lock_cm(expr: ast.AST, mod: ModuleInfo) -> bool:
    """Return True if *expr* refers to a statically proven module-level shared mutex."""
    int_consts = _collect_module_int_consts(mod)
    module_mutexes, class_mutex_attrs = _collect_module_mutex_state(mod, int_consts)
    env = {name: True for name in module_mutexes}
    return _expr_is_shared_mutex(expr, env, class_mutex_attrs, None)


def _local_rebound_names(func_node: ast.AsyncFunctionDef) -> set[str]:
    rebound: set[str] = {
        a.arg
        for a in (
            *func_node.args.posonlyargs,
            *func_node.args.args,
            *func_node.args.kwonlyargs,
        )
    }
    if func_node.args.vararg is not None:
        rebound.add(func_node.args.vararg.arg)
    if func_node.args.kwarg is not None:
        rebound.add(func_node.args.kwarg.arg)
    global_names: set[str] = set()
    for node in _scope_nodes(func_node):
        if isinstance(node, ast.Global):
            global_names.update(node.names)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name):
                    rebound.add(tgt.id)
        elif isinstance(node, (ast.AnnAssign, ast.For, ast.AsyncFor)) and isinstance(
            node.target, ast.Name
        ):
            rebound.add(node.target.id)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if isinstance(item.optional_vars, ast.Name):
                    rebound.add(item.optional_vars.id)
    return rebound - global_names


def _has_await_node(expr: ast.AST) -> bool:
    stack: list[ast.AST] = [expr]
    while stack:
        cur = stack.pop()
        if isinstance(cur, _NESTED_SCOPE_NODES):
            continue
        if isinstance(cur, ast.Await):
            return True
        stack.extend(ast.iter_child_nodes(cur))
    return False


def _expr_global_reads_and_muts(
    node: ast.AST,
    tracked: set[str],
    global_decls: set[str],
) -> tuple[set[str], set[str], bool]:
    """Return `(reads, mutations, has_await)` within *node*'s own scope."""
    reads: set[str] = set()
    muts: set[str] = set()
    has_await = False

    def _walk(cur: ast.AST) -> None:
        nonlocal has_await
        if isinstance(cur, _NESTED_SCOPE_NODES):
            return
        if isinstance(cur, ast.Await):
            has_await = True
        elif isinstance(cur, ast.Delete):
            for tgt in cur.targets:
                if (
                    isinstance(tgt, ast.Subscript)
                    and isinstance(tgt.value, ast.Name)
                    and tgt.value.id in tracked
                ):
                    muts.add(tgt.value.id)
                    _walk(tgt.slice)
                    return
        elif isinstance(cur, ast.Assign):
            _walk(cur.value)
            for tgt in cur.targets:
                if isinstance(tgt, ast.Name) and tgt.id in global_decls and tgt.id in tracked:
                    muts.add(tgt.id)
                elif (
                    isinstance(tgt, ast.Subscript)
                    and isinstance(tgt.value, ast.Name)
                    and tgt.value.id in tracked
                ):
                    muts.add(tgt.value.id)
                    _walk(tgt.slice)
            return
        elif isinstance(cur, ast.AugAssign):
            _walk(cur.value)
            tgt = cur.target
            if isinstance(tgt, ast.Name) and tgt.id in global_decls and tgt.id in tracked:
                reads.add(tgt.id)
                muts.add(tgt.id)
            elif (
                isinstance(tgt, ast.Subscript)
                and isinstance(tgt.value, ast.Name)
                and tgt.value.id in tracked
            ):
                reads.add(tgt.value.id)
                muts.add(tgt.value.id)
                _walk(tgt.slice)
            return
        elif isinstance(cur, ast.Call):
            fn = cur.func
            if (
                isinstance(fn, ast.Attribute)
                and isinstance(fn.value, ast.Name)
                and fn.value.id in tracked
            ):
                gname = fn.value.id
                if fn.attr in _MUTATING_METHODS:
                    muts.add(gname)
                elif fn.attr in _READ_CONTAINER_METHODS:
                    reads.add(gname)
                for a in cur.args:
                    _walk(a)
                for kw in cur.keywords:
                    _walk(kw.value)
                return
        elif isinstance(cur, ast.Subscript) and isinstance(cur.value, ast.Name):
            if cur.value.id in tracked and isinstance(cur.ctx, ast.Load):
                reads.add(cur.value.id)
                _walk(cur.slice)
                return
        elif isinstance(cur, ast.Name) and isinstance(cur.ctx, ast.Load) and cur.id in tracked:
            reads.add(cur.id)
            return

        for child in ast.iter_child_nodes(cur):
            _walk(child)

    _walk(node)
    return reads, muts, has_await


def _protected_lock_nodes(func_node: ast.AsyncFunctionDef, mod: ModuleInfo) -> set[int]:
    """Return `id(stmt)` for statements inside a proven shared-mutex `async with` block."""
    int_consts = _collect_module_int_consts(mod)
    module_mutexes, class_mutex_attrs = _collect_module_mutex_state(mod, int_consts)
    enclosing_class = _find_enclosing_class_name(func_node, mod)
    protected: set[int] = set()

    def _mark_subtree(node: ast.AST) -> None:
        stack: list[ast.AST] = [node]
        while stack:
            cur = stack.pop()
            if isinstance(cur, _NESTED_DEF_NODES):
                continue
            protected.add(id(cur))
            stack.extend(ast.iter_child_nodes(cur))

    def _invalidate_walrus(expr: ast.AST, env: dict[str, bool]) -> None:
        for sub in ast.walk(expr):
            if isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                env[sub.target.id] = False

    def _walk_block(stmts: Sequence[ast.stmt], env: dict[str, bool]) -> dict[str, bool]:
        cur_env = dict(env)
        for stmt in stmts:
            if isinstance(stmt, _NESTED_DEF_NODES):
                continue
            if isinstance(stmt, ast.AsyncWith):
                for item in stmt.items:
                    _invalidate_walrus(item.context_expr, cur_env)
                if any(
                    _expr_is_shared_mutex(
                        item.context_expr, cur_env, class_mutex_attrs, enclosing_class
                    )
                    for item in stmt.items
                ):
                    _mark_subtree(stmt)
                    for item in stmt.items:
                        if item.optional_vars is not None:
                            for name in _target_names(item.optional_vars):
                                cur_env[name] = False
                    # Rebindings inside the protected block still affect statements after it.
                    for name in _collect_stmt_target_names(stmt.body):
                        cur_env[name] = False
                    continue
                body_env = dict(cur_env)
                for item in stmt.items:
                    if item.optional_vars is not None:
                        for name in _target_names(item.optional_vars):
                            body_env[name] = False
                cur_env = _walk_block(stmt.body, body_env)
            elif isinstance(stmt, ast.With):
                for item in stmt.items:
                    _invalidate_walrus(item.context_expr, cur_env)
                    if item.optional_vars is not None:
                        for name in _target_names(item.optional_vars):
                            cur_env[name] = False
                cur_env = _walk_block(stmt.body, cur_env)
            elif isinstance(stmt, ast.Assign):
                _invalidate_walrus(stmt.value, cur_env)
                is_mutex = _expr_is_shared_mutex(
                    stmt.value, cur_env, class_mutex_attrs, enclosing_class
                )
                for tgt in stmt.targets:
                    if isinstance(tgt, ast.Name):
                        cur_env[tgt.id] = is_mutex
                    else:
                        for name in _target_names(tgt):
                            cur_env[name] = False
            elif isinstance(stmt, ast.AnnAssign):
                if stmt.value is not None:
                    _invalidate_walrus(stmt.value, cur_env)
                    is_mutex = _expr_is_shared_mutex(
                        stmt.value, cur_env, class_mutex_attrs, enclosing_class
                    )
                    if isinstance(stmt.target, ast.Name):
                        cur_env[stmt.target.id] = is_mutex
                    else:
                        for name in _target_names(stmt.target):
                            cur_env[name] = False
            elif isinstance(stmt, ast.AugAssign):
                _invalidate_walrus(stmt.value, cur_env)
                for name in _target_names(stmt.target):
                    cur_env[name] = False
            elif isinstance(stmt, ast.Delete):
                for tgt in stmt.targets:
                    for name in _target_names(tgt):
                        cur_env[name] = False
            elif isinstance(stmt, ast.If):
                _invalidate_walrus(stmt.test, cur_env)
                then_env = _walk_block(stmt.body, cur_env)
                else_env = _walk_block(stmt.orelse, cur_env) if stmt.orelse else dict(cur_env)
                cur_env = _merge_mutex_envs([then_env, else_env])
            elif isinstance(stmt, (ast.Try, ast.TryStar)):
                body_env = _walk_block(stmt.body, cur_env)
                else_env = _walk_block(stmt.orelse, body_env) if stmt.orelse else body_env
                handler_envs: list[dict[str, bool]] = []
                for handler in stmt.handlers:
                    h_base = dict(cur_env)
                    if handler.name:
                        h_base[handler.name] = False
                    handler_envs.append(_walk_block(handler.body, h_base))
                merged = _merge_mutex_envs([else_env, *handler_envs])
                cur_env = _walk_block(stmt.finalbody, merged) if stmt.finalbody else merged
            elif isinstance(stmt, ast.Match):
                _invalidate_walrus(stmt.subject, cur_env)
                has_wildcard = any(
                    isinstance(case.pattern, ast.MatchAs)
                    and case.pattern.pattern is None
                    and case.guard is None
                    for case in stmt.cases
                )
                branches: list[dict[str, bool]] = []
                for case in stmt.cases:
                    if case.guard is not None:
                        _invalidate_walrus(case.guard, cur_env)
                    branches.append(_walk_block(case.body, cur_env))
                if not has_wildcard:
                    branches.append(dict(cur_env))
                cur_env = _merge_mutex_envs(branches)
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                _invalidate_walrus(stmt.iter, cur_env)
                loop_env = dict(cur_env)
                for name in _collect_stmt_target_names([stmt]):
                    loop_env[name] = False
                _walk_block(stmt.body, loop_env)
                if stmt.orelse:
                    _walk_block(stmt.orelse, loop_env)
                cur_env = loop_env
            elif isinstance(stmt, ast.While):
                _invalidate_walrus(stmt.test, cur_env)
                loop_env = dict(cur_env)
                for name in _collect_stmt_target_names(stmt.body):
                    loop_env[name] = False
                _walk_block(stmt.body, loop_env)
                if stmt.orelse:
                    _walk_block(stmt.orelse, loop_env)
                cur_env = loop_env
            else:
                _invalidate_walrus(stmt, cur_env)
        return cur_env

    init_env = {name: True for name in module_mutexes}
    for arg in (
        *func_node.args.posonlyargs,
        *func_node.args.args,
        *func_node.args.kwonlyargs,
    ):
        init_env[arg.arg] = False
    if func_node.args.vararg is not None:
        init_env[func_node.args.vararg.arg] = False
    if func_node.args.kwarg is not None:
        init_env[func_node.args.kwarg.arg] = False

    _walk_block(func_node.body, init_env)
    return protected


def _collect_av030_raw(
    func_node: ast.AsyncFunctionDef,
    fn: FunctionInfo,
    cfg: ControlFlowGraph,
    mod: ModuleInfo,
) -> list[RawIntraDiagnostic]:
    mutable_globals = _module_mutable_globals(mod)
    global_decls: set[str] = set()
    for node in _scope_nodes(func_node):
        if isinstance(node, ast.Global):
            global_decls.update(node.names)

    shadowed = _local_rebound_names(func_node)
    tracked = (set(mutable_globals) | global_decls) - shadowed
    if not tracked:
        return []

    protected = _protected_lock_nodes(func_node, mod)
    reach = reachable_blocks(cfg)

    # State: tuple of (var, is_read_before_await, is_stale_across_await) sorted by var.
    State = tuple[tuple[str, bool, bool], ...]

    def _freeze(d: dict[str, list[bool]]) -> State:
        return tuple((k, v[0], v[1]) for k, v in sorted(d.items()) if v[0] or v[1])

    def _thaw(st: State) -> dict[str, list[bool]]:
        return {k: [r, s] for k, r, s in st}

    def _meet(states: list[State]) -> State:
        merged: dict[str, list[bool]] = {}
        for st in states:
            for k, r, s in st:
                bucket = merged.setdefault(k, [False, False])
                bucket[0] = bucket[0] or r
                bucket[1] = bucket[1] or s
        return tuple((k, v[0], v[1]) for k, v in sorted(merged.items()))

    in_states: dict[int, State] = {}
    out_states: dict[int, State] = {}
    wl: deque[int] = deque(sorted(reach))
    inq: set[int] = set(reach)
    budget = max(256, len(reach) * 8)
    iters = 0
    findings: dict[tuple[int, int, str], ast.AST] = {}

    while wl and iters < budget:
        iters += 1
        bid = wl.popleft()
        inq.discard(bid)
        if bid == cfg.entry_id:
            in_val: State = ()
        else:
            pvals = [
                out_states[p]
                for p in cfg.blocks[bid].preds
                if p in out_states and (p, bid) not in cfg.exc_edges
            ]
            in_val = _meet(pvals) if pvals else ()

        active = _thaw(in_val)
        for ev_kind, ev_node in cfg.blocks[bid].events:
            if id(ev_node) in protected:
                continue
            if ev_kind == "with_enter" and isinstance(ev_node, ast.AsyncWith):
                reads, muts, _ = _expr_global_reads_and_muts(ev_node, tracked, global_decls)
                for g in reads:
                    active.setdefault(g, [False, False])[0] = True
                for _g, flags in active.items():
                    if flags[0]:
                        flags[1] = True
                continue

            if ev_kind in {"if_test", "match_subject", "match_guard"}:
                reads, _muts, has_aw = _expr_global_reads_and_muts(ev_node, tracked, global_decls)
                for g in reads:
                    flags = active.setdefault(g, [False, False])
                    if flags[1] and not has_aw:
                        # Fresh re-check after await (double-checked locking / guard).
                        flags[1] = False
                    flags[0] = True
                if has_aw:
                    for flags in active.values():
                        if flags[0]:
                            flags[1] = True
                continue

            if ev_kind == "loop_head" and isinstance(ev_node, (ast.For, ast.AsyncFor, ast.While)):
                hdr = ev_node.iter if isinstance(ev_node, (ast.For, ast.AsyncFor)) else ev_node.test
                reads, _muts, has_aw = _expr_global_reads_and_muts(hdr, tracked, global_decls)
                for g in reads:
                    active.setdefault(g, [False, False])[0] = True
                if has_aw or isinstance(ev_node, ast.AsyncFor):
                    for flags in active.values():
                        if flags[0]:
                            flags[1] = True
                continue

            if ev_kind == "stmt" and isinstance(ev_node, ast.stmt):
                reads, muts, has_aw = _expr_global_reads_and_muts(ev_node, tracked, global_decls)
                # Direct `g[k] = await ...` or `g += await ...` (same-statement await + mutation)
                if muts and has_aw:
                    for g in muts:
                        findings[(ev_node.lineno, ev_node.col_offset + 1, g)] = ev_node
                for g in muts:
                    if active.get(g, [False, False])[1]:
                        findings[(ev_node.lineno, ev_node.col_offset + 1, g)] = ev_node
                for g in reads:
                    active.setdefault(g, [False, False])[0] = True
                if has_aw:
                    for flags in active.values():
                        if flags[0]:
                            flags[1] = True

        out_val = _freeze(active)
        if bid not in out_states or out_states[bid] != out_val or in_states.get(bid) != in_val:
            in_states[bid] = in_val
            out_states[bid] = out_val
            for succ in cfg.blocks[bid].succs:
                if succ in reach and succ not in inq:
                    wl.append(succ)
                    inq.add(succ)

    out: list[RawIntraDiagnostic] = []
    for (line, col, gname), node in sorted(findings.items()):
        _ = (line, col)
        out.append(
            _make_raw(
                "AV030",
                node,
                mod,
                fn,
                message=(
                    f"Module-level mutable global `{gname}` is read before `await` and mutated "
                    f"afterward in `{fn.name}` without an async lock"
                ),
                symbol=gname,
                suggestion=(
                    f"Protect reads and mutations of `{gname}` with an "
                    "`async with asyncio.Lock():` block."
                ),
                fallback_expr=f"{gname}...",
            )
        )
    return out


# ---------------------------------------------------------------------------
# AV031: unbounded asyncio.Queue in producer/worker loop
# ---------------------------------------------------------------------------


def _is_unbounded_queue_ctor(call: ast.Call, mod: ModuleInfo) -> str | None:
    raw = expr_to_dotted(call.func)
    if not raw:
        return None
    resolved = _resolve_dotted_in_mod(raw, mod)
    if resolved not in _QUEUE_CONSTRUCTORS:
        return None
    maxsize_expr: ast.AST | None = call.args[0] if call.args else None
    if maxsize_expr is None:
        for kw in call.keywords:
            if kw.arg == "maxsize":
                maxsize_expr = kw.value
                break
    if maxsize_expr is None:
        return resolved
    if isinstance(maxsize_expr, ast.Constant):
        if maxsize_expr.value is None:
            return resolved
        if (
            isinstance(maxsize_expr.value, int)
            and not isinstance(maxsize_expr.value, bool)
            and maxsize_expr.value <= 0
        ):
            return resolved
    return None


def _body_puts_var_in_loop(root: ast.AST, var_name: str, *, allow_nested_fns: bool) -> bool:
    """Return True if *root* calls `var_name.put(...)` / `.put_nowait(...)` inside a loop."""

    def _walk(node: ast.AST, in_loop: bool) -> bool:
        if isinstance(node, ast.ClassDef):
            return False
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            if not allow_nested_fns:
                return False
            return any(_walk(ch, False) for ch in ast.iter_child_nodes(node))
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While, ast.comprehension)):
            return any(_walk(child, True) for child in ast.iter_child_nodes(node))
        if (
            in_loop
            and isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"put", "put_nowait"}
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == var_name
        ):
            return True
        return any(_walk(child, in_loop) for child in ast.iter_child_nodes(node))

    return any(_walk(stmt, False) for stmt in getattr(root, "body", ()))


def _pipeline_worker_puts_in_loop(
    func_node: ast.AsyncFunctionDef,
    q_var: str,
    mod: ModuleInfo,
    index: ProjectIndex | None,
) -> bool:
    """Return True if *q_var* is passed into a worker function that puts into it in a loop."""
    fn_by_name = {fn.name: fn for fn in mod.functions if fn.node is not None}
    for node in _scope_nodes(func_node):
        if not isinstance(node, ast.Call):
            continue
        for pos_idx, arg in enumerate(node.args):
            if isinstance(arg, ast.Name) and arg.id == q_var:
                raw = expr_to_dotted(node.func) or ""
                resolved = _resolve_dotted_in_mod(raw, mod) if raw else ""
                target = index.functions.get(resolved) if index is not None else None
                if target is None:
                    target = fn_by_name.get(raw.rsplit(".", maxsplit=1)[-1])
                if target is not None and target.node is not None:
                    p_names = [
                        a.arg
                        for a in (*target.node.args.posonlyargs, *target.node.args.args)
                        if a.arg not in {"self", "cls"}
                    ]
                    if 0 <= pos_idx < len(p_names) and _body_puts_var_in_loop(
                        target.node, p_names[pos_idx], allow_nested_fns=True
                    ):
                        return True
    return False


def _collect_av031_raw(
    func_node: ast.AsyncFunctionDef,
    fn: FunctionInfo,
    mod: ModuleInfo,
    index: ProjectIndex | None,
) -> list[RawIntraDiagnostic]:
    queue_vars: dict[str, tuple[ast.Call, str]] = {}
    for node in _scope_nodes(func_node):
        target: ast.AST | None = None
        value: ast.expr | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.AnnAssign):
            target, value = node.target, node.value
        if isinstance(target, ast.Name) and isinstance(value, ast.Call):
            ctor = _is_unbounded_queue_ctor(value, mod)
            if ctor is not None:
                queue_vars[target.id] = (value, ctor)

    if not queue_vars:
        return []

    out: list[RawIntraDiagnostic] = []
    for var_name, (call_node, ctor) in queue_vars.items():
        if _body_puts_var_in_loop(
            func_node, var_name, allow_nested_fns=True
        ) or _pipeline_worker_puts_in_loop(func_node, var_name, mod, index):
            out.append(
                _make_raw(
                    "AV031",
                    call_node,
                    mod,
                    fn,
                    message=(
                        f"Unbounded `{ctor}` (`{var_name}`) used in a producer/worker loop "
                        f"in `{fn.name}` without `maxsize` backpressure"
                    ),
                    symbol=ctor,
                    suggestion=f"Pass a bounded `maxsize` (e.g. `{ctor}(maxsize=100)`).",
                    fallback_expr=f"{ctor}()",
                )
            )
    return out


# ---------------------------------------------------------------------------
# Public collection & evaluation entry points
# ---------------------------------------------------------------------------


def collect_v1_raw_diagnostics(
    func_node: ast.AsyncFunctionDef,
    fn: FunctionInfo,
    get_cfg: Callable[[], ControlFlowGraph],
    mod: ModuleInfo,
    index: ProjectIndex | None,
    rel_posix: str,
    *,
    hints: tuple[bool, bool, bool, bool, bool, bool] | None = None,
) -> list[RawIntraDiagnostic]:
    """Collect raw intra-procedural `AV026`-`AV031` diagnostics for *func_node*."""
    _ = rel_posix
    may026, may027, may028, may029, may030, may031 = (
        hints if hints is not None else has_v1_rule_hints(func_node, mod=mod)
    )
    out: list[RawIntraDiagnostic] = []
    if may026:
        out.extend(_collect_av026_raw(func_node, fn, mod))
    if may027:
        out.extend(_collect_av027_raw(func_node, fn, get_cfg(), mod))
    if may028:
        out.extend(_collect_av028_raw(func_node, fn, mod, index))
    if may029:
        out.extend(_collect_av029_raw(func_node, fn, mod))
    if may030:
        out.extend(_collect_av030_raw(func_node, fn, get_cfg(), mod))
    if may031:
        out.extend(_collect_av031_raw(func_node, fn, mod, index))
    return out


def evaluate_v1(
    index: ProjectIndex,
    config: AsyncVetConfig | None = None,
    *,
    target_rel_paths: set[str] | None = None,
) -> list[Diagnostic]:
    """Evaluate all v1.0.0 rules (`AV026`-`AV031`) across *index*."""
    out: list[Diagnostic] = []
    for mod in index.modules.values():
        if target_rel_paths is not None and mod.rel_posix not in target_rel_paths:
            continue
        m_hints = module_may_have_v1_hits(mod)
        if not any(m_hints):
            continue
        if not _ensure_tree(mod):
            continue
        raw_items: list[RawIntraDiagnostic] = []
        for fn in mod.functions:
            if not fn.is_async or not isinstance(fn.node, ast.AsyncFunctionDef):
                continue
            fn_node = fn.node
            fn_cfg: ControlFlowGraph | None = None

            def _get_cfg(target: ast.AsyncFunctionDef = fn_node) -> ControlFlowGraph:
                nonlocal fn_cfg
                if fn_cfg is None:
                    fn_cfg = build_cfg(target)
                return fn_cfg

            f_hints = has_v1_rule_hints(fn_node, mod=mod)
            combined = tuple(bool(a and b) for a, b in zip(m_hints, f_hints, strict=True))
            if not any(combined):
                continue
            raw_items.extend(
                collect_v1_raw_diagnostics(
                    fn_node,
                    fn,
                    _get_cfg,
                    mod,
                    index,
                    mod.rel_posix,
                    hints=(
                        combined[0],
                        combined[1],
                        combined[2],
                        combined[3],
                        combined[4],
                        combined[5],
                    ),
                )
            )
        out.extend(_raw_to_diagnostics(raw_items, mod, mod.rel_posix, config, index=index))
    out.sort(key=lambda d: d.sort_key())
    return out


__all__ = [
    "V1_RULE_SPECS",
    "collect_v1_raw_diagnostics",
    "evaluate_v1",
    "has_v1_rule_hints",
    "module_may_have_v1_hits",
]
