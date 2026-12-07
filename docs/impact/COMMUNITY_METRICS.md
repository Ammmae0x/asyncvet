# Community Metrics

This file tracks human community activity and maintainer responsiveness with strict separation between owner commits, external human contributors, and automated bots.

## Contribution Breakdown (Verified via GitHub API)

Snapshot date: **`2026-12-07`**

| Contributor Category | Unique Accounts | Merged PRs | Notes |
| :--- | :---: | :---: | :--- |
| Project owner (`Ammmae0x`) | 1 | — (initial commits) | Maintainer & author |
| External human contributors | 0 | 0 | Baseline Day-0 |
| Bots / automation (`*[bot]`) | 0 | 0 | Excluded from human contributor totals |

## Maintainer & Issue Health

| Metric | Target | Current Baseline (`2026-12-07`) |
| :--- | :---: | :---: |
| Issue first-response SLA | <= 72 hours | Baseline initialized |
| Security advisory acknowledgement | <= 72 hours | Baseline initialized (`SECURITY.md`) |
| Returning external contributors | >= 5 | 0 |
| Active co-maintainers | >= 2 | 1 (`Ammmae0x`) |

## Verification Command

```bash
uv run python scripts/collect_impact_metrics.py --format markdown
```

Evidence sources:
- `https://api.github.com/repos/Ammmae0x/asyncvet/pulls?state=closed`
- `https://api.github.com/repos/Ammmae0x/asyncvet/issues?state=all`
- `https://api.github.com/repos/Ammmae0x/asyncvet/contributors`
