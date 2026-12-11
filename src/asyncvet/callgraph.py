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
from asyncvet.taint_flow import compute_callable_invoking_params, is_offload_call_site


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


_NESTED_LOOP_METHOD_SUFFIXES: tuple[str, ...] = tuple(f".{m}" for m in NESTED_LOOP_METHODS)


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


def is_nested_loop_call(
    call: CallSite,
    index: ProjectIndex | None = None,
    *,
    _callees_cache: dict[tuple[str | None, tuple[str, ...]], list[FunctionInfo]] | None = None,
) -> str | None:
    """Return qualified loop-runner name if *call* invokes a nested event-loop runner."""
    method_matches = call.method_name in NESTED_LOOP_METHODS
    for cand in call.resolved_candidates:
        if cand in NESTED_LOOP_FUNCTIONS:
            return cand
        if cand in NESTED_LOOP_METHODS or cand.endswith(_NESTED_LOOP_METHOD_SUFFIXES):
            if index is not None:
                callees = (
                    _resolve_callees_cached(call, index, _callees_cache)
                    if _callees_cache is not None
                    else resolve_project_callees(call, index)
                )
                if callees:
                    return None
            return cand
    if method_matches:
        if index is not None:
            callees = (
                _resolve_callees_cached(call, index, _callees_cache)
                if _callees_cache is not None
                else resolve_project_callees(call, index)
            )
            if callees:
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


def _has_unimplemented_abstract_methods(
    cls_info: ClassInfo,
    index: ProjectIndex,
    *,
    unimpl_cache: dict[str, bool] | None = None,
) -> bool:
    """Return True if *cls_info* leaves any inherited `@abstractmethod` unimplemented."""
    if unimpl_cache is not None and cls_info.qualname in unimpl_cache:
        return unimpl_cache[cls_info.qualname]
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
    res = any(_find_method_in_class_or_bases(cls_info, m, index) is None for m in required_abstract)
    if unimpl_cache is not None:
        unimpl_cache[cls_info.qualname] = res
    return res


def _concrete_interface_implementors(
    cls_info: ClassInfo,
    method_name: str,
    index: ProjectIndex,
    *,
    unimpl_cache: dict[str, bool] | None = None,
) -> list[FunctionInfo]:
    impl_fns: list[FunctionInfo] = []
    seen_fn: set[str] = set()
    if cls_info.is_protocol:
        for impl_qual in index.protocol_implementors.get(cls_info.qualname, ()):
            impl_cls = index.classes.get(impl_qual)
            if impl_cls is None or _has_unimplemented_abstract_methods(
                impl_cls, index, unimpl_cache=unimpl_cache
            ):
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
            and not _has_unimplemented_abstract_methods(sub_cls, index, unimpl_cache=unimpl_cache)
        ):
            fn = index.functions.get(sub_cls.methods[method_name])
            if fn is not None and fn.qualname not in seen_fn:
                seen_fn.add(fn.qualname)
                impl_fns.append(fn)
        sub_queue.extend(index.subclasses.get(sub_qual, ()))
    return impl_fns


def _resolve_callback_callees(
    call: CallSite,
    callee_fn: FunctionInfo,
    index: ProjectIndex,
    *,
    invoked_params: dict[str, frozenset[str]] | None = None,
) -> list[FunctionInfo]:
    """Return project functions passed into synchronous callback parameters of *callee_fn*."""
    invoked = (
        invoked_params.get(callee_fn.qualname, frozenset())
        if invoked_params is not None
        else frozenset(callee_fn.invoked_param_names)
    )
    if not invoked or not call.arg_callables:
        return []
    pos_to_name = {idx: name for idx, name in enumerate(callee_fn.param_names)}
    matched: list[FunctionInfo] = []
    seen: set[str] = set()
    for pos_idx, kw_name, arg_cands in call.arg_callables:
        param_name = kw_name if kw_name is not None else pos_to_name.get(pos_idx)
        if param_name is None or param_name not in invoked:
            continue
        for cand in arg_cands:
            target = index.functions.get(cand)
            if target is not None and not target.is_async and target.qualname not in seen:
                seen.add(target.qualname)
                matched.append(target)
    return matched


def _resolve_callees_cached(
    call: CallSite,
    index: ProjectIndex,
    cache: dict[tuple[str | None, tuple[str, ...]], list[FunctionInfo]],
    impl_cache: dict[tuple[str, str], list[FunctionInfo]] | None = None,
    unimpl_cache: dict[str, bool] | None = None,
) -> list[FunctionInfo]:
    if call.is_offloaded:
        return []
    key = (call.method_name, call.resolved_candidates)
    cached = cache.get(key)
    if cached is not None:
        return cached
    res = _resolve_project_callees_impl(
        call, index, impl_cache=impl_cache, unimpl_cache=unimpl_cache
    )
    cache[key] = res
    return res


def resolve_project_callees(
    call: CallSite,
    index: ProjectIndex,
) -> list[FunctionInfo]:
    """Resolve *call* against project functions, inherited methods, and Protocol/ABC subclasses."""
    return _resolve_project_callees_impl(call, index)


def _resolve_project_callees_impl(
    call: CallSite,
    index: ProjectIndex,
    *,
    impl_cache: dict[tuple[str, str], list[FunctionInfo]] | None = None,
    unimpl_cache: dict[str, bool] | None = None,
) -> list[FunctionInfo]:
    if call.is_offloaded:
        return []

    matches: list[FunctionInfo] = []
    seen: set[str] = set()

    def _add(fn: FunctionInfo) -> None:
        if fn.qualname not in seen:
            seen.add(fn.qualname)
            matches.append(fn)

    def _get_impls(cls_info: ClassInfo, method_name: str) -> list[FunctionInfo]:
        if impl_cache is not None:
            ck = (cls_info.qualname, method_name)
            if ck in impl_cache:
                return impl_cache[ck]
            out = _concrete_interface_implementors(
                cls_info, method_name, index, unimpl_cache=unimpl_cache
            )
            impl_cache[ck] = out
            return out
        return _concrete_interface_implementors(
            cls_info, method_name, index, unimpl_cache=unimpl_cache
        )

    for cand in call.resolved_candidates:
        fn = index.functions.get(cand)
        if fn is not None:
            cls_info = index.classes.get(fn.class_qualname) if fn.class_qualname else None
            if cls_info is not None and (
                cls_info.is_protocol or fn.name in cls_info.abstract_methods
            ):
                for impl in _get_impls(cls_info, fn.name):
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
                for impl in _get_impls(cls_info, call.method_name):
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
    extra_offloads: frozenset[str] = frozenset(),
    async_rel_filter: set[str] | None = None,
) -> tuple[list[TransitiveBlockingHit], list[TransitiveNestedLoopHit]]:
    """Trace shortest call chains from every `async def` through sync helpers."""
    if max_depth <= 0:
        return [], []

    invoked_params = compute_callable_invoking_params(index)
    callees_cache: dict[tuple[str | None, tuple[str, ...]], list[FunctionInfo]] = {}
    impl_cache: dict[tuple[str, str], list[FunctionInfo]] = {}
    unimpl_cache: dict[str, bool] = {}

    def _callees(call: CallSite) -> list[FunctionInfo]:
        return _resolve_callees_cached(
            call, index, callees_cache, impl_cache=impl_cache, unimpl_cache=unimpl_cache
        )

    # Precompute reverse reachability across synchronous project functions so unreachable
    # async entry calls skip BFS completely while preserving exact shortest chains.
    direct_sink_fns: set[str] = set()
    sync_reverse_edges: dict[str, set[str]] = {}
    for sync_fn in index.functions.values():
        if sync_fn.is_async:
            continue
        for call in sync_fn.calls:
            if is_offload_call_site(call, extra_offloads):
                continue
            if is_nested_loop_call(call, index, _callees_cache=callees_cache) is not None:
                direct_sink_fns.add(sync_fn.qualname)
                continue
            if resolve_blocking_signature(call, extra_blocking, safe_calls) is not None:
                direct_sink_fns.add(sync_fn.qualname)
                continue
            for next_fn in _callees(call):
                if next_fn.is_async:
                    continue
                sync_reverse_edges.setdefault(next_fn.qualname, set()).add(sync_fn.qualname)
                for cb_fn in _resolve_callback_callees(
                    call, next_fn, index, invoked_params=invoked_params
                ):
                    if not cb_fn.is_async:
                        sync_reverse_edges.setdefault(cb_fn.qualname, set()).add(sync_fn.qualname)

    dist_to_sink: dict[str, int] = dict.fromkeys(direct_sink_fns, 1)
    rev_queue: deque[str] = deque(direct_sink_fns)
    while rev_queue:
        target_qual = rev_queue.popleft()
        cur_dist = dist_to_sink[target_qual]
        if cur_dist >= max_depth:
            continue
        next_dist = cur_dist + 1
        for caller_qual in sync_reverse_edges.get(target_qual, ()):
            if caller_qual not in dist_to_sink:
                dist_to_sink[caller_qual] = next_dist
                rev_queue.append(caller_qual)

    if not dist_to_sink:
        return [], []

    blocking_hits: list[TransitiveBlockingHit] = []
    nested_loop_hits: list[TransitiveNestedLoopHit] = []

    for async_fn in index.functions.values():
        if not async_fn.is_async:
            continue
        if async_rel_filter is not None and async_fn.rel_posix not in async_rel_filter:
            continue

        for entry_call in async_fn.calls:
            if is_offload_call_site(entry_call, extra_offloads):
                continue

            # Only trace synchronous project helpers capable of reaching a sink within max_depth.
            direct_sync_targets = [
                fn for fn in _callees(entry_call) if not fn.is_async and fn.qualname in dist_to_sink
            ]
            callback_seed_hops: list[tuple[FunctionInfo, FunctionInfo]] = []
            for raw_callee in _callees(entry_call):
                if (
                    not raw_callee.is_async
                    and invoked_params.get(raw_callee.qualname)
                    and entry_call.arg_callables
                ):
                    for cb_fn in _resolve_callback_callees(
                        entry_call, raw_callee, index, invoked_params=invoked_params
                    ):
                        if not cb_fn.is_async and cb_fn.qualname in dist_to_sink:
                            callback_seed_hops.append((raw_callee, cb_fn))
            if not direct_sync_targets and not callback_seed_hops:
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
            for wrapper_fn, cb_target in callback_seed_hops:
                if cb_target.qualname in visited:
                    continue
                visited.add(cb_target.qualname)
                wrapper_hop = CallHop(
                    symbol=wrapper_fn.qualname,
                    kind="sync",
                    location=Location(
                        file=wrapper_fn.file,
                        line=wrapper_fn.line,
                        col=wrapper_fn.col,
                    ),
                    expression=f"callback via {wrapper_fn.name}(...)",
                )
                queue.append((cb_target, (entry_hop, wrapper_hop), 2))

            found_blocking_terminal: set[tuple[str, int, int, str]] = set()
            found_loop_terminal: set[tuple[str, int, int, str]] = set()

            while queue:
                current_fn, hops, depth = queue.popleft()

                # Inspect calls made inside `current_fn`.
                for call in current_fn.calls:
                    if call.is_offloaded:
                        continue

                    loop_name = is_nested_loop_call(call, index, _callees_cache=callees_cache)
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
                        for next_fn in _callees(call):
                            if not next_fn.is_async and next_fn.qualname not in visited:
                                req_dist = dist_to_sink.get(next_fn.qualname)
                                if req_dist is not None and depth + req_dist <= max_depth:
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
                            for cb_fn in _resolve_callback_callees(
                                call, next_fn, index, invoked_params=invoked_params
                            ):
                                if cb_fn.is_async or cb_fn.qualname in visited:
                                    continue
                                req_dist = dist_to_sink.get(cb_fn.qualname)
                                if req_dist is None or depth + req_dist > max_depth:
                                    continue
                                visited.add(cb_fn.qualname)
                                cb_hop = CallHop(
                                    symbol=next_fn.qualname,
                                    kind="sync",
                                    location=Location(
                                        file=next_fn.file,
                                        line=next_fn.line,
                                        col=next_fn.col,
                                    ),
                                    expression=f"callback via {next_fn.name}(...)",
                                )
                                queue.append((cb_fn, (*hops, cb_hop), depth + 1))

    return blocking_hits, nested_loop_hits


def compute_impacted_scope(
    index: ProjectIndex,
    changed_rel_paths: set[str],
    *,
    max_depth: int = 8,
) -> set[str]:
    """Return function qualnames in *changed_rel_paths* or transitively calling them."""
    invoked_params = compute_callable_invoking_params(index)
    reverse_edges: dict[str, set[str]] = {}
    for caller_fn in index.functions.values():
        for call in caller_fn.calls:
            if call.is_offloaded:
                continue
            for callee in resolve_project_callees(call, index):
                reverse_edges.setdefault(callee.qualname, set()).add(caller_fn.qualname)
                for cb_fn in _resolve_callback_callees(
                    call, callee, index, invoked_params=invoked_params
                ):
                    reverse_edges.setdefault(cb_fn.qualname, set()).add(caller_fn.qualname)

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
