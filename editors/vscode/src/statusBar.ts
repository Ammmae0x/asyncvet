import type * as vscode from "vscode";

export type StatusBarServerState = "stopped" | "starting" | "running" | "error";

export interface DiagnosticCounts {
  errors: number;
  warnings: number;
  infos: number;
  total: number;
}

export interface DiagnosticLike {
  source?: string;
  severity: number;
}

export interface StatusBarPresentation {
  text: string;
  tooltip: string;
  background: "none" | "warning" | "error";
}

function getVscodeModule(): typeof import("vscode") {
  // Lazy-loaded so pure helpers in this module can be imported in Node unit tests.
  // eslint-disable-next-line @typescript-eslint/no-require-imports
  return require("vscode") as typeof import("vscode");
}

/**
 * Count diagnostics emitted specifically by `asyncvet` across all open documents.
 * Matches `vscode.DiagnosticSeverity` numeric values: Error=0, Warning=1, Information/Hint>=2.
 */
export function countAsyncVetDiagnostics(
  entries: ReadonlyArray<readonly [unknown, ReadonlyArray<DiagnosticLike>]>,
): DiagnosticCounts {
  let errors = 0;
  let warnings = 0;
  let infos = 0;

  for (const [, diagnostics] of entries) {
    for (const diag of diagnostics) {
      if (diag.source !== "asyncvet") {
        continue;
      }
      if (diag.severity === 0) {
        errors += 1;
      } else if (diag.severity === 1) {
        warnings += 1;
      } else if (diag.severity >= 2) {
        infos += 1;
      }
    }
  }

  return {
    errors,
    warnings,
    infos,
    total: errors + warnings + infos,
  };
}

/** Compute status bar label, tooltip, and severity background from diagnostic counts and LSP state. */
export function formatStatusBar(
  counts: DiagnosticCounts,
  serverState: StatusBarServerState,
): StatusBarPresentation {
  if (serverState === "starting") {
    return {
      text: "$(sync~spin) AsyncVet",
      tooltip: "AsyncVet language server is starting...",
      background: "none",
    };
  }

  if (serverState === "error") {
    return {
      text: "$(error) AsyncVet",
      tooltip: "AsyncVet language server encountered an error. Click for actions.",
      background: "error",
    };
  }

  if (serverState === "stopped") {
    return {
      text: "$(circle-slash) AsyncVet",
      tooltip: "AsyncVet language server is stopped. Click for actions.",
      background: "none",
    };
  }

  if (counts.total === 0) {
    return {
      text: "$(check) AsyncVet",
      tooltip: "AsyncVet: 0 issues detected. Click for actions.",
      background: "none",
    };
  }

  const parts: string[] = [];
  if (counts.errors > 0) {
    parts.push(`${counts.errors}E`);
  }
  if (counts.warnings > 0) {
    parts.push(`${counts.warnings}W`);
  }
  if (counts.infos > 0) {
    parts.push(`${counts.infos}I`);
  }

  const summary = parts.join(" ");
  const tooltip =
    `AsyncVet: ${counts.errors} error(s), ${counts.warnings} warning(s), ` +
    `${counts.infos} info(s). Click for actions.`;

  if (counts.errors > 0) {
    return {
      text: `$(error) AsyncVet: ${summary}`,
      tooltip,
      background: "error",
    };
  }

  if (counts.warnings > 0) {
    return {
      text: `$(warning) AsyncVet: ${summary}`,
      tooltip,
      background: "warning",
    };
  }

  return {
    text: `$(info) AsyncVet: ${summary}`,
    tooltip,
    background: "none",
  };
}

/** Status bar item tracking AsyncVet LSP state and active `asyncvet` diagnostic counts. */
export class AsyncVetStatusBar implements vscode.Disposable {
  private readonly item: vscode.StatusBarItem;
  private readonly disposables: vscode.Disposable[] = [];
  private serverState: StatusBarServerState = "stopped";
  private counts: DiagnosticCounts = { errors: 0, warnings: 0, infos: 0, total: 0 };

  constructor() {
    const vscodeApi = getVscodeModule();
    this.item = vscodeApi.window.createStatusBarItem(
      vscodeApi.StatusBarAlignment.Left,
      100,
    );
    this.item.name = "AsyncVet";
    this.item.command = "asyncvet.showQuickActions";

    this.disposables.push(
      vscodeApi.languages.onDidChangeDiagnostics(() => {
        this.refreshFromLanguages();
      }),
    );

    this.refreshFromLanguages();
    this.item.show();
  }

  setServerState(state: StatusBarServerState): void {
    this.serverState = state;
    this.render();
  }

  refreshFromLanguages(): void {
    const vscodeApi = getVscodeModule();
    this.counts = countAsyncVetDiagnostics(vscodeApi.languages.getDiagnostics());
    this.render();
  }

  updateCounts(counts: DiagnosticCounts): void {
    this.counts = counts;
    this.render();
  }

  private render(): void {
    const vscodeApi = getVscodeModule();
    const view = formatStatusBar(this.counts, this.serverState);
    this.item.text = view.text;
    this.item.tooltip = view.tooltip;

    if (view.background === "error") {
      this.item.backgroundColor = new vscodeApi.ThemeColor("statusBarItem.errorBackground");
    } else if (view.background === "warning") {
      this.item.backgroundColor = new vscodeApi.ThemeColor("statusBarItem.warningBackground");
    } else {
      this.item.backgroundColor = undefined;
    }
  }

  dispose(): void {
    this.item.dispose();
    for (const disposable of this.disposables) {
      disposable.dispose();
    }
    this.disposables.length = 0;
  }
}
