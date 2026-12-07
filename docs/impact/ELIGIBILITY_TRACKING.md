# Claude for Open Source — Eligibility Tracking

Official program page: `https://claude.com/contact-sales/claude-for-oss`

> Note: Program rules and thresholds may change. Always verify the latest official eligibility criteria on Anthropic's page before applying.

## General Baseline Requirements Check

| Requirement | Current Status (`2026-12-07`) | Details / Action Needed |
| :--- | :--- | :--- |
| Individual natural person (18+, eligible region) | Owner verifies | Personal eligibility verified at application time |
| GitHub account >= 2 years old | **Pending (`2027-11-04`)** | `Ammmae0x` created `2025-11-04T10:53:14Z` (~13 months old as of `2026-12-07`) |
| Public OSS activity in previous 90 days | **Active** | Public `Ammmae0x/asyncvet` repo & ongoing commits |
| OSI-approved license | **Met** | MIT License (`LICENSE`) |

## Qualification Pathways vs. Current Verified Evidence

| Pathway | Official Threshold | Current Verified Value | Status |
| :--- | :--- | :---: | :--- |
| **1a. Dependent Repositories** | >= 500 dependent repositories | `0` | Long-term target |
| **1b. Dependent Packages** | >= 100 dependent packages | `0` | Long-term target |
| **1c. Monthly Package Downloads** | >= 200,000 combined monthly downloads | `0` (not yet on PyPI) | Blocked on PyPI launch + adoption |
| **2. Core Contributor** | Recognized committer/maintainer in foundation or language project | None | Not primary path |
| **3. Active External Contributor** | >= 100 merged PRs in public non-owned repos (last 12 months) | `0` | Complementary track (contributing fixes to Ruff/pytest/MCP/FastAPI ecosystem) |
| **4. Community Builder** | >= 20 unique external human contributors with merged PRs in 1 repo (last 12 months) | `0` | Target over next 12 months via `docs/GOOD_FIRST_ISSUES.md` |
| **5. Critical Infrastructure** | OpenSSF Criticality Score >= 0.4 | Not scored yet | Long-term target |
| **6. Ecosystem Impact (Discretionary)** | Meaningful infrastructure/dev-tooling project depended on by OSS ecosystem | Initial `v0.1.0` launch | Viable once real OSS projects adopt `asyncvet` in CI/tests |

## Honest Assessment

As of `2026-12-07`, `Ammmae0x` is **not yet eligible** because:
1. The GitHub account (`2025-11-04`) reaches the 2-year baseline on **`2027-11-04`**, giving ~11 months of runway to build genuine, verifiable adoption and community contributions.
2. `asyncvet` is launching at Day-0 (`v0.1.0`), so downstream dependencies, downloads, and external contributors start at `0`.
