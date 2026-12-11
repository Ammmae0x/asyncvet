# Editor Integration (`asyncvet lsp`)

`asyncvet` includes a **zero-dependency Language Server Protocol (LSP) server** built strictly on the Python 3.11+ standard library:

```bash
asyncvet lsp
# or
python -m asyncvet lsp
```

Once configured, your editor maintains a persistent in-memory `ProjectIndex` across edits and displays inline squiggles for all 31 built-in rules (`AV001`–`AV031`) with sub-second incremental latency as you type (`didOpen` / `didChange` re-parses only the edited buffer, `~1.5 ms` median on a 180-file workspace), along with reverse-call-graph transitive caller updates and `relatedInformation` links pointing to synchronous helpers on save (`didSave`).

In addition to push diagnostics, `asyncvet lsp` exposes interactive IDE capabilities:

- **`textDocument/documentSymbol` (`documentSymbolProvider`)**: Returns a hierarchical outline distinguishing `[async]` / `[async · blocking risk]` entrypoints from `[sync]` / `[sync · blocking]` helpers inside classes and modules.
- **`workspace/symbol` (`workspaceSymbolProvider`)**: Fast workspace-wide search across all classes and functions indexed in `ProjectIndex`.
- **`textDocument/codeAction` (`codeActionProvider`)**: Returns Quick Fix edits to suppress a diagnostic with `# asyncvet: ignore[AVxxx]`, automatically merging into existing bracketed ignore lists while preserving trailing `-- reason` explanations.
- **`DiagnosticTag.Unnecessary`**: When `initializationOptions.warnUnusedIgnores` is `true` (or `asyncvet.warnUnusedIgnores` in VS Code), stale `# asyncvet: ignore[...]` comments carry `tags: [1]` so editors dim dead suppressions automatically.
- **`textDocument/hover` (`hoverProvider`)**: Displays call signatures, `async`/`sync` callee classification, multi-hop blocking chains, or rule summaries + documentation links at the cursor position.
- **`textDocument/inlayHint` (`inlayHintProvider`)**: Shows inline blocking-hop hints (`/* ⚠ blocks via ... */`) on `AV002`/`AV004` calls and `/* ✓ offloaded */` hints on thread-offloaded calls (`asyncio.to_thread`, `run_in_executor`, `run_in_threadpool`, `sync_to_async`, or `offload-functions`). Disable offloaded hints via `initializationOptions: { "inlayHints": { "offloaded": false } }`.
- **`workspace/executeCommand` (`executeCommandProvider`)**: Executes `asyncvet.blockingGraph` (optionally scoped to a URI argument) and returns a Mermaid flowchart of the detected blocking call chains.
- **`$/cancelRequest`**: Safely cancels pending LSP requests with JSON-RPC error code `-32800` (`RequestCancelled`).

> **Security, Stability & Performance Notes**: Messages over `stdio` are strictly bounded (`16 MiB` max payload), mid-keystroke `SyntaxError` states preserve the last valid workspace index without crashing or stalling keystrokes, unsaved in-memory editor buffers never overwrite the on-disk `.asyncvet_cache/` until `didSave`, out-of-workspace/non-Python URIs are ignored safely, and `--debug` logs strictly to `stderr`.

---

## Neovim

### Native LSP (`Neovim 0.11+` `vim.lsp.config`)

```lua
vim.lsp.config("asyncvet", {
  cmd = { "asyncvet", "lsp" },
  filetypes = { "python" },
  root_markers = { "pyproject.toml", "asyncvet.toml", ".asyncvet.toml", ".git" },
})
vim.lsp.enable("asyncvet")
```

### `nvim-lspconfig` Custom Server

```lua
local configs = require("lspconfig.configs")
local util = require("lspconfig.util")

if not configs.asyncvet then
  configs.asyncvet = {
    default_config = {
      cmd = { "asyncvet", "lsp" },
      filetypes = { "python" },
      root_dir = util.root_pattern("pyproject.toml", "asyncvet.toml", ".asyncvet.toml", ".git"),
      single_file_support = true,
    },
  }
end
require("lspconfig").asyncvet.setup({})
```

---

## Helix (`~/.config/helix/languages.toml`)

```toml
[language-server.asyncvet]
command = "asyncvet"
args = ["lsp"]

[[language]]
name = "python"
language-servers = ["ty", "ruff", "asyncvet"]
```

---

## Zed (`~/.config/zed/settings.json`)

```json
{
  "lsp": {
    "asyncvet": {
      "binary": {
        "path": "asyncvet",
        "arguments": ["lsp"]
      }
    }
  },
  "languages": {
    "Python": {
      "language_servers": ["asyncvet", "..."]
    }
  }
}
```

---

## VS Code

### Official VS Code Extension (`editors/vscode/`)

Install or develop the official **AsyncVet VS Code extension** (`v1.0.0`, Marketplace `ammmae0x.asyncvet`) from [`editors/vscode/`](../editors/vscode/) ([documentation](../editors/vscode/README.md)):

- Live `asyncvet lsp` diagnostics, `documentSymbol` outlines, `workspace/symbol` search, `Call Hierarchy`, hover call chains, `offloaded` inlay hints, and `asyncvet.warnUnusedIgnores` dimming
- Offline interactive **Blocking Call Graph** Webview panel (`AsyncVet: Show Blocking Call Graph`)
- Command Palette actions: **Run Architecture Audit Scorecard**, **Audit Inline Suppressions**, **Export Interactive HTML Report**, **Create / Update Baseline File**, **Explain Rule**, **Run Doctor**, and **Apply Safe Fixes to Current File**
- Workspace virtualenv (`.venv`, `venv`, `.conda`), `PATH`, and `uvx` automatic executable discovery (`asyncvet.executablePath`)

### Task Integration (Zero Extensions Required)

Add a problem-matching task in `.vscode/tasks.json` to populate the **Problems** panel:

```json
{
  "version": "2.0.0",
  "tasks": [
    {
      "label": "asyncvet: check workspace",
      "type": "shell",
      "command": "asyncvet check src/",
      "group": "test",
      "problemMatcher": {
        "owner": "asyncvet",
        "fileLocation": ["relative", "${workspaceFolder}"],
        "pattern": {
          "regexp": "^([^:]+):(\\d+):(\\d+):\\s+(AV\\d+)\\s+\\[(error|warning|info)\\]\\s+(.*)$",
          "file": 1,
          "line": 2,
          "column": 3,
          "code": 4,
          "severity": 5,
          "message": 6
        }
      }
    }
  ]
}
```

Or connect any generic VS Code stdio LSP extension (for example, pointing a generic language-client configuration to command `asyncvet` with args `["lsp"]` on language ID `python`).

## Call Hierarchy, Rule Links & Opt-In CodeLens

The `asyncvet lsp` server advertises `callHierarchyProvider`. Use **Call Hierarchy** on any `async def` or `sync def` symbol to walk `callHierarchy/incomingCalls` from a blocking sink back to every affected async endpoint, and `callHierarchy/outgoingCalls` to inspect downstream hops. Incoming and outgoing entries include exact `fromRanges`.

Every diagnostic carries `codeDescription.href` pointing at `https://github.com/Ammmae0x/asyncvet/blob/main/docs/rules/<RULE_ID>.md`, so rule codes are clickable.

Set `asyncvet.codeLens.enabled` to `true` (default `false`) to show a CodeLens above `async def` functions with `AV001`/`AV002`/`AV022`/`AV024` findings. The lens runs `asyncvet.showBlockingGraph`. The server forwards the setting through `initializationOptions.codeLens.enabled`, and `textDocument/codeAction` provides one-click `# asyncvet: ignore[...]` Quick Fixes.
