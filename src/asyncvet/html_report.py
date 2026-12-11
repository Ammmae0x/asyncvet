"""Self-contained, offline, XSS-hardened interactive HTML engineering dashboard."""

from __future__ import annotations

import html
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from asyncvet import __version__
from asyncvet.audit import AuditReport, build_audit_report
from asyncvet.config import AsyncVetConfig
from asyncvet.models import AnalysisReport, Diagnostic, Severity
from asyncvet.rules import RULE_MAP
from asyncvet.suppressions import SuppressionAuditReport, collect_suppressions


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _rel_path(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _read_snippet(
    file_path: Path,
    target_line: int,
    cache: dict[Path, list[str]],
    *,
    context: int = 2,
) -> list[tuple[int, str, bool]]:
    if file_path not in cache:
        try:
            cache[file_path] = file_path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            cache[file_path] = []
    lines = cache[file_path]
    if not lines or target_line < 1:
        return []
    start = max(1, target_line - context)
    end = min(len(lines), target_line + context)
    return [(lineno, lines[lineno - 1], lineno == target_line) for lineno in range(start, end + 1)]


def _compute_suppression_summary(
    report: AnalysisReport,
    audit: AuditReport,
) -> tuple[int, int, int, int]:
    """Return `(total, used, unused, unexplained)` without re-running analysis unnecessarily."""
    if report._index is not None:
        supp_report: SuppressionAuditReport = collect_suppressions(
            (),
            config=AsyncVetConfig(warn_unused_ignores=True),
            root=report.root,
            report=report,
        )
        return (
            supp_report.total,
            supp_report.used,
            supp_report.unused,
            supp_report.unexplained,
        )
    return (audit.suppressions, audit.suppressions, 0, 0)


def _render_call_chain(diag: Diagnostic, root: Path) -> str:
    if not diag.call_chain:
        return ""
    hops_html: list[str] = []
    for idx, hop in enumerate(diag.call_chain):
        rel = _rel_path(hop.location.file, root)
        kind_cls = _esc(hop.kind)
        expr = f" <code>{_esc(hop.expression)}</code>" if hop.expression else ""
        arrow = '<span class="hop-arrow" aria-hidden="true">-&gt;</span>' if idx > 0 else ""
        hops_html.append(
            f"{arrow}"
            f'<div class="hop-node hop-{kind_cls}">'
            f'<span class="hop-badge">{_esc(hop.kind)}</span>'
            f'<span class="hop-sym">{_esc(hop.symbol)}</span>'
            f'<span class="hop-loc">{_esc(rel)}:{hop.location.line}</span>'
            f"{expr}"
            f"</div>"
        )
    return (
        '<details class="call-chain">'
        f"<summary>Call chain ({len(diag.call_chain)} hop(s))</summary>"
        f'<div class="chain-flow">{"".join(hops_html)}</div>'
        "</details>"
    )


def _render_snippet_block(diag: Diagnostic, cache: dict[Path, list[str]]) -> str:
    rows = _read_snippet(diag.location.file, diag.location.line, cache)
    if not rows:
        return ""
    rendered_lines: list[str] = []
    for lineno, text, is_target in rows:
        row_cls = "code-line target-line" if is_target else "code-line"
        rendered_lines.append(
            f'<div class="{row_cls}">'
            f'<span class="ln">{lineno:>4}</span>'
            f'<span class="src">{_esc(text)}</span>'
            "</div>"
        )
    return f'<div class="snippet" aria-label="Source snippet">{"".join(rendered_lines)}</div>'


def _render_finding_card(
    diag: Diagnostic,
    *,
    root: Path,
    snippet_cache: dict[Path, list[str]],
) -> str:
    rel = _rel_path(diag.location.file, root)
    sev = diag.severity.value
    rule_id = diag.rule_id
    rule_spec = RULE_MAP.get(rule_id)
    guidance = diag.suggestion or (rule_spec.summary if rule_spec else "")
    symbol_html = f'<span class="pill sym">{_esc(diag.symbol)}</span>' if diag.symbol else ""
    qual_html = (
        f'<span class="pill fn">{_esc(diag.enclosing_qualname)}</span>'
        if diag.enclosing_qualname
        else ""
    )
    chain_text = " ".join(
        f"{h.symbol} {h.expression} {_rel_path(h.location.file, root)}" for h in diag.call_chain
    )
    search_blob = (
        f"{rule_id} {diag.rule_name} {sev} {rel} {diag.message} "
        f"{diag.symbol or ''} {diag.enclosing_qualname} {chain_text}"
    ).lower()

    guidance_html = (
        f'<div class="guidance"><strong>Fix guidance:</strong> {_esc(guidance)}</div>'
        if guidance
        else ""
    )
    return (
        f'<article class="finding sev-{_esc(sev)}" '
        f'data-severity="{_esc(sev)}" '
        f'data-rule="{_esc(rule_id)}" '
        f'data-file="{_esc(rel)}" '
        f'data-search="{_esc(search_blob)}">'
        '<div class="finding-head">'
        f'<span class="sev-badge sev-{_esc(sev)}">{_esc(sev.upper())}</span>'
        f'<span class="rule-badge">{_esc(rule_id)}</span>'
        f'<span class="rule-name">{_esc(diag.rule_name)}</span>'
        f'<span class="location">{_esc(rel)}:{diag.location.line}:{diag.location.col}</span>'
        f"{qual_html}"
        f"{symbol_html}"
        "</div>"
        f'<p class="message">{_esc(diag.message)}</p>'
        f"{_render_snippet_block(diag, snippet_cache)}"
        f"{_render_call_chain(diag, root)}"
        f"{guidance_html}"
        "</article>"
    )


def render_html_report(
    report: AnalysisReport,
    diagnostics: Sequence[Diagnostic],
    *,
    baseline_suppressed: int | None = None,
    baseline_resolved: int | None = None,
) -> str:
    """Render a self-contained offline interactive HTML dashboard."""
    scoped_report = replace(report, diagnostics=tuple(diagnostics))
    audit = build_audit_report((), report=scoped_report, root=report.root)
    supp_total, supp_used, supp_unused, supp_unexplained = _compute_suppression_summary(
        scoped_report, audit
    )

    error_count = sum(1 for d in diagnostics if d.severity is Severity.ERROR)
    warning_count = sum(1 for d in diagnostics if d.severity is Severity.WARNING)
    info_count = sum(1 for d in diagnostics if d.severity is Severity.INFO)

    rule_counts: dict[str, int] = defaultdict(int)
    for diag in diagnostics:
        rule_counts[diag.rule_id] += 1
    rule_chips = "".join(
        f'<button type="button" class="chip rule-chip" data-rule-filter="{_esc(rid)}">'
        f'{_esc(rid)} <span class="cnt">{count}</span></button>'
        for rid, count in sorted(rule_counts.items())
    )

    if audit.recommendations:
        top_rec = audit.recommendations[0]
        hotspot_html = (
            f'<div class="kpi-val">{_esc(top_rec.symbol)}</div>'
            f'<div class="kpi-sub">{_esc(top_rec.location)} · '
            f"resolves {top_rec.resolved_violations} "
            f"(+{top_rec.estimated_score_gain:.1f} pts)</div>"
        )
    else:
        hotspot_html = (
            '<div class="kpi-val">None</div><div class="kpi-sub">No blocking hotspots</div>'
        )

    baseline_card = ""
    if baseline_suppressed is not None:
        resolved = baseline_resolved or 0
        baseline_card = (
            '<div class="kpi-card">'
            '<div class="kpi-label">Baseline Ratchet</div>'
            f'<div class="kpi-val">{baseline_suppressed} suppressed</div>'
            f'<div class="kpi-sub">{resolved} resolved</div>'
            "</div>"
        )

    snippet_cache: dict[Path, list[str]] = {}
    cards_html = "\n".join(
        _render_finding_card(d, root=report.root, snippet_cache=snippet_cache) for d in diagnostics
    )
    if not cards_html:
        cards_html = (
            '<div class="empty-state">No diagnostics found. Async architecture is clean!</div>'
        )

    grade_cls = _esc(audit.grade.lower())
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AsyncVet Engineering Report (v{_esc(__version__)})</title>
<style>
:root {{
  --bg: #f8fafc;
  --surface: #ffffff;
  --surface-alt: #f1f5f9;
  --text: #0f172a;
  --muted: #475569;
  --border: #e2e8f0;
  --error: #dc2626;
  --error-bg: #fef2f2;
  --warning: #d97706;
  --warning-bg: #fffbeb;
  --info: #2563eb;
  --info-bg: #eff6ff;
  --accent: #0f766e;
  --code-bg: #0f172a;
  --code-fg: #e2e8f0;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg: #0b1120;
    --surface: #111827;
    --surface-alt: #1e293b;
    --text: #f1f5f9;
    --muted: #94a3b8;
    --border: #334155;
    --error: #f87171;
    --error-bg: #450a0a;
    --warning: #fbbf24;
    --warning-bg: #451a03;
    --info: #60a5fa;
    --info-bg: #172554;
    --accent: #2dd4bf;
    --code-bg: #020617;
    --code-fg: #e2e8f0;
  }}
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0;
  font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.5;
}}
.container {{ max-width: 1200px; margin: 0 auto; padding: 1.5rem; }}
header {{
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline;
  border-bottom: 1px solid var(--border); padding-bottom: 1rem; margin-bottom: 1.25rem;
}}
h1 {{ margin: 0; font-size: 1.5rem; }}
.meta {{ color: var(--muted); font-size: 0.9rem; }}
.kpi-grid {{
  display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 0.85rem; margin-bottom: 1.25rem;
}}
.kpi-card {{
  background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
  padding: 0.9rem 1rem;
}}
.kpi-label {{
  font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted);
}}
.kpi-val {{ font-size: 1.3rem; font-weight: 700; margin-top: 0.25rem; word-break: break-word; }}
.kpi-sub {{ font-size: 0.82rem; color: var(--muted); margin-top: 0.2rem; }}
.grade-a, .grade-b {{ color: #16a34a; }}
.grade-c {{ color: var(--warning); }}
.grade-d, .grade-f {{ color: var(--error); }}
.controls {{
  background: var(--surface); border: 1px solid var(--border); border-radius: 10px;
  padding: 1rem; margin-bottom: 1rem; display: flex; flex-direction: column; gap: 0.75rem;
}}
.control-row {{ display: flex; flex-wrap: wrap; gap: 0.5rem; align-items: center; }}
#search-input {{
  flex: 1 1 260px; padding: 0.5rem 0.75rem; border-radius: 6px;
  border: 1px solid var(--border); background: var(--surface-alt); color: var(--text);
}}
.pill-btn, .chip {{
  border: 1px solid var(--border); background: var(--surface-alt); color: var(--text);
  border-radius: 999px; padding: 0.3rem 0.7rem; font-size: 0.82rem; cursor: pointer;
}}
.pill-btn.active, .chip.active {{
  background: var(--accent); color: #042f2e; border-color: var(--accent); font-weight: 600;
}}
.group-heading {{
  margin: 1.25rem 0 0.5rem; font-size: 1rem; color: var(--accent);
  border-bottom: 1px solid var(--border); padding-bottom: 0.25rem;
}}
.finding {{
  background: var(--surface); border: 1px solid var(--border); border-left-width: 4px;
  border-radius: 8px; padding: 0.9rem 1rem; margin-bottom: 0.75rem;
}}
.finding.sev-error {{ border-left-color: var(--error); }}
.finding.sev-warning {{ border-left-color: var(--warning); }}
.finding.sev-info {{ border-left-color: var(--info); }}
.finding.hidden {{ display: none; }}
.finding-head {{
  display: flex; flex-wrap: wrap; gap: 0.45rem; align-items: center; font-size: 0.85rem;
}}
.sev-badge {{ font-weight: 700; font-size: 0.75rem; padding: 0.15rem 0.45rem; border-radius: 4px; }}
.sev-badge.sev-error {{ background: var(--error-bg); color: var(--error); }}
.sev-badge.sev-warning {{ background: var(--warning-bg); color: var(--warning); }}
.sev-badge.sev-info {{ background: var(--info-bg); color: var(--info); }}
.rule-badge {{ font-family: ui-monospace, monospace; font-weight: 700; }}
.rule-name {{ color: var(--muted); }}
.location {{ font-family: ui-monospace, monospace; color: var(--muted); margin-left: auto; }}
.pill {{
  background: var(--surface-alt); border: 1px solid var(--border); border-radius: 4px;
  padding: 0.1rem 0.4rem; font-family: ui-monospace, monospace; font-size: 0.78rem;
}}
.message {{ margin: 0.55rem 0; font-weight: 500; }}
.snippet {{
  background: var(--code-bg); color: var(--code-fg); border-radius: 6px; padding: 0.5rem 0.75rem;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.82rem;
  overflow-x: auto; margin: 0.5rem 0;
}}
.code-line {{ display: flex; gap: 0.75rem; white-space: pre; }}
.target-line {{ background: rgba(248, 113, 113, 0.18); font-weight: 600; }}
.ln {{ color: #64748b; user-select: none; }}
details.call-chain {{ margin: 0.5rem 0; }}
details.call-chain summary {{
  cursor: pointer; font-size: 0.85rem; color: var(--accent); font-weight: 600;
}}
.chain-flow {{
  display: flex; flex-wrap: wrap; gap: 0.45rem; align-items: center; margin-top: 0.5rem;
}}
.hop-node {{
  background: var(--surface-alt); border: 1px solid var(--border); border-radius: 6px;
  padding: 0.3rem 0.55rem; font-size: 0.8rem;
  display: flex; flex-wrap: wrap; gap: 0.35rem; align-items: center;
}}
.hop-badge {{
  font-size: 0.7rem; text-transform: uppercase; font-weight: 700; color: var(--accent);
}}
.hop-loc {{ color: var(--muted); font-family: ui-monospace, monospace; }}
.hop-arrow {{ color: var(--muted); font-weight: 700; }}
.guidance {{ font-size: 0.86rem; color: var(--muted); margin-top: 0.45rem; }}
.empty-state {{
  background: var(--surface); border: 1px solid var(--border); border-radius: 8px;
  padding: 2rem; text-align: center; color: var(--muted);
}}
</style>
</head>
<body>
<div class="container">
  <header>
    <div>
      <h1>AsyncVet Engineering Dashboard</h1>
      <div class="meta">
        Root: <code>{_esc(report.root.as_posix())}</code> · AsyncVet v{_esc(__version__)}
      </div>
    </div>
    <div class="meta" id="visible-counter">{len(diagnostics)} finding(s)</div>
  </header>

  <section class="kpi-grid">
    <div class="kpi-card">
      <div class="kpi-label">Readiness Score</div>
      <div class="kpi-val grade-{grade_cls}">{audit.score}/100 ({_esc(audit.grade)})</div>
      <div class="kpi-sub">{report.files_scanned} file(s) · {report.functions_indexed} fn(s)</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Findings Breakdown</div>
      <div class="kpi-val">{len(diagnostics)} total</div>
      <div class="kpi-sub">{error_count} error · {warning_count} warning · {info_count} info</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Top Refactor ROI Hotspot</div>
      {hotspot_html}
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Suppression Debt</div>
      <div class="kpi-val">{supp_total} inline</div>
      <div class="kpi-sub">
        {supp_used} used · {supp_unused} stale · {supp_unexplained} unexplained
      </div>
    </div>
    {baseline_card}
  </section>

  <section class="controls">
    <div class="control-row">
      <input
        id="search-input"
        type="search"
        placeholder="Search file, rule, symbol, function, or message..."
      >
      <button type="button" class="pill-btn active" data-severity="all">
        All ({len(diagnostics)})
      </button>
      <button type="button" class="pill-btn" data-severity="error">Error ({error_count})</button>
      <button type="button" class="pill-btn" data-severity="warning">
        Warning ({warning_count})
      </button>
      <button type="button" class="pill-btn" data-severity="info">Info ({info_count})</button>
    </div>
    <div class="control-row">
      <span class="meta">Group:</span>
      <button type="button" class="pill-btn active" data-group-by="none">Flat</button>
      <button type="button" class="pill-btn" data-group-by="file">By File</button>
      <button type="button" class="pill-btn" data-group-by="rule">By Rule</button>
      <span class="meta" style="margin-left:0.5rem;">Rules:</span>
      <button type="button" class="chip active" data-rule-filter="ALL">All Rules</button>
      {rule_chips}
    </div>
  </section>

  <main id="findings-container">
    {cards_html}
  </main>
</div>

<script>
(() => {{
  const container = document.getElementById("findings-container");
  const cards = Array.from(container.querySelectorAll(".finding"));
  const searchInput = document.getElementById("search-input");
  const counter = document.getElementById("visible-counter");
  let activeSeverity = "all";
  let activeRule = "ALL";
  let activeGroup = "none";

  function applyFilters() {{
    const q = (searchInput.value || "").trim().toLowerCase();
    const visible = [];
    for (const card of cards) {{
      const sevOk = activeSeverity === "all" || card.dataset.severity === activeSeverity;
      const ruleOk = activeRule === "ALL" || card.dataset.rule === activeRule;
      const searchOk = !q || (card.dataset.search || "").includes(q);
      const show = sevOk && ruleOk && searchOk;
      card.classList.toggle("hidden", !show);
      if (show) visible.push(card);
    }}
    counter.textContent = visible.length + " finding(s)";
    regroup(visible);
  }}

  function regroup(visible) {{
    if (!cards.length) return;
    container.querySelectorAll(".group-heading").forEach((el) => el.remove());
    if (activeGroup === "none") {{
      for (const card of cards) container.appendChild(card);
      return;
    }}
    const groups = new Map();
    for (const card of visible) {{
      const key = activeGroup === "file" ? card.dataset.file : card.dataset.rule;
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(card);
    }}
    for (const key of Array.from(groups.keys()).sort()) {{
      const heading = document.createElement("h4");
      heading.className = "group-heading";
      heading.textContent = key + " (" + groups.get(key).length + ")";
      container.appendChild(heading);
      for (const card of groups.get(key)) container.appendChild(card);
    }}
    for (const card of cards) {{
      if (card.classList.contains("hidden")) container.appendChild(card);
    }}
  }}

  document.querySelectorAll("[data-severity]").forEach((btn) => {{
    btn.addEventListener("click", () => {{
      document.querySelectorAll("[data-severity]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      activeSeverity = btn.dataset.severity || "all";
      applyFilters();
    }});
  }});

  document.querySelectorAll("[data-rule-filter]").forEach((btn) => {{
    btn.addEventListener("click", () => {{
      document.querySelectorAll("[data-rule-filter]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      activeRule = btn.dataset.ruleFilter || "ALL";
      applyFilters();
    }});
  }});

  document.querySelectorAll("[data-group-by]").forEach((btn) => {{
    btn.addEventListener("click", () => {{
      document.querySelectorAll("[data-group-by]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      activeGroup = btn.dataset.groupBy || "none";
      applyFilters();
    }});
  }});

  searchInput.addEventListener("input", applyFilters);
}})();
</script>
</body>
</html>
"""
