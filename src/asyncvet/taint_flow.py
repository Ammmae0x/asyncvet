"""Inter-procedural higher-order callable and `functools.partial` taint engine."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from asyncvet.config import parse_offload_spec
from asyncvet.indexer import CallSite, FunctionInfo, ProjectIndex
from asyncvet.models import CallHop, Location
from asyncvet.signatures import (
    BLOCKING_SIGNATURES,
    OFFLOAD_CALLABLES,
    OFFLOAD_METHOD_NAMES,
    BlockingSignature,
)


@dataclass(frozen=True, slots=True)
class HigherOrderBlockingHit:
    """Call chain from an `async def` through higher-order sync wrappers to a blocking sink."""

    async_fn: FunctionInfo
    entry_call: CallSite
    blocking_name: str
    signature: BlockingSignature | None
    wrapper_fn: FunctionInfo
    param_name: str
    chain: tuple[CallHop, ...]


def _resolve_cands_to_fns(cands: tuple[str, ...], index: ProjectIndex) -> list[FunctionInfo]:
    """Resolve candidate qualified names to indexed `FunctionInfo` objects."""
    out: list[FunctionInfo] = []
    seen: set[str] = set()
    for cand in cands:
        fn = index.functions.get(cand)
        if fn is not None and fn.qualname not in seen:
            seen.add(fn.qualname)
            out.append(fn)
    return out


def _map_arg_to_param_name(
    pos_idx: int,
    kw_name: str | None,
    callee_fn: FunctionInfo,
) -> str | None:
    if kw_name is not None:
        if kw_name in callee_fn.param_names or kw_name in callee_fn.kwonly_param_names:
            return kw_name
        return None
    if 0 <= pos_idx < len(callee_fn.param_names):
        return callee_fn.param_names[pos_idx]
    return None


def compute_callable_invoking_params(index: ProjectIndex) -> dict[str, frozenset[str]]:
    """Return `sync_fn.qualname -> frozenset[param_name]` for callable-invoking parameters.

    Includes direct parameter invocations (`fn(...)`), local parameter aliases (`cb = fn; cb()`),
    and multi-hop parameter forwarding across synchronous project helpers.
    """
    invoked: dict[str, set[str]] = {}
    forwarders: list[FunctionInfo] = []

    for fn in index.functions.values():
        if fn.is_async:
            continue
        if fn.invoked_param_names:
            invoked[fn.qualname] = set(fn.invoked_param_names)
        if fn.param_forwards:
            forwarders.append(fn)

    if not invoked or not forwarders:
        return {q: frozenset(ps) for q, ps in invoked.items() if ps}

    max_iters = len(forwarders) * 4 + 8
    for _ in range(max_iters):
        changed = False
        for fn in forwarders:
            for param_name, callee_cands, pos_idx, kw_name in fn.param_forwards:
                for callee_fn in _resolve_cands_to_fns(callee_cands, index):
                    if callee_fn.is_async:
                        continue
                    target_param = _map_arg_to_param_name(pos_idx, kw_name, callee_fn)
                    if target_param is None:
                        continue
                    if target_param in invoked.get(callee_fn.qualname, ()):
                        bucket = invoked.setdefault(fn.qualname, set())
                        if param_name not in bucket:
                            bucket.add(param_name)
                            changed = True
        if not changed:
            break

    return {q: frozenset(ps) for q, ps in invoked.items() if ps}


def is_offload_call_site(
    call: CallSite,
    extra_offloads: frozenset[str] = frozenset(),
) -> bool:
    """Return True if *call* itself or its target is a known async thread/process offload."""
    if call.is_offloaded:
        return True
    extra_names = {parse_offload_spec(entry)[0] for entry in extra_offloads}
    if call.callee_raw in extra_names:
        return True
    for cand in call.resolved_candidates:
        if cand in OFFLOAD_CALLABLES or cand in extra_names:
            return True
        method = cand.rsplit(".", maxsplit=1)[-1]
        if method in OFFLOAD_METHOD_NAMES:
            return True
    return False


def _resolve_direct_blocking_sinks(
    arg_cands: tuple[str, ...],
    index: ProjectIndex,
    extra_blocking: frozenset[str],
    safe_calls: frozenset[str],
) -> list[tuple[str, BlockingSignature | None]]:
    """Return direct blocking sinks matched by *arg_cands* (excluding async/safe functions)."""
    for cand in arg_cands:
        if cand in safe_calls:
            return []
        target_fn = index.functions.get(cand)
        if target_fn is not None and target_fn.is_async:
            return []

    hits: list[tuple[str, BlockingSignature | None]] = []
    seen: set[str] = set()
    for cand in arg_cands:
        if cand in BLOCKING_SIGNATURES and cand not in seen:
            seen.add(cand)
            hits.append((cand, BLOCKING_SIGNATURES[cand]))
        elif cand in extra_blocking and cand not in seen:
            seen.add(cand)
            hits.append((cand, None))
    return hits


def _trace_forwarding_chain(
    wrapper_fn: FunctionInfo,
    param_name: str,
    blocking_name: str,
    index: ProjectIndex,
    invoked_params: dict[str, frozenset[str]],
) -> tuple[CallHop, ...]:
    """Build shortest `[sync]` forwarding hops + `[blocking]` invocation hop."""
    queue: deque[tuple[FunctionInfo, str, tuple[tuple[FunctionInfo, str], ...]]] = deque(
        [(wrapper_fn, param_name, ((wrapper_fn, param_name),))]
    )
    visited: set[tuple[str, str]] = {(wrapper_fn.qualname, param_name)}

    matched_path: tuple[tuple[FunctionInfo, str], ...] = ((wrapper_fn, param_name),)
    while queue:
        cur_fn, cur_param, path = queue.popleft()
        if cur_param in cur_fn.invoked_param_names:
            matched_path = path
            break
        for fwd_param, callee_cands, pos_idx, kw_name in cur_fn.param_forwards:
            if fwd_param != cur_param:
                continue
            for next_fn in _resolve_cands_to_fns(callee_cands, index):
                if next_fn.is_async:
                    continue
                next_param = _map_arg_to_param_name(pos_idx, kw_name, next_fn)
                if next_param is None:
                    continue
                if next_param not in invoked_params.get(next_fn.qualname, ()):
                    continue
                state = (next_fn.qualname, next_param)
                if state not in visited:
                    visited.add(state)
                    queue.append((next_fn, next_param, (*path, (next_fn, next_param))))

    hops: list[CallHop] = []
    for hop_fn, hop_param in matched_path:
        hops.append(
            CallHop(
                symbol=hop_fn.qualname,
                kind="sync",
                location=Location(
                    file=hop_fn.file,
                    line=hop_fn.line,
                    col=hop_fn.col,
                ),
                expression=f"{hop_fn.name}({hop_param}={blocking_name})",
            )
        )

    leaf_fn, leaf_param = matched_path[-1]
    site = leaf_fn.invoked_param_sites.get(leaf_param)
    if site is not None:
        inv_line, inv_col, _ = site
    else:
        inv_line, inv_col = leaf_fn.line, leaf_fn.col
    hops.append(
        CallHop(
            symbol=blocking_name,
            kind="blocking",
            location=Location(
                file=leaf_fn.file,
                line=inv_line,
                col=inv_col,
            ),
            expression=f"{leaf_param}() [{blocking_name}]",
        )
    )
    return tuple(hops)


def resolve_higher_order_blocking_calls(
    index: ProjectIndex,
    *,
    max_depth: int,
    extra_blocking: frozenset[str],
    safe_calls: frozenset[str],
    extra_offloads: frozenset[str] = frozenset(),
    async_rel_filter: set[str] | None = None,
) -> list[HigherOrderBlockingHit]:
    """Find `AV002` higher-order blocking flows from `async def` through sync wrappers."""
    if max_depth <= 0:
        return []

    invoked_params = compute_callable_invoking_params(index)
    if not invoked_params:
        return []

    def _call_ho_sinks(
        call: CallSite,
    ) -> list[tuple[FunctionInfo, str, str, BlockingSignature | None]]:
        if not call.arg_callables or is_offload_call_site(call, extra_offloads):
            return []
        found: list[tuple[FunctionInfo, str, str, BlockingSignature | None]] = []
        for callee_fn in _resolve_cands_to_fns(call.resolved_candidates, index):
            if callee_fn.is_async:
                continue
            fn_invoked = invoked_params.get(callee_fn.qualname)
            if not fn_invoked:
                continue
            for pos_idx, kw_name, arg_cands in call.arg_callables:
                param_name = _map_arg_to_param_name(pos_idx, kw_name, callee_fn)
                if param_name is None or param_name not in fn_invoked:
                    continue
                for blocking_name, sig in _resolve_direct_blocking_sinks(
                    arg_cands, index, extra_blocking, safe_calls
                ):
                    found.append((callee_fn, param_name, blocking_name, sig))
        return found

    # Precompute sync functions that directly invoke a higher-order blocking call and reverse edges.
    direct_ho_sync_fns: set[str] = set()
    sync_reverse_edges: dict[str, set[str]] = {}
    for sync_fn in index.functions.values():
        if sync_fn.is_async:
            continue
        for call in sync_fn.calls:
            if is_offload_call_site(call, extra_offloads):
                continue
            if _call_ho_sinks(call):
                direct_ho_sync_fns.add(sync_fn.qualname)
            for next_fn in _resolve_cands_to_fns(call.resolved_candidates, index):
                if not next_fn.is_async:
                    sync_reverse_edges.setdefault(next_fn.qualname, set()).add(sync_fn.qualname)

    dist_to_ho_sink: dict[str, int] = dict.fromkeys(direct_ho_sync_fns, 1)
    rev_q: deque[str] = deque(direct_ho_sync_fns)
    while rev_q:
        target_qual = rev_q.popleft()
        cur_dist = dist_to_ho_sink[target_qual]
        if cur_dist >= max_depth:
            continue
        next_dist = cur_dist + 1
        for caller_qual in sync_reverse_edges.get(target_qual, ()):
            if caller_qual not in dist_to_ho_sink:
                dist_to_ho_sink[caller_qual] = next_dist
                rev_q.append(caller_qual)

    hits: list[HigherOrderBlockingHit] = []
    for async_fn in index.functions.values():
        if not async_fn.is_async:
            continue
        if async_rel_filter is not None and async_fn.rel_posix not in async_rel_filter:
            continue

        for entry_call in async_fn.calls:
            if is_offload_call_site(entry_call, extra_offloads):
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

            seen_terms: set[tuple[str, int, int, str]] = set()

            # 1. Direct call from `async def` to higher-order wrapper (`sync_retry(requests.post)`).
            for wrapper_fn, param_name, blocking_name, sig in _call_ho_sinks(entry_call):
                tkey = (wrapper_fn.rel_posix, entry_call.line, entry_call.col, blocking_name)
                if tkey in seen_terms:
                    continue
                seen_terms.add(tkey)
                tail_hops = _trace_forwarding_chain(
                    wrapper_fn, param_name, blocking_name, index, invoked_params
                )
                hits.append(
                    HigherOrderBlockingHit(
                        async_fn=async_fn,
                        entry_call=entry_call,
                        blocking_name=blocking_name,
                        signature=sig,
                        wrapper_fn=wrapper_fn,
                        param_name=param_name,
                        chain=(entry_hop, *tail_hops),
                    )
                )

            # 2. Transitive sync helper calling a higher-order wrapper (`do_work() -> retry(...)`).
            if not dist_to_ho_sink or max_depth <= 1:
                continue
            visited: set[str] = {async_fn.qualname}
            bfs: deque[tuple[FunctionInfo, tuple[CallHop, ...], int]] = deque()
            for target in _resolve_cands_to_fns(entry_call.resolved_candidates, index):
                if (
                    not target.is_async
                    and target.qualname in dist_to_ho_sink
                    and target.qualname not in visited
                ):
                    visited.add(target.qualname)
                    bfs.append((target, (entry_hop,), 1))

            while bfs:
                cur_fn, hops, depth = bfs.popleft()
                for call in cur_fn.calls:
                    if is_offload_call_site(call, extra_offloads):
                        continue
                    for wrapper_fn, param_name, blocking_name, sig in _call_ho_sinks(call):
                        tkey = (cur_fn.rel_posix, call.line, call.col, blocking_name)
                        if tkey in seen_terms:
                            continue
                        seen_terms.add(tkey)
                        mid_hop = CallHop(
                            symbol=cur_fn.qualname,
                            kind="sync",
                            location=Location(
                                file=cur_fn.file,
                                line=call.line,
                                col=call.col,
                                end_line=call.end_line,
                                end_col=call.end_col,
                            ),
                            expression=call.expression,
                        )
                        tail_hops = _trace_forwarding_chain(
                            wrapper_fn, param_name, blocking_name, index, invoked_params
                        )
                        hits.append(
                            HigherOrderBlockingHit(
                                async_fn=async_fn,
                                entry_call=entry_call,
                                blocking_name=blocking_name,
                                signature=sig,
                                wrapper_fn=wrapper_fn,
                                param_name=param_name,
                                chain=(*hops, mid_hop, *tail_hops),
                            )
                        )
                    if depth < max_depth:
                        for next_fn in _resolve_cands_to_fns(call.resolved_candidates, index):
                            if not next_fn.is_async and next_fn.qualname not in visited:
                                req = dist_to_ho_sink.get(next_fn.qualname)
                                if req is not None and depth + req <= max_depth:
                                    visited.add(next_fn.qualname)
                                    next_hop = CallHop(
                                        symbol=cur_fn.qualname,
                                        kind="sync",
                                        location=Location(
                                            file=cur_fn.file,
                                            line=call.line,
                                            col=call.col,
                                            end_line=call.end_line,
                                            end_col=call.end_col,
                                        ),
                                        expression=call.expression,
                                    )
                                    bfs.append((next_fn, (*hops, next_hop), depth + 1))

    return hits
