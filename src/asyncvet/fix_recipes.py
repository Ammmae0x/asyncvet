"""Extensible surgical auto-fix recipe pack with SAFE vs UNSAFE classification."""

from __future__ import annotations

import ast
import io
import tokenize
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from asyncvet.config import LineSuppressions, parse_inline_suppressions
from asyncvet.fixer import (
    TextEdit,
    _detect_newline,
    _find_asyncio_import_offset,
    _has_plain_asyncio_import,
    _local_bound_names_in_fn,
    _module_shadows_name,
    _node_span,
    _quick_imports,
    _split_source_lines,
    apply_text_edits,
)
from asyncvet.indexer import expr_to_dotted
from asyncvet.models import Diagnostic
from asyncvet.signatures import ASYNC_RESOURCE_CONSTRUCTORS

RECIPE_AV001_TO_THREAD = "av001-to-thread"
RECIPE_AV017_ASYNC_WITH = "av017-async-with"
RECIPE_AV019_ACLOSING = "av019-aclosing"

_IMPORT_ASYNCIO = "import asyncio"
_IMPORT_ACLOSING = "from contextlib import aclosing"

_READONLY_INSPECT_CALLS: frozenset[str] = frozenset(
    {"print", "repr", "str", "type", "id", "len", "isinstance", "issubclass", "bool"}
)
_CLOSE_OR_CM_METHODS: frozenset[str] = frozenset(
    {
        "close",
        "aclose",
        "terminate",
        "shutdown",
        "release",
        "__aenter__",
        "__aexit__",
        "__enter__",
        "__exit__",
    }
)
_MANUAL_STEP_METHODS: frozenset[str] = frozenset({"__anext__", "asend"})
_FSTRING_MIDDLE_TOK: int = getattr(tokenize, "FSTRING_MIDDLE", -1)

__all__ = [
    "RECIPE_AV001_TO_THREAD",
    "RECIPE_AV017_ASYNC_WITH",
    "RECIPE_AV019_ACLOSING",
    "FixSafety",
    "RecipeEdit",
    "apply_recipes",
    "build_import_edits",
    "collect_recipe_edits",
]


class FixSafety(StrEnum):
    """Safety classification for an auto-fix recipe (mirrors `ruff --unsafe-fixes`)."""

    SAFE = "safe"
    UNSAFE = "unsafe"


@dataclass(frozen=True, slots=True)
class RecipeEdit:
    """One surgical auto-fix edit annotated with safety level and required imports."""

    edit: TextEdit
    safety: FixSafety
    recipe_id: str
    required_imports: tuple[str, ...] = ()


def _line_ending(line: str) -> str:
    if line.endswith("\r\n"):
        return "\r\n"
    if line.endswith("\n"):
        return "\n"
    if line.endswith("\r"):
        return "\r"
    return ""


def _scan_tricky_lines(source: str, line_strs: list[str]) -> tuple[set[int], set[int]]:
    """Return `(multiline_string_lines, backslash_continuation_lines)` as 1-based line sets."""
    multiline_string_lines: set[int] = set()
    comment_lines: set[int] = set()
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.COMMENT:
                comment_lines.add(tok.start[0])
            elif tok.type in (tokenize.STRING, _FSTRING_MIDDLE_TOK) and tok.start[0] != tok.end[0]:
                multiline_string_lines.update(range(tok.start[0], tok.end[0] + 1))
    except (tokenize.TokenError, IndentationError):
        # Conservative fallback: treat all lines as unsafe for block re-indentation.
        all_lines = set(range(1, len(line_strs) + 1))
        return all_lines, all_lines

    backslash_lines: set[int] = set()
    for idx, line in enumerate(line_strs, start=1):
        if idx in comment_lines or idx in multiline_string_lines:
            continue
        if line.rstrip("\r\n").endswith("\\"):
            backslash_lines.add(idx)

    return multiline_string_lines, backslash_lines


def _bound_names_in_sync_fn(fn_node: ast.FunctionDef) -> set[str]:
    names: set[str] = {
        a.arg for a in (*fn_node.args.posonlyargs, *fn_node.args.args, *fn_node.args.kwonlyargs)
    }
    if fn_node.args.vararg:
        names.add(fn_node.args.vararg.arg)
    if fn_node.args.kwarg:
        names.add(fn_node.args.kwarg.arg)

    stack: list[ast.AST] = list(fn_node.body)
    while stack:
        cur = stack.pop()
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(cur.name)
            continue
        if isinstance(cur, ast.Name) and isinstance(cur.ctx, (ast.Store, ast.Del)):
            names.add(cur.id)
        elif isinstance(cur, (ast.Import, ast.ImportFrom)):
            for alias in cur.names:
                names.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(cur, ast.ExceptHandler) and cur.name:
            names.add(cur.name)
        elif isinstance(cur, (ast.Global, ast.Nonlocal)):
            names.update(cur.names)
        for child in ast.iter_child_nodes(cur):
            stack.append(child)
    return names


def _iter_async_functions(tree: ast.Module) -> list[tuple[ast.AsyncFunctionDef, frozenset[str]]]:
    """Return each `AsyncFunctionDef` paired with names bound in enclosing functions."""
    found: list[tuple[ast.AsyncFunctionDef, frozenset[str]]] = []

    def _visit(node: ast.AST, enclosing_bounds: frozenset[str]) -> None:
        if isinstance(node, ast.AsyncFunctionDef):
            found.append((node, enclosing_bounds))
            inner_bounds = enclosing_bounds | _local_bound_names_in_fn(node)
            for body_stmt in node.body:
                _visit(body_stmt, inner_bounds)
            return
        if isinstance(node, ast.FunctionDef):
            inner_bounds = enclosing_bounds | _bound_names_in_sync_fn(node)
            for body_stmt in node.body:
                _visit(body_stmt, inner_bounds)
            return
        for child in ast.iter_child_nodes(node):
            _visit(child, enclosing_bounds)

    for stmt in tree.body:
        _visit(stmt, frozenset())
    return found


def _is_name_shadowed_at_module(
    tree: ast.Module,
    name: str,
    *,
    allowed_import: tuple[str | None, str] | None = None,
) -> bool:
    """Return True if *name* is shadowed at module scope by any binding or foreign import."""
    if _module_shadows_name(tree, name):
        return True

    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            for tgt in stmt.targets:
                for sub in ast.walk(tgt):
                    if (
                        isinstance(sub, ast.Name)
                        and isinstance(sub.ctx, ast.Store)
                        and sub.id == name
                    ):
                        return True
        elif isinstance(stmt, ast.Import):
            for alias in stmt.names:
                bound = alias.asname or alias.name.split(".")[0]
                if bound != name:
                    continue
                if allowed_import == (None, name) and alias.name == name and alias.asname is None:
                    continue
                return True
        elif isinstance(stmt, ast.ImportFrom):
            for alias in stmt.names:
                bound = alias.asname or alias.name
                if bound != name:
                    continue
                if (
                    allowed_import is not None
                    and stmt.level == 0
                    and stmt.module == allowed_import[0]
                    and alias.name == allowed_import[1]
                    and alias.asname is None
                ):
                    continue
                return True
    return False


def _has_plain_import(tree: ast.Module, module: str) -> bool:
    if module == "asyncio":
        return _has_plain_asyncio_import(tree)
    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.name == module and alias.asname is None:
                    return True
    return False


def _has_from_import(tree: ast.Module, module: str, name: str) -> bool:
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and stmt.level == 0 and stmt.module == module:
            for alias in stmt.names:
                if alias.name == name and alias.asname is None:
                    return True
    return False


def _is_import_present(tree: ast.Module, import_stmt: str) -> bool:
    try:
        parsed = ast.parse(import_stmt)
    except SyntaxError:
        return False
    if len(parsed.body) != 1:
        return False
    node = parsed.body[0]
    if isinstance(node, ast.Import) and len(node.names) == 1:
        alias = node.names[0]
        if alias.asname is None:
            return _has_plain_import(tree, alias.name)
    if (
        isinstance(node, ast.ImportFrom)
        and node.level == 0
        and node.module is not None
        and len(node.names) == 1
    ):
        alias = node.names[0]
        if alias.asname is None:
            return _has_from_import(tree, node.module, alias.name)
    return False


def _rule_id_for_import(import_stmt: str) -> str:
    if import_stmt == _IMPORT_ASYNCIO:
        return "AV001"
    if import_stmt == _IMPORT_ACLOSING:
        return "AV019"
    return "FIX"


def build_import_edits(
    source: str,
    tree: ast.Module,
    required_imports: Sequence[str],
    *,
    line_starts: list[int],
    line_strs: list[str],
) -> list[TextEdit]:
    """Build zero-length import insertion edits after docstring/`__future__`/shebang+encoding.

    Skips imports already present in *tree* and preserves the file's CRLF/LF newline convention.
    """
    needed: list[str] = []
    seen: set[str] = set()
    for raw in required_imports:
        stmt = raw.strip()
        if not stmt or stmt in seen:
            continue
        seen.add(stmt)
        if _is_import_present(tree, stmt):
            continue
        needed.append(stmt)

    if not needed:
        return []

    needed.sort(key=lambda s: (0 if s.startswith("import ") else 1, s))
    ins_offset, _ = _find_asyncio_import_offset(source, tree, line_starts, line_strs)
    nl = _detect_newline(source)
    needs_leading_nl = (
        ins_offset == len(source) and bool(source) and not source.endswith(("\n", "\r"))
    )

    edits: list[TextEdit] = []
    for idx, stmt in enumerate(needed):
        prefix = nl if (idx == 0 and needs_leading_nl) else ""
        edits.append(
            TextEdit(
                start=ins_offset,
                end=ins_offset,
                replacement=f"{prefix}{stmt}{nl}",
                rule_id=_rule_id_for_import(stmt),
                description=f"Add `{stmt}` for asyncvet fix recipe",
            )
        )
    return edits


def _filter_file_diagnostics(
    file_path: Path,
    diagnostics: Sequence[Diagnostic],
) -> list[Diagnostic]:
    """Scope *diagnostics* to *file_path* only when multiple distinct files are present."""
    if not diagnostics:
        return []
    distinct_files = {d.location.file for d in diagnostics}
    if len(distinct_files) <= 1 or file_path == Path("<memory>"):
        return list(diagnostics)
    resolved_target = file_path.resolve()
    return [
        d
        for d in diagnostics
        if d.location.file == file_path or d.location.file.resolve() == resolved_target
    ]


def _walk_av001_calls(fn_node: ast.AsyncFunctionDef) -> list[tuple[ast.Call, ast.AST | None]]:
    """Collect `(call, parent)` in *fn_node*'s direct async scope, skipping nested/comp scopes."""
    calls: list[tuple[ast.Call, ast.AST | None]] = []
    stack: list[tuple[ast.AST, ast.AST | None]] = [(st, fn_node) for st in reversed(fn_node.body)]
    while stack:
        cur, parent = stack.pop()
        if isinstance(
            cur,
            (
                ast.FunctionDef,
                ast.AsyncFunctionDef,
                ast.ClassDef,
                ast.Lambda,
                ast.ListComp,
                ast.SetComp,
                ast.DictComp,
                ast.GeneratorExp,
            ),
        ):
            continue
        if isinstance(cur, ast.Call):
            calls.append((cur, parent))
        children = list(ast.iter_child_nodes(cur))
        for child in reversed(children):
            stack.append((child, cur))
    return calls


def _needs_await_parens(call: ast.Call, parent: ast.AST | None) -> bool:
    if isinstance(parent, ast.Attribute):
        return parent.value is call
    if isinstance(parent, ast.Subscript):
        return parent.value is call
    if isinstance(parent, ast.Call):
        return parent.func is call
    return isinstance(parent, (ast.UnaryOp, ast.BinOp, ast.BoolOp, ast.Compare))


def _format_to_thread_call(
    source: str,
    line_starts: list[int],
    line_strs: list[str],
    call: ast.Call,
    parent: ast.AST | None,
) -> tuple[int, int, str, str] | None:
    c_span = _node_span(line_starts, line_strs, call)
    f_span = _node_span(line_starts, line_strs, call.func)
    if c_span is None or f_span is None:
        return None
    if c_span[0] != f_span[0] or f_span[1] >= c_span[1]:
        return None

    func_src = source[f_span[0] : f_span[1]]
    after_func = source[f_span[1] : c_span[1]]
    if not after_func.lstrip().startswith("(") or not after_func.rstrip().endswith(")"):
        return None

    open_paren = after_func.find("(")
    close_paren = after_func.rfind(")")
    if open_paren < 0 or close_paren <= open_paren:
        return None

    inner = after_func[open_paren + 1 : close_paren]
    if not call.args and not call.keywords and not inner.strip():
        expr = f"await asyncio.to_thread({func_src})"
    else:
        # Preserve syntax when a single generator expression relied on the call's parens.
        if len(call.args) == 1 and not call.keywords and isinstance(call.args[0], ast.GeneratorExp):
            arg_span = _node_span(line_starts, line_strs, call.args[0])
            if arg_span == (f_span[1] + open_paren, f_span[1] + close_paren + 1):
                inner = f"({inner})"
        if inner and inner[0] in (" ", "\t", "\n", "\r"):
            expr = f"await asyncio.to_thread({func_src},{inner})"
        else:
            expr = f"await asyncio.to_thread({func_src}, {inner})"

    if _needs_await_parens(call, parent):
        expr = f"({expr})"
    return c_span[0], c_span[1], expr, func_src


def _score_call_for_symbol(
    call: ast.Call,
    symbol: str,
    imports: dict[str, str],
) -> int:
    sym_leaf = symbol.rsplit(".", 1)[-1]
    if isinstance(call.func, ast.Name):
        raw = call.func.id
        resolved = _resolve_dotted_with_imports(raw, imports)
        if resolved == symbol or raw == symbol:
            return 3
        return 2 if raw == sym_leaf else 0
    if isinstance(call.func, ast.Attribute):
        if isinstance(call.func.value, (ast.Name, ast.Attribute)):
            raw_dotted = expr_to_dotted(call.func)
            if raw_dotted is not None:
                resolved = _resolve_dotted_with_imports(raw_dotted, imports)
                if resolved == symbol or raw_dotted == symbol:
                    return 3
        return 2 if call.func.attr == sym_leaf else 0
    return 0


def _select_av001_call_for_diag(
    candidates: Sequence[tuple[ast.Call, ast.AST | None]],
    diag: Diagnostic,
    imports: dict[str, str],
) -> tuple[ast.Call, ast.AST | None] | None:
    if not candidates:
        return None
    if diag.location.end_line is not None and diag.location.end_col is not None:
        exact = [
            pair
            for pair in candidates
            if pair[0].end_lineno == diag.location.end_line
            and pair[0].end_col_offset == diag.location.end_col
        ]
        return exact[0] if exact else None
    if len(candidates) == 1:
        return candidates[0]
    pool = list(candidates)
    if diag.symbol:
        scored = [(pair, _score_call_for_symbol(pair[0], diag.symbol, imports)) for pair in pool]
        best_score = max(score for _, score in scored)
        if best_score > 0:
            pool = [pair for pair, score in scored if score == best_score]
    pool.sort(key=lambda pair: (pair[0].end_lineno or 0, pair[0].end_col_offset or 0))
    return pool[0]


def _collect_av001_edits(
    source: str,
    tree: ast.Module,
    async_fns: Sequence[tuple[ast.AsyncFunctionDef, frozenset[str]]],
    diags: Sequence[Diagnostic],
    suppressions: LineSuppressions,
    imports: dict[str, str],
    line_starts: list[int],
    line_strs: list[str],
) -> list[RecipeEdit]:
    av001_diags: list[Diagnostic] = []
    seen_diag_keys: set[tuple[int, int, int | None, int | None, str | None]] = set()
    for diag in diags:
        if diag.rule_id != "AV001" or diag.symbol == "time.sleep":
            continue
        d_key = (
            diag.location.line,
            diag.location.col,
            diag.location.end_line,
            diag.location.end_col,
            diag.symbol,
        )
        if d_key not in seen_diag_keys:
            seen_diag_keys.add(d_key)
            av001_diags.append(diag)

    if not av001_diags:
        return []

    if _is_name_shadowed_at_module(tree, "asyncio", allowed_import=(None, "asyncio")):
        return []

    has_asyncio_import = _has_plain_asyncio_import(tree)
    req_imports: tuple[str, ...] = () if has_asyncio_import else (_IMPORT_ASYNCIO,)
    recipes: list[RecipeEdit] = []
    matched_call_ids: set[int] = set()

    for afn, enclosing_bounds in async_fns:
        local_bounds = enclosing_bounds | _local_bound_names_in_fn(afn)
        if "asyncio" in local_bounds:
            continue

        calls_by_start: dict[tuple[int, int], list[tuple[ast.Call, ast.AST | None]]] = {}
        for call, parent in _walk_av001_calls(afn):
            calls_by_start.setdefault((call.lineno, call.col_offset + 1), []).append((call, parent))

        for diag in av001_diags:
            candidates = calls_by_start.get((diag.location.line, diag.location.col))
            if not candidates:
                continue
            selected = _select_av001_call_for_diag(candidates, diag, imports)
            if selected is None:
                continue
            call, parent = selected
            if id(call) in matched_call_ids:
                continue
            if suppressions.is_suppressed(call.lineno, "AV001") or suppressions.is_suppressed(
                diag.location.line, "AV001"
            ):
                continue
            if isinstance(parent, ast.Await):
                continue

            formatted = _format_to_thread_call(source, line_starts, line_strs, call, parent)
            if formatted is None:
                continue
            matched_call_ids.add(id(call))
            start, end, replacement, func_src = formatted
            recipes.append(
                RecipeEdit(
                    edit=TextEdit(
                        start=start,
                        end=end,
                        replacement=replacement,
                        rule_id="AV001",
                        description=(
                            f"Offload blocking call `{func_src}` via `await asyncio.to_thread(...)`"
                        ),
                    ),
                    safety=FixSafety.UNSAFE,
                    recipe_id=RECIPE_AV001_TO_THREAD,
                    required_imports=req_imports,
                )
            )

    return recipes


def _iter_stmt_lists_in_fn(fn_node: ast.AsyncFunctionDef) -> list[list[ast.stmt]]:
    """Collect straight-line statement lists within *fn_node*'s own scope."""
    stmt_lists: list[list[ast.stmt]] = []

    def _visit(stmts: list[ast.stmt]) -> None:
        stmt_lists.append(stmts)
        for stmt in stmts:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While)):
                _visit(stmt.body)
                if stmt.orelse:
                    _visit(stmt.orelse)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                _visit(stmt.body)
            elif isinstance(stmt, (ast.Try, ast.TryStar)):
                _visit(stmt.body)
                for handler in stmt.handlers:
                    _visit(handler.body)
                if stmt.orelse:
                    _visit(stmt.orelse)
                if stmt.finalbody:
                    _visit(stmt.finalbody)
            elif isinstance(stmt, ast.Match):
                for case in stmt.cases:
                    _visit(case.body)

    _visit(fn_node.body)
    return stmt_lists


def _fn_param_names(fn_node: ast.AsyncFunctionDef) -> set[str]:
    names = {
        a.arg for a in (*fn_node.args.posonlyargs, *fn_node.args.args, *fn_node.args.kwonlyargs)
    }
    if fn_node.args.vararg:
        names.add(fn_node.args.vararg.arg)
    if fn_node.args.kwarg:
        names.add(fn_node.args.kwarg.arg)
    return names


def _collect_disqualified_block_vars(fn_node: ast.AsyncFunctionDef) -> set[str]:
    """Return names declared global/nonlocal, bound as params, or captured in nested scopes."""
    disqualified = _fn_param_names(fn_node)
    nested_scopes: list[ast.AST] = []
    stack: list[ast.AST] = list(fn_node.body)
    while stack:
        cur = stack.pop()
        if isinstance(
            cur,
            (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.GeneratorExp),
        ):
            nested_scopes.append(cur)
            continue
        if isinstance(cur, (ast.Global, ast.Nonlocal)):
            disqualified.update(cur.names)
        for child in ast.iter_child_nodes(cur):
            stack.append(child)

    for scope in nested_scopes:
        for sub in ast.walk(scope):
            if isinstance(sub, ast.Name):
                disqualified.add(sub.id)
    return disqualified


def _stmt_references_name(node: ast.AST, var_name: str) -> bool:
    stack: list[ast.AST] = [node]
    while stack:
        cur = stack.pop()
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(cur, ast.Name) and cur.id == var_name:
            return True
        for child in ast.iter_child_nodes(cur):
            stack.append(child)
    return False


def _name_referenced_outside_stmt_list(
    fn_node: ast.AsyncFunctionDef,
    target_stmts: list[ast.stmt],
    var_name: str,
) -> bool:
    if target_stmts is fn_node.body:
        return False
    target_ids = {id(s) for s in target_stmts}
    stack: list[ast.AST] = list(fn_node.body)
    while stack:
        cur = stack.pop()
        if id(cur) in target_ids:
            continue
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(cur, ast.Name) and cur.id == var_name:
            return True
        for child in ast.iter_child_nodes(cur):
            stack.append(child)
    return False


def _is_clean_top_level_rebind(stmt: ast.stmt, var_name: str) -> bool:
    """Return True if *stmt* unconditionally rebinds *var_name* without reading its old value."""
    if (
        isinstance(stmt, ast.Assign)
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Name)
        and stmt.targets[0].id == var_name
    ):
        return not _stmt_references_name(stmt.value, var_name)
    if (
        isinstance(stmt, ast.AnnAssign)
        and isinstance(stmt.target, ast.Name)
        and stmt.target.id == var_name
        and stmt.value is not None
    ):
        return not _stmt_references_name(stmt.value, var_name)
    return False


def _resolve_dotted_with_imports(raw: str, imports: dict[str, str]) -> str:
    parts = raw.split(".")
    head = parts[0]
    if head in imports:
        base = imports[head]
        return ".".join([base, *parts[1:]]) if len(parts) > 1 else base
    return raw


def _inspect_block_var_usage(
    stmts_slice: Sequence[ast.stmt],
    var_name: str,
    *,
    allow_anext: bool,
    imports: dict[str, str],
) -> tuple[bool, bool, list[ast.stmt]]:
    """Verify every use of *var_name* in *stmts_slice* is non-escaping and safe to wrap.

    Returns `(is_safe, has_manual_step, manual_step_stmts)`.
    """
    has_manual_step = False
    manual_step_stmts: list[ast.stmt] = []

    for stmt in stmts_slice:
        stmt_stepped = False
        parent_map: dict[int, ast.AST | None] = {id(stmt): None}
        stack: list[ast.AST] = [stmt]
        name_nodes: list[ast.Name] = []

        while stack:
            cur = stack.pop()
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(cur, ast.Name) and cur.id == var_name:
                name_nodes.append(cur)
            for child in ast.iter_child_nodes(cur):
                parent_map[id(child)] = cur
                stack.append(child)

        for node in name_nodes:
            if isinstance(node.ctx, (ast.Store, ast.Del)):
                return False, False, []

            parent = parent_map.get(id(node))
            if isinstance(parent, ast.Attribute) and parent.value is node:
                if parent.attr in _CLOSE_OR_CM_METHODS:
                    return False, False, []
                grandparent = parent_map.get(id(parent))
                if (
                    parent.attr in _MANUAL_STEP_METHODS
                    and isinstance(grandparent, ast.Call)
                    and grandparent.func is parent
                ):
                    has_manual_step = True
                    stmt_stepped = True
                continue

            if isinstance(parent, ast.Call):
                raw_callee = expr_to_dotted(parent.func) or ""
                resolved_callee = _resolve_dotted_with_imports(raw_callee, imports)
                is_anext = allow_anext and (
                    raw_callee in {"anext", "builtins.anext"} or resolved_callee == "builtins.anext"
                )
                if is_anext and parent.args and parent.args[0] is node:
                    has_manual_step = True
                    stmt_stepped = True
                    continue
                if raw_callee in _READONLY_INSPECT_CALLS:
                    continue
                return False, False, []

            if isinstance(parent, ast.AsyncFor) and parent.iter is node:
                continue
            if isinstance(parent, ast.Compare):
                continue
            if isinstance(parent, ast.UnaryOp) and isinstance(parent.op, ast.Not):
                continue
            if isinstance(parent, (ast.If, ast.While, ast.Assert)) and parent.test is node:
                continue

            # Any other usage (return/yield/assign/container/withitem/starred/etc.) may escape
            # or already manage lifecycle -> skip safely.
            return False, False, []

        if stmt_stepped:
            manual_step_stmts.append(stmt)

    return True, has_manual_step, manual_step_stmts


def _find_block_lifetime_end(
    stmts: list[ast.stmt],
    assign_idx: int,
    var_name: str,
) -> int | None:
    """Find the last statement index in *stmts* after *assign_idx* referencing *var_name*."""
    last_use_idx: int | None = None
    for idx in range(assign_idx + 1, len(stmts)):
        stmt = stmts[idx]
        if _is_clean_top_level_rebind(stmt, var_name):
            break
        if _stmt_references_name(stmt, var_name):
            last_use_idx = idx
    return last_use_idx


def _build_async_with_edit(
    source: str,
    line_starts: list[int],
    line_strs: list[str],
    assign_stmt: ast.Assign,
    last_stmt: ast.stmt,
    var_name: str,
    *,
    wrap_aclosing: bool,
    multiline_string_lines: set[int],
    backslash_lines: set[int],
    rule_id: str,
    description: str,
) -> TextEdit | None:
    stmt_span = _node_span(line_starts, line_strs, assign_stmt)
    val_span = _node_span(line_starts, line_strs, assign_stmt.value)
    last_span = _node_span(line_starts, line_strs, last_stmt)
    if stmt_span is None or val_span is None or last_span is None:
        return None

    assign_start_line = assign_stmt.lineno
    assign_end_line = assign_stmt.end_lineno
    last_start_line = last_stmt.lineno
    last_end_line = last_stmt.end_lineno
    if assign_end_line is None or last_end_line is None:
        return None

    # Skip tricky backslash/newline-after-`=` assignments and single-line semicolon statements.
    if assign_stmt.value.lineno != assign_start_line:
        return None
    if assign_end_line >= last_start_line:
        return None

    # Check indentation before assignment on its first line.
    assign_line_start = line_starts[assign_start_line - 1]
    indent = source[assign_line_start : stmt_span[0]]
    if indent.strip() != "" or "\t" in indent:
        return None

    # Check trailing content after assignment statement (allow only whitespace / `# comment`).
    assign_end_line_str = line_strs[assign_end_line - 1]
    assign_end_nl = _line_ending(assign_end_line_str)
    assign_line_body_end = (
        line_starts[assign_end_line - 1] + len(assign_end_line_str) - len(assign_end_nl)
    )
    trailing_after_assign = source[stmt_span[1] : assign_line_body_end]
    if trailing_after_assign.strip() and not trailing_after_assign.lstrip().startswith("#"):
        return None

    # Check trailing content after last statement (avoid slicing a semicolon-chained line).
    last_end_line_str = line_strs[last_end_line - 1]
    last_end_nl = _line_ending(last_end_line_str)
    last_line_body_end = line_starts[last_end_line - 1] + len(last_end_line_str) - len(last_end_nl)
    trailing_after_last = source[last_span[1] : last_line_body_end]
    if trailing_after_last.strip() and not trailing_after_last.lstrip().startswith("#"):
        return None

    # Guard against multiline triple-quoted strings (whose interior spaces are data) and `\`.
    for lnum in range(assign_start_line, last_end_line + 1):
        if lnum in backslash_lines:
            return None
    for lnum in range(assign_end_line + 1, last_end_line + 1):
        if lnum in multiline_string_lines:
            return None

    rhs_src = source[val_span[0] : val_span[1]]
    header_expr = f"aclosing({rhs_src})" if wrap_aclosing else rhs_src
    header_line = f"{indent}async with {header_expr} as {var_name}:{trailing_after_assign}"
    if assign_end_nl:
        header_line += assign_end_nl
    else:
        header_line += _detect_newline(source)

    reindented_lines: list[str] = [header_line]
    for lnum in range(assign_end_line + 1, last_end_line + 1):
        raw_line = line_strs[lnum - 1]
        cur_nl = _line_ending(raw_line)
        content = raw_line[: len(raw_line) - len(cur_nl)]
        if content.strip() == "":
            reindented_lines.append(raw_line)
        else:
            reindented_lines.append(f"    {content}{cur_nl}")

    edit_start = assign_line_start
    edit_end = line_starts[last_end_line - 1] + len(last_end_line_str)
    return TextEdit(
        start=edit_start,
        end=edit_end,
        replacement="".join(reindented_lines),
        rule_id=rule_id,
        description=description,
    )


def _collect_av019_edits(
    source: str,
    tree: ast.Module,
    async_fns: Sequence[tuple[ast.AsyncFunctionDef, frozenset[str]]],
    diags: Sequence[Diagnostic],
    suppressions: LineSuppressions,
    imports: dict[str, str],
    line_starts: list[int],
    line_strs: list[str],
    multiline_string_lines: set[int],
    backslash_lines: set[int],
) -> list[RecipeEdit]:
    av019_diags = [d for d in diags if d.rule_id == "AV019"]
    if not av019_diags:
        return []

    if _is_name_shadowed_at_module(tree, "aclosing", allowed_import=("contextlib", "aclosing")):
        return []

    has_aclosing_import = _has_from_import(tree, "contextlib", "aclosing")
    req_imports: tuple[str, ...] = () if has_aclosing_import else (_IMPORT_ACLOSING,)
    diag_lines = {d.location.line for d in av019_diags}
    recipes: list[RecipeEdit] = []
    seen_assign_ids: set[int] = set()

    for afn, enclosing_bounds in async_fns:
        local_bounds = enclosing_bounds | _local_bound_names_in_fn(afn)
        if "aclosing" in local_bounds:
            continue

        disqualified = _collect_disqualified_block_vars(afn)
        for stmts in _iter_stmt_lists_in_fn(afn):
            for assign_idx, stmt in enumerate(stmts):
                if id(stmt) in seen_assign_ids:
                    continue
                if not isinstance(stmt, ast.Assign):
                    continue
                if len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
                    continue
                if not isinstance(stmt.value, (ast.Call, ast.GeneratorExp)):
                    continue

                var_name = stmt.targets[0].id
                if var_name in disqualified:
                    continue
                if _name_referenced_outside_stmt_list(afn, stmts, var_name):
                    continue

                last_use_idx = _find_block_lifetime_end(stmts, assign_idx, var_name)
                if last_use_idx is None:
                    continue

                body_slice = stmts[assign_idx + 1 : last_use_idx + 1]
                is_safe, has_manual_step, step_stmts = _inspect_block_var_usage(
                    body_slice,
                    var_name,
                    allow_anext=True,
                    imports=imports,
                )
                if not is_safe or not has_manual_step:
                    continue

                assign_end = stmt.end_lineno or stmt.lineno
                matched_lines = [ln for ln in diag_lines if stmt.lineno <= ln <= assign_end] or [
                    ln
                    for step_s in step_stmts
                    for ln in diag_lines
                    if step_s.lineno <= ln <= (step_s.end_lineno or step_s.lineno)
                ]
                if not matched_lines:
                    continue

                if suppressions.is_suppressed(stmt.lineno, "AV019") or any(
                    suppressions.is_suppressed(ln, "AV019") for ln in matched_lines
                ):
                    continue

                text_edit = _build_async_with_edit(
                    source,
                    line_starts,
                    line_strs,
                    stmt,
                    stmts[last_use_idx],
                    var_name,
                    wrap_aclosing=True,
                    multiline_string_lines=multiline_string_lines,
                    backslash_lines=backslash_lines,
                    rule_id="AV019",
                    description=f"Wrap async generator `{var_name}` in `async with aclosing(...)`",
                )
                if text_edit is None:
                    continue

                seen_assign_ids.add(id(stmt))
                recipes.append(
                    RecipeEdit(
                        edit=text_edit,
                        safety=FixSafety.SAFE,
                        recipe_id=RECIPE_AV019_ACLOSING,
                        required_imports=req_imports,
                    )
                )

    return recipes


def _match_av017_diag(
    assign_stmt: ast.Assign,
    call_node: ast.Call,
    av017_by_loc: dict[tuple[int, int], Diagnostic],
    av017_by_line: dict[int, list[Diagnostic]],
) -> Diagnostic | None:
    call_loc = (call_node.lineno, call_node.col_offset + 1)
    if call_loc in av017_by_loc:
        return av017_by_loc[call_loc]
    assign_loc = (assign_stmt.lineno, assign_stmt.col_offset + 1)
    if assign_loc in av017_by_loc:
        return av017_by_loc[assign_loc]
    line_diags = av017_by_line.get(call_node.lineno)
    if line_diags and len(line_diags) == 1:
        return line_diags[0]
    return None


def _is_known_async_resource_call(
    call_node: ast.Call,
    diag: Diagnostic,
    imports: dict[str, str],
    local_bounds: frozenset[str],
) -> bool:
    raw = expr_to_dotted(call_node.func)
    if raw:
        head = raw.split(".", maxsplit=1)[0]
        if head in local_bounds:
            return False
        resolved = _resolve_dotted_with_imports(raw, imports)
        if resolved in ASYNC_RESOURCE_CONSTRUCTORS:
            return True
    return bool(diag.symbol and diag.symbol in ASYNC_RESOURCE_CONSTRUCTORS)


def _collect_av017_edits(
    source: str,
    async_fns: Sequence[tuple[ast.AsyncFunctionDef, frozenset[str]]],
    diags: Sequence[Diagnostic],
    suppressions: LineSuppressions,
    imports: dict[str, str],
    line_starts: list[int],
    line_strs: list[str],
    multiline_string_lines: set[int],
    backslash_lines: set[int],
) -> list[RecipeEdit]:
    av017_by_loc: dict[tuple[int, int], Diagnostic] = {}
    av017_by_line: dict[int, list[Diagnostic]] = {}
    for diag in diags:
        if diag.rule_id != "AV017":
            continue
        av017_by_loc.setdefault((diag.location.line, diag.location.col), diag)
        av017_by_line.setdefault(diag.location.line, []).append(diag)

    if not av017_by_loc:
        return []

    recipes: list[RecipeEdit] = []
    seen_assign_ids: set[int] = set()

    for afn, enclosing_bounds in async_fns:
        local_bounds = enclosing_bounds | _local_bound_names_in_fn(afn)
        disqualified = _collect_disqualified_block_vars(afn)

        for stmts in _iter_stmt_lists_in_fn(afn):
            for assign_idx, stmt in enumerate(stmts):
                if id(stmt) in seen_assign_ids:
                    continue
                if not isinstance(stmt, ast.Assign):
                    continue
                if len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
                    continue
                # Direct call ONLY: skip `await asyncpg.connect(...)` etc., which are not async CMs.
                if not isinstance(stmt.value, ast.Call):
                    continue

                matched_diag = _match_av017_diag(stmt, stmt.value, av017_by_loc, av017_by_line)
                if matched_diag is None:
                    continue
                if (
                    suppressions.is_suppressed(stmt.lineno, "AV017")
                    or suppressions.is_suppressed(stmt.value.lineno, "AV017")
                    or suppressions.is_suppressed(matched_diag.location.line, "AV017")
                ):
                    continue
                if not _is_known_async_resource_call(
                    stmt.value, matched_diag, imports, local_bounds
                ):
                    continue

                var_name = stmt.targets[0].id
                if var_name in disqualified:
                    continue
                if _name_referenced_outside_stmt_list(afn, stmts, var_name):
                    continue

                last_use_idx = _find_block_lifetime_end(stmts, assign_idx, var_name)
                if last_use_idx is None:
                    continue

                body_slice = stmts[assign_idx + 1 : last_use_idx + 1]
                is_safe, _, _ = _inspect_block_var_usage(
                    body_slice,
                    var_name,
                    allow_anext=False,
                    imports=imports,
                )
                if not is_safe:
                    continue

                text_edit = _build_async_with_edit(
                    source,
                    line_starts,
                    line_strs,
                    stmt,
                    stmts[last_use_idx],
                    var_name,
                    wrap_aclosing=False,
                    multiline_string_lines=multiline_string_lines,
                    backslash_lines=backslash_lines,
                    rule_id="AV017",
                    description=f"Manage async resource `{var_name}` with `async with`",
                )
                if text_edit is None:
                    continue

                seen_assign_ids.add(id(stmt))
                recipes.append(
                    RecipeEdit(
                        edit=text_edit,
                        safety=FixSafety.UNSAFE,
                        recipe_id=RECIPE_AV017_ASYNC_WITH,
                        required_imports=(),
                    )
                )

    return recipes


def collect_recipe_edits(
    file_path: Path,
    source: str,
    diagnostics: Sequence[Diagnostic],
    *,
    include_unsafe: bool = False,
    suppressions: LineSuppressions | None = None,
    imports: dict[str, str] | None = None,
) -> list[RecipeEdit]:
    """Collect surgical `RecipeEdit` objects for *source* and *diagnostics*.

    When *include_unsafe* is False (default), only `FixSafety.SAFE` recipes are returned.
    """
    scoped_diags = _filter_file_diagnostics(file_path, diagnostics)
    if not scoped_diags:
        return []

    try:
        tree = ast.parse(source, filename=str(file_path))
    except SyntaxError:
        return []

    line_starts, line_strs = _split_source_lines(source)
    active_suppressions = (
        suppressions if suppressions is not None else parse_inline_suppressions(source)
    )
    active_imports = imports if imports is not None else _quick_imports(tree)
    async_fns = _iter_async_functions(tree)
    if not async_fns:
        return []

    needs_block_scan = any(
        d.rule_id == "AV019" or (include_unsafe and d.rule_id == "AV017") for d in scoped_diags
    )
    multiline_string_lines: set[int] = set()
    backslash_lines: set[int] = set()
    if needs_block_scan:
        multiline_string_lines, backslash_lines = _scan_tricky_lines(source, line_strs)

    collected: list[RecipeEdit] = []
    collected.extend(
        _collect_av019_edits(
            source,
            tree,
            async_fns,
            scoped_diags,
            active_suppressions,
            active_imports,
            line_starts,
            line_strs,
            multiline_string_lines,
            backslash_lines,
        )
    )

    if include_unsafe:
        collected.extend(
            _collect_av001_edits(
                source,
                tree,
                async_fns,
                scoped_diags,
                active_suppressions,
                active_imports,
                line_starts,
                line_strs,
            )
        )
        collected.extend(
            _collect_av017_edits(
                source,
                async_fns,
                scoped_diags,
                active_suppressions,
                active_imports,
                line_starts,
                line_strs,
                multiline_string_lines,
                backslash_lines,
            )
        )

    collected.sort(key=lambda r: (r.edit.start, r.edit.end, r.recipe_id))
    return collected


def _select_non_overlapping_recipes(
    source_len: int,
    recipes: Sequence[RecipeEdit],
) -> tuple[list[RecipeEdit], int]:
    sorted_recipes = sorted(recipes, key=lambda r: (r.edit.start, r.edit.end, r.recipe_id))
    accepted: list[RecipeEdit] = []
    conflicts = 0
    last_end = -1
    seen_zero_len: set[tuple[int, str]] = set()

    for recipe in sorted_recipes:
        edit = recipe.edit
        if edit.start < 0 or edit.end > source_len or edit.end < edit.start:
            conflicts += 1
            continue
        if edit.start == edit.end:
            z_key = (edit.start, edit.replacement)
            if z_key in seen_zero_len:
                continue
            if edit.start < last_end:
                conflicts += 1
                continue
            seen_zero_len.add(z_key)
            accepted.append(recipe)
            last_end = max(last_end, edit.end)
            continue
        if edit.start < last_end:
            conflicts += 1
            continue
        accepted.append(recipe)
        last_end = edit.end

    return accepted, conflicts


def apply_recipes(
    source: str,
    diagnostics: Sequence[Diagnostic],
    *,
    file_path: Path = Path("<memory>"),
    include_unsafe: bool = False,
    suppressions: LineSuppressions | None = None,
    imports: dict[str, str] | None = None,
) -> tuple[str, tuple[RecipeEdit, ...], int, bool]:
    """Collect and apply non-overlapping fix recipes, validating the result with `ast.parse`.

    Returns `(new_source, applied_recipe_edits, skipped_conflicts, syntax_error)`.
    """
    recipes = collect_recipe_edits(
        file_path,
        source,
        diagnostics,
        include_unsafe=include_unsafe,
        suppressions=suppressions,
        imports=imports,
    )
    if not recipes:
        return source, (), 0, False

    try:
        tree = ast.parse(source, filename=str(file_path))
    except SyntaxError:
        return source, (), 0, False

    accepted_recipes, skipped_conflicts = _select_non_overlapping_recipes(len(source), recipes)
    if not accepted_recipes:
        return source, (), skipped_conflicts, False

    required_imports: list[str] = []
    for recipe in accepted_recipes:
        for imp in recipe.required_imports:
            if imp not in required_imports:
                required_imports.append(imp)

    line_starts, line_strs = _split_source_lines(source)
    import_edits = build_import_edits(
        source,
        tree,
        required_imports,
        line_starts=line_starts,
        line_strs=line_strs,
    )
    combined_edits: list[TextEdit] = [*import_edits, *(r.edit for r in accepted_recipes)]
    new_source, applied_count, extra_conflicts, syntax_err = apply_text_edits(
        source,
        combined_edits,
    )
    total_conflicts = skipped_conflicts + extra_conflicts
    if syntax_err or applied_count == 0:
        return source, (), total_conflicts, syntax_err

    return new_source, tuple(accepted_recipes), total_conflicts, False
