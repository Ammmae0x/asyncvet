"""Custom AST rule schema validation, AST evaluation, and entry-point plugin discovery."""

from __future__ import annotations

import ast
import importlib.metadata
import io
import re
import tokenize
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from asyncvet.config import AsyncVetConfig, LineSuppressions
from asyncvet.indexer import ModuleInfo, ProjectIndex, expr_to_dotted, extract_snippet
from asyncvet.models import (
    Category,
    Diagnostic,
    Location,
    RuleSpec,
    Severity,
    compute_fingerprint,
)

RuleMeta = RuleSpec

_CUSTOM_RULE_ID_PATTERN = re.compile(r"^[A-Z]{2,10}\d{3,4}$")
_RESERVED_BUILTIN_PREFIX_PATTERN = re.compile(r"^AV\d+$")
_ANY_RULE_ID_RE = re.compile(r"\b[A-Z]{2,10}\d{3,4}\b", re.IGNORECASE)
_ASYNCVET_IGNORE_RE = re.compile(
    r"#\s*asyncvet\s*:\s*ignore(?:\s*\[([^\]]+)\])?",
    re.IGNORECASE,
)
_NOQA_RE = re.compile(
    r"#\s*noqa(?:\s*:\s*([^\r\n#]+))?",
    re.IGNORECASE,
)

_ALLOWED_CUSTOM_RULE_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "name",
        "severity",
        "message",
        "calls",
        "async_only",
        "async-only",
        "suggestion",
        "category",
    }
)


class PluginConfigError(ValueError):
    """Raised when custom rule or plugin configuration is invalid."""


@dataclass(frozen=True, slots=True)
class CustomRuleSpec:
    """Validated user-defined AST call-matching rule."""

    id: str
    name: str
    severity: Severity
    message: str
    calls: tuple[str, ...]
    async_only: bool = True
    suggestion: str = ""
    category: Category = Category.BLOCKING_IO

    def to_rule_spec(self) -> RuleSpec:
        """Convert this custom rule into a `RuleSpec` for unified reporting."""
        calls_preview = ", ".join(self.calls)
        return RuleSpec(
            id=self.id,
            name=self.name,
            severity=self.severity,
            category=self.category,
            summary=self.message,
            explanation=f"Custom rule `{self.id}` matching calls to: {calls_preview}.",
            bad_example=f"{self.calls[0]}(...)",
            good_example=self.suggestion or f"# Avoid calling {self.calls[0]} directly.",
        )


@dataclass(frozen=True, slots=True)
class PluginContext:
    """Read-only context passed to `AsyncVetPlugin.analyze_module`."""

    module: ModuleInfo
    project_index: ProjectIndex
    config: AsyncVetConfig


@runtime_checkable
class AsyncVetPlugin(Protocol):
    """Protocol for third-party static analysis plugins loaded via entry points."""

    @property
    def name(self) -> str:
        """Human-readable unique plugin identifier."""
        ...

    def rules(self) -> Sequence[RuleSpec]:
        """Return rule metadata provided by this plugin."""
        ...

    def analyze_module(self, context: PluginContext) -> Sequence[Diagnostic]:
        """Inspect *context.module* and return any plugin diagnostics."""
        ...


def _parse_severity(raw: Any, rule_id: str) -> Severity:
    if isinstance(raw, Severity):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        raise PluginConfigError(
            f"Custom rule {rule_id!r} field 'severity' must be 'info', 'warning', or 'error'."
        )
    try:
        return Severity(raw.strip().lower())
    except ValueError as exc:
        raise PluginConfigError(
            f"Custom rule {rule_id!r} has invalid severity {raw!r}; "
            "expected 'info', 'warning', or 'error'."
        ) from exc


def _parse_category(raw: Any, rule_id: str) -> Category:
    if raw is None:
        return Category.BLOCKING_IO
    if isinstance(raw, Category):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        raise PluginConfigError(
            f"Custom rule {rule_id!r} field 'category' must be a valid Category string."
        )
    normalized = raw.strip().lower().replace("_", "-")
    try:
        return Category(normalized)
    except ValueError as exc:
        valid = ", ".join(c.value for c in Category)
        raise PluginConfigError(
            f"Custom rule {rule_id!r} has invalid category {raw!r}; expected one of: {valid}."
        ) from exc


def _parse_non_empty_str(raw: Any, field_name: str, rule_id: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise PluginConfigError(
            f"Custom rule {rule_id!r} field '{field_name}' must be a non-empty string."
        )
    return raw.strip()


def _parse_calls(raw: Any, rule_id: str) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)) or not raw:
        raise PluginConfigError(
            f"Custom rule {rule_id!r} field 'calls' must be a non-empty list of strings."
        )
    cleaned: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise PluginConfigError(
                f"Custom rule {rule_id!r} field 'calls' must contain only non-empty strings."
            )
        cleaned.append(item.strip())
    return tuple(dict.fromkeys(cleaned))


def parse_custom_rules(raw_rules: Any) -> tuple[CustomRuleSpec, ...]:
    """Validate and parse `[[tool.asyncvet.custom_rules]]` entries into `CustomRuleSpec`."""
    if raw_rules is None:
        return ()
    if not isinstance(raw_rules, (list, tuple)):
        raise PluginConfigError(
            "Configuration 'custom_rules' must be a list of custom rule tables."
        )

    parsed: list[CustomRuleSpec] = []
    seen_ids: set[str] = set()

    for idx, entry in enumerate(raw_rules):
        if not isinstance(entry, Mapping):
            raise PluginConfigError(f"Custom rule entry at index {idx} must be a mapping/table.")

        unknown_keys = set(entry.keys()) - _ALLOWED_CUSTOM_RULE_KEYS
        if unknown_keys:
            unknown_list = ", ".join(sorted(str(k) for k in unknown_keys))
            raise PluginConfigError(
                f"Custom rule entry at index {idx} contains unknown key(s): {unknown_list}."
            )

        raw_id = entry.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise PluginConfigError(
                f"Custom rule entry at index {idx} field 'id' must be a non-empty string."
            )
        rule_id = raw_id.strip()
        if not _CUSTOM_RULE_ID_PATTERN.fullmatch(rule_id):
            raise PluginConfigError(
                f"Custom rule id {rule_id!r} must match '^[A-Z]{{2,10}}\\d{{3,4}}$' "
                "(for example, 'CORP001')."
            )
        if _RESERVED_BUILTIN_PREFIX_PATTERN.fullmatch(rule_id):
            raise PluginConfigError(
                f"Custom rule id {rule_id!r} collides with the reserved built-in 'AV' namespace."
            )
        if rule_id in seen_ids:
            raise PluginConfigError(f"Duplicate custom rule id {rule_id!r}.")
        seen_ids.add(rule_id)

        name = _parse_non_empty_str(entry.get("name"), "name", rule_id)
        severity = _parse_severity(entry.get("severity"), rule_id)
        message = _parse_non_empty_str(entry.get("message"), "message", rule_id)
        calls = _parse_calls(entry.get("calls"), rule_id)

        if "async_only" in entry and "async-only" in entry:
            raise PluginConfigError(
                f"Custom rule {rule_id!r} cannot specify both 'async_only' and 'async-only'."
            )
        async_only_raw = (
            entry["async_only"] if "async_only" in entry else entry.get("async-only", True)
        )
        if not isinstance(async_only_raw, bool):
            raise PluginConfigError(
                f"Custom rule {rule_id!r} field 'async_only' must be a strict boolean."
            )

        suggestion_raw = entry.get("suggestion", "")
        if not isinstance(suggestion_raw, str):
            raise PluginConfigError(f"Custom rule {rule_id!r} field 'suggestion' must be a string.")

        category = _parse_category(entry.get("category"), rule_id)

        parsed.append(
            CustomRuleSpec(
                id=rule_id,
                name=name,
                severity=severity,
                message=message,
                calls=calls,
                async_only=async_only_raw,
                suggestion=suggestion_raw.strip(),
                category=category,
            )
        )

    return tuple(parsed)


def parse_custom_inline_suppressions(source: str) -> LineSuppressions:
    """Parse `# asyncvet: ignore[...]` and `# noqa: ...` comments for built-in and custom IDs."""
    lowered = source.lower()
    if "asyncvet" not in lowered and "noqa" not in lowered:
        return LineSuppressions(frozenset(), {})

    ignore_all: set[int] = set()
    by_line: dict[int, set[str]] = {}

    try:
        tokens = tokenize.generate_tokens(io.StringIO(source).readline)
        for tok in tokens:
            if tok.type != tokenize.COMMENT:
                continue
            comment = tok.string
            line = tok.start[0]

            av_match = _ASYNCVET_IGNORE_RE.search(comment)
            if av_match:
                bracket = av_match.group(1)
                if bracket is None:
                    ignore_all.add(line)
                else:
                    ids = {m.upper() for m in _ANY_RULE_ID_RE.findall(bracket)}
                    if ids:
                        by_line.setdefault(line, set()).update(ids)
                continue

            noqa_match = _NOQA_RE.search(comment)
            if noqa_match:
                codes = noqa_match.group(1)
                if codes is not None:
                    ids = {m.upper() for m in _ANY_RULE_ID_RE.findall(codes)}
                    if ids:
                        by_line.setdefault(line, set()).update(ids)
    except (tokenize.TokenError, IndentationError):
        pass

    return LineSuppressions(
        ignore_all_lines=frozenset(ignore_all),
        ignore_rules_by_line={k: frozenset(v) for k, v in by_line.items()},
    )


def is_custom_rule_suppressed(
    source: str,
    line: int,
    rule_id: str,
    suppressions: LineSuppressions | None = None,
) -> bool:
    """Return True if *rule_id* is suppressed on 1-based *line* via comments or *suppressions*."""
    if suppressions is not None and suppressions.is_suppressed(line, rule_id):
        return True
    if not source:
        return False
    return parse_custom_inline_suppressions(source).is_suppressed(line, rule_id)


def _resolve_relative_module(
    current_module: str,
    target: str | None,
    level: int,
    *,
    is_package_init: bool,
) -> str:
    if level == 0:
        return target or ""
    parts = current_module.split(".") if current_module else []
    drop = max(level - 1, 0) if is_package_init else level
    prefix = parts[: len(parts) - drop] if len(parts) >= drop else []
    if target:
        return ".".join([*prefix, target]) if prefix else target
    return ".".join(prefix)


def _resolve_call_targets(
    raw_dotted: str,
    imports: Mapping[str, str],
    var_types: Mapping[str, str],
    module_name: str,
) -> tuple[str, ...]:
    candidates: list[str] = []
    parts = raw_dotted.split(".")
    head = parts[0]

    if len(parts) == 1:
        if head in var_types:
            candidates.append(var_types[head])
        elif head in imports:
            candidates.append(imports[head])
        else:
            candidates.append(head)
            if module_name:
                candidates.append(f"{module_name}.{head}")
    else:
        suffix = ".".join(parts[1:])
        if head in var_types:
            candidates.append(f"{var_types[head]}.{suffix}")
        elif head in imports:
            candidates.append(f"{imports[head]}.{suffix}")
        else:
            candidates.append(raw_dotted)
            if module_name:
                candidates.append(f"{module_name}.{raw_dotted}")

    return tuple(dict.fromkeys(candidates))


def _match_rule_pattern(candidates: tuple[str, ...], patterns: tuple[str, ...]) -> str | None:
    for cand in candidates:
        for pattern in patterns:
            if cand == pattern or cand.endswith(f".{pattern}"):
                return cand
    return None


class _CustomRuleVisitor(ast.NodeVisitor):
    """Scope-aware AST evaluator for custom call rules (zero target execution)."""

    def __init__(
        self,
        module_info: ModuleInfo,
        rel_path: str,
        rules: Sequence[CustomRuleSpec],
        suppressions: LineSuppressions | None,
        custom_suppressions: LineSuppressions,
        suppression_hits: list[tuple[str, int, str]] | None = None,
    ) -> None:
        self.module_info = module_info
        self.rel_path = rel_path
        self.rules = rules
        self.suppressions = suppressions
        self.custom_suppressions = custom_suppressions
        self.suppression_hits = suppression_hits
        self.diagnostics: list[Diagnostic] = []
        self._occ_tracker: dict[tuple[str, str, str, str, str], int] = {}

        self._in_async = False
        self._scope_stack: list[str] = [module_info.module_name] if module_info.module_name else []
        self._imports_stack: list[dict[str, str]] = [dict(module_info.imports)]
        self._var_types_stack: list[dict[str, str]] = [dict(module_info.module_var_types)]

    @property
    def _imports(self) -> dict[str, str]:
        return self._imports_stack[-1]

    @property
    def _var_types(self) -> dict[str, str]:
        return self._var_types_stack[-1]

    def _enclosing_qualname(self) -> str:
        return ".".join(self._scope_stack)

    def _is_suppressed(self, line: int, rule_id: str) -> bool:
        if self.suppressions is not None and self.suppressions.is_suppressed(line, rule_id):
            return True
        return self.custom_suppressions.is_suppressed(line, rule_id)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            bound = alias.asname or alias.name.split(".")[0]
            self._imports[bound] = alias.name if alias.asname else alias.name.split(".")[0]

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        base_mod = _resolve_relative_module(
            self.module_info.module_name,
            node.module,
            node.level,
            is_package_init=(self.module_info.file.name == "__init__.py"),
        )
        for alias in node.names:
            if alias.name == "*":
                continue
            bound = alias.asname or alias.name
            self._imports[bound] = f"{base_mod}.{alias.name}" if base_mod else alias.name

    def _record_target_type(self, target: ast.AST, rhs_expr: ast.AST | None) -> None:
        if not isinstance(target, ast.Name) or rhs_expr is None:
            return
        if isinstance(rhs_expr, ast.Call):
            raw = expr_to_dotted(rhs_expr.func)
            if raw:
                resolved = _resolve_call_targets(
                    raw,
                    self._imports,
                    self._var_types,
                    self.module_info.module_name,
                )
                if resolved:
                    self._var_types[target.id] = resolved[0]
                    return
        self._var_types.pop(target.id, None)

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        for target in node.targets:
            self._record_target_type(target, node.value)
            self.visit(target)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit(node.value)
            self._record_target_type(node.target, node.value)
        self.visit(node.target)

    def visit_With(self, node: ast.With) -> None:
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self._record_target_type(item.optional_vars, item.context_expr)
                self.visit(item.optional_vars)
        for stmt in node.body:
            self.visit(stmt)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        for item in node.items:
            self.visit(item.context_expr)
            if item.optional_vars is not None:
                self._record_target_type(item.optional_vars, item.context_expr)
                self.visit(item.optional_vars)
        for stmt in node.body:
            self.visit(stmt)

    def _visit_function(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        *,
        is_async: bool,
    ) -> None:
        for dec in node.decorator_list:
            self.visit(dec)
        for default in node.args.defaults:
            self.visit(default)
        for kw_default in node.args.kw_defaults:
            if kw_default is not None:
                self.visit(kw_default)

        prev_async = self._in_async
        self._in_async = is_async
        self._scope_stack.append(node.name)
        child_imports = dict(self._imports)
        child_vars = dict(self._var_types)
        for arg in (
            *node.args.posonlyargs,
            *node.args.args,
            *node.args.kwonlyargs,
        ):
            child_vars.pop(arg.arg, None)
        if node.args.vararg is not None:
            child_vars.pop(node.args.vararg.arg, None)
        if node.args.kwarg is not None:
            child_vars.pop(node.args.kwarg.arg, None)

        self._imports_stack.append(child_imports)
        self._var_types_stack.append(child_vars)
        try:
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self._var_types_stack.pop()
            self._imports_stack.pop()
            self._scope_stack.pop()
            self._in_async = prev_async

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node, is_async=False)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node, is_async=True)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for dec in node.decorator_list:
            self.visit(dec)
        for base in node.bases:
            self.visit(base)
        for kw in node.keywords:
            self.visit(kw)

        prev_async = self._in_async
        self._in_async = False
        self._scope_stack.append(node.name)
        self._imports_stack.append(dict(self._imports))
        self._var_types_stack.append(dict(self._var_types))
        try:
            for stmt in node.body:
                self.visit(stmt)
        finally:
            self._var_types_stack.pop()
            self._imports_stack.pop()
            self._scope_stack.pop()
            self._in_async = prev_async

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for default in node.args.defaults:
            self.visit(default)
        for kw_default in node.args.kw_defaults:
            if kw_default is not None:
                self.visit(kw_default)

        prev_async = self._in_async
        self._in_async = False
        try:
            self.visit(node.body)
        finally:
            self._in_async = prev_async

    def visit_Call(self, node: ast.Call) -> None:
        raw_dotted = expr_to_dotted(node.func)
        if raw_dotted:
            candidates = _resolve_call_targets(
                raw_dotted,
                self._imports,
                self._var_types,
                self.module_info.module_name,
            )
            enclosing = self._enclosing_qualname()
            for rule in self.rules:
                if rule.async_only and not self._in_async:
                    continue
                matched = _match_rule_pattern(candidates, rule.calls)
                if matched is None:
                    continue
                if self._is_suppressed(node.lineno, rule.id):
                    if self.suppression_hits is not None:
                        self.suppression_hits.append((self.rel_path, node.lineno, rule.id))
                    continue
                expression = extract_snippet(self.module_info.lines, node, raw_dotted)
                norm_expr = " ".join(expression.split())
                occ_key = (self.rel_path, enclosing, rule.id, matched, norm_expr)
                occ_index = self._occ_tracker.get(occ_key, 0)
                self._occ_tracker[occ_key] = occ_index + 1

                loc = Location(
                    file=self.module_info.file,
                    line=node.lineno,
                    col=node.col_offset + 1,
                    end_line=node.end_lineno,
                    end_col=getattr(node, "end_col_offset", None),
                )
                fingerprint = compute_fingerprint(
                    self.rel_path,
                    rule.id,
                    matched,
                    expression,
                    enclosing_qualname=enclosing,
                    occurrence_index=occ_index,
                )
                self.diagnostics.append(
                    Diagnostic(
                        rule_id=rule.id,
                        rule_name=rule.name,
                        message=rule.message,
                        severity=rule.severity,
                        category=rule.category,
                        location=loc,
                        symbol=matched,
                        suggestion=rule.suggestion or None,
                        fingerprint=fingerprint,
                        enclosing_qualname=enclosing,
                        occurrence_index=occ_index,
                    )
                )

        self.generic_visit(node)


def evaluate_custom_rules(
    tree: ast.Module | None,
    rel_path: str,
    module_info: ModuleInfo,
    custom_rules: Sequence[CustomRuleSpec],
    *,
    suppressions: LineSuppressions | None = None,
    config: AsyncVetConfig | None = None,
    suppression_hits: list[tuple[str, int, str]] | None = None,
) -> list[Diagnostic]:
    """Evaluate *custom_rules* against *tree* without executing target Python code."""
    if tree is None or not custom_rules:
        return []

    active_rules = [
        rule for rule in custom_rules if config is None or config.is_rule_enabled(rule.id, rel_path)
    ]
    if not active_rules:
        return []

    active_suppressions = suppressions if suppressions is not None else module_info.suppressions
    custom_suppressions = parse_custom_inline_suppressions(module_info.source)

    visitor = _CustomRuleVisitor(
        module_info=module_info,
        rel_path=rel_path,
        rules=active_rules,
        suppressions=active_suppressions,
        custom_suppressions=custom_suppressions,
        suppression_hits=suppression_hits,
    )
    visitor.visit(tree)
    visitor.diagnostics.sort(key=lambda d: d.sort_key())
    return visitor.diagnostics


def _extract_entry_points(group: str) -> Sequence[Any]:
    raw: Any = importlib.metadata.entry_points(group=group)
    if isinstance(raw, Mapping):
        return tuple(raw.get(group, ()))
    if hasattr(raw, "__iter__"):
        return tuple(raw)
    return ()


def discover_plugins(
    group: str = "asyncvet.plugins",
) -> tuple[tuple[AsyncVetPlugin, ...], tuple[str, ...]]:
    """Discover `AsyncVetPlugin` implementations via entry points with per-plugin isolation."""
    plugins: list[AsyncVetPlugin] = []
    warnings: list[str] = []

    try:
        entries = _extract_entry_points(group)
    except Exception as exc:
        return (), (f"Failed to query entry_points group {group!r}: {exc}",)

    for entry in entries:
        ep_name = str(getattr(entry, "name", repr(entry)))
        try:
            loaded = entry.load()
        except Exception as exc:
            warnings.append(f"Failed to load plugin {ep_name!r}: {exc}")
            continue

        instance: Any = loaded
        if isinstance(loaded, type) or (
            callable(loaded) and not isinstance(loaded, AsyncVetPlugin)
        ):
            try:
                instance = loaded()
            except Exception as exc:
                warnings.append(f"Failed to instantiate plugin {ep_name!r}: {exc}")
                continue

        if not isinstance(instance, AsyncVetPlugin):
            warnings.append(f"Plugin {ep_name!r} does not satisfy the AsyncVetPlugin protocol.")
            continue

        plugin_name = getattr(instance, "name", None)
        if not isinstance(plugin_name, str) or not plugin_name.strip():
            warnings.append(
                f"Plugin {ep_name!r} has invalid 'name' attribute (expected non-empty str)."
            )
            continue

        plugins.append(instance)

    return tuple(plugins), tuple(warnings)


def run_plugins_on_module(
    plugins: Sequence[AsyncVetPlugin],
    context: PluginContext,
) -> tuple[list[Diagnostic], list[str]]:
    """Execute *plugins* on *context* with per-plugin exception isolation."""
    diagnostics: list[Diagnostic] = []
    warnings: list[str] = []

    if not plugins:
        return diagnostics, warnings

    custom_suppressions = parse_custom_inline_suppressions(context.module.source)

    for plugin in plugins:
        plugin_name = getattr(plugin, "name", repr(plugin))
        try:
            produced: Any = plugin.analyze_module(context)
            if produced is None:
                continue
            for diag in produced:
                if not isinstance(diag, Diagnostic):
                    raise TypeError(f"Expected Diagnostic instance, got {type(diag).__name__}.")
                if not context.config.is_rule_enabled(diag.rule_id, context.module.rel_posix):
                    continue
                if context.module.suppressions.is_suppressed(
                    diag.location.line, diag.rule_id
                ) or custom_suppressions.is_suppressed(diag.location.line, diag.rule_id):
                    continue
                diagnostics.append(diag)
        except Exception as exc:
            warnings.append(f"Plugin {plugin_name!r} failed on {context.module.rel_posix}: {exc}")

    diagnostics.sort(key=lambda d: d.sort_key())
    return diagnostics, warnings
