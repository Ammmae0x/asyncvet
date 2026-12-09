import type {
  BlockingGraphEdge,
  BlockingGraphNode,
  GraphNodeKind,
  ParsedBlockingGraph,
} from "./types";

const HTML_ESCAPE_MAP: Record<string, string> = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
};

/**
 * Escapes HTML and XML special characters so untrusted strings cannot break
 * out of element text, attribute values, or SVG nodes.
 */
export function escapeHtml(raw: string): string {
  return raw.replace(/[&<>"']/g, (ch) => HTML_ESCAPE_MAP[ch] ?? ch);
}

function unescapeMermaidEntities(text: string): string {
  return text.replace(/&lt;/g, "<").replace(/&gt;/g, ">");
}

function stripOuterQuotes(text: string): string {
  if (text.length >= 2 && text.startsWith('"') && text.endsWith('"')) {
    return text.slice(1, -1);
  }
  return text;
}

const BLOCKING_NODE_RE = /^([A-Za-z0-9_-]+)\[\["(?:\[blocking\]\s*)?(.*)"\]\]$/;
const ASYNC_NODE_RE = /^([A-Za-z0-9_-]+)\(\("(?:\[async\]\s*)?(.*)"\)\)$/;
const SYNC_NODE_RE = /^([A-Za-z0-9_-]+)\["(?:\[sync\]\s*)?(.*)"\]$/;
const LABELED_EDGE_RE = /^([A-Za-z0-9_-]+)\s*-->\s*\|(.*)\|\s*([A-Za-z0-9_-]+)$/;
const UNLABELED_EDGE_RE = /^([A-Za-z0-9_-]+)\s*-->\s*([A-Za-z0-9_-]+)$/;

/**
 * Parses `asyncvet`'s `render_graph_mermaid` `flowchart LR` output into a
 * structured node/edge model.
 */
export function parseBlockingMermaid(mermaid: string): ParsedBlockingGraph {
  const nodesMap = new Map<string, BlockingGraphNode>();
  const edges: BlockingGraphEdge[] = [];
  let truncated = false;

  const lines = mermaid.split(/\r?\n/);
  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line || line === "flowchart LR") {
      continue;
    }

    if (line.startsWith("%%")) {
      if (line.toLowerCase().includes("output truncated")) {
        truncated = true;
      }
      continue;
    }

    let match: RegExpMatchArray | null;

    if ((match = line.match(BLOCKING_NODE_RE)) !== null) {
      const id = match[1];
      const label = unescapeMermaidEntities(match[2]);
      if (!nodesMap.has(id)) {
        nodesMap.set(id, { id, kind: "blocking", label });
      }
      continue;
    }

    if ((match = line.match(ASYNC_NODE_RE)) !== null) {
      const id = match[1];
      const label = unescapeMermaidEntities(match[2]);
      if (!nodesMap.has(id)) {
        nodesMap.set(id, { id, kind: "async", label });
      }
      continue;
    }

    if ((match = line.match(SYNC_NODE_RE)) !== null) {
      const id = match[1];
      const label = unescapeMermaidEntities(match[2]);
      if (!nodesMap.has(id)) {
        nodesMap.set(id, { id, kind: "sync", label });
      }
      continue;
    }

    if ((match = line.match(LABELED_EDGE_RE)) !== null) {
      const source = match[1];
      const rawLabel = stripOuterQuotes(match[2].trim());
      const target = match[3];
      const label = unescapeMermaidEntities(rawLabel);
      edges.push(label ? { source, target, label } : { source, target });
      continue;
    }

    if ((match = line.match(UNLABELED_EDGE_RE)) !== null) {
      edges.push({ source: match[1], target: match[2] });
    }
  }

  return {
    nodes: Array.from(nodesMap.values()),
    edges,
    truncated,
    rawMermaid: mermaid,
  };
}

interface NodeStyle {
  accent: string;
  badgeBg: string;
  badgeFg: string;
  cardFill: string;
  cardStroke: string;
}

const NODE_STYLES: Record<GraphNodeKind, NodeStyle> = {
  async: {
    accent: "#3b82f6",
    badgeBg: "rgba(59, 130, 246, 0.22)",
    badgeFg: "#93c5fd",
    cardFill: "#1e293b",
    cardStroke: "#334155",
  },
  sync: {
    accent: "#f59e0b",
    badgeBg: "rgba(245, 158, 11, 0.22)",
    badgeFg: "#fcd34d",
    cardFill: "#1e293b",
    cardStroke: "#334155",
  },
  blocking: {
    accent: "#ef4444",
    badgeBg: "rgba(239, 68, 68, 0.24)",
    badgeFg: "#fca5a5",
    cardFill: "#261922",
    cardStroke: "#7f1d1d",
  },
};

function computeNodeDepths(graph: ParsedBlockingGraph): Map<string, number> {
  const depth = new Map<string, number>();
  const nodeIds = graph.nodes.map((n) => n.id);
  const nodeById = new Map(graph.nodes.map((n) => [n.id, n]));
  const adj = new Map<string, string[]>();
  const inDegree = new Map<string, number>();

  for (const id of nodeIds) {
    adj.set(id, []);
    inDegree.set(id, 0);
  }

  for (const edge of graph.edges) {
    if (!nodeById.has(edge.source) || !nodeById.has(edge.target)) {
      continue;
    }
    if (edge.source === edge.target) {
      continue;
    }
    adj.get(edge.source)!.push(edge.target);
    inDegree.set(edge.target, (inDegree.get(edge.target) ?? 0) + 1);
  }

  // Identify roots: in-degree 0 nodes first, prioritizing async entrypoints.
  const roots = nodeIds.filter((id) => (inDegree.get(id) ?? 0) === 0);
  roots.sort((a, b) => {
    const ka = nodeById.get(a)?.kind === "async" ? 0 : 1;
    const kb = nodeById.get(b)?.kind === "async" ? 0 : 1;
    return ka - kb;
  });

  // BFS from roots (then any disconnected cycle components) to discover tree/non-back edges.
  const visitState = new Map<string, "unvisited" | "visiting" | "done">();
  for (const id of nodeIds) {
    visitState.set(id, "unvisited");
  }

  const dagAdj = new Map<string, string[]>();
  const dagInDegree = new Map<string, number>();
  for (const id of nodeIds) {
    dagAdj.set(id, []);
    dagInDegree.set(id, 0);
  }

  function dfs(u: string): void {
    visitState.set(u, "visiting");
    for (const v of adj.get(u) ?? []) {
      const state = visitState.get(v);
      if (state === "visiting") {
        continue; // Skip back-edge to keep layout DAG acyclic.
      }
      dagAdj.get(u)!.push(v);
      dagInDegree.set(v, (dagInDegree.get(v) ?? 0) + 1);
      if (state === "unvisited") {
        dfs(v);
      }
    }
    visitState.set(u, "done");
  }

  for (const root of roots) {
    if (visitState.get(root) === "unvisited") {
      dfs(root);
    }
  }
  for (const id of nodeIds) {
    if (visitState.get(id) === "unvisited") {
      dfs(id);
    }
  }

  // Longest-path layering on the acyclic graph via Kahn topological order.
  const queue: string[] = [];
  for (const id of nodeIds) {
    if ((dagInDegree.get(id) ?? 0) === 0) {
      depth.set(id, 0);
      queue.push(id);
    }
  }

  let head = 0;
  while (head < queue.length) {
    const u = queue[head++];
    const uDepth = depth.get(u) ?? 0;
    for (const v of dagAdj.get(u) ?? []) {
      const candidate = uDepth + 1;
      if (candidate > (depth.get(v) ?? 0)) {
        depth.set(v, candidate);
      }
      const nextDeg = (dagInDegree.get(v) ?? 0) - 1;
      dagInDegree.set(v, nextDeg);
      if (nextDeg === 0) {
        queue.push(v);
      }
    }
  }

  for (const id of nodeIds) {
    if (!depth.has(id)) {
      depth.set(id, 0);
    }
  }

  // Align leaf blocking sinks to the rightmost column when graph has >= 1 hop.
  let maxDepth = 0;
  for (const d of depth.values()) {
    if (d > maxDepth) {
      maxDepth = d;
    }
  }
  if (maxDepth >= 1) {
    for (const node of graph.nodes) {
      const out = adj.get(node.id) ?? [];
      if (node.kind === "blocking" && out.length === 0) {
        depth.set(node.id, maxDepth);
      }
    }
  }

  return depth;
}

function truncateDisplayLabel(label: string, maxChars: number): string {
  if (label.length <= maxChars) {
    return label;
  }
  return `${label.slice(0, maxChars - 1)}\u2026`;
}

interface PositionedNode {
  node: BlockingGraphNode;
  x: number;
  y: number;
  width: number;
  height: number;
  column: number;
}

/**
 * Renders a deterministic, zero-dependency layered SVG call graph from a parsed
 * `ParsedBlockingGraph`. Returns `""` when `graph.nodes.length === 0`.
 */
export function renderBlockingGraphSvg(graph: ParsedBlockingGraph): string {
  if (graph.nodes.length === 0) {
    return "";
  }

  const depths = computeNodeDepths(graph);
  const columns = new Map<number, BlockingGraphNode[]>();
  let maxCol = 0;
  for (const node of graph.nodes) {
    const col = depths.get(node.id) ?? 0;
    if (col > maxCol) {
      maxCol = col;
    }
    const bucket = columns.get(col);
    if (bucket) {
      bucket.push(node);
    } else {
      columns.set(col, [node]);
    }
  }

  const CARD_HEIGHT = 64;
  const COL_GAP = 88;
  const ROW_GAP = 22;
  const PAD_X = 28;
  const PAD_Y = 28;
  const MAX_DISPLAY_CHARS = 36;

  const colWidths = new Map<number, number>();
  for (let c = 0; c <= maxCol; c++) {
    const nodesInCol = columns.get(c) ?? [];
    let maxLen = 14;
    for (const n of nodesInCol) {
      const len = Math.min(n.label.length, MAX_DISPLAY_CHARS);
      if (len > maxLen) {
        maxLen = len;
      }
    }
    const width = Math.max(210, Math.min(340, maxLen * 7.8 + 44));
    colWidths.set(c, Math.round(width));
  }

  let maxRows = 1;
  for (const nodesInCol of columns.values()) {
    if (nodesInCol.length > maxRows) {
      maxRows = nodesInCol.length;
    }
  }

  const maxStackHeight = maxRows * CARD_HEIGHT + Math.max(0, maxRows - 1) * ROW_GAP;

  const colX = new Map<number, number>();
  let cursorX = PAD_X;
  for (let c = 0; c <= maxCol; c++) {
    colX.set(c, cursorX);
    cursorX += (colWidths.get(c) ?? 220) + COL_GAP;
  }

  const positioned = new Map<string, PositionedNode>();
  for (let c = 0; c <= maxCol; c++) {
    const nodesInCol = columns.get(c) ?? [];
    const colHeight =
      nodesInCol.length * CARD_HEIGHT + Math.max(0, nodesInCol.length - 1) * ROW_GAP;
    const startY = PAD_Y + Math.round((maxStackHeight - colHeight) / 2);
    const width = colWidths.get(c) ?? 220;
    const x = colX.get(c) ?? PAD_X;

    for (let i = 0; i < nodesInCol.length; i++) {
      const node = nodesInCol[i];
      const y = startY + i * (CARD_HEIGHT + ROW_GAP);
      positioned.set(node.id, {
        node,
        x,
        y,
        width,
        height: CARD_HEIGHT,
        column: c,
      });
    }
  }

  const totalWidth = Math.max(360, cursorX - COL_GAP + PAD_X);
  const totalHeight = Math.max(160, maxStackHeight + PAD_Y * 2);

  const edgeParts: string[] = [];
  for (const edge of graph.edges) {
    const src = positioned.get(edge.source);
    const dst = positioned.get(edge.target);
    if (!src || !dst) {
      continue;
    }

    const x1 = src.x + src.width;
    const y1 = Math.round(src.y + src.height / 2);
    const x2 = dst.x;
    const y2 = Math.round(dst.y + dst.height / 2);

    let d: string;
    let labelX: number;
    let labelY: number;

    if (src.node.id === dst.node.id) {
      const topY = src.y;
      const midX = Math.round(src.x + src.width / 2);
      d = `M ${midX - 24} ${topY} C ${midX - 24} ${topY - 34}, ${midX + 24} ${topY - 34}, ${midX + 24} ${topY}`;
      labelX = midX;
      labelY = topY - 26;
    } else if (x2 > x1) {
      const ctrl = Math.max(36, Math.round((x2 - x1) * 0.45));
      d = `M ${x1} ${y1} C ${x1 + ctrl} ${y1}, ${x2 - ctrl} ${y2}, ${x2} ${y2}`;
      labelX = Math.round((x1 + x2) / 2);
      labelY = Math.round((y1 + y2) / 2) - 8;
    } else {
      // Back-edge curve routed gently above source/target.
      const arcTop = Math.min(src.y, dst.y) - 34;
      d = `M ${x1} ${y1} C ${x1 + 36} ${arcTop}, ${x2 - 36} ${arcTop}, ${x2} ${y2}`;
      labelX = Math.round((x1 + x2) / 2);
      labelY = arcTop;
    }

    const stroke = dst.node.kind === "blocking" ? "#f87171" : "#94a3b8";
    edgeParts.push(
      `<path d="${d}" fill="none" stroke="${stroke}" stroke-width="1.8" stroke-linecap="round" marker-end="url(#av-arrow)" />`
    );

    if (edge.label) {
      const safeEdgeLabel = escapeHtml(edge.label);
      const pillW = Math.max(48, Math.min(180, edge.label.length * 6.8 + 16));
      const pillX = Math.round(labelX - pillW / 2);
      const pillY = Math.round(labelY - 10);
      edgeParts.push(
        `<g class="av-edge-label">` +
          `<rect x="${pillX}" y="${pillY}" width="${pillW}" height="18" rx="9" fill="#0f172a" stroke="#475569" stroke-width="1" />` +
          `<text x="${labelX}" y="${labelY + 3}" text-anchor="middle" font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" font-size="11" fill="#e2e8f0">${safeEdgeLabel}</text>` +
          `</g>`
      );
    }
  }

  const nodeParts: string[] = [];
  for (const pos of positioned.values()) {
    const style = NODE_STYLES[pos.node.kind];
    const safeFullLabel = escapeHtml(pos.node.label);
    const safeDisplayLabel = escapeHtml(
      truncateDisplayLabel(pos.node.label, MAX_DISPLAY_CHARS)
    );
    const safeKind = escapeHtml(pos.node.kind);
    const safeId = escapeHtml(pos.node.id);
    const badgeW = pos.node.kind === "blocking" ? 66 : 52;

    nodeParts.push(
      `<g class="av-node av-node-${safeKind}" data-node-id="${safeId}">` +
        `<title>${safeFullLabel}</title>` +
        `<rect x="${pos.x}" y="${pos.y}" width="${pos.width}" height="${pos.height}" rx="8" ry="8" fill="${style.cardFill}" stroke="${style.cardStroke}" stroke-width="1.25" />` +
        `<rect x="${pos.x}" y="${pos.y + 4}" width="4" height="${pos.height - 8}" rx="2" fill="${style.accent}" />` +
        `<rect x="${pos.x + 14}" y="${pos.y + 10}" width="${badgeW}" height="18" rx="9" fill="${style.badgeBg}" />` +
        `<text x="${pos.x + 14 + badgeW / 2}" y="${pos.y + 22.5}" text-anchor="middle" font-family="system-ui, -apple-system, Segoe UI, sans-serif" font-size="10.5" font-weight="600" fill="${style.badgeFg}">${safeKind}</text>` +
        `<text x="${pos.x + 14}" y="${pos.y + 48}" font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace" font-size="12.5" font-weight="500" fill="#f8fafc">${safeDisplayLabel}</text>` +
        `</g>`
    );
  }

  return [
    `<svg viewBox="0 0 ${totalWidth} ${totalHeight}" width="${totalWidth}" height="${totalHeight}" role="img" aria-label="AsyncVet Blocking Call Graph">`,
    `  <defs>`,
    `    <marker id="av-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">`,
    `      <path d="M 0 1 L 10 5 L 0 9 z" fill="#94a3b8" />`,
    `    </marker>`,
    `  </defs>`,
    `  <g class="av-edges">${edgeParts.join("")}</g>`,
    `  <g class="av-nodes">${nodeParts.join("")}</g>`,
    `</svg>`,
  ].join("\n");
}

export interface BuildGraphHtmlOptions {
  title: string;
  nonce: string;
  cspSource?: string;
}

/**
 * Builds the complete offline Webview HTML document with strict CSP nonces
 * and full HTML escaping for all dynamic inputs.
 */
export function buildGraphWebviewHtml(
  graph: ParsedBlockingGraph,
  options: BuildGraphHtmlOptions
): string {
  const safeNonce = escapeHtml(options.nonce);
  const safeTitle = escapeHtml(options.title);
  const safeRawMermaid = escapeHtml(graph.rawMermaid);

  const asyncCount = graph.nodes.filter((n) => n.kind === "async").length;
  const syncCount = graph.nodes.filter((n) => n.kind === "sync").length;
  const blockingCount = graph.nodes.filter((n) => n.kind === "blocking").length;

  const csp = `default-src 'none'; style-src 'nonce-${safeNonce}'; script-src 'nonce-${safeNonce}'; img-src data:;`;

  const truncationBadge = graph.truncated
    ? `<span class="pill pill-warn">Truncated</span>`
    : "";

  const mainContent =
    graph.edges.length === 0
      ? `<section class="empty-card" aria-live="polite">
          <h2>No blocking call chains detected</h2>
          <p>No direct or transitive blocking calls were found from async entrypoints in this scope.</p>
        </section>`
      : `<section class="graph-stage">
          <div class="legend" aria-label="Node Legend">
            <span class="legend-item"><span class="dot dot-async"></span>async entrypoint</span>
            <span class="legend-item"><span class="dot dot-sync"></span>sync hop</span>
            <span class="legend-item"><span class="dot dot-blocking"></span>blocking sink</span>
          </div>
          <div class="svg-scroll">
            ${renderBlockingGraphSvg(graph)}
          </div>
        </section>`;

  return `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta http-equiv="Content-Security-Policy" content="${csp}" />
  <title>${safeTitle}</title>
  <style nonce="${safeNonce}">
    :root {
      color-scheme: dark light;
      --bg: var(--vscode-editor-background, #0f172a);
      --fg: var(--vscode-editor-foreground, #e2e8f0);
      --muted: var(--vscode-descriptionForeground, #94a3b8);
      --border: var(--vscode-panel-border, #334155);
      --surface: var(--vscode-editorWidget-background, #111827);
      --code-bg: var(--vscode-textCodeBlock-background, #0b1220);
      --btn-bg: var(--vscode-button-background, #2563eb);
      --btn-fg: var(--vscode-button-foreground, #ffffff);
      --btn-hover: var(--vscode-button-hoverBackground, #1d4ed8);
      --btn2-bg: var(--vscode-button-secondaryBackground, #1e293b);
      --btn2-fg: var(--vscode-button-secondaryForeground, #e2e8f0);
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 20px;
      background: var(--bg);
      color: var(--fg);
      font-family: var(--vscode-font-family, system-ui, -apple-system, Segoe UI, sans-serif);
      font-size: 13px;
      line-height: 1.5;
    }
    .toolbar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding: 14px 16px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      margin-bottom: 16px;
    }
    .title-block h1 {
      margin: 0 0 6px 0;
      font-size: 16px;
      font-weight: 600;
    }
    .summary {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
    }
    .pill {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 2px 9px;
      border-radius: 999px;
      font-size: 11.5px;
      font-weight: 600;
      border: 1px solid var(--border);
      background: rgba(148, 163, 184, 0.12);
    }
    .pill-async { border-color: rgba(59, 130, 246, 0.45); color: #93c5fd; }
    .pill-sync { border-color: rgba(245, 158, 11, 0.45); color: #fcd34d; }
    .pill-blocking { border-color: rgba(239, 68, 68, 0.45); color: #fca5a5; }
    .pill-warn { border-color: rgba(245, 158, 11, 0.65); background: rgba(245, 158, 11, 0.18); color: #fde68a; }
    .actions {
      display: flex;
      gap: 8px;
      align-items: center;
    }
    button {
      cursor: pointer;
      border: 1px solid transparent;
      border-radius: 6px;
      padding: 6px 12px;
      font-size: 12.5px;
      font-weight: 500;
      background: var(--btn-bg);
      color: var(--btn-fg);
    }
    button:hover { background: var(--btn-hover); }
    button.secondary {
      background: var(--btn2-bg);
      color: var(--btn2-fg);
      border-color: var(--border);
    }
    .graph-stage, .empty-card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 16px;
      margin-bottom: 16px;
    }
    .legend {
      display: flex;
      flex-wrap: wrap;
      gap: 16px;
      margin-bottom: 12px;
      color: var(--muted);
      font-size: 12px;
    }
    .legend-item {
      display: inline-flex;
      align-items: center;
      gap: 6px;
    }
    .dot {
      width: 9px;
      height: 9px;
      border-radius: 50%;
      display: inline-block;
    }
    .dot-async { background: #3b82f6; }
    .dot-sync { background: #f59e0b; }
    .dot-blocking { background: #ef4444; }
    .svg-scroll {
      overflow: auto;
      border: 1px solid var(--border);
      border-radius: 8px;
      background: #0b1220;
      padding: 8px;
    }
    .empty-card {
      text-align: center;
      padding: 36px 20px;
    }
    .empty-card h2 {
      margin: 0 0 8px 0;
      font-size: 15px;
    }
    .empty-card p {
      margin: 0;
      color: var(--muted);
    }
    details.mermaid-raw {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 10px 14px;
    }
    details.mermaid-raw summary {
      cursor: pointer;
      font-weight: 600;
      color: var(--muted);
    }
    details.mermaid-raw pre {
      margin: 10px 0 0 0;
      padding: 12px;
      border-radius: 6px;
      background: var(--code-bg);
      overflow-x: auto;
      font-family: var(--vscode-editor-font-family, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace);
      font-size: 12px;
    }
  </style>
</head>
<body>
  <header class="toolbar">
    <div class="title-block">
      <h1>${safeTitle}</h1>
      <div class="summary">
        <span class="pill pill-async">${asyncCount} async entrypoints</span>
        <span class="pill pill-sync">${syncCount} sync hops</span>
        <span class="pill pill-blocking">${blockingCount} blocking sinks</span>
        ${truncationBadge}
      </div>
    </div>
    <div class="actions">
      <button type="button" id="av-refresh-btn">Refresh</button>
      <button type="button" id="av-copy-btn" class="secondary">Copy Mermaid</button>
    </div>
  </header>

  ${mainContent}

  <details class="mermaid-raw">
    <summary>Raw Mermaid Source</summary>
    <pre><code>${safeRawMermaid}</code></pre>
  </details>

  <script nonce="${safeNonce}">
    (function () {
      const vscode = typeof acquireVsCodeApi === "function" ? acquireVsCodeApi() : null;
      const refreshBtn = document.getElementById("av-refresh-btn");
      const copyBtn = document.getElementById("av-copy-btn");
      if (refreshBtn && vscode) {
        refreshBtn.addEventListener("click", function () {
          vscode.postMessage({ type: "refresh" });
        });
      }
      if (copyBtn && vscode) {
        copyBtn.addEventListener("click", function () {
          vscode.postMessage({ type: "copyMermaid" });
        });
      }
    })();
  </script>
</body>
</html>`;
}
