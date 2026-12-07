# Release Process

`asyncvet` follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html) (`MAJOR.MINOR.PATCH`).

## Compatibility & Deprecation Policy

- **Rule IDs (`AV001`–`AV012`)** are permanent identifiers; rule behavior or severity changes require release-note documentation, and breaking removals wait at least one `MINOR` deprecation cycle.
- **Public Python API** (`analyze_paths`, `AsyncVetConfig`, `loop_guard`, `Diagnostic`, `AnalysisReport`) and **JSON/baseline `schema_version = "1.0"`** maintain backward compatibility within `0.1.x` and all future `1.x` releases.
- **CLI exit codes** (`0` clean, `1` diagnostics >= `--fail-on`, `2` CLI/config/parse error) are stable across releases.

## Preparing a Release

1. Update version in `pyproject.toml` and `src/asyncvet/__init__.py`.
2. Update `CHANGELOG.md` moving entries from `[Unreleased]` to `[X.Y.Z] - YYYY-MM-DD`.
3. Run the full local verification suite across Python 3.11–3.14:
   ```bash
   uv run pytest -v
   uv run ruff check src/ tests/ scripts/ examples/
   uv run ruff format --check src/ tests/ scripts/ examples/
   uv run mypy --strict src/asyncvet
   uv run asyncvet check src/ tests/ scripts/
   uv run python scripts/verify_docs.py
   ```
4. Build and smoke-test distributions locally:
   ```bash
   uv build
   ```
5. Commit release prep, tag (`git tag -a vX.Y.Z -m "vX.Y.Z"`), and push branch + tag to trigger `.github/workflows/release.yml`.
6. Create GitHub Release from the tag attaching `.whl`, `.tar.gz`, and `SHA256SUMS.txt`.

## PyPI Trusted Publishing (Maintainer Manual Gate)

`.github/workflows/release.yml` includes a `publish-pypi` job using OIDC Trusted Publishing (`pypa/gh-action-pypi-publish`), gated by repository variable `PYPI_TRUSTED_PUBLISHING_ENABLED == 'true'`. Packages are **never** published automatically until the maintainer configures Trusted Publishing on PyPI and sets that repository variable.
