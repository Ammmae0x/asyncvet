/** Shared TypeScript contracts for the AsyncVet VS Code extension. */

export type ExecutableSource =
  | "setting"
  | "workspace-venv"
  | "path"
  | "uvx";

export interface ResolvedExecutable {
  /** Executable command path or name (invoked with `shell: false`). */
  command: string;
  /** Prefix arguments inserted before subcommand (e.g. `["--from", "asyncvet", "asyncvet"]` for `uvx`). */
  argsPrefix: string[];
  /** Discovery source used for logging and troubleshooting. */
  source: ExecutableSource;
}

export interface AsyncVetSettings {
  enabled: boolean;
  executablePath: string;
  useUvxFallback: boolean;
  extraArgs: string[];
  inlayHintsOffloaded: boolean;
  codeLensEnabled: boolean;
  traceServer: "off" | "messages" | "verbose";
  debugLsp: boolean;
  autoFixOnSave: boolean;
  warnUnusedIgnores: boolean;
}

export type GraphNodeKind = "async" | "sync" | "blocking";

export interface BlockingGraphNode {
  id: string;
  label: string;
  kind: GraphNodeKind;
}

export interface BlockingGraphEdge {
  source: string;
  target: string;
  label?: string;
}

export interface ParsedBlockingGraph {
  nodes: BlockingGraphNode[];
  edges: BlockingGraphEdge[];
  truncated: boolean;
  rawMermaid: string;
}

export interface ExplainPayload {
  id: string;
  name: string;
  severity: string;
  category: string;
  summary: string;
  explanation: string;
  bad_example: string;
  good_example: string;
  suppression: string;
}

export interface DoctorPayload {
  asyncvet_version: string;
  python_version: string;
  platform: string;
  config_file: string | null;
  config_valid: boolean;
  config_error: string | null;
  rules: {
    total: number;
    enabled: number;
    disabled: string[];
  };
  pytest11_plugin: {
    registered: boolean;
    value: string | null;
  };
  cache_dir: {
    path: string;
    exists: boolean;
    entries: number;
  };
  hints: string[];
}

export interface FixReportPayload {
  root: string;
  dry_run: boolean;
  files_scanned: number;
  files_modified: number;
  total_applied: number;
  total_skipped_conflicts: number;
  remaining_diagnostics?: number;
}

export interface AuditRecommendation {
  symbol: string;
  location: string;
  resolved_violations: number;
  affected_entrypoints: number;
  rules: string[];
  estimated_score_gain: number;
  example_entrypoint: string;
}

export interface AuditModuleRisk {
  module: string;
  diagnostics: number;
  errors: number;
  blocking_fan_in: number;
  deadlock_risk: number;
  risk_score: number;
}

export interface AuditPayload {
  schema_version: string;
  score: number;
  grade: string;
  files_scanned: number;
  functions_indexed: number;
  async_functions: number;
  total_diagnostics: number;
  errors: number;
  warnings: number;
  suppressions: number;
  rule_counts: Record<string, number>;
  recommendations: AuditRecommendation[];
  module_risks: AuditModuleRisk[];
}

export interface SuppressionItem {
  file: string;
  line: number;
  rules: string[];
  used: boolean;
  has_reason: boolean;
  text: string;
}

export interface SuppressionAuditPayload {
  schema_version: string;
  total: number;
  used: number;
  unused: number;
  unexplained: number;
  per_rule: Record<string, number>;
  suppressions: SuppressionItem[];
}
