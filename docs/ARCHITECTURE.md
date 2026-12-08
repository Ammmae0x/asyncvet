# Architecture of `asyncvet`

`asyncvet` combines two complementary verification layers in a single zero-dependency Python package:

1. **Inter-Procedural Static Analyzer** (`asyncvet check`, `asyncvet baseline`)
2. **Runtime Event-Loop & Task-Leak Guard** (`asyncvet.loop_guard`, `pytest --asyncvet`)

---

## High-Level Data Flow

```mermaid
flowchart LR
    Targets["Python Files / Dirs"] --> Discover["discover_python_files (symlink & size guarded)"]
    Discover --> Indexer["AST & Tokenizer Indexer (read-only)"]
    Indexer --> CallGraph["BFS Call-Graph Engine (max_depth, cycle-safe)"]
    Indexer --> DirectRules["Intra-Procedural Rules (AV001, AV003, AV005-AV013)"]
    CallGraph --> TransitiveRules["Inter-Procedural Rules (AV002, AV004)"]
    DirectRules --> Filter["Config & Baseline Filter"]
    TransitiveRules --> Filter
    Filter --> Formatters["Text | JSON | SARIF 2.1.0 | GitHub | GitLab | LSP"]
```

---

## Package Modules (`src/asyncvet/`)

| Module | Responsibility |
| :--- | :--- |
| `models.py` | Immutable `Severity`, `Category`, `Location`, `CallHop`, `Diagnostic`, `RuleSpec`, `AnalysisReport`, and SHA-256 `compute_fingerprint`. |
| `signatures.py` | Built-in database of blocking I/O/DNS/subprocess/DB/CPU calls, offload wrappers (`asyncio.to_thread`, `run_in_executor`, `run_in_threadpool`, `sync_to_async`), blocking iterators, sync locks, and nested loop runners. |
| `config.py` | TOML config discovery (`asyncvet.toml`, `.asyncvet.toml`, `pyproject.toml`) and `tokenize`-based inline suppression parser (`# asyncvet: ignore[...]`, `# noqa: AVxxx`). |
| `indexer.py` | Read-only `ast.parse` indexer supporting `src/` and flat layouts, `__init__.py` re-exports, relative imports, memoized class/Protocol/ABC hierarchy indexes, FastAPI `Depends` / Litestar `Provide` narrowing, cross-file return types, `@property` resolution, `functools.partial`, offload boundaries, and single-module incremental re-indexing (`update_module_in_index`) for LSP edits. |
| `cache.py` | Incremental SHA-256-keyed JSON AST/summary cache (`CACHE_SCHEMA_VERSION = "2.3"`) with atomic writes, config-hash invalidation, and a `2s`-racy-mtime-guarded `(file_size, file_mtime_ns)` stat fast path that skips reading unchanged `.py` files. |
| `callgraph.py` | Reverse-reachability pre-filtered BFS over direct, inherited, and bounded `Protocol`/`ABC` `[impl]` helper edges starting from each `async def` (optionally scoped via `async_rel_filter`), plus reverse-call-graph transitive impact discovery (`compute_impacted_scope`) for `--changed-since` and LSP `didSave`. |
| `graph.py` | Inter-procedural blocking-chain and bounded full-project call-graph extraction with ASCII, Mermaid, and Graphviz DOT renderers. |
| `lsp.py` | Zero-dependency JSON-RPC 2.0 `stdio` Language Server (`16 MiB` bounded framing, `file://` URI normalization, persistent in-memory `ProjectIndex`, sub-second incremental `didOpen`/`didChange` single-file analysis, reverse-call-graph `didSave` invalidation, and `SyntaxError`-resilient state). |
| `rules.py` | Canonical registry of `AV001`–`AV013` metadata, explanations, suppression snippets, and before/after examples. |
| `analyzer.py` | Runs all 13 static rules against the `ProjectIndex` (`analyze_index`, supporting scoped `target_rel_paths` for incremental LSP publishing), using single-pass scope summaries (`_scan_own_scope_summary`), `AV013` lock-across-await flow analysis, branch-aware `AV005` retention, and CFG-aware `AV007` cancellation analysis, then applies suppressions/baselines and returns sorted diagnostics. |
| `baseline.py` | Deterministic JSON baseline writer/reader and ratchet helper tracking both suppressed matches and newly resolved baseline entries. |
| `formatters.py` | Text (with `cp1252`-safe ASCII fallback), JSON, SARIF 2.1.0 (with `codeFlows` / `threadFlows`), escaped GitHub Actions annotations, GitLab Code Quality JSON, and `--statistics` summaries. |
| `guard.py` | Thread- and `ContextVar`-scoped runtime stdlib patching (`time.sleep`, `open`, blocking `socket.connect`, `subprocess`, `sqlite3.connect`, `BaseEventLoop.create_task`) using dynamic `_SAVED_ORIGINALS`, context-scoped task-leak tracker, and periodic lag watchdog. |
| `pytest_plugin.py` | `pytest11` entry point registering `--asyncvet` CLI options, `asyncvet` / `no_asyncvet` markers, `asyncvet_guard` fixture, and coroutine test wrappers. |
| `cli.py` | Argument parser and subcommand dispatch (`check`, `baseline`, `rules`, `explain`, `graph`, `lsp`, `init`, `doctor`). |

---

## Design Principles & Invariants

1. **Read-Only Static Analysis**: Target files are parsed via `ast.parse()` and `tokenize.generate_tokens()`, never imported or executed.
2. **Thread-Scoped Runtime Guards**: `AsyncLoopGuard` records `threading.get_ident()` on activation so work legitimately offloaded via `asyncio.to_thread()` or worker threads (`aiosqlite`) runs unblocked while accidental calls on the event-loop thread fail fast.
3. **Guaranteed Unpatching**: `__aexit__` and `__exit__` always restore original stdlib callables in a `finally` block before raising `TaskLeakError` or `EventLoopLagError`.
4. **Zero Runtime Dependencies**: Pure Python 3.11+ standard library eliminates dependency conflicts in downstream projects.

---

## License Evaluation (MIT vs. Apache-2.0)

`asyncvet` uses the **MIT License** rather than Apache-2.0:
- `asyncvet` is a pure-Python developer verification CLI, `pytest` plugin, and library. Downstream teams expect to add dev/test dependencies without patent-clause review friction or license-compatibility audits against GPLv2/MIT/BSD ecosystems.
- MIT is universally recognized as an OSI-approved permissive license accepted by foundations, enterprises, and Anthropic's Claude for Open Source eligibility rules.

---

## Security Architecture & Threat Model

1. **Untrusted Repository Scanning**: `asyncvet` never imports, compiles to bytecode execution, or runs `eval()`/`exec()` on analyzed files. Only `ast.parse()` and `tokenize.generate_tokens()` operate on UTF-8 source text.
2. **Denial-of-Service & Filesystem Safety**:
   - `discover_python_files` enforces `is_relative_to(resolved_root)` so symlinks escaping the scanned project root are skipped, and tracks resolved directory realpaths (`visited_dirs`) to prevent infinite symlink loops.
   - Files larger than `max_file_size_bytes` (default `2 MiB`) are skipped with a recorded parse warning rather than exhausting memory on generated code.
   - `find_transitive_blocking_calls` tracks a per-query `visited` set and enforces `max_depth` (default `8`) to bound cyclic call graphs in `O(V + E)` time.
3. **CI Output Safety**: `format_github` escapes `%`, `\r`, `\n`, `:`, and `,` so source expressions cannot inject unintended GitHub Actions workflow commands.
4. **Zero Third-Party Runtime Dependencies**: Reduces supply-chain attack surface to zero external packages at runtime.

---

## Explicit Limitations

- **Task Lifetime (`AV005`)**: Static analysis inspects local bindings, mutually exclusive `If`/`Match` branches, loop overwrites, collections, `TaskGroup` managers, and `add_done_callback(discard)` patterns within the enclosing scope; arbitrary cross-module heap aliasing cannot be proven statically.
- **Dynamic Dispatch & Fan-out**: Unannotated structural interfaces exceeding `MAX_DISPATCH_FANOUT = 8`, metaclasses, and computed `getattr` targets are outside static call-graph guarantees.
- **No `pickle`/`marshal` or Shell Execution**: Incremental caching uses pure JSON (`cache.py`), and `--changed-since` validates git refs strictly against leading-dash flag injection before invoking `git` without a shell.
- **Runtime Guard Pre-Bound References**: `AsyncLoopGuard` dynamically saves and restores active stdlib module attributes; callables imported by value (`from time import sleep`) before guard activation bypass module-attribute patches.

---

## Versioning, Backward Compatibility & Extensibility

- **Semantic Versioning**: Follows SemVer (`MAJOR.MINOR.PATCH`). Permanent rule IDs (`AV001`–`AV013`) will never be silently reassigned; behavior tightening or deprecations happen across `MINOR` releases with migration notes in `CHANGELOG.md`.
- **Schema Stability**: JSON (`schema_version = "1.0"`), deterministic `.asyncvet-baseline.json` fingerprints, and SARIF 2.1.0 outputs remain backward compatible across `0.1.x` and `1.x`.
- **Extensibility**: Users can extend blocking signatures (`extra-blocking-calls`), allowlist vetted functions (`safe-calls`), and register custom thread-offload helpers (`offload-functions`) directly in `pyproject.toml` without modifying source code.
