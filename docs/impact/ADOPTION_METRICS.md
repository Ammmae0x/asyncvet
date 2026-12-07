# Adoption Metrics

This file tracks verifiable real-world usage across package registries, GitHub dependents, and integrations. Estimates are never presented as verified figures.

## Package Registry & Downstream Usage (`2026-12-07`)

| Channel | Metric | Verified Value | Evidence Source |
| :--- | :--- | :---: | :--- |
| **PyPI (`asyncvet`)** | Monthly downloads | `0` (not published yet) | `https://pypistats.org/api/packages/asyncvet/recent` |
| **GitHub** | Stars / Forks | Initialized on launch | `https://api.github.com/repos/Ammmae0x/asyncvet` |
| **GitHub Dependency Graph** | Dependent repositories | `0` | `https://github.com/Ammmae0x/asyncvet/network/dependents` |
| **Downstream PyPI Packages** | Dependent packages | `0` | `libraries.io` / `deps.dev` once published |
| **GitHub Actions** | Projects using `Ammmae0x/asyncvet` | `0` | GitHub Code Search |
| **Release Frequency** | Tagged releases | `1` (`v0.1.0`) | `https://github.com/Ammmae0x/asyncvet/releases` |

## Quality & Integration Checkpoints

- [x] Zero-dependency wheel & sdist verified across Python 3.11, 3.12, 3.13, and 3.14.
- [x] Real integration examples included in `examples/fastapi_service/`, `examples/mcp_agent_loop/`, and `examples/pytest_runtime_guard/`.
- [ ] Publish `asyncvet` to PyPI via OIDC Trusted Publishing.
- [ ] Verify listing on `deps.dev` and `pypistats.org` after PyPI publication.
