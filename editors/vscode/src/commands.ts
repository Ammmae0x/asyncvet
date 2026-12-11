import * as path from "node:path";
import * as vscode from "vscode";
import {
  CliExecutionError,
  extractRuleIdsFromText,
  formatAuditMarkdown,
  formatDoctorReport,
  formatExplainMarkdown,
  formatSuppressionAuditReport,
  runAudit,
  runCreateBaseline,
  runDoctor,
  runExplain,
  runExportHtmlReport,
  runSafeFix,
  runSuppressionsAudit,
  validateRuleId,
} from "./cliRunner";
import type { ResolvedExecutable } from "./types";

export interface CommandDeps {
  outputChannel: vscode.OutputChannel;
  resolveExec: (folder?: vscode.WorkspaceFolder) => Promise<ResolvedExecutable | undefined>;
  restartServer: () => Promise<void>;
  showBlockingGraph: () => Promise<void>;
}

interface BuiltinRuleChoice {
  id: string;
  name: string;
}

const BUILTIN_RULES: readonly BuiltinRuleChoice[] = [
  { id: "AV001", name: "direct-blocking-call" },
  { id: "AV002", name: "transitive-blocking-call" },
  { id: "AV003", name: "sync-lock-in-async" },
  { id: "AV004", name: "nested-event-loop-run" },
  { id: "AV005", name: "dangling-background-task" },
  { id: "AV006", name: "unbounded-concurrency-gather" },
  { id: "AV007", name: "cancelled-error-swallowed" },
  { id: "AV008", name: "recursive-async-retry" },
  { id: "AV009", name: "return-in-async-finally" },
  { id: "AV010", name: "yield-in-async-cancel-or-finally" },
  { id: "AV011", name: "unawaited-coroutine-call" },
  { id: "AV012", name: "blocking-iterator-in-async" },
  { id: "AV013", name: "sync-lock-held-across-await" },
  { id: "AV014", name: "unbounded-task-loop-fanout" },
  { id: "AV015", name: "unawaited-coroutine" },
  { id: "AV016", name: "async-loop-without-yield" },
  { id: "AV017", name: "unclosed-async-resource" },
  { id: "AV018", name: "shared-state-race-across-await" },
  { id: "AV019", name: "unclosed-async-generator" },
  { id: "AV020", name: "fire-and-forget-task" },
  { id: "AV021", name: "sync-context-manager-in-async" },
  { id: "AV022", name: "async-lock-reentrant-deadlock" },
  { id: "AV023", name: "unbounded-concurrency-gather" },
  { id: "AV024", name: "async-lock-order-inversion" },
  { id: "AV025", name: "cancelled-task-not-awaited" },
  { id: "AV026", name: "asyncio-run-in-async" },
  { id: "AV027", name: "busy-wait-sleep-zero-loop" },
  { id: "AV028", name: "shield-raw-coroutine" },
  { id: "AV029", name: "swallowed-cancelled-error" },
  { id: "AV030", name: "shared-global-mutation-across-await" },
  { id: "AV031", name: "unbounded-async-queue" },
];

const CUSTOM_RULE_SENTINEL = "__custom__";

function getActiveWorkspaceFolder(): vscode.WorkspaceFolder | undefined {
  const editor = vscode.window.activeTextEditor;
  if (editor) {
    const folder = vscode.workspace.getWorkspaceFolder(editor.document.uri);
    if (folder) {
      return folder;
    }
  }
  return vscode.workspace.workspaceFolders?.[0];
}

function formatErrorMessage(err: unknown): string {
  if (err instanceof CliExecutionError) {
    return err.message;
  }
  if (err instanceof Error) {
    return err.message;
  }
  return String(err);
}

function logAndShowError(outputChannel: vscode.OutputChannel, contextLabel: string, err: unknown): void {
  const message = formatErrorMessage(err);
  outputChannel.appendLine(`[asyncvet] ${contextLabel}: ${message}`);
  void vscode.window.showErrorMessage(`AsyncVet ${contextLabel}: ${message}`);
}

function collectCursorRuleIds(editor: vscode.TextEditor | undefined): string[] {
  if (!editor) {
    return [];
  }
  const cursorLine = editor.selection.active.line;
  const diagnostics = vscode.languages.getDiagnostics(editor.document.uri);
  const found = new Set<string>();

  const prioritized = [
    ...diagnostics.filter((d) => d.source === "asyncvet"),
    ...diagnostics.filter((d) => d.source !== "asyncvet"),
  ];

  for (const diag of prioritized) {
    if (diag.range.start.line > cursorLine || diag.range.end.line < cursorLine) {
      continue;
    }
    const rawCode =
      typeof diag.code === "object" && diag.code !== null && "value" in diag.code
        ? String(diag.code.value)
        : diag.code !== undefined
          ? String(diag.code)
          : "";
    for (const id of extractRuleIdsFromText(`${rawCode} ${diag.message}`)) {
      found.add(id);
    }
  }

  return Array.from(found);
}

async function promptForRuleId(editor: vscode.TextEditor | undefined): Promise<string | undefined> {
  const cursorRuleIds = collectCursorRuleIds(editor);
  if (cursorRuleIds.length === 1) {
    return cursorRuleIds[0];
  }

  interface RulePickItem extends vscode.QuickPickItem {
    ruleId: string;
  }

  const items: RulePickItem[] = [];
  const seen = new Set<string>();

  for (const id of cursorRuleIds) {
    seen.add(id);
    const meta = BUILTIN_RULES.find((r) => r.id === id);
    items.push({
      label: id,
      description: meta ? `${meta.name} (on cursor line)` : "Detected on cursor line",
      ruleId: id,
    });
  }

  for (const rule of BUILTIN_RULES) {
    if (seen.has(rule.id)) {
      continue;
    }
    items.push({
      label: rule.id,
      description: rule.name,
      ruleId: rule.id,
    });
  }

  items.push({
    label: "$(edit) Enter custom rule ID...",
    description: "Specify a rule ID such as AV001",
    ruleId: CUSTOM_RULE_SENTINEL,
  });

  const picked = await vscode.window.showQuickPick(items, {
    placeHolder:
      cursorRuleIds.length > 1
        ? "Multiple rules on cursor line — select one to explain"
        : "Select an AsyncVet rule to explain",
  });

  if (!picked) {
    return undefined;
  }

  if (picked.ruleId === CUSTOM_RULE_SENTINEL) {
    const raw = await vscode.window.showInputBox({
      prompt: "Enter an AsyncVet rule ID (e.g. AV001, AV018)",
      placeHolder: "AV018",
      validateInput: (value) => {
        try {
          validateRuleId(value);
          return undefined;
        } catch (err) {
          return formatErrorMessage(err);
        }
      },
    });
    if (!raw) {
      return undefined;
    }
    return validateRuleId(raw);
  }

  return validateRuleId(picked.ruleId);
}

async function handleExplainRule(deps: CommandDeps): Promise<void> {
  const ruleId = await promptForRuleId(vscode.window.activeTextEditor);
  if (!ruleId) {
    return;
  }

  const folder = getActiveWorkspaceFolder();
  const executable = await deps.resolveExec(folder);
  if (!executable) {
    deps.outputChannel.appendLine("[asyncvet] Cannot explain rule: executable not resolved.");
    return;
  }

  const payload = await runExplain(executable, ruleId, folder?.uri.fsPath);
  const markdown = formatExplainMarkdown(payload);
  const doc = await vscode.workspace.openTextDocument({
    content: markdown,
    language: "markdown",
  });
  await vscode.window.showTextDocument(doc, {
    preview: true,
    preserveFocus: false,
  });
}

async function handleRunDoctor(deps: CommandDeps): Promise<void> {
  const folder = getActiveWorkspaceFolder();
  const executable = await deps.resolveExec(folder);
  if (!executable) {
    deps.outputChannel.appendLine("[asyncvet] Cannot run doctor: executable not resolved.");
    return;
  }

  const report = await runDoctor(executable, folder?.uri.fsPath);
  const formatted = formatDoctorReport(report);
  deps.outputChannel.appendLine("");
  deps.outputChannel.appendLine(formatted);
  deps.outputChannel.show(true);

  if (report.config_valid) {
    void vscode.window.showInformationMessage(
      `AsyncVet Doctor: v${report.asyncvet_version} — ` +
        `${report.rules.enabled}/${report.rules.total} rules enabled, ` +
        `pytest11 ${report.pytest11_plugin.registered ? "active" : "not registered"}.`,
    );
  } else {
    void vscode.window.showWarningMessage(
      `AsyncVet Doctor: invalid configuration (${report.config_error ?? "see Output"}).`,
    );
  }
}

async function handleSafeFixCurrentFile(deps: CommandDeps): Promise<void> {
  const editor = vscode.window.activeTextEditor;
  if (!editor || editor.document.languageId !== "python" || editor.document.uri.scheme !== "file") {
    void vscode.window.showInformationMessage(
      "Open a saved Python file to apply AsyncVet safe auto-fixes.",
    );
    return;
  }

  if (editor.document.isDirty) {
    const choice = await vscode.window.showInformationMessage(
      "Save changes to this Python file before running AsyncVet safe fixes?",
      "Save & Fix",
      "Cancel",
    );
    if (choice !== "Save & Fix") {
      return;
    }
    const saved = await editor.document.save();
    if (!saved) {
      return;
    }
  }

  const filePath = editor.document.uri.fsPath;
  const folder = vscode.workspace.getWorkspaceFolder(editor.document.uri);
  const cwd = folder?.uri.fsPath ?? path.dirname(filePath);
  const executable = await deps.resolveExec(folder);
  if (!executable) {
    deps.outputChannel.appendLine("[asyncvet] Cannot apply safe fixes: executable not resolved.");
    return;
  }

  const report = await runSafeFix(executable, filePath, cwd);
  const remaining =
    typeof report.remaining_diagnostics === "number"
      ? ` (${report.remaining_diagnostics} remaining)`
      : "";

  if (report.total_applied > 0) {
    void vscode.window.showInformationMessage(
      `AsyncVet applied ${report.total_applied} safe fix(es)${remaining}.`,
    );
  } else if (report.total_skipped_conflicts > 0) {
    void vscode.window.showWarningMessage(
      `AsyncVet applied 0 fixes (${report.total_skipped_conflicts} skipped due to overlapping edits)${remaining}.`,
    );
  } else {
    void vscode.window.showInformationMessage(
      `AsyncVet: no safe auto-fixes applicable to this file${remaining}.`,
    );
  }
}

async function handleRunAudit(deps: CommandDeps): Promise<void> {
  const folder = getActiveWorkspaceFolder();
  const targetDir = folder?.uri.fsPath;
  if (!targetDir) {
    void vscode.window.showInformationMessage("Open a workspace folder to run AsyncVet Audit.");
    return;
  }
  const executable = await deps.resolveExec(folder);
  if (!executable) {
    return;
  }
  const payload = await runAudit(executable, targetDir, targetDir);
  const doc = await vscode.workspace.openTextDocument({
    content: formatAuditMarkdown(payload),
    language: "markdown",
  });
  await vscode.window.showTextDocument(doc, { preview: true });
  void vscode.window.showInformationMessage(
    `AsyncVet Architecture Score: ${payload.score}/100 (Grade ${payload.grade}).`,
  );
}

async function handleAuditSuppressions(deps: CommandDeps): Promise<void> {
  const folder = getActiveWorkspaceFolder();
  const targetDir = folder?.uri.fsPath;
  if (!targetDir) {
    void vscode.window.showInformationMessage(
      "Open a workspace folder to audit inline suppressions.",
    );
    return;
  }
  const executable = await deps.resolveExec(folder);
  if (!executable) {
    return;
  }
  const payload = await runSuppressionsAudit(executable, targetDir, targetDir);
  deps.outputChannel.appendLine("");
  deps.outputChannel.appendLine(formatSuppressionAuditReport(payload));
  deps.outputChannel.show(true);
  void vscode.window.showInformationMessage(
    `AsyncVet Suppressions: ${payload.total} total (${payload.unused} unused, ${payload.unexplained} unexplained).`,
  );
}

async function handleExportHtmlReport(deps: CommandDeps): Promise<void> {
  const folder = getActiveWorkspaceFolder();
  const targetDir = folder?.uri.fsPath;
  if (!targetDir) {
    void vscode.window.showInformationMessage(
      "Open a workspace folder to export an AsyncVet HTML report.",
    );
    return;
  }
  const executable = await deps.resolveExec(folder);
  if (!executable) {
    return;
  }
  const outputPath = path.join(targetDir, "asyncvet-report.html");
  await runExportHtmlReport(executable, targetDir, outputPath, targetDir);
  const openChoice = "Open in Browser";
  void vscode.env.openExternal(vscode.Uri.file(outputPath));
  const picked = await vscode.window.showInformationMessage(
    `AsyncVet HTML dashboard exported to ${outputPath}.`,
    openChoice,
  );
  if (picked === openChoice) {
    await vscode.env.openExternal(vscode.Uri.file(outputPath));
  }
}

async function handleCreateBaseline(deps: CommandDeps): Promise<void> {
  const folder = getActiveWorkspaceFolder();
  const targetDir = folder?.uri.fsPath;
  if (!targetDir) {
    void vscode.window.showInformationMessage(
      "Open a workspace folder to create an AsyncVet baseline file.",
    );
    return;
  }
  const executable = await deps.resolveExec(folder);
  if (!executable) {
    return;
  }
  const outputPath = path.join(targetDir, ".asyncvet-baseline.json");
  const result = await runCreateBaseline(executable, targetDir, outputPath, targetDir);
  deps.outputChannel.appendLine(`[asyncvet] ${result.summary}`);
  const picked = await vscode.window.showInformationMessage(
    result.summary,
    "Open Baseline File",
  );
  if (picked === "Open Baseline File") {
    const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(outputPath));
    await vscode.window.showTextDocument(doc, { preview: true });
  }
}

async function handleShowQuickActions(): Promise<void> {
  interface ActionItem extends vscode.QuickPickItem {
    commandId: string;
  }

  const actions: ActionItem[] = [
    {
      label: "$(type-hierarchy) Show Blocking Call Graph",
      description: "Inspect inter-procedural blocking chains",
      commandId: "asyncvet.showBlockingGraph",
    },
    {
      label: "$(book) Explain Rule",
      description: "Show rule documentation & examples",
      commandId: "asyncvet.explainRule",
    },
    {
      label: "$(wrench) Apply Safe Fixes to Current File",
      description: "Run semantics-safe auto-fixes only",
      commandId: "asyncvet.safeFixCurrentFile",
    },
    {
      label: "$(checklist) Run Architecture Audit Scorecard",
      description: "Score async readiness, refactor ROI, and module risk",
      commandId: "asyncvet.runAudit",
    },
    {
      label: "$(comment-discussion) Audit Inline Suppressions",
      description: "Report unused or unexplained asyncvet: ignore comments",
      commandId: "asyncvet.auditSuppressions",
    },
    {
      label: "$(globe) Export Interactive HTML Report",
      description: "Generate self-contained HTML dashboard and open it",
      commandId: "asyncvet.exportHtmlReport",
    },
    {
      label: "$(shield) Create / Update Baseline File",
      description: "Write line-resilient .asyncvet-baseline.json ratchet",
      commandId: "asyncvet.createBaseline",
    },
    {
      label: "$(pulse) Run Doctor (Environment Check)",
      description: "Verify asyncvet version, config, rules & pytest11 plugin",
      commandId: "asyncvet.runDoctor",
    },
    {
      label: "$(debug-restart) Restart Language Server",
      description: "Restart the AsyncVet LSP server",
      commandId: "asyncvet.restartServer",
    },
    {
      label: "$(output) Show Output",
      description: "Open the AsyncVet output channel",
      commandId: "asyncvet.showOutput",
    },
  ];

  const picked = await vscode.window.showQuickPick(actions, {
    placeHolder: "AsyncVet Actions",
  });
  if (picked) {
    await vscode.commands.executeCommand(picked.commandId);
  }
}

/** Register all AsyncVet VS Code commands and status bar quick actions. */
export function registerAsyncVetCommands(
  context: vscode.ExtensionContext,
  deps: CommandDeps,
): void {
  const register = (id: string, label: string, handler: () => Promise<void> | void): void => {
    context.subscriptions.push(
      vscode.commands.registerCommand(id, async () => {
        try {
          await handler();
        } catch (err) {
          logAndShowError(deps.outputChannel, label, err);
        }
      }),
    );
  };

  register("asyncvet.restartServer", "Restart Language Server", () => deps.restartServer());
  register("asyncvet.showBlockingGraph", "Show Blocking Call Graph", () =>
    deps.showBlockingGraph(),
  );
  register("asyncvet.explainRule", "Explain Rule", () => handleExplainRule(deps));
  register("asyncvet.runDoctor", "Run Doctor", () => handleRunDoctor(deps));
  register("asyncvet.safeFixCurrentFile", "Safe Fix Current File", () =>
    handleSafeFixCurrentFile(deps),
  );
  register("asyncvet.runAudit", "Run Architecture Audit Scorecard", () => handleRunAudit(deps));
  register("asyncvet.auditSuppressions", "Audit Inline Suppressions", () =>
    handleAuditSuppressions(deps),
  );
  register("asyncvet.exportHtmlReport", "Export Interactive HTML Report", () =>
    handleExportHtmlReport(deps),
  );
  register("asyncvet.createBaseline", "Create / Update Baseline File", () =>
    handleCreateBaseline(deps),
  );
  register("asyncvet.showOutput", "Show Output", () => {
    deps.outputChannel.show(true);
  });
  register("asyncvet.showQuickActions", "Quick Actions", () => handleShowQuickActions());
}
