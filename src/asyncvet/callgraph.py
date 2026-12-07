"""Inter-procedural call-graph construction and BFS shortest-chain reachability."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from asyncvet.indexer import CallSite, ClassInfo, FunctionInfo, ProjectIndex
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


MAX_DISPATCH_FANOUT = 8


def _find_method_in_class_or_bases(
    cls_info: ClassInfo,
    method_name: str,
    index: ProjectIndex,
) -> FunctionInfo | None:
    if method_name in cls_info.methods and method_name not in cls_info.abstract_methods:
        fn = index.functions.get(cls_info.methods[method_name])
        if fn is not None:
            return fn
    visited_classes: set[str] = {cls_info.qualname}
    base_queue: deque[str] = deque(cls_info.bases)
    while base_queue:
        base_qual = base_queue.popleft()
        if base_qual in visited_classes:
            continue
        visited_classes.add(base_qual)
        base_cls = index.classes.get(base_qual)
        if base_cls is None:
            continue
        if method_name in base_cls.methods and method_name not in base_cls.abstract_methods:
            fn_qual = base_cls.methods[method_name]
            fn = index.functions.get(fn_qual)
            if fn is not None:
                return fn
        base_queue.extend(base_cls.bases)
    return None


def _has_unimplemented_abstract_methods(cls_info: ClassInfo, index: ProjectIndex) -> bool:
    """Return True if *cls_info* leaves any inherited `@abstractmethod` unimplemented."""
    required_abstract: set[str] = set()
    visited: set[str] = set()
    queue: deque[ClassInfo] = deque([cls_info])
    while queue:
        cur = queue.popleft()
        if cur.qualname in visited:
            continue
        visited.add(cur.qualname)
        if not cur.is_protocol:
            required_abstract.update(cur.abstract_methods)
        for base_qual in cur.bases:
            base_cls = index.classes.get(base_qual)
            if base_cls is not None and base_qual not in visited:
                queue.append(base_cls)
    return any(
        _find_method_in_class_or_bases(cls_info, m, index) is None for m in required_abstract
    )


def _concrete_interface_implementors(
    cls_info: ClassInfo,
    method_name: str,
    index: ProjectIndex,
) -> list[FunctionInfo]:
    impl_fns: list[FunctionInfo] = []
    seen_fn: set[str] = set()
    if cls_info.is_protocol:
        for impl_qual in index.protocol_implementors.get(cls_info.qualname, ()):
            impl_cls = index.classes.get(impl_qual)
            if impl_cls is None or _has_unimplemented_abstract_methods(impl_cls, index):
                continue
            fn = _find_method_in_class_or_bases(impl_cls, method_name, index)
            if fn is not None and fn.qualname not in seen_fn:
                seen_fn.add(fn.qualname)
                impl_fns.append(fn)
                if len(impl_fns) >= MAX_DISPATCH_FANOUT:
                    break
        return impl_fns

    # ABC / abstractmethod concrete subclass BFS
    visited: set[str] = {cls_info.qualname}
    sub_queue: deque[str] = deque(index.subclasses.get(cls_info.qualname, ()))
    while sub_queue and len(impl_fns) < MAX_DISPATCH_FANOUT:
        sub_qual = sub_queue.popleft()
        if sub_qual in visited:
            continue
        visited.add(sub_qual)
        sub_cls = index.classes.get(sub_qual)
        if sub_cls is None:
            continue
        if (
            method_name in sub_cls.methods
            and method_name not in sub_cls.abstract_methods
            and not _has_unimplemented_abstract_methods(sub_cls, index)
        ):
            fn = index.functions.get(sub_cls.methods[method_name])
            if fn is not None and fn.qualname not in seen_fn:
                seen_fn.add(fn.qualname)
                impl_fns.append(fn)
        sub_queue.extend(index.subclasses.get(sub_qual, ()))
    return impl_fns


def resolve_project_callees(
    call: CallSite,
    index: ProjectIndex,
) -> list[FunctionInfo]:
    """Resolve *call* against project functions, inherited methods, and Protocol/ABC subclasses."""
    if call.is_offloaded:
        return []

    matches: list[FunctionInfo] = []
    seen: set[str] = set()

    def _add(fn: FunctionInfo) -> None:
        if fn.qualname not in seen:
            seen.add(fn.qualname)
            matches.append(fn)

    for cand in call.resolved_candidates:
        fn = index.functions.get(cand)
        if fn is not None:
            cls_info = index.classes.get(fn.class_qualname) if fn.class_qualname else None
            if cls_info is not None and (
                cls_info.is_protocol or fn.name in cls_info.abstract_methods
            ):
                for impl in _concrete_interface_implementors(cls_info, fn.name, index):
                    _add(impl)
            else:
                _add(fn)

    # Walk inheritance / Protocol / ABC implementors if candidate referenced a subclass or attr.
    if not matches and call.method_name:
        for cand in call.resolved_candidates:
            if "." not in cand:
                continue
            cls_qual, _ = cand.rsplit(".", maxsplit=1)
            cls_info = index.classes.get(cls_qual)
            if cls_info is None:
                continue
            if cls_info.is_protocol or call.method_name in cls_info.abstract_methods:
                for impl in _concrete_interface_implementors(cls_info, call.method_name, index):
                    _add(impl)
            else:
                inherited = _find_method_in_class_or_bases(cls_info, call.method_name, index)
                if inherited is not None:
                    _add(inherited)
    return matches


def _dispatched_via_interface(
    call: CallSite,
    target: FunctionInfo,
    index: ProjectIndex,
) -> bool:
    """Return True if *target* was reached by Protocol/ABC dispatch rather than concrete type."""
    if target.class_qualname is None or target.qualname in call.resolved_candidates:
        return False
    for cand in call.resolved_candidates:
        if "." not in cand:
            continue
        cls_qual = cand.rsplit(".", maxsplit=1)[0]
        cls_info = index.classes.get(cls_qual)
        if cls_info is not None and (
            cls_info.is_protocol or target.name in cls_info.abstract_methods
        ):
            return True
    return False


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
                fn for fn in resolve_project_callees(entry_call, index) if not fn.is_async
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
                initial_hops: tuple[CallHop, ...] = (entry_hop,)
                if _dispatched_via_interface(entry_call, target, index):
                    impl_hop = CallHop(
                        symbol=target.qualname,
                        kind="sync",
                        location=Location(
                            file=target.file,
                            line=target.line,
                            col=target.col,
                        ),
                        expression=f"impl {target.qualname}",
                    )
                    initial_hops = (entry_hop, impl_hop)
                queue.append((target, initial_hops, 1))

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
                        for next_fn in resolve_project_callees(call, index):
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


def compute_impacted_scope(
    index: ProjectIndex,
    changed_rel_paths: set[str],
    *,
    max_depth: int = 8,
) -> set[str]:
    """Return function qualnames in *changed_rel_paths* or transitively calling them."""
    reverse_edges: dict[str, set[str]] = {}
    for caller_fn in index.functions.values():
        for call in caller_fn.calls:
            if call.is_offloaded:
                continue
            for callee in resolve_project_callees(call, index):
                reverse_edges.setdefault(callee.qualname, set()).add(caller_fn.qualname)

    impacted: set[str] = {
        fn.qualname for fn in index.functions.values() if fn.rel_posix in changed_rel_paths
    }
    queue: deque[tuple[str, int]] = deque((q, 0) for q in sorted(impacted))
    while queue:
        fn_qual, depth = queue.popleft()
        if depth >= max_depth:
            continue
        for caller_qual in sorted(reverse_edges.get(fn_qual, ())):
            if caller_qual not in impacted:
                impacted.add(caller_qual)
                queue.append((caller_qual, depth + 1))
    return impacted
