"""Verify repository governance files, documentation links, rule docs, and version parity."""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

from asyncvet import __version__
from asyncvet.rules import RULES
from asyncvet.stability import RULE_STABILITY

REQUIRED_FILES: tuple[str, ...] = (
    "README.md",
    "LICENSE",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "SECURITY.md",
    "CHANGELOG.md",
    "ROADMAP.md",
    "SUPPORT.md",
    "AGENTS.md",
    "src/asyncvet/cache.py",
    "src/asyncvet/cfg.py",
    "src/asyncvet/concurrency_rules.py",
    "src/asyncvet/lock_and_fanout_rules.py",
    "src/asyncvet/stability.py",
    "src/asyncvet/taint_flow.py",
    "src/asyncvet/v1_rules.py",
    "src/asyncvet/audit.py",
    "src/asyncvet/baseline.py",
    "src/asyncvet/exporters.py",
    "src/asyncvet/html_report.py",
    "src/asyncvet/suppressions.py",
    "src/asyncvet/dataflow.py",
    "src/asyncvet/fix_recipes.py",
    "src/asyncvet/fixer.py",
    "src/asyncvet/git_diff.py",
    "src/asyncvet/graph.py",
    "src/asyncvet/lsp.py",
    "src/asyncvet/middleware.py",
    "src/asyncvet/parallel.py",
    "src/asyncvet/plugins.py",
    "src/asyncvet/profiler.py",
    "src/asyncvet/report_diff.py",
    "src/asyncvet/stats.py",
    ".gitignore",
    ".pre-commit-hooks.yaml",
    "action.yml",
    "pyproject.toml",
    ".github/PULL_REQUEST_TEMPLATE.md",
    ".github/ISSUE_TEMPLATE/bug_report.yml",
    ".github/ISSUE_TEMPLATE/feature_request.yml",
    ".github/ISSUE_TEMPLATE/config.yml",
    ".github/dependabot.yml",
    ".github/workflows/ci.yml",
    ".github/workflows/security.yml",
    ".github/workflows/release.yml",
    "docs/ARCHITECTURE.md",
    "docs/API_REFERENCE.md",
    "docs/TROUBLESHOOTING.md",
    "docs/EDITOR_INTEGRATION.md",
    "docs/ASGI_MIDDLEWARE.md",
    "docs/PLUGINS.md",
    "docs/rules/AV013.md",
    "docs/rules/AV014.md",
    "docs/rules/AV015.md",
    "docs/rules/AV016.md",
    "docs/rules/AV017.md",
    "docs/rules/AV018.md",
    "docs/rules/AV019.md",
    "docs/rules/AV020.md",
    "docs/rules/AV021.md",
    "docs/rules/AV022.md",
    "docs/rules/AV023.md",
    "docs/rules/AV024.md",
    "docs/rules/AV025.md",
    "docs/rules/AV026.md",
    "docs/rules/AV027.md",
    "docs/rules/AV028.md",
    "docs/rules/AV029.md",
    "docs/rules/AV030.md",
    "docs/rules/AV031.md",
    "docs/MIGRATION_V1.md",
    "docs/STABILITY.md",
    "docs/REAL_WORLD_VALIDATION.md",
    "docs/RELEASING.md",
    "docs/GOOD_FIRST_ISSUES.md",
    "docs/GROWTH_STRATEGY.md",
    "docs/RESEARCH_AND_COMPETITORS.md",
    "docs/impact/IMPACT.md",
    "docs/impact/COMMUNITY_METRICS.md",
    "docs/impact/ADOPTION_METRICS.md",
    "docs/impact/ELIGIBILITY_TRACKING.md",
    "docs/impact/ROADMAP.md",
)

_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]*)?\)")


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    errors: list[str] = []

    # 1. Required files check
    for rel in REQUIRED_FILES:
        if not (root / rel).exists():
            errors.append(f"Missing required file: {rel}")

    # 2. Version parity across pyproject.toml, __version__, and CHANGELOG.md
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    pkg_version = pyproject["project"]["version"]
    if pkg_version != __version__:
        errors.append(
            f"Version mismatch: pyproject.toml={pkg_version!r}, __version__={__version__!r}"
        )
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    if f"## [{pkg_version}]" not in changelog:
        errors.append(f"CHANGELOG.md missing heading '## [{pkg_version}]'")

    # 3. Rule documentation parity across README.md and docs/API_REFERENCE.md
    readme = (root / "README.md").read_text(encoding="utf-8")
    api_ref = (root / "docs/API_REFERENCE.md").read_text(encoding="utf-8")
    stability_doc = (root / "docs/STABILITY.md").read_text(encoding="utf-8")
    for subcmd in (
        "check",
        "compare",
        "fix",
        "baseline",
        "rules",
        "explain",
        "graph",
        "lsp",
        "trace",
        "init",
        "doctor",
        "stats",
        "audit",
        "suppressions",
    ):
        if subcmd not in api_ref:
            errors.append(f"CLI subcommand '{subcmd}' missing from docs/API_REFERENCE.md")
    for rule in RULES:
        if rule.id not in readme:
            errors.append(f"Rule {rule.id} missing from README.md")
        if rule.id not in api_ref:
            errors.append(f"Rule {rule.id} missing from docs/API_REFERENCE.md")
        if rule.id not in stability_doc:
            errors.append(f"Rule {rule.id} missing from docs/STABILITY.md")
        if rule.id not in RULE_STABILITY:
            errors.append(f"Rule {rule.id} missing from RULE_STABILITY")

    # 4. Pre-commit hook definition parity with console entry points
    hooks_text = (root / ".pre-commit-hooks.yaml").read_text(encoding="utf-8")
    scripts = pyproject.get("project", {}).get("scripts", {})
    if "id: asyncvet" not in hooks_text or "pass_filenames: true" not in hooks_text:
        errors.append(
            ".pre-commit-hooks.yaml must declare 'id: asyncvet' and 'pass_filenames: true'"
        )
    if "minimum_pre_commit_version:" not in hooks_text:
        errors.append(".pre-commit-hooks.yaml missing 'minimum_pre_commit_version'")
    entry_match = re.search(r"^\s*entry:\s*(\S+)", hooks_text, flags=re.MULTILINE)
    if entry_match is None or entry_match.group(1) not in scripts:
        errors.append(".pre-commit-hooks.yaml 'entry' does not match [project.scripts]")

    # 5. Local markdown relative link validation
    for md_file in [root / "README.md", *(root / "docs").rglob("*.md")]:
        text = md_file.read_text(encoding="utf-8")
        for match in _LINK_RE.finditer(text):
            target = match.group(1).strip()
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            resolved = (md_file.parent / target).resolve()
            if not resolved.exists():
                rel_md = md_file.relative_to(root).as_posix()
                errors.append(f"Broken relative link in {rel_md}: {target}")

    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    print(
        f"Verified {len(REQUIRED_FILES)} required files, {len(RULES)} rule docs, "
        f"version {pkg_version}, and all local markdown links."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
