# Good First Issues & Open Roadmap Backlog

Every task below maps to an **open GitHub issue** grounded in real-world async engineering and our 8-repository corpus audit. Please check [GitHub Issues](https://github.com/Ammmae0x/asyncvet/issues) and claim an issue before starting work.

---

### 1. Add Blocking Signatures for `grpc`, `ldap3`, `dns.resolver`, and `paramiko.SFTPClient` ([#17](https://github.com/Ammmae0x/asyncvet/issues/17))
- **Labels**: `enhancement`, `good first issue`, `help wanted`, `signatures`
- **Problem**: Services often mix synchronous `grpc.insecure_channel`, `dns.resolver.resolve`, `ldap3.Connection`, or `paramiko.SFTPClient` calls into `async def` handlers instead of `grpc.aio`, `dns.asyncresolver`, `asyncssh`, or `asyncio.to_thread`.
- **Expected Behavior**: `AV001` and `AV002` flag synchronous calls with clear async recommendations while keeping `grpc.aio.*` and `dns.asyncresolver.*` zero-FP.
- **Files**: `src/asyncvet/signatures.py`, `src/asyncvet/indexer.py`, `tests/test_signatures_matrix.py`
- **Difficulty**: Easy | **Background**: Python imports & async client libraries

### 2. Track `dict`-Subscript Task Overwrites & `asyncio.wait` Retention in `AV005` ([#19](https://github.com/Ammmae0x/asyncvet/issues/19))
- **Labels**: `enhancement`, `good first issue`, `help wanted`
- **Problem**: `AV005` tracks variables, `:=` walrus expressions, tuple unpacking, `asyncio.TaskGroup`, and mutually exclusive `If`/`Match` branches, while dynamic vs. static `dict`-subscript task overwrites (`tasks[key] = asyncio.create_task(...)`) and `asyncio.wait(tasks)` patterns need dedicated handling and regression coverage.
- **Expected Behavior**: Keep dynamic per-key dict retention and `asyncio.wait` sets zero-FP while catching repeated overwrites of constant keys inside loops.
- **Files**: `src/asyncvet/analyzer.py`, `tests/test_av005_task_lifetime.py`
- **Difficulty**: Easy–Medium | **Background**: Python `ast` & `asyncio`

### 3. Recognize `asyncio.Task.cancelling()` Cleanup Guards in `AV007` ([#16](https://github.com/Ammmae0x/asyncvet/issues/16))
- **Labels**: `enhancement`, `help wanted`, `false-positive`
- **Problem**: Real-world shutdown helpers (e.g., `aiohttp/client_reqrep.py`, `aiohttp/web_protocol.py`) catch `asyncio.CancelledError` around child cleanup and re-raise via `if (task := asyncio.current_task()) and task.cancelling(): raise` so child cancellation does not abort outer cleanup.
- **Expected Behavior**: Distinguish standard `current_task().cancelling()` re-raise guards without weakening detection of unguarded/partial `CancelledError` swallows.
- **Files**: `src/asyncvet/analyzer.py`, `tests/test_av007_cfg.py`
- **Difficulty**: Medium | **Background**: Python 3.11+ structured cancellation & AST analysis

### 4. Track Returned `asyncio.Task` References Across Helper Functions in `AV005` ([#18](https://github.com/Ammmae0x/asyncvet/issues/18))
- **Labels**: `enhancement`, `help wanted`
- **Problem**: When a helper creates and returns a task (`def launch(): return asyncio.create_task(work())`), an `async def` caller that invokes `launch()` as a bare statement still drops the `Task` reference, even though `return t` marked `t` retained inside `launch()`.
- **Expected Behavior**: Flag unawaited/unretained bare calls to task-returning helpers in callers while keeping `await launch()` and `tasks.add(launch())` clean.
- **Files**: `src/asyncvet/indexer.py`, `src/asyncvet/analyzer.py`, `tests/test_av005_task_lifetime.py`
- **Difficulty**: Medium–Hard | **Background**: Inter-procedural AST & summary propagation
