# Impact Overview (`asyncvet`)

This directory tracks verifiable ecosystem impact, community health, adoption metrics, and Claude for Open Source eligibility readiness for [`Ammmae0x/asyncvet`](https://github.com/Ammmae0x/asyncvet).

## Guiding Principles

1. **Software quality comes first**: Every metric is strictly observational—never inflate downloads, split PRs artificially, count bots as human contributors, or merge low-quality changes.
2. **Evidence over estimates**: Every number reported in `docs/impact/` must link directly to reproducible API outputs (`scripts/collect_impact_metrics.py`), GitHub graphs, or public registry statistics.
3. **Clear attribution**: Contributions are segmented explicitly into:
   - Project owner (`Ammmae0x`)
   - External human contributors
   - Bots & automation (`dependabot[bot]`, `github-actions[bot]`, etc.)

## Day-0 Baseline Snapshot (`2026-12-07`)

| Metric | Verified Value | Evidence Source |
| :--- | :---: | :--- |
| Public repository | `Ammmae0x/asyncvet` (MIT License) | GitHub (`gh repo view Ammmae0x/asyncvet`) |
| Initial release | `v0.1.0` | Git tag & GitHub Release |
| External human contributors | `0` | GitHub `/repos/Ammmae0x/asyncvet/contributors` |
| PyPI monthly downloads | `0` (not yet published to PyPI) | `https://pypi.org/pypi/asyncvet/json` |
| Dependent GitHub repositories | `0` | GitHub Dependency Graph |
| OpenSSF Criticality Score | Not yet scored | OpenSSF Criticality Score dataset |

Run `uv run python scripts/collect_impact_metrics.py` at any time to regenerate a live verified snapshot from GitHub's REST API.
