import * as vscode from "vscode";
import { expandWorkspaceVariables } from "./resolver";
import type { AsyncVetSettings } from "./types";

export { expandWorkspaceVariables };

function readBoolean(
  cfg: vscode.WorkspaceConfiguration,
  key: string,
  defaultValue: boolean,
): boolean {
  const value = cfg.get<unknown>(key, defaultValue);
  return typeof value === "boolean" ? value : defaultValue;
}

function parseExtraArgs(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value
    .filter((item): item is string => typeof item === "string")
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
}

function parseTraceServer(value: unknown): AsyncVetSettings["traceServer"] {
  if (value === "messages" || value === "verbose" || value === "off") {
    return value;
  }
  return "off";
}

/**
 * Reads typed AsyncVet settings from VS Code workspace configuration.
 */
export function readAsyncVetSettings(folder?: vscode.WorkspaceFolder): AsyncVetSettings {
  const cfg = vscode.workspace.getConfiguration("asyncvet", folder?.uri);
  const rawExecutablePath = cfg.get<unknown>("executablePath", "");

  return {
    enabled: readBoolean(cfg, "enabled", true),
    executablePath: typeof rawExecutablePath === "string" ? rawExecutablePath.trim() : "",
    useUvxFallback: readBoolean(cfg, "useUvxFallback", true),
    extraArgs: parseExtraArgs(cfg.get<unknown>("extraArgs", [])),
    inlayHintsOffloaded: readBoolean(cfg, "inlayHints.offloaded", true),
    codeLensEnabled: readBoolean(cfg, "codeLens.enabled", false),
    traceServer: parseTraceServer(cfg.get<unknown>("trace.server", "off")),
    debugLsp: readBoolean(cfg, "debugLsp", false),
    autoFixOnSave: readBoolean(cfg, "autoFixOnSave", false),
    warnUnusedIgnores: readBoolean(cfg, "warnUnusedIgnores", false),
  };
}
