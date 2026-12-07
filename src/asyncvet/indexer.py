"""Safe, read-only AST indexer for Python modules, classes, functions, and call sites."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

from asyncvet.config import AsyncVetConfig, LineSuppressions, parse_inline_suppressions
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
    receiver_type: str | None = None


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
    node: ast.FunctionDef | ast.AsyncFunctionDef
    calls: list[CallSite] = field(default_factory=list)
    local_types: dict[str, str] = field(default_factory=dict)
    has_async_limiter: bool = False
    is_abstract: bool = False


@dataclass(slots=True)
class ClassInfo:
    """Indexed class definition and attribute type hints."""

    qualname: str
    name: str
    module_name: str
    bases: tuple[str, ...]
    methods: dict[str, str] = field(default_factory=dict)  # method_name -> func_qualname
    attr_types: dict[str, str] = field(default_factory=dict)  # attr_name -> qualified type
    has_async_limiter: bool = False
    is_protocol: bool = False
    is_abc: bool = False


@dataclass(slots=True)
class ModuleInfo:
    """Indexed Python source module."""

    module_name: str
    file: Path
    rel_posix: str
    source: str
    lines: tuple[str, ...]
    tree: ast.Module
    suppressions: LineSuppressions
    imports: dict[str, str] = field(default_factory=dict)  # alias -> qualified module/symbol
    reexports: dict[str, str] = field(default_factory=dict)  # exported name -> target qualname
    star_imports: list[str] = field(default_factory=list)
    dunder_all: tuple[str, ...] | None = None
    public_names: set[str] = field(default_factory=set)
    module_var_types: dict[str, str] = field(default_factory=dict)
    classes: dict[str, ClassInfo] = field(default_factory=dict)
    functions: list[FunctionInfo] = field(default_factory=list)


@dataclass(slots=True)
class ProjectIndex:
    """AST facts for all scanned files, with a cache for inferred interface targets."""

    root: Path
    modules: dict[str, ModuleInfo] = field(default_factory=dict)
    functions: dict[str, FunctionInfo] = field(default_factory=dict)
    classes: dict[str, ClassInfo] = field(default_factory=dict)
    parse_errors: list[tuple[Path, str]] = field(default_factory=list)
    files_scanned: int = 0
    interface_dispatch: dict[tuple[str, str], tuple[str, ...]] = field(default_factory=dict)


def _module_name_for_path(file_path: Path, root: Path) -> str:
    """Derive a deterministic dotted module name, stripping `src/` layout prefix."""
    resolved_file = file_path.resolve()
    resolved_root = root.resolve()
    try:
        rel = resolved_file.relative_to(resolved_root)
    except ValueError:
        rel = Path(resolved_file.name)

    parts = list(rel.parts)
    if parts and parts[0] == "src" and len(parts) > 1:
        parts = parts[1:]

    if parts:
        last = parts[-1]
        if last == "__init__.py":
            parts = parts[:-1]
        elif last.endswith(".py"):
            parts[-1] = last[:-3]

    cleaned = [p for p in parts if p]
    return ".".join(cleaned) if cleaned else resolved_file.stem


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

    def _rel_posix(path: Path) -> str:
        try:
            return path.resolve().relative_to(resolved_root).as_posix()
        except ValueError:
            return path.name

    def _walk(directory: Path) -> None:
        try:
            real_dir = directory.resolve()
        except OSError:
            return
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
            rel = _rel_posix(entry)
            if config.is_excluded(rel, entry.name):
                continue
            if entry.is_dir():
                _walk(entry)
            elif entry.is_file() and entry.suffix == ".py":
                try:
                    real_file = entry.resolve()
                except OSError:
                    continue
                if not real_file.is_relative_to(resolved_root):
                    continue
                if real_file not in seen_files:
                    seen_files.add(real_file)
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
            if target.is_symlink():
                try:
                    if not target.resolve().is_relative_to(resolved_root):
                        continue
                except OSError:
                    continue
            _walk(target)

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


def _annotation_to_dotted(node: ast.AST | None) -> str | None:
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.strip()
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        left = _annotation_to_dotted(node.left)
        right = _annotation_to_dotted(node.right)
        if left and left != "None":
            return left
        return right
    return expr_to_dotted(node)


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


class _FunctionBodyCollector(ast.NodeVisitor):
    """Collect calls and local type bindings inside one function scope."""

    def __init__(
        self,
        module: ModuleInfo,
        fn_info: FunctionInfo,
        class_info: ClassInfo | None,
        extra_offloads: frozenset[str],
    ) -> None:
        self.module = module
        self.fn_info = fn_info
        self.class_info = class_info
        self.extra_offloads = extra_offloads
        self._awaited_calls: set[int] = set()
        self._offloaded_nodes: set[int] = set()
        self._for_iter_calls: set[int] = set()
        self._bare_stmt_calls: set[int] = set()
        self._returned_calls: set[int] = set()
        self._except_depth = 0

    def collect(self) -> None:
        self._seed_param_types()
        for stmt in self.fn_info.node.body:
            self.visit(stmt)

    def _seed_param_types(self) -> None:
        args = self.fn_info.node.args
        all_args = [*args.posonlyargs, *args.args, *args.kwonlyargs]
        if args.vararg:
            all_args.append(args.vararg)
        if args.kwarg:
            all_args.append(args.kwarg)
        for arg in all_args:
            ann = _annotation_to_dotted(arg.annotation)
            if ann:
                self.fn_info.local_types[arg.arg] = _resolve_dotted(
                    ann, self.module.imports, self.module.module_name
                )

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        return  # Indexed separately as a child function.

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        return  # Indexed separately as a child function.

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        return  # Indexed separately.

    def visit_Assign(self, node: ast.Assign) -> None:
        inferred = self._infer_expr_type(node.value)
        if inferred:
            for target in node.targets:
                self._bind_target_type(target, inferred)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        inferred = _annotation_to_dotted(node.annotation)
        if inferred:
            resolved = _resolve_dotted(inferred, self.module.imports, self.module.module_name)
            self._bind_target_type(node.target, resolved)
        elif node.value is not None:
            val_type = self._infer_expr_type(node.value)
            if val_type:
                self._bind_target_type(node.target, val_type)
        self.generic_visit(node)

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        inferred = self._infer_expr_type(node.value)
        if inferred:
            self._bind_target_type(node.target, inferred)
        self.generic_visit(node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        return  # Deferred until invoked; only immediately-invoked lambdas run inline.

    def visit_With(self, node: ast.With) -> None:
        for item in node.items:
            if item.optional_vars is not None:
                inferred = self._infer_expr_type(item.context_expr)
                if inferred:
                    self._bind_target_type(item.optional_vars, inferred)
        self.generic_visit(node)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        for item in node.items:
            if item.optional_vars is not None:
                inferred = self._infer_expr_type(item.context_expr)
                if inferred:
                    self._bind_target_type(item.optional_vars, inferred)
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if not self.fn_info.has_async_limiter and (
            _is_async_limiter_name(node.id, self.module.imports)
            or (
                (mod_typ := self.module.module_var_types.get(node.id)) is not None
                and not mod_typ.startswith("threading.")
                and mod_typ.endswith(("Semaphore", "BoundedSemaphore", "CapacityLimiter"))
            )
        ):
            self.fn_info.has_async_limiter = True
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if not self.fn_info.has_async_limiter:
            dotted = expr_to_dotted(node)
            if dotted and _is_async_limiter_name(dotted, self.module.imports):
                self.fn_info.has_async_limiter = True
        self.generic_visit(node)

    def _bind_target_type(self, target: ast.AST, type_name: str) -> None:
        if isinstance(target, ast.Name):
            self.fn_info.local_types[target.id] = type_name
        elif (
            isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Name)
            and target.value.id == "self"
            and self.class_info is not None
        ):
            self.class_info.attr_types[target.attr] = type_name

    def _infer_expr_type(self, expr: ast.AST) -> str | None:
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Div):
            left_t = self._infer_expr_type(expr.left)
            if left_t == "pathlib.Path":
                return "pathlib.Path"
            return None
        if not isinstance(expr, ast.Call):
            if isinstance(expr, ast.Name) and expr.id in self.fn_info.local_types:
                return self.fn_info.local_types[expr.id]
            return None
        raw = expr_to_dotted(expr.func)
        if not raw:
            return None
        resolved = _resolve_dotted(raw, self.module.imports, self.module.module_name)
        # Treat common constructor calls as instantiating that type.
        if resolved == f"{self.module.module_name}.Path":
            return "pathlib.Path"
        return resolved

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
        # Handle immediately invoked lambdas `(lambda: ...)()` inline when not offloaded.
        if isinstance(node.func, ast.Lambda) and id(node) not in self._offloaded_nodes:
            self.visit(node.func.body)

        raw = expr_to_dotted(node.func) or "<call>"
        candidates = self._resolve_call_candidates(node.func)

        if not self.fn_info.has_async_limiter and _is_async_limiter_name(raw, self.module.imports):
            self.fn_info.has_async_limiter = True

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
        receiver_type: str | None = None
        if isinstance(node.func, ast.Attribute):
            method_name = node.func.attr
            if isinstance(node.func.value, ast.Name):
                receiver_var = node.func.value.id
                receiver_type = self.fn_info.local_types.get(receiver_var)
            elif (
                self.class_info is not None
                and isinstance(node.func.value, ast.Attribute)
                and isinstance(node.func.value.value, ast.Name)
                and node.func.value.value.id in {"self", "cls"}
            ):
                receiver_type = self.class_info.attr_types.get(node.func.value.attr)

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
                receiver_type=receiver_type,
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
            return ()

        if isinstance(func, ast.Name):
            name = func.id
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
                    attr_type = self.class_info.attr_types.get(attr_name)
                    if attr_type:
                        candidates.append(f"{attr_type}.{'.'.join(parts[2:])}")

            # 2. Local variable typed or bound via constructor (`client = requests.Session()`)
            if head in self.fn_info.local_types:
                var_type = self.fn_info.local_types[head]
                candidates.append(f"{var_type}.{'.'.join(parts[1:])}")
            elif head in self.module.module_var_types:
                var_type = self.module.module_var_types[head]
                candidates.append(f"{var_type}.{'.'.join(parts[1:])}")

            # 3. Imported module or symbol (`requests.get`, `httpx.Client.get`)
            if head in self.module.imports:
                base = self.module.imports[head]
                candidates.append(".".join([base, *parts[1:]]))

            # 4. Fallback project-local dotted name
            candidates.append(f"{self.module.module_name}.{raw}")
            candidates.append(raw)

        # Deduplicate preserving order.
        return tuple(dict.fromkeys(candidates))


def index_project(
    files: list[Path],
    root: Path,
    config: AsyncVetConfig,
) -> ProjectIndex:
    """Parse and index all *files* safely without executing or importing target code."""
    index = ProjectIndex(root=root.resolve())
    extra_offloads = frozenset(config.offload_functions)
    resolved_root = root.resolve()

    for file_path in files:
        try:
            size = file_path.stat().st_size
        except OSError as exc:
            index.parse_errors.append((file_path, str(exc)))
            continue

        if size > config.max_file_size_bytes:
            index.parse_errors.append(
                (file_path, f"Skipped file exceeding {config.max_file_size_bytes} bytes")
            )
            continue

        try:
            source = file_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            index.parse_errors.append((file_path, f"Unable to read UTF-8 source: {exc}"))
            continue

        try:
            tree = ast.parse(source, filename=str(file_path))
        except SyntaxError as exc:
            index.parse_errors.append((file_path, f"SyntaxError at line {exc.lineno}: {exc.msg}"))
            continue

        index.files_scanned += 1
        module_name = _module_name_for_path(file_path, resolved_root)
        try:
            rel_posix = file_path.resolve().relative_to(resolved_root).as_posix()
        except ValueError:
            rel_posix = file_path.name

        mod = ModuleInfo(
            module_name=module_name,
            file=file_path,
            rel_posix=rel_posix,
            source=source,
            lines=tuple(source.splitlines()),
            tree=tree,
            suppressions=parse_inline_suppressions(source),
        )
        _collect_module_symbols(mod, index)
        index.modules[module_name] = mod

    # Resolve star imports, sibling imports, and chained __init__.py re-exports.
    _resolve_star_imports(index)
    _resolve_sibling_imports(index)
    _resolve_package_reexports(index)

    # Collect call sites once all module symbols and classes are known.
    for mod in index.modules.values():
        for fn in mod.functions:
            cls_info = mod.classes.get(fn.class_qualname) if fn.class_qualname else None
            _FunctionBodyCollector(mod, fn, cls_info, extra_offloads).collect()

    return index


def _collect_module_symbols(mod: ModuleInfo, index: ProjectIndex) -> None:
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


def _register_class(mod: ModuleInfo, index: ProjectIndex, cls_node: ast.ClassDef) -> None:
    cls_qual = f"{mod.module_name}.{cls_node.name}"
    bases: list[str] = []
    for base in cls_node.bases:
        raw = expr_to_dotted(base)
        if raw:
            bases.append(_resolve_dotted(raw, mod.imports, mod.module_name))

    cls_info = ClassInfo(
        qualname=cls_qual,
        name=cls_node.name,
        module_name=mod.module_name,
        bases=tuple(bases),
        has_async_limiter=_check_limiter_reference(cls_node, mod.imports),
        is_protocol=any(b in {"typing.Protocol", "typing_extensions.Protocol"} for b in bases),
        is_abc="abc.ABC" in bases
        or any(
            kw.arg == "metaclass"
            and (name := expr_to_dotted(kw.value))
            and _resolve_dotted(name, mod.imports, mod.module_name) == "abc.ABCMeta"
            for kw in cls_node.keywords
        ),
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
        is_abstract=any(
            (name := expr_to_dotted(decorator))
            and _resolve_dotted(name, mod.imports, mod.module_name) == "abc.abstractmethod"
            for decorator in node.decorator_list
        ),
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
                or candidate in index.functions
                or candidate in index.classes
                or any(m.startswith(f"{candidate}.") for m in index.modules)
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
