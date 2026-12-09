"""CFG-backed task lifecycle, blocking CM, and lock-deadlock rules (`AV020`-`AV022`)."""

from __future__ import annotations

import ast
import re
from collections import deque
from collections.abc import Iterable, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass

from asyncvet.cfg import ControlFlowGraph, build_cfg, reachable_blocks
from asyncvet.config import DEFAULT_MAX_DEPTH, AsyncVetConfig
from asyncvet.indexer import (
    ClassInfo,
    FunctionInfo,
    ModuleInfo,
    ProjectIndex,
    expr_to_dotted,
    extract_snippet,
)
from asyncvet.models import (
    CallHop,
    Category,
    Diagnostic,
    Location,
    RawIntraDiagnostic,
    RuleSpec,
    Severity,
    compute_fingerprint,
)

# ---------------------------------------------------------------------------
# Rule metadata specifications (AV020, AV021, AV022; AV014 remains reserved)
# ---------------------------------------------------------------------------

DEFAULT_AV022_MAX_DEPTH = 4

V060_RULE_SPECS: tuple[RuleSpec, ...] = (
    RuleSpec(
        id="AV020",
        name="fire-and-forget-task",
        severity=Severity.WARNING,
        category=Category.TASK_LIFECYCLE,
        summary="Background task created via `create_task()` without retaining a strong reference.",
        explanation=(
            "CPython's `asyncio` event loop retains only weak references to `Task` objects. "
            "Creating a task via `asyncio.create_task(...)` or `loop.create_task(...)` as a "
            "bare statement, or assigning it to a local variable that is dropped, overwritten, "
            "or left unretained along a control-flow branch, allows garbage collection to "
            "cancel or destroy the task mid-execution."
        ),
        bad_example=(
            "async def dispatch(job_id: str) -> None:\n    asyncio.create_task(run_job(job_id))"
        ),
        good_example=(
            "class Worker:\n"
            "    def __init__(self) -> None:\n"
            "        self._tasks: set[asyncio.Task[None]] = set()\n\n"
            "    async def dispatch(self, job_id: str) -> None:\n"
            "        task = asyncio.create_task(run_job(job_id))\n"
            "        self._tasks.add(task)\n"
            "        task.add_done_callback(self._tasks.discard)"
        ),
    ),
    RuleSpec(
        id="AV021",
        name="sync-context-manager-in-async",
        severity=Severity.WARNING,
        category=Category.BLOCKING_IO,
        summary="Synchronous blocking I/O or network context manager entered inside `async def`.",
        explanation=(
            "Entering a synchronous blocking file, database, subprocess, or network context "
            "manager (such as `open()`, `sqlite3.connect()`, `requests.Session()`, "
            "`httpx.Client()`, `urllib.request.urlopen()`, `subprocess.Popen()`, or "
            "`socket.socket()`) inside an `async def` blocks the single event-loop thread "
            "during `__enter__`, body I/O, and `__exit__`."
        ),
        bad_example=(
            "async def fetch_text(url: str) -> str:\n"
            "    with requests.Session() as session:\n"
            "        return session.get(url, timeout=5).text"
        ),
        good_example=(
            "async def fetch_text(url: str) -> str:\n"
            "    async with httpx.AsyncClient() as client:\n"
            "        resp = await client.get(url, timeout=5)\n"
            "        return resp.text"
        ),
    ),
    RuleSpec(
        id="AV022",
        name="async-lock-reentrant-deadlock",
        severity=Severity.ERROR,
        category=Category.CONCURRENCY,
        summary="Non-reentrant async lock acquired while the same lock is already held.",
        explanation=(
            "`asyncio.Lock`, `anyio.Lock`, and `trio.Lock` are non-reentrant. Acquiring the "
            "same lock again while already holding it—either directly inside nested `async with` "
            "/ `.acquire()` blocks or transitively via `await self.<method>(...)`—causes an "
            "immediate, permanent coroutine deadlock."
        ),
        bad_example=(
            "class Store:\n"
            "    def __init__(self) -> None:\n"
            "        self._lock = asyncio.Lock()\n\n"
            "    async def outer(self) -> None:\n"
            "        async with self._lock:\n"
            "            await self.inner()\n\n"
            "    async def inner(self) -> None:\n"
            "        async with self._lock:\n"
            "            pass"
        ),
        good_example=(
            "class Store:\n"
            "    def __init__(self) -> None:\n"
            "        self._lock = asyncio.Lock()\n\n"
            "    async def outer(self) -> None:\n"
            "        async with self._lock:\n"
            "            await self._inner_unlocked()\n\n"
            "    async def inner(self) -> None:\n"
            "        async with self._lock:\n"
            "            await self._inner_unlocked()\n\n"
            "    async def _inner_unlocked(self) -> None:\n"
            "        pass"
        ),
    ),
)

_V060_RULE_MAP: dict[str, RuleSpec] = {spec.id: spec for spec in V060_RULE_SPECS}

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

# ---------------------------------------------------------------------------
# Fast own-scope pre-gating helper
# ---------------------------------------------------------------------------


def has_v060_rule_hints(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    mod: ModuleInfo | None = None,
    scope_nodes: Sequence[ast.AST] | None = None,
) -> tuple[bool, bool, bool]:
    """Return `(may_av020, may_av021, may_av022)` via a fast own-scope AST check."""
    is_async = isinstance(func_node, ast.AsyncFunctionDef)
    create_task_aliases: set[str] = {"create_task"}
    if mod is not None:
        for alias, target in mod.imports.items():
            if target in {"asyncio.create_task", "asyncio.tasks.create_task"}:
                create_task_aliases.add(alias)

    may_av020 = False
    may_av021 = False
    may_av022 = False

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
        if is_async and isinstance(node, ast.With):
            may_av021 = True
        elif is_async and isinstance(node, ast.AsyncWith):
            may_av022 = True
        elif isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Attribute):
                if fn.attr == "create_task":
                    may_av020 = True
                elif is_async and fn.attr == "acquire":
                    may_av022 = True
            elif isinstance(fn, ast.Name) and fn.id in create_task_aliases:
                may_av020 = True

        if may_av020 and (not is_async or (may_av021 and may_av022)):
            return may_av020, may_av021, may_av022

    return may_av020, may_av021, may_av022


# ---------------------------------------------------------------------------
# Shared AST & module resolution helpers
# ---------------------------------------------------------------------------


def _resolve_dotted_in_mod(raw: str, mod: ModuleInfo) -> str:
    parts = raw.split(".")
    head = parts[0]
    if head in mod.imports:
        base = mod.imports[head]
        return ".".join([base, *parts[1:]]) if len(parts) > 1 else base
    return raw


def _collect_external_and_closure_names(
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[set[str], set[str]]:
    """Return `(closure_load_names, nonlocal_or_global_names)` for *fn_node*'s own scope."""
    load_names: set[str] = set()
    ext_names: set[str] = set()
    nested: list[ast.AST] = []
    stack: list[ast.AST] = list(fn_node.body)
    while stack:
        cur = stack.pop()
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            nested.append(cur)
            continue
        if isinstance(cur, ast.ClassDef):
            continue
        if isinstance(cur, (ast.Global, ast.Nonlocal)):
            ext_names.update(cur.names)
        for child in ast.iter_child_nodes(cur):
            stack.append(child)
    for closure in nested:
        for node in ast.walk(closure):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                load_names.add(node.id)
    return load_names, ext_names


def _collect_target_names(target: ast.AST | None) -> set[str]:
    out: set[str] = set()
    if target is None:
        return out
    stack: list[ast.AST] = [target]
    while stack:
        cur = stack.pop()
        if isinstance(cur, ast.Name):
            out.add(cur.id)
        elif isinstance(cur, (ast.Tuple, ast.List)):
            stack.extend(cur.elts)
        elif isinstance(cur, ast.Starred):
            stack.append(cur.value)
    return out


def _canonical_expr(node: ast.AST) -> str | None:
    """Return a pure structural key for *node*, or None if it contains calls/awaits."""
    if isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
        return node.target.id
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Constant):
        return repr(node.value)
    if isinstance(node, ast.Attribute):
        base = _canonical_expr(node.value)
        return f"{base}.{node.attr}" if base is not None else None
    if isinstance(node, ast.Subscript):
        base = _canonical_expr(node.value)
        slc = _canonical_expr(node.slice)
        return f"{base}[{slc}]" if base is not None and slc is not None else None
    if isinstance(node, ast.Tuple):
        parts: list[str] = []
        for elt in node.elts:
            c = _canonical_expr(elt)
            if c is None:
                return None
            parts.append(c)
        return f"({','.join(parts)})"
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub, ast.Not)):
        operand = _canonical_expr(node.operand)
        return f"{type(node.op).__name__}({operand})" if operand is not None else None
    if isinstance(node, ast.BinOp):
        left = _canonical_expr(node.left)
        right = _canonical_expr(node.right)
        if left is not None and right is not None:
            return f"({left}{type(node.op).__name__}{right})"
        return None
    return None


def _lookup_class_attr_types(
    class_qualname: str | None,
    attr: str,
    mod: ModuleInfo,
    index: ProjectIndex | None,
) -> tuple[str, ...]:
    if not class_qualname:
        return ()
    visited: set[str] = set()
    queue: deque[str] = deque([class_qualname])
    out: list[str] = []
    while queue:
        cqual = queue.popleft()
        if cqual in visited:
            continue
        visited.add(cqual)
        cobj: ClassInfo | None = mod.classes.get(cqual)
        if cobj is None and index is not None:
            cobj = index.classes.get(cqual)
        if cobj is None:
            continue
        if attr in cobj.attr_type_union:
            for typ in cobj.attr_type_union[attr]:
                if typ not in out:
                    out.append(typ)
        elif attr in cobj.attr_types:
            typ = cobj.attr_types[attr]
            if typ not in out:
                out.append(typ)
        queue.extend(cobj.bases)
    return tuple(out)


def _raw_to_diagnostics(
    raw_items: Sequence[RawIntraDiagnostic],
    mod: ModuleInfo,
    rel_path: str,
    config: AsyncVetConfig | None = None,
) -> list[Diagnostic]:
    """Convert raw v0.6.0 findings into filtered, fingerprinted `Diagnostic` objects."""
    rel_posix = rel_path.replace("\\", "/") if rel_path else mod.rel_posix
    occ_tracker: dict[tuple[str, str, str, str, str], int] = {}
    out: list[Diagnostic] = []
    for raw in raw_items:
        if config is not None and not config.is_rule_enabled(raw.rule_id, rel_posix):
            continue
        if mod.suppressions.is_suppressed(raw.line, raw.rule_id):
            continue
        spec = _V060_RULE_MAP[raw.rule_id]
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
# AV020: fire-and-forget-task (both async def and sync def, CFG-backed)
# ---------------------------------------------------------------------------

_EVENT_LOOP_TYPES: frozenset[str] = frozenset(
    {
        "asyncio.get_running_loop",
        "asyncio.get_event_loop",
        "asyncio.new_event_loop",
        "asyncio.AbstractEventLoop",
        "asyncio.BaseEventLoop",
        "asyncio.events.AbstractEventLoop",
        "asyncio.events.BaseEventLoop",
        "AbstractEventLoop",
    }
)

_LOOP_GETTER_TARGETS: frozenset[str] = frozenset(
    {
        "asyncio.get_running_loop",
        "asyncio.get_event_loop",
        "asyncio.new_event_loop",
        "asyncio.events.get_running_loop",
        "asyncio.events.get_event_loop",
        "asyncio.events.new_event_loop",
    }
)

_ASYNC_TASK_CONSUMERS: frozenset[str] = frozenset(
    {
        "asyncio.gather",
        "asyncio.wait",
        "asyncio.wait_for",
        "asyncio.shield",
        "asyncio.as_completed",
        "asyncio.tasks.gather",
        "asyncio.tasks.wait",
        "asyncio.tasks.wait_for",
        "asyncio.tasks.shield",
        "asyncio.tasks.as_completed",
    }
)

_CONTAINER_MUTATORS: frozenset[str] = frozenset(
    {"add", "append", "extend", "insert", "put", "put_nowait", "setdefault", "update"}
)

_READONLY_TASK_SINKS: frozenset[str] = frozenset(
    {"print", "repr", "str", "type", "id", "len", "isinstance", "issubclass", "bool"}
)

_AV020State = tuple[tuple[str, tuple[int, ...]], ...]


@dataclass(frozen=True, slots=True)
class _AV020Candidate:
    cid: int
    var_name: str
    call_node: ast.Call
    symbol: str


def _is_task_group_type(type_name: str | None) -> bool:
    if not type_name:
        return False
    return type_name.rsplit(".", maxsplit=1)[-1] == "TaskGroup"


def _is_event_loop_type(type_name: str | None) -> bool:
    if not type_name:
        return False
    return type_name in _EVENT_LOOP_TYPES or type_name.endswith("AbstractEventLoop")


def _freeze_av020(active: dict[str, set[int]]) -> _AV020State:
    return tuple((k, tuple(sorted(v))) for k, v in sorted(active.items()) if v)


def _thaw_av020(frozen: _AV020State) -> dict[str, set[int]]:
    return {k: set(v) for k, v in frozen}


def _meet_av020(states: list[_AV020State]) -> _AV020State:
    if not states:
        return ()
    if len(states) == 1:
        return states[0]
    merged: dict[str, set[int]] = {}
    for st in states:
        for var_name, cids in st:
            merged.setdefault(var_name, set()).update(cids)
    return _freeze_av020(merged)


def _collect_av020_scope_env(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    func_info: FunctionInfo,
    mod: ModuleInfo,
) -> tuple[set[str], set[str], set[str]]:
    """Return `(tg_vars, loop_vars, global_nonlocal)` for *func_node*'s own scope."""
    tg_vars: set[str] = {
        name for name, typ in func_info.local_types.items() if _is_task_group_type(typ)
    }
    for name, union_types in func_info.local_type_union.items():
        if any(_is_task_group_type(t) for t in union_types):
            tg_vars.add(name)

    loop_vars: set[str] = {
        name for name, typ in func_info.local_types.items() if _is_event_loop_type(typ)
    }
    for name, union_types in func_info.local_type_union.items():
        if any(_is_event_loop_type(t) for t in union_types):
            loop_vars.add(name)

    global_nonlocal: set[str] = set()
    stack: list[ast.AST] = list(func_node.body)
    while stack:
        cur = stack.pop()
        if isinstance(cur, _NESTED_SCOPE_NODES):
            continue
        if isinstance(cur, (ast.Global, ast.Nonlocal)):
            global_nonlocal.update(cur.names)
        elif isinstance(cur, ast.AsyncWith):
            for item in cur.items:
                if isinstance(item.context_expr, ast.Call) and isinstance(
                    item.optional_vars, ast.Name
                ):
                    dotted = expr_to_dotted(item.context_expr.func) or ""
                    resolved = _resolve_dotted_in_mod(dotted, mod) if dotted else ""
                    if (
                        dotted.endswith("TaskGroup")
                        or resolved.endswith("TaskGroup")
                        or resolved.endswith("create_task_group")
                    ):
                        tg_vars.add(item.optional_vars.id)
        elif isinstance(cur, ast.Assign) and isinstance(cur.value, ast.Call):
            dotted = expr_to_dotted(cur.value.func) or ""
            resolved = _resolve_dotted_in_mod(dotted, mod) if dotted else ""
            if resolved in _LOOP_GETTER_TARGETS:
                for tgt in cur.targets:
                    if isinstance(tgt, ast.Name):
                        loop_vars.add(tgt.id)
        elif (
            isinstance(cur, ast.AnnAssign)
            and cur.value is not None
            and isinstance(cur.value, ast.Call)
        ):
            dotted = expr_to_dotted(cur.value.func) or ""
            resolved = _resolve_dotted_in_mod(dotted, mod) if dotted else ""
            if resolved in _LOOP_GETTER_TARGETS and isinstance(cur.target, ast.Name):
                loop_vars.add(cur.target.id)
        for child in ast.iter_child_nodes(cur):
            stack.append(child)

    return tg_vars, loop_vars, global_nonlocal


def _match_create_task_call(
    node: ast.AST,
    mod: ModuleInfo,
    fn: FunctionInfo,
    index: ProjectIndex | None,
    tg_vars: set[str],
    loop_vars: set[str],
) -> str | None:
    """Return canonical task-creation symbol if *node* calls `create_task`, else None."""
    if not isinstance(node, ast.Call):
        return None
    if isinstance(node.func, ast.Name):
        resolved = _resolve_dotted_in_mod(node.func.id, mod)
        if resolved in {"asyncio.create_task", "asyncio.tasks.create_task"}:
            return "asyncio.create_task"
        return None
    if not (isinstance(node.func, ast.Attribute) and node.func.attr == "create_task"):
        return None

    recv = node.func.value
    if isinstance(recv, ast.Name):
        name = recv.id
        if name in tg_vars:
            return None
        imported = mod.imports.get(name)
        if imported in {"asyncio", "asyncio.tasks"}:
            return "asyncio.create_task"
        var_type = fn.local_types.get(name) or mod.module_var_types.get(name)
        if var_type is not None:
            if _is_task_group_type(var_type):
                return None
            return "loop.create_task" if _is_event_loop_type(var_type) else None
        if name in loop_vars or name in {"loop", "event_loop", "_loop"}:
            return "loop.create_task"
        return None

    if isinstance(recv, ast.Call):
        dotted = expr_to_dotted(recv.func)
        if not dotted:
            return None
        resolved = _resolve_dotted_in_mod(dotted, mod)
        if resolved in _LOOP_GETTER_TARGETS:
            return "loop.create_task"
        return None

    if (
        isinstance(recv, ast.Attribute)
        and isinstance(recv.value, ast.Name)
        and recv.value.id == "self"
    ):
        attr_types = _lookup_class_attr_types(fn.class_qualname, recv.attr, mod, index)
        if attr_types:
            if any(_is_task_group_type(t) for t in attr_types):
                return None
            return "loop.create_task" if any(_is_event_loop_type(t) for t in attr_types) else None
        return "loop.create_task" if recv.attr in {"loop", "event_loop", "_loop"} else None

    dotted_recv = expr_to_dotted(recv)
    if dotted_recv:
        resolved_recv = _resolve_dotted_in_mod(dotted_recv, mod)
        if resolved_recv in {"asyncio", "asyncio.tasks"}:
            return "asyncio.create_task"

    return None


def _is_asyncio_task_consumer_call(call: ast.Call, mod: ModuleInfo) -> bool:
    if isinstance(call.func, ast.Attribute) and call.func.attr == "run_until_complete":
        return True
    dotted = expr_to_dotted(call.func)
    if not dotted:
        return False
    resolved = _resolve_dotted_in_mod(dotted, mod)
    return resolved in _ASYNC_TASK_CONSUMERS


def _extract_done_guard(test: ast.AST) -> tuple[str, bool] | None:
    """Return `(var_name, consumes_on_then)` if *test* is `var.done()` or `not var.done()`."""
    negated = False
    cur = test
    while isinstance(cur, ast.UnaryOp) and isinstance(cur.op, ast.Not):
        negated = not negated
        cur = cur.operand
    if (
        isinstance(cur, ast.Call)
        and isinstance(cur.func, ast.Attribute)
        and cur.func.attr == "done"
        and not cur.args
        and not cur.keywords
        and isinstance(cur.func.value, ast.Name)
    ):
        return cur.func.value.id, not negated
    return None


def _consume_cids_for_vars(var_names: Iterable[str], active: dict[str, set[int]]) -> None:
    consumed: set[int] = set()
    for v in var_names:
        cids = active.pop(v, None)
        if cids:
            consumed.update(cids)
    if consumed:
        for bucket in active.values():
            bucket.difference_update(consumed)


def _collect_expr_names(expr: ast.AST) -> set[str]:
    names: set[str] = set()
    stack: list[ast.AST] = [expr]
    while stack:
        cur = stack.pop()
        if isinstance(cur, _NESTED_SCOPE_NODES):
            continue
        if isinstance(cur, ast.Name):
            names.add(cur.id)
        for child in ast.iter_child_nodes(cur):
            stack.append(child)
    return names


def _collect_av020_raw(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    func_info: FunctionInfo,
    cfg: ControlFlowGraph | None,
    module_index: ModuleInfo,
    project_index: ProjectIndex | None,
    *,
    av005_reported_lines: AbstractSet[int] = frozenset(),
) -> list[RawIntraDiagnostic]:
    """Collect raw `AV020` diagnostics for *func_node* (sync or async)."""
    tg_vars, loop_vars, global_nonlocal = _collect_av020_scope_env(
        func_node, func_info, module_index
    )
    _closure_vars, _ = _collect_external_and_closure_names(func_node)
    external_vars = global_nonlocal | set(module_index.module_var_types.keys())
    local_assigned_or_param: set[str] = {
        a.arg
        for a in (
            *func_node.args.posonlyargs,
            *func_node.args.args,
            *func_node.args.kwonlyargs,
        )
    }
    if func_node.args.vararg is not None:
        local_assigned_or_param.add(func_node.args.vararg.arg)
    if func_node.args.kwarg is not None:
        local_assigned_or_param.add(func_node.args.kwarg.arg)

    bare_drops: list[tuple[ast.Call, str]] = []
    candidates: dict[int, _AV020Candidate] = {}

    def _register_binding(target: ast.AST, value: ast.AST | None) -> None:
        if value is None:
            return
        if isinstance(value, ast.Call):
            sym = _match_create_task_call(
                value, module_index, func_info, project_index, tg_vars, loop_vars
            )
            if sym is not None:
                for tname in _collect_target_names(target):
                    if tname not in external_vars:
                        candidates[id(value)] = _AV020Candidate(
                            cid=id(value),
                            var_name=tname,
                            call_node=value,
                            symbol=sym,
                        )
            return
        if (
            isinstance(target, (ast.Tuple, ast.List))
            and isinstance(value, (ast.Tuple, ast.List))
            and len(target.elts) == len(value.elts)
        ):
            for sub_t, sub_v in zip(target.elts, value.elts, strict=True):
                _register_binding(sub_t, sub_v)

    stack: list[ast.AST] = list(func_node.body)
    while stack:
        cur = stack.pop()
        if isinstance(cur, _NESTED_SCOPE_NODES):
            continue
        if isinstance(cur, ast.Expr):
            if isinstance(cur.value, ast.Call):
                sym = _match_create_task_call(
                    cur.value, module_index, func_info, project_index, tg_vars, loop_vars
                )
                if sym is not None:
                    bare_drops.append((cur.value, sym))
        elif isinstance(cur, ast.Assign):
            has_escaping_tgt = any(
                isinstance(t, (ast.Attribute, ast.Subscript))
                or (isinstance(t, ast.Name) and t.id in external_vars)
                for t in cur.targets
            )
            for tgt in cur.targets:
                local_assigned_or_param.update(_collect_target_names(tgt))
                if not has_escaping_tgt:
                    _register_binding(tgt, cur.value)
        elif isinstance(cur, (ast.AnnAssign, ast.NamedExpr)):
            local_assigned_or_param.update(_collect_target_names(cur.target))
            _register_binding(cur.target, cur.value)
        elif isinstance(cur, (ast.For, ast.AsyncFor)):
            local_assigned_or_param.update(_collect_target_names(cur.target))
        elif isinstance(cur, (ast.With, ast.AsyncWith)):
            for witem in cur.items:
                local_assigned_or_param.update(_collect_target_names(witem.optional_vars))

        for child in ast.iter_child_nodes(cur):
            stack.append(child)

    raw_results: list[RawIntraDiagnostic] = []
    emitted_locs: set[tuple[int, int]] = set()

    for call_node, sym in bare_drops:
        if call_node.lineno in av005_reported_lines:
            continue
        loc_key = (call_node.lineno, call_node.col_offset + 1)
        if loc_key in emitted_locs:
            continue
        emitted_locs.add(loc_key)
        expr = extract_snippet(module_index.lines, call_node, f"{sym}(...)").splitlines()[0]
        raw_results.append(
            RawIntraDiagnostic(
                rule_id="AV020",
                line=call_node.lineno,
                col=call_node.col_offset + 1,
                end_line=getattr(call_node, "end_lineno", None),
                end_col=getattr(call_node, "end_col_offset", None),
                message=(
                    f"Fire-and-forget `{sym}` in `{func_info.name}`: returned Task is discarded "
                    "and may be garbage-collected"
                ),
                symbol=sym,
                suggestion=(
                    "Save a strong reference (e.g., `tasks.add(t); "
                    "t.add_done_callback(tasks.discard)`), `await` the task, or use "
                    "`asyncio.TaskGroup`."
                ),
                expression=expr,
                enclosing_qualname=func_info.qualname,
            )
        )

    if not candidates:
        raw_results.sort(key=lambda r: (r.line, r.col, r.rule_id, r.symbol or ""))
        return raw_results

    active_cfg = cfg if cfg is not None else build_cfg(func_node)

    def _retain_vars_in_expr(expr: ast.AST, active: dict[str, set[int]]) -> None:
        if not active:
            return
        names = _collect_expr_names(expr) & active.keys()
        if names:
            _consume_cids_for_vars(names, active)

    def _process_expr(
        expr: ast.AST,
        active: dict[str, set[int]],
        *,
        is_retain_ctx: bool,
        record_overwrites: set[int] | None,
    ) -> None:
        if isinstance(expr, _NESTED_SCOPE_NODES):
            return
        if isinstance(expr, ast.Await):
            _process_expr(
                expr.value,
                active,
                is_retain_ctx=True,
                record_overwrites=record_overwrites,
            )
            return
        if isinstance(expr, (ast.Yield, ast.YieldFrom)):
            if expr.value is not None:
                _process_expr(
                    expr.value,
                    active,
                    is_retain_ctx=True,
                    record_overwrites=record_overwrites,
                )
            return
        if isinstance(expr, ast.NamedExpr):
            _process_expr(
                expr.value,
                active,
                is_retain_ctx=False,
                record_overwrites=record_overwrites,
            )
            if isinstance(expr.target, ast.Name):
                _bind_local_target(
                    expr.target.id,
                    expr.value,
                    active,
                    record_overwrites=record_overwrites,
                )
            return
        if isinstance(expr, ast.Name):
            if is_retain_ctx and expr.id in active:
                _consume_cids_for_vars((expr.id,), active)
            return
        if isinstance(expr, ast.Call):
            if _is_asyncio_task_consumer_call(expr, module_index):
                for arg in expr.args:
                    _process_expr(
                        arg,
                        active,
                        is_retain_ctx=True,
                        record_overwrites=record_overwrites,
                    )
                for kw in expr.keywords:
                    _process_expr(
                        kw.value,
                        active,
                        is_retain_ctx=True,
                        record_overwrites=record_overwrites,
                    )
                return

            if isinstance(expr.func, ast.Attribute):
                attr = expr.func.attr
                recv = expr.func.value
                if attr == "add_done_callback":
                    if isinstance(recv, ast.Name) and recv.id in active:
                        _consume_cids_for_vars((recv.id,), active)
                    for arg in expr.args:
                        if (
                            isinstance(arg, ast.Attribute)
                            and isinstance(arg.value, ast.Name)
                            and arg.attr in {"discard", "remove"}
                            and arg.value.id in active
                        ):
                            _consume_cids_for_vars((arg.value.id,), active)
                    return

                if attr in _CONTAINER_MUTATORS:
                    is_external_recv = isinstance(recv, (ast.Attribute, ast.Subscript)) or (
                        isinstance(recv, ast.Name)
                        and (recv.id in external_vars or recv.id not in local_assigned_or_param)
                    )
                    if is_external_recv:
                        for arg in expr.args:
                            _process_expr(
                                arg,
                                active,
                                is_retain_ctx=True,
                                record_overwrites=record_overwrites,
                            )
                        for kw in expr.keywords:
                            _process_expr(
                                kw.value,
                                active,
                                is_retain_ctx=True,
                                record_overwrites=record_overwrites,
                            )
                        return
                    if isinstance(recv, ast.Name):
                        moved_cids: set[int] = set()
                        arg_vars: set[str] = set()
                        for arg in expr.args:
                            arg_vars.update(_collect_expr_names(arg) & active.keys())
                        for kw in expr.keywords:
                            arg_vars.update(_collect_expr_names(kw.value) & active.keys())
                        for av in arg_vars:
                            if av != recv.id:
                                moved_cids.update(active.get(av, ()))
                        if moved_cids:
                            active.setdefault(recv.id, set()).update(moved_cids)
                        return

            raw_callee = expr_to_dotted(expr.func) or ""
            arg_retain = is_retain_ctx and raw_callee not in _READONLY_TASK_SINKS
            if isinstance(expr.func, ast.Attribute) and not isinstance(expr.func.value, ast.Name):
                _process_expr(
                    expr.func.value,
                    active,
                    is_retain_ctx=False,
                    record_overwrites=record_overwrites,
                )
            elif not isinstance(expr.func, ast.Attribute):
                _process_expr(
                    expr.func,
                    active,
                    is_retain_ctx=False,
                    record_overwrites=record_overwrites,
                )
            for arg in expr.args:
                _process_expr(
                    arg,
                    active,
                    is_retain_ctx=arg_retain,
                    record_overwrites=record_overwrites,
                )
            for kw in expr.keywords:
                _process_expr(
                    kw.value,
                    active,
                    is_retain_ctx=arg_retain,
                    record_overwrites=record_overwrites,
                )
            return

        if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
            for elt in expr.elts:
                _process_expr(
                    elt,
                    active,
                    is_retain_ctx=is_retain_ctx,
                    record_overwrites=record_overwrites,
                )
            return

        if isinstance(expr, ast.Dict):
            for val in expr.values:
                _process_expr(
                    val,
                    active,
                    is_retain_ctx=is_retain_ctx,
                    record_overwrites=record_overwrites,
                )
            return

        if isinstance(expr, ast.Starred):
            _process_expr(
                expr.value,
                active,
                is_retain_ctx=is_retain_ctx,
                record_overwrites=record_overwrites,
            )
            return

        for child in ast.iter_child_nodes(expr):
            _process_expr(
                child,
                active,
                is_retain_ctx=False,
                record_overwrites=record_overwrites,
            )

    def _collect_alias_cids(expr: ast.AST, active: dict[str, set[int]]) -> set[int]:
        """Return active task CIDs embedded in *expr* via wrapping/aliasing."""
        if not active or isinstance(expr, _NESTED_SCOPE_NODES):
            return set()
        if isinstance(expr, ast.Name):
            return set(active.get(expr.id, ()))
        if isinstance(expr, ast.Call):
            raw_callee = expr_to_dotted(expr.func) or ""
            if raw_callee in _READONLY_TASK_SINKS:
                return set()
            if isinstance(expr.func, ast.Attribute) and expr.func.attr in {
                "done",
                "cancelled",
                "get_name",
                "set_name",
                "exception",
                "result",
            }:
                return set()
            found: set[int] = set()
            for arg in expr.args:
                found.update(_collect_alias_cids(arg, active))
            for kw in expr.keywords:
                found.update(_collect_alias_cids(kw.value, active))
            return found
        if isinstance(expr, (ast.List, ast.Tuple, ast.Set, ast.Starred)):
            items = expr.elts if not isinstance(expr, ast.Starred) else (expr.value,)
            found = set()
            for elt in items:
                found.update(_collect_alias_cids(elt, active))
            return found
        if isinstance(expr, ast.Dict):
            found = set()
            for val in expr.values:
                found.update(_collect_alias_cids(val, active))
            return found
        return set()

    def _bind_local_target(
        var_name: str,
        value: ast.AST,
        active: dict[str, set[int]],
        *,
        record_overwrites: set[int] | None,
    ) -> None:
        alias_cids = _collect_alias_cids(value, active)

        val_id = id(value)
        new_cid = (
            val_id if (val_id in candidates and candidates[val_id].var_name == var_name) else None
        )

        old_bucket = active.pop(var_name, None)
        if old_bucket and record_overwrites is not None:
            still_live = {cid for bucket in active.values() for cid in bucket}
            for old_cid in old_bucket:
                if old_cid not in still_live and old_cid not in alias_cids:
                    record_overwrites.add(old_cid)

        if var_name in external_vars:
            if alias_cids:
                _consume_cids_for_vars((value.id,) if isinstance(value, ast.Name) else (), active)
            return

        if alias_cids:
            active.setdefault(var_name, set()).update(alias_cids)
        elif new_cid is not None:
            active.setdefault(var_name, set()).add(new_cid)

    def _bind_assign_pair(
        target: ast.AST,
        value: ast.AST,
        active: dict[str, set[int]],
        *,
        record_overwrites: set[int] | None,
    ) -> None:
        if isinstance(target, ast.Name):
            _bind_local_target(target.id, value, active, record_overwrites=record_overwrites)
            return
        if isinstance(target, (ast.Attribute, ast.Subscript)):
            _retain_vars_in_expr(value, active)
            return
        if (
            isinstance(target, (ast.Tuple, ast.List))
            and isinstance(value, (ast.Tuple, ast.List))
            and len(target.elts) == len(value.elts)
        ):
            for sub_t, sub_v in zip(target.elts, value.elts, strict=True):
                _bind_assign_pair(sub_t, sub_v, active, record_overwrites=record_overwrites)
            return
        for tname in _collect_target_names(target):
            old = active.pop(tname, None)
            if old and record_overwrites is not None:
                still_live = {cid for bucket in active.values() for cid in bucket}
                for old_cid in old:
                    if old_cid not in still_live:
                        record_overwrites.add(old_cid)

    def _apply_stmt(
        stmt: ast.stmt,
        active: dict[str, set[int]],
        *,
        record_overwrites: set[int] | None,
    ) -> None:
        if isinstance(stmt, _NESTED_DEF_NODES):
            return
        if isinstance(stmt, ast.Return):
            if stmt.value is not None:
                _process_expr(
                    stmt.value,
                    active,
                    is_retain_ctx=True,
                    record_overwrites=record_overwrites,
                )
            return
        if isinstance(stmt, ast.Raise):
            active.clear()
            return
        if isinstance(stmt, ast.Assign):
            has_escaping_target = any(
                isinstance(t, (ast.Attribute, ast.Subscript))
                or (isinstance(t, ast.Name) and t.id in external_vars)
                for t in stmt.targets
            )
            _process_expr(
                stmt.value,
                active,
                is_retain_ctx=has_escaping_target,
                record_overwrites=record_overwrites,
            )
            for tgt in stmt.targets:
                _bind_assign_pair(tgt, stmt.value, active, record_overwrites=record_overwrites)
            return
        if isinstance(stmt, ast.AnnAssign):
            if stmt.value is None:
                return
            is_escaping = isinstance(stmt.target, (ast.Attribute, ast.Subscript)) or (
                isinstance(stmt.target, ast.Name) and stmt.target.id in external_vars
            )
            _process_expr(
                stmt.value,
                active,
                is_retain_ctx=is_escaping,
                record_overwrites=record_overwrites,
            )
            _bind_assign_pair(stmt.target, stmt.value, active, record_overwrites=record_overwrites)
            return
        if isinstance(stmt, ast.Delete):
            for tgt in stmt.targets:
                if isinstance(tgt, ast.Name):
                    old = active.pop(tgt.id, None)
                    if old and record_overwrites is not None:
                        still_live = {cid for bucket in active.values() for cid in bucket}
                        for old_cid in old:
                            if old_cid not in still_live:
                                record_overwrites.add(old_cid)
            return
        if isinstance(stmt, ast.Expr):
            _process_expr(
                stmt.value,
                active,
                is_retain_ctx=False,
                record_overwrites=record_overwrites,
            )
            return
        for child in ast.iter_child_nodes(stmt):
            _process_expr(
                child,
                active,
                is_retain_ctx=False,
                record_overwrites=record_overwrites,
            )

    def _transfer_block(
        bid: int,
        in_val: _AV020State,
        *,
        record_overwrites: set[int] | None,
    ) -> _AV020State:
        active = _thaw_av020(in_val)
        for ev_kind, ev_node in active_cfg.blocks[bid].events:
            if ev_kind in {"if_test", "match_subject", "match_guard"}:
                _process_expr(
                    ev_node,
                    active,
                    is_retain_ctx=False,
                    record_overwrites=record_overwrites,
                )
            elif ev_kind == "loop_head" and isinstance(ev_node, (ast.For, ast.AsyncFor, ast.While)):
                if isinstance(ev_node, (ast.For, ast.AsyncFor)):
                    if isinstance(ev_node.iter, ast.Name) and ev_node.iter.id in active:
                        # Check whether the loop awaits or otherwise retains the iterated tasks.
                        body_text_has_retain = any(
                            isinstance(n, (ast.Await, ast.Return, ast.Yield, ast.YieldFrom))
                            for sub in ev_node.body
                            for n in ast.walk(sub)
                        )
                        if body_text_has_retain:
                            _consume_cids_for_vars((ev_node.iter.id,), active)
                    _process_expr(
                        ev_node.iter,
                        active,
                        is_retain_ctx=False,
                        record_overwrites=record_overwrites,
                    )
                else:
                    _process_expr(
                        ev_node.test,
                        active,
                        is_retain_ctx=False,
                        record_overwrites=record_overwrites,
                    )
            elif ev_kind == "with_enter" and isinstance(ev_node, (ast.With, ast.AsyncWith)):
                for item in ev_node.items:
                    _process_expr(
                        item.context_expr,
                        active,
                        is_retain_ctx=False,
                        record_overwrites=record_overwrites,
                    )
            elif ev_kind == "stmt" and isinstance(ev_node, ast.stmt):
                _apply_stmt(ev_node, active, record_overwrites=record_overwrites)
        return _freeze_av020(active)

    def _refine_edge_state(pred_id: int, succ_id: int, state: _AV020State) -> _AV020State:
        if not state:
            return state
        pred_blk = active_cfg.blocks[pred_id]
        if not pred_blk.events:
            return state
        last_kind, last_node = pred_blk.events[-1]
        succ_label = active_cfg.blocks[succ_id].label
        if last_kind == "if_test":
            guard = _extract_done_guard(last_node)
            if guard is None:
                return state
            var_name, consumes_on_then = guard
            is_then_branch = succ_label == "if_then"
            is_else_branch = succ_label in {"if_else", "if_join"}
            if (consumes_on_then and is_then_branch) or (not consumes_on_then and is_else_branch):
                thawed = _thaw_av020(state)
                if var_name in thawed:
                    _consume_cids_for_vars((var_name,), thawed)
                    return _freeze_av020(thawed)
        elif (
            last_kind == "loop_head"
            and isinstance(last_node, ast.While)
            and succ_label in {"loop_after", "loop_else"}
        ):
            guard = _extract_done_guard(last_node.test)
            if guard is not None:
                var_name, consumes_on_then = guard
                if not consumes_on_then:
                    thawed = _thaw_av020(state)
                    if var_name in thawed:
                        _consume_cids_for_vars((var_name,), thawed)
                        return _freeze_av020(thawed)
        return state

    reach = reachable_blocks(active_cfg)
    in_states: dict[int, _AV020State] = {}
    out_states: dict[int, _AV020State] = {}
    worklist: deque[int] = deque(sorted(reach))
    in_queue: set[int] = set(reach)
    budget = max(256, len(reach) * 8)
    iters = 0

    while worklist and iters < budget:
        iters += 1
        bid = worklist.popleft()
        in_queue.discard(bid)
        if bid == active_cfg.entry_id:
            in_val: _AV020State = ()
        else:
            pvals = [
                _refine_edge_state(p, bid, out_states[p])
                for p in active_cfg.blocks[bid].preds
                if p in out_states and (p, bid) not in active_cfg.exc_edges
            ]
            in_val = _meet_av020(pvals) if pvals else ()
        out_val = _transfer_block(bid, in_val, record_overwrites=None)
        if bid not in out_states or out_states[bid] != out_val or in_states.get(bid) != in_val:
            in_states[bid] = in_val
            out_states[bid] = out_val
            for succ in active_cfg.blocks[bid].succs:
                if succ in reach and succ not in in_queue:
                    worklist.append(succ)
                    in_queue.add(succ)

    leaked_cids: set[int] = set()
    for bid in sorted(reach):
        _transfer_block(bid, in_states.get(bid, ()), record_overwrites=leaked_cids)
    for _var_name, cids in in_states.get(active_cfg.exit_id, ()):
        leaked_cids.update(cids)

    for cid in sorted(
        leaked_cids,
        key=lambda i: (candidates[i].call_node.lineno, candidates[i].call_node.col_offset),
    ):
        cand = candidates[cid]
        if cand.call_node.lineno in av005_reported_lines:
            continue
        loc_key = (cand.call_node.lineno, cand.call_node.col_offset + 1)
        if loc_key in emitted_locs:
            continue
        emitted_locs.add(loc_key)
        expr = extract_snippet(
            module_index.lines,
            cand.call_node,
            f"{cand.var_name} = {cand.symbol}(...)",
        ).splitlines()[0]
        raw_results.append(
            RawIntraDiagnostic(
                rule_id="AV020",
                line=cand.call_node.lineno,
                col=cand.call_node.col_offset + 1,
                end_line=getattr(cand.call_node, "end_lineno", None),
                end_col=getattr(cand.call_node, "end_col_offset", None),
                message=(
                    f"Fire-and-forget task `{cand.var_name}` from `{cand.symbol}` is not "
                    f"awaited or strongly referenced along all paths in `{func_info.name}`"
                ),
                symbol=cand.symbol,
                suggestion=(
                    "Save a strong reference (`tasks.add(t); t.add_done_callback(tasks.discard)`), "
                    "`await` the task on all paths, or use `asyncio.TaskGroup`."
                ),
                expression=expr,
                enclosing_qualname=func_info.qualname,
            )
        )

    raw_results.sort(key=lambda r: (r.line, r.col, r.rule_id, r.symbol or ""))
    return raw_results


# ---------------------------------------------------------------------------
# AV021: sync-context-manager-in-async
# ---------------------------------------------------------------------------

_BLOCKING_CM_CALLS: dict[str, tuple[str, str]] = {
    "builtins.open": (
        "synchronous file handle `open()`",
        "Offload file I/O via `await asyncio.to_thread(...)` or use `aiofiles.open(...)`.",
    ),
    "open": (
        "synchronous file handle `open()`",
        "Offload file I/O via `await asyncio.to_thread(...)` or use `aiofiles.open(...)`.",
    ),
    "io.open": (
        "synchronous file handle `io.open()`",
        "Offload file I/O via `await asyncio.to_thread(...)` or use `aiofiles.open(...)`.",
    ),
    "pathlib.Path.open": (
        "synchronous `Path.open()` file handle",
        "Offload `path.open()` via `await asyncio.to_thread(...)` or use `aiofiles`.",
    ),
    "pathlib.PosixPath.open": (
        "synchronous `Path.open()` file handle",
        "Offload `path.open()` via `await asyncio.to_thread(...)` or use `aiofiles`.",
    ),
    "pathlib.WindowsPath.open": (
        "synchronous `Path.open()` file handle",
        "Offload `path.open()` via `await asyncio.to_thread(...)` or use `aiofiles`.",
    ),
    "sqlite3.connect": (
        "synchronous `sqlite3.connect()` database connection",
        "Use `aiosqlite.connect(...)` or offload SQLite work via `await asyncio.to_thread(...)`.",
    ),
    "sqlite3.Connection": (
        "synchronous `sqlite3.Connection` database connection",
        "Use `aiosqlite.connect(...)` or offload SQLite work via `await asyncio.to_thread(...)`.",
    ),
    "requests.Session": (
        "synchronous `requests.Session()` HTTP client",
        "Use `async with httpx.AsyncClient()` or `aiohttp.ClientSession()` instead.",
    ),
    "requests.sessions.Session": (
        "synchronous `requests.Session()` HTTP client",
        "Use `async with httpx.AsyncClient()` or `aiohttp.ClientSession()` instead.",
    ),
    "httpx.Client": (
        "synchronous `httpx.Client()` HTTP client",
        "Use `async with httpx.AsyncClient()` instead.",
    ),
    "httpx._client.Client": (
        "synchronous `httpx.Client()` HTTP client",
        "Use `async with httpx.AsyncClient()` instead.",
    ),
    "urllib.request.urlopen": (
        "synchronous `urllib.request.urlopen()` network stream",
        "Use `async with httpx.AsyncClient()` or `aiohttp.ClientSession()` instead.",
    ),
    "subprocess.Popen": (
        "synchronous `subprocess.Popen()` process context manager",
        "Use `await asyncio.create_subprocess_exec(...)` instead.",
    ),
    "socket.socket": (
        "synchronous `socket.socket()` network socket",
        "Use `await asyncio.open_connection(...)` or `loop.sock_*` instead.",
    ),
    "socket.SocketType": (
        "synchronous `socket.socket()` network socket",
        "Use `await asyncio.open_connection(...)` or `loop.sock_*` instead.",
    ),
    "socket.create_connection": (
        "synchronous `socket.create_connection()` TCP socket",
        "Use `await asyncio.open_connection(...)` instead.",
    ),
}

_PATH_TYPE_NAMES: frozenset[str] = frozenset(
    {"pathlib.Path", "pathlib.PosixPath", "pathlib.WindowsPath", "Path"}
)

_CLOSING_WRAPPER_NAMES: frozenset[str] = frozenset({"contextlib.closing"})


def _resolve_av021_expr_type(
    expr: ast.AST,
    mod: ModuleInfo,
    fn: FunctionInfo,
    index: ProjectIndex | None,
    local_cm_bindings: dict[str, set[str]],
) -> tuple[str, ...]:
    """Resolve possible blocking-CM or Path type names for *expr*."""
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div):
        left_types = _resolve_av021_expr_type(expr.left, mod, fn, index, local_cm_bindings)
        if any(t in _PATH_TYPE_NAMES for t in left_types):
            return ("pathlib.Path",)
        return ()

    if isinstance(expr, ast.Name):
        if expr.id in local_cm_bindings:
            return tuple(sorted(local_cm_bindings[expr.id]))
        out: list[str] = []
        if expr.id in fn.local_type_union:
            out.extend(fn.local_type_union[expr.id])
        elif expr.id in fn.local_types:
            out.append(fn.local_types[expr.id])
        elif expr.id in mod.module_var_types:
            out.append(mod.module_var_types[expr.id])
        return tuple(out)

    if isinstance(expr, ast.Attribute):
        if isinstance(expr.value, ast.Name) and expr.value.id in {"self", "cls"}:
            return _lookup_class_attr_types(fn.class_qualname, expr.attr, mod, index)
        recv_types = _resolve_av021_expr_type(expr.value, mod, fn, index, local_cm_bindings)
        out = []
        for cls_qual in recv_types:
            out.extend(_lookup_class_attr_types(cls_qual, expr.attr, mod, index))
        return tuple(out)

    if isinstance(expr, ast.Call):
        raw = expr_to_dotted(expr.func)
        if raw:
            resolved = _resolve_dotted_in_mod(raw, mod)
            if resolved in _CLOSING_WRAPPER_NAMES and expr.args:
                return _resolve_av021_expr_type(expr.args[0], mod, fn, index, local_cm_bindings)
            if resolved in _BLOCKING_CM_CALLS or resolved in _PATH_TYPE_NAMES:
                return (resolved,)
        if isinstance(expr.func, ast.Attribute):
            recv_types = _resolve_av021_expr_type(
                expr.func.value, mod, fn, index, local_cm_bindings
            )
            if expr.func.attr == "open" and any(t in _PATH_TYPE_NAMES for t in recv_types):
                return ("pathlib.Path.open",)
            if (
                expr.func.attr == "Path"
                and isinstance(expr.func.value, ast.Name)
                and _resolve_dotted_in_mod(expr.func.value.id, mod) == "pathlib"
            ):
                return ("pathlib.Path",)
        return ()

    return ()


def _match_av021_context_expr(
    expr: ast.AST,
    mod: ModuleInfo,
    fn: FunctionInfo,
    index: ProjectIndex | None,
    local_cm_bindings: dict[str, set[str]],
) -> str | None:
    """Return canonical blocking CM name if *expr* enters a known blocking sync CM."""
    if isinstance(expr, ast.Call):
        raw = expr_to_dotted(expr.func)
        if raw:
            resolved = _resolve_dotted_in_mod(raw, mod)
            if resolved in _CLOSING_WRAPPER_NAMES and expr.args:
                return _match_av021_context_expr(expr.args[0], mod, fn, index, local_cm_bindings)
            if resolved in _BLOCKING_CM_CALLS:
                return "builtins.open" if resolved == "open" else resolved
        if isinstance(expr.func, ast.Attribute) and expr.func.attr == "open":
            recv_types = _resolve_av021_expr_type(
                expr.func.value, mod, fn, index, local_cm_bindings
            )
            if any(t in _PATH_TYPE_NAMES for t in recv_types):
                return "pathlib.Path.open"
        return None

    types = _resolve_av021_expr_type(expr, mod, fn, index, local_cm_bindings)
    for typ in types:
        if typ in _BLOCKING_CM_CALLS:
            return "builtins.open" if typ == "open" else typ
    return None


def _collect_av021_raw(
    func_node: ast.AsyncFunctionDef,
    func_info: FunctionInfo,
    module_index: ModuleInfo,
    project_index: ProjectIndex | None,
    *,
    av001_reported_lines: AbstractSet[int] = frozenset(),
) -> list[RawIntraDiagnostic]:
    """Collect raw `AV021` diagnostics for synchronous blocking `with` inside *func_node*."""
    local_cm_bindings: dict[str, set[str]] = {}
    raw_results: list[RawIntraDiagnostic] = []
    emitted_locs: set[tuple[int, int]] = set()

    def _record_local_binding(
        target: ast.AST, value: ast.AST | None, *, branch_merge: bool
    ) -> None:
        if not isinstance(target, ast.Name):
            return
        tname = target.id
        if value is None:
            if not branch_merge:
                local_cm_bindings.pop(tname, None)
            return
        resolved_types = _resolve_av021_expr_type(
            value, module_index, func_info, project_index, local_cm_bindings
        )
        blocking_types = {
            ("builtins.open" if t == "open" else t)
            for t in resolved_types
            if t in _BLOCKING_CM_CALLS or t in _PATH_TYPE_NAMES
        }
        if branch_merge:
            if blocking_types:
                local_cm_bindings.setdefault(tname, set()).update(blocking_types)
        else:
            if blocking_types:
                local_cm_bindings[tname] = blocking_types
            else:
                local_cm_bindings.pop(tname, None)

    def _check_with_stmt(stmt: ast.With) -> None:
        for item in stmt.items:
            call_line = getattr(item.context_expr, "lineno", stmt.lineno)
            if call_line in av001_reported_lines:
                continue
            matched = _match_av021_context_expr(
                item.context_expr,
                module_index,
                func_info,
                project_index,
                local_cm_bindings,
            )
            if matched is None:
                continue
            loc_key = (call_line, getattr(item.context_expr, "col_offset", stmt.col_offset) + 1)
            if loc_key in emitted_locs:
                continue
            emitted_locs.add(loc_key)
            desc, suggestion = _BLOCKING_CM_CALLS[matched]
            expr = extract_snippet(module_index.lines, item.context_expr, matched).splitlines()[0]
            raw_results.append(
                RawIntraDiagnostic(
                    rule_id="AV021",
                    line=call_line,
                    col=loc_key[1],
                    end_line=getattr(item.context_expr, "end_lineno", None),
                    end_col=getattr(item.context_expr, "end_col_offset", None),
                    message=(
                        f"Synchronous `with` enters {desc} inside async function `{func_info.name}`"
                    ),
                    symbol=matched,
                    suggestion=suggestion,
                    expression=expr,
                    enclosing_qualname=func_info.qualname,
                )
            )

    def _walk_stmts(stmts: Sequence[ast.stmt], *, in_branch: bool) -> None:
        for stmt in stmts:
            if isinstance(stmt, _NESTED_DEF_NODES):
                continue
            for sub in ast.walk(stmt):
                if isinstance(sub, _NESTED_SCOPE_NODES):
                    continue
                if isinstance(sub, ast.NamedExpr):
                    _record_local_binding(sub.target, sub.value, branch_merge=in_branch)

            if isinstance(stmt, ast.Assign):
                for tgt in stmt.targets:
                    _record_local_binding(tgt, stmt.value, branch_merge=in_branch)
            elif isinstance(stmt, ast.AnnAssign):
                _record_local_binding(stmt.target, stmt.value, branch_merge=in_branch)
            elif isinstance(stmt, ast.With):
                _check_with_stmt(stmt)
                _walk_stmts(stmt.body, in_branch=in_branch)
            elif isinstance(stmt, ast.AsyncWith):
                _walk_stmts(stmt.body, in_branch=in_branch)
            elif isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While)):
                _walk_stmts(stmt.body, in_branch=True)
                _walk_stmts(stmt.orelse, in_branch=True)
            elif isinstance(stmt, (ast.Try, ast.TryStar)):
                _walk_stmts(stmt.body, in_branch=True)
                for h in stmt.handlers:
                    _walk_stmts(h.body, in_branch=True)
                _walk_stmts(stmt.orelse, in_branch=True)
                _walk_stmts(stmt.finalbody, in_branch=True)
            elif isinstance(stmt, ast.Match):
                for case in stmt.cases:
                    _walk_stmts(case.body, in_branch=True)

    _walk_stmts(func_node.body, in_branch=False)
    raw_results.sort(key=lambda r: (r.line, r.col, r.rule_id, r.symbol or ""))
    return raw_results


# ---------------------------------------------------------------------------
# AV022: async-lock-reentrant-deadlock (intra-procedural & inter-procedural)
# ---------------------------------------------------------------------------

_AV022_CONFIRMED_LOCK_TYPES: frozenset[str] = frozenset(
    {
        "asyncio.Lock",
        "asyncio.locks.Lock",
        "anyio.Lock",
        "anyio._synchronization.Lock",
        "trio.Lock",
        "trio.StrictFIFOLock",
    }
)

_AV022_EXCLUDED_TYPE_SUFFIXES: tuple[str, ...] = (
    "Semaphore",
    "BoundedSemaphore",
    "CapacityLimiter",
    "Condition",
    "Barrier",
    "Event",
    "AsyncExitStack",
    "ExitStack",
    "RLock",
)

_AV022_EXCLUDED_NAME_TOKENS: frozenset[str] = frozenset(
    {
        "sem",
        "sems",
        "semaphore",
        "semaphores",
        "limiter",
        "limiters",
        "cond",
        "condition",
        "conditions",
        "barrier",
        "event",
        "stack",
        "rlock",
    }
)

_AV022_LOCK_NAME_TOKENS: frozenset[str] = frozenset({"lock", "mutex"})
_CAMEL_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|\b)|[A-Z]?[a-z]+|\d+")


def _is_confirmed_reentrant_async_lock_type(typ: str) -> bool:
    if not typ or typ.startswith("threading."):
        return False
    if typ in _AV022_CONFIRMED_LOCK_TYPES:
        return True
    last = typ.rsplit(".", maxsplit=1)[-1]
    if any(last.endswith(suffix) for suffix in _AV022_EXCLUDED_TYPE_SUFFIXES):
        return False
    return False


def _is_excluded_lock_type(typ: str) -> bool:
    if not typ:
        return False
    if typ.startswith("threading."):
        return True
    last = typ.rsplit(".", maxsplit=1)[-1]
    return any(last.endswith(suffix) for suffix in _AV022_EXCLUDED_TYPE_SUFFIXES)


def _ident_tokens(ident: str) -> set[str]:
    tokens: set[str] = set()
    for part in ident.lower().split("_"):
        if not part:
            continue
        tokens.add(part.rstrip("0123456789"))
    for part in _CAMEL_SPLIT_RE.findall(ident):
        low = part.lower().rstrip("0123456789")
        if low:
            tokens.add(low)
    return tokens


def _identifier_is_pure_lock_name(ident: str) -> bool:
    tokens = _ident_tokens(ident)
    if tokens & _AV022_EXCLUDED_NAME_TOKENS:
        return False
    return bool(tokens & _AV022_LOCK_NAME_TOKENS)


class _AV022LockResolver:
    """Identify non-reentrant async locks (`asyncio.Lock`, `anyio.Lock`, `trio.Lock`)."""

    def __init__(
        self,
        func_node: ast.AsyncFunctionDef,
        func_info: FunctionInfo,
        module_index: ModuleInfo,
        project_index: ProjectIndex | None,
    ) -> None:
        self._mod = module_index
        self._fn = func_info
        self._index = project_index
        self._var_types: dict[str, set[str]] = {}
        self._attr_types: dict[str, set[str]] = {}

        for name, typ in module_index.module_var_types.items():
            self._var_types.setdefault(name, set()).add(typ)
        for name, typ in func_info.local_types.items():
            self._var_types[name] = {typ}
        for name, union_types in func_info.local_type_union.items():
            self._var_types.setdefault(name, set()).update(union_types)

        if func_info.class_qualname:
            self._collect_class_attr_types(func_info.class_qualname)

        # Own-scope lightweight scan for unindexed local lock assignments/annotations.
        stack: list[ast.AST] = list(func_node.body)
        while stack:
            cur = stack.pop()
            if isinstance(cur, _NESTED_SCOPE_NODES):
                continue
            if isinstance(cur, ast.Assign) and isinstance(cur.value, ast.Call):
                resolved = self._resolve_call_target(cur.value)
                if resolved:
                    for tgt in cur.targets:
                        if isinstance(tgt, ast.Name):
                            self._var_types.setdefault(tgt.id, set()).add(resolved)
                        elif (
                            isinstance(tgt, ast.Attribute)
                            and isinstance(tgt.value, ast.Name)
                            and tgt.value.id == "self"
                        ):
                            self._attr_types.setdefault(tgt.attr, set()).add(resolved)
            elif isinstance(cur, ast.AnnAssign) and isinstance(cur.target, ast.Name):
                ann_dotted = expr_to_dotted(cur.annotation)
                if ann_dotted:
                    ann_res = _resolve_dotted_in_mod(ann_dotted, module_index)
                    self._var_types.setdefault(cur.target.id, set()).add(ann_res)
            for child in ast.iter_child_nodes(cur):
                stack.append(child)

    def _collect_class_attr_types(self, class_qualname: str) -> None:
        visited: set[str] = set()
        queue: deque[str] = deque([class_qualname])
        while queue:
            cqual = queue.popleft()
            if cqual in visited:
                continue
            visited.add(cqual)
            cobj: ClassInfo | None = self._mod.classes.get(cqual)
            if cobj is None and self._index is not None:
                cobj = self._index.classes.get(cqual)
            if cobj is None:
                continue
            for attr, typ in cobj.attr_types.items():
                self._attr_types.setdefault(attr, set()).add(typ)
            for attr, union_types in cobj.attr_type_union.items():
                self._attr_types.setdefault(attr, set()).update(union_types)
            queue.extend(cobj.bases)

    def _resolve_call_target(self, call: ast.Call) -> str | None:
        raw = expr_to_dotted(call.func)
        if not raw:
            return None
        return _resolve_dotted_in_mod(raw, self._mod)

    def lock_key_for_expr(self, expr: ast.AST) -> str | None:
        """Return canonical lock key if *expr* is a non-reentrant async lock, else None."""
        cur = expr
        while isinstance(cur, ast.Await):
            cur = cur.value

        if isinstance(cur, ast.Call):
            return None

        if isinstance(cur, ast.Subscript):
            base_key = self.lock_key_for_expr(cur.value)
            if base_key is None:
                return None
            return _canonical_expr(cur)

        if isinstance(cur, ast.Name):
            types = self._var_types.get(cur.id, set())
            if types:
                if any(_is_excluded_lock_type(t) for t in types):
                    return None
                if any(_is_confirmed_reentrant_async_lock_type(t) for t in types):
                    return cur.id
                return None
            resolved = _resolve_dotted_in_mod(cur.id, self._mod)
            if _is_excluded_lock_type(resolved):
                return None
            if _is_confirmed_reentrant_async_lock_type(resolved):
                return cur.id
            return cur.id if _identifier_is_pure_lock_name(cur.id) else None

        if isinstance(cur, ast.Attribute):
            if isinstance(cur.value, ast.Name) and cur.value.id == "self":
                types = self._attr_types.get(cur.attr, set())
                if types:
                    if any(_is_excluded_lock_type(t) for t in types):
                        return None
                    if any(_is_confirmed_reentrant_async_lock_type(t) for t in types):
                        return f"self.{cur.attr}"
                    return None
                return f"self.{cur.attr}" if _identifier_is_pure_lock_name(cur.attr) else None

            dotted = expr_to_dotted(cur)
            if dotted:
                resolved = _resolve_dotted_in_mod(dotted, self._mod)
                if _is_excluded_lock_type(resolved):
                    return None
                if _is_confirmed_reentrant_async_lock_type(resolved):
                    return _canonical_expr(cur)
                if _identifier_is_pure_lock_name(cur.attr):
                    return _canonical_expr(cur)
            return None

        return None

    def match_lock_method(self, call: ast.Call, method_name: str) -> str | None:
        if not (isinstance(call.func, ast.Attribute) and call.func.attr == method_name):
            return None
        return self.lock_key_for_expr(call.func.value)


def _compute_block_enclosing_async_withs(
    func_node: ast.AsyncFunctionDef,
    cfg: ControlFlowGraph,
) -> dict[int, frozenset[int]]:
    """Map CFG block_id -> frozenset of `id(ast.AsyncWith)` whose bodies enclose that block."""
    node_to_withs: dict[int, frozenset[int]] = {}

    def _mark(stmts: Sequence[ast.stmt], active_withs: frozenset[int]) -> None:
        stack: list[ast.AST] = list(stmts)
        while stack:
            cur = stack.pop()
            if isinstance(cur, _NESTED_DEF_NODES):
                continue
            node_to_withs[id(cur)] = active_withs
            if isinstance(cur, ast.AsyncWith):
                inner_withs = active_withs | {id(cur)}
                for item in cur.items:
                    for sub in ast.walk(item.context_expr):
                        node_to_withs[id(sub)] = active_withs
                _mark(cur.body, inner_withs)
                continue
            for child in ast.iter_child_nodes(cur):
                stack.append(child)

    _mark(func_node.body, frozenset())

    block_withs: dict[int, frozenset[int]] = {}
    for bid, blk in cfg.blocks.items():
        if blk.label == "with_enter":
            # A `with_enter` block's first event is the AsyncWith entering itself.
            found: frozenset[int] | None = None
            for ev_kind, ev_node in blk.events:
                if ev_kind == "with_enter" and isinstance(ev_node, ast.AsyncWith):
                    found = node_to_withs.get(id(ev_node), frozenset()) | {id(ev_node)}
                    break
                if id(ev_node) in node_to_withs:
                    found = node_to_withs[id(ev_node)]
                    break
            block_withs[bid] = found if found is not None else frozenset()
            continue

        found = None
        for stmt in blk.stmts:
            if id(stmt) in node_to_withs:
                found = node_to_withs[id(stmt)]
                break
        if found is None:
            for _ev_kind, ev_node in blk.events:
                if id(ev_node) in node_to_withs:
                    found = node_to_withs[id(ev_node)]
                    break
        block_withs[bid] = found if found is not None else frozenset()

    return block_withs


def _extract_not_locked_guard(
    test: ast.expr,
    resolver: _AV022LockResolver,
    *,
    is_then: bool,
) -> str | None:
    """Return lock_key if branch condition asserts `not lock.locked()`."""
    if not is_then:
        return None
    if (
        isinstance(test, ast.UnaryOp)
        and isinstance(test.op, ast.Not)
        and isinstance(test.operand, ast.Call)
        and not test.operand.args
        and not test.operand.keywords
    ):
        return resolver.match_lock_method(test.operand, "locked")
    return None


_AV022HeldLock = tuple[str, int | None]  # (lock_key, async_with_node_id | None)
_AV022State = frozenset[_AV022HeldLock]


def _analyze_av022_intra_cfg(
    func_node: ast.AsyncFunctionDef,
    func_info: FunctionInfo,
    cfg: ControlFlowGraph,
    module_index: ModuleInfo,
    project_index: ProjectIndex | None,
) -> tuple[
    _AV022LockResolver,
    dict[int, _AV022State],
    list[tuple[str, ast.AST, str]],
]:
    """Run intra-procedural lock-holding CFG analysis on *func_node*.

    Returns `(resolver, converged_in_states, intra_reacquire_hits)` where each hit is
    `(lock_key, node, action_label)`.
    """
    resolver = _AV022LockResolver(func_node, func_info, module_index, project_index)
    block_withs = _compute_block_enclosing_async_withs(func_node, cfg)
    reach = reachable_blocks(cfg)

    def _filter_edge_state(pred_id: int, succ_id: int, state: _AV022State) -> _AV022State:
        if not state:
            return state
        cur = state
        if (pred_id, succ_id) in cfg.exc_edges:
            allowed_withs = block_withs.get(succ_id, frozenset())
            cur = frozenset((lk, wid) for lk, wid in cur if wid is None or wid in allowed_withs)
        pred_blk = cfg.blocks[pred_id]
        succ_blk = cfg.blocks[succ_id]
        if pred_blk.events:
            last_kind, last_node = pred_blk.events[-1]
            if last_kind == "if_test" and isinstance(last_node, ast.expr):
                guard_lk = _extract_not_locked_guard(
                    last_node, resolver, is_then=(succ_blk.label == "if_then")
                )
                if guard_lk is not None:
                    cur = frozenset((lk, wid) for lk, wid in cur if lk != guard_lk)
        return cur

    def _scan_expr_locks(
        node: ast.AST,
        held: set[_AV022HeldLock],
        hits: list[tuple[str, ast.AST, str]] | None,
        *,
        in_await: bool = False,
    ) -> None:
        if isinstance(node, _NESTED_SCOPE_NODES):
            return
        if isinstance(node, ast.Await):
            _scan_expr_locks(node.value, held, hits, in_await=True)
            return
        if isinstance(node, ast.Call):
            for arg in node.args:
                _scan_expr_locks(arg, held, hits, in_await=False)
            for kw in node.keywords:
                _scan_expr_locks(kw.value, held, hits, in_await=False)
            if isinstance(node.func, ast.Attribute) and not isinstance(node.func.value, ast.Name):
                _scan_expr_locks(node.func.value, held, hits, in_await=False)

            acq_lk = resolver.match_lock_method(node, "acquire")
            if acq_lk is not None and in_await:
                if hits is not None and any(lk == acq_lk for lk, _ in held):
                    hits.append((acq_lk, node, f"await {acq_lk}.acquire()"))
                held.add((acq_lk, None))
                return

            rel_lk = resolver.match_lock_method(node, "release")
            if rel_lk is not None:
                held.discard((rel_lk, None))
                return
            return

        for child in ast.iter_child_nodes(node):
            _scan_expr_locks(child, held, hits, in_await=in_await)

    def _transfer(
        bid: int,
        in_state: _AV022State,
        hits: list[tuple[str, ast.AST, str]] | None,
    ) -> _AV022State:
        held = set(in_state)
        blk = cfg.blocks[bid]
        for ev_kind, ev_node in blk.events:
            if ev_kind == "with_enter" and isinstance(ev_node, ast.AsyncWith):
                wid = id(ev_node)
                for item in ev_node.items:
                    _scan_expr_locks(item.context_expr, held, hits, in_await=False)
                    lk = resolver.lock_key_for_expr(item.context_expr)
                    if lk is not None:
                        if hits is not None and any(existing_lk == lk for existing_lk, _ in held):
                            hits.append((lk, item.context_expr, f"async with {lk}"))
                        held.add((lk, wid))
            elif ev_kind == "with_exit" and isinstance(ev_node, ast.AsyncWith):
                wid = id(ev_node)
                held = {(lk, w) for lk, w in held if w != wid}
            elif ev_kind in {"if_test", "match_subject", "match_guard"}:
                _scan_expr_locks(ev_node, held, hits, in_await=False)
            elif ev_kind == "loop_head" and isinstance(ev_node, (ast.For, ast.AsyncFor, ast.While)):
                expr = (
                    ev_node.iter if isinstance(ev_node, (ast.For, ast.AsyncFor)) else ev_node.test
                )
                _scan_expr_locks(expr, held, hits, in_await=False)
            elif ev_kind == "stmt" and isinstance(ev_node, ast.stmt):
                if isinstance(ev_node, _NESTED_DEF_NODES):
                    continue
                for child in ast.iter_child_nodes(ev_node):
                    _scan_expr_locks(child, held, hits, in_await=False)
        return frozenset(held)

    in_states: dict[int, _AV022State] = {}
    out_states: dict[int, _AV022State] = {}
    worklist: deque[int] = deque(sorted(reach))
    in_queue: set[int] = set(reach)
    budget = max(256, len(reach) * 8)
    iters = 0

    while worklist and iters < budget:
        iters += 1
        bid = worklist.popleft()
        in_queue.discard(bid)
        if bid == cfg.entry_id:
            in_val: _AV022State = frozenset()
        else:
            merged: set[_AV022HeldLock] = set()
            for p in cfg.blocks[bid].preds:
                if p in out_states:
                    merged.update(_filter_edge_state(p, bid, out_states[p]))
            in_val = frozenset(merged)
        out_val = _transfer(bid, in_val, None)
        if bid not in out_states or out_states[bid] != out_val or in_states.get(bid) != in_val:
            in_states[bid] = in_val
            out_states[bid] = out_val
            for succ in cfg.blocks[bid].succs:
                if succ in reach and succ not in in_queue:
                    worklist.append(succ)
                    in_queue.add(succ)

    intra_hits: list[tuple[str, ast.AST, str]] = []
    for bid in sorted(reach):
        _transfer(bid, in_states.get(bid, frozenset()), intra_hits)

    return resolver, in_states, intra_hits


def _collect_av022_intra_raw(
    func_node: ast.AsyncFunctionDef,
    func_info: FunctionInfo,
    cfg: ControlFlowGraph | None,
    module_index: ModuleInfo,
    project_index: ProjectIndex | None,
) -> list[RawIntraDiagnostic]:
    """Collect intra-procedural `AV022` raw diagnostics for *func_node*."""
    active_cfg = cfg if cfg is not None else build_cfg(func_node)
    _resolver, _in_states, intra_hits = _analyze_av022_intra_cfg(
        func_node, func_info, active_cfg, module_index, project_index
    )

    emitted: set[tuple[str, int, int]] = set()
    raw_results: list[RawIntraDiagnostic] = []
    for lock_key, node, action_label in intra_hits:
        line = getattr(node, "lineno", func_info.line)
        col = getattr(node, "col_offset", 0) + 1
        key = (lock_key, line, col)
        if key in emitted:
            continue
        emitted.add(key)
        expr = extract_snippet(module_index.lines, node, action_label).splitlines()[0]
        raw_results.append(
            RawIntraDiagnostic(
                rule_id="AV022",
                line=line,
                col=col,
                end_line=getattr(node, "end_lineno", None),
                end_col=getattr(node, "end_col_offset", None),
                message=(
                    f"Reentrant async lock `{lock_key}` acquired while already held in "
                    f"`{func_info.name}` (deadlock)"
                ),
                symbol=lock_key,
                suggestion=(
                    f"Avoid nesting `{lock_key}` acquisitions; release the lock first or "
                    "extract an unlocked helper method."
                ),
                expression=expr,
                enclosing_qualname=func_info.qualname,
            )
        )

    raw_results.sort(key=lambda r: (r.line, r.col, r.rule_id, r.symbol or ""))
    return raw_results


# ---------------------------------------------------------------------------
# Inter-procedural AV022 (`self.<method>(...)` deadlock chain across methods)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _MethodLockSummary:
    """Direct acquisition & awaited `self`/`super` call edges for a method + lock attr."""

    direct_acquire: tuple[ast.AST, str] | None
    awaited_self_calls: tuple[tuple[ast.Call, str, bool], ...]  # (call, method_name, is_super)


def _resolve_self_method_in_hierarchy(
    caller_fn: FunctionInfo,
    method_name: str,
    index: ProjectIndex,
    *,
    is_super: bool = False,
) -> FunctionInfo | None:
    if caller_fn.class_qualname is None:
        return None
    cls_info = index.classes.get(caller_fn.class_qualname)
    if cls_info is None:
        return None

    visited: set[str] = set()
    if is_super:
        queue: deque[str] = deque(cls_info.bases)
        visited.add(cls_info.qualname)
    else:
        queue = deque([cls_info.qualname])

    while queue:
        cqual = queue.popleft()
        if cqual in visited:
            continue
        visited.add(cqual)
        cobj = index.classes.get(cqual)
        if cobj is None:
            continue
        if method_name in cobj.methods and method_name not in cobj.abstract_methods:
            fn = index.functions.get(cobj.methods[method_name])
            if fn is not None:
                return fn
        queue.extend(cobj.bases)
    return None


def _extract_awaited_self_calls(node: ast.AST) -> list[tuple[ast.Call, str, bool]]:
    """Return `(call_node, method_name, is_super)` for awaited `self`/`super()` calls."""
    calls: list[tuple[ast.Call, str, bool]] = []

    def _walk(cur: ast.AST, in_await: bool) -> None:
        if isinstance(cur, _NESTED_SCOPE_NODES):
            return
        if isinstance(cur, ast.Await):
            _walk(cur.value, True)
            return
        if isinstance(cur, ast.Call):
            if in_await and isinstance(cur.func, ast.Attribute):
                recv = cur.func.value
                if isinstance(recv, ast.Name) and recv.id == "self":
                    calls.append((cur, cur.func.attr, False))
                elif (
                    isinstance(recv, ast.Call)
                    and isinstance(recv.func, ast.Name)
                    and recv.func.id == "super"
                ):
                    calls.append((cur, cur.func.attr, True))
            for arg in cur.args:
                _walk(arg, in_await)
            for kw in cur.keywords:
                _walk(kw.value, in_await)
            if isinstance(cur.func, ast.Attribute) and not isinstance(cur.func.value, ast.Name):
                _walk(cur.func.value, in_await)
            return
        for child in ast.iter_child_nodes(cur):
            _walk(child, in_await)

    _walk(node, False)
    return calls


def _summarize_method_for_lock(
    fn: FunctionInfo,
    lock_key: str,
    mod: ModuleInfo,
    index: ProjectIndex,
    cfg_cache: dict[str, ControlFlowGraph],
) -> _MethodLockSummary:
    """Compute whether *fn* can re-acquire *lock_key* on a reachable path before releasing it."""
    if not fn.is_async or not isinstance(fn.node, ast.AsyncFunctionDef):
        return _MethodLockSummary(direct_acquire=None, awaited_self_calls=())

    fn_cfg = cfg_cache.get(fn.qualname)
    if fn_cfg is None:
        fn_cfg = build_cfg(fn.node)
        cfg_cache[fn.qualname] = fn_cfg

    resolver = _AV022LockResolver(fn.node, fn, mod, index)
    reach = reachable_blocks(fn_cfg)

    # State: True means "still vulnerable to re-acquire `lock_key` (not yet released on path)".
    # Note: reachability is disjunctive (True if any path reaches without releasing).
    def _edge_allows(pred_id: int, succ_id: int) -> bool:
        pred_blk = fn_cfg.blocks[pred_id]
        succ_blk = fn_cfg.blocks[succ_id]
        if pred_blk.events:
            last_kind, last_node = pred_blk.events[-1]
            if last_kind == "if_test" and isinstance(last_node, ast.expr):
                guard_lk = _extract_not_locked_guard(
                    last_node, resolver, is_then=(succ_blk.label == "if_then")
                )
                if guard_lk == lock_key:
                    return False
        return True

    def _scan_expr_for_summary(
        expr: ast.AST,
        *,
        vulnerable: bool,
        in_await: bool,
        found_acq: list[tuple[ast.AST, str]],
        found_calls: list[tuple[ast.Call, str, bool]],
    ) -> bool:
        if isinstance(expr, _NESTED_SCOPE_NODES):
            return vulnerable
        if isinstance(expr, ast.Await):
            return _scan_expr_for_summary(
                expr.value,
                vulnerable=vulnerable,
                in_await=True,
                found_acq=found_acq,
                found_calls=found_calls,
            )
        if isinstance(expr, ast.Call):
            for arg in expr.args:
                vulnerable = _scan_expr_for_summary(
                    arg,
                    vulnerable=vulnerable,
                    in_await=in_await,
                    found_acq=found_acq,
                    found_calls=found_calls,
                )
            for kw in expr.keywords:
                vulnerable = _scan_expr_for_summary(
                    kw.value,
                    vulnerable=vulnerable,
                    in_await=in_await,
                    found_acq=found_acq,
                    found_calls=found_calls,
                )
            if isinstance(expr.func, ast.Attribute) and not isinstance(expr.func.value, ast.Name):
                vulnerable = _scan_expr_for_summary(
                    expr.func.value,
                    vulnerable=vulnerable,
                    in_await=in_await,
                    found_acq=found_acq,
                    found_calls=found_calls,
                )

            if vulnerable:
                acq_lk = resolver.match_lock_method(expr, "acquire")
                if acq_lk == lock_key and in_await:
                    found_acq.append((expr, f"await {lock_key}.acquire()"))
                    return False
                rel_lk = resolver.match_lock_method(expr, "release")
                if rel_lk == lock_key:
                    return False
                if in_await and isinstance(expr.func, ast.Attribute):
                    recv = expr.func.value
                    if isinstance(recv, ast.Name) and recv.id == "self":
                        found_calls.append((expr, expr.func.attr, False))
                    elif (
                        isinstance(recv, ast.Call)
                        and isinstance(recv.func, ast.Name)
                        and recv.func.id == "super"
                    ):
                        found_calls.append((expr, expr.func.attr, True))
            return vulnerable

        for child in ast.iter_child_nodes(expr):
            vulnerable = _scan_expr_for_summary(
                child,
                vulnerable=vulnerable,
                in_await=in_await,
                found_acq=found_acq,
                found_calls=found_calls,
            )
        return vulnerable

    in_vuln: dict[int, bool] = {}
    out_vuln: dict[int, bool] = {}
    worklist: deque[int] = deque([fn_cfg.entry_id])
    in_queue: set[int] = {fn_cfg.entry_id}
    budget = max(256, len(reach) * 8)
    iters = 0

    found_acq: list[tuple[ast.AST, str]] = []
    found_calls: list[tuple[ast.Call, str, bool]] = []

    while worklist and iters < budget:
        iters += 1
        bid = worklist.popleft()
        in_queue.discard(bid)
        if bid == fn_cfg.entry_id:
            inv = True
        else:
            inv = any(
                out_vuln.get(p, False) and _edge_allows(p, bid)
                for p in fn_cfg.blocks[bid].preds
                if p in out_vuln and (p, bid) not in fn_cfg.exc_edges
            )

        cur_vuln = inv
        if cur_vuln:
            blk = fn_cfg.blocks[bid]
            for ev_kind, ev_node in blk.events:
                if not cur_vuln:
                    break
                if ev_kind == "with_enter" and isinstance(ev_node, ast.AsyncWith):
                    for item in ev_node.items:
                        cur_vuln = _scan_expr_for_summary(
                            item.context_expr,
                            vulnerable=cur_vuln,
                            in_await=False,
                            found_acq=found_acq,
                            found_calls=found_calls,
                        )
                        if cur_vuln and resolver.lock_key_for_expr(item.context_expr) == lock_key:
                            found_acq.append((item.context_expr, f"async with {lock_key}"))
                            cur_vuln = False
                elif ev_kind in {"if_test", "match_subject", "match_guard"}:
                    cur_vuln = _scan_expr_for_summary(
                        ev_node,
                        vulnerable=cur_vuln,
                        in_await=False,
                        found_acq=found_acq,
                        found_calls=found_calls,
                    )
                elif ev_kind == "loop_head" and isinstance(
                    ev_node, (ast.For, ast.AsyncFor, ast.While)
                ):
                    head_expr = (
                        ev_node.iter
                        if isinstance(ev_node, (ast.For, ast.AsyncFor))
                        else ev_node.test
                    )
                    cur_vuln = _scan_expr_for_summary(
                        head_expr,
                        vulnerable=cur_vuln,
                        in_await=False,
                        found_acq=found_acq,
                        found_calls=found_calls,
                    )
                elif ev_kind == "stmt" and isinstance(ev_node, ast.stmt):
                    if isinstance(ev_node, _NESTED_DEF_NODES):
                        continue
                    for child in ast.iter_child_nodes(ev_node):
                        cur_vuln = _scan_expr_for_summary(
                            child,
                            vulnerable=cur_vuln,
                            in_await=False,
                            found_acq=found_acq,
                            found_calls=found_calls,
                        )
                        if not cur_vuln:
                            break

        if bid not in out_vuln or out_vuln[bid] != cur_vuln or in_vuln.get(bid) != inv:
            in_vuln[bid] = inv
            out_vuln[bid] = cur_vuln
            for succ in fn_cfg.blocks[bid].succs:
                if succ in reach and succ not in in_queue:
                    worklist.append(succ)
                    in_queue.add(succ)

    direct_acq: tuple[ast.AST, str] | None = None
    if found_acq:
        found_acq.sort(
            key=lambda pair: (
                getattr(pair[0], "lineno", fn.line),
                getattr(pair[0], "col_offset", 0),
            )
        )
        direct_acq = found_acq[0]

    dedup_calls: list[tuple[ast.Call, str, bool]] = []
    seen_calls: set[tuple[int, int, str]] = set()
    for call_node, mname, is_sup in found_calls:
        ckey = (call_node.lineno, call_node.col_offset, mname)
        if ckey not in seen_calls:
            seen_calls.add(ckey)
            dedup_calls.append((call_node, mname, is_sup))
    dedup_calls.sort(key=lambda item: (item[0].lineno, item[0].col_offset))

    return _MethodLockSummary(
        direct_acquire=direct_acq,
        awaited_self_calls=tuple(dedup_calls),
    )


def evaluate_v060_interprocedural(
    index: ProjectIndex,
    config: AsyncVetConfig | None = None,
    *,
    max_depth: int | None = None,
    target_rel_paths: AbstractSet[str] | None = None,
    suppression_hits: list[tuple[str, int, str]] | None = None,
) -> list[Diagnostic]:
    """Trace inter-procedural `AV022` re-entrant lock deadlocks across `self.<method>()` calls."""
    if max_depth is not None:
        effective_depth = max_depth
    elif config is not None and config.max_depth != DEFAULT_MAX_DEPTH:
        effective_depth = config.max_depth
    else:
        effective_depth = DEFAULT_AV022_MAX_DEPTH

    if effective_depth <= 0:
        return []

    cfg_cache: dict[str, ControlFlowGraph] = {}
    summary_cache: dict[tuple[str, str], _MethodLockSummary] = {}

    def _get_summary(fn: FunctionInfo, lock_key: str) -> _MethodLockSummary:
        skey = (fn.qualname, lock_key)
        cached = summary_cache.get(skey)
        if cached is not None:
            return cached
        fn_mod = index.modules[fn.module_name]
        summary = _summarize_method_for_lock(fn, lock_key, fn_mod, index, cfg_cache)
        summary_cache[skey] = summary
        return summary

    spec = _V060_RULE_MAP["AV022"]
    diagnostics: list[Diagnostic] = []
    occ_tracker: dict[tuple[str, str, str, str, str], int] = {}
    seen_emits: set[tuple[str, int, int, str]] = set()

    for outer_fn in index.functions.values():
        if not outer_fn.is_async or not isinstance(outer_fn.node, ast.AsyncFunctionDef):
            continue
        if outer_fn.class_qualname is None:
            continue
        if target_rel_paths is not None and outer_fn.rel_posix not in target_rel_paths:
            continue
        mod = index.modules.get(outer_fn.module_name)
        if mod is None:
            continue
        if config is not None and not config.is_rule_enabled("AV022", mod.rel_posix):
            continue

        _may020, _may021, may022 = has_v060_rule_hints(outer_fn.node, mod=mod)
        if not may022:
            continue

        outer_cfg = cfg_cache.get(outer_fn.qualname)
        if outer_cfg is None:
            outer_cfg = build_cfg(outer_fn.node)
            cfg_cache[outer_fn.qualname] = outer_cfg

        _resolver, in_states, _intra_hits = _analyze_av022_intra_cfg(
            outer_fn.node, outer_fn, outer_cfg, mod, index
        )

        # Collect `(held_self_locks, call_node, method_name, is_super)` across reachable blocks.
        reach = reachable_blocks(outer_cfg)
        entry_sites: list[tuple[str, ast.Call, str, bool]] = []
        for bid in sorted(reach):
            held_locks = {lk for lk, _ in in_states.get(bid, frozenset()) if lk.startswith("self.")}
            blk = outer_cfg.blocks[bid]
            # Track lock transitions inside the block precisely so calls after with_exit don't fire.
            cur_held = set(in_states.get(bid, frozenset()))
            for ev_kind, ev_node in blk.events:
                if ev_kind == "with_enter" and isinstance(ev_node, ast.AsyncWith):
                    wid = id(ev_node)
                    for item in ev_node.items:
                        for call_node, mname, is_sup in _extract_awaited_self_calls(
                            item.context_expr
                        ):
                            for lk in sorted(
                                {lk_name for lk_name, _ in cur_held if lk_name.startswith("self.")}
                            ):
                                entry_sites.append((lk, call_node, mname, is_sup))
                        lk_new = _resolver.lock_key_for_expr(item.context_expr)
                        if lk_new is not None:
                            cur_held.add((lk_new, wid))
                elif ev_kind == "with_exit" and isinstance(ev_node, ast.AsyncWith):
                    wid = id(ev_node)
                    cur_held = {(lk_name, w) for lk_name, w in cur_held if w != wid}
                elif ev_kind in {"if_test", "match_subject", "match_guard"}:
                    held_self = sorted(
                        {lk_name for lk_name, _ in cur_held if lk_name.startswith("self.")}
                    )
                    if held_self:
                        for call_node, mname, is_sup in _extract_awaited_self_calls(ev_node):
                            for lk in held_self:
                                entry_sites.append((lk, call_node, mname, is_sup))
                elif ev_kind == "loop_head" and isinstance(
                    ev_node, (ast.For, ast.AsyncFor, ast.While)
                ):
                    head_expr = (
                        ev_node.iter
                        if isinstance(ev_node, (ast.For, ast.AsyncFor))
                        else ev_node.test
                    )
                    held_self = sorted(
                        {lk_name for lk_name, _ in cur_held if lk_name.startswith("self.")}
                    )
                    if held_self:
                        for call_node, mname, is_sup in _extract_awaited_self_calls(head_expr):
                            for lk in held_self:
                                entry_sites.append((lk, call_node, mname, is_sup))
                elif ev_kind == "stmt" and isinstance(ev_node, ast.stmt):
                    if isinstance(ev_node, _NESTED_DEF_NODES):
                        continue
                    # Apply release / acquire side-effects in order while checking awaited calls.
                    for sub in ast.walk(ev_node):
                        if isinstance(sub, ast.Call):
                            rel_lk = _resolver.match_lock_method(sub, "release")
                            if rel_lk is not None:
                                cur_held.discard((rel_lk, None))
                    held_self = sorted(
                        {lk_name for lk_name, _ in cur_held if lk_name.startswith("self.")}
                    )
                    if held_self:
                        for call_node, mname, is_sup in _extract_awaited_self_calls(ev_node):
                            for lk in held_self:
                                entry_sites.append((lk, call_node, mname, is_sup))
                    for sub in ast.walk(ev_node):
                        if isinstance(sub, ast.Await) and isinstance(sub.value, ast.Call):
                            acq_lk = _resolver.match_lock_method(sub.value, "acquire")
                            if acq_lk is not None:
                                cur_held.add((acq_lk, None))
                _ = held_locks

        for lock_key, entry_call, method_name, is_super in entry_sites:
            if suppression_hits is None and mod.suppressions.is_suppressed(
                entry_call.lineno, "AV022"
            ):
                continue
            target_fn = _resolve_self_method_in_hierarchy(
                outer_fn, method_name, index, is_super=is_super
            )
            if target_fn is None or not target_fn.is_async:
                continue

            entry_expr = extract_snippet(
                mod.lines, entry_call, f"self.{method_name}(...)"
            ).splitlines()[0]
            entry_hop = CallHop(
                symbol=outer_fn.qualname,
                kind="async",
                location=Location(
                    file=outer_fn.file,
                    line=entry_call.lineno,
                    col=entry_call.col_offset + 1,
                    end_line=getattr(entry_call, "end_lineno", None),
                    end_col=getattr(entry_call, "end_col_offset", None),
                ),
                expression=f"{entry_expr} [holds {lock_key}]",
            )

            bfs_queue: deque[tuple[FunctionInfo, tuple[CallHop, ...], int]] = deque(
                [(target_fn, (entry_hop,), 1)]
            )
            visited_fns: set[str] = {target_fn.qualname}
            found_terminal: tuple[FunctionInfo, tuple[CallHop, ...], ast.AST, str] | None = None

            while bfs_queue:
                cur_fn, hops, depth = bfs_queue.popleft()
                summary = _get_summary(cur_fn, lock_key)
                if summary.direct_acquire is not None:
                    acq_node, acq_label = summary.direct_acquire
                    found_terminal = (cur_fn, hops, acq_node, acq_label)
                    break
                if depth >= effective_depth:
                    continue
                cur_mod = index.modules.get(cur_fn.module_name)
                if cur_mod is None:
                    continue
                for sub_call, sub_mname, sub_super in summary.awaited_self_calls:
                    nxt_fn = _resolve_self_method_in_hierarchy(
                        cur_fn, sub_mname, index, is_super=sub_super
                    )
                    if nxt_fn is None or not nxt_fn.is_async or nxt_fn.qualname in visited_fns:
                        continue
                    visited_fns.add(nxt_fn.qualname)
                    sub_expr = extract_snippet(
                        cur_mod.lines, sub_call, f"self.{sub_mname}(...)"
                    ).splitlines()[0]
                    mid_hop = CallHop(
                        symbol=cur_fn.qualname,
                        kind="async",
                        location=Location(
                            file=cur_fn.file,
                            line=sub_call.lineno,
                            col=sub_call.col_offset + 1,
                            end_line=getattr(sub_call, "end_lineno", None),
                            end_col=getattr(sub_call, "end_col_offset", None),
                        ),
                        expression=sub_expr,
                    )
                    bfs_queue.append((nxt_fn, (*hops, mid_hop), depth + 1))

            if found_terminal is None:
                continue

            if suppression_hits is not None and mod.suppressions.is_suppressed(
                entry_call.lineno, "AV022"
            ):
                suppression_hits.append((mod.rel_posix, entry_call.lineno, "AV022"))
                continue

            term_fn, hops, acq_node, acq_label = found_terminal
            term_mod = index.modules[term_fn.module_name]
            acq_expr = extract_snippet(term_mod.lines, acq_node, acq_label).splitlines()[0]
            terminal_hop = CallHop(
                symbol=term_fn.qualname,
                kind="async",
                location=Location(
                    file=term_fn.file,
                    line=getattr(acq_node, "lineno", term_fn.line),
                    col=getattr(acq_node, "col_offset", 0) + 1,
                    end_line=getattr(acq_node, "end_lineno", None),
                    end_col=getattr(acq_node, "end_col_offset", None),
                ),
                expression=f"{acq_expr} [re-acquires {lock_key}]",
            )
            full_chain = (*hops, terminal_hop)

            emit_key = (
                mod.rel_posix,
                entry_call.lineno,
                entry_call.col_offset + 1,
                lock_key,
            )
            if emit_key in seen_emits:
                continue
            seen_emits.add(emit_key)

            diag_expr = (
                f"self.{outer_fn.name}() [holds {lock_key}] -> "
                f"self.{term_fn.name}() [re-acquires {lock_key}]"
            )
            occ_key = (
                mod.rel_posix,
                outer_fn.qualname,
                "AV022",
                lock_key,
                " ".join(diag_expr.split()),
            )
            occ_index = occ_tracker.get(occ_key, 0)
            occ_tracker[occ_key] = occ_index + 1
            fingerprint = compute_fingerprint(
                mod.rel_posix,
                "AV022",
                lock_key,
                diag_expr,
                enclosing_qualname=outer_fn.qualname,
                occurrence_index=occ_index,
            )
            diagnostics.append(
                Diagnostic(
                    rule_id=spec.id,
                    rule_name=spec.name,
                    message=(
                        f"Reentrant async lock `{lock_key}` held in `{outer_fn.name}` across "
                        f"`{entry_expr}` and re-acquired in `{term_fn.name}` (deadlock)"
                    ),
                    severity=spec.severity,
                    category=spec.category,
                    location=Location(
                        file=mod.file,
                        line=entry_call.lineno,
                        col=entry_call.col_offset + 1,
                        end_line=getattr(entry_call, "end_lineno", None),
                        end_col=getattr(entry_call, "end_col_offset", None),
                    ),
                    symbol=lock_key,
                    suggestion=(
                        f"Release `{lock_key}` before awaiting `self.{method_name}(...)`, or "
                        "extract an unlocked internal helper method."
                    ),
                    call_chain=full_chain,
                    fingerprint=fingerprint,
                    enclosing_qualname=outer_fn.qualname,
                    occurrence_index=occ_index,
                )
            )

    diagnostics.sort(key=lambda d: d.sort_key())
    return diagnostics


# ---------------------------------------------------------------------------
# Public evaluation APIs
# ---------------------------------------------------------------------------


def collect_v060_raw_diagnostics(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    func_info: FunctionInfo,
    cfg: ControlFlowGraph | None,
    module_index: ModuleInfo,
    project_index: ProjectIndex | None,
    rel_path: str,
    *,
    hints: tuple[bool, bool, bool] | None = None,
    av005_reported_lines: AbstractSet[int] = frozenset(),
    av001_reported_lines: AbstractSet[int] = frozenset(),
) -> list[RawIntraDiagnostic]:
    """Collect unfiltered raw `AV020`, `AV021`, and intra `AV022` diagnostics for *func_node*."""
    _ = rel_path
    may_av020, may_av021, may_av022 = (
        hints if hints is not None else has_v060_rule_hints(func_node, mod=module_index)
    )
    raw: list[RawIntraDiagnostic] = []
    if may_av020:
        raw.extend(
            _collect_av020_raw(
                func_node,
                func_info,
                cfg,
                module_index,
                project_index,
                av005_reported_lines=av005_reported_lines,
            )
        )
    if may_av021 and isinstance(func_node, ast.AsyncFunctionDef):
        raw.extend(
            _collect_av021_raw(
                func_node,
                func_info,
                module_index,
                project_index,
                av001_reported_lines=av001_reported_lines,
            )
        )
    if may_av022 and isinstance(func_node, ast.AsyncFunctionDef):
        raw.extend(
            _collect_av022_intra_raw(
                func_node,
                func_info,
                cfg,
                module_index,
                project_index,
            )
        )
    raw.sort(key=lambda r: (r.line, r.col, r.rule_id, r.symbol or ""))
    return raw


def evaluate_av020(
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    func_info: FunctionInfo,
    cfg: ControlFlowGraph | None,
    module_index: ModuleInfo,
    project_index: ProjectIndex | None,
    rel_path: str,
    *,
    av005_reported_lines: AbstractSet[int] = frozenset(),
    config: AsyncVetConfig | None = None,
) -> list[Diagnostic]:
    """Evaluate `AV020` (`fire-and-forget-task`) on *func_node*."""
    raw = _collect_av020_raw(
        func_node,
        func_info,
        cfg,
        module_index,
        project_index,
        av005_reported_lines=av005_reported_lines,
    )
    return _raw_to_diagnostics(raw, module_index, rel_path, config=config)


def evaluate_av021(
    func_node: ast.AsyncFunctionDef,
    func_info: FunctionInfo,
    module_index: ModuleInfo,
    project_index: ProjectIndex | None,
    rel_path: str,
    *,
    av001_reported_lines: AbstractSet[int] = frozenset(),
    config: AsyncVetConfig | None = None,
) -> list[Diagnostic]:
    """Evaluate `AV021` (`sync-context-manager-in-async`) on *func_node*."""
    raw = _collect_av021_raw(
        func_node,
        func_info,
        module_index,
        project_index,
        av001_reported_lines=av001_reported_lines,
    )
    return _raw_to_diagnostics(raw, module_index, rel_path, config=config)


def evaluate_av022(
    func_node: ast.AsyncFunctionDef,
    func_info: FunctionInfo,
    cfg: ControlFlowGraph | None,
    module_index: ModuleInfo,
    project_index: ProjectIndex | None,
    rel_path: str,
    *,
    config: AsyncVetConfig | None = None,
) -> list[Diagnostic]:
    """Evaluate intra-procedural `AV022` (`async-lock-reentrant-deadlock`) on *func_node*."""
    raw = _collect_av022_intra_raw(
        func_node,
        func_info,
        cfg,
        module_index,
        project_index,
    )
    return _raw_to_diagnostics(raw, module_index, rel_path, config=config)


def evaluate_v060_intra_module(
    mod: ModuleInfo,
    index: ProjectIndex | None = None,
    config: AsyncVetConfig | None = None,
    *,
    av005_reported_lines: AbstractSet[int] = frozenset(),
    av001_reported_lines: AbstractSet[int] = frozenset(),
) -> list[Diagnostic]:
    """Evaluate all intra-procedural v0.6.0 rules (`AV020`, `AV021`, intra `AV022`) on *mod*."""
    raw_all: list[RawIntraDiagnostic] = []
    for fn in mod.functions:
        if fn.node is None:
            continue
        may020, may021, may022 = has_v060_rule_hints(fn.node, mod=mod)
        if not (may020 or may021 or may022):
            continue
        raw_all.extend(
            collect_v060_raw_diagnostics(
                fn.node,
                fn,
                None,
                mod,
                index,
                mod.rel_posix,
                hints=(may020, may021, may022),
                av005_reported_lines=av005_reported_lines,
                av001_reported_lines=av001_reported_lines,
            )
        )
    return _raw_to_diagnostics(raw_all, mod, mod.rel_posix, config=config)


def evaluate_v060_module(
    mod: ModuleInfo,
    index: ProjectIndex | None = None,
    config: AsyncVetConfig | None = None,
    *,
    av005_reported_lines: AbstractSet[int] = frozenset(),
    av001_reported_lines: AbstractSet[int] = frozenset(),
    max_depth: int | None = None,
) -> list[Diagnostic]:
    """Evaluate all v0.6.0 rules (intra + inter-procedural `AV022`) on *mod*."""
    diagnostics = evaluate_v060_intra_module(
        mod,
        index,
        config,
        av005_reported_lines=av005_reported_lines,
        av001_reported_lines=av001_reported_lines,
    )
    if index is not None:
        diagnostics.extend(
            evaluate_v060_interprocedural(
                index,
                config,
                max_depth=max_depth,
                target_rel_paths={mod.rel_posix},
            )
        )
    diagnostics.sort(key=lambda d: d.sort_key())
    return diagnostics
