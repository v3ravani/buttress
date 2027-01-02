/**
 * Baselines & Drift View — Snapshot Comparison, Proportional Drift Distribution & Stored Entries.
 */
import { API } from "../core/api.js";
import { store } from "../core/state.js";
import { emptyStateHtml, escapeHtml, openConfirmModal, showToast } from "../core/dom.js";

export async function renderBaselines(container, { isStale }) {
  container.innerHTML = `
    <div class="page-header-bar">
      <div>
        <h1 class="page-title">Baselines &amp; Drift</h1>
        <p class="page-subtitle" id="baseline-page-subtitle">Track newly introduced architectural drift against grandfathered legacy violations.</p>
      </div>
      <div class="page-actions">
        <button id="btn-snapshot-baseline" class="btn btn-primary btn-sm" type="button">Snapshot Baseline</button>
      </div>
    </div>

    <div id="baseline-kpi-region">
      <div class="panel panel-body text-muted">Loading baseline metrics…</div>
    </div>

    <div class="panel">
      <div class="filter-toolbar">
        <div class="tab-bar" role="tablist">
          <button class="tab-btn active" data-base-tab="drift" type="button">Drift &amp; Resolved</button>
          <button class="tab-btn" data-base-tab="entries" type="button">Stored Baseline Entries</button>
        </div>
        <input id="baseline-search" class="input input-sm mono" type="search" placeholder="Filter by rule or module…" style="width:220px;">
      </div>
      <div id="baseline-tab-content"></div>
    </div>
  `;

  let statusData = null;
  let diffData = null;
  let activeTab = "drift";
  let loadSeq = 0;
  let activeBaselineFile = store.get().project?.baseline_file || "baseline file";

  function renderContent() {
    const host = document.getElementById("baseline-tab-content");
    const q = document.getElementById("baseline-search").value.trim().toLowerCase();

    if (activeTab === "drift") {
      const newViolations = (diffData?.new_violations || []).filter(
        (v) =>
          !q ||
          (v.rule_name || "").toLowerCase().includes(q) ||
          (v.source || "").toLowerCase().includes(q) ||
          (v.target || "").toLowerCase().includes(q) ||
          (v.message || "").toLowerCase().includes(q)
      );
      const resolved = (diffData?.resolved_entries || []).filter(
        (e) =>
          !q ||
          (e.rule_name || "").toLowerCase().includes(q) ||
          (e.source_module || "").toLowerCase().includes(q) ||
          (e.target_module || "").toLowerCase().includes(q)
      );

      if (newViolations.length === 0 && resolved.length === 0) {
        host.innerHTML = emptyStateHtml(
          "Zero Drift Detected",
          statusData?.exists
            ? "Current architectural check matches the recorded baseline snapshot with zero new drift."
            : "No baseline file established yet. Click Snapshot Baseline to freeze existing findings."
        );
        return;
      }

      host.innerHTML = `
        <div class="table-scroll">
          <table class="data-table">
            <thead>
              <tr>
                <th scope="col">Delta</th>
                <th scope="col">Rule</th>
                <th scope="col">Dependency / Message</th>
                <th scope="col">Location</th>
              </tr>
            </thead>
            <tbody>
              ${newViolations
          .map(
            (v) => `
                <tr>
                  <td><span class="status-indicator err"><span class="status-dot"></span>New Drift</span></td>
                  <td class="mono text-strong">${escapeHtml(v.rule_name)}</td>
                  <td class="mono text-secondary" style="font-size:11.5px;">${escapeHtml(v.source || "—")} &rarr; ${escapeHtml(v.target || "—")}<div class="text-muted">${escapeHtml(v.message || "")}</div></td>
                  <td class="mono text-muted" style="font-size:11.5px;">${escapeHtml(v.location || "—")}</td>
                </tr>
              `
          )
          .join("")}
              ${resolved
          .map(
            (e) => `
                <tr>
                  <td><span class="status-indicator pass"><span class="status-dot"></span>Resolved</span></td>
                  <td class="mono text-strong">${escapeHtml(e.rule_name)}</td>
                  <td class="mono text-secondary" style="font-size:11.5px;">${escapeHtml(e.source_module || "—")} &rarr; ${escapeHtml(e.target_module || "—")}</td>
                  <td class="mono text-muted" style="font-size:11.5px;">${escapeHtml(e.relative_path || e.file_path || "—")}${e.line ? `:${e.line}` : ""}</td>
                </tr>
              `
          )
          .join("")}
            </tbody>
          </table>
        </div>
      `;
      return;
    }

    const entries = (statusData?.entries || []).filter(
      (e) =>
        !q ||
        (e.rule_name || "").toLowerCase().includes(q) ||
        (e.source_module || "").toLowerCase().includes(q) ||
        (e.target_module || "").toLowerCase().includes(q)
    );

    if (entries.length === 0) {
      host.innerHTML = emptyStateHtml("No Stored Baseline Entries", "No baselined violations match your filter.");
      return;
    }

    host.innerHTML = `
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th scope="col">Status</th>
              <th scope="col">Rule</th>
              <th scope="col">Dependency</th>
              <th scope="col">Location</th>
              <th scope="col">Fingerprint</th>
            </tr>
          </thead>
          <tbody>
            ${entries
        .map(
          (item) => `
              <tr>
                <td><span class="status-indicator"><span class="status-dot"></span>Baselined</span></td>
                <td class="mono text-strong">${escapeHtml(item.rule_name)}</td>
                <td class="mono text-secondary" style="font-size:11.5px;">${escapeHtml(item.source_module || "—")} &rarr; ${escapeHtml(item.target_module || "—")}</td>
                <td class="mono text-muted" style="font-size:11.5px;">${escapeHtml(item.relative_path || item.file_path || "—")}${item.line ? `:${item.line}` : ""}</td>
                <td class="mono text-muted" style="font-size:11px;">${escapeHtml((item.fingerprint || "").slice(0, 12))}</td>
              </tr>
            `
        )
        .join("")}
          </tbody>
        </table>
      </div>
    `;
  }

  async function loadAll() {
    const seq = ++loadSeq;
    const kpiRegion = document.getElementById("baseline-kpi-region");
    try {
      const [status, diff] = await Promise.all([API.getBaseline(), API.getBaselineDiff()]);
      if (isStale() || seq !== loadSeq) return;
      statusData = status;
      diffData = diff;

      const baselineFileLabel = statusData.baseline_file || store.get().project?.baseline_file || "baseline file";
      activeBaselineFile = baselineFileLabel;
      const subtitleEl = document.getElementById("baseline-page-subtitle");
      if (subtitleEl) {
        subtitleEl.textContent = `Track newly introduced architectural drift against grandfathered legacy violations in ${baselineFileLabel}.`;
      }

      const retained = diffData.unchanged_violations_count || 0;
      const added = diffData.new_violations_count || 0;
      const resolved = diffData.resolved_violations_count || 0;
      const totalBar = Math.max(1, retained + added + resolved);

      kpiRegion.innerHTML = `
        <div class="kpi-grid cols-3" style="margin-bottom:16px;">
          <div class="kpi-card">
            <span class="kpi-label">Stored Baseline Entries</span>
            <span class="kpi-value">${statusData.count}</span>
            <span class="kpi-sub">${statusData.exists ? `${escapeHtml(baselineFileLabel)} active` : "No baseline snapshot stored"}</span>
          </div>
          <div class="kpi-card">
            <span class="kpi-label">New Drift Violations</span>
            <span class="kpi-value ${added > 0 ? "text-err" : "text-pass"}">${added}</span>
            <span class="kpi-sub">${diffData.has_drift ? "Active architectural regression" : "Zero new drift"}</span>
          </div>
          <div class="kpi-card">
            <span class="kpi-label">Resolved Debt</span>
            <span class="kpi-value text-pass">${resolved}</span>
            <span class="kpi-sub">Removed since last baseline</span>
          </div>
        </div>

        <div class="panel panel-body">
          <div style="display:flex; justify-content:space-between; font-size:12px; margin-bottom:8px;">
            <span style="font-weight:600; color:var(--text-strong);">Baseline Composition</span>
            <span class="mono text-secondary">${retained} retained · ${added} new drift · ${resolved} resolved</span>
          </div>
          <div class="bar-track" style="height:8px;">
            <div class="bar-fill muted" style="width:${(retained / totalBar) * 100}%;" title="Retained"></div>
            <div class="bar-fill err" style="width:${(added / totalBar) * 100}%;" title="New Drift"></div>
            <div class="bar-fill pass" style="width:${(resolved / totalBar) * 100}%;" title="Resolved"></div>
          </div>
        </div>
      `;

      renderContent();
    } catch (err) {
      if (isStale() || seq !== loadSeq) return;
      kpiRegion.innerHTML = `<div class="panel panel-body text-err">${escapeHtml(err.message)}</div>`;
    }
  }

  document.getElementById("btn-snapshot-baseline").addEventListener("click", async () => {
    const ok = await openConfirmModal({
      title: "Snapshot Architecture Baseline",
      bodyHtml: `Save all currently active violations as the grandfathered baseline in <code>${escapeHtml(activeBaselineFile)}</code>?`,
      confirmLabel: "Write Baseline",
    });
    if (!ok) return;
    try {
      const res = await API.createBaseline();
      store.invalidateCache();
      showToast("Baseline saved", `Snapshotted ${res.count} entries.`, "pass");
      await loadAll();
    } catch (err) {
      showToast("Baseline failed", err.message, "err");
    }
  });

  container.querySelectorAll("[data-base-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      activeTab = btn.getAttribute("data-base-tab");
      container.querySelectorAll("[data-base-tab]").forEach((b) => b.classList.toggle("active", b === btn));
      renderContent();
    });
  });
  document.getElementById("baseline-search").addEventListener("input", renderContent);

  await loadAll();
}
