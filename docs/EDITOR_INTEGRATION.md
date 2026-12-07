# Editor Integration (`asyncvet lsp`)

`asyncvet` includes a **zero-dependency Language Server Protocol (LSP) server** built strictly on the Python 3.11+ standard library:

```bash
asyncvet lsp
# or
python -m asyncvet lsp
```

Once configured, your editor displays inline squiggles for `AV001`–`AV013` as you type (`didOpen` / `didChange`), along with multi-hop `relatedInformation` links pointing to the synchronous helpers involved in transitive `AV002` blocking chains on save (`didSave`).

> **Security & Performance Notes**: Messages over `stdio` are strictly bounded (`16 MiB` max payload), unsaved in-memory editor buffers never overwrite the on-disk `.asyncvet_cache/`, and `--debug` logs strictly to `stderr`.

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
