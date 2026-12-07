"""Unit and end-to-end subprocess tests for the zero-dependency LSP server (`asyncvet lsp`)."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest


def _encode_lsp(payload: dict[str, Any]) -> bytes:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    return header + body


def _read_lsp_from_pipe(stdout: Any) -> dict[str, Any]:
    headers: dict[str, str] = {}
    while True:
        line = stdout.readline()
        if not line:
            raise AssertionError("Unexpected EOF reading LSP header from server")
        if line in (b"\r\n", b"\n"):
            break
        key, _, val = line.decode("ascii").partition(":")
        headers[key.strip().lower()] = val.strip()
    length = int(headers["content-length"])
    raw = stdout.read(length)
    assert len(raw) == length
    return json.loads(raw.decode("utf-8"))


def _read_until_method(stdout: Any, method: str) -> dict[str, Any]:
    for _ in range(16):
        msg = _read_lsp_from_pipe(stdout)
        if msg.get("method") == method:
            return msg
    raise AssertionError(f"Did not receive notification {method!r}")


def _read_until_id(stdout: Any, req_id: int) -> dict[str, Any]:
    for _ in range(16):
        msg = _read_lsp_from_pipe(stdout)
        if msg.get("id") == req_id:
            return msg
    raise AssertionError(f"Did not receive response for id={req_id}")


def test_lsp_uri_conversions_and_framing_security() -> None:
    from asyncvet.lsp import (
        MAX_MESSAGE_BYTES,
        LspFramingError,
        path_to_uri,
        read_lsp_message,
        uri_to_path,
        write_lsp_message,
    )

    assert uri_to_path("https://example.com/a.py") is None
    assert uri_to_path("untitled:Untitled-1") is None

    posix_path = uri_to_path("file:///home/dev/project/app.py")
    assert posix_path is not None
    assert posix_path.as_posix().endswith("/home/dev/project/app.py")

    if sys.platform == "win32":
        win_path = uri_to_path("file:///c%3A/Users/dev%20user/app.py")
        assert win_path == Path("C:/Users/dev user/app.py")
        roundtrip = path_to_uri(win_path)
        assert uri_to_path(roundtrip) == win_path

    # Valid roundtrip framing (case-insensitive Content-Length)
    buf = io.BytesIO(b'content-length: 19\r\n\r\n{"jsonrpc":"2.0"}\n\n')
    msg = read_lsp_message(buf)
    assert msg == {"jsonrpc": "2.0"}

    out = io.BytesIO()
    write_lsp_message(out, {"jsonrpc": "2.0", "id": 1, "result": None})
    out.seek(0)
    assert read_lsp_message(out) == {"jsonrpc": "2.0", "id": 1, "result": None}

    # EOF cleanly returns None
    assert read_lsp_message(io.BytesIO(b"")) is None

    # Oversized Content-Length rejected without reading body
    huge = io.BytesIO(f"Content-Length: {MAX_MESSAGE_BYTES + 1}\r\n\r\n{{}}".encode("ascii"))
    with pytest.raises(LspFramingError, match="exceeds maximum"):
        read_lsp_message(huge)

    # Negative / malformed Content-Length rejected
    neg = io.BytesIO(b"Content-Length: -5\r\n\r\n")
    with pytest.raises(LspFramingError):
        read_lsp_message(neg)


def test_lsp_subprocess_lifecycle_didopen_didchange_didsave_and_error_recovery(
    tmp_path: Path,
) -> None:
    from asyncvet.lsp import path_to_uri

    helper = tmp_path / "helper.py"
    helper.write_text(
        "import time\n\ndef slow_work() -> None:\n    time.sleep(0.2)\n",
        encoding="utf-8",
    )
    api = tmp_path / "api.py"
    api_bad_text = (
        "import time\n"
        "from helper import slow_work\n\n"
        "async def handler() -> None:\n"
        "    slow_work()\n"
        "    time.sleep(0.1)\n"
    )
    api.write_text(api_bad_text, encoding="utf-8")

    proc = subprocess.Popen(
        [sys.executable, "-m", "asyncvet", "lsp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin is not None and proc.stdout is not None

    try:
        root_uri = path_to_uri(tmp_path)
        api_uri = path_to_uri(api)
        helper_uri = path_to_uri(helper)

        # 1. initialize
        proc.stdin.write(
            _encode_lsp(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"processId": None, "rootUri": root_uri, "capabilities": {}},
                }
            )
        )
        proc.stdin.flush()
        init_resp = _read_until_id(proc.stdout, 1)
        assert init_resp["result"]["serverInfo"]["name"] == "asyncvet"
        assert init_resp["result"]["capabilities"]["textDocumentSync"]["openClose"] is True

        # 2. initialized + didOpen -> AV001 + AV002 with relatedInformation
        proc.stdin.write(_encode_lsp({"jsonrpc": "2.0", "method": "initialized", "params": {}}))
        proc.stdin.write(
            _encode_lsp(
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didOpen",
                    "params": {
                        "textDocument": {
                            "uri": api_uri,
                            "languageId": "python",
                            "version": 1,
                            "text": api_bad_text,
                        }
                    },
                }
            )
        )
        proc.stdin.flush()

        pub_open = _read_until_method(proc.stdout, "textDocument/publishDiagnostics")
        assert pub_open["params"]["uri"] == api_uri
        diags_open = pub_open["params"]["diagnostics"]
        codes = {d["code"] for d in diags_open}
        assert codes == {"AV001", "AV002"}
        av002_diag = next(d for d in diags_open if d["code"] == "AV002")
        assert av002_diag["source"] == "asyncvet"
        assert av002_diag["range"]["start"]["line"] == 4  # 0-based line 5 -> 4
        assert av002_diag.get("relatedInformation")

        # 3. Malformed JSON mid-session returns -32700 and keeps server alive
        bad_json = b"{not-valid-json"
        proc.stdin.write(f"Content-Length: {len(bad_json)}\r\n\r\n".encode("ascii") + bad_json)
        proc.stdin.flush()
        parse_err = _read_lsp_from_pipe(proc.stdout)
        assert parse_err["error"]["code"] == -32700

        # 4. didChange fixes blocking calls in memory without modifying file on disk -> 0 diags
        clean_text = "async def handler() -> None:\n    return None\n"
        proc.stdin.write(
            _encode_lsp(
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didChange",
                    "params": {
                        "textDocument": {"uri": api_uri, "version": 2},
                        "contentChanges": [{"text": clean_text}],
                    },
                }
            )
        )
        proc.stdin.flush()
        pub_change = _read_until_method(proc.stdout, "textDocument/publishDiagnostics")
        assert pub_change["params"]["uri"] == api_uri
        assert pub_change["params"]["diagnostics"] == []
        assert api.read_text(encoding="utf-8") == api_bad_text  # Disk untouched by didChange

        # 5. Restore api (calls slow_work()), fix helper on disk, didSave -> api clears
        api_calls_helper = (
            "from helper import slow_work\n\nasync def handler() -> None:\n    slow_work()\n"
        )
        api.write_text(api_calls_helper, encoding="utf-8")
        proc.stdin.write(
            _encode_lsp(
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didChange",
                    "params": {
                        "textDocument": {"uri": api_uri, "version": 3},
                        "contentChanges": [{"text": api_calls_helper}],
                    },
                }
            )
        )
        proc.stdin.flush()
        pub_restore = _read_until_method(proc.stdout, "textDocument/publishDiagnostics")
        assert {d["code"] for d in pub_restore["params"]["diagnostics"]} == {"AV002"}

        helper.write_text("def slow_work() -> None:\n    return None\n", encoding="utf-8")
        proc.stdin.write(
            _encode_lsp(
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didSave",
                    "params": {"textDocument": {"uri": helper_uri}},
                }
            )
        )
        proc.stdin.flush()

        seen_after_save: dict[str, list[Any]] = {}
        for _ in range(4):
            note = _read_lsp_from_pipe(proc.stdout)
            if note.get("method") == "textDocument/publishDiagnostics":
                seen_after_save[note["params"]["uri"]] = note["params"]["diagnostics"]
                if api_uri in seen_after_save:
                    break
        assert seen_after_save[api_uri] == []

        # 6. didClose + shutdown + exit -> clean exit 0
        proc.stdin.write(
            _encode_lsp(
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didClose",
                    "params": {"textDocument": {"uri": api_uri}},
                }
            )
        )
        proc.stdin.write(
            _encode_lsp({"jsonrpc": "2.0", "id": 2, "method": "shutdown", "params": None})
        )
        proc.stdin.flush()
        shut_resp = _read_until_id(proc.stdout, 2)
        assert shut_resp["result"] is None

        proc.stdin.write(_encode_lsp({"jsonrpc": "2.0", "method": "exit", "params": None}))
        proc.stdin.flush()
        rc = proc.wait(timeout=10)
        assert rc == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_lsp_exit_without_shutdown_returns_one() -> None:
    proc = subprocess.Popen(
        [sys.executable, "-m", "asyncvet", "lsp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin is not None
    try:
        proc.stdin.write(_encode_lsp({"jsonrpc": "2.0", "method": "exit", "params": None}))
        proc.stdin.flush()
        rc = proc.wait(timeout=10)
        assert rc == 1
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
