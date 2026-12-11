"""v1.0.0 rule stability contract, semantic categories, and rule-ID alias resolution."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from asyncvet.models import RuleSpec, Severity

StabilityTier = Literal["stable", "preview", "deprecated"]
StabilityCategory = Literal["blocking", "concurrency", "cancellation", "resource", "correctness"]

STABILITY_CATEGORIES: tuple[StabilityCategory, ...] = (
    "blocking",
    "concurrency",
    "cancellation",
    "resource",
    "correctness",
)
STABILITY_TIERS: tuple[StabilityTier, ...] = ("stable", "preview", "deprecated")


@dataclass(frozen=True, slots=True)
class RuleStability:
    """Formal stability metadata and migration aliases for a built-in rule."""

    rule_id: str
    stability: StabilityTier = "stable"
    since_version: str = "0.1.0"
    category: StabilityCategory = "concurrency"
    aliases: tuple[str, ...] = ()
    superseded_by: str | None = None


RULE_STABILITY: dict[str, RuleStability] = {
    "AV001": RuleStability(
        rule_id="AV001",
        stability="stable",
        since_version="0.1.0",
        category="blocking",
        aliases=("direct-blocking-call", "sync-blocking-call", "blocking-call"),
    ),
    "AV002": RuleStability(
        rule_id="AV002",
        stability="stable",
        since_version="0.1.0",
        category="blocking",
        aliases=("transitive-blocking-call", "transitive-blocking"),
    ),
    "AV003": RuleStability(
        rule_id="AV003",
        stability="stable",
        since_version="0.1.0",
        category="concurrency",
        aliases=("sync-lock-in-async", "sync-lock"),
    ),
    "AV004": RuleStability(
        rule_id="AV004",
        stability="stable",
        since_version="0.1.0",
        category="correctness",
        aliases=("nested-event-loop-run", "nested-event-loop"),
    ),
    "AV005": RuleStability(
        rule_id="AV005",
        stability="stable",
        since_version="0.1.0",
        category="resource",
        aliases=("dangling-background-task", "dangling-task"),
    ),
    "AV006": RuleStability(
        rule_id="AV006",
        stability="stable",
        since_version="0.1.0",
        category="concurrency",
        aliases=("unbounded-concurrency-gather", "unbounded-gather"),
    ),
    "AV007": RuleStability(
        rule_id="AV007",
        stability="stable",
        since_version="0.1.0",
        category="cancellation",
        aliases=("cancelled-error-swallowed", "swallow-cancelled-error"),
    ),
    "AV008": RuleStability(
        rule_id="AV008",
        stability="stable",
        since_version="0.1.0",
        category="concurrency",
        aliases=("recursive-async-retry",),
    ),
    "AV009": RuleStability(
        rule_id="AV009",
        stability="stable",
        since_version="0.1.0",
        category="cancellation",
        aliases=("return-in-async-finally",),
    ),
    "AV010": RuleStability(
        rule_id="AV010",
        stability="stable",
        since_version="0.1.0",
        category="cancellation",
        aliases=("yield-in-async-cancel-or-finally",),
    ),
    "AV011": RuleStability(
        rule_id="AV011",
        stability="stable",
        since_version="0.1.0",
        category="correctness",
        aliases=("unawaited-coroutine-call", "unawaited-coro"),
    ),
    "AV012": RuleStability(
        rule_id="AV012",
        stability="stable",
        since_version="0.1.0",
        category="blocking",
        aliases=("blocking-iterator-in-async",),
    ),
    "AV013": RuleStability(
        rule_id="AV013",
        stability="stable",
        since_version="0.3.0",
        category="concurrency",
        aliases=("sync-lock-held-across-await",),
    ),
    "AV014": RuleStability(
        rule_id="AV014",
        stability="stable",
        since_version="1.0.0",
        category="concurrency",
        aliases=("unbounded-task-loop-fanout", "unbounded-taskgroup-fanout"),
    ),
    "AV015": RuleStability(
        rule_id="AV015",
        stability="stable",
        since_version="0.4.0",
        category="correctness",
        aliases=("unawaited-coroutine",),
    ),
    "AV016": RuleStability(
        rule_id="AV016",
        stability="stable",
        since_version="0.4.0",
        category="concurrency",
        aliases=("async-loop-without-yield",),
    ),
    "AV017": RuleStability(
        rule_id="AV017",
        stability="stable",
        since_version="0.4.0",
        category="resource",
        aliases=("unclosed-async-resource",),
    ),
    "AV018": RuleStability(
        rule_id="AV018",
        stability="stable",
        since_version="0.5.0",
        category="concurrency",
        aliases=("shared-state-race-across-await",),
    ),
    "AV019": RuleStability(
        rule_id="AV019",
        stability="stable",
        since_version="0.5.0",
        category="resource",
        aliases=("unclosed-async-generator",),
    ),
    "AV020": RuleStability(
        rule_id="AV020",
        stability="stable",
        since_version="0.6.0",
        category="resource",
        aliases=("fire-and-forget-task",),
    ),
    "AV021": RuleStability(
        rule_id="AV021",
        stability="stable",
        since_version="0.6.0",
        category="blocking",
        aliases=("sync-context-manager-in-async",),
    ),
    "AV022": RuleStability(
        rule_id="AV022",
        stability="stable",
        since_version="0.6.0",
        category="concurrency",
        aliases=("async-lock-reentrant-deadlock",),
    ),
    "AV023": RuleStability(
        rule_id="AV023",
        stability="stable",
        since_version="0.7.0",
        category="concurrency",
        aliases=("unbounded-fanout-gather",),
    ),
    "AV024": RuleStability(
        rule_id="AV024",
        stability="stable",
        since_version="0.7.0",
        category="concurrency",
        aliases=("async-lock-order-inversion",),
    ),
    "AV025": RuleStability(
        rule_id="AV025",
        stability="stable",
        since_version="0.7.0",
        category="cancellation",
        aliases=("cancelled-task-not-awaited",),
    ),
    "AV026": RuleStability(
        rule_id="AV026",
        stability="stable",
        since_version="1.0.0",
        category="correctness",
        aliases=("asyncio-run-in-async",),
    ),
    "AV027": RuleStability(
        rule_id="AV027",
        stability="stable",
        since_version="1.0.0",
        category="concurrency",
        aliases=("busy-wait-sleep-zero-loop", "busy-wait-loop"),
    ),
    "AV028": RuleStability(
        rule_id="AV028",
        stability="stable",
        since_version="1.0.0",
        category="cancellation",
        aliases=("shield-raw-coroutine",),
    ),
    "AV029": RuleStability(
        rule_id="AV029",
        stability="stable",
        since_version="1.0.0",
        category="cancellation",
        aliases=("swallowed-cancelled-error",),
    ),
    "AV030": RuleStability(
        rule_id="AV030",
        stability="stable",
        since_version="1.0.0",
        category="concurrency",
        aliases=("shared-global-mutation-across-await",),
    ),
    "AV031": RuleStability(
        rule_id="AV031",
        stability="stable",
        since_version="1.0.0",
        category="resource",
        aliases=("unbounded-async-queue", "unbounded-queue"),
    ),
}


def _build_rule_aliases() -> dict[str, str]:
    aliases: dict[str, str] = {}
    for rule_id, meta in RULE_STABILITY.items():
        aliases[rule_id.lower()] = rule_id
        for alias in meta.aliases:
            norm = alias.strip().lower().replace("_", "-")
            aliases.setdefault(norm, rule_id)
    return aliases


RULE_ALIASES: dict[str, str] = _build_rule_aliases()


def resolve_rule_id(identifier: str) -> str:
    """Resolve a rule ID, kebab-case rule name, or legacy alias to a canonical ID."""
    cleaned = identifier.strip()
    if not cleaned:
        return ""
    if cleaned == "*":
        return "*"
    norm = cleaned.lower().replace("_", "-")
    if norm in RULE_ALIASES:
        return RULE_ALIASES[norm]
    return cleaned.upper()


def get_rule_stability(rule_id: str) -> RuleStability | None:
    """Return `RuleStability` metadata for *rule_id* (or alias), else `None`."""
    canonical = resolve_rule_id(rule_id)
    return RULE_STABILITY.get(canonical)


@dataclass(frozen=True, slots=True)
class RuleCatalogEntry:
    """Combined specification and stability record for CLI/documentation rendering."""

    spec: RuleSpec
    stability: RuleStability


def filter_rule_catalog(
    rules: Sequence[RuleSpec],
    *,
    category: str | None = None,
    severity: str | None = None,
) -> list[RuleCatalogEntry]:
    """Filter *rules* by stability/spec category and severity, returning catalog entries."""
    norm_cat = category.strip().lower().replace("_", "-") if category else None
    norm_sev = Severity(severity.strip().lower()) if severity else None

    entries: list[RuleCatalogEntry] = []
    for spec in rules:
        stab = RULE_STABILITY.get(
            spec.id,
            RuleStability(rule_id=spec.id, stability="stable", since_version="1.0.0"),
        )
        if norm_cat is not None and norm_cat not in {stab.category, spec.category.value}:
            continue
        if norm_sev is not None and spec.severity is not norm_sev:
            continue
        entries.append(RuleCatalogEntry(spec=spec, stability=stab))
    return entries


def format_rules_text(entries: Sequence[RuleCatalogEntry]) -> str:
    """Render filtered rules as aligned human-readable terminal lines."""
    lines: list[str] = []
    for entry in entries:
        r = entry.spec
        s = entry.stability
        lines.append(
            f"{r.id:<6} [{r.severity.value:<7}] [{s.stability:<6}] "
            f"({s.category:<12} v{s.since_version}) {r.name:<34} {r.summary}"
        )
    return "\n".join(lines)


def format_rules_json(entries: Sequence[RuleCatalogEntry]) -> str:
    """Render filtered rules as deterministic machine-readable JSON."""
    payload = {
        "total": len(entries),
        "rules": [
            {
                "id": entry.spec.id,
                "name": entry.spec.name,
                "severity": entry.spec.severity.value,
                "category": entry.stability.category,
                "rule_category": entry.spec.category.value,
                "stability": entry.stability.stability,
                "since_version": entry.stability.since_version,
                "aliases": list(entry.stability.aliases),
                "superseded_by": entry.stability.superseded_by,
                "summary": entry.spec.summary,
            }
            for entry in entries
        ],
    }
    return json.dumps(payload, indent=2)


def format_rules_markdown(entries: Sequence[RuleCatalogEntry]) -> str:
    """Render filtered rules as a Markdown catalog table."""
    lines = [
        "| Rule ID | Name | Severity | Category | Stability | Since | Summary |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for entry in entries:
        r = entry.spec
        s = entry.stability
        lines.append(
            f"| `{r.id}` | `{r.name}` | `{r.severity.value}` | `{s.category}` | "
            f"`{s.stability}` | `{s.since_version}` | {r.summary} |"
        )
    return "\n".join(lines)


__all__ = [
    "RULE_ALIASES",
    "RULE_STABILITY",
    "STABILITY_CATEGORIES",
    "STABILITY_TIERS",
    "RuleCatalogEntry",
    "RuleStability",
    "StabilityCategory",
    "StabilityTier",
    "filter_rule_catalog",
    "format_rules_json",
    "format_rules_markdown",
    "format_rules_text",
    "get_rule_stability",
    "resolve_rule_id",
]
