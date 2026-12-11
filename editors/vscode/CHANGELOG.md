# Changelog

All notable changes to the `asyncvet` VS Code extension are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this extension adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.1] - 2026-12-11

### Added

- **LSP Quick Fixes (`textDocument/codeAction`)**: Supports server-provided `quickfix` actions to suppress diagnostics with `# asyncvet: ignore[AVxxx]` or merge into existing bracketed ignores while preserving trailing `-- reason` comments.
- **`AV014` (`unbounded-task-loop-fanout`) Rule Catalog Support**: Added `AV014` to the built-in quick-ignore/explain rule picker for full `31`-rule `AV001`–`AV031` coverage.

## [1.0.0] - 2026-12-11

### Added

- **Document & Workspace Symbols**: Added `textDocument/documentSymbol` hierarchical outlines (marking `[async]` / `[async · blocking risk]` and `[sync]` / `[sync · blocking]`) and `workspace/symbol` workspace-wide search across indexed classes and functions.
- **Unused Suppression Dimming**: Added `asyncvet.warnUnusedIgnores` (forwarded in LSP `initializationOptions`) to mark stale `# asyncvet: ignore[...]` comments with `DiagnosticTag.Unnecessary`.
- **Architecture, Suppressions, HTML Dashboard & Baseline Commands**: Added `AsyncVet: Run Architecture Audit Scorecard`, `AsyncVet: Audit Inline Suppressions`, `AsyncVet: Export Interactive HTML Report`, and `AsyncVet: Create / Update Baseline File` in the Command Palette and Quick Actions menu.
- **Full `v1.0.0` Rule Catalog**: Updated built-in rule metadata for all 30 active static rules (`AV001`–`AV013`, `AV015`–`AV031`; `AV014` remains reserved).

## [0.6.0] - 2026-12-11

### Added

- **LSP Call Hierarchy**: `textDocument/prepareCallHierarchy`, `callHierarchy/incomingCalls`, and `callHierarchy/outgoingCalls` let you trace every upstream `async def` that reaches a blocking sink.
- **Clickable Rule Codes**: Diagnostics now carry `codeDescription.href` links to `docs/rules/AVxxx.md`.
- **Opt-In CodeLens**: `asyncvet.codeLens.enabled` (default `false`) shows lenses above `async def` functions with blocking or deadlock findings and opens the blocking call graph.

## [0.5.1] - 2026-12-10

### Changed

- **Marketplace Branding**: Added dark-theme `galleryBanner` metadata (`#0f172a`) and live Marketplace installation instructions (`ammmae0x.asyncvet`).
- **OIDC Trusted Publishing Automation**: Configured automated Visual Studio Marketplace releases using `@vscode/vsce` (`>= 4.1.1`) `--oidc` Trusted Publishing.

### Security

- **DevDependency Security Update**: Resolved moderate `minimatch` advisories (`GHSA-g3hv-75wg-m249`, `GHSA-c859-jr93-m5j4`) via a scoped `@vscode/vsce` `minimatch@^11.0.12` override while keeping zero runtime dependencies in the `.vsix` bundle.

## [0.5.0] - 2026-12-09

### Added

- **Official `asyncvet lsp` Language Server Client**: Connects to `asyncvet lsp` over `stdio` (`shell: false`) to deliver sub-second incremental diagnostics for all 18 static rules (`AV001`–`AV013`, `AV015`–`AV019`), `relatedInformation` pointing to synchronous call-chain hops, live call-chain `textDocument/hover`, and `textDocument/inlayHint` (`/* ✓ offloaded */` and `/* ⚠ blocks via ... */`).
- **Zero-Config Executable Discovery**: Resolves `asyncvet` automatically from `asyncvet.executablePath` (supporting `${workspaceFolder}`), workspace virtual environments (`.venv` / `venv`), system `PATH`, or optional `uvx --from asyncvet asyncvet` fallback (`asyncvet.useUvxFallback`).
- **Interactive Offline Blocking Call Graph Webview (`AsyncVet: Show Blocking Call Graph`)**: Renders multi-hop async-to-blocking call chains inside VS Code with CSP-hardened offline HTML/SVG, node filtering, and click-to-highlight paths, plus an editor title button for Python files.
- **Rule Explainer (`AsyncVet: Explain Rule`)**: Displays formatted rule documentation, bad/good examples, and inline suppression syntax via `asyncvet explain <RULE_ID> --json`.
- **Environment Doctor (`AsyncVet: Run Doctor (Environment Check)`)**: Runs `asyncvet doctor --json` and reports Python version, discovered configuration, active rules, cache state, and `pytest11` plugin status.
- **Safe Auto-Fixes (`AsyncVet: Apply Safe Fixes to Current File` & `asyncvet.autoFixOnSave`)**: Applies strictly safe, format-preserving `asyncvet fix` edits on demand or on save, without enabling `--unsafe-fixes`.
- **Diagnostics & Tracing Controls**: Added `AsyncVet: Restart Language Server`, `AsyncVet: Show Output`, `asyncvet.trace.server`, `asyncvet.debugLsp`, `asyncvet.inlayHints.offloaded`, and `asyncvet.extraArgs`.
