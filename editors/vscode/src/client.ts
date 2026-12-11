import * as vscode from "vscode";
import {
  CloseAction,
  CloseHandlerResult,
  DocumentSelector,
  ErrorAction,
  ErrorHandler,
  ErrorHandlerResult,
  LanguageClient,
  LanguageClientOptions,
  Message,
  ServerOptions,
  State,
  Trace,
} from "vscode-languageclient/node";
import { AsyncVetSettings, ResolvedExecutable } from "./types";

export type ClientRunState = "stopped" | "starting" | "running" | "error";

const MAX_CRASH_RESTARTS = 3;
const CRASH_WINDOW_MS = 180_000;

/**
 * Manages the lifecycle of the AsyncVet stdio LanguageClient, including bounded
 * crash-restart recovery and custom `workspace/executeCommand` requests.
 */
export class AsyncVetLspManager implements vscode.Disposable {
  private client: LanguageClient | undefined;
  private state: ClientRunState = "stopped";
  private stateListener: vscode.Disposable | undefined;
  private stopping = false;
  private inFlightStop: Promise<void> | undefined;
  private crashTimestamps: number[] = [];

  constructor(
    private readonly outputChannel: vscode.OutputChannel,
    private readonly onStateChange?: (state: ClientRunState) => void
  ) {}

  public getState(): ClientRunState {
    return this.state;
  }

  public async start(
    executable: ResolvedExecutable,
    settings: AsyncVetSettings,
    workspaceFolder?: vscode.WorkspaceFolder
  ): Promise<void> {
    if (this.inFlightStop) {
      await this.inFlightStop;
    }
    if (this.client) {
      await this.stop();
    }

    this.stopping = false;
    this.crashTimestamps = [];
    this.setState("starting");

    const args = [
      ...executable.argsPrefix,
      "lsp",
      ...(settings.debugLsp ? ["--debug"] : []),
      ...settings.extraArgs,
    ];

    const serverOptions: ServerOptions = {
      command: executable.command,
      args,
      options: {
        cwd: workspaceFolder?.uri.fsPath,
        env: process.env,
        shell: false,
      },
    };

    const documentSelector = (
      workspaceFolder
        ? [
            {
              scheme: "file",
              language: "python",
              pattern: new vscode.RelativePattern(workspaceFolder, "**/*"),
            },
          ]
        : [{ scheme: "file", language: "python" }]
    ) as unknown as DocumentSelector;

    const clientOptions: LanguageClientOptions = {
      documentSelector,
      workspaceFolder,
      outputChannel: this.outputChannel,
      traceOutputChannel: this.outputChannel,
      initializationOptions: {
        inlayHints: {
          offloaded: settings.inlayHintsOffloaded,
        },
        codeLens: {
          enabled: settings.codeLensEnabled,
        },
        warnUnusedIgnores: settings.warnUnusedIgnores,
      },
      errorHandler: this.createBoundedErrorHandler(),
    };

    const client = new LanguageClient(
      "asyncvet",
      "AsyncVet Language Server",
      serverOptions,
      clientOptions
    );

    this.client = client;
    this.stateListener = client.onDidChangeState((event) => {
      if (this.client !== client) {
        return;
      }
      if (event.newState === State.Starting) {
        this.setState("starting");
      } else if (event.newState === State.Running) {
        this.setState("running");
      } else if (event.newState === State.Stopped) {
        // Preserve terminal "error" state when crash-recovery halts restarts.
        if (this.state !== "error") {
          this.setState("stopped");
        }
      }
    });

    this.outputChannel.appendLine(
      `[client] Starting AsyncVet LSP (${executable.source}): ${executable.command} ${args.join(" ")}`
    );

    try {
      await client.start();
      await client.setTrace(Trace.fromString(settings.traceServer));
      if (this.client === client && !this.stopping) {
        this.setState("running");
      }
    } catch (err) {
      this.outputChannel.appendLine(
        `[client] Failed to start AsyncVet LSP: ${err instanceof Error ? err.stack ?? err.message : String(err)}`
      );
      this.stateListener?.dispose();
      this.stateListener = undefined;
      if (this.client === client) {
        this.client = undefined;
      }
      if (!this.stopping) {
        this.setState("error");
      }
      throw err;
    }
  }

  public async stop(): Promise<void> {
    if (this.inFlightStop) {
      return this.inFlightStop;
    }

    const activeClient = this.client;
    const listener = this.stateListener;
    this.client = undefined;
    this.stateListener = undefined;
    listener?.dispose();

    if (!activeClient) {
      this.setState("stopped");
      return;
    }

    this.stopping = true;
    const stopTask = (async () => {
      try {
        if (activeClient.needsStop()) {
          await activeClient.stop();
        }
      } catch (err) {
        this.outputChannel.appendLine(
          `[client] Error while stopping AsyncVet LSP: ${err instanceof Error ? err.message : String(err)}`
        );
      } finally {
        this.stopping = false;
        this.setState("stopped");
        this.inFlightStop = undefined;
      }
    })();

    this.inFlightStop = stopTask;
    return stopTask;
  }

  public async restart(
    executable: ResolvedExecutable,
    settings: AsyncVetSettings,
    workspaceFolder?: vscode.WorkspaceFolder
  ): Promise<void> {
    await this.stop();
    await this.start(executable, settings, workspaceFolder);
  }

  public async executeBlockingGraph(targetUri?: string): Promise<string> {
    if (!this.client || this.state !== "running") {
      throw new Error("AsyncVet language server is not running.");
    }

    const result = await this.client.sendRequest<unknown>(
      "workspace/executeCommand",
      {
        command: "asyncvet.blockingGraph",
        arguments: targetUri ? [targetUri] : [],
      }
    );

    if (typeof result !== "string") {
      throw new Error(
        `Unexpected response from asyncvet.blockingGraph: expected string, got ${typeof result}.`
      );
    }
    return result;
  }

  public dispose(): void {
    this.stateListener?.dispose();
    this.stateListener = undefined;
    void this.stop().catch(() => {
      // Ignore shutdown errors during synchronous extension disposal.
    });
  }

  private createBoundedErrorHandler(): ErrorHandler {
    return {
      error: (
        _error: Error,
        _message: Message | undefined,
        count: number | undefined
      ): ErrorHandlerResult => {
        if ((count ?? 0) <= MAX_CRASH_RESTARTS) {
          return { action: ErrorAction.Continue };
        }
        return { action: ErrorAction.Shutdown };
      },
      closed: (): CloseHandlerResult => {
        if (this.stopping) {
          return { action: CloseAction.DoNotRestart, handled: true };
        }

        const now = Date.now();
        this.crashTimestamps = this.crashTimestamps.filter(
          (ts) => now - ts <= CRASH_WINDOW_MS
        );

        if (this.crashTimestamps.length < MAX_CRASH_RESTARTS) {
          this.crashTimestamps.push(now);
          this.outputChannel.appendLine(
            `[client] AsyncVet LSP connection closed unexpectedly; restarting (${this.crashTimestamps.length}/${MAX_CRASH_RESTARTS}).`
          );
          return { action: CloseAction.Restart };
        }

        this.outputChannel.appendLine(
          `[client] AsyncVet LSP crashed ${MAX_CRASH_RESTARTS} times within ${CRASH_WINDOW_MS / 1000}s; halting restarts.`
        );
        this.setState("error");
        void vscode.window
          .showErrorMessage(
            "AsyncVet language server crashed repeatedly and has been stopped.",
            "Show Output"
          )
          .then((selection) => {
            if (selection === "Show Output") {
              this.outputChannel.show(true);
            }
          });

        return { action: CloseAction.DoNotRestart, handled: true };
      },
    };
  }

  private setState(next: ClientRunState): void {
    if (this.state === next) {
      return;
    }
    this.state = next;
    this.onStateChange?.(next);
  }
}
