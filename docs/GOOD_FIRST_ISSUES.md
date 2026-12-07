# Good First Issues & Contributor Backlog

Every task below addresses real functionality, precision, compatibility, or usability. Contributors are welcome to claim any open task on GitHub Issues.

---

### 1. Add Blocking Signatures for `PIL.Image`, `yaml.safe_load`, and `tarfile`/`zipfile`
- **Problem**: Sync image decoding (`PIL.Image.open`) and large archive extraction (`zipfile.ZipFile`, `tarfile.open`) frequently stall async upload/media servers.
- **Expected Behavior**: `AV001` and `AV002` flag these calls inside `async def` with clear `asyncio.to_thread` suggestions.
- **Acceptance Criteria**: Add `BlockingSignature` entries to `signatures.py`; add positive + offloaded negative tests in `tests/test_rules.py`.
- **Files**: `src/asyncvet/signatures.py`, `tests/test_rules.py`
- **Difficulty**: Easy | **Background**: Basic Python

### 2. Add Blocking Signatures for `pika` (RabbitMQ) and `kafka-python`
- **Problem**: Synchronous AMQP/Kafka producers (`pika.BlockingConnection`, `kafka.KafkaProducer`) block event loops when developers accidentally mix them into FastAPI endpoints instead of `aio-pika` / `aiokafka`.
- **Expected Behavior**: Direct or transitive usage inside `async def` emits `AV001`/`AV002` recommending `aio-pika` or `aiokafka`.
- **Acceptance Criteria**: Signatures added with both positive and `to_thread` negative tests.
- **Files**: `src/asyncvet/signatures.py`, `tests/test_rules.py`
- **Difficulty**: Easy | **Background**: Basic Python

### 3. Detect `async for` / `asyncio.as_completed` Dangling Task Patterns in `AV005`
- **Problem**: `AV005` checks bare `create_task()` and unretained local variables, while dictionary-stored tasks (`tasks[key] = asyncio.create_task(...)`) and `asyncio.wait(...)` patterns need broader edge-case tests.
- **Expected Behavior**: Ensure dict-retained tasks and `asyncio.wait` sets do not trigger false positives while overwritten dict keys inside loops are documented clearly.
- **Acceptance Criteria**: Add parametrized retention edge-case tests in `tests/test_rules.py`.
- **Files**: `src/asyncvet/analyzer.py`, `tests/test_rules.py`
- **Difficulty**: Easy–Medium | **Background**: Python `ast` & `asyncio`

### 4. Recognize Deferred Post-`try` Re-Raises in `AV007` (Issue #11)
- **Problem**: Teardown helpers that bind `except BaseException as e: body_exc = e` and re-raise `if body_exc is not None: raise body_exc` after exiting an `anyio.create_task_group()` block trigger conservative `AV007` diagnostics (observed in `mcp-python-sdk` `tests/server/test_runner.py`).
- **Expected Behavior**: Trace simple intra-procedural exception-holder variables without weakening strictness when non-raising early-return paths exist.
- **Acceptance Criteria**: Update `_check_cancellation_and_retries` / `_block_always_terminates_by_raise` in `src/asyncvet/analyzer.py` and add positive/negative tests in `tests/test_analyzer_hardening.py`.
- **Files**: `src/asyncvet/analyzer.py`, `tests/test_analyzer_hardening.py`
- **Difficulty**: Medium | **Background**: Python AST & control-flow analysis

### 5. Recognize `functools.partial` Arguments Inside `asyncio.to_thread` / `run_in_executor`
- **Problem**: `await loop.run_in_executor(None, functools.partial(requests.get, url, timeout=5))` is valid offloading; verify nested `partial` keyword/positional call targets are marked offloaded in all patterns.
- **Expected Behavior**: No `AV001`/`AV002` emitted for `functools.partial(...)` passed to offload functions, while calling `requests.get(url)` eagerly inside `to_thread` still fails.
- **Acceptance Criteria**: Add tests covering `functools.partial` + `lambda` + eager call mistakes.
- **Files**: `src/asyncvet/indexer.py`, `tests/test_rules.py`
- **Difficulty**: Easy–Medium | **Background**: Python `ast`

### 6. Resolve Project `Protocol` and `ABC` Interface Implementations (Issue #12)
- **Problem**: `resolve_project_callees` resolves concrete class inheritance chains but does not expand calls dispatched through annotated project `typing.Protocol` or `abc.ABC` interfaces to concrete project implementations.
- **Expected Behavior**: Bounded or opt-in resolution across concrete project implementors with accurate `AV002` call chains and low false-positive noise.
- **Acceptance Criteria**: Update `src/asyncvet/indexer.py` and `src/asyncvet/callgraph.py` with cross-module tests in `tests/test_callgraph.py`.
- **Files**: `src/asyncvet/indexer.py`, `src/asyncvet/callgraph.py`, `tests/test_callgraph.py`
- **Difficulty**: Medium–Hard | **Background**: Python `typing.Protocol`, `abc.ABC`, and call graphs

### 7. Support `sqlalchemy` Sync `Session` / `create_engine` vs `AsyncSession`
- **Problem**: Mixing `sqlalchemy.create_engine` / `Session.execute` / `Session.commit` into `async def` FastAPI routes is one of the most common SQLAlchemy async bugs.
- **Expected Behavior**: Flag sync `sqlalchemy.create_engine` and `sqlalchemy.orm.Session` calls inside `async def` while keeping `AsyncSession` / `create_async_engine` clean.
- **Acceptance Criteria**: Distinguish `sqlalchemy.orm.Session` from `sqlalchemy.ext.asyncio.AsyncSession` with tests.
- **Files**: `src/asyncvet/signatures.py`, `src/asyncvet/indexer.py`, `tests/test_rules.py`
- **Difficulty**: Medium | **Background**: SQLAlchemy async vs sync APIs

### 8. Add `asyncvet doctor` Diagnostic Subcommand
- **Problem**: Developers configuring CI or `pytest` sometimes wonder which config file was discovered and whether the `pytest11` plugin is active.
- **Expected Behavior**: `asyncvet doctor` prints discovered config path, active rules count, Python version, and `pytest11` entry-point status.
- **Acceptance Criteria**: CLI subcommand + tests in `tests/test_cli.py`.
- **Files**: `src/asyncvet/cli.py`, `tests/test_cli.py`, `docs/API_REFERENCE.md`
- **Difficulty**: Easy | **Background**: `argparse` & `importlib.metadata`

### 9. Improve `AV002` Call-Chain Visualization for Branching Sync Helpers
- **Problem**: When a single helper calls two distinct blocking sinks on different lines, reporting could group shared prefixes cleanly in text output.
- **Expected Behavior**: Deterministic ordering and readable grouping without hiding any terminal sink.
- **Acceptance Criteria**: Regression tests in `tests/test_callgraph.py` and `tests/test_formatters.py`.
- **Files**: `src/asyncvet/callgraph.py`, `src/asyncvet/formatters.py`
- **Difficulty**: Medium | **Background**: Graph algorithms & formatting

### 10. Runtime Guard: Optional Blocking-Thread Detection for `logging.FileHandler`
- **Problem**: Synchronous disk-writing `logging.FileHandler` calls on high-throughput event loops can stall latencies; add an opt-in `guard` flag or config option without breaking default `pytest` console logging.
- **Expected Behavior**: Opt-in runtime check documented clearly with zero false positives in default mode.
- **Acceptance Criteria**: Configurable flag in `LoopGuardConfig` + runtime tests.
- **Files**: `src/asyncvet/guard.py`, `tests/test_guard_runtime.py`
- **Difficulty**: Hard | **Background**: Python `logging` & `asyncio`
