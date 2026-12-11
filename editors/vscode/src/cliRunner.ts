import { execFile } from "node:child_process";
import * as fs from "node:fs";
import type {
  AuditPayload,
  DoctorPayload,
  ExplainPayload,
  FixReportPayload,
  ResolvedExecutable,
  SuppressionAuditPayload,
} from "./types";

const RULE_ID_PATTERN = /^AV\d{3}$/;
const RULE_ID_GLOBAL_PATTERN = /\bAV\d{3}\b/gi;
const DEFAULT_TIMEOUT_MS = 20_000;
const DEFAULT_MAX_BUFFER_BYTES = 4 * 1024 * 1024;

export interface CliExecutionErrorDetails {
  exitCode?: number | string | null;
  stderr?: string;
  stdout?: string;
}

/** Error raised when rule validation, CLI invocation, or JSON parsing fails. */
export class CliExecutionError extends Error {
  readonly exitCode?: number | string | null;
  readonly stderr?: string;
  readonly stdout?: string;

  constructor(message: string, details?: CliExecutionErrorDetails) {
    super(message);
    this.name = "CliExecutionError";
    this.exitCode = details?.exitCode;
    this.stderr = details?.stderr;
    this.stdout = details?.stdout;
  }
}

/**
 * Validate and normalize an AsyncVet rule ID (`AV001`..`AV999`).
 * Rejects flags, whitespace-only values, and arbitrary strings before spawning CLI.
 */
export function validateRuleId(ruleId: string): string {
  if (typeof ruleId !== "string") {
    throw new CliExecutionError("Rule ID must be a string.");
  }
  const normalized = ruleId.trim().toUpperCase();
  if (!RULE_ID_PATTERN.test(normalized)) {
    throw new CliExecutionError(
      `Invalid rule ID "${ruleId}". Expected format AV followed by 3 digits (e.g. AV001).`,
    );
  }
  return normalized;
}

function parseJsonStdout<T>(stdout: string, stderr: string, exitCode: number | string | null): T {
  const trimmed = stdout.trim();
  if (!trimmed) {
    throw new CliExecutionError("AsyncVet CLI returned empty stdout.", {
      exitCode,
      stderr,
      stdout,
    });
  }
  try {
    return JSON.parse(trimmed) as T;
  } catch (err) {
    const reason = err instanceof Error ? err.message : String(err);
    throw new CliExecutionError(`Failed to parse AsyncVet JSON output: ${reason}`, {
      exitCode,
      stderr,
      stdout,
    });
  }
}

/**
 * Execute an `asyncvet` CLI subcommand with `shell: false` and parse JSON stdout.
 * Exit code `1` is accepted when valid JSON is printed (e.g., `asyncvet doctor` with invalid config).
 */
export async function runAsyncVetJson<T>(
  executable: ResolvedExecutable,
  subcommandArgs: string[],
  options?: { cwd?: string; timeoutMs?: number },
): Promise<T> {
  const args = [...executable.argsPrefix, ...subcommandArgs];
  const timeoutMs = options?.timeoutMs ?? DEFAULT_TIMEOUT_MS;

  return new Promise<T>((resolve, reject) => {
    execFile(
      executable.command,
      args,
      {
        cwd: options?.cwd,
        shell: false,
        timeout: timeoutMs,
        maxBuffer: DEFAULT_MAX_BUFFER_BYTES,
        windowsHide: true,
        encoding: "utf8",
      },
      (error, stdout, stderr) => {
        const outText = typeof stdout === "string" ? stdout : String(stdout ?? "");
        const errText = typeof stderr === "string" ? stderr : String(stderr ?? "");

        if (!error) {
          try {
            resolve(parseJsonStdout<T>(outText, errText, 0));
          } catch (parseErr) {
            reject(parseErr);
          }
          return;
        }

        const exitCode = error.code ?? null;
        if (error.killed || error.signal === "SIGTERM" || exitCode === "ETIMEDOUT") {
          reject(
            new CliExecutionError(`AsyncVet CLI timed out after ${timeoutMs}ms.`, {
              exitCode,
              stderr: errText,
              stdout: outText,
            }),
          );
          return;
        }

        // `asyncvet doctor --json` exits with 1 when config_valid is false while still writing JSON.
        if (typeof exitCode === "number" && (exitCode === 0 || exitCode === 1) && outText.trim()) {
          try {
            resolve(parseJsonStdout<T>(outText, errText, exitCode));
            return;
          } catch {
            // Fall through to report the non-zero execution error with stderr context.
          }
        }

        const detail = errText.trim() || error.message;
        reject(
          new CliExecutionError(
            `AsyncVet CLI exited with code ${String(exitCode)}: ${detail}`,
            {
              exitCode,
              stderr: errText,
              stdout: outText,
            },
          ),
        );
      },
    );
  });
}

/** Run `asyncvet explain --json <ruleId>` after strict rule ID validation. */
export function runExplain(
  executable: ResolvedExecutable,
  ruleId: string,
  cwd?: string,
): Promise<ExplainPayload> {
  const normalized = validateRuleId(ruleId);
  return runAsyncVetJson<ExplainPayload>(executable, ["explain", "--json", normalized], { cwd });
}

/** Run `asyncvet doctor --json` for environment and configuration diagnostics. */
export function runDoctor(
  executable: ResolvedExecutable,
  cwd?: string,
): Promise<DoctorPayload> {
  return runAsyncVetJson<DoctorPayload>(executable, ["doctor", "--json"], { cwd });
}

/** Run `asyncvet fix --json <filePath>` applying strictly semantics-safe fixes only. */
export function runSafeFix(
  executable: ResolvedExecutable,
  filePath: string,
  cwd?: string,
): Promise<FixReportPayload> {
  if (typeof filePath !== "string" || !filePath.trim()) {
    throw new CliExecutionError("Target file path must be non-empty.");
  }
  return runAsyncVetJson<FixReportPayload>(executable, ["fix", "--json", filePath], { cwd });
}

/** Run `asyncvet audit --json <targetPath>` for architecture scorecard & ROI metrics. */
export function runAudit(
  executable: ResolvedExecutable,
  targetPath: string,
  cwd?: string,
): Promise<AuditPayload> {
  if (typeof targetPath !== "string" || !targetPath.trim()) {
    throw new CliExecutionError("Target path must be non-empty.");
  }
  return runAsyncVetJson<AuditPayload>(executable, ["audit", targetPath, "--json"], { cwd });
}

/** Run `asyncvet suppressions --json <targetPath>` to audit inline ignore comments. */
export function runSuppressionsAudit(
  executable: ResolvedExecutable,
  targetPath: string,
  cwd?: string,
): Promise<SuppressionAuditPayload> {
  if (typeof targetPath !== "string" || !targetPath.trim()) {
    throw new CliExecutionError("Target path must be non-empty.");
  }
  return runAsyncVetJson<SuppressionAuditPayload>(
    executable,
    ["suppressions", targetPath, "--json"],
    { cwd },
  );
}

async function runCliCommand(
  executable: ResolvedExecutable,
  subcommandArgs: string[],
  options: { cwd?: string; allowedExitCodes: number[]; timeoutMs?: number },
): Promise<{ stdout: string; stderr: string; exitCode: number }> {
  const args = [...executable.argsPrefix, ...subcommandArgs];
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;

  return new Promise((resolve, reject) => {
    execFile(
      executable.command,
      args,
      {
        cwd: options.cwd,
        shell: false,
        timeout: timeoutMs,
        maxBuffer: DEFAULT_MAX_BUFFER_BYTES,
        windowsHide: true,
        encoding: "utf8",
      },
      (error, stdout, stderr) => {
        const outText = typeof stdout === "string" ? stdout : String(stdout ?? "");
        const errText = typeof stderr === "string" ? stderr : String(stderr ?? "");
        if (!error) {
          resolve({ stdout: outText, stderr: errText, exitCode: 0 });
          return;
        }
        const exitCode = typeof error.code === "number" ? error.code : null;
        if (error.killed || error.signal === "SIGTERM" || error.code === "ETIMEDOUT") {
          reject(
            new CliExecutionError(`AsyncVet CLI timed out after ${timeoutMs}ms.`, {
              exitCode: error.code ?? null,
              stderr: errText,
              stdout: outText,
            }),
          );
          return;
        }
        if (exitCode !== null && options.allowedExitCodes.includes(exitCode)) {
          resolve({ stdout: outText, stderr: errText, exitCode });
          return;
        }
        const detail = errText.trim() || error.message;
        reject(
          new CliExecutionError(
            `AsyncVet CLI exited with code ${String(error.code ?? null)}: ${detail}`,
            { exitCode: error.code ?? null, stderr: errText, stdout: outText },
          ),
        );
      },
    );
  });
}

/** Run `asyncvet check <targetPath> --format html --output <outputPath>`. */
export async function runExportHtmlReport(
  executable: ResolvedExecutable,
  targetPath: string,
  outputPath: string,
  cwd?: string,
): Promise<string> {
  if (!targetPath.trim() || !outputPath.trim()) {
    throw new CliExecutionError("Target path and output path must be non-empty.");
  }
  await runCliCommand(
    executable,
    ["check", targetPath, "--format", "html", "--output", outputPath],
    { cwd, allowedExitCodes: [0, 1] },
  );
  if (!fs.existsSync(outputPath)) {
    throw new CliExecutionError(`Expected HTML report at ${outputPath}, but file was not created.`);
  }
  return outputPath;
}

/** Run `asyncvet baseline create <targetPath> --output <outputPath>`. */
export async function runCreateBaseline(
  executable: ResolvedExecutable,
  targetPath: string,
  outputPath: string,
  cwd?: string,
): Promise<{ outputPath: string; summary: string }> {
  if (!targetPath.trim() || !outputPath.trim()) {
    throw new CliExecutionError("Target path and output path must be non-empty.");
  }
  const result = await runCliCommand(
    executable,
    ["baseline", "create", targetPath, "--output", outputPath],
    { cwd, allowedExitCodes: [0] },
  );
  if (!fs.existsSync(outputPath)) {
    throw new CliExecutionError(`Expected baseline file at ${outputPath}, but file was not created.`);
  }
  return {
    outputPath,
    summary: result.stdout.trim() || `Updated baseline file at ${outputPath}.`,
  };
}

/** Format an `ExplainPayload` into a readable Markdown rule card. */
export function formatExplainMarkdown(payload: ExplainPayload): string {
  const lines = [
    `# ${payload.id}: ${payload.name}`,
    "",
    `- **Severity:** \`${payload.severity}\``,
    `- **Category:** \`${payload.category}\``,
    "",
    `> ${payload.summary}`,
    "",
    "## Why It Matters",
    "",
    payload.explanation,
    "",
    "## Bad",
    "",
    "```python",
    payload.bad_example,
    "```",
    "",
    "## Good",
    "",
    "```python",
    payload.good_example,
    "```",
    "",
    "## Suppression",
    "",
    "```python",
    payload.suppression,
    "```",
    "",
  ];
  return lines.join("\n");
}

/** Format a `DoctorPayload` into a structured diagnostic text report for the output channel. */
export function formatDoctorReport(payload: DoctorPayload): string {
  const configStatus = payload.config_valid
    ? "valid"
    : `INVALID (${payload.config_error ?? "unknown configuration error"})`;
  const configLabel = payload.config_file ?? "none (using built-in defaults)";
  const pluginLabel = payload.pytest11_plugin.registered
    ? `active (${payload.pytest11_plugin.value ?? "registered"})`
    : "not registered";
  const cacheStatus = payload.cache_dir.exists
    ? `${payload.cache_dir.entries} cached file(s)`
    : "directory not created yet";

  const lines = [
    "AsyncVet Doctor Report",
    "======================",
    `asyncvet version : ${payload.asyncvet_version}`,
    `python version   : ${payload.python_version} (${payload.platform})`,
    `config file      : ${configLabel} [${configStatus}]`,
    `built-in rules   : ${payload.rules.enabled}/${payload.rules.total} enabled`,
  ];

  if (payload.rules.disabled.length > 0) {
    lines.push(`disabled rules   : ${payload.rules.disabled.join(", ")}`);
  }

  lines.push(`pytest11 plugin  : ${pluginLabel}`);
  lines.push(`cache dir        : ${payload.cache_dir.path} (${cacheStatus})`);

  if (payload.hints.length > 0) {
    lines.push("hints:");
    for (const hint of payload.hints) {
      lines.push(`  - ${hint}`);
    }
  }

  return lines.join("\n");
}

/** Format an `AuditPayload` into a Markdown architecture scorecard. */
export function formatAuditMarkdown(payload: AuditPayload): string {
  const lines = [
    "# AsyncVet Architecture Audit Scorecard",
    "",
    `- **Readiness Score:** \`${payload.score}/100\` (**Grade ${payload.grade}**)`,
    `- **Files Scanned:** ${payload.files_scanned}`,
    `- **Functions Indexed:** ${payload.functions_indexed} (${payload.async_functions} async)`,
    `- **Diagnostics:** ${payload.total_diagnostics} (${payload.errors} errors, ${payload.warnings} warnings)`,
    `- **Inline Suppressions:** ${payload.suppressions}`,
    "",
  ];

  if (payload.recommendations.length > 0) {
    lines.push("## Top Refactor ROI Hotspots", "");
    lines.push("| Symbol | Location | Resolved Violations | Score Gain | Rules |");
    lines.push("| --- | --- | ---: | ---: | --- |");
    for (const rec of payload.recommendations) {
      lines.push(
        `| \`${rec.symbol}\` | \`${rec.location}\` | ${rec.resolved_violations} | +${rec.estimated_score_gain.toFixed(1)} | ${rec.rules.join(", ")} |`,
      );
    }
    lines.push("");
  }

  if (payload.module_risks.length > 0) {
    lines.push("## Highest-Risk Modules", "");
    lines.push("| Module | Diagnostics | Errors | Blocking Fan-In | Deadlock Risk | Risk Score |");
    lines.push("| --- | ---: | ---: | ---: | ---: | ---: |");
    for (const mod of payload.module_risks) {
      lines.push(
        `| \`${mod.module}\` | ${mod.diagnostics} | ${mod.errors} | ${mod.blocking_fan_in} | ${mod.deadlock_risk} | ${mod.risk_score.toFixed(2)} |`,
      );
    }
    lines.push("");
  }

  return lines.join("\n");
}

/** Format a `SuppressionAuditPayload` into an actionable text report for the output channel. */
export function formatSuppressionAuditReport(payload: SuppressionAuditPayload): string {
  const lines = [
    "AsyncVet Inline Suppression Audit",
    "==================================",
    `Total directives : ${payload.total}`,
    `Used             : ${payload.used}`,
    `Unused (stale)   : ${payload.unused}`,
    `Unexplained      : ${payload.unexplained}`,
  ];
  if (payload.suppressions.length > 0) {
    lines.push("", "Directives:");
    for (const item of payload.suppressions) {
      const status = item.used ? "used" : "UNUSED";
      const reason = item.has_reason ? "explained" : "NO-REASON";
      lines.push(
        `  - ${item.file}:${item.line} [${item.rules.join(", ")}] (${status}, ${reason}) ${item.text}`,
      );
    }
  }
  return lines.join("\n");
}

/** Extract unique `AV\d{3}` rule IDs in first-seen order (normalized to uppercase). */
export function extractRuleIdsFromText(text: string): string[] {
  if (!text) {
    return [];
  }
  const seen = new Set<string>();
  const matches = text.match(RULE_ID_GLOBAL_PATTERN);
  if (!matches) {
    return [];
  }
  for (const raw of matches) {
    seen.add(raw.toUpperCase());
  }
  return Array.from(seen);
}
