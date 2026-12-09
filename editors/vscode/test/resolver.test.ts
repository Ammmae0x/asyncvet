import * as assert from "node:assert/strict";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { describe, it } from "node:test";
import {
  AsyncVetNotFoundError,
  expandWorkspaceVariables,
  resolveAsyncVetExecutable,
} from "../src/resolver";

function withTempDir(fn: (root: string) => void): void {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "asyncvet-resolver-test-"));
  try {
    fn(root);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
}

function createFakeExecutable(filePath: string): string {
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  fs.writeFileSync(filePath, "#!/usr/bin/env sh\n", "utf8");
  fs.chmodSync(filePath, 0o755);
  return filePath;
}

describe("expandWorkspaceVariables", () => {
  it("expands ${workspaceFolder} and ${workspaceFolderBasename}", () => {
    const ws = path.join(os.tmpdir(), "my-async-project");
    const expanded = expandWorkspaceVariables(
      "${workspaceFolder}/tools/${workspaceFolderBasename}/asyncvet",
      ws,
    );
    assert.equal(expanded, `${ws}/tools/my-async-project/asyncvet`);
  });

  it("returns raw string unchanged when workspaceRoot is omitted", () => {
    const raw = "${workspaceFolder}/.venv/bin/asyncvet";
    assert.equal(expandWorkspaceVariables(raw), raw);
  });
});

describe("resolveAsyncVetExecutable", () => {
  it("resolves explicit executablePath with ${workspaceFolder} expansion", () => {
    withTempDir((root) => {
      const ws = path.join(root, "proj");
      const customBin = createFakeExecutable(path.join(ws, "custom-bin", "asyncvet.exe"));

      const resolved = resolveAsyncVetExecutable({
        executablePath: "  ${workspaceFolder}/custom-bin/asyncvet.exe  ",
        useUvxFallback: true,
        workspaceRoot: ws,
        envPath: "",
        platform: "win32",
      });

      assert.deepEqual(resolved, {
        command: customBin,
        argsPrefix: [],
        source: "setting",
      });
    });
  });

  it("throws AsyncVetNotFoundError naming configured executablePath when missing or directory", () => {
    withTempDir((root) => {
      const ws = path.join(root, "proj");
      fs.mkdirSync(ws, { recursive: true });
      const pathDir = path.join(root, "path-bin");
      createFakeExecutable(path.join(pathDir, "asyncvet.exe"));
      createFakeExecutable(path.join(pathDir, "uvx.exe"));

      const missingTarget = path.join(ws, "missing", "asyncvet.exe");
      assert.throws(
        () =>
          resolveAsyncVetExecutable({
            executablePath: "${workspaceFolder}/missing/asyncvet.exe",
            useUvxFallback: true,
            workspaceRoot: ws,
            envPath: pathDir,
            platform: "win32",
          }),
        (err: unknown) => {
          assert.ok(err instanceof AsyncVetNotFoundError);
          assert.ok(err.message.includes(missingTarget));
          assert.ok(err.installHint.includes("pip install asyncvet"));
          assert.ok(err.installHint.includes("uv tool install asyncvet"));
          return true;
        },
      );

      // Directory path must also be rejected as non-file.
      assert.throws(
        () =>
          resolveAsyncVetExecutable({
            executablePath: "${workspaceFolder}",
            useUvxFallback: true,
            workspaceRoot: ws,
            envPath: pathDir,
            platform: "win32",
          }),
        (err: unknown) => err instanceof AsyncVetNotFoundError && err.message.includes(ws),
      );
    });
  });

  it("discovers win32 workspace virtualenvs (.venv, venv, .conda, .cmd)", () => {
    for (const relSegments of [
      [".venv", "Scripts", "asyncvet.exe"],
      ["venv", "Scripts", "asyncvet.exe"],
      [".conda", "Scripts", "asyncvet.exe"],
      [".venv", "Scripts", "asyncvet.cmd"],
      ["venv", "Scripts", "asyncvet.cmd"],
    ]) {
      withTempDir((ws) => {
        const expected = createFakeExecutable(path.join(ws, ...relSegments));
        const resolved = resolveAsyncVetExecutable({
          executablePath: "",
          useUvxFallback: false,
          workspaceRoot: ws,
          envPath: "",
          platform: "win32",
        });

        assert.deepEqual(resolved, {
          command: expected,
          argsPrefix: [],
          source: "workspace-venv",
        });
      });
    }
  });

  it("discovers POSIX workspace virtualenvs on linux and darwin", () => {
    for (const platform of ["linux", "darwin"] as const) {
      for (const venvDir of [".venv", "venv", ".conda"]) {
        withTempDir((ws) => {
          const expected = createFakeExecutable(path.join(ws, venvDir, "bin", "asyncvet"));
          const resolved = resolveAsyncVetExecutable({
            executablePath: "",
            useUvxFallback: false,
            workspaceRoot: ws,
            envPath: "",
            platform,
          });

          assert.deepEqual(resolved, {
            command: expected,
            argsPrefix: [],
            source: "workspace-venv",
          });
        });
      }
    }
  });

  it("enforces precedence: setting > workspace-venv > PATH > uvx", () => {
    withTempDir((root) => {
      const ws = path.join(root, "ws");
      const settingBin = createFakeExecutable(path.join(root, "explicit", "asyncvet.exe"));
      const venvBin = createFakeExecutable(path.join(ws, ".venv", "Scripts", "asyncvet.exe"));
      const pathDir = path.join(root, "path-bin");
      const pathBin = createFakeExecutable(path.join(pathDir, "asyncvet.exe"));
      const uvxBin = createFakeExecutable(path.join(pathDir, "uvx.exe"));

      // 1. Explicit setting wins over everything.
      const fromSetting = resolveAsyncVetExecutable({
        executablePath: settingBin,
        useUvxFallback: true,
        workspaceRoot: ws,
        envPath: pathDir,
        platform: "win32",
      });
      assert.equal(fromSetting.source, "setting");
      assert.equal(fromSetting.command, settingBin);

      // 2. Workspace venv wins over PATH and uvx.
      const fromVenv = resolveAsyncVetExecutable({
        executablePath: "",
        useUvxFallback: true,
        workspaceRoot: ws,
        envPath: pathDir,
        platform: "win32",
      });
      assert.equal(fromVenv.source, "workspace-venv");
      assert.equal(fromVenv.command, venvBin);

      // 3. PATH wins over uvx when no workspace venv exists.
      fs.rmSync(path.join(ws, ".venv"), { recursive: true, force: true });
      const fromPath = resolveAsyncVetExecutable({
        executablePath: "",
        useUvxFallback: true,
        workspaceRoot: ws,
        envPath: pathDir,
        platform: "win32",
      });
      assert.equal(fromPath.source, "path");
      assert.equal(fromPath.command, pathBin);

      // 4. uvx fallback is used only when asyncvet is absent everywhere else.
      fs.rmSync(pathBin);
      const fromUvx = resolveAsyncVetExecutable({
        executablePath: "",
        useUvxFallback: true,
        workspaceRoot: ws,
        envPath: pathDir,
        platform: "win32",
      });
      assert.deepEqual(fromUvx, {
        command: uvxBin,
        argsPrefix: ["--from", "asyncvet", "asyncvet"],
        source: "uvx",
      });
    });
  });

  it("scans PATH with quoted Windows entries and multiple segments", () => {
    withTempDir((root) => {
      const emptyDir = path.join(root, "empty");
      const quotedDir = path.join(root, "Program Files", "AsyncVet Bin");
      const laterDir = path.join(root, "later");
      fs.mkdirSync(emptyDir, { recursive: true });
      const expected = createFakeExecutable(path.join(quotedDir, "asyncvet.exe"));
      createFakeExecutable(path.join(laterDir, "asyncvet.exe"));

      const envPath = `;${emptyDir};"${quotedDir}";${laterDir};`;
      const resolved = resolveAsyncVetExecutable({
        executablePath: "",
        useUvxFallback: false,
        envPath,
        platform: "win32",
      });

      assert.deepEqual(resolved, {
        command: expected,
        argsPrefix: [],
        source: "path",
      });
    });
  });

  it("scans POSIX PATH with colon delimiter", () => {
    withTempDir((root) => {
      const firstDir = path.join(root, "first");
      const secondDir = path.join(root, "second");
      fs.mkdirSync(firstDir, { recursive: true });
      const expected = createFakeExecutable(path.join(secondDir, "asyncvet"));

      // Strip Windows drive letter so ':' does not split a drive prefix when simulating Linux PATH.
      const stripDrive = (p: string): string =>
        process.platform === "win32" ? p.replace(/^[A-Za-z]:/, "") : p;

      const resolved = resolveAsyncVetExecutable({
        executablePath: "",
        useUvxFallback: false,
        envPath: `:${stripDrive(firstDir)}:${stripDrive(secondDir)}:`,
        platform: "linux",
      });

      assert.deepEqual(resolved, {
        command: stripDrive(expected),
        argsPrefix: [],
        source: "path",
      });
    });
  });

  it("respects useUvxFallback: true vs false", () => {
    withTempDir((root) => {
      const pathDir = path.join(root, "bin");
      const uvxName = process.platform === "win32" ? "uvx.exe" : "uvx";
      const uvxBin = createFakeExecutable(path.join(pathDir, uvxName));

      const withFallback = resolveAsyncVetExecutable({
        executablePath: "",
        useUvxFallback: true,
        envPath: pathDir,
      });
      assert.deepEqual(withFallback, {
        command: uvxBin,
        argsPrefix: ["--from", "asyncvet", "asyncvet"],
        source: "uvx",
      });

      assert.throws(
        () =>
          resolveAsyncVetExecutable({
            executablePath: "",
            useUvxFallback: false,
            envPath: pathDir,
          }),
        (err: unknown) => {
          assert.ok(err instanceof AsyncVetNotFoundError);
          assert.ok(err.installHint.includes("pip install asyncvet"));
          assert.ok(err.installHint.includes("uv tool install asyncvet"));
          assert.ok(err.message.includes("pip install asyncvet"));
          assert.ok(err.message.includes("uv tool install asyncvet"));
          return true;
        },
      );
    });
  });
});
