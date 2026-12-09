import * as path from "node:path";
import * as vscode from "vscode";
import { runSafeFix } from "./cliRunner";
import { AsyncVetLspManager } from "./client";
import { readAsyncVetSettings } from "./config";
import { registerAsyncVetCommands } from "./commands";
import { BlockingGraphPanel } from "./graphPanel";
import { AsyncVetNotFoundError, resolveAsyncVetExecutable } from "./resolver";
import { AsyncVetStatusBar } from "./statusBar";
import type { ResolvedExecutable } from "./types";

let activeLspManager: AsyncVetLspManager | undefined;

function getPreferredWorkspaceFolder(
  explicitFolder?: vscode.WorkspaceFolder,
): vscode.WorkspaceFolder | undefined {
  if (explicitFolder) {
    return explicitFolder;
  }
  const activeEditor = vscode.window.activeTextEditor;
  if (activeEditor) {
    const folder = vscode.workspace.getWorkspaceFolder(activeEditor.document.uri);
    if (folder) {
      return folder;
    }
  }
  return vscode.workspace.workspaceFolders?.[0];
}

function getActivePythonTargetUri(): string | undefined {
  const editor = vscode.window.activeTextEditor;
  if (!editor) {
    return undefined;
  }
  if (editor.document.languageId === "python" && editor.document.uri.scheme === "file") {
    return editor.document.uri.toString();
  }
  return undefined;
}

/**
 * VS Code extension entrypoint for AsyncVet.
 */
export async function activate(context: vscode.ExtensionContext): Promise<void> {
  const outputChannel = vscode.window.createOutputChannel("AsyncVet");
  const statusBar = new AsyncVetStatusBar();
  const graphPanel = new BlockingGraphPanel();
  const lspManager = new AsyncVetLspManager(outputChannel, (state) => {
    statusBar.setServerState(state);
  });
  activeLspManager = lspManager;

  context.subscriptions.push(outputChannel, statusBar, graphPanel, lspManager);

  const autoFixingPaths = new Set<string>();
  let missingBinaryWarned = false;

  const resolveExec = async (
    folder?: vscode.WorkspaceFolder,
    silent = false,
  ): Promise<ResolvedExecutable | undefined> => {
    const targetFolder = getPreferredWorkspaceFolder(folder);
    const settings = readAsyncVetSettings(targetFolder);
    try {
      const resolved = resolveAsyncVetExecutable({
        executablePath: settings.executablePath,
        useUvxFallback: settings.useUvxFallback,
        workspaceRoot: targetFolder?.uri.fsPath,
      });
      missingBinaryWarned = false;
      return resolved;
    } catch (err: unknown) {
      const message = err instanceof Error ? err.message : String(err);
      outputChannel.appendLine(`[asyncvet] Executable resolution failed: ${message}`);

      const shouldNotify = !silent || (!missingBinaryWarned && err instanceof AsyncVetNotFoundError);
      if (shouldNotify) {
        missingBinaryWarned = true;
        void vscode.window
          .showWarningMessage(message, "Open Settings", "Show Output")
          .then((selection) => {
            if (selection === "Open Settings") {
              void vscode.commands.executeCommand(
                "workbench.action.openSettings",
                "asyncvet.executablePath",
              );
            } else if (selection === "Show Output") {
              outputChannel.show(true);
            }
          });
      }
      return undefined;
    }
  };

  const startOrRestartLsp = async (interactive: boolean): Promise<void> => {
    const folder = getPreferredWorkspaceFolder();
    const settings = readAsyncVetSettings(folder);

    if (!settings.enabled) {
      outputChannel.appendLine("[asyncvet] AsyncVet is disabled (`asyncvet.enabled = false`).");
      await lspManager.stop();
      return;
    }

    const executable = await resolveExec(folder, !interactive);
    if (!executable) {
      await lspManager.stop();
      statusBar.setServerState("error");
      return;
    }

    outputChannel.appendLine(
      `[asyncvet] Starting LSP via ${executable.source}: ${executable.command}` +
        (executable.argsPrefix.length > 0 ? ` ${executable.argsPrefix.join(" ")}` : ""),
    );

    try {
      await lspManager.start(executable, settings, folder);
      statusBar.refreshFromLanguages();
    } catch (err: unknown) {
      const message = err instanceof Error ? err.message : String(err);
      outputChannel.appendLine(`[asyncvet] Failed to start LSP server: ${message}`);
      if (interactive) {
        void vscode.window.showErrorMessage(`AsyncVet: Failed to start LSP server: ${message}`);
      }
    }
  };

  const showBlockingGraph = async (): Promise<void> => {
    const folder = getPreferredWorkspaceFolder();
    const settings = readAsyncVetSettings(folder);
    if (!settings.enabled) {
      void vscode.window.showInformationMessage(
        "AsyncVet is disabled in workspace settings (`asyncvet.enabled = false`).",
      );
      return;
    }

    if (lspManager.getState() !== "running") {
      await startOrRestartLsp(true);
    }
    if (lspManager.getState() !== "running") {
      return;
    }

    const targetUri = getActivePythonTargetUri();
    const label = targetUri
      ? `Blocking Call Graph — ${path.basename(vscode.Uri.parse(targetUri).fsPath)}`
      : "Blocking Call Graph — Workspace";

    const mermaid = await lspManager.executeBlockingGraph(targetUri);
    graphPanel.show(mermaid, label, () => lspManager.executeBlockingGraph(targetUri));
  };

  registerAsyncVetCommands(context, {
    outputChannel,
    resolveExec: (folder) => resolveExec(folder, false),
    restartServer: () => startOrRestartLsp(true),
    showBlockingGraph,
  });

  context.subscriptions.push(
    vscode.workspace.onDidChangeConfiguration((event) => {
      if (!event.affectsConfiguration("asyncvet")) {
        return;
      }
      outputChannel.appendLine("[asyncvet] Configuration changed; reloading language server.");
      void startOrRestartLsp(false);
    }),
    vscode.workspace.onDidSaveTextDocument((document) => {
      if (document.languageId !== "python" || document.uri.scheme !== "file") {
        return;
      }
      const folder = vscode.workspace.getWorkspaceFolder(document.uri);
      const settings = readAsyncVetSettings(folder);
      if (!settings.enabled || !settings.autoFixOnSave) {
        return;
      }

      const filePath = document.uri.fsPath;
      if (autoFixingPaths.has(filePath)) {
        return;
      }
      autoFixingPaths.add(filePath);

      void (async () => {
        try {
          const executable = await resolveExec(folder, true);
          if (!executable) {
            return;
          }
          const result = await runSafeFix(executable, filePath, folder?.uri.fsPath);
          if (result.total_applied > 0) {
            outputChannel.appendLine(
              `[asyncvet] autoFixOnSave applied ${result.total_applied} safe fix(es) to ${filePath}.`,
            );
          }
        } catch (err: unknown) {
          const message = err instanceof Error ? err.message : String(err);
          outputChannel.appendLine(`[asyncvet] autoFixOnSave failed on ${filePath}: ${message}`);
        } finally {
          autoFixingPaths.delete(filePath);
        }
      })();
    }),
  );

  await startOrRestartLsp(false);
}

/**
 * VS Code extension deactivation hook.
 */
export async function deactivate(): Promise<void> {
  const manager = activeLspManager;
  activeLspManager = undefined;
  if (manager) {
    await manager.stop();
  }
}
