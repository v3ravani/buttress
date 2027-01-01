/**
 * Violations View — Filterable Architectural Diagnostics, Pagination & Dependency Chain Inspector.
 */
import { API } from "../core/api.js";
import { store } from "../core/state.js";
import { emptyStateHtml, escapeHtml, severityDotHtml, showToast } from "../core/dom.js";

const PAGE_SIZE = 12;

function formatFindingPath(v) {
  if (v.imported) return `${v.importer || "—"} \u2192 ${v.imported}`;
  if (v.importer) return v.importer;
  if (v.message && String(v.message).trim()) return String(v.message).trim();
  return "No import chain";
}

function formatFindingLocation(v) {
  const normFile = v.location?.file ? String(v.location.file).replace(/\\/g, "/") : "";
  if (normFile) return `${normFile}${v.location?.line ? `:${v.location.line}` : ""}`;
  if (String(v.id || "").startsWith("unmatched_ignore_")) return "Config rule";
  return "No source location";
}

export async function renderViolations(container, { isStale }) {
  container.innerHTML = `
    <div class="page-header-bar">
      <div>
        <h1 class="page-title">Architectural Violations</h1>
        <p class="page-subtitle">Contract violations, suppressed findings, and transitive import chains detected across your workspace.</p>
      </div>
      <div class="page-actions">
        <button id="vio-rerun-btn" class="btn btn-primary btn-sm" type="button">Re-run Check</button>
      </div>
    </div>

    <div class="split-workbench violations-workbench">
      <div class="panel">
        <div class="filter-toolbar">
          <div class="filter-group">
            <select id="vio-sev-filter" class="select select-sm" aria-label="Filter by severity">
              <option value="all">All Severities</option>
              <option value="error">Error</option>
              <option value="warning">Warning</option>
              <option value="info">Info</option>
              <option value="hint">Hint</option>
            </select>
            <select id="vio-status-filter" class="select select-sm" aria-label="Filter by status">
              <option value="active">Active Only</option>
              <option value="suppressed">Suppressed Only</option>
              <option value="all">All Findings</option>
            </select>
            <select id="vio-rule-filter" class="select select-sm" aria-label="Filter by rule">
              <option value="all">All Rules</option>
            </select>
          </div>
          <input id="vio-search-input" class="input input-sm mono" type="search" placeholder="Search module or rule…" style="width:200px;">
        </div>

        <div id="vio-table-wrap">
          <div class="panel-body text-muted">Evaluating architectural contracts…</div>
        </div>
        <div class="pagination-bar" id="vio-pagination" hidden>
          <span id="vio-page-info"></span>
          <div style="display:flex; gap:6px;">
            <button id="vio-prev-page" class="btn btn-secondary btn-sm" type="button">Previous</button>
            <button id="vio-next-page" class="btn btn-secondary btn-sm" type="button">Next</button>
          </div>
        </div>
      </div>

      <aside class="panel" aria-label="Violation diagnostic details">
        <div class="panel-header">
          <span class="panel-title">Diagnostic Detail</span>
        </div>
        <div class="panel-body" id="vio-detail-panel">
          ${emptyStateHtml("No Violation Selected", "Select any violation row to inspect its import chain and remediation guidance.")}
        </div>
      </aside>
    </div>
  `;

  let checkData = null;
  let currentPage = 1;
  let selectedId = store.get().selectedFindingId;
  let inspectSeq = 0;
  let loadSeq = 0;

  const sevEl = document.getElementById("vio-sev-filter");
  const statusEl = document.getElementById("vio-status-filter");
  const ruleEl = document.getElementById("vio-rule-filter");
  const searchEl = document.getElementById("vio-search-input");
  const tableWrap = document.getElementById("vio-table-wrap");
  const pageBar = document.getElementById("vio-pagination");
  const detailEl = document.getElementById("vio-detail-panel");
  const emptyDetails = detailEl.innerHTML;

  async function inspectViolation(findingId) {
    if (!findingId) return;
    const seq = ++inspectSeq;
    selectedId = findingId;
    store.set({ selectedFindingId: findingId });
    renderTable();
    detailEl.innerHTML = `<div class="text-muted">Loading diagnostic chain…</div>`;

    try {
      const detail = await API.getViolation(findingId);
      if (isStale() || seq !== inspectSeq) return;
      const chain = detail.dependency_chain || [];
      detailEl.innerHTML = `
        <div style="display:flex; flex-direction:column; gap:12px;">
          <div>
            <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
              ${severityDotHtml(detail.severity)}
              <span class="text-muted" style="font-size:11px;">${detail.is_suppressed ? "Suppressed" : "Active"}</span>
            </div>
            <div class="mono text-strong" style="font-weight:600; margin-top:6px;">${escapeHtml(detail.rule_name)}</div>
            <div class="text-secondary" style="font-size:12.5px; margin-top:4px;">${escapeHtml(detail.message)}</div>
          </div>

          <div class="kv-list">
            <div class="kv-row"><span class="kv-key">Importer</span><span class="kv-val mono">${escapeHtml(detail.importer || "—")}</span></div>
            <div class="kv-row"><span class="kv-key">Imported</span><span class="kv-val mono">${escapeHtml(detail.imported || "—")}</span></div>
            <div class="kv-row"><span class="kv-key">Location</span><span class="kv-val mono">${escapeHtml(formatFindingLocation(detail))}</span></div>
          </div>

          ${chain.length > 0
          ? `
            <div>
              <div style="font-size:11px; font-weight:600; text-transform:uppercase; color:var(--text-muted); margin-bottom:4px;">Dependency Chain</div>
              <div class="panel-surface panel-body mono" style="padding:10px; font-size:11.5px; display:flex; flex-direction:column; gap:4px;">
                ${chain.map((step, i) => `<div>${i > 0 ? "&rdsh; " : ""}${escapeHtml(step)}</div>`).join("")}
              </div>
            </div>
          `
          : ""
        }

          ${detail.remediation_hint
          ? `
            <div>
              <div style="font-size:11px; font-weight:600; text-transform:uppercase; color:var(--text-muted); margin-bottom:4px;">Remediation Guidance</div>
              <div class="text-secondary" style="font-size:12px;">${escapeHtml(detail.remediation_hint)}</div>
            </div>
          `
          : ""
        }

          <div style="display:flex; flex-direction:column; gap:6px; padding-top:4px;">
            <button id="vio-open-rem" class="btn btn-primary btn-sm" type="button">Preview Fix in Remediation</button>
            ${detail.importer ? `<button id="vio-open-insp" class="btn btn-secondary btn-sm" type="button">Inspect Importer</button>` : ""}
          </div>
        </div>
      `;

      document.getElementById("vio-open-rem")?.addEventListener("click", () => {
        store.navigate("remediation", { findingId: detail.id });
      });
      document.getElementById("vio-open-insp")?.addEventListener("click", () => {
        store.navigate("inspector", { moduleId: detail.importer });
      });
    } catch (err) {
      if (!isStale() && seq === inspectSeq) {
        detailEl.innerHTML = `<div class="text-err">${escapeHtml(err.message)}</div>`;
      }
    }
  }

  function getFilteredList() {
    if (!checkData) return [];
    const active = (checkData.active_violations || []).map((v) => ({ ...v, _suppressed: false }));
    const suppressed = (checkData.suppressed_violations || []).map((v) => ({ ...v, _suppressed: true }));
    const statusMode = statusEl.value;
    let list = statusMode === "active" ? active : statusMode === "suppressed" ? suppressed : [...active, ...suppressed];

    const sev = sevEl.value;
    if (sev !== "all") list = list.filter((v) => String(v.severity).toLowerCase() === sev);

    const rule = ruleEl.value;
    if (rule !== "all") list = list.filter((v) => v.rule_name === rule);

    const q = searchEl.value.trim().toLowerCase();
    if (q) {
      list = list.filter(
        (v) =>
          (v.rule_name || "").toLowerCase().includes(q) ||
          (v.importer || "").toLowerCase().includes(q) ||
          (v.imported || "").toLowerCase().includes(q) ||
          (v.message || "").toLowerCase().includes(q)
      );
    }
    return list;
  }

  function renderTable() {
    const filtered = getFilteredList();
    if (selectedId && !filtered.some((v) => v.id === selectedId)) {
      inspectSeq++; // Ignore any pending detail response for the hidden selection.
      selectedId = null;
      store.set({ selectedFindingId: null });
      detailEl.innerHTML = emptyDetails;
    }

    const totalPages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
    if (currentPage > totalPages) currentPage = totalPages;

    if (filtered.length === 0) {
      pageBar.hidden = true;
      tableWrap.innerHTML = emptyStateHtml("Zero Matching Violations", "Adjust filters or run contracts check to inspect policy findings.");
      return;
    }

    const start = (currentPage - 1) * PAGE_SIZE;
    const pageRows = filtered.slice(start, start + PAGE_SIZE);

    tableWrap.innerHTML = `
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th scope="col">Severity</th>
              <th scope="col">Rule</th>
              <th scope="col">Violation Path</th>
              <th scope="col">Location</th>
            </tr>
          </thead>
          <tbody>
            ${pageRows
        .map((v) => {
          const loc = formatFindingLocation(v);
          const pathLabel = formatFindingPath(v);
          return `
                <tr class="${v.id === selectedId ? "row-selected" : ""}" data-vid="${escapeHtml(v.id)}" style="cursor:pointer;">
                  <td>${severityDotHtml(v.severity)}</td>
                  <td class="mono text-strong" style="font-weight:500;">${escapeHtml(v.rule_name)}</td>
                  <td class="mono text-secondary" style="font-size:11.5px; overflow-wrap:anywhere;">${escapeHtml(pathLabel)}</td>
                  <td class="mono text-muted" style="font-size:11.5px; white-space:nowrap;">${escapeHtml(loc)}</td>
                </tr>
              `;
        })
        .join("")}
          </tbody>
        </table>
      </div>
    `;

    tableWrap.querySelectorAll("tbody tr[data-vid]").forEach((row) => {
      row.addEventListener("click", () => inspectViolation(row.getAttribute("data-vid")));
    });

    pageBar.hidden = filtered.length <= PAGE_SIZE;
    document.getElementById("vio-page-info").textContent = `Showing ${start + 1}–${Math.min(start + PAGE_SIZE, filtered.length)} of ${filtered.length}`;
    document.getElementById("vio-prev-page").disabled = currentPage <= 1;
    document.getElementById("vio-next-page").disabled = currentPage >= totalPages;
  }

  async function loadData(force = false) {
    const seq = ++loadSeq;
    const res = await store.ensureCheck(force);
    if (isStale() || seq !== loadSeq) return;
    checkData = res;

    const all = [...(checkData.active_violations || []), ...(checkData.suppressed_violations || [])];
    const previousRule = ruleEl.value || "all";
    const rules = Array.from(new Set(all.map((v) => v.rule_name))).sort();
    ruleEl.innerHTML = `<option value="all">All Rules (${rules.length})</option>` +
      rules.map((r) => `<option value="${escapeHtml(r)}">${escapeHtml(r)}</option>`).join("");
    ruleEl.value = rules.includes(previousRule) ? previousRule : "all";

    renderTable();
    const initialId = selectedId ?? getFilteredList()[0]?.id;
    if (initialId) inspectViolation(initialId);
  }

  [sevEl, statusEl, ruleEl].forEach((el) =>
    el.addEventListener("change", () => {
      currentPage = 1;
      renderTable();
    })
  );
  searchEl.addEventListener("input", () => {
    currentPage = 1;
    renderTable();
  });

  document.getElementById("vio-prev-page").addEventListener("click", () => {
    if (currentPage > 1) {
      currentPage--;
      renderTable();
    }
  });
  document.getElementById("vio-next-page").addEventListener("click", () => {
    currentPage++;
    renderTable();
  });

  document.getElementById("vio-rerun-btn").addEventListener("click", async () => {
    try {
      await loadData(true);
      if (isStale() || !checkData) return;
      showToast("Evaluation complete", `${checkData.active_count} active violations found.`, checkData.passed ? "pass" : "err");
    } catch (err) {
      showToast("Re-run failed", err.message, "err");
    }
  });

  await loadData(false);
}
