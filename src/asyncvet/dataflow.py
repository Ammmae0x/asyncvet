"""CFG-backed forward dataflow rules for asyncvet v0.5.0 (`AV018`, `AV019`)."""

from __future__ import annotations

import ast
import re
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from asyncvet.cfg import ControlFlowGraph, reachable_blocks, solve_forward_dataflow
from asyncvet.indexer import (
    ClassInfo,
    FunctionInfo,
    ModuleInfo,
    ProjectIndex,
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

# ---------------------------------------------------------------------------
# Rule metadata specifications (AV018, AV019)
# ---------------------------------------------------------------------------

V050_RULE_SPECS: tuple[RuleSpec, ...] = (
    RuleSpec(
        id="AV018",
        name="shared-state-race-across-await",
        severity=Severity.WARNING,
        category=Category.CONCURRENCY,
        summary=(
            "Read-modify-write or check-then-act on `self.<attr>` spans an `await` without an "
            "async lock."
        ),
        explanation=(
            "Reading `self.<attr>` into a local variable, checking container membership on "
            "`self.<attr>`, or executing `self.<attr> <op>= await ...` suspends the coroutine "
            "between reading and writing shared instance state. Another concurrent task can "
            "mutate `self.<attr>` during the `await`, causing lost updates or `KeyError` races "
            "unless protected by an async lock such as `asyncio.Lock`."
        ),
        bad_example=(
            "class Counter:\n"
            "    def __init__(self) -> None:\n"
            "        self._count = 0\n\n"
            "    async def increment(self) -> None:\n"
            "        cur = self._count\n"
            "        await asyncio.sleep(0)\n"
            "        self._count = cur + 1"
        ),
        good_example=(
            "class Counter:\n"
            "    def __init__(self) -> None:\n"
            "        self._count = 0\n"
            "        self._lock = asyncio.Lock()\n\n"
            "    async def increment(self) -> None:\n"
            "        async with self._lock:\n"
            "            cur = self._count\n"
            "            await asyncio.sleep(0)\n"
            "            self._count = cur + 1"
        ),
    ),
    RuleSpec(
        id="AV019",
        name="unclosed-async-generator",
        severity=Severity.WARNING,
        category=Category.TASK_LIFECYCLE,
        summary=(
            "Manually stepped async generator is not guaranteed to be closed via `aclose()` "
            "or `aclosing()`."
        ),
        explanation=(
            "Advancing a locally created async generator with `anext()`, `__anext__()`, or "
            "`asend()` without wrapping it in `async with contextlib.aclosing(gen):` or closing "
            "it via `await gen.aclose()` along all non-exceptional exit paths defers cleanup of "
            "its `try`/`finally` and `async with` blocks to garbage collection or event-loop "
            "shutdown, where cleanup may run in the wrong task or raise `RuntimeError`."
        ),
        bad_example=(
            "async def first_item() -> int:\n    gen = stream_items()\n    return await anext(gen)"
        ),
        good_example=(
            "import contextlib\n\n"
            "async def first_item() -> int:\n"
            "    async with contextlib.aclosing(stream_items()) as gen:\n"
            "        return await anext(gen)"
        ),
    ),
)

_V050_RULE_MAP: dict[str, RuleSpec] = {spec.id: spec for spec in V050_RULE_SPECS}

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
_AV018_HINT_MUTATORS: frozenset[str] = frozenset({"pop", "remove", "add", "append", "setdefault"})

# ---------------------------------------------------------------------------
# Fast single-pass pre-gating helper
# ---------------------------------------------------------------------------


def has_v050_rule_hints(func_node: ast.AsyncFunctionDef) -> tuple[bool, bool]:
    """Return `(may_trigger_av018, may_trigger_av019)` via a single cheap own-scope AST pass."""
    has_self_attr = False
    has_suspension = False
    has_manual_step = False

    stack: list[ast.AST] = list(func_node.body)
    while stack:
        node = stack.pop()
        if isinstance(node, _SKIP_HINT_NODES):
            continue

        if isinstance(node, (ast.Await, ast.AsyncWith, ast.AsyncFor)) or (
            isinstance(node, ast.comprehension) and node.is_async
        ):
            has_suspension = True
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
        ):
            has_self_attr = True
        elif isinstance(node, ast.Call) and (
            (isinstance(node.func, ast.Name) and node.func.id == "anext")
            or (
                isinstance(node.func, ast.Attribute)
                and node.func.attr in {"__anext__", "asend", "athrow", "anext"}
            )
        ):
            has_manual_step = True

        if has_self_attr and has_suspension and has_manual_step:
            return True, True

        for child in ast.iter_child_nodes(node):
            if not isinstance(child, _LEAF_HINT_NODES):
                stack.append(child)

    return (has_self_attr and has_suspension), has_manual_step


def has_v050_cfg_hints(
    func_node: ast.AsyncFunctionDef,
    *,
    scope_nodes: Sequence[ast.AST] | None = None,
    has_async_suspension: bool | None = None,
) -> tuple[bool, bool]:
    """Tight pre-gate deciding whether *func_node* needs CFG construction for AV018/AV019.

    When *scope_nodes* (already collected by `_scan_own_scope_summary`) is supplied, reuses
    that flat node list with zero additional `ast.iter_child_nodes` traversal.
    """
    has_suspension = bool(has_async_suspension) if has_async_suspension is not None else False
    has_manual_step = False
    has_aug_assign_self = False
    written_self_attrs: set[str] = set()
    read_self_attrs: set[str] = set()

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
        if not has_suspension and (
            isinstance(node, (ast.Await, ast.AsyncWith, ast.AsyncFor))
            or (isinstance(node, ast.comprehension) and node.is_async)
        ):
            has_suspension = True
        elif isinstance(node, ast.AugAssign):
            tgt = node.target
            if (
                isinstance(tgt, ast.Attribute)
                and isinstance(tgt.value, ast.Name)
                and tgt.value.id == "self"
            ) or (
                isinstance(tgt, ast.Subscript)
                and isinstance(tgt.value, ast.Attribute)
                and isinstance(tgt.value.value, ast.Name)
                and tgt.value.value.id == "self"
            ):
                has_aug_assign_self = True
        elif isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id == "self":
                if isinstance(node.ctx, (ast.Store, ast.Del)):
                    written_self_attrs.add(node.attr)
                else:
                    read_self_attrs.add(node.attr)
        elif isinstance(node, ast.Subscript):
            if (
                isinstance(node.ctx, (ast.Store, ast.Del))
                and isinstance(node.value, ast.Attribute)
                and isinstance(node.value.value, ast.Name)
                and node.value.value.id == "self"
            ):
                written_self_attrs.add(node.value.attr)
        elif isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name):
                if fn.id == "anext":
                    has_manual_step = True
            elif isinstance(fn, ast.Attribute):
                attr = fn.attr
                if attr in {"__anext__", "asend", "athrow", "anext"}:
                    has_manual_step = True
                elif (
                    attr in _AV018_HINT_MUTATORS
                    and isinstance(fn.value, ast.Attribute)
                    and isinstance(fn.value.value, ast.Name)
                    and fn.value.value.id == "self"
                ):
                    written_self_attrs.add(fn.value.attr)

    may_av018 = has_suspension and (
        has_aug_assign_self or bool(written_self_attrs and (written_self_attrs & read_self_attrs))
    )
    return may_av018, has_manual_step


# ---------------------------------------------------------------------------
# Shared AST & index helpers
# ---------------------------------------------------------------------------

_ASYNC_LOCK_TYPE_QUALIFIED: frozenset[str] = frozenset(
    {
        "asyncio.Lock",
        "asyncio.Semaphore",
        "asyncio.BoundedSemaphore",
        "asyncio.Condition",
        "asyncio.Barrier",
        "asyncio.locks.Lock",
        "asyncio.locks.Semaphore",
        "asyncio.locks.BoundedSemaphore",
        "asyncio.locks.Condition",
        "asyncio.locks.Barrier",
        "anyio.Lock",
        "anyio.Semaphore",
        "anyio.CapacityLimiter",
        "anyio.Condition",
        "trio.Lock",
        "trio.Semaphore",
        "trio.CapacityLimiter",
        "trio.Condition",
        "trio.StrictFIFOLock",
    }
)

_ASYNC_LOCK_TYPE_SUFFIXES: tuple[str, ...] = (
    "Lock",
    "RLock",
    "RWLock",
    "Semaphore",
    "BoundedSemaphore",
    "CapacityLimiter",
    "Condition",
    "Mutex",
    "Gate",
    "Guard",
)

_LOCK_SUBSTRING_KEYWORDS: tuple[str, ...] = (
    "lock",
    "semaphore",
    "mutex",
    "guard",
    "limiter",
    "gate",
    "rwlock",
    "rlock",
    "critical",
)

_LOCK_EXACT_TOKENS: frozenset[str] = frozenset(
    {
        "sem",
        "sems",
        "lock",
        "locks",
        "rwlock",
        "rlock",
        "mutex",
        "guard",
        "limiter",
        "gate",
        "critical",
        "condition",
        "semaphore",
    }
)

_CAMEL_SPLIT_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|\b)|[A-Z]?[a-z]+|\d+")

_CONTAINER_READ_METHODS: frozenset[str] = frozenset(
    {
        "get",
        "copy",
        "keys",
        "values",
        "items",
        "count",
        "index",
        "peek",
        "top",
        "union",
        "intersection",
        "difference",
        "symmetric_difference",
    }
)

_LOCAL_VALUE_READ_METHODS: frozenset[str] = _CONTAINER_READ_METHODS | frozenset(
    {
        "strip",
        "lstrip",
        "rstrip",
        "lower",
        "upper",
        "replace",
        "split",
        "rsplit",
        "join",
        "format",
        "encode",
        "decode",
    }
)

_PURE_READ_TRANSFORM_CALLS: frozenset[str] = frozenset(
    {
        "list",
        "dict",
        "set",
        "frozenset",
        "tuple",
        "len",
        "int",
        "float",
        "str",
        "bytes",
        "bool",
        "abs",
        "round",
        "min",
        "max",
        "sum",
        "sorted",
        "reversed",
        "any",
        "all",
        "copy",
        "deepcopy",
        "copy.copy",
        "copy.deepcopy",
        "builtins.list",
        "builtins.dict",
        "builtins.set",
        "builtins.frozenset",
        "builtins.tuple",
        "builtins.len",
    }
)

_GUARD_IN_MUTATORS: frozenset[str] = frozenset({"pop", "remove"})
_GUARD_NOT_IN_MUTATORS: frozenset[str] = frozenset({"add", "append", "setdefault"})

_READONLY_INSPECT_CALLS: frozenset[str] = frozenset(
    {
        "print",
        "repr",
        "str",
        "type",
        "id",
        "len",
        "isinstance",
        "issubclass",
        "bool",
        "hasattr",
        "getattr",
        "dir",
        "vars",
        "callable",
    }
)

_NON_ASYNC_GEN_BUILTINS: frozenset[str] = frozenset(
    {
        "iter",
        "list",
        "dict",
        "set",
        "frozenset",
        "tuple",
        "str",
        "bytes",
        "bytearray",
        "memoryview",
        "int",
        "float",
        "complex",
        "bool",
        "object",
        "type",
        "super",
        "range",
        "enumerate",
        "zip",
        "map",
        "filter",
        "reversed",
        "sorted",
        "open",
        "slice",
        "property",
        "classmethod",
        "staticmethod",
        "builtins.iter",
        "builtins.list",
        "builtins.dict",
        "builtins.set",
        "builtins.tuple",
        "builtins.range",
        "builtins.zip",
        "builtins.enumerate",
        "builtins.map",
        "builtins.filter",
        "builtins.reversed",
        "builtins.open",
    }
)


def _resolve_dotted_in_mod(raw: str, mod: ModuleInfo) -> str:
    parts = raw.split(".")
    head = parts[0]
    if head in mod.imports:
        return ".".join([mod.imports[head], *parts[1:]])
    return raw


def _is_async_lock_type_name(typ: str) -> bool:
    if not typ or typ.startswith("threading."):
        return False
    if typ in _ASYNC_LOCK_TYPE_QUALIFIED:
        return True
    last = typ.rsplit(".", maxsplit=1)[-1]
    return any(last.endswith(suffix) for suffix in _ASYNC_LOCK_TYPE_SUFFIXES)


def _identifier_looks_like_lock(ident: str) -> bool:
    lowered = ident.lower()
    if any(kw in lowered for kw in _LOCK_SUBSTRING_KEYWORDS):
        return True
    for part in lowered.split("_"):
        if not part:
            continue
        stripped = part.rstrip("0123456789")
        if stripped in _LOCK_EXACT_TOKENS:
            return True
    for token in _CAMEL_SPLIT_RE.findall(ident):
        low = token.lower().rstrip("0123456789")
        if low in _LOCK_EXACT_TOKENS:
            return True
    return False


def _self_attr_name(node: ast.AST) -> str | None:
    """Return `<attr>` if *node* is `self.<attr>`, else None."""
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    ):
        return node.attr
    return None


def _self_subscript_attr_and_key(node: ast.AST) -> tuple[str, ast.expr] | None:
    """Return `(<attr>, key_expr)` if *node* is `self.<attr>[key_expr]`, else None."""
    if isinstance(node, ast.Subscript):
        attr = _self_attr_name(node.value)
        if attr is not None:
            return attr, node.slice
    return None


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


def _collect_load_names(node: ast.AST) -> frozenset[str]:
    names: set[str] = set()
    stack: list[ast.AST] = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, _NESTED_SCOPE_NODES):
            continue
        if isinstance(cur, ast.Name):
            names.add(cur.id)
        for child in ast.iter_child_nodes(cur):
            stack.append(child)
    return frozenset(names)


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


def _expr_contains_await(node: ast.AST) -> bool:
    stack: list[ast.AST] = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, _NESTED_SCOPE_NODES):
            continue
        if isinstance(cur, ast.Await):
            return True
        if isinstance(cur, ast.comprehension) and cur.is_async:
            return True
        for child in ast.iter_child_nodes(cur):
            stack.append(child)
    return False


def _collect_finally_stmt_ids(func_node: ast.AsyncFunctionDef) -> set[int]:
    """Return `id(stmt)` for all statements nested inside any `finally` block in own scope."""
    ids: set[int] = set()

    def _mark_tree(stmts: Sequence[ast.stmt]) -> None:
        stack: list[ast.AST] = list(stmts)
        while stack:
            cur = stack.pop()
            if isinstance(cur, _NESTED_DEF_NODES):
                continue
            if isinstance(cur, ast.stmt):
                ids.add(id(cur))
            for child in ast.iter_child_nodes(cur):
                stack.append(child)

    walk_stack: list[ast.AST] = list(func_node.body)
    while walk_stack:
        cur = walk_stack.pop()
        if isinstance(cur, _NESTED_DEF_NODES):
            continue
        if isinstance(cur, (ast.Try, ast.TryStar)) and cur.finalbody:
            _mark_tree(cur.finalbody)
        for child in ast.iter_child_nodes(cur):
            walk_stack.append(child)
    return ids


def _collect_external_and_closure_names(fn_node: ast.AsyncFunctionDef) -> tuple[set[str], set[str]]:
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


def _raw_to_diagnostics(
    raw_items: Sequence[RawIntraDiagnostic],
    module_index: ModuleInfo,
    rel_path: str,
) -> list[Diagnostic]:
    """Convert raw v0.5.0 findings into fingerprinted `Diagnostic` objects."""
    rel_posix = rel_path.replace("\\", "/") if rel_path else module_index.rel_posix
    occ_tracker: dict[tuple[str, str, str, str, str], int] = {}
    out: list[Diagnostic] = []
    for raw in raw_items:
        if module_index.suppressions.is_suppressed(raw.line, raw.rule_id):
            continue
        spec = _V050_RULE_MAP[raw.rule_id]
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
                    file=module_index.file,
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
# AV018: shared-state-race-across-await
# ---------------------------------------------------------------------------

# State representation for AV018 forward dataflow (immutable / hashable for fixed-point comparison):
# - held_locks: frozenset[str]
# - local_reads: tuple of (var_name, tuple of (attr_name, protecting_locks, stale))
# - guards: tuple of (attr_name, key_expr, kind, key_vars, protecting_locks, stale)
# - written_attrs: frozenset[str] (attrs written directly before an await; used for finally restore)
_ReadEntry = tuple[str, frozenset[str], bool]
_LocalReadsFrozen = tuple[tuple[str, tuple[_ReadEntry, ...]], ...]
_GuardEntry = tuple[str, str, str, frozenset[str], frozenset[str], bool]
_GuardsFrozen = tuple[_GuardEntry, ...]
_AV018State = tuple[frozenset[str], _LocalReadsFrozen, _GuardsFrozen, frozenset[str]]

_EMPTY_AV018_STATE: _AV018State = (frozenset(), (), (), frozenset())


class _AV018LockResolver:
    """Recognize async locks/semaphores/mutexes from type info, imports, and names."""

    def __init__(
        self,
        func_node: ast.AsyncFunctionDef,
        func_info: FunctionInfo,
        module_index: ModuleInfo,
        project_index: ProjectIndex | None,
    ) -> None:
        self._mod = module_index
        self._lock_vars: set[str] = set()
        self._lock_attrs: set[str] = set()
        self._exit_stack_vars: set[str] = set()

        for name, typ in module_index.module_var_types.items():
            if _is_async_lock_type_name(typ):
                self._lock_vars.add(name)

        for name, typ in func_info.local_types.items():
            if _is_async_lock_type_name(typ):
                self._lock_vars.add(name)
            else:
                self._lock_vars.discard(name)
            if typ.endswith("AsyncExitStack"):
                self._exit_stack_vars.add(name)
        for name, union_types in func_info.local_type_union.items():
            if any(_is_async_lock_type_name(t) for t in union_types):
                self._lock_vars.add(name)
            if any(t.endswith("AsyncExitStack") for t in union_types):
                self._exit_stack_vars.add(name)

        if func_info.class_qualname:
            self._collect_class_lock_attrs(func_info.class_qualname, module_index, project_index)

        # Lightweight own-scope scan so even minimally constructed FunctionInfo objects recognize
        # local lock assignments/annotations and AsyncExitStack variables.
        stack: list[ast.AST] = list(func_node.body)
        while stack:
            cur = stack.pop()
            if isinstance(cur, _NESTED_SCOPE_NODES):
                continue
            if isinstance(cur, ast.Assign) and isinstance(cur.value, ast.Call):
                resolved = self._resolve_call_target(cur.value)
                if resolved and _is_async_lock_type_name(resolved):
                    for target in cur.targets:
                        if isinstance(target, ast.Name):
                            self._lock_vars.add(target.id)
                elif resolved and resolved.endswith("AsyncExitStack"):
                    for target in cur.targets:
                        if isinstance(target, ast.Name):
                            self._exit_stack_vars.add(target.id)
            elif isinstance(cur, ast.AnnAssign) and isinstance(cur.target, ast.Name):
                ann_dotted = expr_to_dotted(cur.annotation)
                if ann_dotted:
                    ann_res = _resolve_dotted_in_mod(ann_dotted, module_index)
                    if _is_async_lock_type_name(ann_res):
                        self._lock_vars.add(cur.target.id)
                    elif ann_res.endswith("AsyncExitStack"):
                        self._exit_stack_vars.add(cur.target.id)
            elif isinstance(cur, ast.AsyncWith):
                for item in cur.items:
                    if isinstance(item.context_expr, ast.Call) and isinstance(
                        item.optional_vars, ast.Name
                    ):
                        resolved = self._resolve_call_target(item.context_expr)
                        if resolved and resolved.endswith("AsyncExitStack"):
                            self._exit_stack_vars.add(item.optional_vars.id)
            for child in ast.iter_child_nodes(cur):
                stack.append(child)

    def _collect_class_lock_attrs(
        self,
        class_qualname: str,
        module_index: ModuleInfo,
        project_index: ProjectIndex | None,
    ) -> None:
        visited: set[str] = set()
        queue: deque[str] = deque([class_qualname])
        while queue:
            cqual = queue.popleft()
            if cqual in visited:
                continue
            visited.add(cqual)
            cobj: ClassInfo | None = module_index.classes.get(cqual)
            if cobj is None and project_index is not None:
                cobj = project_index.classes.get(cqual)
            if cobj is None:
                continue
            for attr, typ in cobj.attr_types.items():
                if _is_async_lock_type_name(typ):
                    self._lock_attrs.add(attr)
            for attr, types in cobj.attr_type_union.items():
                if any(_is_async_lock_type_name(t) for t in types):
                    self._lock_attrs.add(attr)
            queue.extend(cobj.bases)

    def _resolve_call_target(self, call: ast.Call) -> str | None:
        raw = expr_to_dotted(call.func)
        if not raw:
            return None
        return _resolve_dotted_in_mod(raw, self._mod)

    def is_exit_stack_expr(self, expr: ast.AST) -> bool:
        if isinstance(expr, ast.Name):
            return expr.id in self._exit_stack_vars
        if isinstance(expr, ast.Call):
            resolved = self._resolve_call_target(expr)
            return bool(resolved and resolved.endswith("AsyncExitStack"))
        return False

    def is_async_lock_expr(self, expr: ast.AST) -> bool:
        """Return True if *expr* represents an async lock/semaphore/mutex guard."""
        cur = expr
        while isinstance(cur, ast.Await):
            cur = cur.value

        # Handle `self._lock.acquire()` or `lock.write_lock()` or `self._locks[k]`.
        if isinstance(cur, ast.Call):
            resolved = self._resolve_call_target(cur)
            if resolved and _is_async_lock_type_name(resolved):
                return True
            if isinstance(cur.func, ast.Attribute):
                if cur.func.attr == "acquire":
                    return self.is_async_lock_expr(cur.func.value)
                if _identifier_looks_like_lock(cur.func.attr):
                    return True
                return self.is_async_lock_expr(cur.func.value)
            if isinstance(cur.func, ast.Name):
                return _identifier_looks_like_lock(cur.func.id)
            return False

        if isinstance(cur, ast.Subscript):
            return self.is_async_lock_expr(cur.value)

        if isinstance(cur, ast.Name):
            if cur.id in self._lock_vars:
                return True
            resolved = _resolve_dotted_in_mod(cur.id, self._mod)
            if _is_async_lock_type_name(resolved):
                return True
            return _identifier_looks_like_lock(cur.id)

        if isinstance(cur, ast.Attribute):
            if isinstance(cur.value, ast.Name) and cur.value.id == "self":
                if cur.attr in self._lock_attrs:
                    return True
                return _identifier_looks_like_lock(cur.attr)
            dotted = expr_to_dotted(cur)
            if dotted:
                resolved = _resolve_dotted_in_mod(dotted, self._mod)
                if _is_async_lock_type_name(resolved):
                    return True
            if _identifier_looks_like_lock(cur.attr):
                return True
            return self.is_async_lock_expr(cur.value)

        return False

    def lock_key_for_method_call(self, call: ast.Call, method_name: str) -> str | None:
        """Return canonical lock key if *call* is `<lock>.<method_name>(...)`."""
        if not (isinstance(call.func, ast.Attribute) and call.func.attr == method_name):
            return None
        receiver = call.func.value
        if not self.is_async_lock_expr(receiver):
            return None
        key = _canonical_expr(receiver) or expr_to_dotted(receiver)
        return f"manual:{key}" if key else None


def _freeze_local_reads(
    reads: dict[str, dict[str, tuple[frozenset[str], bool]]],
) -> _LocalReadsFrozen:
    items: list[tuple[str, tuple[_ReadEntry, ...]]] = []
    for var_name in sorted(reads):
        attr_map = reads[var_name]
        if not attr_map:
            continue
        entries = tuple((attr, locks, stale) for attr, (locks, stale) in sorted(attr_map.items()))
        items.append((var_name, entries))
    return tuple(items)


def _thaw_local_reads(
    frozen: _LocalReadsFrozen,
) -> dict[str, dict[str, tuple[frozenset[str], bool]]]:
    out: dict[str, dict[str, tuple[frozenset[str], bool]]] = {}
    for var_name, entries in frozen:
        out[var_name] = {attr: (locks, stale) for attr, locks, stale in entries}
    return out


def _freeze_guards(
    guards: dict[tuple[str, str, str], tuple[frozenset[str], frozenset[str], bool]],
) -> _GuardsFrozen:
    return tuple(
        (attr, key_expr, kind, key_vars, locks, stale)
        for (attr, key_expr, kind), (key_vars, locks, stale) in sorted(guards.items())
    )


def _thaw_guards(
    frozen: _GuardsFrozen,
) -> dict[tuple[str, str, str], tuple[frozenset[str], frozenset[str], bool]]:
    return {
        (attr, key_expr, kind): (key_vars, locks, stale)
        for attr, key_expr, kind, key_vars, locks, stale in frozen
    }


def _meet_av018_states(states: list[_AV018State]) -> _AV018State:
    if not states:
        return _EMPTY_AV018_STATE
    if len(states) == 1:
        return states[0]

    # 1. Held locks: intersection across all incoming paths (must-hold).
    held_locks = frozenset.intersection(*(s[0] for s in states))

    # 2. Local reads: union of (var, attr) keys; stale = OR, protecting_locks = intersection
    #    over paths where that (var, attr) binding exists.
    merged_reads: dict[str, dict[str, tuple[frozenset[str], bool]]] = {}
    for _locks, lreads, _guards, _written in states:
        for var_name, entries in lreads:
            var_bucket = merged_reads.setdefault(var_name, {})
            for attr, prot_locks, stale in entries:
                existing = var_bucket.get(attr)
                if existing is None:
                    var_bucket[attr] = (prot_locks, stale)
                else:
                    var_bucket[attr] = (existing[0] & prot_locks, existing[1] or stale)

    # 3. Membership guards: intersection of (attr, key_expr, kind) across ALL incoming paths;
    #    stale = OR, protecting_locks = intersection.
    guard_maps = [_thaw_guards(s[2]) for s in states]
    common_keys = set(guard_maps[0].keys())
    for gmap in guard_maps[1:]:
        common_keys &= gmap.keys()
    merged_guards: dict[tuple[str, str, str], tuple[frozenset[str], frozenset[str], bool]] = {}
    for gkey in common_keys:
        first_kv, first_locks, first_stale = guard_maps[0][gkey]
        locks_acc = first_locks
        stale_acc = first_stale
        for gmap in guard_maps[1:]:
            _kv, plocks, pstale = gmap[gkey]
            locks_acc = locks_acc & plocks
            stale_acc = stale_acc or pstale
        merged_guards[gkey] = (first_kv, locks_acc, stale_acc)

    # 4. Written attrs before await: intersection (must-have-been-overwritten for save/restore).
    written_attrs = frozenset.intersection(*(s[3] for s in states))

    return (
        held_locks,
        _freeze_local_reads(merged_reads),
        _freeze_guards(merged_guards),
        written_attrs,
    )


def _extract_membership_guards(
    test: ast.expr,
    *,
    branch: bool,
) -> list[tuple[str, str, str, frozenset[str]]]:
    """Extract `(attr, key_expr, kind, key_vars)` guards guaranteed true on *branch*."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return _extract_membership_guards(test.operand, branch=not branch)

    if isinstance(test, ast.BoolOp):
        if isinstance(test.op, ast.And) and branch:
            out: list[tuple[str, str, str, frozenset[str]]] = []
            for val in test.values:
                out.extend(_extract_membership_guards(val, branch=True))
            return out
        if isinstance(test.op, ast.Or) and not branch:
            out = []
            for val in test.values:
                out.extend(_extract_membership_guards(val, branch=False))
            return out
        return []

    if isinstance(test, ast.Compare) and len(test.ops) == 1 and len(test.comparators) == 1:
        op = test.ops[0]
        if not isinstance(op, (ast.In, ast.NotIn)):
            return []
        right = test.comparators[0]
        attr = _self_attr_name(right)
        if (
            attr is None
            and isinstance(right, ast.Call)
            and not right.args
            and not right.keywords
            and isinstance(right.func, ast.Attribute)
            and right.func.attr == "keys"
        ):
            attr = _self_attr_name(right.func.value)
        if attr is None:
            return []
        key_expr = _canonical_expr(test.left)
        if key_expr is None:
            return []
        base_kind = "in" if isinstance(op, ast.In) else "not_in"
        eff_kind = base_kind if branch else ("not_in" if base_kind == "in" else "in")
        key_vars = _collect_load_names(test.left)
        return [(attr, key_expr, eff_kind, key_vars)]

    return []


def _is_zero_const(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and type(node.value) is int and node.value == 0


def _is_non_destructive_insert_slice(attr: str, slice_node: ast.AST) -> bool:
    """Return True for empty-range slice inserts (`[:0]`, `[0:0]`, `[i:i]`, `[len(self.a):]`)."""
    if not isinstance(slice_node, ast.Slice) or slice_node.step is not None:
        return False
    lower = slice_node.lower
    upper = slice_node.upper
    if upper is not None and _is_zero_const(upper) and (lower is None or _is_zero_const(lower)):
        return True
    if lower is not None and upper is not None:
        lower_key = _canonical_expr(lower)
        if lower_key is not None and lower_key == _canonical_expr(upper):
            return True
    return (
        upper is None
        and isinstance(lower, ast.Call)
        and isinstance(lower.func, ast.Name)
        and lower.func.id == "len"
        and len(lower.args) == 1
        and not lower.keywords
        and _self_attr_name(lower.args[0]) == attr
    )


def _pop_has_default(call: ast.Call) -> bool:
    """Return True when `dict.pop(...)` supplies a default value (idempotent against KeyError)."""
    if len(call.args) >= 2:
        return True
    if any(isinstance(arg, ast.Starred) for arg in call.args):
        return True
    return any(kw.arg == "default" or kw.arg is None for kw in call.keywords)


def _iter_target_elements(target: ast.expr) -> list[ast.expr]:
    """Flatten tuple/list/starred assignment targets into individual assignable expressions."""
    out: list[ast.expr] = []
    stack: list[ast.expr] = [target]
    while stack:
        cur = stack.pop()
        if isinstance(cur, (ast.Tuple, ast.List)):
            stack.extend(reversed(cur.elts))
        elif isinstance(cur, ast.Starred):
            stack.append(cur.value)
        else:
            out.append(cur)
    return out


def _is_pure_read_transform_call(call: ast.Call, mod: ModuleInfo) -> bool:
    raw = expr_to_dotted(call.func)
    if not raw:
        return False
    if raw in _PURE_READ_TRANSFORM_CALLS:
        return True
    return _resolve_dotted_in_mod(raw, mod) in _PURE_READ_TRANSFORM_CALLS


def _extract_value_deps(
    expr: ast.AST,
    local_reads: dict[str, dict[str, tuple[frozenset[str], bool]]],
    held_locks: frozenset[str],
    mod: ModuleInfo,
) -> dict[str, tuple[frozenset[str], bool]]:
    """Extract `self.<attr>` dependencies carried by *expr* (never propagating through `await`)."""
    deps: dict[str, tuple[frozenset[str], bool]] = {}

    def _merge(attr: str, locks: frozenset[str], stale: bool) -> None:
        existing = deps.get(attr)
        if existing is None:
            deps[attr] = (locks, stale)
        else:
            deps[attr] = (existing[0] & locks, existing[1] or stale)

    def _walk(node: ast.AST) -> None:
        if isinstance(node, _NESTED_SCOPE_NODES):
            return
        # Never propagate stale state through an `await` result (e.g. `new_tok = await refresh(t)`).
        if isinstance(node, ast.Await):
            return
        if isinstance(node, ast.Name):
            var_deps = local_reads.get(node.id)
            if var_deps:
                for attr, (locks, stale) in var_deps.items():
                    _merge(attr, locks, stale)
            return
        if isinstance(node, ast.Attribute):
            self_attr = _self_attr_name(node)
            if self_attr is not None:
                _merge(self_attr, held_locks, False)
                return
            _walk(node.value)
            return
        if isinstance(node, ast.Subscript):
            sub = _self_subscript_attr_and_key(node)
            if sub is not None:
                _merge(sub[0], held_locks, False)
                return
            _walk(node.value)
            _walk(node.slice)
            return
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                recv_attr = _self_attr_name(node.func.value)
                if recv_attr is not None:
                    # Only container/state read methods (`self._cache.get(k)`, `.copy()`, etc.)
                    # capture `self.<attr>` state into the returned local.
                    if node.func.attr in _CONTAINER_READ_METHODS:
                        _merge(recv_attr, held_locks, False)
                    return
                if _is_pure_read_transform_call(node, mod):
                    for arg in node.args:
                        _walk(arg)
                    return
                # Pure value/container read method on a tracked local (`items.copy()`, `s.strip()`),
                # never tainting via arbitrary factory/constructor arguments.
                if node.func.attr in _LOCAL_VALUE_READ_METHODS:
                    _walk(node.func.value)
                return
            # Only pure read/copy/container/numeric transforms propagate read-taint from arguments.
            if _is_pure_read_transform_call(node, mod):
                for arg in node.args:
                    _walk(arg)
            return

        for child in ast.iter_child_nodes(node):
            _walk(child)

    _walk(expr)
    if deps and not held_locks and _expr_contains_await(expr):
        for attr in list(deps):
            locks, stale = deps[attr]
            if not stale and not locks and _find_inline_pre_await_self_read(expr, attr, mod):
                deps[attr] = (locks, True)
    return deps


def _find_stale_local_for_attr(
    expr: ast.AST,
    target_attr: str,
    local_reads: dict[str, dict[str, tuple[frozenset[str], bool]]],
) -> str | None:
    """Return the first local var name in *expr* holding a stale read of `self.<target_attr>`."""
    stack: list[ast.AST] = [expr]
    while stack:
        cur = stack.pop()
        if isinstance(cur, _NESTED_SCOPE_NODES):
            continue
        if isinstance(cur, ast.Await):
            continue
        if isinstance(cur, ast.Name):
            entry = local_reads.get(cur.id, {}).get(target_attr)
            if entry is not None and entry[1]:
                return cur.id
            continue
        for child in ast.iter_child_nodes(cur):
            stack.append(child)
    return None


def _find_inline_pre_await_self_read(expr: ast.AST, target_attr: str, mod: ModuleInfo) -> bool:
    """Return True if *expr* evaluates `self.<target_attr>` outside/before an `await` in *expr*."""
    if isinstance(expr, ast.Await):
        return False

    saw_read = False
    saw_stale = False

    def _visit_lr(node: ast.AST) -> None:
        nonlocal saw_read, saw_stale
        if saw_stale or isinstance(node, _NESTED_SCOPE_NODES):
            return
        if isinstance(node, ast.Await):
            if saw_read:
                saw_stale = True
            return
        if isinstance(node, ast.Attribute):
            if _self_attr_name(node) == target_attr:
                saw_read = True
                return
            _visit_lr(node.value)
            return
        if isinstance(node, ast.Subscript):
            sub = _self_subscript_attr_and_key(node)
            if sub is not None and sub[0] == target_attr:
                saw_read = True
                _visit_lr(sub[1])
                return
            _visit_lr(node.value)
            _visit_lr(node.slice)
            return
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                recv_attr = _self_attr_name(node.func.value)
                if recv_attr == target_attr:
                    if node.func.attr in _CONTAINER_READ_METHODS:
                        saw_read = True
                    for arg in node.args:
                        _visit_lr(arg)
                    for kw in node.keywords:
                        _visit_lr(kw.value)
                    return
                if _is_pure_read_transform_call(node, mod):
                    for arg in node.args:
                        _visit_lr(arg)
                    return
                if node.func.attr in _LOCAL_VALUE_READ_METHODS:
                    _visit_lr(node.func.value)
                return
            if _is_pure_read_transform_call(node, mod):
                for arg in node.args:
                    _visit_lr(arg)
            return
        for child in ast.iter_child_nodes(node):
            _visit_lr(child)

    _visit_lr(expr)
    return saw_stale


def _collect_av018_raw(
    func_node: ast.AsyncFunctionDef,
    func_info: FunctionInfo,
    cfg: ControlFlowGraph,
    module_index: ModuleInfo,
    project_index: ProjectIndex | None,
    *,
    _skip_hint_check: bool = False,
) -> list[RawIntraDiagnostic]:
    """Run forward CFG dataflow for `AV018` and return raw diagnostics."""
    if not _skip_hint_check:
        may_av018, _ = has_v050_cfg_hints(func_node)
        if not may_av018:
            return []

    lock_resolver = _AV018LockResolver(func_node, func_info, module_index, project_index)
    finally_stmt_ids = _collect_finally_stmt_ids(func_node)

    # Pre-index edge-derived `if_test` membership guards for blocks with a single `if_test` pred.
    block_injected_guards: dict[int, list[tuple[str, str, str, frozenset[str]]]] = {}
    for blk in cfg.blocks.values():
        if len(blk.preds) != 1:
            continue
        pred = cfg.blocks[blk.preds[0]]
        if not pred.events or pred.events[-1][0] != "if_test":
            continue
        test_node = pred.events[-1][1]
        if not isinstance(test_node, ast.expr):
            continue
        is_then = blk.label == "if_then"
        extracted = _extract_membership_guards(test_node, branch=is_then)
        if extracted:
            block_injected_guards[blk.block_id] = extracted

    emitted_keys: set[tuple[str, int, int]] = set()
    raw_results: list[RawIntraDiagnostic] = []

    def _record_diag(node: ast.AST, attr: str, message: str) -> None:
        line = getattr(node, "lineno", func_info.line)
        col = getattr(node, "col_offset", 0) + 1
        key = (attr, line, col)
        if key in emitted_keys:
            return
        emitted_keys.add(key)
        expr = extract_snippet(module_index.lines, node, f"self.{attr}").splitlines()[0]
        raw_results.append(
            RawIntraDiagnostic(
                rule_id="AV018",
                line=line,
                col=col,
                end_line=getattr(node, "end_lineno", None),
                end_col=getattr(node, "end_col_offset", None),
                message=message,
                symbol=f"self.{attr}",
                suggestion=(
                    "Protect the read-await-write sequence with `async with self._lock:` "
                    f"(e.g. `asyncio.Lock`), or re-read `self.{attr}` after awaiting."
                ),
                expression=expr,
                enclosing_qualname=func_info.qualname,
            )
        )

    def _run_block(bid: int, in_state: _AV018State, *, emit: bool) -> _AV018State:
        held_locks = set(in_state[0])
        local_reads = _thaw_local_reads(in_state[1])
        guards = _thaw_guards(in_state[2])
        written_attrs = set(in_state[3])

        # Inject edge-specific membership guards (e.g. `if k not in self._cache:`).
        # Re-checking inside a held lock refreshes protecting_locks & clears staleness (DCL safe!).
        injected = block_injected_guards.get(bid)
        if injected:
            cur_locks = frozenset(held_locks)
            for attr, key_expr, kind, key_vars in injected:
                guards[(attr, key_expr, kind)] = (key_vars, cur_locks, False)

        def _mark_suspension() -> None:
            for var_bucket in local_reads.values():
                for attr in list(var_bucket):
                    prot_locks, stale = var_bucket[attr]
                    if not stale and not prot_locks:
                        var_bucket[attr] = (prot_locks, True)
            for gkey in list(guards):
                kvars, prot_locks, stale = guards[gkey]
                if not stale and not prot_locks:
                    guards[gkey] = (kvars, prot_locks, True)

        def _release_locks(removed: Iterable[str]) -> None:
            removed_set = set(removed)
            if not removed_set:
                return
            held_locks.difference_update(removed_set)
            for var_bucket in local_reads.values():
                for attr in list(var_bucket):
                    prot_locks, stale = var_bucket[attr]
                    if prot_locks & removed_set:
                        var_bucket[attr] = (prot_locks - removed_set, stale)
            for gkey in list(guards):
                kvars, prot_locks, stale = guards[gkey]
                if prot_locks & removed_set:
                    guards[gkey] = (kvars, prot_locks - removed_set, stale)

        def _kill_var(var_name: str) -> None:
            local_reads.pop(var_name, None)
            for gkey in [k for k, (kvars, _pl, _st) in guards.items() if var_name in kvars]:
                del guards[gkey]

        def _clear_fresh_reads_of_attr(attr: str) -> None:
            """Clear pre-await (non-stale) reads of `self.<attr>` when directly overwritten."""
            for var_name in list(local_reads):
                bucket = local_reads[var_name]
                entry = bucket.get(attr)
                if entry is not None and not entry[1]:
                    del bucket[attr]
                    if not bucket:
                        del local_reads[var_name]

        def _check_guard_mutation(
            node: ast.AST,
            attr: str,
            key_node: ast.AST | None,
            allowed_kinds: tuple[str, ...],
        ) -> bool:
            if key_node is None:
                return False
            key_expr = _canonical_expr(key_node)
            if key_expr is None:
                return False
            for kind in allowed_kinds:
                gkey = (attr, key_expr, kind)
                entry = guards.get(gkey)
                if entry is not None and entry[2]:
                    if emit:
                        _record_diag(
                            node,
                            attr,
                            (
                                f"Check-then-act race on `self.{attr}` across `await` without an "
                                f"async lock in `{func_info.name}`"
                            ),
                        )
                    del guards[gkey]
                    return True
                if entry is not None:
                    del guards[gkey]
            return False

        def _scan_expr(expr: ast.AST) -> None:
            if isinstance(expr, _NESTED_SCOPE_NODES):
                return
            if isinstance(expr, ast.NamedExpr):
                _scan_expr(expr.value)
                if isinstance(expr.target, ast.Name):
                    deps = _extract_value_deps(
                        expr.value, local_reads, frozenset(held_locks), module_index
                    )
                    _kill_var(expr.target.id)
                    if deps:
                        local_reads[expr.target.id] = deps
                return
            if isinstance(expr, ast.Await):
                # Evaluate inner call args first, then suspend, then apply lock acquisition if any.
                if isinstance(expr.value, ast.Call):
                    inner_call = expr.value
                    for arg in inner_call.args:
                        _scan_expr(arg)
                    for kw in inner_call.keywords:
                        _scan_expr(kw.value)
                    if isinstance(inner_call.func, ast.Attribute):
                        _scan_expr(inner_call.func.value)
                    else:
                        _scan_expr(inner_call.func)
                    _mark_suspension()
                    # Check `await self._lock.acquire()` / `await stack.enter_async_context(lock)`
                    acq_key = lock_resolver.lock_key_for_method_call(inner_call, "acquire")
                    if acq_key is not None:
                        held_locks.add(acq_key)
                    elif (
                        isinstance(inner_call.func, ast.Attribute)
                        and inner_call.func.attr == "enter_async_context"
                        and inner_call.args
                        and lock_resolver.is_exit_stack_expr(inner_call.func.value)
                        and lock_resolver.is_async_lock_expr(inner_call.args[0])
                    ):
                        stack_name = _canonical_expr(inner_call.func.value) or "stack"
                        held_locks.add(f"exitstack:{stack_name}:{id(inner_call)}")
                    rel_key = lock_resolver.lock_key_for_method_call(inner_call, "release")
                    if rel_key is not None:
                        _release_locks((rel_key,))
                    return
                _scan_expr(expr.value)
                _mark_suspension()
                return
            if isinstance(expr, ast.comprehension):
                _scan_expr(expr.iter)
                if expr.is_async:
                    _mark_suspension()
                for tname in _collect_target_names(expr.target):
                    _kill_var(tname)
                for if_clause in expr.ifs:
                    _scan_expr(if_clause)
                return
            if isinstance(expr, ast.Call):
                for arg in expr.args:
                    _scan_expr(arg)
                for kw in expr.keywords:
                    _scan_expr(kw.value)
                if isinstance(expr.func, ast.Attribute):
                    _scan_expr(expr.func.value)
                    rel_key = lock_resolver.lock_key_for_method_call(expr, "release")
                    if rel_key is not None:
                        _release_locks((rel_key,))
                        return
                    recv_attr = _self_attr_name(expr.func.value)
                    if recv_attr is not None and expr.args:
                        mname = expr.func.attr
                        if mname in _GUARD_IN_MUTATORS:
                            if not (mname == "pop" and _pop_has_default(expr)):
                                _check_guard_mutation(expr, recv_attr, expr.args[0], ("in",))
                        elif mname in _GUARD_NOT_IN_MUTATORS:
                            _check_guard_mutation(expr, recv_attr, expr.args[0], ("not_in",))
                else:
                    _scan_expr(expr.func)
                return

            for child in ast.iter_child_nodes(expr):
                _scan_expr(child)

        def _handle_write_target(
            stmt: ast.stmt,
            target: ast.expr,
            rhs: ast.expr,
            *,
            pre_inline_stale: dict[str, bool],
        ) -> None:
            direct_attr = _self_attr_name(target)
            if direct_attr is not None:
                stale_var = _find_stale_local_for_attr(rhs, direct_attr, local_reads)
                if stale_var is not None:
                    # Exclude verbatim save/restore in `finally`:
                    # `prev = self._x; self._x = tmp; try: await ... finally: self._x = prev`
                    is_finally_restore = (
                        id(stmt) in finally_stmt_ids
                        and isinstance(rhs, ast.Name)
                        and rhs.id == stale_var
                        and direct_attr in written_attrs
                    )
                    if not is_finally_restore and emit:
                        _record_diag(
                            stmt,
                            direct_attr,
                            (
                                f"Read-modify-write race on `self.{direct_attr}` across `await` "
                                f"using stale local `{stale_var}` without an async lock in "
                                f"`{func_info.name}`"
                            ),
                        )
                elif pre_inline_stale.get(direct_attr, False) and not held_locks and emit:
                    _record_diag(
                        stmt,
                        direct_attr,
                        (
                            f"Read-modify-write race on `self.{direct_attr}` across `await` "
                            f"without an async lock in `{func_info.name}`"
                        ),
                    )
                written_attrs.add(direct_attr)
                _clear_fresh_reads_of_attr(direct_attr)
                return

            sub = _self_subscript_attr_and_key(target)
            if sub is not None:
                sub_attr, key_node = sub
                if _is_non_destructive_insert_slice(sub_attr, key_node):
                    return
                stale_var = _find_stale_local_for_attr(rhs, sub_attr, local_reads)
                if stale_var is not None:
                    if emit:
                        _record_diag(
                            stmt,
                            sub_attr,
                            (
                                f"Read-modify-write race on `self.{sub_attr}` across `await` "
                                f"using stale local `{stale_var}` without an async lock in "
                                f"`{func_info.name}`"
                            ),
                        )
                    _check_guard_mutation(stmt, sub_attr, key_node, ("not_in", "in"))
                elif pre_inline_stale.get(sub_attr, False) and not held_locks:
                    if emit:
                        _record_diag(
                            stmt,
                            sub_attr,
                            (
                                f"Read-modify-write race on `self.{sub_attr}` across `await` "
                                f"without an async lock in `{func_info.name}`"
                            ),
                        )
                    _check_guard_mutation(stmt, sub_attr, key_node, ("not_in", "in"))
                else:
                    _check_guard_mutation(stmt, sub_attr, key_node, ("not_in", "in"))
                return

        def _collect_target_self_attrs(targets: Sequence[ast.expr]) -> set[str]:
            attrs: set[str] = set()
            for tgt in targets:
                for elt in _iter_target_elements(tgt):
                    a = _self_attr_name(elt)
                    if a is not None:
                        attrs.add(a)
                    else:
                        sub = _self_subscript_attr_and_key(elt)
                        if sub is not None:
                            attrs.add(sub[0])
            return attrs

        def _apply_stmt(stmt: ast.stmt) -> None:
            if isinstance(stmt, _NESTED_DEF_NODES):
                return

            if isinstance(stmt, ast.Assign):
                target_attrs = _collect_target_self_attrs(stmt.targets)
                pre_inline_stale = {
                    attr: _find_inline_pre_await_self_read(stmt.value, attr, module_index)
                    for attr in target_attrs
                }
                # Compute RHS dependencies BEFORE scanning for `await` if RHS has NO await;
                # if RHS contains `await`, `_extract_value_deps` ignores `await` subtrees and
                # scanning first marks any pre-existing locals stale accurately.
                _scan_expr(stmt.value)
                cur_locks = frozenset(held_locks)

                # Tuple-to-tuple unpacking (`a, b = self._a, self._b`) preserves per-element deps
                # and recognizes atomic drain/swap (`calls, self._buf = self._buf, []`).
                if (
                    len(stmt.targets) == 1
                    and isinstance(stmt.targets[0], (ast.Tuple, ast.List))
                    and isinstance(stmt.value, (ast.Tuple, ast.List))
                    and len(stmt.targets[0].elts) == len(stmt.value.elts)
                ):
                    swapped_attrs: set[str] = set()
                    for elt_t, elt_v in zip(stmt.targets[0].elts, stmt.value.elts, strict=True):
                        t_attr = _self_attr_name(elt_t)
                        if t_attr is not None and _self_attr_name(elt_v) != t_attr:
                            swapped_attrs.add(t_attr)
                    pair_deps = [
                        (
                            elt_t,
                            _extract_value_deps(elt_v, local_reads, cur_locks, module_index),
                            elt_v,
                        )
                        for elt_t, elt_v in zip(stmt.targets[0].elts, stmt.value.elts, strict=True)
                    ]
                    for elt_t, deps, elt_v in pair_deps:
                        if isinstance(elt_t, ast.Name):
                            _kill_var(elt_t.id)
                            filtered_deps = {
                                attr: entry
                                for attr, entry in deps.items()
                                if attr not in swapped_attrs or entry[1]
                            }
                            if filtered_deps:
                                local_reads[elt_t.id] = filtered_deps
                        else:
                            if isinstance(elt_t, ast.Subscript):
                                _scan_expr(elt_t.slice)
                            _handle_write_target(
                                stmt,
                                elt_t,
                                elt_v,
                                pre_inline_stale=pre_inline_stale,
                            )
                    return

                rhs_deps = _extract_value_deps(stmt.value, local_reads, cur_locks, module_index)
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        _kill_var(target.id)
                        if rhs_deps:
                            local_reads[target.id] = dict(rhs_deps)
                    elif isinstance(target, (ast.Tuple, ast.List)):
                        for elt in _iter_target_elements(target):
                            if isinstance(elt, ast.Name):
                                _kill_var(elt.id)
                                if rhs_deps:
                                    local_reads[elt.id] = dict(rhs_deps)
                            else:
                                if isinstance(elt, ast.Subscript):
                                    _scan_expr(elt.slice)
                                _handle_write_target(
                                    stmt,
                                    elt,
                                    stmt.value,
                                    pre_inline_stale=pre_inline_stale,
                                )
                    else:
                        if isinstance(target, ast.Subscript):
                            _scan_expr(target.slice)
                        _handle_write_target(
                            stmt,
                            target,
                            stmt.value,
                            pre_inline_stale=pre_inline_stale,
                        )
                return

            if isinstance(stmt, ast.AnnAssign):
                if stmt.value is None:
                    return
                target_attrs = _collect_target_self_attrs([stmt.target])
                pre_inline_stale = {
                    attr: _find_inline_pre_await_self_read(stmt.value, attr, module_index)
                    for attr in target_attrs
                }
                _scan_expr(stmt.value)
                cur_locks = frozenset(held_locks)
                if isinstance(stmt.target, ast.Name):
                    rhs_deps = _extract_value_deps(stmt.value, local_reads, cur_locks, module_index)
                    _kill_var(stmt.target.id)
                    if rhs_deps:
                        local_reads[stmt.target.id] = rhs_deps
                else:
                    if isinstance(stmt.target, ast.Subscript):
                        _scan_expr(stmt.target.slice)
                    _handle_write_target(
                        stmt,
                        stmt.target,
                        stmt.value,
                        pre_inline_stale=pre_inline_stale,
                    )
                return

            if isinstance(stmt, ast.AugAssign):
                # Case 3: `self._count += await get_delta()` or `self._cache[k] += await ...`
                direct_attr = _self_attr_name(stmt.target)
                sub = _self_subscript_attr_and_key(stmt.target)
                aug_attr = direct_attr if direct_attr is not None else (sub[0] if sub else None)
                rhs_has_await = _expr_contains_await(stmt.value)

                if aug_attr is not None and rhs_has_await and not held_locks:
                    if emit:
                        _record_diag(
                            stmt,
                            aug_attr,
                            (
                                f"Augmented assignment on `self.{aug_attr}` awaits on its "
                                f"right-hand side without an async lock in `{func_info.name}`"
                            ),
                        )
                    _scan_expr(stmt.value)
                    if sub is not None:
                        _check_guard_mutation(stmt, sub[0], sub[1], ("in", "not_in"))
                    return

                _scan_expr(stmt.value)
                if isinstance(stmt.target, ast.Name):
                    # Preserve prior local_reads for `cur += 1` after an await!
                    rhs_deps = _extract_value_deps(
                        stmt.value, local_reads, frozenset(held_locks), module_index
                    )
                    if rhs_deps:
                        bucket = local_reads.setdefault(stmt.target.id, {})
                        for attr, (plocks, pstale) in rhs_deps.items():
                            prev = bucket.get(attr)
                            if prev is None:
                                bucket[attr] = (plocks, pstale)
                            else:
                                bucket[attr] = (prev[0] & plocks, prev[1] or pstale)
                    # Modifying the variable invalidates membership guards keyed by it.
                    for gkey in [
                        k for k, (kvars, _pl, _st) in guards.items() if stmt.target.id in kvars
                    ]:
                        del guards[gkey]
                elif aug_attr is not None:
                    stale_var = _find_stale_local_for_attr(stmt.value, aug_attr, local_reads)
                    if stale_var is not None and emit:
                        _record_diag(
                            stmt,
                            aug_attr,
                            (
                                f"Read-modify-write race on `self.{aug_attr}` across `await` "
                                f"using stale local `{stale_var}` without an async lock in "
                                f"`{func_info.name}`"
                            ),
                        )
                    if sub is not None:
                        _check_guard_mutation(stmt, sub[0], sub[1], ("in", "not_in"))
                return

            if isinstance(stmt, ast.Delete):
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        _kill_var(target.id)
                    else:
                        sub = _self_subscript_attr_and_key(target)
                        if sub is not None:
                            _scan_expr(sub[1])
                            _check_guard_mutation(stmt, sub[0], sub[1], ("in",))
                return

            for child in ast.iter_child_nodes(stmt):
                _scan_expr(child)

        blk = cfg.blocks[bid]
        for ev_kind, ev_node in blk.events:
            if ev_kind == "with_enter":
                if isinstance(ev_node, ast.AsyncWith):
                    for idx, item in enumerate(ev_node.items):
                        _scan_expr(item.context_expr)
                        # Entering `async with` suspends (`__aenter__`) BEFORE acquiring lock.
                        _mark_suspension()
                        if lock_resolver.is_async_lock_expr(item.context_expr):
                            held_locks.add(f"with:{id(ev_node)}:{idx}")
                        for tname in _collect_target_names(item.optional_vars):
                            _kill_var(tname)
                elif isinstance(ev_node, ast.With):
                    for item in ev_node.items:
                        _scan_expr(item.context_expr)
                        for tname in _collect_target_names(item.optional_vars):
                            _kill_var(tname)
            elif ev_kind == "with_exit" and isinstance(ev_node, ast.AsyncWith):
                exited_locks: list[str] = []
                exited_non_lock = False
                for idx, item in enumerate(ev_node.items):
                    lock_tag = f"with:{id(ev_node)}:{idx}"
                    if lock_tag in held_locks:
                        exited_locks.append(lock_tag)
                    elif lock_resolver.is_exit_stack_expr(item.context_expr) and isinstance(
                        item.optional_vars, ast.Name
                    ):
                        prefix = f"exitstack:{item.optional_vars.id}:"
                        exited_locks.extend(k for k in held_locks if k.startswith(prefix))
                    else:
                        exited_non_lock = True
                if exited_locks:
                    _release_locks(exited_locks)
                if exited_non_lock:
                    _mark_suspension()
            elif ev_kind in {"if_test", "match_subject", "match_guard"}:
                _scan_expr(ev_node)
            elif ev_kind == "loop_head":
                if isinstance(ev_node, ast.AsyncFor):
                    _scan_expr(ev_node.iter)
                    _mark_suspension()
                    for tname in _collect_target_names(ev_node.target):
                        _kill_var(tname)
                elif isinstance(ev_node, ast.For):
                    _scan_expr(ev_node.iter)
                    for tname in _collect_target_names(ev_node.target):
                        _kill_var(tname)
                elif isinstance(ev_node, ast.While):
                    _scan_expr(ev_node.test)
            elif ev_kind == "stmt" and isinstance(ev_node, ast.stmt):
                _apply_stmt(ev_node)

        return (
            frozenset(held_locks),
            _freeze_local_reads(local_reads),
            _freeze_guards(guards),
            frozenset(written_attrs),
        )

    in_states, _out_states = solve_forward_dataflow(
        cfg,
        initial=_EMPTY_AV018_STATE,
        meet=_meet_av018_states,
        transfer=lambda bid, st: _run_block(bid, st, emit=False),
    )

    for bid in sorted(reachable_blocks(cfg)):
        _run_block(bid, in_states.get(bid, _EMPTY_AV018_STATE), emit=True)

    raw_results.sort(key=lambda r: (r.line, r.col, r.rule_id, r.symbol or ""))
    return raw_results


# ---------------------------------------------------------------------------
# AV019: unclosed-async-generator
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _AsyncGenCandidate:
    """Candidate locally created async generator tracked through CFG dataflow."""

    cid: int
    var_name: str
    node: ast.AST
    creator_label: str
    require_send_or_throw: bool


# Frozen state for AV019:
# tuple of (var_name, tuple of (cid, stepped_for_flag))
_AV019State = tuple[tuple[str, tuple[tuple[int, bool], ...]], ...]


def _freeze_av019(active: dict[str, dict[int, bool]]) -> _AV019State:
    items: list[tuple[str, tuple[tuple[int, bool], ...]]] = []
    for var_name in sorted(active):
        cids = active[var_name]
        if cids:
            items.append((var_name, tuple(sorted(cids.items()))))
    return tuple(items)


def _thaw_av019(state: _AV019State) -> dict[str, dict[int, bool]]:
    return {var_name: dict(entries) for var_name, entries in state}


def _meet_av019(states: list[_AV019State]) -> _AV019State:
    if not states:
        return ()
    if len(states) == 1:
        return states[0]
    merged: dict[str, dict[int, bool]] = {}
    for st in states:
        for var_name, entries in st:
            bucket = merged.setdefault(var_name, {})
            for cid, stepped in entries:
                bucket[cid] = bucket.get(cid, False) or stepped
    return _freeze_av019(merged)


class _AV019CallClassifier:
    """Classify call expressions as async-generator, non-async-generator, aiter, or unknown."""

    def __init__(
        self,
        func_info: FunctionInfo,
        module_index: ModuleInfo,
        project_index: ProjectIndex | None,
    ) -> None:
        self._fn = func_info
        self._mod = module_index
        self._proj = project_index

        self._mod_fns_by_qual: dict[str, FunctionInfo] = {
            f.qualname: f for f in module_index.functions
        }
        self._mod_fns_by_name: dict[str, FunctionInfo] = {}
        for f in module_index.functions:
            if f.class_qualname is None and ".<locals>." not in f.qualname:
                self._mod_fns_by_name[f.name] = f

        self._callsite_cands: dict[tuple[int, int], tuple[str, ...]] = {
            (cs.line, cs.col): cs.resolved_candidates for cs in func_info.calls
        }

    def _lookup_fn(self, qual: str) -> FunctionInfo | None:
        if self._proj is not None:
            hit = self._proj.functions.get(qual)
            if hit is not None:
                return hit
        hit = self._mod_fns_by_qual.get(qual)
        if hit is not None:
            return hit
        if "." in qual:
            cls_qual, method_name = qual.rsplit(".", maxsplit=1)
            return self._lookup_method_in_class_or_bases(cls_qual, method_name)
        return None

    def _lookup_class(self, qual: str) -> ClassInfo | None:
        if self._proj is not None:
            hit = self._proj.classes.get(qual)
            if hit is not None:
                return hit
        return self._mod.classes.get(qual)

    def _lookup_method_in_class_or_bases(
        self, cls_qual: str, method_name: str
    ) -> FunctionInfo | None:
        visited: set[str] = set()
        queue: deque[str] = deque([cls_qual])
        while queue:
            cur = queue.popleft()
            if cur in visited:
                continue
            visited.add(cur)
            cobj = self._lookup_class(cur)
            if cobj is None:
                continue
            mqual = cobj.methods.get(method_name)
            if mqual is not None:
                fn = (
                    self._proj.functions.get(mqual) if self._proj is not None else None
                ) or self._mod_fns_by_qual.get(mqual)
                if fn is not None:
                    return fn
            queue.extend(cobj.bases)
        return None

    def _resolve_candidates(self, call: ast.Call) -> tuple[str, ...]:
        cands: list[str] = []
        cs_cands = self._callsite_cands.get((call.lineno, call.col_offset + 1))
        if cs_cands:
            cands.extend(cs_cands)

        raw = expr_to_dotted(call.func)
        if not raw:
            return tuple(dict.fromkeys(cands))

        if isinstance(call.func, ast.Name):
            name = call.func.id
            cands.append(f"{self._fn.qualname}.<locals>.{name}")
            if name in self._mod.imports:
                cands.append(self._mod.imports[name])
            cands.append(f"{self._mod.module_name}.{name}")
            cands.append(name)
        elif isinstance(call.func, ast.Attribute):
            parts = raw.split(".")
            head = parts[0]
            attr = call.func.attr
            if head in {"self", "cls"} and self._fn.class_qualname:
                if len(parts) == 2:
                    cands.append(f"{self._fn.class_qualname}.{attr}")
                elif len(parts) >= 3:
                    cobj = self._lookup_class(self._fn.class_qualname)
                    if cobj is not None:
                        atype = cobj.attr_types.get(parts[1])
                        if atype:
                            cands.append(f"{atype}.{'.'.join(parts[2:])}")
            if head in self._fn.local_type_union:
                suffix = ".".join(parts[1:])
                for vt in self._fn.local_type_union[head]:
                    cands.append(f"{vt}.{suffix}")
            elif head in self._fn.local_types:
                cands.append(f"{self._fn.local_types[head]}.{'.'.join(parts[1:])}")
            elif head in self._mod.imports:
                cands.append(".".join([self._mod.imports[head], *parts[1:]]))
            cands.append(f"{self._mod.module_name}.{raw}")
            cands.append(raw)

        return tuple(dict.fromkeys(cands))

    def classify_expr(
        self,
        expr: ast.expr,
        *,
        known_async_gen_vars: set[str] | None = None,
    ) -> tuple[Literal["async_gen", "non_async_gen", "aiter", "unknown"], str]:
        """Classify a RHS creation expression for AV019."""
        if isinstance(expr, ast.Name):
            if known_async_gen_vars and expr.id in known_async_gen_vars:
                return "async_gen", expr.id
            return "non_async_gen", ""

        if isinstance(expr, ast.GeneratorExp):
            if any(gen.is_async for gen in expr.generators):
                return "async_gen", "async-genexpr"
            return "non_async_gen", "genexpr"

        # Async generator calls are never awaited; `await foo()` returns a coroutine's result.
        if not isinstance(expr, ast.Call):
            return "non_async_gen", ""

        raw = expr_to_dotted(expr.func) or "<call>"
        resolved_raw = _resolve_dotted_in_mod(raw, self._mod)

        # `aiter(src)` / `builtins.aiter(src)`
        if raw in {"aiter", "builtins.aiter"} or resolved_raw == "builtins.aiter":
            if expr.args:
                arg0 = expr.args[0]
                src_kind, src_label = self.classify_expr(
                    arg0, known_async_gen_vars=known_async_gen_vars
                )
                if src_kind == "async_gen":
                    return "async_gen", src_label or "aiter"
            return "aiter", "aiter"

        # `obj.__aiter__()`
        if isinstance(expr.func, ast.Attribute) and expr.func.attr == "__aiter__":
            src_kind, src_label = self.classify_expr(
                expr.func.value, known_async_gen_vars=known_async_gen_vars
            )
            if src_kind == "async_gen":
                return "async_gen", src_label or "__aiter__"
            return "aiter", raw

        if raw in _NON_ASYNC_GEN_BUILTINS or resolved_raw in _NON_ASYNC_GEN_BUILTINS:
            return "non_async_gen", raw

        # Check project / module resolution against known functions and classes.
        cands = self._resolve_candidates(expr)
        saw_fn_non_agen = False
        for cand in cands:
            fn = self._lookup_fn(cand)
            if fn is not None:
                if fn.is_async_generator and not fn.is_async_context_manager:
                    return "async_gen", fn.name
                saw_fn_non_agen = True
                continue
            if self._lookup_class(cand) is not None:
                return "non_async_gen", raw

        if saw_fn_non_agen:
            return "non_async_gen", raw

        # Also check module-level bare name fallback if `module_name` differs from qualname prefix.
        if isinstance(expr.func, ast.Name) and expr.func.id in self._mod_fns_by_name:
            fn = self._mod_fns_by_name[expr.func.id]
            if fn.is_async_generator and not fn.is_async_context_manager:
                return "async_gen", fn.name
            return "non_async_gen", raw

        # Exclude PascalCase external class constructors (e.g. `MemoryObjectReceiveStream(...)`).
        last_part = raw.rsplit(".", maxsplit=1)[-1]
        if last_part and last_part[0].isupper() and any(ch.islower() for ch in last_part):
            return "non_async_gen", raw

        # Exclude calls on parameters whose name is clearly a non-factory? No — `client.stream()`
        # is a valid unresolved factory if manually stepped via `anext`.
        return "unknown", raw


def _aiter_alias_source(expr: ast.AST, mod: ModuleInfo) -> str | None:
    """Return source variable name if *expr* is `aiter(var)` or `var.__aiter__()`."""
    if not isinstance(expr, ast.Call):
        return None
    if (
        isinstance(expr.func, ast.Attribute)
        and isinstance(expr.func.value, ast.Name)
        and expr.func.attr == "__aiter__"
        and not expr.args
        and not expr.keywords
    ):
        return expr.func.value.id
    if len(expr.args) == 1 and not expr.keywords and isinstance(expr.args[0], ast.Name):
        raw = expr_to_dotted(expr.func) or ""
        if (
            raw in {"aiter", "builtins.aiter"}
            or _resolve_dotted_in_mod(raw, mod) == "builtins.aiter"
        ):
            return expr.args[0].id
    return None


def _is_anext_call(call: ast.Call, mod: ModuleInfo) -> ast.expr | None:
    """Return the generator argument if *call* is `anext(gen[, default])`, else None."""
    if not call.args:
        return None
    if isinstance(call.func, ast.Name) and call.func.id == "anext":
        return call.args[0]
    raw = expr_to_dotted(call.func)
    if raw and _resolve_dotted_in_mod(raw, mod) == "builtins.anext":
        return call.args[0]
    return None


def _is_manual_step_method(call: ast.Call) -> tuple[str, str] | None:
    """Return `(var_name, method)` if *call* is `gen.__anext__()` / `.asend()` / `.athrow()`."""
    if (
        isinstance(call.func, ast.Attribute)
        and isinstance(call.func.value, ast.Name)
        and call.func.attr in {"__anext__", "asend", "athrow"}
    ):
        return call.func.value.id, call.func.attr
    return None


def _is_aclose_call(call: ast.Call, aclose_aliases: dict[str, str]) -> str | None:
    """Return closed generator var name if *call* is `gen.aclose()` / `aclose_fn()`."""
    if (
        isinstance(call.func, ast.Attribute)
        and isinstance(call.func.value, ast.Name)
        and call.func.attr in {"aclose", "__aexit__"}
    ):
        return call.func.value.id
    if isinstance(call.func, ast.Name) and call.func.id in aclose_aliases:
        return aclose_aliases[call.func.id]
    return None


def _extract_aclose_guard_pop_vars(
    test: ast.expr,
    *,
    branch: bool,
    aclose_aliases: dict[str, str],
) -> set[str]:
    """Return generator vars proven non-closable or `None` on *branch* of *test*."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return _extract_aclose_guard_pop_vars(
            test.operand, branch=not branch, aclose_aliases=aclose_aliases
        )

    if isinstance(test, ast.BoolOp):
        if isinstance(test.op, ast.And) and branch:
            out: set[str] = set()
            for val in test.values:
                out.update(
                    _extract_aclose_guard_pop_vars(val, branch=True, aclose_aliases=aclose_aliases)
                )
            return out
        if isinstance(test.op, ast.Or) and not branch:
            out = set()
            for val in test.values:
                out.update(
                    _extract_aclose_guard_pop_vars(val, branch=False, aclose_aliases=aclose_aliases)
                )
            return out
        return set()

    # `if gen is None:` -> on True branch, `gen` is None; `if gen is not None:` -> on False branch.
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and len(test.comparators) == 1:
        op = test.ops[0]
        left = test.left
        right = test.comparators[0]
        if isinstance(op, (ast.Is, ast.IsNot)):
            target_var: str | None = None
            if isinstance(right, ast.Constant) and right.value is None:
                if isinstance(left, ast.Name):
                    target_var = left.id
                elif isinstance(left, ast.NamedExpr) and isinstance(left.target, ast.Name):
                    target_var = left.target.id
                elif (
                    isinstance(left, ast.Call)
                    and isinstance(left.func, ast.Name)
                    and left.func.id == "getattr"
                    and len(left.args) >= 2
                    and isinstance(left.args[0], ast.Name)
                    and isinstance(left.args[1], ast.Constant)
                    and left.args[1].value == "aclose"
                ):
                    target_var = left.args[0].id
            elif (
                isinstance(left, ast.Constant)
                and left.value is None
                and isinstance(right, ast.Name)
            ):
                target_var = right.id
            if target_var is not None:
                is_none_branch = branch if isinstance(op, ast.Is) else (not branch)
                if is_none_branch:
                    mapped = aclose_aliases.get(target_var, target_var)
                    return {mapped}
        return set()

    # `if gen:` / `if aclose:` -> on False branch, gen/aclose is falsy/None.
    if isinstance(test, ast.Name) and not branch:
        return {aclose_aliases.get(test.id, test.id)}

    if isinstance(test, ast.NamedExpr) and isinstance(test.target, ast.Name) and not branch:
        return {aclose_aliases.get(test.target.id, test.target.id)}

    # `if hasattr(gen, "aclose"):` / `if getattr(gen, "aclose", None):` /
    # `if isinstance(gen, AsyncGenerator):` -> on False branch, `gen` is not a closable async gen.
    if isinstance(test, ast.Call) and not branch:
        if (
            isinstance(test.func, ast.Name)
            and test.func.id in {"hasattr", "getattr"}
            and len(test.args) >= 2
            and isinstance(test.args[0], ast.Name)
            and isinstance(test.args[1], ast.Constant)
            and test.args[1].value == "aclose"
        ):
            return {test.args[0].id}
        if (
            isinstance(test.func, ast.Name)
            and test.func.id == "isinstance"
            and len(test.args) == 2
            and isinstance(test.args[0], ast.Name)
        ):
            type_name = expr_to_dotted(test.args[1]) or ""
            if "AsyncGenerator" in type_name:
                return {test.args[0].id}

    return set()


def _collect_av019_raw(
    func_node: ast.AsyncFunctionDef,
    func_info: FunctionInfo,
    cfg: ControlFlowGraph,
    module_index: ModuleInfo,
    project_index: ProjectIndex | None,
    *,
    _skip_hint_check: bool = False,
) -> list[RawIntraDiagnostic]:
    """Run forward CFG dataflow for `AV019` and return raw diagnostics."""
    if not _skip_hint_check:
        _, may_av019 = has_v050_cfg_hints(func_node)
        if not may_av019:
            return []

    param_names = {
        a.arg
        for a in (
            *func_node.args.posonlyargs,
            *func_node.args.args,
            *func_node.args.kwonlyargs,
        )
    }
    if func_node.args.vararg is not None:
        param_names.add(func_node.args.vararg.arg)
    if func_node.args.kwarg is not None:
        param_names.add(func_node.args.kwarg.arg)

    closure_vars, ext_vars = _collect_external_and_closure_names(func_node)
    skip_vars = param_names | closure_vars | ext_vars

    classifier = _AV019CallClassifier(func_info, module_index, project_index)
    candidates: dict[int, _AsyncGenCandidate] = {}
    aclose_aliases: dict[str, str] = {}
    known_async_gen_vars: set[str] = set()
    registered_candidate_vars: set[str] = set()

    def _register_candidate(var_name: str, val_expr: ast.expr) -> None:
        if var_name in skip_vars:
            return
        # Track `aclose = getattr(gen, "aclose", None)` or `aclose = gen.aclose` aliases.
        if (
            isinstance(val_expr, ast.Call)
            and isinstance(val_expr.func, ast.Name)
            and val_expr.func.id == "getattr"
            and len(val_expr.args) >= 2
            and isinstance(val_expr.args[0], ast.Name)
            and isinstance(val_expr.args[1], ast.Constant)
            and val_expr.args[1].value == "aclose"
        ):
            aclose_aliases[var_name] = val_expr.args[0].id
            return
        if (
            isinstance(val_expr, ast.Attribute)
            and isinstance(val_expr.value, ast.Name)
            and val_expr.attr == "aclose"
        ):
            aclose_aliases[var_name] = val_expr.value.id
            return

        # Link `alias = gen.__aiter__()`, `alias = aiter(gen)`, and `alias = gen` to the
        # existing tracked generator candidate instead of registering a duplicate candidate.
        alias_src = _aiter_alias_source(val_expr, module_index)
        if alias_src is not None and alias_src in registered_candidate_vars:
            registered_candidate_vars.add(var_name)
            if alias_src in known_async_gen_vars:
                known_async_gen_vars.add(var_name)
            return
        if isinstance(val_expr, ast.Name) and val_expr.id in registered_candidate_vars:
            registered_candidate_vars.add(var_name)
            if val_expr.id in known_async_gen_vars:
                known_async_gen_vars.add(var_name)
            return

        kind, label = classifier.classify_expr(val_expr, known_async_gen_vars=known_async_gen_vars)
        if kind == "async_gen":
            known_async_gen_vars.add(var_name)
        if kind in {"async_gen", "unknown", "aiter"}:
            registered_candidate_vars.add(var_name)
            candidates[id(val_expr)] = _AsyncGenCandidate(
                cid=id(val_expr),
                var_name=var_name,
                node=val_expr,
                creator_label=label,
                require_send_or_throw=(kind == "aiter"),
            )

    # Scan own scope in source order so `raw = stream(); gen = aiter(raw)` sees `raw` first.
    def _scan_for_candidates(node: ast.AST) -> None:
        if isinstance(node, _NESTED_SCOPE_NODES):
            return
        if isinstance(node, ast.Assign):
            if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                _register_candidate(node.targets[0].id, node.value)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            if isinstance(node.target, ast.Name):
                _register_candidate(node.target.id, node.value)
        elif isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
            _register_candidate(node.target.id, node.value)
        for child in ast.iter_child_nodes(node):
            _scan_for_candidates(child)

    for top_stmt in func_node.body:
        _scan_for_candidates(top_stmt)

    if not candidates:
        return []

    def _close_cids_everywhere(cids: Iterable[int], active: dict[str, dict[int, bool]]) -> bool:
        closed_set = set(cids)
        if not closed_set:
            return False
        changed = False
        for other in list(active):
            other_bucket = active[other]
            for cid in closed_set:
                if cid in other_bucket:
                    del other_bucket[cid]
                    changed = True
            if not other_bucket:
                del active[other]
        return changed

    def _close_var_and_aliases(var_name: str, active: dict[str, dict[int, bool]]) -> bool:
        bucket = active.pop(var_name, None)
        if not bucket:
            return False
        _close_cids_everywhere(bucket.keys(), active)
        return True

    def _step_var(
        var_name: str, active: dict[str, dict[int, bool]], *, is_send_or_throw: bool
    ) -> None:
        bucket = active.get(var_name)
        if not bucket:
            return
        stepped_cids: set[int] = set()
        for cid in list(bucket):
            cand = candidates[cid]
            if not cand.require_send_or_throw or is_send_or_throw:
                bucket[cid] = True
                stepped_cids.add(cid)
        if stepped_cids:
            for other_bucket in active.values():
                for cid in stepped_cids:
                    if cid in other_bucket:
                        other_bucket[cid] = True

    def _process_expr(
        expr: ast.AST,
        active: dict[str, dict[int, bool]],
        *,
        is_escape_context: bool = False,
        is_awaited: bool = False,
        record_overwrites: set[int] | None = None,
    ) -> None:
        """Process stepping, closing, escaping, and walrus bindings inside *expr*."""
        if isinstance(expr, _NESTED_SCOPE_NODES):
            return

        if isinstance(expr, ast.Name):
            if is_escape_context:
                _close_var_and_aliases(expr.id, active)
            return

        if isinstance(expr, ast.Await):
            _process_expr(
                expr.value,
                active,
                is_escape_context=False,
                is_awaited=True,
                record_overwrites=record_overwrites,
            )
            return

        if isinstance(expr, ast.NamedExpr):
            _process_expr(
                expr.value,
                active,
                is_escape_context=False,
                is_awaited=False,
                record_overwrites=record_overwrites,
            )
            if isinstance(expr.target, ast.Name):
                _bind_local(
                    expr.target.id,
                    expr.value,
                    active,
                    record_overwrites=record_overwrites,
                )
            return

        if isinstance(expr, ast.Attribute):
            # Passing `gen.aclose` as a callback (e.g. `stack.push_async_callback(gen.aclose)`).
            if is_escape_context and isinstance(expr.value, ast.Name) and expr.attr == "aclose":
                _close_var_and_aliases(expr.value.id, active)
                return
            _process_expr(
                expr.value,
                active,
                is_escape_context=False,
                is_awaited=False,
                record_overwrites=record_overwrites,
            )
            return

        if isinstance(expr, ast.Call):
            # 0. `aiter(gen)` / `gen.__aiter__()` returns an alias to `gen` rather than escaping it
            #    (unless the call result itself is in an escape context like `return aiter(gen)`).
            alias_src = _aiter_alias_source(expr, module_index)
            if alias_src is not None and alias_src in active:
                if is_escape_context:
                    _close_var_and_aliases(alias_src, active)
                return

            # 1. `anext(gen[, default])`
            anext_arg = _is_anext_call(expr, module_index)
            if anext_arg is not None:
                if isinstance(anext_arg, ast.Name):
                    _step_var(anext_arg.id, active, is_send_or_throw=False)
                else:
                    _process_expr(
                        anext_arg,
                        active,
                        is_escape_context=False,
                        is_awaited=False,
                        record_overwrites=record_overwrites,
                    )
                for extra_arg in expr.args[1:]:
                    _process_expr(
                        extra_arg,
                        active,
                        is_escape_context=False,
                        is_awaited=False,
                        record_overwrites=record_overwrites,
                    )
                for kw in expr.keywords:
                    _process_expr(
                        kw.value,
                        active,
                        is_escape_context=False,
                        is_awaited=False,
                        record_overwrites=record_overwrites,
                    )
                return

            # 2. `gen.__anext__()` / `gen.asend(...)` / `gen.athrow(...)`
            step_hit = _is_manual_step_method(expr)
            if step_hit is not None:
                vname, mname = step_hit
                _step_var(vname, active, is_send_or_throw=(mname in {"asend", "athrow"}))
                for arg in expr.args:
                    _process_expr(
                        arg,
                        active,
                        is_escape_context=False,
                        is_awaited=False,
                        record_overwrites=record_overwrites,
                    )
                for kw in expr.keywords:
                    _process_expr(
                        kw.value,
                        active,
                        is_escape_context=False,
                        is_awaited=False,
                        record_overwrites=record_overwrites,
                    )
                return

            # 3. `gen.aclose()` / `aclose()` — closes when awaited or handed off (not bare drop).
            closed_var = _is_aclose_call(expr, aclose_aliases)
            if closed_var is not None:
                if is_awaited or is_escape_context:
                    _close_var_and_aliases(closed_var, active)
                return

            # 4. General call: arguments escape unless callee is a read-only inspection call.
            raw_callee = expr_to_dotted(expr.func) or ""
            is_readonly = raw_callee in _READONLY_INSPECT_CALLS
            arg_escapes = not is_readonly
            if isinstance(expr.func, ast.Attribute) and not isinstance(expr.func.value, ast.Name):
                _process_expr(
                    expr.func.value,
                    active,
                    is_escape_context=False,
                    is_awaited=False,
                    record_overwrites=record_overwrites,
                )
            elif not isinstance(expr.func, ast.Attribute):
                _process_expr(
                    expr.func,
                    active,
                    is_escape_context=False,
                    is_awaited=False,
                    record_overwrites=record_overwrites,
                )
            for arg in expr.args:
                if isinstance(arg, ast.Starred):
                    _process_expr(
                        arg.value,
                        active,
                        is_escape_context=arg_escapes,
                        is_awaited=False,
                        record_overwrites=record_overwrites,
                    )
                else:
                    _process_expr(
                        arg,
                        active,
                        is_escape_context=arg_escapes,
                        is_awaited=False,
                        record_overwrites=record_overwrites,
                    )
            for kw in expr.keywords:
                _process_expr(
                    kw.value,
                    active,
                    is_escape_context=arg_escapes,
                    is_awaited=False,
                    record_overwrites=record_overwrites,
                )
            return

        if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
            # Storing a generator inside a container literal transfers/retains reference.
            for elt in expr.elts:
                if isinstance(elt, ast.Starred):
                    _process_expr(
                        elt.value,
                        active,
                        is_escape_context=True,
                        is_awaited=False,
                        record_overwrites=record_overwrites,
                    )
                else:
                    _process_expr(
                        elt,
                        active,
                        is_escape_context=True,
                        is_awaited=False,
                        record_overwrites=record_overwrites,
                    )
            return

        if isinstance(expr, ast.Dict):
            for k in expr.keys:
                if k is not None:
                    _process_expr(
                        k,
                        active,
                        is_escape_context=False,
                        is_awaited=False,
                        record_overwrites=record_overwrites,
                    )
            for v in expr.values:
                _process_expr(
                    v,
                    active,
                    is_escape_context=True,
                    is_awaited=False,
                    record_overwrites=record_overwrites,
                )
            return

        if isinstance(expr, ast.IfExp):
            _process_expr(
                expr.test,
                active,
                is_escape_context=False,
                is_awaited=False,
                record_overwrites=record_overwrites,
            )
            _process_expr(
                expr.body,
                active,
                is_escape_context=is_escape_context,
                is_awaited=is_awaited,
                record_overwrites=record_overwrites,
            )
            _process_expr(
                expr.orelse,
                active,
                is_escape_context=is_escape_context,
                is_awaited=is_awaited,
                record_overwrites=record_overwrites,
            )
            return

        if isinstance(expr, (ast.Yield, ast.YieldFrom)):
            val = getattr(expr, "value", None)
            if val is not None:
                _process_expr(
                    val,
                    active,
                    is_escape_context=True,
                    is_awaited=False,
                    record_overwrites=record_overwrites,
                )
            return

        for child in ast.iter_child_nodes(expr):
            _process_expr(
                child,
                active,
                is_escape_context=False,
                is_awaited=False,
                record_overwrites=record_overwrites,
            )

    def _bind_local(
        var_name: str,
        value: ast.expr,
        active: dict[str, dict[int, bool]],
        *,
        record_overwrites: set[int] | None,
    ) -> None:
        val_id = id(value)
        alias_bucket: dict[int, bool] | None = None
        if isinstance(value, ast.Name) and value.id in active:
            alias_bucket = dict(active[value.id])
        else:
            alias_src = _aiter_alias_source(value, module_index)
            if alias_src is not None and alias_src in active:
                alias_bucket = dict(active[alias_src])

        old_bucket = active.pop(var_name, None)
        if old_bucket and record_overwrites is not None:
            still_live_cids = {cid for bucket in active.values() for cid in bucket}
            for old_cid, old_stepped in old_bucket.items():
                if (
                    old_stepped
                    and old_cid not in still_live_cids
                    and (not alias_bucket or old_cid not in alias_bucket)
                ):
                    record_overwrites.add(old_cid)

        if alias_bucket:
            if var_name in skip_vars:
                # Escaped into a nonlocal/global/closure-captured variable.
                _close_cids_everywhere(alias_bucket.keys(), active)
            else:
                dst = active.setdefault(var_name, {})
                for cid, st in alias_bucket.items():
                    dst[cid] = dst.get(cid, False) or st
        elif val_id in candidates and candidates[val_id].var_name == var_name:
            active.setdefault(var_name, {})[val_id] = False

    def _apply_stmt(
        stmt: ast.stmt,
        active: dict[str, dict[int, bool]],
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
                    is_escape_context=True,
                    is_awaited=False,
                    record_overwrites=record_overwrites,
                )
            return

        if isinstance(stmt, ast.Raise):
            if stmt.exc is not None:
                _process_expr(
                    stmt.exc,
                    active,
                    is_escape_context=True,
                    is_awaited=False,
                    record_overwrites=record_overwrites,
                )
            if stmt.cause is not None:
                _process_expr(
                    stmt.cause,
                    active,
                    is_escape_context=True,
                    is_awaited=False,
                    record_overwrites=record_overwrites,
                )
            # Exceptional exit is excluded from non-exceptional leak paths.
            active.clear()
            return

        if isinstance(stmt, ast.Assign):
            is_non_name_target = not all(isinstance(t, ast.Name) for t in stmt.targets)
            _process_expr(
                stmt.value,
                active,
                is_escape_context=is_non_name_target,
                is_awaited=False,
                record_overwrites=record_overwrites,
            )
            if len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                _bind_local(
                    stmt.targets[0].id,
                    stmt.value,
                    active,
                    record_overwrites=record_overwrites,
                )
            else:
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        _bind_local(
                            target.id,
                            stmt.value,
                            active,
                            record_overwrites=record_overwrites,
                        )
                    else:
                        for tname in _collect_target_names(target):
                            old = active.pop(tname, None)
                            if old and record_overwrites is not None:
                                still_live = {cid for b in active.values() for cid in b}
                                for old_cid, old_stepped in old.items():
                                    if old_stepped and old_cid not in still_live:
                                        record_overwrites.add(old_cid)
            return

        if isinstance(stmt, ast.AnnAssign):
            if stmt.value is None:
                return
            is_non_name_target = not isinstance(stmt.target, ast.Name)
            _process_expr(
                stmt.value,
                active,
                is_escape_context=is_non_name_target,
                is_awaited=False,
                record_overwrites=record_overwrites,
            )
            if isinstance(stmt.target, ast.Name):
                _bind_local(
                    stmt.target.id,
                    stmt.value,
                    active,
                    record_overwrites=record_overwrites,
                )
            return

        if isinstance(stmt, ast.Delete):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    old = active.pop(target.id, None)
                    if old and record_overwrites is not None:
                        still_live = {cid for b in active.values() for cid in b}
                        for old_cid, old_stepped in old.items():
                            if old_stepped and old_cid not in still_live:
                                record_overwrites.add(old_cid)
            return

        if isinstance(stmt, ast.Expr):
            _process_expr(
                stmt.value,
                active,
                is_escape_context=False,
                is_awaited=False,
                record_overwrites=record_overwrites,
            )
            return

        for child in ast.iter_child_nodes(stmt):
            _process_expr(
                child,
                active,
                is_escape_context=False,
                is_awaited=False,
                record_overwrites=record_overwrites,
            )

    def _refine_edge_state(pred_id: int, succ_id: int, state: _AV019State) -> _AV019State:
        if not state:
            return state
        pred_blk = cfg.blocks[pred_id]
        succ_blk = cfg.blocks[succ_id]
        if not pred_blk.events:
            return state

        last_kind, last_node = pred_blk.events[-1]

        # 1. `if hasattr(gen, "aclose"):`, `if gen is not None:`, `if gen:` edge refinement.
        if last_kind == "if_test" and isinstance(last_node, ast.expr):
            is_then = succ_blk.label == "if_then"
            pop_vars = _extract_aclose_guard_pop_vars(
                last_node, branch=is_then, aclose_aliases=aclose_aliases
            )
            if pop_vars:
                active = _thaw_av019(state)
                changed = False
                for v in pop_vars:
                    if _close_var_and_aliases(v, active):
                        changed = True
                if changed:
                    return _freeze_av019(active)

        # 2. Normal exhaustion edge of `async for x in gen:` closes `gen` on `loop_after`/`else`.
        if (
            last_kind == "loop_head"
            and isinstance(last_node, ast.AsyncFor)
            and isinstance(last_node.iter, ast.Name)
            and succ_blk.label in {"loop_after", "loop_else"}
        ):
            active = _thaw_av019(state)
            if _close_var_and_aliases(last_node.iter.id, active):
                return _freeze_av019(active)

        return state

    def _transfer_block(
        bid: int,
        in_val: _AV019State,
        *,
        record_overwrites: set[int] | None,
    ) -> _AV019State:
        active = _thaw_av019(in_val)
        for ev_kind, ev_node in cfg.blocks[bid].events:
            if ev_kind in {"if_test", "match_subject", "match_guard"}:
                _process_expr(
                    ev_node,
                    active,
                    is_escape_context=False,
                    is_awaited=False,
                    record_overwrites=record_overwrites,
                )
            elif ev_kind == "loop_head" and isinstance(ev_node, (ast.For, ast.AsyncFor, ast.While)):
                head_expr = (
                    ev_node.iter if isinstance(ev_node, (ast.For, ast.AsyncFor)) else ev_node.test
                )
                _process_expr(
                    head_expr,
                    active,
                    is_escape_context=False,
                    is_awaited=False,
                    record_overwrites=record_overwrites,
                )
            elif ev_kind == "with_enter" and isinstance(ev_node, (ast.With, ast.AsyncWith)):
                is_async_with = isinstance(ev_node, ast.AsyncWith)
                for item in ev_node.items:
                    # `async with aclosing(gen):` or `async with gen:` manages/closes `gen`,
                    # whereas `async with await anext(gen):` steps `gen` without managing it!
                    _process_expr(
                        item.context_expr,
                        active,
                        is_escape_context=is_async_with,
                        is_awaited=False,
                        record_overwrites=record_overwrites,
                    )
            elif ev_kind == "stmt" and isinstance(ev_node, ast.stmt):
                _apply_stmt(ev_node, active, record_overwrites=record_overwrites)
        return _freeze_av019(active)

    # Fixed-point forward dataflow ignoring speculative `cfg.exc_edges` (matching AV017/AV015).
    reach = reachable_blocks(cfg)
    in_states: dict[int, _AV019State] = {}
    out_states: dict[int, _AV019State] = {}
    worklist: deque[int] = deque(sorted(reach))
    in_queue: set[int] = set(reach)
    budget = max(256, len(reach) * 8)
    iters = 0

    while worklist and iters < budget:
        iters += 1
        bid = worklist.popleft()
        in_queue.discard(bid)
        if bid == cfg.entry_id:
            in_val: _AV019State = ()
        else:
            pvals = [
                _refine_edge_state(p, bid, out_states[p])
                for p in cfg.blocks[bid].preds
                if p in out_states and (p, bid) not in cfg.exc_edges
            ]
            in_val = _meet_av019(pvals) if pvals else ()

        out_val = _transfer_block(bid, in_val, record_overwrites=None)
        if bid not in out_states or out_states[bid] != out_val or in_states.get(bid) != in_val:
            in_states[bid] = in_val
            out_states[bid] = out_val
            for succ in cfg.blocks[bid].succs:
                if succ in reach and succ not in in_queue:
                    worklist.append(succ)
                    in_queue.add(succ)

    # Final pass over converged states to collect overwrite leaks and exit leaks.
    leaked_cids: set[int] = set()
    for bid in sorted(reach):
        _transfer_block(bid, in_states.get(bid, ()), record_overwrites=leaked_cids)

    for _var_name, entries in in_states.get(cfg.exit_id, ()):
        for cid, stepped in entries:
            if stepped:
                leaked_cids.add(cid)

    emitted_locs: set[tuple[int, int]] = set()
    raw_results: list[RawIntraDiagnostic] = []
    for cid in sorted(
        leaked_cids,
        key=lambda i: (
            getattr(candidates[i].node, "lineno", func_info.line),
            getattr(candidates[i].node, "col_offset", 0),
        ),
    ):
        cand = candidates[cid]
        line = getattr(cand.node, "lineno", func_info.line)
        col = getattr(cand.node, "col_offset", 0) + 1
        if (line, col) in emitted_locs:
            continue
        emitted_locs.add((line, col))
        expr = extract_snippet(module_index.lines, cand.node, cand.creator_label).splitlines()[0]
        raw_results.append(
            RawIntraDiagnostic(
                rule_id="AV019",
                line=line,
                col=col,
                end_line=getattr(cand.node, "end_lineno", None),
                end_col=getattr(cand.node, "end_col_offset", None),
                message=(
                    f"Async generator `{cand.var_name}` manually stepped without guaranteed "
                    f"`aclose()` along all exit paths in `{func_info.name}`"
                ),
                symbol=cand.creator_label,
                suggestion=(
                    f"Wrap `{cand.var_name}` in `async with contextlib.aclosing({cand.var_name}):` "
                    f"or close it with `await {cand.var_name}.aclose()` in a `finally` block."
                ),
                expression=expr,
                enclosing_qualname=func_info.qualname,
            )
        )

    raw_results.sort(key=lambda r: (r.line, r.col, r.rule_id, r.symbol or ""))
    return raw_results


# ---------------------------------------------------------------------------
# Public evaluation APIs
# ---------------------------------------------------------------------------


def collect_v050_raw_diagnostics(
    func_node: ast.AsyncFunctionDef,
    func_info: FunctionInfo,
    cfg: ControlFlowGraph,
    module_index: ModuleInfo,
    project_index: ProjectIndex | None,
    rel_path: str,
    *,
    hints: tuple[bool, bool] | None = None,
) -> list[RawIntraDiagnostic]:
    """Collect unfiltered raw `AV018` and `AV019` diagnostics for *func_node*."""
    _ = rel_path
    may_av018, may_av019 = hints if hints is not None else has_v050_cfg_hints(func_node)
    raw: list[RawIntraDiagnostic] = []
    if may_av018:
        raw.extend(
            _collect_av018_raw(
                func_node,
                func_info,
                cfg,
                module_index,
                project_index,
                _skip_hint_check=True,
            )
        )
    if may_av019:
        raw.extend(
            _collect_av019_raw(
                func_node,
                func_info,
                cfg,
                module_index,
                project_index,
                _skip_hint_check=True,
            )
        )
    raw.sort(key=lambda r: (r.line, r.col, r.rule_id, r.symbol or ""))
    return raw


def evaluate_av018(
    func_node: ast.AsyncFunctionDef,
    func_info: FunctionInfo,
    cfg: ControlFlowGraph,
    module_index: ModuleInfo,
    project_index: ProjectIndex | None,
    rel_path: str,
) -> list[Diagnostic]:
    """Evaluate `AV018` (`shared-state-race-across-await`) on *func_node*."""
    raw = _collect_av018_raw(func_node, func_info, cfg, module_index, project_index)
    return _raw_to_diagnostics(raw, module_index, rel_path)


def evaluate_av019(
    func_node: ast.AsyncFunctionDef,
    func_info: FunctionInfo,
    cfg: ControlFlowGraph,
    module_index: ModuleInfo,
    project_index: ProjectIndex | None,
    rel_path: str,
) -> list[Diagnostic]:
    """Evaluate `AV019` (`unclosed-async-generator`) on *func_node*."""
    raw = _collect_av019_raw(func_node, func_info, cfg, module_index, project_index)
    return _raw_to_diagnostics(raw, module_index, rel_path)
