"""Zero-dependency Language Server Protocol (LSP) server over JSON-RPC 2.0 stdio."""

from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, BinaryIO

from asyncvet import __version__
from asyncvet.analyzer import analyze_index
from asyncvet.callgraph import compute_impacted_scope
from asyncvet.config import AsyncVetConfig, ConfigError, load_config
from asyncvet.indexer import (
    ProjectIndex,
    discover_python_files,
    index_project,
    save_module_to_cache,
    update_module_in_index,
)
from asyncvet.models import Diagnostic, Severity

MAX_MESSAGE_BYTES = 16 * 1024 * 1024  # 16 MiB hard cap per JSON-RPC frame
MAX_HEADER_LINES = 64
MAX_HEADER_LINE_BYTES = 8192


class LspFramingError(ValueError):
    """Raised when incoming LSP Content-Length framing is malformed or oversized."""


class LspParseError(ValueError):
    """Raised when an LSP frame payload is invalid UTF-8 or invalid JSON."""


def path_to_uri(path: Path) -> str:
    """Convert a filesystem path into a canonical `file://` URI."""
    resolved = path.resolve()
    return resolved.as_uri()


def uri_to_path(uri: str) -> Path | None:
    """Convert a `file://` URI into a resolved `Path`, or return `None` for other schemes."""
    try:
        parsed = urllib.parse.urlsplit(uri)
    except ValueError:
        return None
    if parsed.scheme.lower() != "file":
        return None

    unquoted_path = urllib.parse.unquote(parsed.path)
    if os.name == "nt":
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            unc_tail = unquoted_path.replace("/", "\\")
            unc = f"\\\\{parsed.netloc}{unc_tail}"
            return Path(unc)
        # Strip leading slash before Windows drive letter (e.g. `/C:/repo/a.py` -> `C:/repo/a.py`).
        if len(unquoted_path) >= 3 and unquoted_path[0] == "/" and unquoted_path[2] == ":":
            drive = unquoted_path[1].upper()
            unquoted_path = f"{drive}{unquoted_path[2:]}"
            return Path(unquoted_path)
    local_path = urllib.request.url2pathname(unquoted_path)
    return Path(local_path)


def read_lsp_message(stream: BinaryIO) -> dict[str, Any] | None:
    """Read one JSON-RPC message framed with `Content-Length` headers, or `None` on EOF."""
    headers: dict[str, str] = {}
    line_count = 0

    while True:
        raw_line = stream.readline(MAX_HEADER_LINE_BYTES + 1)
        if not raw_line:
            if not headers:
                return None
            raise LspFramingError("Unexpected EOF while reading LSP headers")
        if len(raw_line) > MAX_HEADER_LINE_BYTES:
            raise LspFramingError("LSP header line exceeds maximum allowed length")

        line_count += 1
        if line_count > MAX_HEADER_LINES:
            raise LspFramingError("Too many LSP header lines")

        if raw_line in (b"\r\n", b"\n"):
            break

        try:
            decoded_line = raw_line.decode("ascii").strip()
        except UnicodeDecodeError as exc:
            raise LspFramingError(f"Non-ASCII LSP header line: {exc}") from exc

        if ":" not in decoded_line:
            raise LspFramingError(f"Malformed LSP header line: {decoded_line!r}")
        key, _, value = decoded_line.partition(":")
        headers[key.strip().lower()] = value.strip()

    if "content-length" not in headers:
        raise LspFramingError("Missing Content-Length header")

    try:
        content_length = int(headers["content-length"])
    except ValueError as exc:
        raise LspFramingError(f"Invalid Content-Length: {headers['content-length']!r}") from exc

    if content_length < 0:
        raise LspFramingError(f"Negative Content-Length: {content_length}")
    if content_length > MAX_MESSAGE_BYTES:
        raise LspFramingError(
            f"Content-Length {content_length} exceeds maximum {MAX_MESSAGE_BYTES} bytes"
        )

    body = bytearray()
    remaining = content_length
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            raise LspFramingError("Unexpected EOF while reading LSP message body")
        body.extend(chunk)
        remaining -= len(chunk)

    try:
        text = bytes(body).decode("utf-8")
        payload = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LspParseError(f"Invalid JSON-RPC payload: {exc}") from exc

    if not isinstance(payload, dict):
        raise LspParseError("JSON-RPC payload must be a JSON object")
    return payload


def write_lsp_message(stream: BinaryIO, payload: dict[str, Any]) -> None:
    """Write one JSON-RPC message using UTF-8 encoding and `Content-Length` framing."""
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
    stream.write(header)
    stream.write(encoded)
    stream.flush()


def _lsp_severity(severity: Severity) -> int:
    if severity is Severity.ERROR:
        return 1
    if severity is Severity.WARNING:
        return 2
    return 3


def diagnostic_to_lsp(diag: Diagnostic) -> dict[str, Any]:
    """Convert an `asyncvet` `Diagnostic` to an LSP `Diagnostic` object."""
    start_line = max(diag.location.line - 1, 0)
    start_char = max(diag.location.col - 1, 0)
    end_line = (
        max(diag.location.end_line - 1, start_line)
        if diag.location.end_line is not None
        else start_line
    )
    end_char = (
        max(diag.location.end_col, start_char + 1)
        if diag.location.end_col is not None and end_line == start_line
        else (
            max(diag.location.end_col, 0) if diag.location.end_col is not None else start_char + 1
        )
    )
    message = f"{diag.message}\nhelp: {diag.suggestion}" if diag.suggestion else diag.message
    payload: dict[str, Any] = {
        "range": {
            "start": {"line": start_line, "character": start_char},
            "end": {"line": end_line, "character": end_char},
        },
        "severity": _lsp_severity(diag.severity),
        "code": diag.rule_id,
        "source": "asyncvet",
        "message": message,
    }
    if diag.call_chain:
        related: list[dict[str, Any]] = []
        for hop in diag.call_chain:
            h_line = max(hop.location.line - 1, 0)
            h_col = max(hop.location.col - 1, 0)
            h_end_col = (
                max(hop.location.end_col, h_col + 1)
                if hop.location.end_col is not None
                else h_col + 1
            )
            related.append(
                {
                    "location": {
                        "uri": path_to_uri(hop.location.file),
                        "range": {
                            "start": {"line": h_line, "character": h_col},
                            "end": {"line": h_line, "character": h_end_col},
                        },
                    },
                    "message": f"[{hop.kind}] {hop.symbol}: {hop.expression}",
                }
            )
        payload["relatedInformation"] = related
    return payload


class AsyncVetLspServer:
    """Minimal read-only LSP server publishing asyncvet static diagnostics over stdio."""

    def __init__(
        self,
        *,
        in_stream: BinaryIO | None = None,
        out_stream: BinaryIO | None = None,
        err_stream: Any = None,
        config_path: Path | None = None,
        debug: bool = False,
    ) -> None:
        self._in = in_stream if in_stream is not None else sys.stdin.buffer
        self._out = out_stream if out_stream is not None else sys.stdout.buffer
        self._err = err_stream if err_stream is not None else sys.stderr
        self._config_path = config_path
        self._debug = debug

        self._root: Path = Path.cwd().resolve()
        self._config: AsyncVetConfig = AsyncVetConfig()
        self._index: ProjectIndex | None = None
        self._open_buffers: dict[Path, str] = {}
        self._published_uris: set[str] = set()
        self._shutdown_requested = False
        self._should_exit = False
        self._exit_code = 0

    def _log(self, msg: str) -> None:
        if self._debug:
            self._err.write(f"[asyncvet-lsp] {msg}\n")
            self._err.flush()

    def _send(self, payload: dict[str, Any]) -> None:
        try:
            write_lsp_message(self._out, payload)
        except (BrokenPipeError, OSError):
            self._should_exit = True

    def _send_response(self, req_id: Any, result: Any) -> None:
        self._send({"jsonrpc": "2.0", "id": req_id, "result": result})

    def _send_error(self, req_id: Any, code: int, message: str) -> None:
        self._send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})

    def _publish(self, uri: str, diagnostics: list[dict[str, Any]]) -> None:
        self._send(
            {
                "jsonrpc": "2.0",
                "method": "textDocument/publishDiagnostics",
                "params": {"uri": uri, "diagnostics": diagnostics},
            }
        )
        if diagnostics:
            self._published_uris.add(uri)
        else:
            self._published_uris.discard(uri)

    def _load_workspace_config(self) -> None:
        try:
            self._config = load_config(self._root, self._config_path)
        except ConfigError as exc:
            self._log(f"config fallback to defaults: {exc}")
            self._config = AsyncVetConfig()

    def _ensure_index(self) -> ProjectIndex:
        if self._index is None:
            lsp_cfg = self._effective_config(use_cache=True)
            files = discover_python_files((self._root,), self._root, lsp_cfg)
            self._index = index_project(files, self._root, lsp_cfg)
        return self._index

    def _effective_config(self, *, use_cache: bool) -> AsyncVetConfig:
        if self._config.use_cache == use_cache:
            return self._config
        return AsyncVetConfig(
            include=self._config.include,
            exclude=self._config.exclude,
            select=self._config.select,
            ignore=self._config.ignore,
            per_file_ignores=self._config.per_file_ignores,
            max_depth=self._config.max_depth,
            fail_on=self._config.fail_on,
            extra_blocking_calls=self._config.extra_blocking_calls,
            safe_calls=self._config.safe_calls,
            offload_functions=self._config.offload_functions,
            max_file_size_bytes=self._config.max_file_size_bytes,
            cache_dir=self._config.cache_dir,
            use_cache=use_cache,
        )

    def _is_within_root(self, file_path: Path) -> bool:
        try:
            return file_path.resolve().is_relative_to(self._root)
        except OSError:
            return False

    def _rel_posix_for(self, resolved: Path) -> str:
        try:
            return resolved.relative_to(self._root).as_posix()
        except ValueError:
            return resolved.name

    def _publish_rel_paths(
        self,
        index: ProjectIndex,
        target_rels: set[str],
        *,
        clear_missing: bool = False,
    ) -> None:
        diags = analyze_index(index, self._config, target_rel_paths=target_rels)
        by_uri: dict[str, list[dict[str, Any]]] = {}
        for diag in diags:
            uri = path_to_uri(diag.location.file)
            by_uri.setdefault(uri, []).append(diagnostic_to_lsp(diag))

        uris_to_emit: set[str] = {path_to_uri(self._root / rel) for rel in target_rels}
        if clear_missing:
            uris_to_emit.update(self._published_uris - set(by_uri.keys()))
        for uri in sorted(uris_to_emit):
            self._publish(uri, by_uri.get(uri, []))

    def _handle_message(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        req_id = msg.get("id")
        has_id = "id" in msg and req_id is not None
        params = msg.get("params")
        if not isinstance(params, dict):
            params = {}

        if not isinstance(method, str):
            if has_id:
                self._send_error(req_id, -32600, "Invalid JSON-RPC request")
            return

        if method == "initialize":
            root_path: Path | None = None
            folders = params.get("workspaceFolders")
            if isinstance(folders, list) and folders:
                first_uri = folders[0].get("uri") if isinstance(folders[0], dict) else None
                if isinstance(first_uri, str):
                    root_path = uri_to_path(first_uri)
            if root_path is None and isinstance(params.get("rootUri"), str):
                root_path = uri_to_path(params["rootUri"])
            if root_path is None and isinstance(params.get("rootPath"), str):
                root_path = Path(params["rootPath"])
            if root_path is not None and root_path.exists():
                self._root = root_path.resolve()
            self._load_workspace_config()
            self._index = None
            self._send_response(
                req_id,
                {
                    "capabilities": {
                        "textDocumentSync": {
                            "openClose": True,
                            "change": 1,  # Full document sync
                            "save": {"includeText": True},
                        }
                    },
                    "serverInfo": {"name": "asyncvet", "version": __version__},
                },
            )
            return

        if method == "shutdown":
            self._shutdown_requested = True
            self._send_response(req_id, None)
            return

        if method == "exit":
            self._exit_code = 0 if self._shutdown_requested else 1
            self._should_exit = True
            return

        if method == "initialized":
            return

        if method == "textDocument/didOpen":
            doc = params.get("textDocument")
            if isinstance(doc, dict) and isinstance(doc.get("uri"), str):
                path = uri_to_path(doc["uri"])
                text = doc.get("text")
                if path is not None and path.suffix == ".py" and isinstance(text, str):
                    resolved = path.resolve()
                    if self._is_within_root(resolved):
                        index = self._ensure_index()
                        self._open_buffers[resolved] = text
                        mod, err = update_module_in_index(
                            index, resolved, text, self._config, is_unsaved=True
                        )
                        if err is not None:
                            self._log(f"didOpen parse skipped for {resolved}: {err}")
                            return
                        rel_posix = (
                            mod.rel_posix if mod is not None else self._rel_posix_for(resolved)
                        )
                        self._publish_rel_paths(index, {rel_posix})
            return

        if method == "textDocument/didChange":
            doc = params.get("textDocument")
            changes = params.get("contentChanges")
            if (
                isinstance(doc, dict)
                and isinstance(doc.get("uri"), str)
                and isinstance(changes, list)
                and changes
            ):
                path = uri_to_path(doc["uri"])
                last = changes[-1]
                text = last.get("text") if isinstance(last, dict) else None
                if path is not None and path.suffix == ".py" and isinstance(text, str):
                    resolved = path.resolve()
                    if self._is_within_root(resolved):
                        index = self._ensure_index()
                        self._open_buffers[resolved] = text
                        mod, err = update_module_in_index(
                            index, resolved, text, self._config, is_unsaved=True
                        )
                        if err is not None:
                            # Keep last valid workspace index state on mid-keystroke SyntaxError.
                            self._log(f"didChange parse skipped for {resolved}: {err}")
                            return
                        rel_posix = (
                            mod.rel_posix if mod is not None else self._rel_posix_for(resolved)
                        )
                        self._publish_rel_paths(index, {rel_posix})
            return

        if method == "textDocument/didSave":
            doc = params.get("textDocument")
            if isinstance(doc, dict) and isinstance(doc.get("uri"), str):
                path = uri_to_path(doc["uri"])
                if path is not None and path.suffix == ".py":
                    resolved = path.resolve()
                    if self._is_within_root(resolved):
                        index = self._ensure_index()
                        save_text_raw = params.get("text")
                        save_text = save_text_raw if isinstance(save_text_raw, str) else None
                        if save_text is not None:
                            self._open_buffers[resolved] = save_text
                        save_cfg = self._effective_config(use_cache=True)
                        mod, err = update_module_in_index(
                            index,
                            resolved,
                            save_text,
                            save_cfg,
                            is_unsaved=False,
                        )
                        if err is not None:
                            self._log(f"didSave parse skipped for {resolved}: {err}")
                            return
                        rel_posix = (
                            mod.rel_posix if mod is not None else self._rel_posix_for(resolved)
                        )
                        impacted_rels: set[str] = {rel_posix}
                        impacted_fns = compute_impacted_scope(
                            index, {rel_posix}, max_depth=self._config.max_depth
                        )
                        for fn_qual in impacted_fns:
                            fn_info = index.functions.get(fn_qual)
                            if fn_info is not None:
                                impacted_rels.add(fn_info.rel_posix)
                        self._publish_rel_paths(index, impacted_rels)
                        if mod is not None:
                            save_module_to_cache(mod, index.root, save_cfg)
            return

        if method == "textDocument/didClose":
            doc = params.get("textDocument")
            if isinstance(doc, dict) and isinstance(doc.get("uri"), str):
                path = uri_to_path(doc["uri"])
                if path is not None and path.suffix == ".py":
                    resolved = path.resolve()
                    self._open_buffers.pop(resolved, None)
                    if self._is_within_root(resolved):
                        index = self._ensure_index()
                        mod, err = update_module_in_index(
                            index, resolved, None, self._config, is_unsaved=False
                        )
                        rel_posix = (
                            mod.rel_posix if mod is not None else self._rel_posix_for(resolved)
                        )
                        if err is not None or mod is None:
                            self._publish(doc["uri"], [])
                        else:
                            self._publish_rel_paths(index, {rel_posix})
            return

        if has_id:
            self._send_error(req_id, -32601, f"Method not found: {method}")

    def serve(self) -> int:
        """Run the blocking stdio LSP loop until EOF or `exit`."""
        while not self._should_exit:
            try:
                msg = read_lsp_message(self._in)
            except LspParseError as exc:
                self._log(f"parse error: {exc}")
                self._send_error(None, -32700, str(exc))
                continue
            except (LspFramingError, BrokenPipeError, OSError) as exc:
                self._log(f"framing/io error: {exc}")
                return 1
            if msg is None:
                break
            try:
                self._handle_message(msg)
            except Exception as exc:  # pragma: no cover - defensive server boundary
                self._log(f"internal error handling {msg.get('method')!r}: {exc}")
                req_id = msg.get("id")
                if req_id is not None:
                    self._send_error(req_id, -32603, f"Internal error: {exc}")
        return self._exit_code


def run_lsp_server(*, config_path: Path | None = None, debug: bool = False) -> int:
    """Start the blocking stdio LSP server."""
    return AsyncVetLspServer(config_path=config_path, debug=debug).serve()
