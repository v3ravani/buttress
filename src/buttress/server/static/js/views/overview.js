/**
 * Overview Workspace View — Rich Bento Grid covering Architecture Graph, Subsystem Stability,
 * Coupled Hubs, Contract Policies & Violations, Baseline Drift & Git Impact.
 */
import { API } from "../core/api.js";
import { store } from "../core/state.js";
import { emptyStateHtml, escapeHtml, mountProgressLoader, severityDotHtml } from "../core/dom.js";
import { computeClusteredLayout, detectSubpackageSplitRoots, resolveNodeGroup } from "../graph/layout.js";
import { renderGraphSvg } from "../graph/renderer.js";
import { GraphCanvasController } from "../graph/canvas.js";

export async function renderOverview(container, { isStale, onCleanup }) {
  container.innerHTML = `
    <div class="page-header-bar">
      <div>
        <h1 class="page-title">Architecture Overview</h1>
        <p class="page-subtitle">Workspace health, subsystem coupling distribution, contract coverage, and verification telemetry.</p>
      </div>
      <div class="page-actions">
        <button id="ov-open-graph" class="btn btn-secondary btn-sm" type="button">Explore Graph</button>
        <button id="ov-open-remediation" class="btn btn-primary btn-sm" type="button">Open Remediation</button>
      </div>
    </div>

    <div id="ov-loading-strip"></div>

    <div class="kpi-grid" id="ov-kpi-grid">
      <div class="kpi-card"><span class="kpi-label">Modules</span><span class="kpi-value">—</span></div>
      <div class="kpi-card"><span class="kpi-label">Contract Compliance</span><span class="kpi-value">—</span></div>
      <div class="kpi-card"><span class="kpi-label">Cycle-Free Modules</span><span class="kpi-value">—</span></div>
      <div class="kpi-card"><span class="kpi-label">Contracts &amp; Rules</span><span class="kpi-value">—</span></div>
    </div>

    <div class="bento-grid-2">
      <div class="panel">
        <div class="panel-header">
          <span class="panel-title">Architecture Topology</span>
          <button id="ov-link-arch" class="btn btn-secondary btn-sm" type="button">Open Canvas</button>
        </div>
        <div class="graph-canvas-wrap" id="ov-graph-wrap" style="height: 320px; min-height: 290px;">
          <svg id="ov-graph-svg" class="graph-svg" aria-label="Architecture graph preview"></svg>
        </div>
      </div>

      <div class="panel">
        <div class="panel-header">
          <span class="panel-title">Subsystem Stability Breakdown</span>
          <span class="panel-meta" id="ov-cycle-density">I = Ce / (Ca + Ce)</span>
        </div>
        <div class="panel-body" id="ov-health-body">
          <div class="text-muted">Computing instability distribution…</div>
        </div>
      </div>
    </div>

    <div class="bento-grid-3">
      <div class="panel">
        <div class="panel-header">
          <span class="panel-title">Highest Coupled Modules</span>
          <button id="ov-link-inspector" class="btn btn-secondary btn-sm" type="button">Inspector</button>
        </div>
        <div id="ov-hubs-body" class="panel-body text-muted">Ranking module connectivity…</div>
      </div>

      <div class="panel">
        <div class="panel-header">
          <span class="panel-title" id="ov-rules-title">Policies &amp; Violations</span>
          <button id="ov-link-violations" class="btn btn-secondary btn-sm" type="button">View All</button>
        </div>
        <div id="ov-violations-body" class="panel-body text-muted">Evaluating contracts…</div>
      </div>

      <div class="panel">
        <div class="panel-header">
          <span class="panel-title">Verification &amp; Drift</span>
          <button id="ov-link-baselines" class="btn btn-secondary btn-sm" type="button">Baselines</button>
        </div>
        <div id="ov-activity-body" class="panel-body text-muted">Loading workspace activity…</div>
      </div>
    </div>
  `;

  document.getElementById("ov-open-graph").addEventListener("click", () => store.navigate("architecture"));
  document.getElementById("ov-link-arch").addEventListener("click", () => store.navigate("architecture"));
  document.getElementById("ov-open-remediation").addEventListener("click", () => store.navigate("remediation"));
  document.getElementById("ov-link-inspector").addEventListener("click", () => store.navigate("inspector"));
  document.getElementById("ov-link-violations").addEventListener("click", () => store.navigate("violations"));
  document.getElementById("ov-link-baselines").addEventListener("click", () => store.navigate("baselines"));

  const loaderHost = document.getElementById("ov-loading-strip");
  const loader = mountProgressLoader(loaderHost, "Aggregating architecture & verification metrics…");
  onCleanup?.(() => loader.stop());

  let project, graph, health, checkRes, contractsRes, auditRes, diffRes, impactRes, historyRes;
  try {
    [project, graph, health, checkRes, contractsRes, auditRes, diffRes, impactRes, historyRes] =
      await Promise.all([
        store.ensureProject(),
        store.ensureGraph(),
        store.ensureHealth(),
        store.ensureCheck(),
        store.ensureContracts().catch(() => ({ contracts: [] })),
        API.auditContracts().catch(() => null),
        API.getBaselineDiff().catch(() => null),
        API.getTestImpact().catch(() => null),
        API.getRemediationHistory().catch(() => ({ transactions: [] })),
      ]);
    loader.done();
  } finally {
    loader.stop();
  }
  if (isStale()) return;
  if (loaderHost) loaderHost.innerHTML = "";

  const nodes = graph?.nodes || [];
  const totalModules = Math.max(1, project?.total_modules || nodes.length || 1);
  const totalEdges = project?.total_edges ?? (graph?.edges || []).length;
  const activeCount = checkRes?.active_count ?? 0;
  const suppressedCount = checkRes?.suppressed_count ?? 0;
  const cyclicNodes = health?.cyclic_nodes_count ?? 0;
  const acyclicPct = Math.max(0, Math.round(((totalModules - cyclicNodes) / totalModules) * 100));
  const violatingModulesCount = new Set(
    (checkRes?.active_violations || []).map((v) => v.importer).filter(Boolean)
  ).size;
  const compliancePct = Math.max(0, Math.round(((totalModules - violatingModulesCount) / totalModules) * 100));
  const avgFanOut = totalModules > 0 ? (totalEdges / totalModules).toFixed(1) : "0.0";

  // Row 1: 4 Rich KPI Cards
  const kpiGrid = document.getElementById("ov-kpi-grid");
  kpiGrid.innerHTML = `
    <div class="kpi-card">
      <span class="kpi-label">Modules &amp; Topology</span>
      <span class="kpi-value">${project?.total_modules ?? nodes.length}</span>
      <span class="kpi-sub">${totalEdges} edges &middot; ${avgFanOut} avg imports/module</span>
    </div>
    <div class="kpi-card">
      <span class="kpi-label">Contract Compliance</span>
      <span class="kpi-value ${activeCount > 0 ? "text-err" : "text-pass"}">${compliancePct}%</span>
      <span class="kpi-sub">${activeCount} active violation${activeCount === 1 ? "" : "s"} &middot; ${suppressedCount} suppressed</span>
    </div>
    <div class="kpi-card">
      <span class="kpi-label">Cycle-Free Integrity</span>
      <span class="kpi-value ${(project?.cycles_count || 0) > 0 ? "text-warn" : "text-pass"}">${acyclicPct}%</span>
      <span class="kpi-sub">${project?.cycles_count ?? 0} cycles (${cyclicNodes} modules affected)</span>
    </div>
    <div class="kpi-card">
      <span class="kpi-label">Contracts &amp; Audit</span>
      <span class="kpi-value">${project?.total_contracts ?? (contractsRes?.contracts || []).length}</span>
      <span class="kpi-sub">${auditRes ? (auditRes.healthy ? "Rule audit healthy" : "Audit warnings present") : "Boundaries enforced"}</span>
    </div>
  `;

  // Row 2 Left: Multi-Container Graph Preview
  const graphWrap = document.getElementById("ov-graph-wrap");
  const graphSvg = document.getElementById("ov-graph-svg");
  if (nodes.length > 0) {
    const layout = computeClusteredLayout(graph, { groupBy: "auto" });
    renderGraphSvg(graphSvg, layout, {
      interactive: true,
      focusEdgesOnly: (graph.edges || []).length > 120,
    });
    const overviewGraph = new GraphCanvasController(graphWrap, graphSvg, layout, {
      onSelectNode: (moduleId) => store.navigate("inspector", { moduleId }),
    });
    onCleanup?.(() => overviewGraph.destroy());
  } else {
    graphWrap.innerHTML = emptyStateHtml("No Modules Indexed", "No Python modules were discovered in configured source roots.");
  }

  // Row 2 Right: Subsystem Stability Breakdown (subpackage-aware so single-root repos show real granularity)
  const cyclePct = ((health?.cycle_density || 0) * 100).toFixed(1);
  document.getElementById("ov-cycle-density").textContent = `Cycle density: ${cyclePct}%`;
  const splitRoots = detectSubpackageSplitRoots(nodes);
  const subStats = new Map();
  for (const n of nodes) {
    const grp = resolveNodeGroup(n, "auto", splitRoots);
    const cur = subStats.get(grp) || { ca: 0, ce: 0, count: 0 };
    cur.ca += n.afferent_ca || 0;
    cur.ce += n.efferent_ce || 0;
    cur.count += 1;
    subStats.set(grp, cur);
  }

  const rankedSubs = Array.from(subStats.entries()).sort((a, b) => b[1].count - a[1].count || a[0].localeCompare(b[0]));
  const healthBody = document.getElementById("ov-health-body");
  if (rankedSubs.length === 0) {
    healthBody.innerHTML = emptyStateHtml("No Subsystem Metrics", "Scan a multi-module project to compute stability metrics.");
  } else {
    healthBody.innerHTML = `
      <div style="display:flex; flex-direction:column; gap:10px; max-height:288px; overflow-y:auto;">
        ${rankedSubs
          .slice(0, 9)
          .map(([grp, s]) => {
            const inst = s.ca + s.ce > 0 ? s.ce / (s.ca + s.ce) : 0;
            const pct = Math.round(inst * 100);
            return `
            <div>
              <div style="display:flex; justify-content:space-between; font-size:12px; margin-bottom:4px; gap:8px;">
                <span class="mono text-strong truncate" style="font-weight:500;">${escapeHtml(grp)} (${s.count})</span>
                <span class="mono text-secondary" style="flex-shrink:0;">${pct}% instability &middot; Ca ${s.ca} / Ce ${s.ce}</span>
              </div>
              <div class="bar-track" title="Instability ${pct}%">
                <div class="bar-fill" style="width:${pct}%;"></div>
              </div>
            </div>
          `;
          })
          .join("")}
      </div>
    `;
  }

  // Row 3 Col 1: Highest Coupled Modules (Hubs)
  const hubsBody = document.getElementById("ov-hubs-body");
  const topHubs = nodes
    .slice()
    .sort((a, b) => (b.afferent_ca + b.efferent_ce) - (a.afferent_ca + a.efferent_ce) || a.id.localeCompare(b.id))
    .slice(0, 5);
  if (topHubs.length === 0) {
    hubsBody.innerHTML = emptyStateHtml("No Modules", "Scan workspace to rank module coupling.");
  } else {
    hubsBody.style.padding = "0";
    hubsBody.innerHTML = `
      <div class="table-scroll">
        <table class="data-table">
          <thead><tr><th scope="col">Module</th><th scope="col">Ca / Ce</th><th scope="col" style="text-align:right;">I%</th></tr></thead>
          <tbody>
            ${topHubs
              .map((m) => {
                const instPct = Math.round((m.instability || 0) * 100);
                return `
                <tr class="ov-hub-row" data-mod="${escapeHtml(m.id)}" style="cursor:pointer;">
                  <td class="mono text-strong truncate" style="max-width:170px;" title="${escapeHtml(m.id)}">${escapeHtml(m.id)}</td>
                  <td class="mono text-secondary">${m.afferent_ca} / ${m.efferent_ce}</td>
                  <td class="mono text-strong" style="text-align:right;">${instPct}%</td>
                </tr>
              `;
              })
              .join("")}
          </tbody>
        </table>
      </div>
    `;
    hubsBody.querySelectorAll(".ov-hub-row").forEach((row) => {
      row.addEventListener("click", () => store.navigate("inspector", { moduleId: row.getAttribute("data-mod") }));
    });
  }

  // Row 3 Col 2: Top Active Violations or Active Contracts Summary
  const violationsBody = document.getElementById("ov-violations-body");
  const topViolations = (checkRes?.active_violations || []).slice(0, 5);
  const declaredContracts = (contractsRes?.contracts || []).slice(0, 5);

  if (topViolations.length > 0) {
    document.getElementById("ov-rules-title").textContent = "Top Active Violations";
    violationsBody.style.padding = "0";
    violationsBody.innerHTML = `
      <div class="table-scroll">
        <table class="data-table">
          <thead><tr><th scope="col">Severity</th><th scope="col">Rule</th><th scope="col" style="text-align:right;">View</th></tr></thead>
          <tbody>
            ${topViolations
              .map(
                (v) => `
              <tr>
                <td>${severityDotHtml(v.severity)}</td>
                <td class="mono text-strong">${escapeHtml(v.rule_name)}<div class="text-muted truncate" style="font-size:11px; max-width:175px;">${escapeHtml(v.importer || v.location?.file || v.dependency_chain?.[0] || "—")}</div></td>
                <td style="text-align:right;"><button class="btn btn-secondary btn-sm ov-inspect-v" data-vid="${escapeHtml(v.id)}" type="button">Inspect</button></td>
              </tr>
            `
              )
              .join("")}
          </tbody>
        </table>
      </div>
    `;
    violationsBody.querySelectorAll(".ov-inspect-v").forEach((btn) => {
      btn.addEventListener("click", () => store.navigate("violations", { findingId: btn.getAttribute("data-vid") }));
    });
  } else if (declaredContracts.length > 0) {
    document.getElementById("ov-rules-title").textContent = `Enforced Contracts (${contractsRes.contracts.length})`;
    violationsBody.style.padding = "0";
    violationsBody.innerHTML = `
      <div class="table-scroll">
        <table class="data-table">
          <thead><tr><th scope="col">Contract</th><th scope="col">Type</th><th scope="col" style="text-align:right;">Status</th></tr></thead>
          <tbody>
            ${declaredContracts
              .map(
                (c) => `
              <tr>
                <td class="mono text-strong">${escapeHtml(c.name)}</td>
                <td class="mono text-secondary">${escapeHtml(c.type)}</td>
                <td style="text-align:right;"><span class="status-indicator pass"><span class="status-dot"></span>Passing</span></td>
              </tr>
            `
              )
              .join("")}
          </tbody>
        </table>
      </div>
    `;
  } else {
    document.getElementById("ov-rules-title").textContent = "Contracts & Policy Coverage";
    violationsBody.innerHTML = emptyStateHtml(
      "Zero Active Violations",
      "No custom contract violations found. Add boundary rules in Contracts or inspect module policies."
    );
  }

  // Row 3 Col 3: Verification, Baseline Drift & Git Impact
  const activityBody = document.getElementById("ov-activity-body");
  const nonGitFallback = impactRes?.is_git === false && impactRes.all_tests_triggered;
  const testCount = impactRes?.impacted_tests?.length ?? 0;
  const impactedCount = (impactRes?.impacted_modules || []).length;
  const impactPct = impactRes?.all_tests_triggered ? 100 : Math.min(100, Math.round((impactedCount / totalModules) * 100));
  const txs = (historyRes?.transactions || []).slice(0, 3);

  const impactSummary = nonGitFallback
    ? '<div class="text-strong" style="margin-bottom:12px;">All tests (non-Git fallback)</div>'
    : `
    <div style="margin-bottom:12px;">
      <div style="display:flex; justify-content:space-between; font-size:12px; margin-bottom:4px;">
        <span class="text-secondary">Working Tree Blast Radius</span>
        <span class="mono text-strong" style="font-weight:600;">${impactPct}%</span>
      </div>
      <div class="bar-track"><div class="bar-fill ${impactPct > 50 ? "warn" : ""}" style="width:${impactPct}%;"></div></div>
    </div>`;

  activityBody.innerHTML = `
    ${impactSummary}
    <div class="kv-list">
      <div class="kv-row">
        <span class="kv-key">Baseline Drift</span>
        <span class="kv-val ${diffRes?.has_drift ? "text-err" : "text-pass"}">
          ${diffRes ? (diffRes.has_drift ? `${diffRes.new_violations_count} New` : "In Sync") : "Unavailable"}
        </span>
      </div>
      <div class="kv-row">
        <span class="kv-key">Affected Tests</span>
        <span class="kv-val mono">${nonGitFallback ? "All tests" : `${testCount} file${testCount === 1 ? "" : "s"}`}</span>
      </div>
      <div class="kv-row">
        <span class="kv-key">Remediation Transactions</span>
        <span class="kv-val mono">${(historyRes?.transactions || []).length}</span>
      </div>
    </div>
    ${
      txs.length > 0
        ? `<div style="margin-top:10px; padding-top:8px; border-top:1px solid var(--border-subtle); font-size:11.5px;">
            ${txs.map((t) => `<div class="mono truncate text-secondary">${escapeHtml(t.tx_id)} (${(t.modified_files || []).length} files)</div>`).join("")}
          </div>`
        : ""
    }
  `;
}
