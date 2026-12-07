# Contributing to asyncvet

Thank you for considering contributing to `asyncvet`! Every meaningful contribution—whether adding a library blocking signature, improving call-graph precision, tightening documentation, or fixing an edge case—directly helps Python developers ship more reliable async services.

## Local Development Setup

Requirements:
- Python **3.11+** (CI tests on 3.11, 3.12, 3.13, and 3.14)
- [`uv`](https://docs.astral.sh/uv/) (recommended) or `pip`

```bash
git clone https://github.com/Ammmae0x/asyncvet.git
cd asyncvet

# Install dev environment and run all checks
uv sync --group dev
uv run pytest -v
uv run ruff check src/ tests/ scripts/ examples/
uv run ruff format --check src/ tests/ scripts/ examples/
uv run mypy --strict src/asyncvet
uv run asyncvet check src/ tests/ scripts/
uv run python scripts/verify_docs.py
```

## Finding Something to Work On

- Check [docs/GOOD_FIRST_ISSUES.md](docs/GOOD_FIRST_ISSUES.md) and GitHub Issues labeled `good first issue` or `help wanted`.
- High-impact areas for first-time contributors:
  1. Adding well-documented blocking signatures to [src/asyncvet/signatures.py](src/asyncvet/signatures.py) with async disambiguation (e.g., `grpc` vs. `grpc.aio`, `dns.resolver` vs. `dns.asyncresolver`, `ldap3`, `paramiko.SFTPClient` — see [issue #17](https://github.com/Ammmae0x/asyncvet/issues/17)).
  2. Writing regression tests in [tests/test_rules.py](tests/test_rules.py) or [tests/test_callgraph.py](tests/test_callgraph.py) for false positives / false negatives.
  3. Improving documentation, examples, and rule explanations.

## Code Style & Engineering Standards

- **Zero runtime dependencies**: `pyproject.toml` `[project.dependencies]` must stay empty (`[]`). Everything in `src/asyncvet/` uses Python standard library modules only.
- **Static-only analysis**: `asyncvet` must **never** `import`, `eval()`, or `exec()` scanned target files during static analysis.
- **Strict typing**: All modules under `src/asyncvet/` must pass `mypy --strict`.
- **Formatting & linting**: Keep `ruff check` and `ruff format --check` clean (100-char line length).
- **Testing requirements**:
  - New rules or signature additions must include both positive (flagged) and negative (clean/offloaded) tests.
  - Bug fixes must include a minimal reproducing test case.
  - Document any static or runtime limitations honestly in [README.md](README.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## How to Add or Extend a Rule or Runtime Guard Check

- **Adding blocking signatures**: Add `BlockingSignature` entries to `BLOCKING_SIGNATURES` in [src/asyncvet/signatures.py](src/asyncvet/signatures.py) and positive + `asyncio.to_thread` negative tests in [tests/test_rules.py](tests/test_rules.py).
- **Adding or extending a static rule**:
  1. Register rule metadata and bad/good examples in [src/asyncvet/rules.py](src/asyncvet/rules.py).
  2. Collect required AST/type facts in [src/asyncvet/indexer.py](src/asyncvet/indexer.py), call-graph propagation in [src/asyncvet/callgraph.py](src/asyncvet/callgraph.py), and diagnostic checks in [src/asyncvet/analyzer.py](src/asyncvet/analyzer.py).
  3. Add positive, negative, and suppression regression tests under [tests/](tests/), then update [README.md](README.md) and [docs/API_REFERENCE.md](docs/API_REFERENCE.md) so [scripts/verify_docs.py](scripts/verify_docs.py) passes.
- **Adding a runtime guard check**:
  1. Extend `LoopGuardConfig`, `_PATCH_TARGETS`, and `_FALLBACK_ORIGINALS` in [src/asyncvet/guard.py](src/asyncvet/guard.py) (preserving worker threads and `_GUARD_LOCK`-safe unpatching), and expose options in [src/asyncvet/pytest_plugin.py](src/asyncvet/pytest_plugin.py) if needed.
  2. Add concurrent, cancellation, and multi-thread tests in [tests/test_guard_runtime.py](tests/test_guard_runtime.py) and [tests/test_guard_hardening.py](tests/test_guard_hardening.py).

## Pull Request Process

1. Fork the repository and create a descriptive branch (`feat/add-sqlalchemy-signatures`, `fix/av005-walrus-retention`).
2. Keep pull requests focused on one logical change.
3. Run the full verification commands above locally before opening the PR.
4. Fill out the PR template honestly, describing what changed, why, and how it was tested.
5. Maintainer target turnaround: initial review within 3–5 business days.

## License

By contributing, you agree that your contributions will be licensed under the [MIT License](LICENSE).
