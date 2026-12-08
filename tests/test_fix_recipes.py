"""Comprehensive tests for surgical SAFE/UNSAFE auto-fix recipes (`fix_recipes.py`)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from asyncvet.analyzer import analyze_paths
from asyncvet.fix_recipes import (
    RECIPE_AV001_TO_THREAD,
    RECIPE_AV017_ASYNC_WITH,
    RECIPE_AV019_ACLOSING,
    FixSafety,
    RecipeEdit,
    apply_recipes,
    build_import_edits,
    collect_recipe_edits,
)
from asyncvet.fixer import TextEdit, _split_source_lines, apply_text_edits
from asyncvet.models import Category, Diagnostic, Location, Severity


def _make_diag(
    rule_id: str,
    line: int,
    col: int,
    *,
    symbol: str | None = None,
    file: Path = Path("sample.py"),
) -> Diagnostic:
    return Diagnostic(
        rule_id=rule_id,
        rule_name=rule_id.lower(),
        message=f"synthetic {rule_id}",
        severity=Severity.WARNING if rule_id in {"AV017", "AV019"} else Severity.ERROR,
        category=(Category.BLOCKING_IO if rule_id == "AV001" else Category.TASK_LIFECYCLE),
        location=Location(file=file, line=line, col=col),
        symbol=symbol,
    )


def _find_call_loc(source: str, snippet: str) -> tuple[int, int]:
    """Return 1-based `(line, col)` for the first occurrence of *snippet* in *source*."""
    for idx, line in enumerate(source.splitlines(), start=1):
        pos = line.find(snippet)
        if pos >= 0:
            return idx, pos + 1
    raise AssertionError(f"Snippet {snippet!r} not found in source")


# ---------------------------------------------------------------------------
# SAFE vs UNSAFE filtering
# ---------------------------------------------------------------------------


def test_safe_vs_unsafe_filtering() -> None:
    source = (
        "import httpx\n"
        "import requests\n"
        "\n"
        "async def make_gen():\n"
        "    yield 1\n"
        "\n"
        "async def run_av019() -> int:\n"
        "    gen = make_gen()\n"
        "    return await anext(gen)\n"
        "\n"
        "async def run_av001(url: str) -> object:\n"
        "    return requests.get(url)\n"
        "\n"
        "async def run_av017(url: str) -> str:\n"
        "    client = httpx.AsyncClient()\n"
        "    resp = await client.get(url)\n"
        "    return resp.text\n"
    )
    diags = [
        _make_diag("AV019", *_find_call_loc(source, "gen = make_gen()"), symbol="make_gen"),
        _make_diag("AV001", *_find_call_loc(source, "requests.get(url)"), symbol="requests.get"),
        _make_diag(
            "AV017",
            *_find_call_loc(source, "httpx.AsyncClient()"),
            symbol="httpx.AsyncClient",
        ),
    ]

    # Default (include_unsafe=False): ONLY SAFE recipes (AV019) collected & applied.
    safe_only = collect_recipe_edits(Path("sample.py"), source, diags)
    assert len(safe_only) == 1
    assert safe_only[0].safety is FixSafety.SAFE
    assert safe_only[0].recipe_id == RECIPE_AV019_ACLOSING
    assert safe_only[0].required_imports == ("from contextlib import aclosing",)

    fixed_safe, applied_safe, conflicts_safe, syntax_err_safe = apply_recipes(source, diags)
    assert syntax_err_safe is False
    assert conflicts_safe == 0
    assert [r.recipe_id for r in applied_safe] == [RECIPE_AV019_ACLOSING]
    assert "from contextlib import aclosing\n" in fixed_safe
    assert "import asyncio" not in fixed_safe
    assert "async with aclosing(make_gen()) as gen:" in fixed_safe
    assert "requests.get(url)" in fixed_safe
    assert "client = httpx.AsyncClient()" in fixed_safe
    ast.parse(fixed_safe)

    # include_unsafe=True: BOTH SAFE and UNSAFE recipes collected & applied.
    all_edits = collect_recipe_edits(Path("sample.py"), source, diags, include_unsafe=True)
    assert {r.recipe_id for r in all_edits} == {
        RECIPE_AV019_ACLOSING,
        RECIPE_AV001_TO_THREAD,
        RECIPE_AV017_ASYNC_WITH,
    }
    assert {r.recipe_id: r.safety for r in all_edits} == {
        RECIPE_AV019_ACLOSING: FixSafety.SAFE,
        RECIPE_AV001_TO_THREAD: FixSafety.UNSAFE,
        RECIPE_AV017_ASYNC_WITH: FixSafety.UNSAFE,
    }

    fixed_all, applied_all, conflicts_all, syntax_err_all = apply_recipes(
        source, diags, include_unsafe=True
    )
    assert syntax_err_all is False
    assert conflicts_all == 0
    assert len(applied_all) == 3
    assert "import asyncio\n" in fixed_all
    assert "from contextlib import aclosing\n" in fixed_all
    assert "async with aclosing(make_gen()) as gen:" in fixed_all
    assert "await asyncio.to_thread(requests.get, url)" in fixed_all
    assert "async with httpx.AsyncClient() as client:" in fixed_all
    ast.parse(fixed_all)


# ---------------------------------------------------------------------------
# Recipe 1: AV001 auto-offload to asyncio.to_thread
# ---------------------------------------------------------------------------


def test_av001_to_thread_args_kwargs_zero_args_bound_method_and_imports() -> None:
    source = (
        '"""HTTP helper module."""\n'
        "from __future__ import annotations\n"
        "\n"
        "from pathlib import Path\n"
        "import requests\n"
        "\n"
        "async def fetch_all(url: str, path: Path, obj: object) -> tuple[object, ...]:\n"
        "    # positional + keyword args\n"
        "    a = requests.get(url, timeout=5)\n"
        "    # zero args bound method\n"
        "    b = path.read_text()\n"
        "    # bound method with arg\n"
        "    c = obj.method(url)\n"
        "    # chained attribute precedence\n"
        "    d = requests.get(url).json()\n"
        "    return a, b, c, d\n"
    )
    diags = [
        _make_diag(
            "AV001", *_find_call_loc(source, "requests.get(url, timeout=5)"), symbol="requests.get"
        ),
        _make_diag(
            "AV001", *_find_call_loc(source, "path.read_text()"), symbol="pathlib.Path.read_text"
        ),
        _make_diag("AV001", *_find_call_loc(source, "obj.method(url)"), symbol="custom.method"),
        _make_diag(
            "AV001", *_find_call_loc(source, "requests.get(url).json()"), symbol="requests.get"
        ),
    ]

    fixed, applied, conflicts, syntax_err = apply_recipes(source, diags, include_unsafe=True)
    assert syntax_err is False
    assert conflicts == 0
    assert len(applied) == 4
    assert all(r.recipe_id == RECIPE_AV001_TO_THREAD for r in applied)
    assert all(r.safety is FixSafety.UNSAFE for r in applied)
    assert all(r.required_imports == ("import asyncio",) for r in applied)

    # Docstring & __future__ stay above inserted `import asyncio`.
    assert (
        '"""HTTP helper module."""\nfrom __future__ import annotations\nimport asyncio\n' in fixed
    )
    assert fixed.count("import asyncio") == 1
    assert "    # positional + keyword args\n" in fixed
    assert "    a = await asyncio.to_thread(requests.get, url, timeout=5)\n" in fixed
    assert "    b = await asyncio.to_thread(path.read_text)\n" in fixed
    assert "    c = await asyncio.to_thread(obj.method, url)\n" in fixed
    assert "    d = (await asyncio.to_thread(requests.get, url)).json()\n" in fixed
    ast.parse(fixed)


def test_av001_precedence_all_parent_node_types_and_genexp_arg() -> None:
    source = (
        "import asyncio\n"
        "import requests\n"
        "\n"
        "async def check(url: str, items: list[str]) -> None:\n"
        "    x1 = requests.get(url).status_code\n"
        "    x2 = requests.get(url)[0]\n"
        "    x3 = make_fn()(url)\n"
        "    x4 = not check_sync(url)\n"
        "    x5 = 1 + count_sync()\n"
        "    x6 = check_a() and check_b()\n"
        "    x7 = count_sync() > 0\n"
        "    x8 = process(requests.get(url))\n"
        "    x9 = consume(x for x in items)\n"
        "    x10 = mapping[get_key()]\n"
    )
    snippets = [
        ("requests.get(url).status_code", "requests.get"),
        ("requests.get(url)[0]", "requests.get"),
        ("make_fn()", "custom.make_fn"),
        ("check_sync(url)", "custom.check_sync"),
        ("count_sync()", "custom.count_sync"),
        ("check_a()", "custom.check_a"),
        ("check_b()", "custom.check_b"),
        ("count_sync() > 0", "custom.count_sync"),
        ("requests.get(url))", "requests.get"),
        ("consume(x for x in items)", "custom.consume"),
        ("get_key()", "custom.get_key"),
    ]
    diags = [_make_diag("AV001", *_find_call_loc(source, s), symbol=sym) for s, sym in snippets]

    fixed, applied, conflicts, syntax_err = apply_recipes(source, diags, include_unsafe=True)
    assert syntax_err is False
    assert conflicts == 0
    assert len(applied) == len(snippets)
    # `import asyncio` is already present -> required_imports must be empty.
    assert all(r.required_imports == () for r in applied)
    assert fixed.count("import asyncio") == 1

    assert "x1 = (await asyncio.to_thread(requests.get, url)).status_code" in fixed
    assert "x2 = (await asyncio.to_thread(requests.get, url))[0]" in fixed
    assert "x3 = (await asyncio.to_thread(make_fn))(url)" in fixed
    assert "x4 = not (await asyncio.to_thread(check_sync, url))" in fixed
    assert "x5 = 1 + (await asyncio.to_thread(count_sync))" in fixed
    assert "x6 = (await asyncio.to_thread(check_a)) and (await asyncio.to_thread(check_b))" in fixed
    assert "x7 = (await asyncio.to_thread(count_sync)) > 0" in fixed
    assert "x8 = process(await asyncio.to_thread(requests.get, url))" in fixed
    assert "x9 = await asyncio.to_thread(consume, (x for x in items))" in fixed
    assert "x10 = mapping[await asyncio.to_thread(get_key)]" in fixed
    ast.parse(fixed)


def test_av001_skips_time_sleep_suppressed_shadowed_and_unsafe_scopes() -> None:
    source = (
        "import requests\n"
        "import time\n"
        "\n"
        "def sync_fn(url: str) -> None:\n"
        "    requests.get(url)\n"
        "\n"
        "async def skipped_cases(url: str, urls: list[str]) -> None:\n"
        "    time.sleep(0.5)\n"
        "    requests.get(url)  # asyncvet: ignore[AV001]\n"
        "    await requests.get(url)\n"
        "    _a = [requests.get(u) for u in urls]\n"
        "    _b = {requests.get(u) for u in urls}\n"
        "    _c = {u: requests.get(u) for u in urls}\n"
        "    _d = (requests.get(u) for u in urls)\n"
        "    _e = lambda u: requests.get(u)\n"
        "    def inner_sync() -> None:\n"
        "        requests.get(url)\n"
        "    class InnerCls:\n"
        "        val = requests.get(url)\n"
        "    _f = (requests.get)(url)\n"
        "\n"
        "async def shadowed_fn(asyncio: object, url: str) -> None:\n"
        "    requests.get(url)\n"
    )
    diags: list[Diagnostic] = []
    for idx, line in enumerate(source.splitlines(), start=1):
        if "time.sleep(" in line:
            diags.append(_make_diag("AV001", idx, line.find("time.sleep") + 1, symbol="time.sleep"))
        if "requests.get(" in line:
            diags.append(
                _make_diag("AV001", idx, line.find("requests.get") + 1, symbol="requests.get")
            )
        if "(requests.get)(url)" in line:
            diags.append(
                _make_diag("AV001", idx, line.find("(requests.get)") + 1, symbol="requests.get")
            )

    fixed, applied, conflicts, syntax_err = apply_recipes(source, diags, include_unsafe=True)
    assert applied == ()
    assert conflicts == 0
    assert syntax_err is False
    assert fixed == source

    # Module-level shadowed `asyncio` must also skip.
    mod_shadowed = (
        "import requests\n"
        "asyncio = object()\n"
        "async def f(url: str) -> None:\n"
        "    requests.get(url)\n"
    )
    shadow_diags = [
        _make_diag(
            "AV001", *_find_call_loc(mod_shadowed, "requests.get(url)"), symbol="requests.get"
        )
    ]
    fixed_s, applied_s, _, _ = apply_recipes(mod_shadowed, shadow_diags, include_unsafe=True)
    assert applied_s == ()
    assert fixed_s == mod_shadowed


def test_av001_multiline_call_preserves_comments_and_crlf() -> None:
    source = (
        "import requests\r\n"
        "\r\n"
        "async def fetch(url: str) -> object:\r\n"
        "    return requests.get(\r\n"
        "        url,  # target endpoint\r\n"
        "        timeout=5,\r\n"
        "    )\r\n"
    )
    diags = [_make_diag("AV001", 4, 12, symbol="requests.get")]
    fixed, applied, conflicts, syntax_err = apply_recipes(source, diags, include_unsafe=True)
    assert syntax_err is False
    assert conflicts == 0
    assert len(applied) == 1
    assert "\r\n" in fixed
    assert "\n" not in fixed.replace("\r\n", "")
    assert "import asyncio\r\n" in fixed
    assert "await asyncio.to_thread(requests.get,\r\n" in fixed
    assert "        url,  # target endpoint\r\n" in fixed
    ast.parse(fixed)


# ---------------------------------------------------------------------------
# Recipe 3: AV017 convert unclosed async resource to `async with`
# ---------------------------------------------------------------------------


def test_av017_httpx_and_aiohttp_preserve_comments_blank_lines_indent_and_crlf() -> None:
    source = (
        "import aiohttp\r\n"
        "import httpx\r\n"
        "\r\n"
        "async def fetch_httpx(url: str) -> str:\r\n"
        "    # leading comment stays outside\r\n"
        "    client = httpx.AsyncClient(timeout=10)  # inline assign comment\r\n"
        "    # standalone body comment\r\n"
        "\r\n"
        "    resp = await client.get(url)  # inline use comment\r\n"
        "    return resp.text\r\n"
        "\r\n"
        "async def fetch_aiohttp(url: str) -> str:\r\n"
        "    session = aiohttp.ClientSession()\r\n"
        "    async with session.get(url) as resp:\r\n"
        "        return await resp.text()\r\n"
    )
    diags = [
        _make_diag(
            "AV017",
            *_find_call_loc(source, "httpx.AsyncClient(timeout=10)"),
            symbol="httpx.AsyncClient",
        ),
        _make_diag(
            "AV017",
            *_find_call_loc(source, "aiohttp.ClientSession()"),
            symbol="aiohttp.ClientSession",
        ),
    ]

    fixed, applied, conflicts, syntax_err = apply_recipes(source, diags, include_unsafe=True)
    assert syntax_err is False
    assert conflicts == 0
    assert [r.recipe_id for r in applied] == [RECIPE_AV017_ASYNC_WITH, RECIPE_AV017_ASYNC_WITH]
    assert all(r.safety is FixSafety.UNSAFE for r in applied)
    assert "\r\n" in fixed
    assert "\n" not in fixed.replace("\r\n", "")

    expected = (
        "import aiohttp\r\n"
        "import httpx\r\n"
        "\r\n"
        "async def fetch_httpx(url: str) -> str:\r\n"
        "    # leading comment stays outside\r\n"
        "    async with httpx.AsyncClient(timeout=10) as client:  # inline assign comment\r\n"
        "        # standalone body comment\r\n"
        "\r\n"
        "        resp = await client.get(url)  # inline use comment\r\n"
        "    return resp.text\r\n"
        "\r\n"
        "async def fetch_aiohttp(url: str) -> str:\r\n"
        "    async with aiohttp.ClientSession() as session:\r\n"
        "        async with session.get(url) as resp:\r\n"
        "            return await resp.text()\r\n"
    )
    assert fixed == expected
    ast.parse(fixed)


def test_av017_lf_and_aiosqlite_websockets() -> None:
    source = (
        "import aiosqlite\n"
        "import websockets\n"
        "\n"
        "async def run_io(db_path: str, uri: str) -> str:\n"
        "    conn = aiosqlite.connect(db_path)\n"
        "    await conn.execute('SELECT 1')\n"
        "    ws = websockets.connect(uri)\n"
        "    await ws.send('hi')\n"
        "    msg = await ws.recv()\n"
        "    return str(msg)\n"
    )
    diags = [
        _make_diag(
            "AV017",
            *_find_call_loc(source, "aiosqlite.connect(db_path)"),
            symbol="aiosqlite.connect",
        ),
        _make_diag(
            "AV017",
            *_find_call_loc(source, "websockets.connect(uri)"),
            symbol="websockets.connect",
        ),
    ]
    fixed, applied, conflicts, syntax_err = apply_recipes(source, diags, include_unsafe=True)
    assert syntax_err is False
    assert conflicts == 0
    assert len(applied) == 2
    assert "\r\n" not in fixed
    assert "    async with aiosqlite.connect(db_path) as conn:\n" in fixed
    assert "        await conn.execute('SELECT 1')\n" in fixed
    assert "    async with websockets.connect(uri) as ws:\n" in fixed
    assert "        await ws.send('hi')\n" in fixed
    assert "        msg = await ws.recv()\n" in fixed
    assert "    return str(msg)\n" in fixed
    ast.parse(fixed)


def test_av017_skips_awaited_asyncpg_escaping_suppressed_and_complex_cases() -> None:
    source = (
        "import asyncpg\n"
        "import httpx\n"
        "\n"
        "GLOBAL_CLIENT = None\n"
        "\n"
        "async def awaited_connect(dsn: str) -> None:\n"
        "    conn = await asyncpg.connect(dsn)\n"
        "    await conn.fetch('SELECT 1')\n"
        "\n"
        "async def returns_client() -> httpx.AsyncClient:\n"
        "    client = httpx.AsyncClient()\n"
        "    await client.get('https://example.com')\n"
        "    return client\n"
        "\n"
        "async def yields_client():\n"
        "    client = httpx.AsyncClient()\n"
        "    yield client\n"
        "\n"
        "class Holder:\n"
        "    async def stores_on_self(self) -> None:\n"
        "        client = httpx.AsyncClient()\n"
        "        self.client = client\n"
        "        await client.get('https://example.com')\n"
        "\n"
        "async def stores_in_container(bucket: list[object]) -> None:\n"
        "    client = httpx.AsyncClient()\n"
        "    bucket.append(client)\n"
        "    await client.get('https://example.com')\n"
        "\n"
        "async def uses_global() -> None:\n"
        "    global GLOBAL_CLIENT\n"
        "    GLOBAL_CLIENT = httpx.AsyncClient()\n"
        "    await GLOBAL_CLIENT.get('https://example.com')\n"
        "\n"
        "async def split_blocks(flag: bool) -> None:\n"
        "    if flag:\n"
        "        client = httpx.AsyncClient()\n"
        "    else:\n"
        "        client = httpx.AsyncClient()\n"
        "    await client.get('https://example.com')\n"
        "\n"
        "async def suppressed() -> None:\n"
        "    client = httpx.AsyncClient()  # asyncvet: ignore[AV017]\n"
        "    await client.get('https://example.com')\n"
        "\n"
        "async def multiline_string_body() -> None:\n"
        "    client = httpx.AsyncClient()\n"
        '    payload = """line1\n'
        'line2"""\n'
        "    await client.post('https://example.com', content=payload)\n"
    )
    diags: list[Diagnostic] = []
    for idx, line in enumerate(source.splitlines(), start=1):
        if "asyncpg.connect(" in line:
            diags.append(
                _make_diag("AV017", idx, line.find("asyncpg.connect") + 1, symbol="asyncpg.connect")
            )
        if "httpx.AsyncClient()" in line:
            diags.append(
                _make_diag(
                    "AV017", idx, line.find("httpx.AsyncClient") + 1, symbol="httpx.AsyncClient"
                )
            )

    fixed, applied, conflicts, syntax_err = apply_recipes(source, diags, include_unsafe=True)
    assert applied == ()
    assert conflicts == 0
    assert syntax_err is False
    assert fixed == source


# ---------------------------------------------------------------------------
# Recipe 2: AV019 wrap manual async generator in contextlib.aclosing
# ---------------------------------------------------------------------------


def test_av019_aclosing_anext_dunder_asend_and_import_insertion() -> None:
    source = (
        '"""Async generator consumer."""\n'
        "from __future__ import annotations\n"
        "\n"
        "async def make_gen():\n"
        "    val = yield 1\n"
        "    yield val or 2\n"
        "\n"
        "async def step_anext() -> int:\n"
        "    gen = make_gen()  # open stream\n"
        "    # pull first item\n"
        "    first = await anext(gen)\n"
        "    return first\n"
        "\n"
        "async def step_dunder_and_asend() -> int:\n"
        "    gen = make_gen()\n"
        "    first = await gen.__anext__()\n"
        "    second = await gen.asend(first + 1)\n"
        "    return second\n"
    )
    diags = [
        _make_diag("AV019", *_find_call_loc(source, "gen = make_gen()  # open stream")),
        # Also verify matching when diagnostic points to the stepping line itself.
        _make_diag("AV019", *_find_call_loc(source, "await gen.__anext__()")),
    ]

    # AV019 is SAFE -> applies even with include_unsafe=False.
    fixed, applied, conflicts, syntax_err = apply_recipes(source, diags, include_unsafe=False)
    assert syntax_err is False
    assert conflicts == 0
    assert [r.recipe_id for r in applied] == [RECIPE_AV019_ACLOSING, RECIPE_AV019_ACLOSING]
    assert all(r.safety is FixSafety.SAFE for r in applied)
    assert all(r.required_imports == ("from contextlib import aclosing",) for r in applied)

    assert (
        '"""Async generator consumer."""\n'
        "from __future__ import annotations\n"
        "from contextlib import aclosing\n"
    ) in fixed
    assert fixed.count("from contextlib import aclosing") == 1
    assert (
        "async def step_anext() -> int:\n"
        "    async with aclosing(make_gen()) as gen:  # open stream\n"
        "        # pull first item\n"
        "        first = await anext(gen)\n"
        "    return first\n"
    ) in fixed
    assert (
        "async def step_dunder_and_asend() -> int:\n"
        "    async with aclosing(make_gen()) as gen:\n"
        "        first = await gen.__anext__()\n"
        "        second = await gen.asend(first + 1)\n"
        "    return second\n"
    ) in fixed
    ast.parse(fixed)


def test_av019_skips_shadowed_aclosing_escaped_suppressed_and_complex_flow() -> None:
    base_cases = (
        "async def make_gen():\n"
        "    yield 1\n"
        "\n"
        "async def shadowed_param(aclosing: object) -> int:\n"
        "    gen = make_gen()\n"
        "    return await anext(gen)\n"
        "\n"
        "async def shadowed_local() -> int:\n"
        "    aclosing = lambda x: x\n"
        "    gen = make_gen()\n"
        "    return await anext(gen)\n"
        "\n"
        "async def returns_gen():\n"
        "    gen = make_gen()\n"
        "    _ = await anext(gen)\n"
        "    return gen\n"
        "\n"
        "async def yields_gen():\n"
        "    gen = make_gen()\n"
        "    _ = await anext(gen)\n"
        "    yield gen\n"
        "\n"
        "class Holder:\n"
        "    async def stores_gen(self) -> None:\n"
        "        gen = make_gen()\n"
        "        _ = await anext(gen)\n"
        "        self.gen = gen\n"
        "\n"
        "async def lazy_genexp_escape():\n"
        "    gen = make_gen()\n"
        "    _ = await anext(gen)\n"
        "    return (await anext(gen) for _ in range(2))\n"
        "\n"
        "async def multi_block_split(flag: bool) -> int:\n"
        "    if flag:\n"
        "        gen = make_gen()\n"
        "    else:\n"
        "        gen = make_gen()\n"
        "    return await anext(gen)\n"
        "\n"
        "async def suppressed() -> int:\n"
        "    gen = make_gen()  # asyncvet: ignore[AV019]\n"
        "    return await anext(gen)\n"
        "\n"
        "async def semicolon_line() -> int:\n"
        "    gen = make_gen(); return await anext(gen)\n"
    )
    diags = [
        _make_diag("AV019", idx, line.find("gen =") + 1)
        for idx, line in enumerate(base_cases.splitlines(), start=1)
        if "gen = make_gen()" in line
    ]
    fixed, applied, conflicts, syntax_err = apply_recipes(base_cases, diags, include_unsafe=True)
    assert applied == ()
    assert conflicts == 0
    assert syntax_err is False
    assert fixed == base_cases

    # Module-level shadowed `aclosing` (both assignment and foreign import).
    for prefix in ("aclosing = object()\n", "from custom_ctx import aclosing\n"):
        mod_src = (
            prefix
            + "async def make_gen():\n"
            + "    yield 1\n"
            + "async def f() -> int:\n"
            + "    gen = make_gen()\n"
            + "    return await anext(gen)\n"
        )
        d = [_make_diag("AV019", *_find_call_loc(mod_src, "gen = make_gen()"))]
        out, app, _, _ = apply_recipes(mod_src, d)
        assert app == ()
        assert out == mod_src


def test_av019_skips_duplicate_import_when_aclosing_already_imported() -> None:
    source = (
        "from contextlib import suppress, aclosing\n"
        "\n"
        "async def make_gen():\n"
        "    yield 1\n"
        "\n"
        "async def f() -> int:\n"
        "    gen = make_gen()\n"
        "    return await anext(gen)\n"
    )
    diags = [_make_diag("AV019", *_find_call_loc(source, "gen = make_gen()"))]
    fixed, applied, conflicts, syntax_err = apply_recipes(source, diags)
    assert syntax_err is False
    assert conflicts == 0
    assert len(applied) == 1
    assert applied[0].required_imports == ()
    assert fixed.count("aclosing") == 2  # once in import, once in `async with aclosing(...)`
    ast.parse(fixed)


# ---------------------------------------------------------------------------
# build_import_edits unit tests
# ---------------------------------------------------------------------------


def test_build_import_edits_handles_shebang_encoding_crlf_and_dedup() -> None:
    source = (
        "#!/usr/bin/env python3\r\n"
        "# -*- coding: utf-8 -*-\r\n"
        "import requests\r\n"
        "\r\n"
        "async def f() -> None:\r\n"
        "    pass\r\n"
    )
    tree = ast.parse(source)
    line_starts, line_strs = _split_source_lines(source)
    edits = build_import_edits(
        source,
        tree,
        ["from contextlib import aclosing", "import asyncio", "import asyncio"],
        line_starts=line_starts,
        line_strs=line_strs,
    )
    assert len(edits) == 2
    assert edits[0].replacement == "import asyncio\r\n"
    assert edits[1].replacement == "from contextlib import aclosing\r\n"

    updated, applied_n, conflicts, syntax_err = apply_text_edits(source, edits)
    assert syntax_err is False
    assert conflicts == 0
    assert applied_n == 2
    assert updated.startswith(
        "#!/usr/bin/env python3\r\n"
        "# -*- coding: utf-8 -*-\r\n"
        "import asyncio\r\n"
        "from contextlib import aclosing\r\n"
        "import requests\r\n"
    )
    assert "\n" not in updated.replace("\r\n", "")

    # Calling build_import_edits again on updated source yields 0 edits.
    tree2 = ast.parse(updated)
    ls2, lstrs2 = _split_source_lines(updated)
    assert (
        build_import_edits(
            updated,
            tree2,
            ["import asyncio", "from contextlib import aclosing"],
            line_starts=ls2,
            line_strs=lstrs2,
        )
        == []
    )


# ---------------------------------------------------------------------------
# Idempotency, overlap conflict resolution, and syntax-error rollback
# ---------------------------------------------------------------------------


def test_end_to_end_analyzer_idempotency_av001_and_av017(tmp_path: Path) -> None:
    app = tmp_path / "service.py"
    source = (
        "import httpx\n"
        "import requests\n"
        "\n"
        "async def run(url: str) -> tuple[object, str]:\n"
        "    data = requests.get(url).json()\n"
        "    client = httpx.AsyncClient()\n"
        "    resp = await client.get(url)\n"
        "    return data, resp.text\n"
    )
    app.write_text(source, encoding="utf-8")

    report1 = analyze_paths([app])
    rule_ids = {d.rule_id for d in report1.diagnostics}
    assert {"AV001", "AV017"}.issubset(rule_ids)

    fixed, applied, conflicts, syntax_err = apply_recipes(
        source,
        report1.diagnostics,
        file_path=app,
        include_unsafe=True,
    )
    assert syntax_err is False
    assert conflicts == 0
    assert {r.recipe_id for r in applied} == {RECIPE_AV001_TO_THREAD, RECIPE_AV017_ASYNC_WITH}
    ast.parse(fixed)

    # Re-analyze fixed code: 0 AV001/AV017 diagnostics and 0 recipe edits (strictly idempotent).
    app.write_text(fixed, encoding="utf-8")
    report2 = analyze_paths([app])
    assert [d for d in report2.diagnostics if d.rule_id in {"AV001", "AV017"}] == []

    fixed2, applied2, conflicts2, syntax_err2 = apply_recipes(
        fixed,
        report2.diagnostics,
        file_path=app,
        include_unsafe=True,
    )
    assert fixed2 == fixed
    assert applied2 == ()
    assert conflicts2 == 0
    assert syntax_err2 is False


def test_av019_idempotency_re_run_produces_zero_edits() -> None:
    source = (
        "async def make_gen():\n"
        "    yield 1\n"
        "\n"
        "async def consume() -> int:\n"
        "    gen = make_gen()\n"
        "    return await anext(gen)\n"
    )
    diags = [_make_diag("AV019", *_find_call_loc(source, "gen = make_gen()"))]
    fixed, applied, conflicts, syntax_err = apply_recipes(source, diags)
    assert syntax_err is False
    assert conflicts == 0
    assert len(applied) == 1
    assert "async with aclosing(make_gen()) as gen:" in fixed
    ast.parse(fixed)

    # Even if a stale diagnostic line is re-passed against fixed code, 0 edits are emitted.
    fixed2, applied2, conflicts2, syntax_err2 = apply_recipes(fixed, diags)
    assert fixed2 == fixed
    assert applied2 == ()
    assert conflicts2 == 0
    assert syntax_err2 is False


def test_overlapping_recipes_skip_conflict_without_corrupting_ast() -> None:
    # AV017 spans lines 5..7 while AV001 sits inside line 6 -> overlap must resolve cleanly.
    source = (
        "import httpx\n"
        "import requests\n"
        "\n"
        "async def overlap(url: str) -> str:\n"
        "    client = httpx.AsyncClient()\n"
        "    _ = requests.get(url)\n"
        "    resp = await client.get(url)\n"
        "    return resp.text\n"
    )
    diags = [
        _make_diag(
            "AV017", *_find_call_loc(source, "httpx.AsyncClient()"), symbol="httpx.AsyncClient"
        ),
        _make_diag("AV001", *_find_call_loc(source, "requests.get(url)"), symbol="requests.get"),
    ]
    fixed, applied, conflicts, syntax_err = apply_recipes(source, diags, include_unsafe=True)
    assert syntax_err is False
    assert conflicts == 1
    assert [r.recipe_id for r in applied] == [RECIPE_AV017_ASYNC_WITH]
    # Because AV001 was skipped as a conflict, unused `import asyncio` must NOT be inserted!
    assert "import asyncio" not in fixed
    assert "async with httpx.AsyncClient() as client:" in fixed
    ast.parse(fixed)


def test_apply_recipes_reverts_on_syntax_error_and_handles_invalid_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Invalid input source returns safely without crashing.
    broken = "async def broken(:\n"
    out_broken, app_broken, conf_broken, err_broken = apply_recipes(
        broken, [_make_diag("AV001", 1, 1)], include_unsafe=True
    )
    assert out_broken == broken
    assert app_broken == ()
    assert conf_broken == 0
    assert err_broken is False

    # Simulated invalid edit triggers ast.parse rollback with syntax_error=True.
    valid = "async def ok() -> None:\n    pass\n"

    def _fake_collect(*_args: object, **_kwargs: object) -> list[RecipeEdit]:
        return [
            RecipeEdit(
                edit=TextEdit(
                    start=0,
                    end=len(valid),
                    replacement="async def broken(:\n",
                    rule_id="AV001",
                    description="intentionally invalid",
                ),
                safety=FixSafety.UNSAFE,
                recipe_id=RECIPE_AV001_TO_THREAD,
            )
        ]

    monkeypatch.setattr("asyncvet.fix_recipes.collect_recipe_edits", _fake_collect)
    out, applied, _, syntax_err = apply_recipes(valid, [_make_diag("AV001", 1, 1)])
    assert syntax_err is True
    assert applied == ()
    assert out == valid


def test_av001_chained_outer_call_and_nested_overlap_conflict() -> None:
    # Outer call is blocking (`get_session().get(url)`), NOT inner `get_session()`.
    source = (
        "import asyncio\n\nasync def run(url: str) -> object:\n    return get_session().get(url)\n"
    )
    diags = [
        _make_diag(
            "AV001",
            *_find_call_loc(source, "get_session().get(url)"),
            symbol="requests.Session.get",
        )
    ]
    fixed, applied, conflicts, syntax_err = apply_recipes(source, diags, include_unsafe=True)
    assert syntax_err is False
    assert conflicts == 0
    assert len(applied) == 1
    assert "return await asyncio.to_thread(get_session().get, url)" in fixed
    ast.parse(fixed)

    # Nested blocking calls (`outer_io(inner_io(x))`) -> 1 applied, 1 conflict, valid AST.
    nested_src = (
        "import asyncio\n\nasync def nested(x: int) -> int:\n    return outer_io(inner_io(x))\n"
    )
    nested_diags = [
        _make_diag("AV001", *_find_call_loc(nested_src, "outer_io("), symbol="pkg.outer_io"),
        _make_diag("AV001", *_find_call_loc(nested_src, "inner_io("), symbol="pkg.inner_io"),
    ]
    fixed_n, app_n, conf_n, err_n = apply_recipes(nested_src, nested_diags, include_unsafe=True)
    assert err_n is False
    assert conf_n == 1
    assert len(app_n) == 1
    assert "return await asyncio.to_thread(outer_io, inner_io(x))" in fixed_n
    ast.parse(fixed_n)


def test_av019_async_genexp_and_crlf_and_multifile_scoping() -> None:
    source = (
        "async def first_item(items) -> int:\r\n"
        "    gen = (x async for x in items)\r\n"
        "    return await anext(gen)\r\n"
    )
    other_file = Path("other.py")
    target_file = Path("target.py")
    diags = [
        _make_diag("AV019", 2, 5, file=target_file),
        _make_diag("AV001", 3, 12, symbol="requests.get", file=other_file),
    ]
    fixed, applied, conflicts, syntax_err = apply_recipes(
        source, diags, file_path=target_file, include_unsafe=True
    )
    assert syntax_err is False
    assert conflicts == 0
    assert [r.recipe_id for r in applied] == [RECIPE_AV019_ACLOSING]
    assert "\r\n" in fixed
    assert "\n" not in fixed.replace("\r\n", "")
    assert "from contextlib import aclosing\r\n" in fixed
    assert "    async with aclosing((x async for x in items)) as gen:\r\n" in fixed
    assert "        return await anext(gen)\r\n" in fixed
    ast.parse(fixed)
