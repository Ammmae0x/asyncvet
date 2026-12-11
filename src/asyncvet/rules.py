"""Static rule registry (`AV001`-`AV013`, `AV015`-`AV031`) and rule lookup helpers."""

from __future__ import annotations

from asyncvet.concurrency_rules import V060_RULE_SPECS
from asyncvet.dataflow import V050_RULE_SPECS
from asyncvet.lock_and_fanout_rules import V070_RULE_SPECS
from asyncvet.models import Category, RuleSpec, Severity
from asyncvet.stability import resolve_rule_id
from asyncvet.v1_rules import V1_RULE_SPECS

RULES: tuple[RuleSpec, ...] = (
    RuleSpec(
        id="AV001",
        name="direct-blocking-call",
        severity=Severity.ERROR,
        category=Category.BLOCKING_IO,
        summary="Blocking call invoked directly inside an async function.",
        explanation=(
            "Calling synchronous I/O, DNS, subprocess, sleep, or CPU-heavy primitives "
            "directly inside `async def` stalls the entire event loop thread and freezes "
            "all concurrent tasks, heartbeats, and request handlers."
        ),
        bad_example=(
            "async def fetch_user(url: str) -> dict:\n"
            "    return requests.get(url, timeout=5).json()"
        ),
        good_example=(
            "async def fetch_user(url: str) -> dict:\n"
            "    async with httpx.AsyncClient() as client:\n"
            "        return (await client.get(url, timeout=5)).json()"
        ),
    ),
    RuleSpec(
        id="AV002",
        name="transitive-blocking-call",
        severity=Severity.ERROR,
        category=Category.BLOCKING_IO,
        summary="Async function transitively calls a blocking operation through sync helpers.",
        explanation=(
            "Even when an `async def` function contains no direct blocking calls, calling "
            "a synchronous project helper that reaches blocking I/O across one or more hops "
            "still blocks the event loop unless offloaded with `asyncio.to_thread` or "
            "`loop.run_in_executor`."
        ),
        bad_example=(
            "def _charge_card(token: str) -> None:\n"
            "    requests.post('https://api.example/charge', json={'token': token})\n\n"
            "async def checkout(token: str) -> None:\n"
            "    _charge_card(token)"
        ),
        good_example=(
            "async def checkout(token: str) -> None:\n"
            "    await asyncio.to_thread(_charge_card, token)"
        ),
    ),
    RuleSpec(
        id="AV003",
        name="sync-lock-in-async",
        severity=Severity.ERROR,
        category=Category.CONCURRENCY,
        summary="Synchronous threading synchronization primitive acquired inside async code.",
        explanation=(
            "Using `threading.Lock`, `RLock`, `Semaphore`, or `Condition` inside an `async def` "
            "blocks the event loop thread on contention and can deadlock when a coroutine yields "
            "at an `await` while holding a non-reentrant thread lock."
        ),
        bad_example=(
            "class Cache:\n"
            "    def __init__(self) -> None:\n"
            "        self._lock = threading.Lock()\n"
            "    async def update(self) -> None:\n"
            "        with self._lock:\n"
            "            await refresh()"
        ),
        good_example=(
            "class Cache:\n"
            "    def __init__(self) -> None:\n"
            "        self._lock = asyncio.Lock()\n"
            "    async def update(self) -> None:\n"
            "        async with self._lock:\n"
            "            await refresh()"
        ),
    ),
    RuleSpec(
        id="AV004",
        name="nested-event-loop-run",
        severity=Severity.ERROR,
        category=Category.EVENT_LOOP,
        summary="Nested event-loop runner invoked from an active async context.",
        explanation=(
            "Calling `asyncio.run()`, `loop.run_until_complete()`, or `loop.run_forever()` "
            "directly or transitively from `async def` raises `RuntimeError: asyncio.run() "
            "cannot be called from a running event loop` at runtime."
        ),
        bad_example=(
            "def sync_bridge() -> int:\n"
            "    return asyncio.run(compute())\n\n"
            "async def handler() -> int:\n"
            "    return sync_bridge()"
        ),
        good_example=("async def handler() -> int:\n    return await compute()"),
    ),
    RuleSpec(
        id="AV005",
        name="dangling-background-task",
        severity=Severity.WARNING,
        category=Category.TASK_LIFECYCLE,
        summary="Background task created without retaining a strong reference or awaiting it.",
        explanation=(
            "CPython's `asyncio` holds only weak references to `Task` objects. If you discard "
            "the result of `asyncio.create_task()`, overwrite a loop variable on each iteration, "
            "or only attach `add_done_callback()` without storing the task, garbage collection "
            "can silently destroy the running task mid-execution."
        ),
        bad_example=(
            "async def broadcast(users: list[str]) -> None:\n"
            "    for user in users:\n"
            "        asyncio.create_task(notify(user))"
        ),
        good_example=(
            "async def broadcast(users: list[str]) -> None:\n"
            "    async with asyncio.TaskGroup() as tg:\n"
            "        for user in users:\n"
            "            tg.create_task(notify(user))"
        ),
    ),
    RuleSpec(
        id="AV006",
        name="unbounded-concurrency-gather",
        severity=Severity.WARNING,
        category=Category.CONCURRENCY,
        summary="Dynamic `asyncio.gather(*...)` fan-out lacks visible concurrency limiting.",
        explanation=(
            "Expanding an unbounded iterable into `asyncio.gather(*tasks)` launches all "
            "coroutines simultaneously, which can exhaust database pools, file descriptors, "
            "or upstream rate limits under production load."
        ),
        bad_example=(
            "async def fetch_all(urls: list[str]) -> list[bytes]:\n"
            "    return await asyncio.gather(*(fetch(u) for u in urls))"
        ),
        good_example=(
            "async def fetch_all(urls: list[str]) -> list[bytes]:\n"
            "    sem = asyncio.Semaphore(10)\n"
            "    async def bounded(u: str) -> bytes:\n"
            "        async with sem:\n"
            "            return await fetch(u)\n"
            "    return await asyncio.gather(*(bounded(u) for u in urls))"
        ),
    ),
    RuleSpec(
        id="AV007",
        name="cancelled-error-swallowed",
        severity=Severity.ERROR,
        category=Category.CANCELLATION,
        summary="`asyncio.CancelledError` or `BaseException` caught without re-raising.",
        explanation=(
            "In Python 3.8+, `asyncio.CancelledError` inherits from `BaseException`. Catching "
            "`CancelledError` or `BaseException` and returning, continuing, breaking, or "
            "falling through without `raise` breaks structured concurrency (`TaskGroup`, "
            "`wait_for`, shutdown timeouts) and causes hung tasks."
        ),
        bad_example=(
            "async def worker() -> None:\n"
            "    try:\n"
            "        await step()\n"
            "    except asyncio.CancelledError:\n"
            "        return None"
        ),
        good_example=(
            "async def worker() -> None:\n"
            "    try:\n"
            "        await step()\n"
            "    except asyncio.CancelledError:\n"
            "        await cleanup()\n"
            "        raise"
        ),
    ),
    RuleSpec(
        id="AV008",
        name="recursive-async-retry",
        severity=Severity.WARNING,
        category=Category.CONCURRENCY,
        summary="Async function recursively awaits itself inside an `except` handler.",
        explanation=(
            "Retrying an async operation via `return await self.op(...)` inside an `except` "
            "block creates unbounded coroutine frame stacks under sustained transient failures "
            "such as HTTP 429 or RPC FloodWait rate limiting."
        ),
        bad_example=(
            "async def upload(data: bytes) -> None:\n"
            "    try:\n"
            "        await send(data)\n"
            "    except RateLimitError as exc:\n"
            "        await asyncio.sleep(exc.retry_after)\n"
            "        return await upload(data)"
        ),
        good_example=(
            "async def upload(data: bytes, max_retries: int = 3) -> None:\n"
            "    for attempt in range(max_retries + 1):\n"
            "        try:\n"
            "            await send(data)\n"
            "            return\n"
            "        except RateLimitError as exc:\n"
            "            if attempt == max_retries:\n"
            "                raise\n"
            "            await asyncio.sleep(exc.retry_after)"
        ),
    ),
    RuleSpec(
        id="AV009",
        name="return-in-async-finally",
        severity=Severity.ERROR,
        category=Category.CANCELLATION,
        summary="`return`, `break`, or `continue` inside `finally` suppresses cancellation.",
        explanation=(
            "Executing `return`, `break`, or `continue` inside a `finally` block silently "
            "discards active exceptions, including `asyncio.CancelledError`."
        ),
        bad_example=(
            "async def run_job() -> bool:\n"
            "    try:\n"
            "        await step()\n"
            "    finally:\n"
            "        return False"
        ),
        good_example=(
            "async def run_job() -> bool:\n"
            "    try:\n"
            "        await step()\n"
            "        return True\n"
            "    finally:\n"
            "        await release()"
        ),
    ),
    RuleSpec(
        id="AV010",
        name="yield-in-async-cancel-or-finally",
        severity=Severity.ERROR,
        category=Category.CANCELLATION,
        summary="`yield` used inside `finally` or cancellation handler of an async generator.",
        explanation=(
            "Yielding values inside a `finally` block or `CancelledError` / `BaseException` "
            "handler of an async generator prevents clean `aclose()` termination and triggers "
            "`RuntimeError: async generator ignored GeneratorExit`."
        ),
        bad_example=(
            "async def stream_items():\n    try:\n        yield 1\n    finally:\n        yield 2"
        ),
        good_example=(
            "async def stream_items():\n"
            "    try:\n"
            "        yield 1\n"
            "    finally:\n"
            "        await cleanup()"
        ),
    ),
    RuleSpec(
        id="AV011",
        name="unawaited-coroutine-call",
        severity=Severity.ERROR,
        category=Category.TASK_LIFECYCLE,
        summary="Coroutine function called without `await` or task scheduling.",
        explanation=(
            "Calling an `async def` coroutine function without `await`, `asyncio.create_task()`, "
            "`asyncio.gather()`, or returning/storing the coroutine object drops the work "
            "silently and produces `RuntimeWarning: coroutine '...' was never awaited`."
        ),
        bad_example=(
            "async def save_audit() -> None: ...\n\nasync def handle() -> None:\n    save_audit()"
        ),
        good_example=("async def handle() -> None:\n    await save_audit()"),
    ),
    RuleSpec(
        id="AV012",
        name="blocking-iterator-in-async",
        severity=Severity.WARNING,
        category=Category.BLOCKING_IO,
        summary="Synchronous blocking iterator traversed in `for` loop inside `async def`.",
        explanation=(
            "Iterating synchronously over `os.walk`, `os.scandir`, `Path.glob`, `Path.rglob`, "
            "`Path.iterdir`, `glob.glob`, or an open file handle inside `async def` blocks the "
            "event loop on every filesystem read batch."
        ),
        bad_example=(
            "async def list_logs(root: Path) -> list[Path]:\n"
            "    return [p for p in root.rglob('*.log')]"
        ),
        good_example=(
            "async def list_logs(root: Path) -> list[Path]:\n"
            "    return await asyncio.to_thread(lambda: list(root.rglob('*.log')))"
        ),
    ),
    RuleSpec(
        id="AV013",
        name="sync-lock-held-across-await",
        severity=Severity.ERROR,
        category=Category.CONCURRENCY,
        summary="Synchronous threading lock held across an `await`, `async with`, or `async for`.",
        explanation=(
            "Yielding to the event loop at an `await`, `async with`, or `async for` while "
            "holding a synchronous `threading` lock (`Lock`, `RLock`, `Semaphore`, "
            "`BoundedSemaphore`, `Condition`) lets another coroutine on the same event-loop "
            "thread attempt to acquire the same lock and permanently deadlock the thread."
        ),
        bad_example=(
            "class Cache:\n"
            "    def __init__(self) -> None:\n"
            "        self._lock = threading.Lock()\n"
            "    async def update(self) -> None:\n"
            "        with self._lock:\n"
            "            await refresh()"
        ),
        good_example=(
            "class Cache:\n"
            "    def __init__(self) -> None:\n"
            "        self._lock = asyncio.Lock()\n"
            "    async def update(self) -> None:\n"
            "        async with self._lock:\n"
            "            await refresh()"
        ),
    ),
    RuleSpec(
        id="AV014",
        name="unbounded-task-loop-fanout",
        severity=Severity.WARNING,
        category=Category.CONCURRENCY,
        summary="Dynamic loop spawns unbounded concurrent tasks without a semaphore or limiter.",
        explanation=(
            "Calling `TaskGroup.create_task()`, `create_task()`, or `start_soon()` inside an "
            "unbounded `for` or `async for` loop without a concurrency bound (`asyncio.Semaphore`, "
            "`anyio.CapacityLimiter`, or fixed batch draining) launches all iterations "
            "concurrently, risking memory exhaustion, FD depletion, and downstream overload."
        ),
        bad_example=(
            "async def process_all(items: list[str]) -> None:\n"
            "    async with asyncio.TaskGroup() as tg:\n"
            "        for item in items:\n"
            "            tg.create_task(handle(item))"
        ),
        good_example=(
            "async def process_all(items: list[str]) -> None:\n"
            "    sem = asyncio.Semaphore(16)\n"
            "    async def bounded(item: str) -> None:\n"
            "        async with sem:\n"
            "            await handle(item)\n"
            "    async with asyncio.TaskGroup() as tg:\n"
            "        for item in items:\n"
            "            tg.create_task(bounded(item))"
        ),
    ),
    RuleSpec(
        id="AV015",
        name="unawaited-coroutine",
        severity=Severity.ERROR,
        category=Category.TASK_LIFECYCLE,
        summary="Coroutine object created and overwritten, dropped, or unawaited along a path.",
        explanation=(
            "Assigning or calling a coroutine (`async def` or `-> Coroutine[...]`) without "
            "awaiting, returning, yielding, or scheduling it (e.g. `asyncio.create_task`, "
            "`asyncio.gather`, `TaskGroup.create_task`) along all non-exceptional control-flow "
            "paths silently drops the coroutine and leaks unawaited work."
        ),
        bad_example=(
            "async def sync_state(uid: int, early: bool) -> None:\n"
            "    coro = fetch_user(uid)\n"
            "    if early:\n"
            "        return\n"
            "    await coro"
        ),
        good_example=(
            "async def sync_state(uid: int, early: bool) -> None:\n"
            "    if early:\n"
            "        return\n"
            "    await fetch_user(uid)"
        ),
    ),
    RuleSpec(
        id="AV016",
        name="async-loop-without-yield",
        severity=Severity.WARNING,
        category=Category.CONCURRENCY,
        summary=(
            "Non-terminating `while` / polling loop inside `async def` has no `await` yield point."
        ),
        explanation=(
            "A `while` loop or busy-wait polling loop inside an `async def` whose cycle executes "
            "zero suspension points (`await`, `async with`, `async for`, `yield`) monopolizes the "
            "single event-loop thread and starves every other concurrent task and timer."
        ),
        bad_example=(
            "async def wait_until_ready(state: ServiceState) -> None:\n"
            "    while not state.ready:\n"
            "        state.poll()"
        ),
        good_example=(
            "async def wait_until_ready(state: ServiceState) -> None:\n"
            "    while not state.ready:\n"
            "        state.poll()\n"
            "        await asyncio.sleep(0.01)"
        ),
    ),
    RuleSpec(
        id="AV017",
        name="unclosed-async-resource",
        severity=Severity.WARNING,
        category=Category.TASK_LIFECYCLE,
        summary=(
            "Async client, connection, or pool opened outside `async with` without being closed "
            "or returned."
        ),
        explanation=(
            "Creating an async network/database resource such as `aiohttp.ClientSession`, "
            "`httpx.AsyncClient`, `aiosqlite.connect`, `websockets.connect`, or "
            "`asyncpg.connect`/`create_pool` outside `async with` without `close()` / "
            "`aclose()` / `terminate()` or returning/transferring ownership leaks sockets, "
            "file descriptors, and connection pools across async requests."
        ),
        bad_example=(
            "async def fetch_text(url: str) -> str:\n"
            "    client = httpx.AsyncClient()\n"
            "    resp = await client.get(url)\n"
            "    return resp.text"
        ),
        good_example=(
            "async def fetch_text(url: str) -> str:\n"
            "    async with httpx.AsyncClient() as client:\n"
            "        resp = await client.get(url)\n"
            "        return resp.text"
        ),
    ),
    *V050_RULE_SPECS,
    *V060_RULE_SPECS,
    *V070_RULE_SPECS,
    *V1_RULE_SPECS,
)

RULE_MAP: dict[str, RuleSpec] = {rule.id: rule for rule in RULES}


def get_rule(rule_id: str) -> RuleSpec | None:
    """Return the `RuleSpec` for *rule_id* (or alias, case-insensitive) or None."""
    return RULE_MAP.get(resolve_rule_id(rule_id))
