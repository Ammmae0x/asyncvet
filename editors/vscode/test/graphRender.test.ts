import test from "node:test";
import assert from "node:assert/strict";
import {
  buildGraphWebviewHtml,
  escapeHtml,
  parseBlockingMermaid,
  renderBlockingGraphSvg,
} from "../src/graphRender";

test("escapeHtml escapes &, <, >, \", and '", () => {
  const input = `& < > " '`;
  assert.equal(escapeHtml(input), "&amp; &lt; &gt; &quot; &#39;");
});

test("parseBlockingMermaid parses multi-hop Mermaid with labeled/unlabeled edges and truncation", () => {
  const mermaid = [
    "flowchart LR",
    '  n0(("[async] app.endpoint"))',
    '  n1["[sync] helpers.sync_helper"]',
    '  n2[["[blocking] time.sleep"]]',
    '  n3(("[async] &lt;module&gt;.worker"))',
    "  n0 --> n1",
    '  n1 -->|"blocking_call"| n2',
    '  n3 -->|"to_thread"| n1',
    "  %% Output truncated to maximum edge limit",
  ].join("\n");

  const parsed = parseBlockingMermaid(mermaid);

  assert.equal(parsed.truncated, true);
  assert.equal(parsed.rawMermaid, mermaid);
  assert.deepEqual(parsed.nodes, [
    { id: "n0", kind: "async", label: "app.endpoint" },
    { id: "n1", kind: "sync", label: "helpers.sync_helper" },
    { id: "n2", kind: "blocking", label: "time.sleep" },
    { id: "n3", kind: "async", label: "<module>.worker" },
  ]);
  assert.deepEqual(parsed.edges, [
    { source: "n0", target: "n1" },
    { source: "n1", target: "n2", label: "blocking_call" },
    { source: "n3", target: "n1", label: "to_thread" },
  ]);
});

test("parseBlockingMermaid handles empty flowchart LR cleanly", () => {
  const parsed = parseBlockingMermaid("flowchart LR");
  assert.equal(parsed.nodes.length, 0);
  assert.equal(parsed.edges.length, 0);
  assert.equal(parsed.truncated, false);
  assert.equal(renderBlockingGraphSvg(parsed), "");
});

test("renderBlockingGraphSvg renders valid SVG with badges, accents, viewBox, and paths", () => {
  const mermaid = [
    "flowchart LR",
    '  n0(("[async] api.handle_request"))',
    '  n1["[sync] db.query_sync"]',
    '  n2[["[blocking] socket.recv"]]',
    "  n0 --> n1",
    '  n1 -->|"via_pool"| n2',
  ].join("\n");

  const parsed = parseBlockingMermaid(mermaid);
  const svg = renderBlockingGraphSvg(parsed);

  assert.match(svg, /^<svg\b[^>]*viewBox="0 0 \d+ \d+"/);
  assert.ok(svg.includes('<marker id="av-arrow"'));
  assert.ok(svg.includes("<path "));
  assert.ok(svg.includes("api.handle_request"));
  assert.ok(svg.includes("db.query_sync"));
  assert.ok(svg.includes("socket.recv"));
  assert.ok(svg.includes("via_pool"));
  assert.ok(svg.includes(">async<"));
  assert.ok(svg.includes(">sync<"));
  assert.ok(svg.includes(">blocking<"));
  assert.ok(svg.includes("#3b82f6"));
  assert.ok(svg.includes("#f59e0b"));
  assert.ok(svg.includes("#ef4444"));
});

test("renderBlockingGraphSvg handles cyclic edges without infinite recursion", () => {
  const mermaid = [
    "flowchart LR",
    '  n0(("[async] entry"))',
    '  n1["[sync] helper_a"]',
    '  n2["[sync] helper_b"]',
    '  n3[["[blocking] time.sleep"]]',
    "  n0 --> n1",
    "  n1 --> n2",
    "  n2 --> n1",
    "  n2 --> n3",
  ].join("\n");

  const svg = renderBlockingGraphSvg(parseBlockingMermaid(mermaid));
  assert.ok(svg.startsWith("<svg "));
  assert.ok(svg.includes("helper_a"));
  assert.ok(svg.includes("time.sleep"));
});

test("buildGraphWebviewHtml renders empty-state card when edges are empty", () => {
  const parsed = parseBlockingMermaid("flowchart LR");
  const html = buildGraphWebviewHtml(parsed, {
    title: "AsyncVet Blocking Graph",
    nonce: "test-nonce-123",
  });

  assert.ok(html.includes("No blocking call chains detected"));
  assert.ok(!html.includes('id="av-arrow"'));
});

test("buildGraphWebviewHtml enforces strict CSP nonce, zero external URLs, and no inline onclick", () => {
  const mermaid = [
    "flowchart LR",
    '  n0(("[async] app.main"))',
    '  n1[["[blocking] time.sleep"]]',
    "  n0 --> n1",
    "  %% Output truncated to maximum edge limit",
  ].join("\n");

  const nonce = "abcDEF123+/=";
  const html = buildGraphWebviewHtml(parseBlockingMermaid(mermaid), {
    title: "Blocking Call Graph: app.py",
    nonce,
  });

  const expectedCsp =
    `default-src 'none'; style-src 'nonce-${nonce}'; script-src 'nonce-${nonce}'; img-src data:;`;
  assert.ok(html.includes(`<meta http-equiv="Content-Security-Policy" content="${expectedCsp}" />`));
  assert.ok(html.includes(`<style nonce="${nonce}">`));
  assert.ok(html.includes(`<script nonce="${nonce}">`));
  assert.ok(html.includes("1 async entrypoints"));
  assert.ok(html.includes("0 sync hops"));
  assert.ok(html.includes("1 blocking sinks"));
  assert.ok(html.includes("Truncated"));
  assert.ok(html.includes('id="av-refresh-btn"'));
  assert.ok(html.includes('id="av-copy-btn"'));
  assert.ok(html.includes("<pre><code>"));

  const lower = html.toLowerCase();
  assert.ok(!lower.includes("https://"));
  assert.ok(!lower.includes("http://"));
  assert.ok(!lower.includes("cdn"));
  assert.ok(!lower.includes("onclick="));
});

test("buildGraphWebviewHtml escapes XSS payloads in node labels, edge labels, and title", () => {
  const xssScript = "<script>alert(1)</script>";
  const xssAttr = '"><svg onload=alert(1)>';
  const mermaid = [
    "flowchart LR",
    `  n0(("[async] ${xssScript}"))`,
    `  n1["[sync] ${xssAttr}"]`,
    `  n2[["[blocking] time.sleep & <wait>"]]`,
    `  n0 -->|"${xssScript}"| n1`,
    `  n1 -->|"${xssAttr}"| n2`,
  ].join("\n");

  const parsed = parseBlockingMermaid(mermaid);
  const html = buildGraphWebviewHtml(parsed, {
    title: `Graph ${xssScript} ${xssAttr}`,
    nonce: "secure-nonce-xyz",
  });

  assert.ok(!html.includes("<script>alert"));
  assert.ok(!html.includes("<svg onload=alert"));
  assert.ok(!html.includes('"><svg'));
  assert.ok(html.includes("&lt;script&gt;alert(1)&lt;/script&gt;"));
  assert.ok(html.includes("&quot;&gt;&lt;svg onload=alert(1)&gt;"));
  assert.ok(html.includes("time.sleep &amp; &lt;wait&gt;"));
});
