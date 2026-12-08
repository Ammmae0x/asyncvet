# `AGENTS.md` — Engineering & Maintainer Rules for `asyncvet`

This file defines non-negotiable invariants for automated coding agents and contributors working on `Ammmae0x/asyncvet`.

## 1. Zero Runtime Dependencies (Python 3.11+ Stdlib Only)
- `pyproject.toml` `[project].dependencies` MUST remain empty (`Requires-Dist` MUST be absent in built wheels).
- Never import third-party packages at runtime inside `src/asyncvet/` (optional ecosystem integrations such as `pytest` are loaded strictly under plugin/test entry points).
- Never execute target source code (`eval`, `exec`, dynamic imports); static analysis uses `ast.parse()` and `tokenize.generate_tokens()` strictly read-only. Never use `pickle`, `marshal`, or `shell=True`.

## 2. Pull Request & Contributor Protection (Strict Merge-First Policy)
- **NEVER run `gh pr close` on any external Pull Request** without explicit repository owner approval — even if a branch has conflicts, failing CI, or overlap with `main`.
- **NEVER copy, cherry-pick, or re-implement an external contributor's PR onto `main`**.
- Only two actions are valid for external PRs:
  1. **Merge it** (`gh pr merge <num> --squash`) once code quality, security, and CI checks are green.
  2. **Review it constructively & keep it OPEN** (`gh pr review`) with actionable guidance so the contributor earns a genuine **Merged PR**.
- Do not close or silently implement open contributor backlog issues (such as `good first issue` / `help wanted` issues) unless explicitly directed by the maintainer.

## 3. Code, Testing & False-Positive Discipline
- Follow TDD: add failing regression tests before implementing fixes or new rules/engines. Never delete existing tests or weaken assertions.
- Never add repository-specific allowlists or brittle heuristics to paper over corpus false positives; diagnose and fix the underlying AST/CFG/symbol-resolution root cause.
- Maintain strict typing (`mypy --strict src/asyncvet`) and keep incremental disk caches pure JSON with clean `CACHE_SCHEMA_VERSION` bumps on schema/diagnostic changes.

## 4. Mandatory Local Verification Gates
Before considering any change complete, verify from repository root:
```bash
uv run ruff check src/ tests/ scripts/ examples/
uv run ruff format --check src/ tests/ scripts/ examples/
uv run mypy --strict src/asyncvet
uv run asyncvet check --no-cache src/ tests/ scripts/
uv run python scripts/verify_docs.py
uv run pytest -q
```
When validating cross-version compatibility, run `uv run --isolated --python <3.11|3.12|3.13|3.14> --group dev pytest -q`.
