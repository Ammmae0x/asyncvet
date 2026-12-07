# 12-Month Community & Ecosystem Roadmap

This roadmap defines realistic operational milestones for growing `asyncvet` through engineering quality and real developer utility. No numerical download or contributor count is guaranteed; every target is paired with concrete execution work.

## Months 1–3: Foundation & PyPI Launch

- Publish `v0.1.0` to PyPI via OIDC Trusted Publishing and verify `deps.dev` / `pypistats.org` tracking.
- Address early user feedback, false positives, and Windows/Linux/macOS edge cases (`v0.1.x` patch releases).
- Publish technical deep-dive comparing intra-procedural vs inter-procedural async bug detection using real FastAPI and MCP examples.
- Maintain <=72h response times on GitHub issues and PRs; curate beginner-friendly signature/rule issues (`docs/GOOD_FIRST_ISSUES.md`).

## Months 4–6: Precision & Framework Integrations (`v0.2.0`)

- Ship `v0.2.0` with incremental index caching, `except*` (`ExceptionGroup`) cancellation rules, and inter-procedural sync-lock-across-`await` checks.
- Publish framework integration guides for FastAPI, aiohttp, and MCP Python SDK servers.
- Contribute bug fixes and async verification PRs upstream to adjacent Python OSS repositories (e.g., async libraries, linters, MCP servers) to build authentic ecosystem relationships.

## Months 7–9: Ecosystem Adoption (`v0.3.0`)

- Expand community-contributed signature packs (`sqlalchemy`, `boto3`, `pika`, `paramiko`, `PIL`).
- Support `asyncvet doctor` and pre-commit / GitHub Code Scanning showcase adoption across open-source Python projects.
- Review `scripts/collect_impact_metrics.py` monthly and document real downstream integrations with verifiable links.

## Months 10–12: Sustainability & Governance Maturity (`2027-11-04` Readiness)

- Promote reliable, active repeat contributors to triage / co-maintainer roles.
- Prepare `v1.0.0` stability commitment after real-world production feedback across diverse Python async codebases.
- Re-evaluate `docs/impact/ELIGIBILITY_TRACKING.md` once the GitHub account passes its 2-year anniversary (`2027-11-04`) using verified metrics only.
