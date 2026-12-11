"""asyncvet: inter-procedural static analyzer and runtime event-loop guard for async Python."""

from __future__ import annotations

__version__ = "1.0.1"

from asyncvet.analyzer import analyze_paths
from asyncvet.audit import AuditReport, RefactorRecommendation, build_audit_report
from asyncvet.baseline import BaselineEntry, BaselineFile, BaselineStatusReport
from asyncvet.config import AsyncVetConfig, load_config
from asyncvet.guard import (
    AsyncLoopGuard,
    AsyncVetRuntimeError,
    BlockingCallError,
    EventLoopLagError,
    LoopGuardConfig,
    TaskLeakError,
    loop_guard,
)
from asyncvet.middleware import ASGIStats, AsyncVetASGIMiddleware, RequestStallReport
from asyncvet.models import AnalysisReport, Category, Diagnostic, Location, RuleSpec, Severity
from asyncvet.plugins import AsyncVetPlugin, CustomRuleSpec
from asyncvet.profiler import EventLoopTracer, HotspotStat, StallEvent, TraceReport, trace_loop
from asyncvet.rules import RULES, get_rule
from asyncvet.stability import (
    RULE_STABILITY,
    RuleStability,
    get_rule_stability,
    resolve_rule_id,
)
from asyncvet.stats import ProjectStats
from asyncvet.suppressions import SuppressionAuditReport, collect_suppressions

__all__ = [
    "RULES",
    "RULE_STABILITY",
    "ASGIStats",
    "AnalysisReport",
    "AsyncLoopGuard",
    "AsyncVetASGIMiddleware",
    "AsyncVetConfig",
    "AsyncVetPlugin",
    "AsyncVetRuntimeError",
    "AuditReport",
    "BaselineEntry",
    "BaselineFile",
    "BaselineStatusReport",
    "BlockingCallError",
    "Category",
    "CustomRuleSpec",
    "Diagnostic",
    "EventLoopLagError",
    "EventLoopTracer",
    "HotspotStat",
    "Location",
    "LoopGuardConfig",
    "ProjectStats",
    "RefactorRecommendation",
    "RequestStallReport",
    "RuleSpec",
    "RuleStability",
    "Severity",
    "StallEvent",
    "SuppressionAuditReport",
    "TaskLeakError",
    "TraceReport",
    "__version__",
    "analyze_paths",
    "build_audit_report",
    "collect_suppressions",
    "get_rule",
    "get_rule_stability",
    "load_config",
    "loop_guard",
    "resolve_rule_id",
    "trace_loop",
]
