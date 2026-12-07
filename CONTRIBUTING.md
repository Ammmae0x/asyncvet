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
  1. Adding well-documented blocking signatures to [src/asyncvet/signatures.py](src/asyncvet/signatures.py) (e.g., `sqlalchemy`, `paramiko`, `pika`, `kafka-python`, `PIL.Image.open`).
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

## Pull Request Process

1. Fork the repository and create a descriptive branch (`feat/add-sqlalchemy-signatures`, `fix/av005-walrus-retention`).
2. Keep pull requests focused on one logical change.
3. Run the full verification commands above locally before opening the PR.
4. Fill out the PR template honestly, describing what changed, why, and how it was tested.
5. Maintainer target turnaround: initial review within 3–5 business days.

## License

By contributing, you agree that your contributions will be licensed under the [MIT License](LICENSE).
