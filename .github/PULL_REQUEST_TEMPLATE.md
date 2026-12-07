## Summary

Describe what this pull request changes and why.

## Related Issue

Closes #

## Verification Checklist

- [ ] Added or updated tests (positive + negative cases where applicable)
- [ ] `uv run pytest -v` passes
- [ ] `uv run ruff check src/ tests/ scripts/ examples/` and `uv run ruff format --check src/ tests/ scripts/ examples/` pass
- [ ] `uv run mypy --strict src/asyncvet` passes
- [ ] `uv run asyncvet check src/ tests/ scripts/` passes
- [ ] `uv run python scripts/verify_docs.py` passes (if docs/rules changed)
