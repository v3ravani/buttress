/**
 * Buttress UI 2.0 Application Entrypoint & Router.
 */
import { API } from "./core/api.js";
import { store } from "./core/state.js";
import { debounce, escapeHtml, showToast } from "./core/dom.js";
import { hydrateSidebarIcons } from "./icons.js";

import { renderOverview } from "./views/overview.js";
import { renderArchitecture } from "./views/architecture.js";
import { renderDependencies } from "./views/dependencies.js";
import { renderInspector } from "./views/inspector.js";
import { renderContracts } from "./views/contracts.js";
import { renderViolations } from "./views/violations.js";
import { renderRemediation } from "./views/remediation.js";
import { renderTestImpact } from "./views/impact.js";
import { renderBaselines } from "./views/baselines.js";
import { renderReports } from "./views/reports.js";
import { renderSettings } from "./views/settings.js";

const VIEW_REGISTRY = {
  overview: { title: "Overview", render: renderOverview },
  architecture: { title: "Architecture", render: renderArchitecture, full: true },
  dependencies: { title: "Dependency Explorer", render: renderDependencies },
  inspector: { title: "Module Inspector", render: renderInspector },
  contracts: { title: "Contracts", render: renderContracts },
  violations: { title: "Violations", render: renderViolations },
  remediation: { title: "Remediation", render: renderRemediation },
  impact: { title: "Test Impact", render: renderTestImpact },
  baselines: { title: "Baselines & Drift", render: renderBaselines },
  reports: { title: "Reports", render: renderReports },
  settings: { title: "Settings", render: renderSettings },
};

function normalizeViewKey(raw) {
  const clean = String(raw || "overview").replace(/^#/, "").trim();
  if (clean === "test_impact" || clean === "test-impact") return "impact";
  if (clean === "health") return "overview";
  return VIEW_REGISTRY[clean] ? clean : "overview";
}

function hydrateWorkspaceMeta(project) {
  if (!project) return;
  const name = project.project_name || "Workspace";
  const pkgCount = (project.packages || []).length;

  document.getElementById("project-name-display").textContent = name;
  document.getElementById("header-project-name").textContent = name;
  document.getElementById("workspace-initial").textContent = name.charAt(0).toUpperCase() || "B";
  document.getElementById("project-packages-summary").textContent =
    `${pkgCount} package${pkgCount === 1 ? "" : "s"} · ${project.total_modules ?? 0} modules`;
  document.getElementById("sidebar-telemetry").textContent =
    `${project.total_modules ?? 0} modules · ${project.total_edges ?? 0} edges · ${project.cycles_count ?? 0} cycles`;

  document.getElementById("workspace-root-path").textContent = project.project_root || "—";
  document.getElementById("workspace-source-roots").textContent = (project.source_roots || []).join(", ") || "—";
  document.getElementById("workspace-packages-list").textContent = (project.packages || []).join(", ") || "—";
}

function closeMobileDrawer() {
  const sidebar = document.getElementById("app-sidebar");
  const overlay = document.getElementById("mobile-nav-overlay");
  const menuBtn = document.getElementById("btn-mobile-menu");
  sidebar?.classList.remove("mobile-open");
  overlay?.classList.remove("active");
  menuBtn?.setAttribute("aria-expanded", "false");
}

function openMobileDrawer() {
  const sidebar = document.getElementById("app-sidebar");
  const overlay = document.getElementById("mobile-nav-overlay");
  const menuBtn = document.getElementById("btn-mobile-menu");
  sidebar?.classList.add("mobile-open");
  overlay?.classList.add("active");
  menuBtn?.setAttribute("aria-expanded", "true");
}

let renderGeneration = 0;
let activeCleanupFns = [];

function runViewCleanups() {
  for (const fn of activeCleanupFns) {
    try {
      fn();
    } catch (_ignore) {
      // Ignore cleanup failures during route teardown
    }
  }
  activeCleanupFns = [];
}

async function switchView(rawViewName) {
  const viewKey = normalizeViewKey(rawViewName);
  const spec = VIEW_REGISTRY[viewKey];
  if (!spec) return;

  runViewCleanups();

  if (window.location.hash.replace(/^#/, "") !== viewKey) {
    window.location.hash = `#${viewKey}`;
  }

  document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
    btn.classList.toggle("active", btn.getAttribute("data-view") === viewKey);
  });

  document.getElementById("header-view-title").textContent = spec.title;
  store.set({ activeView: viewKey });
  closeMobileDrawer();

  const container = document.getElementById("workspace-container");
  container.innerHTML = "";

  const wrapper = document.createElement("div");
  wrapper.id = `view-${viewKey}`;
  wrapper.className = `view-wrapper${spec.full ? " view-full" : ""}`;
  container.appendChild(wrapper);

  const myGen = ++renderGeneration;
  const onCleanup = (fn) => {
    if (typeof fn === "function" && myGen === renderGeneration) {
      activeCleanupFns.push(fn);
    }
  };
  try {
    await spec.render(wrapper, { isStale: () => myGen !== renderGeneration, onCleanup });
  } catch (err) {
    if (myGen === renderGeneration) {
      wrapper.innerHTML = `
        <div class="panel panel-body">
          <div class="text-err" style="font-weight:600; margin-bottom:4px;">Failed to load ${escapeHtml(spec.title)}</div>
          <div class="text-secondary">${escapeHtml(err.message)}</div>
        </div>
      `;
    }
  }
}

function bindGlobalSearch() {
  const input = document.getElementById("global-search-input");
  const dropdown = document.getElementById("global-search-results");
  if (!input || !dropdown) return;
  let searchSeq = 0;

  async function runSearch() {
    const seq = ++searchSeq;
    const q = input.value.trim().toLowerCase();
    if (!q) {
      dropdown.hidden = true;
      dropdown.innerHTML = "";
      return;
    }

    try {
      const [graph, contractsRes, checkRes] = await Promise.all([
        store.ensureGraph(),
        store.ensureContracts(),
        store.ensureCheck(),
      ]);
      if (seq !== searchSeq || input.value.trim().toLowerCase() !== q) return;

      const modules = (graph?.nodes || []).filter((n) => n.id.toLowerCase().includes(q)).slice(0, 6);
      const contracts = (contractsRes?.contracts || []).filter((c) => (c.name || "").toLowerCase().includes(q)).slice(0, 4);
      const violations = (checkRes?.active_violations || [])
        .filter((v) =>
          (v.rule_name || "").toLowerCase().includes(q) ||
          (v.importer || "").toLowerCase().includes(q) ||
          (v.imported || "").toLowerCase().includes(q)
        )
        .slice(0, 4);

      if (modules.length === 0 && contracts.length === 0 && violations.length === 0) {
        dropdown.innerHTML = `<div style="padding:10px; font-size:12px; color:var(--text-muted);">No matching modules, contracts, or violations.</div>`;
        dropdown.hidden = false;
        return;
      }

      let html = "";
      if (modules.length > 0) {
        html += `<div class="search-section-label">Modules</div>`;
        html += modules
          .map(
            (m) => `
          <button class="search-result-item" type="button" data-action="module" data-id="${escapeHtml(m.id)}">
            <span class="search-result-title">${escapeHtml(m.id)}</span>
            <span class="search-result-meta">Inspect</span>
          </button>`
          )
          .join("");
      }
      if (contracts.length > 0) {
        html += `<div class="search-section-label">Contracts</div>`;
        html += contracts
          .map(
            (c) => `
          <button class="search-result-item" type="button" data-action="contract" data-id="${escapeHtml(c.name)}">
            <span class="search-result-title">${escapeHtml(c.name)}</span>
            <span class="search-result-meta">${escapeHtml(c.type)}</span>
          </button>`
          )
          .join("");
      }
      if (violations.length > 0) {
        html += `<div class="search-section-label">Violations</div>`;
        html += violations
          .map(
            (v) => `
          <button class="search-result-item" type="button" data-action="violation" data-id="${escapeHtml(v.id)}">
            <span class="search-result-title">${escapeHtml(v.importer || v.rule_name)}</span>
            <span class="search-result-meta">${escapeHtml(v.rule_name)}</span>
          </button>`
          )
          .join("");
      }

      dropdown.innerHTML = html;
      dropdown.hidden = false;

      dropdown.querySelectorAll(".search-result-item").forEach((btn) => {
        btn.addEventListener("click", () => {
          const action = btn.getAttribute("data-action");
          const id = btn.getAttribute("data-id");
          dropdown.hidden = true;
          input.value = "";
          if (action === "module") store.navigate("inspector", { moduleId: id });
          else if (action === "contract") store.navigate("contracts", { contractName: id });
          else if (action === "violation") store.navigate("violations", { findingId: id });
        });
      });
    } catch (_err) {
      if (seq === searchSeq) dropdown.hidden = true;
    }
  }

  input.addEventListener("input", debounce(runSearch, 140));
  input.addEventListener("focus", () => {
    if (input.value.trim()) runSearch();
  });

  document.addEventListener("click", (e) => {
    if (!e.target.closest(".global-search-wrap")) {
      dropdown.hidden = true;
    }
  });
}

async function init() {
  hydrateSidebarIcons();
  store.setNavigator(switchView);

  // Sidebar navigation
  document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
    btn.addEventListener("click", () => {
      switchView(btn.getAttribute("data-view"));
    });
  });

  // Mobile menu drawer
  document.getElementById("btn-mobile-menu")?.addEventListener("click", () => {
    const sidebar = document.getElementById("app-sidebar");
    if (sidebar?.classList.contains("mobile-open")) closeMobileDrawer();
    else openMobileDrawer();
  });
  document.getElementById("mobile-nav-overlay")?.addEventListener("click", closeMobileDrawer);

  // Workspace info popover
  const wsTrigger = document.getElementById("workspace-trigger");
  const wsPopover = document.getElementById("workspace-popover");
  wsTrigger?.addEventListener("click", (e) => {
    e.stopPropagation();
    const isHidden = wsPopover.hidden;
    wsPopover.hidden = !isHidden;
    wsTrigger.setAttribute("aria-expanded", String(isHidden));
  });
  document.addEventListener("click", (e) => {
    if (wsPopover && !wsPopover.hidden && !e.target.closest(".workspace-selector-wrap")) {
      wsPopover.hidden = true;
      wsTrigger?.setAttribute("aria-expanded", "false");
    }
  });

  // Keyboard shortcuts
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeMobileDrawer();
      if (wsPopover && !wsPopover.hidden) {
        wsPopover.hidden = true;
        wsTrigger?.setAttribute("aria-expanded", "false");
      }
      const sr = document.getElementById("global-search-results");
      if (sr) sr.hidden = true;
    }
    if ((e.key === "/" || ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k")) &&
        !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) {
      e.preventDefault();
      document.getElementById("global-search-input")?.focus();
    }
  });

  bindGlobalSearch();

  // Force scan button with progress percentage
  const scanBtn = document.getElementById("btn-global-scan");
  const scanLabel = document.getElementById("btn-global-scan-label");
  scanBtn?.addEventListener("click", async () => {
    scanBtn.disabled = true;
    let pct = 15;
    if (scanLabel) scanLabel.textContent = `Scanning ${pct}%`;
    const timer = setInterval(() => {
      if (pct < 90) {
        pct = Math.min(90, pct + 15);
        if (scanLabel) scanLabel.textContent = `Scanning ${pct}%`;
      }
    }, 150);
    try {
      const scanRes = await API.scanProject(true);
      store.invalidateCache();
      if (scanLabel) scanLabel.textContent = "Scanning 95%";
      const [project] = await Promise.all([store.ensureProject(true), store.ensureCheck(true)]);
      hydrateWorkspaceMeta(project);
      if (scanLabel) scanLabel.textContent = "100%";
      showToast("Scan complete", `${scanRes.total_modules} modules, ${scanRes.total_edges} dependencies indexed.`, "pass");
      await switchView(store.get().activeView);
    } catch (err) {
      showToast("Scan failed", err.message, "err");
    } finally {
      clearInterval(timer);
      if (scanLabel) scanLabel.textContent = "Scan";
      scanBtn.disabled = false;
    }
  });

  window.addEventListener("hashchange", () => {
    const hashViewKey = normalizeViewKey(window.location.hash);
    if (hashViewKey === store.get().activeView) {
      return;
    }
    switchView(window.location.hash);
  });

  // Initial metadata hydration
  try {
    const [project] = await Promise.all([store.ensureProject(true), store.ensureCheck(true)]);
    hydrateWorkspaceMeta(project);
  } catch (err) {
    showToast("Workspace load error", err.message, "err");
  }

  await switchView(window.location.hash || "overview");
}

document.addEventListener("DOMContentLoaded", init);
