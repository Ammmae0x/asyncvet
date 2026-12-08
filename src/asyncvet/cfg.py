"""Intra-procedural Control-Flow Graph (CFG) and bounded dataflow engine."""

from __future__ import annotations

import ast
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TypeVar

TState = TypeVar("TState")

_NESTED_SCOPE_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


@dataclass(slots=True)
class BasicBlock:
    """Single basic block inside a function control-flow graph."""

    block_id: int
    label: str = ""
    stmts: list[ast.stmt] = field(default_factory=list)
    events: list[tuple[str, ast.AST]] = field(default_factory=list)
    preds: list[int] = field(default_factory=list)
    succs: list[int] = field(default_factory=list)
    is_exit: bool = False


@dataclass(slots=True)
class ControlFlowGraph:
    """Control-flow graph for a single `ast.FunctionDef` or `ast.AsyncFunctionDef`."""

    entry_id: int
    exit_id: int
    blocks: dict[int, BasicBlock]
    loop_headers: dict[int, tuple[ast.For | ast.AsyncFor | ast.While, int]] = field(
        default_factory=dict
    )
    loop_back_edges: list[tuple[int, int]] = field(default_factory=list)
    exc_edges: set[tuple[int, int]] = field(default_factory=set)


@dataclass(slots=True)
class _LoopTarget:
    header_id: int
    break_id: int
    with_depth: int


@dataclass(slots=True)
class _TryFrame:
    handler_entry_ids: list[int]
    with_depth: int
    loop_depth: int = 0
    finally_entry_id: int | None = None
    finally_in_progress: bool = False
    early_exit_targets: list[int] = field(default_factory=list)


class _CfgBuilder:
    def __init__(self) -> None:
        self.blocks: dict[int, BasicBlock] = {}
        self._next_id = 0
        self.entry_id = self._new_block("entry")
        self.exit_id = self._new_block("exit", is_exit=True)
        self.loop_headers: dict[int, tuple[ast.For | ast.AsyncFor | ast.While, int]] = {}
        self.loop_back_edges: list[tuple[int, int]] = []
        self.exc_edges: set[tuple[int, int]] = set()
        self._loops: list[_LoopTarget] = []
        self._withs: list[ast.With | ast.AsyncWith] = []
        self._tries: list[_TryFrame] = []

    def _new_block(self, label: str = "", *, is_exit: bool = False) -> int:
        bid = self._next_id
        self._next_id += 1
        self.blocks[bid] = BasicBlock(block_id=bid, label=label, is_exit=is_exit)
        return bid

    def _connect(self, src: int, dst: int) -> None:
        src_blk = self.blocks[src]
        dst_blk = self.blocks[dst]
        if dst not in src_blk.succs:
            src_blk.succs.append(dst)
        if src not in dst_blk.preds:
            dst_blk.preds.append(src)

    def _unwind_withs_then_jump(
        self,
        cur: int,
        keep_depth: int,
        dst: int,
        *,
        min_try_depth: int = 0,
    ) -> None:
        # Check innermost active enclosing Try frame that has a `finally` block.
        for try_idx in range(len(self._tries) - 1, min_try_depth - 1, -1):
            frame = self._tries[try_idx]
            if frame.finally_entry_id is not None and not frame.finally_in_progress:
                target_block = frame.finally_entry_id
                if dst not in frame.early_exit_targets:
                    frame.early_exit_targets.append(dst)
                # Unwind any `with` blocks entered inside this `try` first.
                to_exit = self._withs[max(keep_depth, frame.with_depth) :]
                if not to_exit:
                    self._connect(cur, target_block)
                    return
                cleanup = self._new_block("with_unwind")
                blk = self.blocks[cleanup]
                for wnode in reversed(to_exit):
                    blk.events.append(("with_exit", wnode))
                self._connect(cur, cleanup)
                self._connect(cleanup, target_block)
                return

        to_exit = self._withs[keep_depth:]
        if not to_exit:
            self._connect(cur, dst)
            return
        cleanup = self._new_block("with_unwind")
        blk = self.blocks[cleanup]
        for wnode in reversed(to_exit):
            blk.events.append(("with_exit", wnode))
        self._connect(cur, cleanup)
        self._connect(cleanup, dst)

    def _link_exception_edges(self, blk_id: int) -> None:
        for frame in reversed(self._tries):
            for h_id in frame.handler_entry_ids:
                self._connect(blk_id, h_id)
                self.exc_edges.add((blk_id, h_id))

    def build(self, body: Sequence[ast.stmt]) -> ControlFlowGraph:
        tail = self._build_stmts(body, self.entry_id)
        if tail is not None:
            self._connect(tail, self.exit_id)
        return ControlFlowGraph(
            entry_id=self.entry_id,
            exit_id=self.exit_id,
            blocks=self.blocks,
            loop_headers=self.loop_headers,
            loop_back_edges=self.loop_back_edges,
            exc_edges=self.exc_edges,
        )

    def _build_stmts(self, stmts: Sequence[ast.stmt], cur: int | None) -> int | None:
        for stmt in stmts:
            if cur is None:
                # Unreachable statement placed in an isolated dead block for inspection.
                dead = self._new_block("unreachable")
                self.blocks[dead].stmts.append(stmt)
                self.blocks[dead].events.append(("stmt", stmt))
                cur = dead
                if isinstance(stmt, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
                    cur = None
                continue
            cur = self._build_stmt(stmt, cur)
        return cur

    def _build_stmt(self, stmt: ast.stmt, cur: int) -> int | None:
        if isinstance(stmt, _NESTED_SCOPE_TYPES):
            self.blocks[cur].stmts.append(stmt)
            self.blocks[cur].events.append(("stmt", stmt))
            return cur

        if isinstance(stmt, ast.Return):
            self.blocks[cur].stmts.append(stmt)
            self.blocks[cur].events.append(("stmt", stmt))
            self._unwind_withs_then_jump(cur, 0, self.exit_id)
            return None

        if isinstance(stmt, ast.Raise):
            self.blocks[cur].stmts.append(stmt)
            self.blocks[cur].events.append(("stmt", stmt))
            if self._tries:
                self._link_exception_edges(cur)
            else:
                self._unwind_withs_then_jump(cur, 0, self.exit_id)
            return None

        if isinstance(stmt, ast.Break):
            self.blocks[cur].stmts.append(stmt)
            self.blocks[cur].events.append(("stmt", stmt))
            if self._loops:
                loop = self._loops[-1]
                min_try = 0
                for idx in range(len(self._tries) - 1, -1, -1):
                    if self._tries[idx].loop_depth < len(self._loops):
                        min_try = idx + 1
                        break
                self._unwind_withs_then_jump(
                    cur, loop.with_depth, loop.break_id, min_try_depth=min_try
                )
            return None

        if isinstance(stmt, ast.Continue):
            self.blocks[cur].stmts.append(stmt)
            self.blocks[cur].events.append(("stmt", stmt))
            if self._loops:
                loop = self._loops[-1]
                min_try = 0
                for idx in range(len(self._tries) - 1, -1, -1):
                    if self._tries[idx].loop_depth < len(self._loops):
                        min_try = idx + 1
                        break
                self._unwind_withs_then_jump(
                    cur, loop.with_depth, loop.header_id, min_try_depth=min_try
                )
                self.loop_back_edges.append((cur, loop.header_id))
            return None

        if isinstance(stmt, ast.If):
            join = self._new_block("if_join")
            cur_blk: int | None = cur
            cur_if: ast.If = stmt
            while cur_blk is not None:
                self.blocks[cur_blk].events.append(("if_test", cur_if.test))
                then_entry = self._new_block("if_then")
                self._connect(cur_blk, then_entry)
                then_tail = self._build_stmts(cur_if.body, then_entry)
                if then_tail is not None:
                    self._connect(then_tail, join)

                if len(cur_if.orelse) == 1 and isinstance(cur_if.orelse[0], ast.If):
                    else_entry = self._new_block("if_else")
                    self._connect(cur_blk, else_entry)
                    cur_blk = else_entry
                    cur_if = cur_if.orelse[0]
                    continue

                if cur_if.orelse:
                    else_entry = self._new_block("if_else")
                    self._connect(cur_blk, else_entry)
                    else_tail = self._build_stmts(cur_if.orelse, else_entry)
                    if else_tail is not None:
                        self._connect(else_tail, join)
                else:
                    self._connect(cur_blk, join)
                break

            if not self.blocks[join].preds:
                return None
            return join

        if isinstance(stmt, ast.Match):
            self.blocks[cur].events.append(("match_subject", stmt.subject))
            join = self._new_block("match_join")
            exhaustive = False
            for case in stmt.cases:
                case_entry = self._new_block("match_case")
                self._connect(cur, case_entry)
                if case.guard is not None:
                    self.blocks[case_entry].events.append(("match_guard", case.guard))
                case_tail = self._build_stmts(case.body, case_entry)
                if case_tail is not None:
                    self._connect(case_tail, join)
                if case.guard is None and _is_irrefutable_pattern(case.pattern):
                    exhaustive = True
                    break
            if not exhaustive:
                self._connect(cur, join)
            if not self.blocks[join].preds:
                return None
            return join

        if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
            header = self._new_block("loop_header")
            self._connect(cur, header)
            self.blocks[header].events.append(("loop_head", stmt))

            after_loop = self._new_block("loop_after")
            self.loop_headers[header] = (stmt, after_loop)

            body_entry = self._new_block("loop_body")
            self._connect(header, body_entry)

            self._loops.append(
                _LoopTarget(header_id=header, break_id=after_loop, with_depth=len(self._withs))
            )
            body_tail = self._build_stmts(stmt.body, body_entry)
            self._loops.pop()

            if body_tail is not None:
                self._connect(body_tail, header)
                self.loop_back_edges.append((body_tail, header))

            always_true = isinstance(stmt, ast.While) and _is_constant_truthy(stmt.test)
            if not always_true:
                if stmt.orelse:
                    else_entry = self._new_block("loop_else")
                    self._connect(header, else_entry)
                    else_tail = self._build_stmts(stmt.orelse, else_entry)
                    if else_tail is not None:
                        self._connect(else_tail, after_loop)
                else:
                    self._connect(header, after_loop)

            if not self.blocks[after_loop].preds:
                return None
            return after_loop

        if isinstance(stmt, (ast.With, ast.AsyncWith)):
            enter_id = self._new_block("with_enter")
            self._connect(cur, enter_id)
            self.blocks[enter_id].events.append(("with_enter", stmt))
            self._withs.append(stmt)
            body_tail = self._build_stmts(stmt.body, enter_id)
            self._withs.pop()
            if body_tail is None:
                return None
            exit_id = self._new_block("with_exit")
            self._connect(body_tail, exit_id)
            self.blocks[exit_id].events.append(("with_exit", stmt))
            return exit_id

        if isinstance(stmt, (ast.Try, ast.TryStar)):
            self.blocks[cur].events.append(("try_enter", stmt))
            handler_entries: list[int] = []
            for handler in stmt.handlers:
                h_id = self._new_block("except_handler")
                handler_entries.append(h_id)
                if handler.type is not None:
                    self.blocks[h_id].events.append(("except_type", handler.type))

            fin_entry: int | None = self._new_block("finally_entry") if stmt.finalbody else None
            frame = _TryFrame(
                handler_entry_ids=handler_entries,
                with_depth=len(self._withs),
                loop_depth=len(self._loops),
                finally_entry_id=fin_entry,
            )
            self._tries.append(frame)
            try_entry = self._new_block("try_body")
            self._connect(cur, try_entry)
            self._link_exception_edges(try_entry)
            try_tail = self._build_stmts(stmt.body, try_entry)
            if try_tail is not None:
                self._link_exception_edges(try_tail)

            # Stop diverting body exceptions into handlers before building orelse/handlers,
            # keeping the active frame so early returns inside them still unwind finally.
            saved_handlers = frame.handler_entry_ids
            frame.handler_entry_ids = []
            normal_exits: list[int] = []
            if try_tail is not None:
                if stmt.orelse:
                    else_entry = self._new_block("try_else")
                    self._connect(try_tail, else_entry)
                    else_tail = self._build_stmts(stmt.orelse, else_entry)
                    if else_tail is not None:
                        normal_exits.append(else_tail)
                else:
                    normal_exits.append(try_tail)

            for h_id, handler in zip(saved_handlers, stmt.handlers, strict=True):
                h_tail = self._build_stmts(handler.body, h_id)
                if h_tail is not None:
                    normal_exits.append(h_tail)
            self._tries.pop()

            if fin_entry is not None:
                self.blocks[fin_entry].events.append(("finally_enter", stmt))
                for ex in normal_exits:
                    self._connect(ex, fin_entry)
                if not normal_exits and not self.blocks[fin_entry].preds:
                    # Exception unwind / unhandled exit still reaches finally.
                    self._connect(try_entry, fin_entry)
                frame.finally_in_progress = True
                fin_tail = self._build_stmts(stmt.finalbody, fin_entry)
                frame.finally_in_progress = False
                if fin_tail is not None:
                    for early_dst in frame.early_exit_targets:
                        self._unwind_withs_then_jump(fin_tail, frame.with_depth, early_dst)
                if not normal_exits or fin_tail is None:
                    return None
                return fin_tail

            if not normal_exits:
                return None
            join = self._new_block("try_join")
            for ex in normal_exits:
                self._connect(ex, join)
            return join

        self.blocks[cur].stmts.append(stmt)
        self.blocks[cur].events.append(("stmt", stmt))
        if self._tries and _stmt_may_raise(stmt):
            self._link_exception_edges(cur)
        return cur


def _is_constant_truthy(expr: ast.AST) -> bool:
    return isinstance(expr, ast.Constant) and bool(expr.value)


def _is_irrefutable_pattern(pattern: ast.pattern) -> bool:
    if isinstance(pattern, ast.MatchAs):
        return pattern.pattern is None
    if isinstance(pattern, ast.MatchOr):
        return any(_is_irrefutable_pattern(p) for p in pattern.patterns)
    return False


def _stmt_may_raise(stmt: ast.stmt) -> bool:
    return not isinstance(stmt, ast.Pass)


def build_cfg(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> ControlFlowGraph:
    """Construct a basic-block control-flow graph for *fn_node*."""
    return _CfgBuilder().build(fn_node.body)


def reachable_blocks(cfg: ControlFlowGraph, start_id: int | None = None) -> set[int]:
    """Return block IDs reachable from *start_id* (defaults to `cfg.entry_id`)."""
    start = cfg.entry_id if start_id is None else start_id
    visited: set[int] = set()
    queue: deque[int] = deque([start])
    while queue:
        bid = queue.popleft()
        if bid in visited or bid not in cfg.blocks:
            continue
        visited.add(bid)
        for succ in cfg.blocks[bid].succs:
            if succ not in visited:
                queue.append(succ)
    return visited


def detect_back_edges(cfg: ControlFlowGraph) -> list[tuple[int, int]]:
    """Return `(src_block, dst_header)` cycle back-edges via DFS + loop headers."""
    seen: set[tuple[int, int]] = set()
    ordered: list[tuple[int, int]] = []
    for edge in cfg.loop_back_edges:
        if edge not in seen:
            seen.add(edge)
            ordered.append(edge)

    state: dict[int, int] = {}  # 1 = visiting, 2 = done
    stack: list[tuple[int, int]] = [(cfg.entry_id, 0)]
    state[cfg.entry_id] = 1
    while stack:
        bid, idx = stack[-1]
        succs = cfg.blocks[bid].succs
        if idx < len(succs):
            stack[-1] = (bid, idx + 1)
            nxt = succs[idx]
            nxt_state = state.get(nxt, 0)
            if nxt_state == 0:
                state[nxt] = 1
                stack.append((nxt, 0))
            elif nxt_state == 1 and (bid, nxt) not in seen:
                seen.add((bid, nxt))
                ordered.append((bid, nxt))
        else:
            state[bid] = 2
            stack.pop()
    return ordered


def all_paths_terminate(cfg: ControlFlowGraph, from_block_id: int | None = None) -> bool:
    """Return True if no reachable cycle can trap execution without reaching `cfg.exit_id`."""
    start = cfg.entry_id if from_block_id is None else from_block_id
    reach = reachable_blocks(cfg, start)
    if cfg.exit_id not in reach:
        return False

    # Backward BFS from exit_id determines nodes that CAN reach exit_id.
    can_exit: set[int] = {cfg.exit_id}
    rev_q: deque[int] = deque([cfg.exit_id])
    while rev_q:
        bid = rev_q.popleft()
        for pred in cfg.blocks[bid].preds:
            if pred in reach and pred not in can_exit:
                can_exit.add(pred)
                rev_q.append(pred)

    # Compute reachability ignoring exit_id to detect trap cycles that bypass normal termination.
    back_targets = {dst for _src, dst in detect_back_edges(cfg)}
    for bid in reach:
        if bid in back_targets:
            # Check if every node inside the cycle fails to reach exit_id on at least one branch.
            if bid not in can_exit:
                return False
            header_info = cfg.loop_headers.get(bid)
            if (
                header_info is not None
                and isinstance(header_info[0], ast.While)
                and _is_constant_truthy(header_info[0].test)
            ):
                _stmt, after_loop = header_info
                # If no path from header reaches after_loop or exit_id directly:
                if after_loop not in can_exit and cfg.exit_id not in (
                    _reachable_without_loop_back(cfg, bid)
                ):
                    return False
    return True


def _reachable_without_loop_back(cfg: ControlFlowGraph, header_id: int) -> set[int]:
    back_sources = {src for src, dst in detect_back_edges(cfg) if dst == header_id}
    visited: set[int] = set()
    q: deque[int] = deque([header_id])
    while q:
        bid = q.popleft()
        if bid in visited:
            continue
        visited.add(bid)
        for succ in cfg.blocks[bid].succs:
            if succ == header_id and bid in back_sources:
                continue
            if succ not in visited:
                q.append(succ)
    return visited


def solve_forward_dataflow(
    cfg: ControlFlowGraph,
    *,
    initial: TState,
    meet: Callable[[list[TState]], TState],
    transfer: Callable[[int, TState], TState],
    max_iterations: int = 256,
) -> tuple[dict[int, TState], dict[int, TState]]:
    """Bounded forward worklist dataflow solver returning `(in_states, out_states)`."""
    reach = reachable_blocks(cfg)
    in_states: dict[int, TState] = {}
    out_states: dict[int, TState] = {}
    worklist: deque[int] = deque(sorted(reach))
    in_queue: set[int] = set(reach)
    iters = 0
    budget = max(max_iterations, len(reach) * 8)

    while worklist and iters < budget:
        iters += 1
        bid = worklist.popleft()
        in_queue.discard(bid)
        if bid == cfg.entry_id:
            in_val = initial
        else:
            pred_vals = [out_states[p] for p in cfg.blocks[bid].preds if p in out_states]
            in_val = meet(pred_vals) if pred_vals else initial

        out_val = transfer(bid, in_val)
        changed = (
            bid not in out_states or out_states[bid] != out_val or in_states.get(bid) != in_val
        )
        in_states[bid] = in_val
        out_states[bid] = out_val

        if changed:
            for succ in cfg.blocks[bid].succs:
                if succ in reach and succ not in in_queue:
                    worklist.append(succ)
                    in_queue.add(succ)

    return in_states, out_states


def solve_backward_dataflow(
    cfg: ControlFlowGraph,
    *,
    initial: TState,
    meet: Callable[[list[TState]], TState],
    transfer: Callable[[int, TState], TState],
    max_iterations: int = 256,
) -> tuple[dict[int, TState], dict[int, TState]]:
    """Bounded backward worklist dataflow solver returning `(in_states, out_states)`."""
    reach = reachable_blocks(cfg)
    in_states: dict[int, TState] = {}
    out_states: dict[int, TState] = {}
    worklist: deque[int] = deque(sorted(reach, reverse=True))
    in_queue: set[int] = set(reach)
    iters = 0
    budget = max(max_iterations, len(reach) * 8)

    while worklist and iters < budget:
        iters += 1
        bid = worklist.popleft()
        in_queue.discard(bid)
        if bid == cfg.exit_id:
            out_val = initial
        else:
            succ_vals = [in_states[s] for s in cfg.blocks[bid].succs if s in in_states]
            out_val = meet(succ_vals) if succ_vals else initial

        in_val = transfer(bid, out_val)
        changed = bid not in in_states or in_states[bid] != in_val or out_states.get(bid) != out_val
        out_states[bid] = out_val
        in_states[bid] = in_val

        if changed:
            for pred in cfg.blocks[bid].preds:
                if pred in reach and pred not in in_queue:
                    worklist.append(pred)
                    in_queue.add(pred)

    return in_states, out_states
