"""TDD tests for Pillar 3 (Wave 2): surgical format-preserving auto-fix engine."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from asyncvet.cli import main
from asyncvet.fixer import TextEdit, apply_text_edits, fix_paths


def test_fix_av001_av011_av015_av007_and_preserves_comments_crlf(tmp_path: Path) -> None:
    app = tmp_path / "service.py"
    raw = (
        '"""Service module docstring."""\r\n'
        "from __future__ import annotations\r\n"
        "\r\n"
        "import asyncio as aio  # existing aliased import\r\n"
        "import time\r\n"
        "\r\n"
        "async def work() -> None:\r\n"
        "    return None\r\n"
        "\r\n"
        "async def handler() -> None:\r\n"
        "    # keep this comment intact\r\n"
        "    time.sleep(0.25)\r\n"
        "    loop = aio.get_event_loop()\r\n"
        "    work()\r\n"
        "    try:\r\n"
        "        await aio.sleep(0)\r\n"
        "    except aio.CancelledError:\r\n"
        "        pass  # trailing comment kept\r\n"
    )
    app.write_bytes(raw.encode("utf-8"))

    rep = fix_paths([app], dry_run=False)
    assert rep.total_applied == 5  # import asyncio + time.sleep + get_event_loop + work() + pass
    assert rep.files_modified == 1

    updated_bytes = app.read_bytes()
    assert b"\r\n" in updated_bytes
    assert b"\n" not in updated_bytes.replace(b"\r\n", b"")

    updated = updated_bytes.decode("utf-8")
    assert (
        '"""Service module docstring."""\r\nfrom __future__ import annotations\r\nimport asyncio'
        in updated
    )
    assert "# keep this comment intact" in updated
    assert "await asyncio.sleep(0.25)" in updated
    assert "loop = aio.get_running_loop()" in updated
    assert "    await work()\r\n" in updated
    assert "        raise  # trailing comment kept\r\n" in updated

    # Idempotency: running a second pass must apply 0 edits.
    rep2 = fix_paths([app], dry_run=False)
    assert rep2.total_applied == 0
    assert rep2.files_modified == 0


def test_fix_skips_suppressed_shadowed_multiline_and_sync_scopes(tmp_path: Path) -> None:
    app = tmp_path / "edge.py"
    original = (
        "import asyncio\n"
        "import time\n"
        "\n"
        "def sync_helper() -> None:\n"
        "    time.sleep(0.1)\n"
        "    asyncio.get_event_loop()\n"
        "\n"
        "async def suppressed() -> None:\n"
        "    time.sleep(0.1)  # asyncvet: ignore[AV001]\n"
        "    asyncio.get_event_loop()  # asyncvet: ignore[AV011]\n"
        "\n"
        "async def shadowed(time: object, asyncio: object) -> None:\n"
        "    time.sleep(0.1)  # type: ignore[attr-defined]\n"
        "    asyncio.get_event_loop()  # type: ignore[attr-defined]\n"
        "\n"
        "async def nontrivial_except() -> None:\n"
        "    try:\n"
        "        await asyncio.sleep(0)\n"
        "    except asyncio.CancelledError:\n"
        "        cleanup()\n"
        "        pass\n"
        "\n"
        "async def stored_coro() -> None:\n"
        "    c = work()\n"
        "    print(c)\n"
        "\n"
        "async def work() -> None:\n"
        "    return None\n"
    )
    app.write_text(original, encoding="utf-8")

    rep = fix_paths([app], dry_run=False)
    assert rep.total_applied == 0
    assert app.read_text(encoding="utf-8") == original


def test_apply_text_edits_handles_overlap_and_syntax_error_guard() -> None:
    src = "x = 1\n"
    edits = [
        TextEdit(start=0, end=5, replacement="y = 2", rule_id="AV001", description="e1"),
        TextEdit(start=2, end=5, replacement="z", rule_id="AV001", description="overlap"),
    ]
    out, applied, conflicts, syntax_err = apply_text_edits(src, edits)
    assert applied == 1
    assert conflicts == 1
    assert syntax_err is False
    assert out == "y = 2\n"

    bad_edits = [
        TextEdit(start=0, end=5, replacement="def broken(:", rule_id="AV001", description="bad"),
    ]
    out_bad, applied_bad, _, syntax_bad = apply_text_edits(src, bad_edits)
    assert syntax_bad is True
    assert applied_bad == 0
    assert out_bad == src


def test_cli_fix_and_check_fix_dry_run_diff_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = tmp_path / "cli_fix.py"
    src = "import time\nasync def f() -> None:\n    time.sleep(1)\n"
    app.write_text(src, encoding="utf-8")

    # --dry-run --diff must not mutate disk and must print unified diff.
    rc = main(["fix", str(app), "--dry-run", "--diff"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "--- " in out and "+++ " in out
    assert "-    time.sleep(1)" in out
    assert "+    await asyncio.sleep(1)" in out
    assert app.read_text(encoding="utf-8") == src

    # --dry-run --json outputs structured JSON without touching disk.
    rc_j = main(["fix", str(app), "--dry-run", "--json"])
    assert rc_j == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True
    assert payload["total_applied"] >= 1
    assert app.read_text(encoding="utf-8") == src

    # Aliased `from time import sleep as snooze` and `except CancelledError: ...`
    alias_mod = tmp_path / "aliased.py"
    alias_mod.write_text(
        "import asyncio\n"
        "from time import sleep as snooze\n"
        "async def run() -> None:\n"
        "    try:\n"
        "        snooze(0.1)\n"
        "    except asyncio.CancelledError:\n"
        "        ...\n",
        encoding="utf-8",
    )
    rep_alias = fix_paths([alias_mod], dry_run=False)
    assert rep_alias.total_applied == 2
    alias_after = alias_mod.read_text(encoding="utf-8")
    assert "await asyncio.sleep(0.1)" in alias_after
    assert "        raise\n" in alias_after

    # `asyncvet check --fix` repairs the issue and exits 0.
    rc_chk = main(["check", "--no-cache", "--fix", str(app)])
    assert rc_chk == 0
    fixed = app.read_text(encoding="utf-8")
    assert "await asyncio.sleep(1)" in fixed
    assert "import asyncio" in fixed
