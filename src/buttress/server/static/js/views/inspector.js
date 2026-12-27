/**
 * Module Inspector View — 2-Pane Module Catalog + Tabbed Metrics, Dependencies, Dependents & Violations.
 */
import { API } from "../core/api.js";
import { store } from "../core/state.js";
import { copyToClipboard, emptyStateHtml, escapeHtml, severityDotHtml } from "../core/dom.js";

export async function renderInspector(container, { isStale }) {
  container.innerHTML = `
    <div class="page-header-bar">
      <div>
        <h1 class="page-title">Module Inspector</h1>
        <p class="page-subtitle">Deep per-module coupling metrics, outgoing dependencies, incoming dependents, and policy violations.</p>
      </div>
    </div>

    <div class="split-workbench">
      <div class="panel">
        <div class="filter-toolbar" style="flex-direction:column; align-items:stretch;">
          <input id="insp-module-search" class="input input-sm mono" type="search" placeholder="Filter modules…" aria-label="Filter modules">
        </div>
        <div id="insp-module-list" class="item-list"></div>
      </div>

      <div class="panel" id="insp-detail-panel">
        <div class="panel-body text-muted">Select a module to inspect…</div>
      </div>
    </div>
  `;

  const [graph, checkRes] = await Promise.all([store.ensureGraph(), store.ensureCheck()]);
  if (isStale()) return;

  const nodes = (graph?.nodes || []).slice().sort((a, b) => a.id.localeCompare(b.id));
  const violations = checkRes?.active_violations || [];
  let selectedId = store.get().selectedModule || (nodes[0]?.id || null);
  let currentTab = "overview";
  let selectSeq = 0;

  const listEl = document.getElementById("insp-module-list");
  const searchEl = document.getElementById("insp-module-search");
  const detailPanel = document.getElementById("insp-detail-panel");

  function renderList() {
    const q = searchEl.value.trim().toLowerCase();
    const filtered = q ? nodes.filter((n) => n.id.toLowerCase().includes(q)) : nodes;
    if (filtered.length === 0) {
      listEl.innerHTML = `<div class="panel-body text-muted">No modules match filter.</div>`;
      return;
    }
    listEl.innerHTML = filtered
      .map(
        (n) => `
      <button class="item-list-btn ${n.id === selectedId ? "active" : ""}" data-mod="${escapeHtml(n.id)}" type="button">
        <span class="mono text-strong truncate" style="font-size:12px; font-weight:500;">${escapeHtml(n.id)}</span>
        <span class="text-muted" style="font-size:11px;">I=${Number(n.instability).toFixed(2)} · Ca ${n.afferent_ca} · Ce ${n.efferent_ce}</span>
      </button>
    `
      )
      .join("");
    listEl.querySelectorAll(".item-list-btn").forEach((btn) => {
      btn.addEventListener("click", () => selectModule(btn.getAttribute("data-mod")));
    });
  }

  async function selectModule(modId) {
    if (!modId) {
      detailPanel.innerHTML = emptyStateHtml("No Modules Found", "Scan your workspace to inspect Python modules.");
      return;
    }
    const seq = ++selectSeq;
    selectedId = modId;
    store.set({ selectedModule: modId });
    renderList();

    detailPanel.innerHTML = `<div class="panel-body text-muted">Loading module details…</div>`;
    try {
      const mod = await API.getModule(modId);
      if (isStale() || seq !== selectSeq) return;

      const modViolations = violations.filter(
        (v) =>
          v.importer === mod.module_id ||
          v.imported === mod.module_id ||
          (v.dependency_chain || []).includes(mod.module_id)
      );

      const renderActiveTabBody = () => {
        const bodyEl = document.getElementById("insp-tab-body");
        if (!bodyEl) return;

        if (currentTab === "overview") {
          const instPct = Math.round((mod.instability || 0) * 100);
          bodyEl.innerHTML = `
            <div class="kpi-grid cols-3" style="margin-bottom:16px;">
              <div class="kpi-card"><span class="kpi-label">Afferent Coupling (Ca)</span><span class="kpi-value">${mod.afferent_ca}</span><span class="kpi-sub">Incoming dependents</span></div>
              <div class="kpi-card"><span class="kpi-label">Efferent Coupling (Ce)</span><span class="kpi-value">${mod.efferent_ce}</span><span class="kpi-sub">Outgoing imports</span></div>
              <div class="kpi-card"><span class="kpi-label">Instability Index</span><span class="kpi-value">${Number(mod.instability).toFixed(2)}</span><span class="kpi-sub">0 = stable, 1 = unstable</span></div>
            </div>
            <div class="kv-list">
              <div class="kv-row"><span class="kv-key">Module Identifier</span><span class="kv-val mono">${escapeHtml(mod.module_id)}</span></div>
              <div class="kv-row"><span class="kv-key">Top-Level Package</span><span class="kv-val mono">${escapeHtml(mod.package)}</span></div>
              <div class="kv-row"><span class="kv-key">Source File</span><span class="kv-val mono">${escapeHtml(mod.file_path || "N/A")}</span></div>
              <div class="kv-row"><span class="kv-key">Circular Cycle Membership</span><span class="kv-val ${mod.in_cycle ? "text-err" : "text-pass"}">${mod.in_cycle ? "Detected in SCC" : "Acyclic"}</span></div>
            </div>
            <div style="margin-top:16px;">
              <div style="font-size:11.5px; color:var(--text-secondary); margin-bottom:6px;">Instability Proportion (${instPct}%)</div>
              <div class="bar-track"><div class="bar-fill" style="width:${instPct}%;"></div></div>
            </div>
          `;
        } else if (currentTab === "dependencies" || currentTab === "dependents") {
          const items = currentTab === "dependencies" ? mod.direct_imports || [] : mod.direct_dependents || [];
          if (items.length === 0) {
            bodyEl.innerHTML = emptyStateHtml(`No ${currentTab}`, `Module ${mod.module_id} has zero ${currentTab}.`);
          } else {
            bodyEl.innerHTML = `
              <div class="table-scroll">
                <table class="data-table">
                  <thead><tr><th scope="col">Module</th><th scope="col" style="text-align:right;">Inspect</th></tr></thead>
                  <tbody>
                    ${items
                      .map(
                        (item) => `
                      <tr>
                        <td class="mono text-strong">${escapeHtml(item)}</td>
                        <td style="text-align:right;"><button class="btn btn-secondary btn-sm btn-insp-jump" data-mod="${escapeHtml(item)}" type="button">Inspect</button></td>
                      </tr>
                    `
                      )
                      .join("")}
                  </tbody>
                </table>
              </div>
            `;
            bodyEl.querySelectorAll(".btn-insp-jump").forEach((b) => {
              b.addEventListener("click", () => selectModule(b.getAttribute("data-mod")));
            });
          }
        } else if (currentTab === "violations") {
          if (modViolations.length === 0) {
            bodyEl.innerHTML = emptyStateHtml("Clean Module", `No active violations involve ${mod.module_id}.`);
          } else {
            bodyEl.innerHTML = `
              <div class="table-scroll">
                <table class="data-table">
                  <thead><tr><th scope="col">Severity</th><th scope="col">Rule</th><th scope="col">Message</th><th scope="col" style="text-align:right;">Action</th></tr></thead>
                  <tbody>
                    ${modViolations
                      .map(
                        (v) => `
                      <tr>
                        <td>${severityDotHtml(v.severity)}</td>
                        <td class="mono text-strong">${escapeHtml(v.rule_name)}</td>
                        <td class="text-secondary">${escapeHtml(v.message)}</td>
                        <td style="text-align:right;">
                          <button class="btn btn-secondary btn-sm btn-insp-rem" data-vid="${escapeHtml(v.id)}" type="button">Fix / View</button>
                        </td>
                      </tr>
                    `
                      )
                      .join("")}
                  </tbody>
                </table>
              </div>
            `;
            bodyEl.querySelectorAll(".btn-insp-rem").forEach((b) => {
              b.addEventListener("click", () => store.navigate("violations", { findingId: b.getAttribute("data-vid") }));
            });
          }
        }
      };

      detailPanel.innerHTML = `
        <div class="panel-header" style="flex-wrap:wrap;">
          <div>
            <div class="panel-title mono">${escapeHtml(mod.module_id)}</div>
            <div class="panel-meta mono">${escapeHtml(mod.file_path || "")}</div>
          </div>
          <div style="display:flex; gap:8px; flex-wrap:wrap;">
            ${mod.file_path ? `<button id="insp-copy-path" class="btn btn-secondary btn-sm" type="button">Copy Path</button>` : ""}
            <button id="insp-open-arch" class="btn btn-secondary btn-sm" type="button">View in Graph</button>
          </div>
        </div>
        <div class="filter-toolbar">
          <div class="tab-bar" role="tablist">
            <button class="tab-btn ${currentTab === "overview" ? "active" : ""}" data-insp-tab="overview" type="button">Overview</button>
            <button class="tab-btn ${currentTab === "dependencies" ? "active" : ""}" data-insp-tab="dependencies" type="button">Dependencies (${mod.direct_imports.length})</button>
            <button class="tab-btn ${currentTab === "dependents" ? "active" : ""}" data-insp-tab="dependents" type="button">Dependents (${mod.direct_dependents.length})</button>
            <button class="tab-btn ${currentTab === "violations" ? "active" : ""}" data-insp-tab="violations" type="button">Violations (${modViolations.length})</button>
          </div>
        </div>
        <div class="panel-body" id="insp-tab-body"></div>
      `;

      document.getElementById("insp-copy-path")?.addEventListener("click", () => copyToClipboard(mod.file_path, "Path copied"));
      document.getElementById("insp-open-arch")?.addEventListener("click", () => store.navigate("architecture", { moduleId: mod.module_id }));

      detailPanel.querySelectorAll("[data-insp-tab]").forEach((btn) => {
        btn.addEventListener("click", () => {
          currentTab = btn.getAttribute("data-insp-tab");
          detailPanel.querySelectorAll("[data-insp-tab]").forEach((b) => b.classList.toggle("active", b === btn));
          renderActiveTabBody();
        });
      });

      renderActiveTabBody();
    } catch (err) {
      if (isStale() || seq !== selectSeq) return;
      detailPanel.innerHTML = `<div class="panel-body text-err">${escapeHtml(err.message)}</div>`;
    }
  }

  searchEl.addEventListener("input", renderList);
  renderList();
  selectModule(selectedId);
}
