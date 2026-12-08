"""Safe, read-only AST indexer for Python modules, classes, functions, and call sites."""

from __future__ import annotations

import ast
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from asyncvet.cache import (
    CACHE_SCHEMA_VERSION,
    compute_source_sha256,
    load_cached_payload_with_stat,
    make_cache_config_key,
    write_cached_payload,
)
from asyncvet.config import AsyncVetConfig, LineSuppressions, parse_inline_suppressions
from asyncvet.models import RawIntraDiagnostic
from asyncvet.signatures import ASYNC_CM_DECORATORS, OFFLOAD_CALLABLES, OFFLOAD_METHOD_NAMES


@dataclass(frozen=True, slots=True)
class CallSite:
    """A single call expression found inside a function or module."""

    callee_raw: str
    resolved_candidates: tuple[str, ...]
    line: int
    col: int
    end_line: int | None
    end_col: int | None
    expression: str
    is_awaited: bool = False
    is_offloaded: bool = False
    in_for_iter: bool = False
    in_except_handler: bool = False
    is_bare_stmt: bool = False
    is_returned: bool = False
    receiver_var: str | None = None
    method_name: str | None = None


@dataclass(slots=True)
class FunctionInfo:
    """Indexed function or method definition."""

    qualname: str
    name: str
    module_name: str
    file: Path
    rel_posix: str
    line: int
    col: int
    is_async: bool
    is_async_generator: bool
    is_async_context_manager: bool
    class_qualname: str | None
    node: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    calls: list[CallSite] = field(default_factory=list)
    local_types: dict[str, str] = field(default_factory=dict)
    local_type_union: dict[str, tuple[str, ...]] = field(default_factory=dict)
    return_types: tuple[str, ...] = ()
    param_depends: dict[str, str] = field(default_factory=dict)
    local_partials: dict[str, tuple[str, ...]] = field(default_factory=dict)
    var_call_bindings: dict[str, tuple[str, ...]] = field(default_factory=dict)
    has_async_limiter: bool = False
    is_noreturn: bool = False


@dataclass(slots=True)
class ClassInfo:
    """Indexed class definition and attribute type hints."""

    qualname: str
    name: str
    module_name: str
    bases: tuple[str, ...]
    raw_bases: tuple[str, ...] = ()
    methods: dict[str, str] = field(default_factory=dict)  # method_name -> func_qualname
    attr_types: dict[str, str] = field(default_factory=dict)  # attr_name -> qualified type
    attr_type_union: dict[str, tuple[str, ...]] = field(default_factory=dict)
    properties: dict[str, str] = field(default_factory=dict)  # prop_name -> func_qualname
    abstract_methods: frozenset[str] = field(default_factory=frozenset)
    is_protocol: bool = False
    is_abc: bool = False
    has_async_limiter: bool = False
    _raw_node: ast.ClassDef | None = None


@dataclass(slots=True)
class ModuleInfo:
    """Indexed Python source module."""

    module_name: str
    file: Path
    rel_posix: str
    source: str
    lines: tuple[str, ...]
    tree: ast.Module | None
    suppressions: LineSuppressions
    imports: dict[str, str] = field(default_factory=dict)  # alias -> qualified module/symbol
    raw_imports: dict[str, str] = field(default_factory=dict)
    reexports: dict[str, str] = field(default_factory=dict)  # exported name -> target qualname
    star_imports: list[str] = field(default_factory=list)
    dunder_all: tuple[str, ...] | None = None
    public_names: set[str] = field(default_factory=set)
    module_var_types: dict[str, str] = field(default_factory=dict)
    classes: dict[str, ClassInfo] = field(default_factory=dict)
    functions: list[FunctionInfo] = field(default_factory=list)
    from_cache: bool = False
    file_sha256: str = ""
    file_size: int = 0
    file_mtime_ns: int = 0
    cached_intra_diagnostics: list[RawIntraDiagnostic] | None = None


@dataclass(slots=True)
class ProjectIndex:
    """Complete read-only AST index across all scanned files."""

    root: Path
    modules: dict[str, ModuleInfo] = field(default_factory=dict)
    functions: dict[str, FunctionInfo] = field(default_factory=dict)
    classes: dict[str, ClassInfo] = field(default_factory=dict)
    subclasses: dict[str, list[str]] = field(default_factory=dict)
    protocol_implementors: dict[str, list[str]] = field(default_factory=dict)
    property_names: set[str] = field(default_factory=set)
    parse_errors: list[tuple[Path, str]] = field(default_factory=list)
    files_scanned: int = 0
    cache_hits: int = 0
    cache_misses: int = 0


def _module_name_for_path(
    file_path: Path,
    root: Path,
    *,
    rel_posix: str | None = None,
) -> str:
    """Derive a deterministic dotted module name, stripping `src/` layout prefix."""
    if rel_posix is not None:
        parts = rel_posix.split("/")
        fallback_stem = file_path.stem
    else:
        resolved_file = file_path.resolve()
        resolved_root = root.resolve()
        try:
            rel = resolved_file.relative_to(resolved_root)
        except ValueError:
            rel = Path(resolved_file.name)
        parts = list(rel.parts)
        fallback_stem = resolved_file.stem

    if parts and parts[0] == "src" and len(parts) > 1:
        parts = parts[1:]

    if parts:
        last = parts[-1]
        if last == "__init__.py":
            parts = parts[:-1]
        elif last.endswith(".py"):
            parts[-1] = last[:-3]

    cleaned = [p for p in parts if p]
    return ".".join(cleaned) if cleaned else fallback_stem


def discover_python_files(
    targets: tuple[Path, ...],
    root: Path,
    config: AsyncVetConfig,
) -> list[Path]:
    """Discover `.py` files under *targets*, honoring exclusions and symlink cycle guards."""
    discovered: list[Path] = []
    seen_files: set[Path] = set()
    visited_dirs: set[Path] = set()
    resolved_root = root.resolve()

    def _walk(directory: Path, real_dir: Path, dir_rel: str) -> None:
        if not real_dir.is_relative_to(resolved_root):
            return
        if real_dir in visited_dirs:
            return
        visited_dirs.add(real_dir)

        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name)
        except OSError:
            return

        for entry in entries:
            is_link = entry.is_symlink()
            if is_link:
                try:
                    real_entry = entry.resolve()
                except OSError:
                    continue
                if not real_entry.is_relative_to(resolved_root):
                    continue
                try:
                    rel = real_entry.relative_to(resolved_root).as_posix()
                except ValueError:
                    rel = entry.name
            else:
                real_entry = real_dir / entry.name
                rel = f"{dir_rel}/{entry.name}" if dir_rel else entry.name

            if config.is_excluded(rel, entry.name):
                continue
            if entry.is_dir():
                _walk(entry, real_entry, rel)
            elif entry.suffix == ".py" and entry.is_file() and real_entry not in seen_files:
                seen_files.add(real_entry)
                discovered.append(entry)

    for target in targets:
        if not target.exists():
            continue
        if target.is_file():
            if target.suffix == ".py":
                try:
                    real_file = target.resolve()
                except OSError:
                    continue
                if target.is_symlink() and not real_file.is_relative_to(resolved_root):
                    continue
                if real_file not in seen_files:
                    seen_files.add(real_file)
                    discovered.append(target)
        elif target.is_dir():
            try:
                real_dir = target.resolve()
            except OSError:
                continue
            if target.is_symlink() and not real_dir.is_relative_to(resolved_root):
                continue
            try:
                dir_rel = real_dir.relative_to(resolved_root).as_posix()
            except ValueError:
                dir_rel = ""
            if dir_rel == ".":
                dir_rel = ""
            _walk(target, real_dir, dir_rel)

    discovered.sort(key=lambda p: p.as_posix())
    return discovered


def extract_snippet(lines: tuple[str, ...], node: ast.AST, fallback: str) -> str:
    """Return a concise single-line snippet for *node* from pre-split source lines."""
    lineno = getattr(node, "lineno", 0)
    if 1 <= lineno <= len(lines):
        raw_line = lines[lineno - 1]
        col = getattr(node, "col_offset", 0)
        end_lineno = getattr(node, "end_lineno", None)
        end_col = getattr(node, "end_col_offset", None)
        if end_lineno == lineno and end_col is not None and end_col > col:
            seg = raw_line[col:end_col].strip()
            if seg:
                return seg if len(seg) <= 120 else f"{fallback}(...)"
        stripped = raw_line.strip()
        if stripped:
            return stripped if len(stripped) <= 120 else f"{fallback}(...)"
    return fallback


def expr_to_dotted(node: ast.AST) -> str | None:
    """Convert Name/Attribute/Call chain into a readable dotted string when possible."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = expr_to_dotted(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Call):
        return expr_to_dotted(node.func)
    if isinstance(node, ast.Subscript):
        return expr_to_dotted(node.value)
    return None


def _unwrap_type_ast(node: ast.AST | None, depth: int = 0) -> list[str]:
    """Extract raw dotted type names, unwrapping Optional, Union, Annotated, ClassVar, Final."""
    if node is None or depth > 8:
        return []
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        text = node.value.strip()
        if not text:
            return []
        try:
            parsed = ast.parse(text, mode="eval").body
        except SyntaxError:
            return [text]
        return _unwrap_type_ast(parsed, depth + 1)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return [
            *_unwrap_type_ast(node.left, depth + 1),
            *_unwrap_type_ast(node.right, depth + 1),
        ]
    if isinstance(node, ast.Subscript):
        base = expr_to_dotted(node.value)
        if base in {
            "Optional",
            "typing.Optional",
            "ClassVar",
            "typing.ClassVar",
            "Final",
            "typing.Final",
        }:
            return _unwrap_type_ast(node.slice, depth + 1)
        if base in {"Union", "typing.Union"}:
            if isinstance(node.slice, ast.Tuple):
                out: list[str] = []
                for elt in node.slice.elts:
                    out.extend(_unwrap_type_ast(elt, depth + 1))
                return out
            return _unwrap_type_ast(node.slice, depth + 1)
        if base in {"Annotated", "typing.Annotated"}:
            if isinstance(node.slice, ast.Tuple) and node.slice.elts:
                return _unwrap_type_ast(node.slice.elts[0], depth + 1)
            return _unwrap_type_ast(node.slice, depth + 1)
        return [base] if base else []
    dotted = expr_to_dotted(node)
    if not dotted or dotted in {"None", "NoneType"}:
        return []
    return [dotted]


def _annotation_to_types(
    node: ast.AST | None,
    imports: dict[str, str],
    module_name: str,
) -> tuple[str, ...]:
    raw_names = _unwrap_type_ast(node)
    resolved: list[str] = []
    for raw in raw_names:
        if raw in {"None", "NoneType"}:
            continue
        res = _resolve_dotted(raw, imports, module_name)
        if res not in resolved:
            resolved.append(res)
    return tuple(resolved)


def _extract_di_factory_from_call(
    call: ast.AST | None,
    imports: dict[str, str],
    module_name: str,
) -> str | None:
    if not isinstance(call, ast.Call):
        return None
    fn_raw = expr_to_dotted(call.func)
    if not fn_raw:
        return None
    fn_res = _resolve_dotted(fn_raw, imports, module_name)
    if not fn_res.endswith((".Depends", ".Provide")) and fn_raw not in {"Depends", "Provide"}:
        return None
    target_expr: ast.AST | None = call.args[0] if call.args else None
    if target_expr is None:
        for kw in call.keywords:
            if kw.arg == "dependency":
                target_expr = kw.value
                break
    dep_raw = expr_to_dotted(target_expr) if target_expr is not None else None
    if not dep_raw:
        return None
    return _resolve_dotted(dep_raw, imports, module_name)


def _extract_depends_factory(
    annotation: ast.AST | None,
    default: ast.AST | None,
    imports: dict[str, str],
    module_name: str,
) -> str | None:
    dep = _extract_di_factory_from_call(default, imports, module_name)
    if dep is not None:
        return dep
    if (
        isinstance(annotation, ast.Subscript)
        and expr_to_dotted(annotation.value) in {"Annotated", "typing.Annotated"}
        and isinstance(annotation.slice, ast.Tuple)
    ):
        for meta in annotation.slice.elts[1:]:
            dep = _extract_di_factory_from_call(meta, imports, module_name)
            if dep is not None:
                return dep
    return None


def _annotation_to_dotted(node: ast.AST | None) -> str | None:
    raw = _unwrap_type_ast(node)
    return raw[0] if raw else None


def _resolve_dotted(dotted: str, imports: dict[str, str], module_name: str) -> str:
    parts = dotted.split(".")
    head = parts[0]
    if head in imports:
        base = imports[head]
        return ".".join([base, *parts[1:]]) if len(parts) > 1 else base
    if dotted in imports:
        return imports[dotted]
    if head in {"builtins", "time", "os", "io", "socket", "subprocess", "asyncio"}:
        return dotted
    if dotted in {"open", "input"}:
        return f"builtins.{dotted}"
    return f"{module_name}.{dotted}"


def _resolve_relative_import(
    current_module: str,
    target: str | None,
    level: int,
    *,
    is_package_init: bool = False,
) -> str:
    if level == 0:
        return target or ""
    parts = current_module.split(".") if current_module else []
    # In __init__.py, `from .foo import bar` (level=1) resolves relative to the package itself.
    drop = max(level - 1, 0) if is_package_init else level
    prefix = parts[: len(parts) - drop] if len(parts) >= drop else []
    if target:
        return ".".join([*prefix, target]) if prefix else target
    return ".".join(prefix)


def _has_direct_yield(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Return True if *fn_node* yields in its own scope (ignoring nested functions)."""
    stack: list[ast.AST] = list(fn_node.body)
    while stack:
        current = stack.pop()
        if isinstance(current, (ast.Yield, ast.YieldFrom)):
            return True
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        stack.extend(ast.iter_child_nodes(current))
    return False


def _has_async_cm_decorator(
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
    imports: dict[str, str],
) -> bool:
    for dec in fn_node.decorator_list:
        raw = expr_to_dotted(dec)
        if not raw:
            continue
        resolved = imports.get(raw.split(".")[0], raw)
        if "." in raw and raw.split(".")[0] in imports:
            resolved = f"{imports[raw.split('.')[0]]}.{'.'.join(raw.split('.')[1:])}"
        if raw in ASYNC_CM_DECORATORS or resolved in ASYNC_CM_DECORATORS:
            return True
    return False


def _is_async_limiter_name(dotted: str, imports: dict[str, str]) -> bool:
    parts = dotted.split(".")
    resolved = dotted
    if parts[0] in imports:
        resolved = ".".join([imports[parts[0]], *parts[1:]])
    if resolved.startswith("threading."):
        return False
    return resolved.endswith(("Semaphore", "BoundedSemaphore", "CapacityLimiter"))


def _check_limiter_reference(node: ast.AST, imports: dict[str, str]) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            dotted = expr_to_dotted(child.func)
            if dotted and _is_async_limiter_name(dotted, imports):
                return True
        elif isinstance(child, (ast.Name, ast.Attribute)):
            dotted = expr_to_dotted(child)
            if dotted and _is_async_limiter_name(dotted, imports):
                return True
    return False


_KNOWN_FACTORY_RETURN_TYPES: dict[str, str] = {
    "PIL.Image.open": "PIL.Image.Image",
    "PIL.Image.Image.resize": "PIL.Image.Image",
    "PIL.Image.Image.convert": "PIL.Image.Image",
    "tarfile.open": "tarfile.TarFile",
    "redis.from_url": "redis.Redis",
    "redis.StrictRedis.from_url": "redis.StrictRedis",
    "redis.asyncio.from_url": "redis.asyncio.Redis",
    "pika.BlockingConnection.channel": "pika.adapters.blocking_connection.BlockingChannel",
    "kafka.KafkaProducer.send": "kafka.producer.future.FutureRecordMetadata",
    "sqlalchemy.create_engine": "sqlalchemy.engine.Engine",
    "sqlalchemy.engine.Engine.connect": "sqlalchemy.engine.Connection",
    "paramiko.SSHClient.open_sftp": "paramiko.SFTPClient",
    "paramiko.SFTPClient.from_transport": "paramiko.SFTPClient",
    "dns.resolver.get_default_resolver": "dns.resolver.Resolver",
}


_LEAF_AST_TYPES: tuple[type[ast.AST], ...] = (
    ast.Constant,
    ast.expr_context,
    ast.operator,
    ast.unaryop,
    ast.boolop,
    ast.cmpop,
)
_LIMITER_SUFFIXES: tuple[str, ...] = ("Semaphore", "BoundedSemaphore", "CapacityLimiter")


def _build_mod_limiter_name_set(mod: ModuleInfo) -> frozenset[str]:
    hits: set[str] = set()
    for name, resolved in mod.imports.items():
        if not resolved.startswith("threading.") and resolved.endswith(_LIMITER_SUFFIXES):
            hits.add(name)
    for name, typ in mod.module_var_types.items():
        if not typ.startswith("threading.") and typ.endswith(_LIMITER_SUFFIXES):
            hits.add(name)
    return frozenset(hits)


class _FunctionBodyCollector(ast.NodeVisitor):
    """Collect calls and local type bindings inside one function scope."""

    def __init__(
        self,
        module: ModuleInfo,
        fn_info: FunctionInfo,
        class_info: ClassInfo | None,
        extra_offloads: frozenset[str],
        index: ProjectIndex,
        mod_limiter_names: frozenset[str] | None = None,
    ) -> None:
        self.module = module
        self.fn_info = fn_info
        self.class_info = class_info
        self.extra_offloads = extra_offloads
        self.index = index
        self._mod_limiter_names = (
            mod_limiter_names
            if mod_limiter_names is not None
            else _build_mod_limiter_name_set(module)
        )
        self._awaited_calls: set[int] = set()
        self._offloaded_nodes: set[int] = set()
        self._for_iter_calls: set[int] = set()
        self._bare_stmt_calls: set[int] = set()
        self._returned_calls: set[int] = set()
        self._call_func_nodes: set[int] = set()
        self._except_depth = 0
        self._dispatch: dict[type[ast.AST], Any] = {
            ast.FunctionDef: self.visit_FunctionDef,
            ast.AsyncFunctionDef: self.visit_AsyncFunctionDef,
            ast.ClassDef: self.visit_ClassDef,
            ast.Lambda: self.visit_Lambda,
            ast.Assign: self.visit_Assign,
            ast.AnnAssign: self.visit_AnnAssign,
            ast.NamedExpr: self.visit_NamedExpr,
            ast.With: self.visit_With,
            ast.AsyncWith: self.visit_AsyncWith,
            ast.Name: self.visit_Name,
            ast.Attribute: self.visit_Attribute,
            ast.Await: self.visit_Await,
            ast.Expr: self.visit_Expr,
            ast.Return: self.visit_Return,
            ast.For: self.visit_For,
            ast.comprehension: self.visit_comprehension,
            ast.ExceptHandler: self.visit_ExceptHandler,
            ast.Call: self.visit_Call,
        }

    def visit(self, node: ast.AST) -> None:
        handler = self._dispatch.get(type(node))
        if handler is not None:
            handler(node)
        else:
            self.generic_visit(node)

    def generic_visit(self, node: ast.AST) -> None:
        for field_name in node._fields:
            value = getattr(node, field_name)
            if isinstance(value, ast.AST):
                if not isinstance(value, _LEAF_AST_TYPES):
                    self.visit(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, ast.AST) and not isinstance(item, _LEAF_AST_TYPES):
                        self.visit(item)

    def _mark_async_limiter(self) -> None:
        self.fn_info.has_async_limiter = True
        if self.class_info is not None:
            self.class_info.has_async_limiter = True

    def collect(self) -> None:
        if self.fn_info.node is None:
            return
        self._seed_param_types()
        for stmt in self.fn_info.node.body:
            self.visit(stmt)

    def _seed_param_types(self) -> None:
        if self.fn_info.node is None:
            return
        args = self.fn_info.node.args
        pos_args = [*args.posonlyargs, *args.args]
        pos_defaults: list[ast.AST | None] = [None] * max(
            len(pos_args) - len(args.defaults), 0
        ) + list(args.defaults)
        kw_pairs = list(zip(args.kwonlyargs, args.kw_defaults, strict=True))

        all_pairs: list[tuple[ast.arg, ast.AST | None]] = [
            *zip(pos_args, pos_defaults, strict=True),
            *kw_pairs,
        ]
        if args.vararg:
            all_pairs.append((args.vararg, None))
        if args.kwarg:
            all_pairs.append((args.kwarg, None))

        for arg, default_expr in all_pairs:
            dep_factory = _extract_depends_factory(
                arg.annotation, default_expr, self.module.imports, self.module.module_name
            )
            if dep_factory is not None:
                self.fn_info.param_depends[arg.arg] = dep_factory
                dep_fn = self.index.functions.get(dep_factory)
                if dep_fn is not None and dep_fn.return_types:
                    self._set_local_types(arg.arg, dep_fn.return_types)
                    continue
                if dep_factory in self.index.classes:
                    self._set_local_types(arg.arg, (dep_factory,))
                    continue

            types = _annotation_to_types(
                arg.annotation, self.module.imports, self.module.module_name
            )
            if types:
                self._set_local_types(arg.arg, types)

    def _set_local_types(self, name: str, types: tuple[str, ...]) -> None:
        if not types:
            return
        if len(types) == 1:
            t0 = types[0]
            if not t0:
                return
            self.fn_info.local_types[name] = t0
            self.fn_info.local_type_union[name] = types
            return
        cleaned = tuple(dict.fromkeys(t for t in types if t))
        if not cleaned:
            return
        self.fn_info.local_types[name] = cleaned[0]
        self.fn_info.local_type_union[name] = cleaned

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        return  # Indexed separately as a child function.

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        return  # Indexed separately as a child function.

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        return  # Indexed separately.

    def visit_Assign(self, node: ast.Assign) -> None:
        partial_targets = self._extract_partial_targets(node.value)
        if partial_targets:
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self.fn_info.local_partials[target.id] = partial_targets
        val_inner = node.value.value if isinstance(node.value, ast.Await) else node.value
        if isinstance(val_inner, ast.Call):
            cands = self._resolve_call_candidates(val_inner.func)
            if cands:
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self.fn_info.var_call_bindings[target.id] = cands
        inferred = self._infer_expr_types(node.value)
        if inferred:
            for target in node.targets:
                self._bind_target_types(target, inferred)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        dep_factory = _extract_depends_factory(
            node.annotation, node.value, self.module.imports, self.module.module_name
        )
        bound = False
        if dep_factory is not None:
            dep_fn = self.index.functions.get(dep_factory)
            if dep_fn is not None and dep_fn.return_types:
                self._bind_target_types(node.target, dep_fn.return_types)
                bound = True
        if node.value is not None:
            partial_targets = self._extract_partial_targets(node.value)
            if partial_targets and isinstance(node.target, ast.Name):
                self.fn_info.local_partials[node.target.id] = partial_targets
        if not bound:
            types = _annotation_to_types(
                node.annotation, self.module.imports, self.module.module_name
            )
            if types:
                self._bind_target_types(node.target, types)
            elif node.value is not None:
                val_types = self._infer_expr_types(node.value)
                if val_types:
                    self._bind_target_types(node.target, val_types)
        self.generic_visit(node)

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        partial_targets = self._extract_partial_targets(node.value)
        if partial_targets and isinstance(node.target, ast.Name):
            self.fn_info.local_partials[node.target.id] = partial_targets
        inferred = self._infer_expr_types(node.value)
        if inferred:
            self._bind_target_types(node.target, inferred)
        self.generic_visit(node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        return  # Deferred until invoked; only immediately-invoked lambdas run inline.

    def visit_With(self, node: ast.With) -> None:
        for item in node.items:
            if item.optional_vars is not None:
                inferred = self._infer_expr_types(item.context_expr)
                if inferred:
                    self._bind_target_types(item.optional_vars, inferred)
        self.generic_visit(node)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        for item in node.items:
            if item.optional_vars is not None:
                inferred = self._infer_expr_types(item.context_expr)
                if inferred:
                    self._bind_target_types(item.optional_vars, inferred)
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if not self.fn_info.has_async_limiter:
            nid = node.id
            if nid in self._mod_limiter_names or (
                nid not in self.module.imports and nid.endswith(_LIMITER_SUFFIXES)
            ):
                self._mark_async_limiter()

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if not self.fn_info.has_async_limiter:
            dotted = expr_to_dotted(node)
            if dotted and _is_async_limiter_name(dotted, self.module.imports):
                self._mark_async_limiter()
        if (
            node.attr in self.index.property_names
            and id(node) not in self._call_func_nodes
            and id(node) not in self._offloaded_nodes
            and not isinstance(node.ctx, ast.Store)
        ):
            prop_cands = self._resolve_property_candidates(node)
            if prop_cands:
                raw = expr_to_dotted(node) or node.attr
                snippet = extract_snippet(self.module.lines, node, raw)
                self.fn_info.calls.append(
                    CallSite(
                        callee_raw=raw,
                        resolved_candidates=prop_cands,
                        line=node.lineno,
                        col=node.col_offset + 1,
                        end_line=getattr(node, "end_lineno", None),
                        end_col=getattr(node, "end_col_offset", None),
                        expression=snippet.splitlines()[0],
                        in_except_handler=self._except_depth > 0,
                        receiver_var=node.value.id if isinstance(node.value, ast.Name) else None,
                        method_name=node.attr,
                    )
                )
        self.generic_visit(node)

    def _resolve_property_candidates(self, node: ast.Attribute) -> tuple[str, ...]:
        recv_types = self._infer_expr_types(node.value)
        if not recv_types and isinstance(node.value, ast.Name):
            if node.value.id in {"self", "cls"} and self.class_info is not None:
                recv_types = (self.class_info.qualname,)
            elif node.value.id in self.fn_info.local_type_union:
                recv_types = self.fn_info.local_type_union[node.value.id]
            elif node.value.id in self.fn_info.local_types:
                recv_types = (self.fn_info.local_types[node.value.id],)
            elif node.value.id in self.module.module_var_types:
                recv_types = (self.module.module_var_types[node.value.id],)
        props: list[str] = []
        for cls_qual in recv_types:
            cls_info = self.index.classes.get(cls_qual)
            if cls_info is not None and node.attr in cls_info.properties:
                prop_qual = cls_info.properties[node.attr]
                if prop_qual not in props:
                    props.append(prop_qual)
        return tuple(props)

    def _bind_target_types(self, target: ast.AST, types: tuple[str, ...]) -> None:
        if not types:
            return
        if isinstance(target, ast.Name):
            self._set_local_types(target.id, types)
        elif (
            isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Name)
            and target.value.id == "self"
            and self.class_info is not None
        ):
            self.class_info.attr_types[target.attr] = types[0]
            self.class_info.attr_type_union[target.attr] = types

    def _extract_partial_targets(self, expr: ast.AST | None) -> tuple[str, ...] | None:
        if not isinstance(expr, ast.Call):
            return None
        func_cands = self._resolve_call_candidates(expr.func)
        raw = expr_to_dotted(expr.func)
        if "functools.partial" not in func_cands and raw != "partial":
            return None
        target_arg: ast.AST | None = expr.args[0] if expr.args else None
        if target_arg is None:
            for kw in expr.keywords:
                if kw.arg == "func":
                    target_arg = kw.value
                    break
        if target_arg is None:
            return None
        return self._resolve_call_candidates(target_arg)

    def _infer_expr_types(self, expr: ast.AST) -> tuple[str, ...]:
        if isinstance(expr, ast.Await):
            return self._infer_expr_types(expr.value)
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div):
            left_types = self._infer_expr_types(expr.left)
            if "pathlib.Path" in left_types:
                return ("pathlib.Path",)
            return ()
        if isinstance(expr, ast.Name):
            if expr.id in self.fn_info.local_type_union:
                return self.fn_info.local_type_union[expr.id]
            if expr.id in self.fn_info.local_types:
                return (self.fn_info.local_types[expr.id],)
            if expr.id in self.module.module_var_types:
                return (self.module.module_var_types[expr.id],)
            return ()
        if (
            isinstance(expr, ast.Attribute)
            and isinstance(expr.value, ast.Name)
            and expr.value.id in {"self", "cls"}
            and self.class_info is not None
        ):
            if expr.attr in self.class_info.attr_type_union:
                return self.class_info.attr_type_union[expr.attr]
            attr_t = self.class_info.attr_types.get(expr.attr)
            return (attr_t,) if attr_t else ()
        if not isinstance(expr, ast.Call):
            return ()

        cands = self._resolve_call_candidates(expr.func)
        out: list[str] = []
        for cand in cands:
            if cand in _KNOWN_FACTORY_RETURN_TYPES:
                out.append(_KNOWN_FACTORY_RETURN_TYPES[cand])
            fn_target = self.index.functions.get(cand)
            if fn_target is not None and fn_target.return_types:
                for rt in fn_target.return_types:
                    if rt not in out:
                        out.append(rt)
            elif cand in self.index.classes and cand not in out:
                out.append(cand)
        if out:
            return tuple(out)

        raw = expr_to_dotted(expr.func)
        if not raw:
            return ()
        resolved = _resolve_dotted(raw, self.module.imports, self.module.module_name)
        if resolved == f"{self.module.module_name}.Path":
            return ("pathlib.Path",)
        if resolved in _KNOWN_FACTORY_RETURN_TYPES:
            return (_KNOWN_FACTORY_RETURN_TYPES[resolved],)
        return (resolved,)

    def visit_Await(self, node: ast.Await) -> None:
        if isinstance(node.value, ast.Call):
            self._awaited_calls.add(id(node.value))
        self.generic_visit(node)

    def visit_Expr(self, node: ast.Expr) -> None:
        if isinstance(node.value, ast.Call):
            self._bare_stmt_calls.add(id(node.value))
        self.generic_visit(node)

    def visit_Return(self, node: ast.Return) -> None:
        if isinstance(node.value, ast.Call):
            self._returned_calls.add(id(node.value))
        self.generic_visit(node)

    def visit_For(self, node: ast.For) -> None:
        if isinstance(node.iter, ast.Call):
            self._for_iter_calls.add(id(node.iter))
        self.generic_visit(node)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        if isinstance(node.iter, ast.Call):
            self._for_iter_calls.add(id(node.iter))
        self.generic_visit(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        self._except_depth += 1
        try:
            self.generic_visit(node)
        finally:
            self._except_depth -= 1

    def visit_Call(self, node: ast.Call) -> None:
        self._call_func_nodes.add(id(node.func))
        # Handle immediately invoked lambdas `(lambda: ...)()` inline when not offloaded.
        if isinstance(node.func, ast.Lambda) and id(node) not in self._offloaded_nodes:
            self.visit(node.func.body)

        raw = expr_to_dotted(node.func) or "<call>"
        candidates = self._resolve_call_candidates(node.func)

        if not self.fn_info.has_async_limiter and _is_async_limiter_name(raw, self.module.imports):
            self._mark_async_limiter()

        offload_idx = self._get_offload_target_index(raw, candidates)
        if offload_idx is not None and len(node.args) > offload_idx:
            target_arg = node.args[offload_idx]
            self._mark_offloaded_expr(target_arg)
        for kw in node.keywords:
            if offload_idx is not None and kw.arg in {"func", "fn"}:
                self._mark_offloaded_expr(kw.value)

        # Scheduling helpers consume a coroutine argument cleanly without unawaited warning.
        if any(
            c.endswith(
                (
                    "create_task",
                    "ensure_future",
                    "asyncio.gather",
                    "asyncio.wait_for",
                    "asyncio.shield",
                    "asyncio.run",
                    "run_until_complete",
                )
            )
            or raw in {"gather", "wait_for", "shield", "create_task", "ensure_future"}
            for c in candidates
        ):
            for arg in node.args:
                if isinstance(arg, ast.Call):
                    self._awaited_calls.add(id(arg))

        receiver_var: str | None = None
        method_name: str | None = None
        if isinstance(node.func, ast.Attribute):
            method_name = node.func.attr
            if isinstance(node.func.value, ast.Name):
                receiver_var = node.func.value.id

        snippet = extract_snippet(self.module.lines, node, raw)

        self.fn_info.calls.append(
            CallSite(
                callee_raw=raw,
                resolved_candidates=candidates,
                line=node.lineno,
                col=node.col_offset + 1,
                end_line=getattr(node, "end_lineno", None),
                end_col=getattr(node, "end_col_offset", None),
                expression=snippet.splitlines()[0],
                is_awaited=id(node) in self._awaited_calls,
                is_offloaded=id(node) in self._offloaded_nodes,
                in_for_iter=id(node) in self._for_iter_calls,
                in_except_handler=self._except_depth > 0,
                is_bare_stmt=id(node) in self._bare_stmt_calls,
                is_returned=id(node) in self._returned_calls,
                receiver_var=receiver_var,
                method_name=method_name,
            )
        )
        self.generic_visit(node)

    def _mark_offloaded_expr(self, expr: ast.AST) -> None:
        if isinstance(expr, ast.Lambda):
            for child in ast.walk(expr.body):
                if isinstance(child, ast.Call):
                    self._offloaded_nodes.add(id(child))
        elif isinstance(expr, (ast.Name, ast.Attribute)):
            # Mark a synthetic CallSite representing passing `fn` to an offload helper.
            # Direct calls inside `lambda:` are already handled above; for `to_thread(fn, ...)`
            # record a non-blocking offloaded edge or skip direct blocking check.
            raw = expr_to_dotted(expr)
            if raw:
                self._offloaded_nodes.add(id(expr))
        elif isinstance(expr, ast.Call):
            # e.g. asyncio.to_thread(functools.partial(fn, ...))
            self._offloaded_nodes.add(id(expr))
            for arg in expr.args:
                self._mark_offloaded_expr(arg)

    def _get_offload_target_index(self, raw: str, candidates: tuple[str, ...]) -> int | None:
        for cand in candidates:
            if cand in OFFLOAD_CALLABLES:
                return OFFLOAD_CALLABLES[cand]
            if cand in self.extra_offloads:
                return 0
            method = cand.rsplit(".", maxsplit=1)[-1]
            if method in OFFLOAD_METHOD_NAMES:
                return OFFLOAD_METHOD_NAMES[method]
        if raw in self.extra_offloads:
            return 0
        return None

    def _resolve_call_candidates(self, func: ast.AST) -> tuple[str, ...]:
        candidates: list[str] = []
        raw = expr_to_dotted(func)
        if not raw:
            if isinstance(func, ast.Call):
                partial_targets = self._extract_partial_targets(func)
                if partial_targets:
                    return partial_targets
            return ()

        if isinstance(func, ast.Name):
            name = func.id
            if name in self.fn_info.local_partials:
                candidates.extend(self.fn_info.local_partials[name])
            if name in self.module.imports:
                candidates.append(self.module.imports[name])
            # Nested local function lookup
            nested_prefix = f"{self.fn_info.qualname}.<locals>.{name}"
            candidates.append(nested_prefix)
            if name in {"open", "input"}:
                candidates.append(f"builtins.{name}")
            candidates.append(f"{self.module.module_name}.{name}")
        elif isinstance(func, ast.Attribute):
            attr = func.attr
            if isinstance(func.value, ast.Call):
                for recv_t in self._infer_expr_types(func.value):
                    candidates.append(f"{recv_t}.{attr}")
            parts = raw.split(".")
            head = parts[0]

            # 1. `self.method(...)` or `cls.method(...)`
            if head in {"self", "cls"} and self.class_info is not None:
                if len(parts) == 2:
                    candidates.append(f"{self.class_info.qualname}.{attr}")
                    for base in self.class_info.bases:
                        candidates.append(f"{base}.{attr}")
                elif len(parts) >= 3:
                    attr_name = parts[1]
                    attr_types = self.class_info.attr_type_union.get(attr_name)
                    if not attr_types and attr_name in self.class_info.attr_types:
                        attr_types = (self.class_info.attr_types[attr_name],)
                    if attr_types:
                        suffix = ".".join(parts[2:])
                        for attr_type in attr_types:
                            candidates.append(f"{attr_type}.{suffix}")

            # 2. Local variable typed or bound via constructor (`client = requests.Session()`)
            has_local_type = head not in {"self", "cls"} and (
                head in self.fn_info.local_type_union
                or head in self.fn_info.local_types
                or head in self.module.module_var_types
            )
            if head in self.fn_info.local_type_union:
                suffix = ".".join(parts[1:])
                for var_type in self.fn_info.local_type_union[head]:
                    candidates.append(f"{var_type}.{suffix}")
            elif head in self.fn_info.local_types:
                var_type = self.fn_info.local_types[head]
                candidates.append(f"{var_type}.{'.'.join(parts[1:])}")
            elif head in self.module.module_var_types:
                var_type = self.module.module_var_types[head]
                candidates.append(f"{var_type}.{'.'.join(parts[1:])}")

            # 3. Imported module or symbol (`requests.get`, `httpx.Client.get`)
            is_locally_bound = head not in {"self", "cls"} and (
                head in self.fn_info.local_type_union or head in self.fn_info.local_types
            )
            if head in self.module.imports and not is_locally_bound:
                base = self.module.imports[head]
                candidates.append(".".join([base, *parts[1:]]))

            # 4. Fallback project-local dotted name
            candidates.append(f"{self.module.module_name}.{raw}")
            if not has_local_type:
                candidates.append(raw)

        # Deduplicate preserving order.
        return tuple(dict.fromkeys(candidates))


def index_project(
    files: list[Path],
    root: Path,
    config: AsyncVetConfig,
    *,
    source_overrides: dict[Path, str] | None = None,
) -> ProjectIndex:
    """Parse and index all *files* safely without executing or importing target code."""
    import asyncvet

    index = ProjectIndex(root=root.resolve())
    extra_offloads = frozenset(config.offload_functions)
    resolved_root = root.resolve()
    resolved_overrides = (
        {p.resolve(): text for p, text in source_overrides.items()} if source_overrides else {}
    )
    cache_root = Path(config.cache_dir)
    if not cache_root.is_absolute():
        cache_root = resolved_root / cache_root
    config_key = (
        make_cache_config_key(
            tool_version=asyncvet.__version__,
            extra_offloads=tuple(sorted(extra_offloads)),
        )
        if config.use_cache
        else ""
    )

    now_ns = time.time_ns()
    for file_path in files:
        resolved_file = file_path.resolve()
        try:
            rel_posix = resolved_file.relative_to(resolved_root).as_posix()
        except ValueError:
            rel_posix = file_path.name
        module_name = _module_name_for_path(file_path, resolved_root, rel_posix=rel_posix)

        override_text = resolved_overrides.get(resolved_file)
        file_size = 0
        file_mtime_ns = 0
        use_file_cache = config.use_cache and override_text is None
        file_sha256 = ""

        if override_text is not None:
            raw_bytes = override_text.encode("utf-8")
            if len(raw_bytes) > config.max_file_size_bytes:
                index.parse_errors.append(
                    (file_path, f"Skipped file exceeding {config.max_file_size_bytes} bytes")
                )
                continue
        else:
            try:
                st = file_path.stat()
            except OSError as exc:
                index.parse_errors.append((file_path, str(exc)))
                continue

            file_size = st.st_size
            file_mtime_ns = st.st_mtime_ns
            if file_size > config.max_file_size_bytes:
                index.parse_errors.append(
                    (file_path, f"Skipped file exceeding {config.max_file_size_bytes} bytes")
                )
                continue

            raw_bytes = b""
            if use_file_cache:
                cached_payload, expected_sha, is_stat_hit = load_cached_payload_with_stat(
                    cache_root,
                    rel_posix,
                    config_key,
                    file_size=file_size,
                    file_mtime_ns=file_mtime_ns,
                    now_ns=now_ns,
                )
                if cached_payload is not None and is_stat_hit and expected_sha is not None:
                    cached_mod = _deserialize_cached_module(
                        cached_payload, file_path, rel_posix, module_name, index
                    )
                    if cached_mod is not None:
                        cached_mod.file_sha256 = expected_sha
                        cached_mod.file_size = file_size
                        cached_mod.file_mtime_ns = file_mtime_ns
                        index.modules[module_name] = cached_mod
                        index.files_scanned += 1
                        index.cache_hits += 1
                        continue

                try:
                    raw_bytes = file_path.read_bytes()
                except OSError as exc:
                    index.parse_errors.append((file_path, f"Unable to read source: {exc}"))
                    continue

                file_sha256 = compute_source_sha256(raw_bytes)
                if cached_payload is not None and expected_sha == file_sha256:
                    cached_mod = _deserialize_cached_module(
                        cached_payload, file_path, rel_posix, module_name, index
                    )
                    if cached_mod is not None:
                        cached_mod.file_sha256 = file_sha256
                        cached_mod.file_size = file_size
                        cached_mod.file_mtime_ns = file_mtime_ns
                        index.modules[module_name] = cached_mod
                        index.files_scanned += 1
                        index.cache_hits += 1
                        continue
            else:
                try:
                    raw_bytes = file_path.read_bytes()
                except OSError as exc:
                    index.parse_errors.append((file_path, f"Unable to read source: {exc}"))
                    continue

        try:
            source = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            index.parse_errors.append((file_path, f"Unable to read UTF-8 source: {exc}"))
            continue

        try:
            tree = ast.parse(source, filename=str(file_path))
        except SyntaxError as exc:
            index.parse_errors.append((file_path, f"SyntaxError at line {exc.lineno}: {exc.msg}"))
            continue

        index.files_scanned += 1
        index.cache_misses += 1
        mod = ModuleInfo(
            module_name=module_name,
            file=file_path,
            rel_posix=rel_posix,
            source=source,
            lines=tuple(source.splitlines()),
            tree=tree,
            suppressions=parse_inline_suppressions(source),
            file_sha256=file_sha256,
            file_size=file_size,
            file_mtime_ns=file_mtime_ns,
        )
        _collect_module_symbols(mod, index)
        mod.raw_imports = dict(mod.imports)
        index.modules[module_name] = mod

    # Resolve star imports, sibling imports, and chained __init__.py re-exports.
    _resolve_star_imports(index)
    _resolve_sibling_imports(index)
    _resolve_package_reexports(index)

    # Finalize class inheritance, Protocol/ABC flags, properties, return types, and hierarchy.
    _finalize_class_metadata(index)
    _resolve_function_return_types(index)
    _build_class_hierarchy(index)

    # Collect call sites for uncached modules; refresh cross-file bindings for cached modules.
    for mod in index.modules.values():
        if mod.from_cache:
            _refresh_cached_module_bindings(mod, index)
            continue
        mod_limiters = _build_mod_limiter_name_set(mod)
        ordered_fns = sorted(mod.functions, key=lambda f: (f.name != "__init__", f.is_async))
        for fn in ordered_fns:
            cls_info = mod.classes.get(fn.class_qualname) if fn.class_qualname else None
            _FunctionBodyCollector(
                mod,
                fn,
                cls_info,
                extra_offloads,
                index,
                mod_limiter_names=mod_limiters,
            ).collect()

    return index


def save_module_to_cache(
    mod: ModuleInfo,
    root: Path,
    config: AsyncVetConfig,
) -> None:
    """Persist a single freshly analyzed module to the JSON disk cache."""
    if not config.use_cache or mod.from_cache or not mod.file_sha256:
        return
    import asyncvet

    resolved_root = root.resolve()
    cache_root = Path(config.cache_dir)
    if not cache_root.is_absolute():
        cache_root = resolved_root / cache_root
    config_key = make_cache_config_key(
        tool_version=asyncvet.__version__,
        extra_offloads=tuple(sorted(config.offload_functions)),
    )
    payload = _serialize_cached_module(mod, config_key)
    write_cached_payload(cache_root, mod.rel_posix, payload)


def save_uncached_modules_to_cache(
    index: ProjectIndex,
    config: AsyncVetConfig,
) -> None:
    """Persist freshly analyzed modules and raw intra-procedural diagnostics to JSON cache."""
    if not config.use_cache:
        return
    import asyncvet

    resolved_root = index.root.resolve()
    cache_root = Path(config.cache_dir)
    if not cache_root.is_absolute():
        cache_root = resolved_root / cache_root
    config_key = make_cache_config_key(
        tool_version=asyncvet.__version__,
        extra_offloads=tuple(sorted(config.offload_functions)),
    )
    for mod in index.modules.values():
        if mod.from_cache or not mod.file_sha256:
            continue
        payload = _serialize_cached_module(mod, config_key)
        write_cached_payload(cache_root, mod.rel_posix, payload)


def update_module_in_index(
    index: ProjectIndex,
    file_path: Path,
    source: str | None,
    config: AsyncVetConfig,
    *,
    is_unsaved: bool = False,
) -> tuple[ModuleInfo | None, str | None]:
    """Incrementally re-index *file_path* inside *index* without re-parsing other files.

    When *source* is provided, parses the in-memory text; when *source* is `None`, reads
    from disk (or removes the module if the file was deleted). On `SyntaxError` or decode
    failure, leaves the existing *index* untouched and returns `(None, error_message)`.
    """
    resolved_root = index.root.resolve()
    resolved_file = file_path.resolve()
    try:
        rel_posix = resolved_file.relative_to(resolved_root).as_posix()
    except ValueError:
        rel_posix = file_path.name
    module_name = _module_name_for_path(file_path, resolved_root, rel_posix=rel_posix)

    file_size = 0
    file_mtime_ns = 0
    file_sha256 = ""

    if source is None:
        if not resolved_file.is_file():
            old_mod = index.modules.pop(module_name, None)
            if old_mod is not None:
                for old_fn in old_mod.functions:
                    index.functions.pop(old_fn.qualname, None)
                for old_cls in old_mod.classes:
                    index.classes.pop(old_cls, None)
                index.files_scanned = len(index.modules)
                _build_class_hierarchy(index)
            return None, None
        try:
            st = resolved_file.stat()
            file_size = st.st_size
            file_mtime_ns = st.st_mtime_ns
            if file_size > config.max_file_size_bytes:
                return None, f"Skipped file exceeding {config.max_file_size_bytes} bytes"
            raw_bytes = resolved_file.read_bytes()
            text = raw_bytes.decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            return None, str(exc)
        if config.use_cache and not is_unsaved:
            file_sha256 = compute_source_sha256(raw_bytes)
    else:
        raw_bytes = source.encode("utf-8")
        file_size = len(raw_bytes)
        if file_size > config.max_file_size_bytes:
            return None, f"Skipped file exceeding {config.max_file_size_bytes} bytes"
        text = source
        if config.use_cache and not is_unsaved:
            try:
                if resolved_file.is_file():
                    st = resolved_file.stat()
                    file_mtime_ns = st.st_mtime_ns
            except OSError:
                file_mtime_ns = 0
            file_sha256 = compute_source_sha256(raw_bytes)

    try:
        tree = ast.parse(text, filename=str(resolved_file))
    except SyntaxError as exc:
        return None, f"SyntaxError at line {exc.lineno}: {exc.msg}"

    # Remove only the old module's symbol entries after AST parsing succeeds.
    old_mod = index.modules.pop(module_name, None)
    if old_mod is not None:
        for old_fn in old_mod.functions:
            index.functions.pop(old_fn.qualname, None)
        for old_cls in old_mod.classes:
            index.classes.pop(old_cls, None)

    mod = ModuleInfo(
        module_name=module_name,
        file=resolved_file,
        rel_posix=rel_posix,
        source=text,
        lines=tuple(text.splitlines()),
        tree=tree,
        suppressions=parse_inline_suppressions(text),
        file_sha256=file_sha256,
        file_size=file_size,
        file_mtime_ns=file_mtime_ns,
    )
    _collect_module_symbols(mod, index)
    mod.raw_imports = dict(mod.imports)
    index.modules[module_name] = mod

    # Refresh cross-module import aliases without re-parsing any other module.
    for other_mod in index.modules.values():
        if other_mod.raw_imports:
            other_mod.imports = dict(other_mod.raw_imports)
    _resolve_star_imports(index)
    _resolve_sibling_imports(index)
    _resolve_package_reexports(index)

    _finalize_class_metadata(index)
    _resolve_function_return_types(index)
    _build_class_hierarchy(index)

    extra_offloads = frozenset(config.offload_functions)
    mod_limiters = _build_mod_limiter_name_set(mod)
    ordered_fns = sorted(mod.functions, key=lambda f: (f.name != "__init__", f.is_async))
    for fn in ordered_fns:
        cls_info = mod.classes.get(fn.class_qualname) if fn.class_qualname else None
        _FunctionBodyCollector(
            mod,
            fn,
            cls_info,
            extra_offloads,
            index,
            mod_limiter_names=mod_limiters,
        ).collect()

    for other_mod in index.modules.values():
        if other_mod is not mod and other_mod.from_cache:
            _refresh_cached_module_bindings(other_mod, index)

    index.files_scanned = len(index.modules)
    return mod, None


def _collect_module_symbols(mod: ModuleInfo, index: ProjectIndex) -> None:
    if mod.tree is None:
        return
    for stmt in mod.tree.body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                bound = alias.asname or alias.name.split(".")[0]
                mod.imports[bound] = alias.name if alias.asname else alias.name.split(".")[0]
        elif isinstance(stmt, ast.ImportFrom):
            base_mod = _resolve_relative_import(
                mod.module_name,
                stmt.module,
                stmt.level,
                is_package_init=(mod.file.name == "__init__.py"),
            )
            for alias in stmt.names:
                if alias.name == "*":
                    if base_mod:
                        mod.star_imports.append(base_mod)
                    continue
                bound = alias.asname or alias.name
                target = f"{base_mod}.{alias.name}" if base_mod else alias.name
                mod.imports[bound] = target
                mod.public_names.add(bound)
                if mod.file.name == "__init__.py":
                    mod.reexports[bound] = target
        elif isinstance(stmt, ast.Assign):
            if (
                len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
                and stmt.targets[0].id == "__all__"
                and isinstance(stmt.value, (ast.List, ast.Tuple, ast.Set))
            ):
                all_names = [
                    elt.value
                    for elt in stmt.value.elts
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                ]
                mod.dunder_all = tuple(all_names)
            for assign_target in stmt.targets:
                if isinstance(assign_target, ast.Name):
                    mod.public_names.add(assign_target.id)
            if isinstance(stmt.value, ast.Call):
                raw = expr_to_dotted(stmt.value.func)
                if raw:
                    resolved = _resolve_dotted(raw, mod.imports, mod.module_name)
                    for assign_target in stmt.targets:
                        if isinstance(assign_target, ast.Name):
                            mod.module_var_types[assign_target.id] = resolved
        elif isinstance(stmt, ast.AnnAssign):
            ann = _annotation_to_dotted(stmt.annotation)
            if ann and isinstance(stmt.target, ast.Name):
                mod.public_names.add(stmt.target.id)
                mod.module_var_types[stmt.target.id] = _resolve_dotted(
                    ann, mod.imports, mod.module_name
                )
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            mod.public_names.add(stmt.name)
            _register_function(mod, index, stmt, parent_qualname=mod.module_name, class_qual=None)
        elif isinstance(stmt, ast.ClassDef):
            mod.public_names.add(stmt.name)
            _register_class(mod, index, stmt)


def _decorator_dotted_names(
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
    imports: dict[str, str],
    module_name: str,
) -> list[str]:
    out: list[str] = []
    for dec in fn_node.decorator_list:
        raw = expr_to_dotted(dec)
        if raw:
            out.append(_resolve_dotted(raw, imports, module_name))
            out.append(raw)
    return out


def _is_property_fn(
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
    imports: dict[str, str],
    module_name: str,
) -> bool:
    names = _decorator_dotted_names(fn_node, imports, module_name)
    return any(
        n in {"property", "builtins.property", "cached_property", "functools.cached_property"}
        or n.endswith(".cached_property")
        for n in names
    )


def _is_abstract_fn(
    fn_node: ast.FunctionDef | ast.AsyncFunctionDef,
    imports: dict[str, str],
    module_name: str,
) -> bool:
    names = _decorator_dotted_names(fn_node, imports, module_name)
    return any(
        n in {"abstractmethod", "abc.abstractmethod"} or n.endswith(".abstractmethod")
        for n in names
    )


def _finalize_class_metadata(index: ProjectIndex) -> None:
    """Re-resolve class bases and extract Protocol/ABC/property metadata after imports settle."""
    for mod in index.modules.values():
        for cls_info in mod.classes.values():
            cls_node = cls_info._raw_node
            if cls_node is None:
                # Re-resolve bases for cached classes using current cross-file imports.
                if cls_info.raw_bases:
                    cls_info.bases = tuple(
                        _resolve_dotted(raw, mod.imports, mod.module_name)
                        for raw in cls_info.raw_bases
                    )
                index.property_names.update(cls_info.properties.keys())
                continue
            bases: list[str] = []
            raw_bases: list[str] = []
            is_proto = False
            is_abc = False
            for base in cls_node.bases:
                raw = expr_to_dotted(base)
                if not raw:
                    continue
                raw_bases.append(raw)
                resolved = _resolve_dotted(raw, mod.imports, mod.module_name)
                bases.append(resolved)
                if raw in {
                    "Protocol",
                    "typing.Protocol",
                    "typing_extensions.Protocol",
                } or resolved.endswith(".Protocol"):
                    is_proto = True
                if raw in {"ABC", "abc.ABC"} or resolved in {"abc.ABC", "abc.ABCMeta"}:
                    is_abc = True
            for kw in cls_node.keywords:
                if kw.arg == "metaclass":
                    mraw = expr_to_dotted(kw.value)
                    if mraw and mraw.endswith("ABCMeta"):
                        is_abc = True

            abstract_set: set[str] = set()
            for item in cls_node.body:
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    types = _annotation_to_types(item.annotation, mod.imports, mod.module_name)
                    if types:
                        cls_info.attr_types[item.target.id] = types[0]
                        cls_info.attr_type_union[item.target.id] = types
                elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if _is_abstract_fn(item, mod.imports, mod.module_name):
                        is_abc = True
                        abstract_set.add(item.name)
                    elif is_proto and not item.name.startswith("__"):
                        abstract_set.add(item.name)
                    if _is_property_fn(item, mod.imports, mod.module_name):
                        cls_info.properties[item.name] = f"{cls_info.qualname}.{item.name}"

            cls_info.bases = tuple(bases)
            cls_info.raw_bases = tuple(raw_bases)
            cls_info.is_protocol = is_proto
            cls_info.is_abc = is_abc
            cls_info.abstract_methods = frozenset(abstract_set)
            cls_info._raw_node = None
            index.property_names.update(cls_info.properties.keys())


_NORETURN_ANNOTATIONS: frozenset[str] = frozenset(
    {
        "NoReturn",
        "Never",
        "typing.NoReturn",
        "typing.Never",
        "typing_extensions.NoReturn",
        "typing_extensions.Never",
    }
)


def _resolve_function_return_types(index: ProjectIndex) -> None:
    """Populate `FunctionInfo.return_types` and `is_noreturn` from annotations and returns."""
    # Pass 1: explicit return annotations.
    for mod in index.modules.values():
        for fn in mod.functions:
            if fn.node is not None and fn.node.returns is not None:
                raw_returns = _unwrap_type_ast(fn.node.returns)
                if len(raw_returns) == 1:
                    raw_ret = raw_returns[0]
                    res_ret = _resolve_dotted(raw_ret, mod.imports, mod.module_name)
                    if raw_ret in _NORETURN_ANNOTATIONS or res_ret in _NORETURN_ANNOTATIONS:
                        fn.is_noreturn = True
                fn.return_types = _annotation_to_types(
                    fn.node.returns, mod.imports, mod.module_name
                )

    # Pass 2: simple single-type constructor returns for unannotated functions.
    for mod in index.modules.values():
        for fn in mod.functions:
            if fn.return_types or fn.node is None:
                continue
            returned_sets: list[tuple[str, ...]] = []
            stack: list[ast.AST] = list(fn.node.body)
            has_ambiguous = False
            while stack:
                cur = stack.pop()
                if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                if isinstance(cur, ast.Return) and cur.value is not None:
                    val = cur.value.value if isinstance(cur.value, ast.Await) else cur.value
                    if isinstance(val, ast.Constant) and val.value is None:
                        continue
                    if isinstance(val, ast.Call):
                        raw = expr_to_dotted(val.func)
                        if not raw:
                            has_ambiguous = True
                            break
                        resolved = _resolve_dotted(raw, mod.imports, mod.module_name)
                        if resolved in _KNOWN_FACTORY_RETURN_TYPES:
                            returned_sets.append((_KNOWN_FACTORY_RETURN_TYPES[resolved],))
                        elif resolved in index.functions and index.functions[resolved].return_types:
                            returned_sets.append(index.functions[resolved].return_types)
                        elif resolved in index.classes or "." in resolved:
                            returned_sets.append((resolved,))
                        else:
                            has_ambiguous = True
                            break
                    else:
                        has_ambiguous = True
                        break
                    continue
                stack.extend(ast.iter_child_nodes(cur))

            if not has_ambiguous and returned_sets:
                first_set = set(returned_sets[0])
                if all(set(s) == first_set for s in returned_sets):
                    fn.return_types = returned_sets[0]


_MAX_PROTOCOL_FANOUT = 8


def _all_class_members(cls_info: ClassInfo, index: ProjectIndex) -> set[str]:
    members: set[str] = (
        set(cls_info.methods.keys())
        | set(cls_info.properties.keys())
        | set(cls_info.attr_types.keys())
    )
    visited: set[str] = {cls_info.qualname}
    stack = list(cls_info.bases)
    while stack:
        base = stack.pop()
        if base in visited:
            continue
        visited.add(base)
        base_cls = index.classes.get(base)
        if base_cls is None:
            continue
        members |= (
            set(base_cls.methods.keys())
            | set(base_cls.properties.keys())
            | set(base_cls.attr_types.keys())
        )
        stack.extend(base_cls.bases)
    return members


def _has_transitive_base(cls_qual: str, target_base: str, index: ProjectIndex) -> bool:
    visited: set[str] = {cls_qual}
    stack = list(index.classes[cls_qual].bases) if cls_qual in index.classes else []
    while stack:
        base = stack.pop()
        if base == target_base:
            return True
        if base in visited:
            continue
        visited.add(base)
        base_cls = index.classes.get(base)
        if base_cls is not None:
            stack.extend(base_cls.bases)
    return False


def _build_class_hierarchy(index: ProjectIndex) -> None:
    """Populate `index.subclasses` and `index.protocol_implementors` deterministically."""
    subclasses: dict[str, list[str]] = {}
    for cls_qual, cls_info in index.classes.items():
        for base in cls_info.bases:
            subclasses.setdefault(base, []).append(cls_qual)
    for children in subclasses.values():
        children.sort()
    index.subclasses = subclasses

    # Memoize inherited members & ancestors once per class: O(C * depth) instead of O(P * C).
    members_memo: dict[str, frozenset[str]] = {}
    ancestors_memo: dict[str, frozenset[str]] = {}

    def _compute_closure(cls_qual: str) -> tuple[frozenset[str], frozenset[str]]:
        if cls_qual in members_memo:
            return members_memo[cls_qual], ancestors_memo[cls_qual]
        cls_info = index.classes.get(cls_qual)
        if cls_info is None:
            return frozenset(), frozenset()
        members: set[str] = (
            set(cls_info.methods.keys())
            | set(cls_info.properties.keys())
            | set(cls_info.attr_types.keys())
        )
        ancestors: set[str] = set()
        visited: set[str] = {cls_qual}
        stack = list(cls_info.bases)
        while stack:
            base = stack.pop()
            if base in visited:
                continue
            visited.add(base)
            ancestors.add(base)
            base_cls = index.classes.get(base)
            if base_cls is not None:
                members.update(base_cls.methods.keys())
                members.update(base_cls.properties.keys())
                members.update(base_cls.attr_types.keys())
                stack.extend(base_cls.bases)
        m_frozen = frozenset(members)
        a_frozen = frozenset(ancestors)
        members_memo[cls_qual] = m_frozen
        ancestors_memo[cls_qual] = a_frozen
        return m_frozen, a_frozen

    sorted_classes = sorted(index.classes)
    concrete_by_member: dict[str, list[str]] = {}
    for cand_qual in sorted_classes:
        cand_cls = index.classes[cand_qual]
        if cand_cls.is_protocol:
            continue
        m_set, _ = _compute_closure(cand_qual)
        for member in m_set:
            concrete_by_member.setdefault(member, []).append(cand_qual)

    proto_impls: dict[str, list[str]] = {}
    for cls_qual in sorted_classes:
        cls_info = index.classes[cls_qual]
        if not cls_info.is_protocol:
            continue
        proto_members, _ = _compute_closure(cls_qual)
        required = {
            m
            for m in proto_members
            if not (m.startswith("__") and m.endswith("__")) or m == "__call__"
        }
        if not required:
            proto_impls[cls_qual] = []
            continue

        # Iterate only classes possessing the rarest required member (already sorted by cand_qual).
        anchor_list = min(
            (concrete_by_member.get(m, []) for m in required),
            key=len,
        )
        if not anchor_list:
            proto_impls[cls_qual] = []
            continue

        impls: list[str] = []
        for cand_qual in anchor_list:
            if cand_qual == cls_qual:
                continue
            cand_cls = index.classes[cand_qual]
            cand_members = members_memo[cand_qual]
            if required.issubset(cand_members) and (
                cls_qual in ancestors_memo[cand_qual] or not cand_cls.is_abc
            ):
                impls.append(cand_qual)
                if len(impls) >= _MAX_PROTOCOL_FANOUT:
                    break
        proto_impls[cls_qual] = impls
    index.protocol_implementors = proto_impls


def _register_class(mod: ModuleInfo, index: ProjectIndex, cls_node: ast.ClassDef) -> None:
    cls_qual = f"{mod.module_name}.{cls_node.name}"
    bases: list[str] = []
    for base in cls_node.bases:
        raw = expr_to_dotted(base)
        if raw:
            bases.append(_resolve_dotted(raw, mod.imports, mod.module_name))

    class_level_limiter = any(
        _check_limiter_reference(item, mod.imports)
        for item in cls_node.body
        if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    )
    cls_info = ClassInfo(
        qualname=cls_qual,
        name=cls_node.name,
        module_name=mod.module_name,
        bases=tuple(bases),
        has_async_limiter=class_level_limiter,
        _raw_node=cls_node,
    )

    for item in cls_node.body:
        if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            ann = _annotation_to_dotted(item.annotation)
            if ann:
                cls_info.attr_types[item.target.id] = _resolve_dotted(
                    ann, mod.imports, mod.module_name
                )
        elif isinstance(item, ast.Assign) and isinstance(item.value, ast.Call):
            raw = expr_to_dotted(item.value.func)
            if raw:
                resolved = _resolve_dotted(raw, mod.imports, mod.module_name)
                for target in item.targets:
                    if isinstance(target, ast.Name):
                        cls_info.attr_types[target.id] = resolved
        elif isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn_info = _register_function(
                mod,
                index,
                item,
                parent_qualname=cls_qual,
                class_qual=cls_qual,
            )
            cls_info.methods[item.name] = fn_info.qualname

    mod.classes[cls_qual] = cls_info
    index.classes[cls_qual] = cls_info


def _register_function(
    mod: ModuleInfo,
    index: ProjectIndex,
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    parent_qualname: str,
    class_qual: str | None,
) -> FunctionInfo:
    qualname = f"{parent_qualname}.{node.name}"
    is_async = isinstance(node, ast.AsyncFunctionDef)
    fn_info = FunctionInfo(
        qualname=qualname,
        name=node.name,
        module_name=mod.module_name,
        file=mod.file,
        rel_posix=mod.rel_posix,
        line=node.lineno,
        col=node.col_offset + 1,
        is_async=is_async,
        is_async_generator=is_async and _has_direct_yield(node),
        is_async_context_manager=is_async and _has_async_cm_decorator(node, mod.imports),
        class_qualname=class_qual,
        node=node,
    )
    mod.functions.append(fn_info)
    index.functions[qualname] = fn_info

    # Register nested functions anywhere inside this function's own scope (if/try/with/for).
    stack: list[ast.AST] = list(node.body)
    while stack:
        current = stack.pop()
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _register_function(
                mod,
                index,
                current,
                parent_qualname=f"{qualname}.<locals>",
                class_qual=None,
            )
            continue
        if isinstance(current, ast.ClassDef):
            continue
        stack.extend(ast.iter_child_nodes(current))
    return fn_info


def _resolve_star_imports(index: ProjectIndex) -> None:
    """Resolve `from mod import *` for project modules respecting `__all__`."""
    for mod in index.modules.values():
        for src_mod_name in mod.star_imports:
            src_mod = index.modules.get(src_mod_name)
            if src_mod is None:
                continue
            exported = (
                src_mod.dunder_all
                if src_mod.dunder_all is not None
                else tuple(n for n in src_mod.public_names if not n.startswith("_"))
            )
            for name in exported:
                if name in mod.imports:
                    continue
                if name in src_mod.imports:
                    target = src_mod.imports[name]
                else:
                    target = f"{src_mod_name}.{name}"
                mod.imports[name] = target
                if mod.file.name == "__init__.py":
                    mod.reexports[name] = target


def _resolve_sibling_imports(index: ProjectIndex) -> None:
    """Resolve top-level sibling module imports when scanning from an ancestor directory."""
    module_prefixes: set[str] = set()
    for mod_name in index.modules:
        pos = mod_name.find(".")
        while pos != -1:
            module_prefixes.add(mod_name[:pos])
            pos = mod_name.find(".", pos + 1)

    for mod in index.modules.values():
        if mod.file.name == "__init__.py":
            pkg_prefix = mod.module_name
        elif "." in mod.module_name:
            pkg_prefix = mod.module_name.rsplit(".", maxsplit=1)[0]
        else:
            continue

        if not pkg_prefix:
            continue

        for alias, target in list(mod.imports.items()):
            if target in index.modules or target in index.functions or target in index.classes:
                continue
            candidate = f"{pkg_prefix}.{target}"
            if (
                candidate in index.modules
                or candidate in module_prefixes
                or candidate in index.functions
                or candidate in index.classes
            ):
                mod.imports[alias] = candidate


def _resolve_package_reexports(index: ProjectIndex) -> None:
    reexport_map: dict[str, str] = {}
    for mod_name, mod in index.modules.items():
        if mod.file.name == "__init__.py":
            for exported_name, target in mod.reexports.items():
                reexport_map[f"{mod_name}.{exported_name}"] = target

    if not reexport_map:
        return

    # Flatten multi-hop chained re-exports safely (cycle-protected).
    for key in list(reexport_map):
        cur = reexport_map[key]
        seen = {key}
        for _ in range(10):
            if cur in reexport_map and cur not in seen:
                seen.add(cur)
                cur = reexport_map[cur]
            else:
                break
        reexport_map[key] = cur

    for mod in index.modules.values():
        for alias, target in list(mod.imports.items()):
            if target in reexport_map:
                mod.imports[alias] = reexport_map[target]


def _refresh_cached_module_bindings(mod: ModuleInfo, index: ProjectIndex) -> None:
    """Refresh cross-file DI/factory return types and call candidates for a cached module."""
    for fn in mod.functions:
        for param_name, dep_factory in fn.param_depends.items():
            dep_fn = index.functions.get(dep_factory)
            if dep_fn is not None and dep_fn.return_types:
                fn.local_type_union[param_name] = dep_fn.return_types
                fn.local_types[param_name] = dep_fn.return_types[0]

        for var_name, call_cands in fn.var_call_bindings.items():
            updated_types: list[str] = []
            for cand in call_cands:
                target_fn = index.functions.get(cand)
                if target_fn is not None and target_fn.return_types:
                    for rt in target_fn.return_types:
                        if rt not in updated_types:
                            updated_types.append(rt)
            if updated_types:
                fn.local_type_union[var_name] = tuple(updated_types)
                fn.local_types[var_name] = updated_types[0]

        refreshed_calls: list[CallSite] = []
        for call in fn.calls:
            cands = list(call.resolved_candidates)
            if call.receiver_var and call.method_name and call.receiver_var in fn.local_type_union:
                for var_t in fn.local_type_union[call.receiver_var]:
                    cand = f"{var_t}.{call.method_name}"
                    if cand not in cands:
                        cands.insert(0, cand)
            raw_head = call.callee_raw.split(".", maxsplit=1)[0]
            if (
                raw_head in mod.imports
                and raw_head not in fn.local_types
                and raw_head not in fn.local_type_union
            ):
                base = mod.imports[raw_head]
                tail = call.callee_raw.split(".", maxsplit=1)[1] if "." in call.callee_raw else ""
                imp_cand = f"{base}.{tail}" if tail else base
                if imp_cand not in cands:
                    cands.insert(0, imp_cand)
            refreshed_calls.append(
                CallSite(
                    callee_raw=call.callee_raw,
                    resolved_candidates=tuple(cands),
                    line=call.line,
                    col=call.col,
                    end_line=call.end_line,
                    end_col=call.end_col,
                    expression=call.expression,
                    is_awaited=call.is_awaited,
                    is_offloaded=call.is_offloaded,
                    in_for_iter=call.in_for_iter,
                    in_except_handler=call.in_except_handler,
                    is_bare_stmt=call.is_bare_stmt,
                    is_returned=call.is_returned,
                    receiver_var=call.receiver_var,
                    method_name=call.method_name,
                )
            )
        fn.calls = refreshed_calls


def _serialize_cached_module(mod: ModuleInfo, config_key: str) -> dict[str, Any]:
    """Serialize *mod* metadata and raw intra diagnostics into a JSON-safe dictionary."""
    classes_payload = {
        cls_qual: {
            "qualname": c.qualname,
            "name": c.name,
            "module_name": c.module_name,
            "bases": list(c.bases),
            "raw_bases": list(c.raw_bases),
            "methods": c.methods,
            "attr_types": c.attr_types,
            "attr_type_union": {k: list(v) for k, v in c.attr_type_union.items()},
            "properties": c.properties,
            "abstract_methods": sorted(c.abstract_methods),
            "is_protocol": c.is_protocol,
            "is_abc": c.is_abc,
            "has_async_limiter": c.has_async_limiter,
        }
        for cls_qual, c in mod.classes.items()
    }
    functions_payload = [
        {
            "qualname": fn.qualname,
            "name": fn.name,
            "module_name": fn.module_name,
            "line": fn.line,
            "col": fn.col,
            "is_async": fn.is_async,
            "is_async_generator": fn.is_async_generator,
            "is_async_context_manager": fn.is_async_context_manager,
            "class_qualname": fn.class_qualname,
            "local_types": fn.local_types,
            "local_type_union": {k: list(v) for k, v in fn.local_type_union.items()},
            "return_types": list(fn.return_types),
            "param_depends": fn.param_depends,
            "local_partials": {k: list(v) for k, v in fn.local_partials.items()},
            "var_call_bindings": {k: list(v) for k, v in fn.var_call_bindings.items()},
            "has_async_limiter": fn.has_async_limiter,
            "is_noreturn": fn.is_noreturn,
            "calls": [
                {
                    "callee_raw": call.callee_raw,
                    "resolved_candidates": list(call.resolved_candidates),
                    "line": call.line,
                    "col": call.col,
                    "end_line": call.end_line,
                    "end_col": call.end_col,
                    "expression": call.expression,
                    "is_awaited": call.is_awaited,
                    "is_offloaded": call.is_offloaded,
                    "in_for_iter": call.in_for_iter,
                    "in_except_handler": call.in_except_handler,
                    "is_bare_stmt": call.is_bare_stmt,
                    "is_returned": call.is_returned,
                    "receiver_var": call.receiver_var,
                    "method_name": call.method_name,
                }
                for call in fn.calls
            ],
        }
        for fn in mod.functions
    ]
    intra_payload = [
        {
            "rule_id": d.rule_id,
            "line": d.line,
            "col": d.col,
            "end_line": d.end_line,
            "end_col": d.end_col,
            "message": d.message,
            "symbol": d.symbol,
            "suggestion": d.suggestion,
            "expression": d.expression,
            "enclosing_qualname": d.enclosing_qualname,
            "noreturn_call_groups": [list(g) for g in d.noreturn_call_groups],
        }
        for d in (mod.cached_intra_diagnostics or ())
    ]
    return {
        "schema_version": CACHE_SCHEMA_VERSION,
        "rel_posix": mod.rel_posix,
        "file_sha256": mod.file_sha256,
        "file_size": mod.file_size,
        "file_mtime_ns": mod.file_mtime_ns,
        "config_key": config_key,
        "module": {
            "raw_imports": mod.raw_imports,
            "reexports": mod.reexports,
            "star_imports": mod.star_imports,
            "dunder_all": list(mod.dunder_all) if mod.dunder_all is not None else None,
            "public_names": sorted(mod.public_names),
            "module_var_types": mod.module_var_types,
            "suppressions": {
                "ignore_all": sorted(mod.suppressions.ignore_all_lines),
                "by_line": {
                    str(k): sorted(v) for k, v in mod.suppressions.ignore_rules_by_line.items()
                },
            },
            "classes": classes_payload,
            "functions": functions_payload,
            "intra_diagnostics": intra_payload,
        },
    }


def _deserialize_cached_module(
    data: dict[str, Any],
    file_path: Path,
    rel_posix: str,
    module_name: str,
    index: ProjectIndex,
) -> ModuleInfo | None:
    """Reconstruct `ModuleInfo`, classes, and functions from validated JSON cache."""
    try:
        mdata = data["module"]
        sup_raw = mdata["suppressions"]
        suppressions = LineSuppressions(
            ignore_all_lines=frozenset(int(x) for x in sup_raw["ignore_all"]),
            ignore_rules_by_line={
                int(k): frozenset(str(r) for r in v) for k, v in sup_raw["by_line"].items()
            },
        )
        raw_imports = {str(k): str(v) for k, v in mdata["raw_imports"].items()}
        dunder_all_raw = mdata.get("dunder_all")
        dunder_all = tuple(str(x) for x in dunder_all_raw) if dunder_all_raw is not None else None

        classes: dict[str, ClassInfo] = {}
        for cls_qual, cdata in mdata["classes"].items():
            cls_info = ClassInfo(
                qualname=str(cdata["qualname"]),
                name=str(cdata["name"]),
                module_name=module_name,
                bases=tuple(str(x) for x in cdata["bases"]),
                raw_bases=tuple(str(x) for x in cdata.get("raw_bases", ())),
                methods={str(k): str(v) for k, v in cdata["methods"].items()},
                attr_types={str(k): str(v) for k, v in cdata["attr_types"].items()},
                attr_type_union={
                    str(k): tuple(str(x) for x in v) for k, v in cdata["attr_type_union"].items()
                },
                properties={str(k): str(v) for k, v in cdata["properties"].items()},
                abstract_methods=frozenset(str(x) for x in cdata["abstract_methods"]),
                is_protocol=bool(cdata["is_protocol"]),
                is_abc=bool(cdata["is_abc"]),
                has_async_limiter=bool(cdata["has_async_limiter"]),
            )
            classes[cls_qual] = cls_info

        functions: list[FunctionInfo] = []
        for fdata in mdata["functions"]:
            calls = [
                CallSite(
                    callee_raw=str(cd["callee_raw"]),
                    resolved_candidates=tuple(str(x) for x in cd["resolved_candidates"]),
                    line=int(cd["line"]),
                    col=int(cd["col"]),
                    end_line=int(cd["end_line"]) if cd["end_line"] is not None else None,
                    end_col=int(cd["end_col"]) if cd["end_col"] is not None else None,
                    expression=str(cd["expression"]),
                    is_awaited=bool(cd["is_awaited"]),
                    is_offloaded=bool(cd["is_offloaded"]),
                    in_for_iter=bool(cd["in_for_iter"]),
                    in_except_handler=bool(cd["in_except_handler"]),
                    is_bare_stmt=bool(cd["is_bare_stmt"]),
                    is_returned=bool(cd["is_returned"]),
                    receiver_var=(
                        str(cd["receiver_var"]) if cd["receiver_var"] is not None else None
                    ),
                    method_name=str(cd["method_name"]) if cd["method_name"] is not None else None,
                )
                for cd in fdata["calls"]
            ]
            fn = FunctionInfo(
                qualname=str(fdata["qualname"]),
                name=str(fdata["name"]),
                module_name=module_name,
                file=file_path,
                rel_posix=rel_posix,
                line=int(fdata["line"]),
                col=int(fdata["col"]),
                is_async=bool(fdata["is_async"]),
                is_async_generator=bool(fdata["is_async_generator"]),
                is_async_context_manager=bool(fdata["is_async_context_manager"]),
                class_qualname=(
                    str(fdata["class_qualname"]) if fdata["class_qualname"] is not None else None
                ),
                node=None,
                calls=calls,
                local_types={str(k): str(v) for k, v in fdata["local_types"].items()},
                local_type_union={
                    str(k): tuple(str(x) for x in v) for k, v in fdata["local_type_union"].items()
                },
                return_types=tuple(str(x) for x in fdata["return_types"]),
                param_depends={str(k): str(v) for k, v in fdata["param_depends"].items()},
                local_partials={
                    str(k): tuple(str(x) for x in v) for k, v in fdata["local_partials"].items()
                },
                var_call_bindings={
                    str(k): tuple(str(x) for x in v)
                    for k, v in fdata.get("var_call_bindings", {}).items()
                },
                has_async_limiter=bool(fdata["has_async_limiter"]),
                is_noreturn=bool(fdata.get("is_noreturn", False)),
            )
            functions.append(fn)

        intra_diags = [
            RawIntraDiagnostic(
                rule_id=str(item["rule_id"]),
                line=int(item["line"]),
                col=int(item["col"]),
                end_line=int(item["end_line"]) if item["end_line"] is not None else None,
                end_col=int(item["end_col"]) if item["end_col"] is not None else None,
                message=str(item["message"]),
                symbol=str(item["symbol"]) if item["symbol"] is not None else None,
                suggestion=str(item["suggestion"]) if item["suggestion"] is not None else None,
                expression=str(item["expression"]),
                enclosing_qualname=str(item["enclosing_qualname"]),
                noreturn_call_groups=tuple(
                    tuple(str(x) for x in g) for g in item.get("noreturn_call_groups", ())
                ),
            )
            for item in mdata["intra_diagnostics"]
        ]
    except (KeyError, TypeError, ValueError):
        return None

    for cls_qual, cls_info in classes.items():
        index.classes[cls_qual] = cls_info
    for fn in functions:
        index.functions[fn.qualname] = fn

    return ModuleInfo(
        module_name=module_name,
        file=file_path,
        rel_posix=rel_posix,
        source="",
        lines=(),
        tree=None,
        suppressions=suppressions,
        imports=dict(raw_imports),
        raw_imports=raw_imports,
        reexports={str(k): str(v) for k, v in mdata["reexports"].items()},
        star_imports=[str(x) for x in mdata["star_imports"]],
        dunder_all=dunder_all,
        public_names={str(x) for x in mdata["public_names"]},
        module_var_types={str(k): str(v) for k, v in mdata["module_var_types"].items()},
        classes=classes,
        functions=functions,
        from_cache=True,
        cached_intra_diagnostics=intra_diags,
    )
