"""Inter-procedural call-graph construction and BFS shortest-chain reachability."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from asyncvet.indexer import CallSite, ClassInfo, FunctionInfo, ProjectIndex, expr_to_dotted
from asyncvet.models import CallHop, Location
from asyncvet.signatures import (
    BLOCKING_SIGNATURES,
    NESTED_LOOP_FUNCTIONS,
    NESTED_LOOP_METHODS,
    BlockingSignature,
)


@dataclass(frozen=True, slots=True)
class TransitiveBlockingHit:
    """Shortest transitive call chain from an async function to a blocking terminal call."""

    async_fn: FunctionInfo
    entry_call: CallSite
    blocking_name: str
    signature: BlockingSignature | None
    terminal_call: CallSite
    chain: tuple[CallHop, ...]


@dataclass(frozen=True, slots=True)
class TransitiveNestedLoopHit:
    """Shortest transitive call chain from an async function to a nested event-loop runner."""

    async_fn: FunctionInfo
    entry_call: CallSite
    loop_call_name: str
    terminal_call: CallSite
    chain: tuple[CallHop, ...]


def resolve_blocking_signature(
    call: CallSite,
    extra_blocking: frozenset[str],
    safe_calls: frozenset[str],
) -> tuple[str, BlockingSignature | None] | None:
    """Return `(matched_name, BlockingSignature | None)` if *call* is blocking."""
    for cand in call.resolved_candidates:
        if cand in safe_calls:
            return None
    if call.callee_raw in safe_calls:
        return None

    for cand in call.resolved_candidates:
        if cand in BLOCKING_SIGNATURES:
            return cand, BLOCKING_SIGNATURES[cand]
        if cand in extra_blocking:
            return cand, None

    if call.callee_raw in extra_blocking:
        return call.callee_raw, None

    return None


def is_nested_loop_call(call: CallSite, index: ProjectIndex | None = None) -> str | None:
    """Return qualified loop-runner name if *call* invokes a nested event-loop runner."""
    for cand in call.resolved_candidates:
        if cand in NESTED_LOOP_FUNCTIONS:
            return cand
        method = cand.rsplit(".", maxsplit=1)[-1]
        if method in NESTED_LOOP_METHODS:
            if index is not None and resolve_project_callees(call, index):
                return None
            return cand
    if call.method_name in NESTED_LOOP_METHODS:
        if index is not None and resolve_project_callees(call, index):
            return None
        return call.callee_raw
    return None


_MAX_INTERFACE_TARGETS = 16
_MAX_INTERFACE_ANCESTORS = 32
_INTERFACE_BASES = {
    "abc.ABC",
    "builtins.object",
    "typing.Generic",
    "typing.Protocol",
    "typing_extensions.Protocol",
}


def _simple_lineage(cls: ClassInfo, index: ProjectIndex) -> list[ClassInfo]:
    """Return a bounded, known single-inheritance chain, or no proof of a lineage."""
    lineage: list[ClassInfo] = []
    seen: set[str] = set()
    while cls.qualname not in seen and len(lineage) < _MAX_INTERFACE_ANCESTORS:
        lineage.append(cls)
        seen.add(cls.qualname)
        bases = [
            b
            for b in cls.bases
            if b not in _INTERFACE_BASES
            and not (b == f"{cls.module_name}.object" and b not in index.classes)
        ]
        if not bases:
            return lineage
        if len(bases) != 1 or bases[0] not in index.classes:
            break
        cls = index.classes[bases[0]]
    return []


def _members(lineage: list[ClassInfo]) -> tuple[dict[str, str], set[str]]:
    methods: dict[str, str] = {}
    attributes: set[str] = set()
    for cls in reversed(lineage):
        for name in cls.attr_types:
            methods.pop(name, None)
        methods.update(cls.methods)
        attributes.update(cls.attr_types)
        attributes.difference_update(cls.methods)
    return methods, attributes


def _method_shape(fn: FunctionInfo) -> tuple[object, ...]:
    """Approximate structural compatibility without type inference or runtime imports."""
    args = fn.node.args
    decorators = {expr_to_dotted(d) for d in fn.node.decorator_list}
    binding = next((d for d in ("staticmethod", "classmethod", "property") if d in decorators), "")
    positional = args.args[1:] if not args.posonlyargs and binding != "staticmethod" else args.args
    return (
        fn.is_async,
        binding,
        len(args.posonlyargs),
        tuple(arg.arg for arg in positional),
        len(args.defaults),
        bool(args.vararg),
        tuple(
            (arg.arg, default is None)
            for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True)
        ),
        bool(args.kwarg),
    )


def _interface_targets(cls: ClassInfo, method: str, index: ProjectIndex) -> tuple[str, ...]:
    key = (cls.qualname, method)
    if key in index.interface_dispatch:
        return index.interface_dispatch[key]

    lineage = _simple_lineage(cls, index)
    required, attributes = _members(lineage)
    nominal = any(base.is_abc for base in lineage) and (
        cls.is_abc or any(index.functions[name].is_abstract for name in required.values())
    )
    if method not in required or not (cls.is_protocol or nominal):
        index.interface_dispatch[key] = ()
        return ()

    targets: dict[str, None] = {}
    shapes = {name: _method_shape(index.functions[qual]) for name, qual in required.items()}
    for name in sorted(index.classes):
        candidate = index.classes[name]
        if candidate is cls or candidate.is_protocol:
            continue
        chain = _simple_lineage(candidate, index)
        if not chain or (nominal and all(base is not cls for base in chain)):
            continue
        methods, candidate_attributes = _members(chain)
        if method not in methods or any(
            index.functions[qual].is_abstract for qual in methods.values()
        ):
            continue
        if cls.is_protocol and (
            not attributes.issubset(candidate_attributes)
            or any(
                member not in methods or _method_shape(index.functions[methods[member]]) != shape
                for member, shape in shapes.items()
            )
        ):
            continue
        targets[methods[method]] = None
        if len(targets) == _MAX_INTERFACE_TARGETS:
            break

    result = tuple(targets)
    index.interface_dispatch[key] = result
    return result


def resolve_project_callees(
    call: CallSite, index: ProjectIndex, *, expand_interfaces: bool = False
) -> list[FunctionInfo]:
    """Resolve a project call, optionally expanding a typed receiver for AV002/AV004."""
    if call.is_offloaded:
        return []

    matches: list[FunctionInfo] = []
    seen: set[str] = set()
    for cand in call.resolved_candidates:
        fn = index.functions.get(cand)
        if fn is not None and fn.qualname not in seen:
            seen.add(fn.qualname)
            matches.append(fn)

    # Walk multi-level project class inheritance via BFS if candidate targeted a subclass method.
    if not matches and call.method_name:
        for cand in call.resolved_candidates:
            if "." not in cand:
                continue
            cls_qual, _ = cand.rsplit(".", maxsplit=1)
            cls_info = index.classes.get(cls_qual)
            if cls_info is None:
                continue
            visited_classes: set[str] = {cls_qual}
            base_queue: deque[str] = deque(cls_info.bases)
            while base_queue:
                base_qual = base_queue.popleft()
                if base_qual in visited_classes:
                    continue
                visited_classes.add(base_qual)
                base_cls = index.classes.get(base_qual)
                if base_cls is None:
                    continue
                if call.method_name in base_cls.methods:
                    fn_qual = base_cls.methods[call.method_name]
                    fn = index.functions.get(fn_qual)
                    if fn is not None and fn.qualname not in seen:
                        seen.add(fn.qualname)
                        matches.append(fn)
                base_queue.extend(base_cls.bases)
    if expand_interfaces and call.method_name and call.receiver_type:
        cls = index.classes.get(call.receiver_type)
        if cls is not None:
            for target in _interface_targets(cls, call.method_name, index):
                if target not in seen:
                    seen.add(target)
                    matches.append(index.functions[target])
    return matches


def find_transitive_blocking_calls(
    index: ProjectIndex,
    *,
    max_depth: int,
    extra_blocking: frozenset[str],
    safe_calls: frozenset[str],
) -> tuple[list[TransitiveBlockingHit], list[TransitiveNestedLoopHit]]:
    """Trace shortest call chains from every `async def` through sync helpers."""
    if max_depth <= 0:
        return [], []

    blocking_hits: list[TransitiveBlockingHit] = []
    nested_loop_hits: list[TransitiveNestedLoopHit] = []

    for async_fn in index.functions.values():
        if not async_fn.is_async:
            continue

        for entry_call in async_fn.calls:
            if entry_call.is_offloaded:
                continue

            # Only trace synchronous project helpers (async calls need `await` and stay async).
            direct_sync_targets = [
                fn
                for fn in resolve_project_callees(entry_call, index, expand_interfaces=True)
                if not fn.is_async
            ]
            if not direct_sync_targets:
                continue

            entry_hop = CallHop(
                symbol=async_fn.qualname,
                kind="async",
                location=Location(
                    file=async_fn.file,
                    line=entry_call.line,
                    col=entry_call.col,
                    end_line=entry_call.end_line,
                    end_col=entry_call.end_col,
                ),
                expression=entry_call.expression,
            )

            visited: set[str] = {async_fn.qualname}
            queue: deque[tuple[FunctionInfo, tuple[CallHop, ...], int]] = deque()
            for target in direct_sync_targets:
                visited.add(target.qualname)
                queue.append((target, (entry_hop,), 1))

            found_blocking_terminal: set[tuple[str, int, int, str]] = set()
            found_loop_terminal: set[tuple[str, int, int, str]] = set()

            while queue:
                current_fn, hops, depth = queue.popleft()

                # Inspect calls made inside `current_fn`.
                for call in current_fn.calls:
                    if call.is_offloaded:
                        continue

                    loop_name = is_nested_loop_call(call, index)
                    if loop_name is not None:
                        term_key = (
                            current_fn.rel_posix,
                            call.line,
                            call.col,
                            loop_name,
                        )
                        if term_key not in found_loop_terminal:
                            found_loop_terminal.add(term_key)
                            terminal_hop = CallHop(
                                symbol=loop_name,
                                kind="blocking",
                                location=Location(
                                    file=current_fn.file,
                                    line=call.line,
                                    col=call.col,
                                    end_line=call.end_line,
                                    end_col=call.end_col,
                                ),
                                expression=call.expression,
                            )
                            nested_loop_hits.append(
                                TransitiveNestedLoopHit(
                                    async_fn=async_fn,
                                    entry_call=entry_call,
                                    loop_call_name=loop_name,
                                    terminal_call=call,
                                    chain=(*hops, terminal_hop),
                                )
                            )
                        continue

                    blk = resolve_blocking_signature(call, extra_blocking, safe_calls)
                    if blk is not None:
                        matched_name, sig = blk
                        term_key = (
                            current_fn.rel_posix,
                            call.line,
                            call.col,
                            matched_name,
                        )
                        if term_key not in found_blocking_terminal:
                            found_blocking_terminal.add(term_key)
                            terminal_hop = CallHop(
                                symbol=matched_name,
                                kind="blocking",
                                location=Location(
                                    file=current_fn.file,
                                    line=call.line,
                                    col=call.col,
                                    end_line=call.end_line,
                                    end_col=call.end_col,
                                ),
                                expression=call.expression,
                            )
                            blocking_hits.append(
                                TransitiveBlockingHit(
                                    async_fn=async_fn,
                                    entry_call=entry_call,
                                    blocking_name=matched_name,
                                    signature=sig,
                                    terminal_call=call,
                                    chain=(*hops, terminal_hop),
                                )
                            )
                        continue

                    if depth < max_depth:
                        for next_fn in resolve_project_callees(call, index, expand_interfaces=True):
                            if next_fn.is_async or next_fn.qualname in visited:
                                continue
                            visited.add(next_fn.qualname)
                            next_hop = CallHop(
                                symbol=current_fn.qualname,
                                kind="sync",
                                location=Location(
                                    file=current_fn.file,
                                    line=call.line,
                                    col=call.col,
                                    end_line=call.end_line,
                                    end_col=call.end_col,
                                ),
                                expression=call.expression,
                            )
                            queue.append((next_fn, (*hops, next_hop), depth + 1))

    return blocking_hits, nested_loop_hits
