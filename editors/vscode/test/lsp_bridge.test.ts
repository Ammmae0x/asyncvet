import { test } from "node:test";
import assert from "node:assert/strict";
import { ChildProcessWithoutNullStreams, spawn } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

interface JsonRpcMessage {
  jsonrpc: string;
  id?: number | string | null;
  method?: string;
  params?: unknown;
  result?: unknown;
  error?: { code: number; message: string; data?: unknown };
}

interface PendingRequest {
  resolve: (value: unknown) => void;
  reject: (err: Error) => void;
  timer: NodeJS.Timeout;
}

interface NotificationWaiter {
  method: string;
  predicate: (params: unknown) => boolean;
  resolve: (params: unknown) => void;
  reject: (err: Error) => void;
  timer: NodeJS.Timeout;
}

const REQUEST_TIMEOUT_MS = 15_000;

function findRepoRoot(): string {
  const candidates = [__dirname, process.cwd()];
  for (const start of candidates) {
    let current = path.resolve(start);
    while (true) {
      const pyproject = path.join(current, "pyproject.toml");
      const lspModule = path.join(current, "src", "asyncvet", "lsp.py");
      if (fs.existsSync(pyproject) && fs.existsSync(lspModule)) {
        return current;
      }
      const parent = path.dirname(current);
      if (parent === current) {
        break;
      }
      current = parent;
    }
  }
  throw new Error(
    `Could not locate asyncvet repository root from ${__dirname} or ${process.cwd()}`
  );
}

function resolveLspSpawnCommand(repoRoot: string): {
  command: string;
  args: string[];
} {
  const venvExecutable =
    process.platform === "win32"
      ? path.join(repoRoot, ".venv", "Scripts", "asyncvet.exe")
      : path.join(repoRoot, ".venv", "bin", "asyncvet");
  if (fs.existsSync(venvExecutable)) {
    return { command: venvExecutable, args: ["lsp"] };
  }
  return {
    command: "uv",
    args: ["run", "--project", repoRoot, "asyncvet", "lsp"],
  };
}

function encodeLspFrame(payload: Record<string, unknown>): Buffer {
  const body = Buffer.from(JSON.stringify(payload), "utf8");
  const header = Buffer.from(`Content-Length: ${body.length}\r\n\r\n`, "ascii");
  return Buffer.concat([header, body]);
}

function parseHeaderSeparator(
  buffer: Buffer
): { headerEnd: number; separatorLength: number } | null {
  const crlfIdx = buffer.indexOf("\r\n\r\n");
  const lfIdx = buffer.indexOf("\n\n");
  if (crlfIdx === -1 && lfIdx === -1) {
    return null;
  }
  if (crlfIdx !== -1 && (lfIdx === -1 || crlfIdx < lfIdx)) {
    return { headerEnd: crlfIdx, separatorLength: 4 };
  }
  return { headerEnd: lfIdx, separatorLength: 2 };
}

class StdioJsonRpcClient {
  private nextId = 1;
  private buffer: Buffer = Buffer.alloc(0);
  private readonly pending = new Map<number, PendingRequest>();
  private readonly notificationQueue: Array<{ method: string; params: unknown }> = [];
  private readonly waiters: NotificationWaiter[] = [];
  private readonly stderrChunks: string[] = [];
  private exitPromise: Promise<number | null>;

  constructor(private readonly proc: ChildProcessWithoutNullStreams) {
    proc.stdout.on("data", (chunk: Buffer) => {
      this.buffer = Buffer.concat([this.buffer, chunk]);
      this.drainFrames();
    });

    proc.stderr.on("data", (chunk: Buffer) => {
      this.stderrChunks.push(chunk.toString("utf8"));
    });

    this.exitPromise = new Promise<number | null>((resolve, reject) => {
      proc.once("error", (err) => {
        this.failAll(err);
        reject(err);
      });
      proc.once("exit", (code) => {
        resolve(code);
      });
    });
  }

  public sendRequest<T = unknown>(method: string, params?: unknown): Promise<T> {
    const id = this.nextId++;
    return new Promise<T>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(
          new Error(
            `Timed out waiting for LSP response to ${method} (id=${id}). stderr:\n${this.stderrChunks.join("")}`
          )
        );
      }, REQUEST_TIMEOUT_MS);

      this.pending.set(id, {
        resolve: (value) => resolve(value as T),
        reject,
        timer,
      });

      const frame = encodeLspFrame({
        jsonrpc: "2.0",
        id,
        method,
        ...(params !== undefined ? { params } : {}),
      });
      this.proc.stdin.write(frame);
    });
  }

  public sendNotification(method: string, params?: unknown): void {
    const frame = encodeLspFrame({
      jsonrpc: "2.0",
      method,
      ...(params !== undefined ? { params } : {}),
    });
    this.proc.stdin.write(frame);
  }

  public waitForNotification<T = unknown>(
    method: string,
    predicate: (params: unknown) => boolean
  ): Promise<T> {
    const queuedIdx = this.notificationQueue.findIndex(
      (item) => item.method === method && predicate(item.params)
    );
    if (queuedIdx !== -1) {
      const [matched] = this.notificationQueue.splice(queuedIdx, 1);
      return Promise.resolve(matched.params as T);
    }

    return new Promise<T>((resolve, reject) => {
      const timer = setTimeout(() => {
        const idx = this.waiters.findIndex((w) => w.timer === timer);
        if (idx !== -1) {
          this.waiters.splice(idx, 1);
        }
        reject(
          new Error(
            `Timed out waiting for notification ${method}. stderr:\n${this.stderrChunks.join("")}`
          )
        );
      }, REQUEST_TIMEOUT_MS);

      this.waiters.push({
        method,
        predicate,
        resolve: (params) => resolve(params as T),
        reject,
        timer,
      });
    });
  }

  public waitForExit(): Promise<number | null> {
    return this.exitPromise;
  }

  private drainFrames(): void {
    while (true) {
      const sep = parseHeaderSeparator(this.buffer);
      if (!sep) {
        return;
      }

      const headerText = this.buffer.subarray(0, sep.headerEnd).toString("ascii");
      let contentLength = -1;
      for (const line of headerText.split(/\r?\n/)) {
        const colonIdx = line.indexOf(":");
        if (colonIdx === -1) {
          continue;
        }
        const key = line.slice(0, colonIdx).trim().toLowerCase();
        const val = line.slice(colonIdx + 1).trim();
        if (key === "content-length") {
          contentLength = Number.parseInt(val, 10);
        }
      }

      if (!Number.isFinite(contentLength) || contentLength < 0) {
        this.failAll(new Error(`Invalid Content-Length header: ${headerText}`));
        return;
      }

      const bodyStart = sep.headerEnd + sep.separatorLength;
      const frameEnd = bodyStart + contentLength;
      if (this.buffer.length < frameEnd) {
        return;
      }

      const bodySlice = this.buffer.subarray(bodyStart, frameEnd);
      this.buffer = this.buffer.subarray(frameEnd);

      const message = JSON.parse(bodySlice.toString("utf8")) as JsonRpcMessage;
      this.dispatchMessage(message);
    }
  }

  private dispatchMessage(message: JsonRpcMessage): void {
    if (typeof message.id === "number") {
      const req = this.pending.get(message.id);
      if (!req) {
        return;
      }
      this.pending.delete(message.id);
      clearTimeout(req.timer);
      if (message.error) {
        req.reject(
          new Error(
            `LSP error (${message.error.code}): ${message.error.message}`
          )
        );
      } else {
        req.resolve(message.result);
      }
      return;
    }

    if (typeof message.method === "string") {
      const waiterIdx = this.waiters.findIndex(
        (w) => w.method === message.method && w.predicate(message.params)
      );
      if (waiterIdx !== -1) {
        const [waiter] = this.waiters.splice(waiterIdx, 1);
        clearTimeout(waiter.timer);
        waiter.resolve(message.params);
      } else {
        this.notificationQueue.push({
          method: message.method,
          params: message.params,
        });
      }
    }
  }

  private failAll(err: Error): void {
    for (const [id, req] of this.pending.entries()) {
      clearTimeout(req.timer);
      req.reject(err);
      this.pending.delete(id);
    }
    while (this.waiters.length > 0) {
      const waiter = this.waiters.shift();
      if (waiter) {
        clearTimeout(waiter.timer);
        waiter.reject(err);
      }
    }
  }
}

function sameResolvedPath(uri: string, expectedPath: string): boolean {
  try {
    const actual = path.resolve(fileURLToPath(uri));
    const expected = path.resolve(expectedPath);
    if (process.platform === "win32") {
      return actual.toLowerCase() === expected.toLowerCase();
    }
    return actual === expected;
  } catch {
    return false;
  }
}

test("end-to-end stdio JSON-RPC bridge with real asyncvet lsp server", async () => {
  const repoRoot = findRepoRoot();
  const tmpWorkspace = fs.mkdtempSync(
    path.join(os.tmpdir(), "asyncvet-lsp-bridge-")
  );

  const helpersPath = path.join(tmpWorkspace, "helpers.py");
  const appPath = path.join(tmpWorkspace, "app.py");
  const helpersText =
    "import time\ndef sync_helper() -> None:\n    time.sleep(0.05)\n";
  const appText =
    "import asyncio\nfrom helpers import sync_helper\nasync def endpoint() -> None:\n    sync_helper()\nasync def offloaded() -> None:\n    await asyncio.to_thread(sync_helper)\n";

  fs.writeFileSync(helpersPath, helpersText, "utf8");
  fs.writeFileSync(appPath, appText, "utf8");

  const { command, args } = resolveLspSpawnCommand(repoRoot);
  const child = spawn(command, args, {
    cwd: tmpWorkspace,
    stdio: ["pipe", "pipe", "pipe"],
    shell: false,
  });

  const rpc = new StdioJsonRpcClient(child);
  const appUri = pathToFileURL(appPath).href;
  const helpersUri = pathToFileURL(helpersPath).href;

  try {
    // 1. initialize
    const initResult = await rpc.sendRequest<{
      capabilities: {
        hoverProvider?: boolean;
        inlayHintProvider?: boolean;
        documentSymbolProvider?: boolean;
        workspaceSymbolProvider?: boolean;
        executeCommandProvider?: { commands?: string[] };
        callHierarchyProvider?: boolean;
        codeActionProvider?: unknown;
      };
    }>("initialize", {
      processId: process.pid,
      rootUri: pathToFileURL(tmpWorkspace).href,
      capabilities: {},
      initializationOptions: { inlayHints: { offloaded: true } },
    });

    assert.equal(initResult.capabilities.hoverProvider, true);
    assert.equal(initResult.capabilities.inlayHintProvider, true);
    assert.equal(initResult.capabilities.documentSymbolProvider, true);
    assert.equal(initResult.capabilities.workspaceSymbolProvider, true);
    assert.equal(initResult.capabilities.callHierarchyProvider, true);
    assert.deepEqual(
      initResult.capabilities.codeActionProvider,
      { codeActionKinds: ["quickfix"] },
      "codeActionProvider must advertise quickfix support"
    );
    assert.ok(
      initResult.capabilities.executeCommandProvider?.commands?.includes(
        "asyncvet.blockingGraph"
      ),
      "executeCommandProvider.commands must include asyncvet.blockingGraph"
    );

    // 2. initialized + didOpen -> publishDiagnostics with AV002 & relatedInformation
    rpc.sendNotification("initialized", {});

    const diagNotificationPromise = rpc.waitForNotification<{
      uri: string;
      diagnostics: Array<{
        code?: string;
        codeDescription?: { href?: string };
        message: string;
        relatedInformation?: Array<{
          location: { uri: string };
          message: string;
        }>;
      }>;
    }>("textDocument/publishDiagnostics", (params) => {
      if (typeof params !== "object" || params === null) {
        return false;
      }
      const p = params as { uri?: unknown };
      return typeof p.uri === "string" && sameResolvedPath(p.uri, appPath);
    });

    rpc.sendNotification("textDocument/didOpen", {
      textDocument: {
        uri: appUri,
        languageId: "python",
        version: 1,
        text: appText,
      },
    });

    const diagParams = await diagNotificationPromise;
    const av002 = diagParams.diagnostics.find((d) => d.code === "AV002");
    assert.ok(av002, "Expected AV002 diagnostic in app.py");
    assert.ok(
      Array.isArray(av002.relatedInformation) &&
        av002.relatedInformation.length > 0,
      "Expected non-empty relatedInformation call chain on AV002 diagnostic"
    );
    assert.equal(
      av002.codeDescription?.href,
      "https://github.com/Ammmae0x/asyncvet/blob/main/docs/rules/AV002.md"
    );

    // 3. textDocument/hover on sync_helper() line (0-based line 3)
    const hoverResult = await rpc.sendRequest<{
      contents?: { kind?: string; value?: string };
    } | null>("textDocument/hover", {
      textDocument: { uri: appUri },
      position: { line: 3, character: 6 },
    });

    assert.ok(hoverResult && hoverResult.contents?.value);
    assert.match(hoverResult.contents.value, /AV002/);
    assert.match(
      hoverResult.contents.value,
      /Transitively blocking|time\.sleep|sync_helper/
    );

    // 4. textDocument/inlayHint covering app.py
    const inlayHints = await rpc.sendRequest<
      Array<{ label: string; position: { line: number; character: number } }>
    >("textDocument/inlayHint", {
      textDocument: { uri: appUri },
      range: {
        start: { line: 0, character: 0 },
        end: { line: 10, character: 0 },
      },
    });

    assert.ok(Array.isArray(inlayHints));
    assert.ok(
      inlayHints.some((h) => h.label.includes("/* ⚠ blocks via")),
      `Expected blocking inlay hint in ${JSON.stringify(inlayHints)}`
    );
    assert.ok(
      inlayHints.some((h) => h.label.includes("/* ✓ offloaded */")),
      `Expected offloaded inlay hint in ${JSON.stringify(inlayHints)}`
    );

    // 5. Call hierarchy: prepare at sync_helper definition -> incoming endpoint.
    const prepared = await rpc.sendRequest<
      Array<{ name: string; detail?: string; data: { symbol: string } }>
    >("textDocument/prepareCallHierarchy", {
      textDocument: { uri: helpersUri },
      position: { line: 1, character: 0 },
    });
    assert.ok(prepared.length > 0, "Expected a CallHierarchyItem");
    assert.equal(prepared[0].name, "sync_helper");

    const incoming = await rpc.sendRequest<
      Array<{ name: string; fromRanges: Array<{ start: { line: number } }> }>
    >("callHierarchy/incomingCalls", { item: prepared[0] });
    assert.ok(
      incoming.some((entry) => entry.name === "endpoint"),
      `Expected endpoint in incoming calls: ${JSON.stringify(incoming)}`
    );
    const endpointEntry = incoming.find((entry) => entry.name === "endpoint");
    assert.ok(endpointEntry && endpointEntry.fromRanges.length > 0);
    assert.equal(endpointEntry.fromRanges[0].start.line, 3);

    const outgoing = await rpc.sendRequest<Array<{ name: string }>>(
      "callHierarchy/outgoingCalls",
      { item: { data: { symbol: "app.endpoint" } } }
    );
    assert.ok(
      outgoing.some((entry) => entry.name === "sync_helper"),
      `Expected sync_helper in outgoing calls: ${JSON.stringify(outgoing)}`
    );

    // 6. workspace/executeCommand for asyncvet.blockingGraph
    const graphMermaid = await rpc.sendRequest<string>(
      "workspace/executeCommand",
      {
        command: "asyncvet.blockingGraph",
        arguments: [appUri],
      }
    );

    assert.equal(typeof graphMermaid, "string");
    assert.ok(
      graphMermaid.startsWith("flowchart LR"),
      `Expected Mermaid flowchart LR, got: ${graphMermaid}`
    );
    assert.ok(graphMermaid.includes("time.sleep"));
    assert.ok(graphMermaid.includes("endpoint"));

    // 6b. textDocument/documentSymbol & workspace/symbol
    const docSymbols = await rpc.sendRequest<
      Array<{ name: string; detail?: string; kind: number }>
    >("textDocument/documentSymbol", {
      textDocument: { uri: appUri },
    });
    assert.ok(docSymbols.some((s) => s.name === "endpoint" && s.detail?.includes("[async")));

    const wsSymbols = await rpc.sendRequest<Array<{ name: string; kind: number }>>(
      "workspace/symbol",
      { query: "sync_helper" }
    );
    assert.ok(wsSymbols.some((s) => s.name === "sync_helper"));

    // 6c. textDocument/codeAction quickfix on AV002 line (0-based line 3: `sync_helper()`)
    const codeActions = await rpc.sendRequest<
      Array<{
        title: string;
        kind?: string;
        edit?: { changes?: Record<string, Array<{ newText: string }>> };
      }>
    >("textDocument/codeAction", {
      textDocument: { uri: appUri },
      range: { start: { line: 3, character: 0 }, end: { line: 3, character: 20 } },
      context: { diagnostics: [] },
    });
    assert.ok(
      codeActions.some(
        (a) =>
          a.kind === "quickfix" &&
          a.title.includes("AV002") &&
          a.edit?.changes?.[appUri]?.[0]?.newText.includes("# asyncvet: ignore[AV002]")
      ),
      "textDocument/codeAction must return AV002 suppression quickfix"
    );

    // 7. shutdown + exit
    const shutdownResult = await rpc.sendRequest<null>("shutdown");
    assert.equal(shutdownResult, null);

    rpc.sendNotification("exit");
    const exitCode = await rpc.waitForExit();
    assert.equal(exitCode, 0);
  } finally {
    if (child.exitCode === null && !child.killed) {
      child.kill();
      await Promise.race([
        rpc.waitForExit().catch(() => undefined),
        new Promise((resolve) => setTimeout(resolve, 1000)),
      ]);
    }
    try {
      fs.rmSync(tmpWorkspace, {
        recursive: true,
        force: true,
        maxRetries: 5,
        retryDelay: 50,
      });
    } catch {
      // Ignore transient Windows handle lock during failure teardown.
    }
  }
});

test("LSP emits DiagnosticTag.Unnecessary when warnUnusedIgnores is true", async () => {
  const repoRoot = findRepoRoot();
  const tmpWorkspace = fs.mkdtempSync(
    path.join(os.tmpdir(), "asyncvet-lsp-unused-")
  );
  const filePath = path.join(tmpWorkspace, "stale.py");
  const text =
    "async def ok() -> None:\n    x = 1  # asyncvet: ignore[AV999] -- stale\n";
  fs.writeFileSync(filePath, text, "utf8");
  const fileUri = pathToFileURL(filePath).href;

  const { command, args } = resolveLspSpawnCommand(repoRoot);
  const child = spawn(command, args, {
    cwd: tmpWorkspace,
    stdio: ["pipe", "pipe", "pipe"],
    shell: false,
  });
  const rpc = new StdioJsonRpcClient(child);

  try {
    await rpc.sendRequest("initialize", {
      processId: process.pid,
      rootUri: pathToFileURL(tmpWorkspace).href,
      capabilities: {},
      initializationOptions: { warnUnusedIgnores: true },
    });
    rpc.sendNotification("initialized", {});

    const diagPromise = rpc.waitForNotification<{
      uri: string;
      diagnostics: Array<{ code?: string; tags?: number[] }>;
    }>("textDocument/publishDiagnostics", (params) => {
      const p = params as { uri?: unknown };
      return typeof p?.uri === "string" && sameResolvedPath(p.uri, filePath);
    });

    rpc.sendNotification("textDocument/didOpen", {
      textDocument: {
        uri: fileUri,
        languageId: "python",
        version: 1,
        text,
      },
    });

    const published = await diagPromise;
    const staleDiag = published.diagnostics.find((d) => d.code === "unused-ignore");
    assert.ok(staleDiag, "Expected unused-ignore diagnostic");
    assert.deepEqual(staleDiag.tags, [1]);

    await rpc.sendRequest("shutdown");
    rpc.sendNotification("exit");
    assert.equal(await rpc.waitForExit(), 0);
  } finally {
    if (child.exitCode === null && !child.killed) {
      child.kill();
      await Promise.race([
        rpc.waitForExit().catch(() => undefined),
        new Promise((resolve) => setTimeout(resolve, 1000)),
      ]);
    }
    try {
      fs.rmSync(tmpWorkspace, {
        recursive: true,
        force: true,
        maxRetries: 5,
        retryDelay: 50,
      });
    } catch {
      // Ignore transient Windows handle lock during failure teardown.
    }
  }
});
