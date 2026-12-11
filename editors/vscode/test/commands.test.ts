import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { describe, it } from "node:test";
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
} from "../src/cliRunner";
import { countAsyncVetDiagnostics, formatStatusBar } from "../src/statusBar";
import type { DoctorPayload, ExplainPayload, ResolvedExecutable } from "../src/types";

function walkUpForRepoRoot(startDir: string): string | undefined {
  let current = path.resolve(startDir);
  while (true) {
    const candidate = path.join(current, "pyproject.toml");
    if (fs.existsSync(candidate)) {
      const content = fs.readFileSync(candidate, "utf8");
      if (content.includes('name = "asyncvet"')) {
        return current;
      }
    }
    const parent = path.dirname(current);
    if (parent === current) {
      return undefined;
    }
    current = parent;
  }
}

function findRepoRoot(): string {
  const fromCwd = walkUpForRepoRoot(process.cwd());
  if (fromCwd) {
    return fromCwd;
  }
  const fromDirname = walkUpForRepoRoot(__dirname);
  if (fromDirname) {
    return fromDirname;
  }
  throw new Error("Could not locate asyncvet repository root (pyproject.toml).");
}

function resolveTestExecutable(repoRoot: string): ResolvedExecutable {
  const venvBinary =
    process.platform === "win32"
      ? path.join(repoRoot, ".venv", "Scripts", "asyncvet.exe")
      : path.join(repoRoot, ".venv", "bin", "asyncvet");

  if (fs.existsSync(venvBinary)) {
    return {
      command: venvBinary,
      argsPrefix: [],
      source: "workspace-venv",
    };
  }

  return {
    command: "uv",
    argsPrefix: ["run", "--project", repoRoot, "asyncvet"],
    source: "path",
  };
}

describe("validateRuleId & extractRuleIdsFromText", () => {
  it("normalizes valid rule IDs to uppercase", () => {
    assert.equal(validateRuleId("av018"), "AV018");
    assert.equal(validateRuleId("  av001 "), "AV001");
    assert.equal(validateRuleId("AV002"), "AV002");
  });

  it("rejects flag injection and malformed rule IDs", () => {
    for (const invalid of ["--help", "--version", "AV18", "AV018;rm", "", "   ", "AV0001"]) {
      assert.throws(() => validateRuleId(invalid), CliExecutionError);
    }
  });

  it("extracts unique AV rule IDs in first-seen order", () => {
    const ids = extractRuleIdsFromText(
      "Line has [av018] race and AV002 blocking; duplicate AV018 ignored; AV0012 invalid",
    );
    assert.deepEqual(ids, ["AV018", "AV002"]);
    assert.deepEqual(extractRuleIdsFromText("no rules here"), []);
  });
});

describe("countAsyncVetDiagnostics & formatStatusBar", () => {
  it("counts only diagnostics with source === 'asyncvet'", () => {
    const counts = countAsyncVetDiagnostics([
      [
        "file:///a.py",
        [
          { source: "asyncvet", severity: 0 },
          { source: "asyncvet", severity: 0 },
          { source: "asyncvet", severity: 1 },
          { source: "asyncvet", severity: 2 },
          { source: "asyncvet", severity: 3 },
          { source: "ruff", severity: 0 },
          { source: "mypy", severity: 1 },
          { severity: 0 },
        ],
      ],
      [
        "file:///b.py",
        [
          { source: "asyncvet", severity: 1 },
          { source: "pyright", severity: 0 },
        ],
      ],
    ]);

    assert.deepEqual(counts, {
      errors: 2,
      warnings: 2,
      infos: 2,
      total: 6,
    });
  });

  it("formats status bar across starting, error, stopped, 0 issues, warnings-only, and errors+warnings", () => {
    const empty = { errors: 0, warnings: 0, infos: 0, total: 0 };

    const starting = formatStatusBar(empty, "starting");
    assert.equal(starting.background, "none");
    assert.match(starting.text, /\$\(sync~spin\) AsyncVet/);

    const errState = formatStatusBar(empty, "error");
    assert.equal(errState.background, "error");
    assert.match(errState.text, /\$\(error\) AsyncVet/);

    const stopped = formatStatusBar(empty, "stopped");
    assert.equal(stopped.background, "none");
    assert.match(stopped.text, /AsyncVet/);

    const clean = formatStatusBar(empty, "running");
    assert.equal(clean.background, "none");
    assert.match(clean.text, /\$\(check\) AsyncVet/);
    assert.match(clean.tooltip, /0 issues/);

    const warningsOnly = formatStatusBar({ errors: 0, warnings: 3, infos: 0, total: 3 }, "running");
    assert.equal(warningsOnly.background, "warning");
    assert.match(warningsOnly.text, /3W/);

    const errorsAndWarnings = formatStatusBar(
      { errors: 2, warnings: 1, infos: 0, total: 3 },
      "running",
    );
    assert.equal(errorsAndWarnings.background, "error");
    assert.match(errorsAndWarnings.text, /2E 1W/);
  });
});

describe("formatExplainMarkdown & formatDoctorReport", () => {
  it("formats an ExplainPayload into structured Markdown", () => {
    const payload: ExplainPayload = {
      id: "AV018",
      name: "shared-state-race-across-await",
      severity: "warning",
      category: "concurrency",
      summary: "Read-modify-write on self.<attr> spans an await.",
      explanation: "Another task can mutate state during suspension.",
      bad_example: "cur = self._count\nawait asyncio.sleep(0)\nself._count = cur + 1",
      good_example: "async with self._lock:\n    self._count += 1",
      suppression: "# asyncvet: ignore[AV018]",
    };

    const md = formatExplainMarkdown(payload);
    assert.match(md, /^# AV018: shared-state-race-across-await/m);
    assert.match(md, /\*\*Severity:\*\* `warning`/);
    assert.match(md, /## Why It Matters/);
    assert.match(md, /## Bad[\s\S]*```python[\s\S]*self\._count = cur \+ 1/);
    assert.match(md, /## Good[\s\S]*async with self\._lock:/);
    assert.match(md, /# asyncvet: ignore\[AV018\]/);
  });

  it("formats a DoctorPayload with disabled rules and hints", () => {
    const payload: DoctorPayload = {
      asyncvet_version: "0.5.0",
      python_version: "3.12.0",
      platform: "Windows-11",
      config_file: "asyncvet.toml",
      config_valid: false,
      config_error: "Unknown key 'bad_key'",
      rules: {
        total: 18,
        enabled: 17,
        disabled: ["AV006"],
      },
      pytest11_plugin: {
        registered: true,
        value: "asyncvet.pytest_plugin",
      },
      cache_dir: {
        path: ".asyncvet_cache",
        exists: true,
        entries: 4,
      },
      hints: ["Fix configuration error: Unknown key 'bad_key'"],
    };

    const report = formatDoctorReport(payload);
    assert.match(report, /asyncvet version : 0\.5\.0/);
    assert.match(report, /INVALID \(Unknown key 'bad_key'\)/);
    assert.match(report, /17\/18 enabled/);
    assert.match(report, /disabled rules\s*: AV006/);
    assert.match(report, /active \(asyncvet\.pytest_plugin\)/);
    assert.match(report, /4 cached file\(s\)/);
    assert.match(report, /Fix configuration error/);
  });
});

describe("Live AsyncVet CLI integration", () => {
  it("runs `asyncvet explain --json AV018` and parses ExplainPayload", async () => {
    const repoRoot = findRepoRoot();
    const executable = resolveTestExecutable(repoRoot);
    const payload = await runExplain(executable, "av018", repoRoot);

    assert.equal(payload.id, "AV018");
    assert.equal(payload.name, "shared-state-race-across-await");
    assert.ok(payload.summary.length > 0);
    assert.ok(payload.explanation.length > 0);
    assert.ok(payload.bad_example.length > 0);
    assert.ok(payload.good_example.length > 0);
    assert.equal(payload.suppression, "# asyncvet: ignore[AV018]");
  });

  it("runs `asyncvet doctor --json` and parses DoctorPayload", async () => {
    const repoRoot = findRepoRoot();
    const executable = resolveTestExecutable(repoRoot);
    const payload = await runDoctor(executable, repoRoot);

    assert.ok(payload.rules.total >= 21);
    assert.equal(payload.pytest11_plugin.registered, true);
    assert.equal(payload.config_valid, true);
    assert.ok(payload.asyncvet_version.length > 0);
  });

  it("runs `asyncvet fix --json` safely on a temporary Python file", async () => {
    const repoRoot = findRepoRoot();
    const executable = resolveTestExecutable(repoRoot);
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "av-fix-test-"));
    try {
      const pyFile = path.join(tmpDir, "sample.py");
      fs.writeFileSync(
        pyFile,
        "import asyncio\n\nasync def ok() -> None:\n    await asyncio.sleep(0)\n",
        "utf8",
      );
      const report = await runSafeFix(executable, pyFile, tmpDir);
      assert.equal(report.dry_run, false);
      assert.equal(report.files_scanned, 1);
      assert.equal(report.total_applied, 0);
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  it("runs `asyncvet audit`, `suppressions`, HTML export, and `baseline create`", async () => {
    const repoRoot = findRepoRoot();
    const executable = resolveTestExecutable(repoRoot);
    const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "av-v1-cmd-test-"));
    try {
      const pyFile = path.join(tmpDir, "svc.py");
      fs.writeFileSync(
        pyFile,
        "import time\n\nasync def run() -> None:\n    time.sleep(0.1)  # asyncvet: ignore[AV999] -- stale\n",
        "utf8",
      );

      const audit = await runAudit(executable, tmpDir, tmpDir);
      assert.ok(typeof audit.score === "number" && audit.grade.length === 1);
      const md = formatAuditMarkdown(audit);
      assert.match(md, /Readiness Score/);

      const supps = await runSuppressionsAudit(executable, tmpDir, tmpDir);
      assert.equal(supps.total, 1);
      assert.equal(supps.unused, 1);
      assert.match(formatSuppressionAuditReport(supps), /UNUSED/);

      const htmlOut = path.join(tmpDir, "asyncvet-report.html");
      await runExportHtmlReport(executable, tmpDir, htmlOut, tmpDir);
      const htmlText = fs.readFileSync(htmlOut, "utf8");
      assert.match(htmlText, /<!DOCTYPE html>/);
      assert.match(htmlText, /Readiness Score/);

      const blOut = path.join(tmpDir, ".asyncvet-baseline.json");
      const blRes = await runCreateBaseline(executable, tmpDir, blOut, tmpDir);
      assert.equal(fs.existsSync(blRes.outputPath), true);
      const blJson = JSON.parse(fs.readFileSync(blOut, "utf8")) as {
        entries: Array<{ fingerprint: string }>;
      };
      assert.equal(blJson.entries.length, 1);
    } finally {
      fs.rmSync(tmpDir, { recursive: true, force: true });
    }
  });

  it("declares v1.0.0 manifest commands and warnUnusedIgnores setting", () => {
    const repoRoot = findRepoRoot();
    const pkgPath = path.join(repoRoot, "editors", "vscode", "package.json");
    const pkg = JSON.parse(fs.readFileSync(pkgPath, "utf8")) as {
      version: string;
      contributes: {
        commands: Array<{ command: string }>;
        configuration: { properties: Record<string, unknown> };
      };
    };
    assert.equal(pkg.version, "1.0.0");
    const cmds = new Set(pkg.contributes.commands.map((c) => c.command));
    for (const expected of [
      "asyncvet.runAudit",
      "asyncvet.auditSuppressions",
      "asyncvet.exportHtmlReport",
      "asyncvet.createBaseline",
    ]) {
      assert.equal(cmds.has(expected), true, `Missing command ${expected}`);
    }
    assert.ok("asyncvet.warnUnusedIgnores" in pkg.contributes.configuration.properties);
  });
});
