import * as fs from "node:fs";
import * as path from "node:path";
import type { ResolvedExecutable } from "./types";

const DEFAULT_INSTALL_HINT =
  "Install AsyncVet with `pip install asyncvet` or `uv tool install asyncvet`, or configure `asyncvet.executablePath` in VS Code settings.";

/**
 * Error thrown when no usable `asyncvet` (or fallback `uvx`) executable can be located.
 */
export class AsyncVetNotFoundError extends Error {
  public readonly installHint: string;

  constructor(message: string, installHint: string = DEFAULT_INSTALL_HINT) {
    const fullMessage = message.includes(installHint) ? message : `${message} ${installHint}`;
    super(fullMessage);
    this.name = "AsyncVetNotFoundError";
    this.installHint = installHint;
    Object.setPrototypeOf(this, new.target.prototype);
  }
}

/**
 * Inputs controlling pure-filesystem discovery of the `asyncvet` executable.
 */
export interface ResolveOptions {
  executablePath: string;
  useUvxFallback: boolean;
  workspaceRoot?: string;
  envPath?: string;
  platform?: NodeJS.Platform;
}

/**
 * Expands `${workspaceFolder}` and `${workspaceFolderBasename}` placeholders when `workspaceRoot` is known.
 */
export function expandWorkspaceVariables(raw: string, workspaceRoot?: string): string {
  if (!workspaceRoot) {
    return raw;
  }
  const basename = path.basename(workspaceRoot);
  return raw
    .replaceAll("${workspaceFolder}", workspaceRoot)
    .replaceAll("${workspaceFolderBasename}", basename);
}

function isExecutableFile(filePath: string, platform: NodeJS.Platform): boolean {
  try {
    const stat = fs.statSync(filePath);
    if (!stat.isFile()) {
      return false;
    }
    if (platform !== "win32") {
      fs.accessSync(filePath, fs.constants.X_OK);
    }
    return true;
  } catch {
    return false;
  }
}

function splitPathEntries(envPath: string, platform: NodeJS.Platform): string[] {
  const delimiter = platform === "win32" ? ";" : ":";
  const entries: string[] = [];
  for (const rawEntry of envPath.split(delimiter)) {
    let entry = rawEntry.trim();
    if (platform === "win32" && entry.length >= 2 && entry.startsWith('"') && entry.endsWith('"')) {
      entry = entry.slice(1, -1).trim();
    }
    if (entry.length > 0) {
      entries.push(entry);
    }
  }
  return entries;
}

function findBinaryOnPath(
  names: readonly string[],
  envPath: string,
  platform: NodeJS.Platform,
): string | undefined {
  for (const dir of splitPathEntries(envPath, platform)) {
    for (const name of names) {
      const candidate = path.join(dir, name);
      if (isExecutableFile(candidate, platform)) {
        return candidate;
      }
    }
  }
  return undefined;
}

function getWorkspaceVenvCandidates(workspaceRoot: string, platform: NodeJS.Platform): string[] {
  const venvDirs = [".venv", "venv", ".conda"];
  if (platform === "win32") {
    const candidates: string[] = [];
    for (const dir of venvDirs) {
      candidates.push(path.join(workspaceRoot, dir, "Scripts", "asyncvet.exe"));
    }
    for (const dir of [".venv", "venv"]) {
      candidates.push(path.join(workspaceRoot, dir, "Scripts", "asyncvet.cmd"));
    }
    // Fallback for MSYS/Git-Bash style virtualenvs on Windows.
    for (const dir of venvDirs) {
      candidates.push(path.join(workspaceRoot, dir, "bin", "asyncvet"));
    }
    return candidates;
  }
  return venvDirs.map((dir) => path.join(workspaceRoot, dir, "bin", "asyncvet"));
}

/**
 * Resolves the `asyncvet` executable using pure `fs`/`path` inspection without spawning a shell.
 *
 * Precedence:
 * 1. Explicit `executablePath` setting
 * 2. Workspace local virtual environments (`.venv`, `venv`, `.conda`)
 * 3. `PATH` scan for `asyncvet`
 * 4. `PATH` scan for `uvx` when `useUvxFallback` is enabled
 */
export function resolveAsyncVetExecutable(options: ResolveOptions): ResolvedExecutable {
  const platform = options.platform ?? process.platform;
  const envPath = options.envPath ?? process.env.PATH ?? "";

  // 1. Explicit setting takes highest precedence and fails loudly when invalid.
  const rawExplicit = options.executablePath.trim();
  if (rawExplicit.length > 0) {
    const expanded = expandWorkspaceVariables(rawExplicit, options.workspaceRoot);
    const resolved =
      !path.isAbsolute(expanded) && options.workspaceRoot
        ? path.resolve(options.workspaceRoot, expanded)
        : path.normalize(expanded);
    const explicitCandidates =
      platform === "win32" && path.extname(resolved) === ""
        ? [resolved, `${resolved}.exe`, `${resolved}.cmd`]
        : [resolved];

    for (const candidate of explicitCandidates) {
      if (isExecutableFile(candidate, platform)) {
        return {
          command: candidate,
          argsPrefix: [],
          source: "setting",
        };
      }
    }

    throw new AsyncVetNotFoundError(
      `Configured asyncvet.executablePath does not point to an executable file: "${resolved}".`,
    );
  }

  // 2. Workspace virtual environments.
  if (options.workspaceRoot) {
    for (const candidate of getWorkspaceVenvCandidates(options.workspaceRoot, platform)) {
      if (isExecutableFile(candidate, platform)) {
        return {
          command: candidate,
          argsPrefix: [],
          source: "workspace-venv",
        };
      }
    }
  }

  // 3. Direct binary on PATH.
  const asyncvetNames =
    platform === "win32" ? ["asyncvet.exe", "asyncvet.cmd", "asyncvet"] : ["asyncvet"];
  const pathBinary = findBinaryOnPath(asyncvetNames, envPath, platform);
  if (pathBinary) {
    return {
      command: pathBinary,
      argsPrefix: [],
      source: "path",
    };
  }

  // 4. Optional uvx fallback.
  if (options.useUvxFallback) {
    const uvxNames = platform === "win32" ? ["uvx.exe", "uvx.cmd", "uvx"] : ["uvx"];
    const uvxBinary = findBinaryOnPath(uvxNames, envPath, platform);
    if (uvxBinary) {
      return {
        command: uvxBinary,
        argsPrefix: ["--from", "asyncvet", "asyncvet"],
        source: "uvx",
      };
    }
  }

  throw new AsyncVetNotFoundError(
    "Unable to locate the `asyncvet` executable in workspace virtual environments or PATH.",
  );
}
