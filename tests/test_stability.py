"""Tests for v1.0.0 rule stability contract, alias resolution, and `asyncvet rules` CLI."""

from __future__ import annotations

import json

import pytest

from asyncvet.cli import main
from asyncvet.config import AsyncVetConfig
from asyncvet.rules import RULES, get_rule
from asyncvet.stability import (
    RULE_STABILITY,
    STABILITY_CATEGORIES,
    get_rule_stability,
    resolve_rule_id,
)


def test_all_31_rules_have_stability_metadata() -> None:
    assert len(RULES) == 31
    assert len(RULE_STABILITY) == 31
    assert "AV014" in RULE_STABILITY
    for rule in RULES:
        stab = get_rule_stability(rule.id)
        assert stab is not None
        assert stab.rule_id == rule.id
        assert stab.stability == "stable"
        assert stab.category in STABILITY_CATEGORIES
        assert stab.since_version


def test_rule_alias_resolution_in_get_rule_and_config() -> None:
    assert resolve_rule_id("av001") == "AV001"
    assert resolve_rule_id("direct-blocking-call") == "AV001"
    assert resolve_rule_id("nested_event_loop") == "AV004"
    assert resolve_rule_id("unbounded-queue") == "AV031"
    assert resolve_rule_id("CORP001") == "CORP001"

    assert get_rule("direct-blocking-call") is get_rule("AV001")
    assert get_rule("busy-wait-loop") is get_rule("AV027")
    assert get_rule("unbounded-task-loop-fanout") is get_rule("AV014")

    cfg_ignore = AsyncVetConfig(ignore=("direct-blocking-call",))
    assert not cfg_ignore.is_rule_enabled("AV001", "app.py")
    assert cfg_ignore.is_rule_enabled("AV002", "app.py")

    cfg_select = AsyncVetConfig(select=("unbounded-queue",))
    assert cfg_select.is_rule_enabled("AV031", "app.py")
    assert not cfg_select.is_rule_enabled("AV001", "app.py")


def test_cli_rules_filters_json_and_markdown(capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    assert main(["rules", "--json"]) == 0
    all_payload = json.loads(capsys.readouterr().out)
    assert all_payload["total"] == 31
    assert len(all_payload["rules"]) == 31
    assert all(r["stability"] == "stable" for r in all_payload["rules"])

    capsys.readouterr()
    assert main(["rules", "--category", "cancellation", "--json"]) == 0
    cancel_payload = json.loads(capsys.readouterr().out)
    cancel_ids = {r["id"] for r in cancel_payload["rules"]}
    assert cancel_ids == {"AV007", "AV009", "AV010", "AV025", "AV028", "AV029"}

    capsys.readouterr()
    assert main(["rules", "--severity", "info", "--json"]) == 0
    info_payload = json.loads(capsys.readouterr().out)
    assert [r["id"] for r in info_payload["rules"]] == ["AV031"]

    capsys.readouterr()
    assert main(["rules", "--category", "blocking", "--markdown"]) == 0
    md = capsys.readouterr().out
    assert "| Rule ID | Name | Severity | Category | Stability | Since | Summary |" in md
    assert "`AV001`" in md
    assert "`AV021`" in md

    assert main(["rules", "--category", "nonexistent"]) == 2


def test_public_v1_api_exports_and_all() -> None:
    import asyncvet

    expected = (
        "analyze_paths",
        "AuditReport",
        "BaselineFile",
        "SuppressionAuditReport",
        "ProjectStats",
        "AsyncVetPlugin",
        "CustomRuleSpec",
        "AsyncVetASGIMiddleware",
    )
    for name in expected:
        assert hasattr(asyncvet, name), f"Missing public export: {name}"
        assert name in asyncvet.__all__, f"Missing from __all__: {name}"
