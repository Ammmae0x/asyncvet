# Changelog

All notable changes to the `asyncvet` VS Code extension are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this extension adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.5.0] - 2026-12-09

### Added

- **Official `asyncvet lsp` Language Server Client**: Connects to `asyncvet lsp` over `stdio` (`shell: false`) to deliver sub-second incremental diagnostics for all 18 static rules (`AV001`–`AV013`, `AV015`–`AV019`), `relatedInformation` pointing to synchronous call-chain hops, live call-chain `textDocument/hover`, and `textDocument/inlayHint` (`/* ✓ offloaded */` and `/* ⚠ blocks via ... */`).
- **Zero-Config Executable Discovery**: Resolves `asyncvet` automatically from `asyncvet.executablePath` (supporting `${workspaceFolder}`), workspace virtual environments (`.venv` / `venv`), system `PATH`, or optional `uvx --from asyncvet asyncvet` fallback (`asyncvet.useUvxFallback`).
- **Interactive Offline Blocking Call Graph Webview (`AsyncVet: Show Blocking Call Graph`)**: Renders multi-hop async-to-blocking call chains inside VS Code with CSP-hardened offline HTML/SVG, node filtering, and click-to-highlight paths, plus an editor title button for Python files.
- **Rule Explainer (`AsyncVet: Explain Rule`)**: Displays formatted rule documentation, bad/good examples, and inline suppression syntax via `asyncvet explain <RULE_ID> --json`.
- **Environment Doctor (`AsyncVet: Run Doctor (Environment Check)`)**: Runs `asyncvet doctor --json` and reports Python version, discovered configuration, active rules, cache state, and `pytest11` plugin status.
- **Safe Auto-Fixes (`AsyncVet: Apply Safe Fixes to Current File` & `asyncvet.autoFixOnSave`)**: Applies strictly safe, format-preserving `asyncvet fix` edits on demand or on save, without enabling `--unsafe-fixes`.
- **Diagnostics & Tracing Controls**: Added `AsyncVet: Restart Language Server`, `AsyncVet: Show Output`, `asyncvet.trace.server`, `asyncvet.debugLsp`, `asyncvet.inlayHints.offloaded`, and `asyncvet.extraArgs`.
