/**
 * Settings View — Interactive Persistent Configuration, Unsaved State Tracking, Help & About.
 */
import { API } from "../core/api.js";
import { store } from "../core/state.js";
import { emptyStateHtml, escapeHtml, showToast } from "../core/dom.js";
import { renderHelpSection } from "./help_panel.js";
import { renderAboutSection } from "./about_panel.js";

const CONFIG_TABS = new Set(["project", "analysis", "contracts", "plugins"]);

function parseMultilineList(text) {
  return String(text || "")
    .split(/[\n,]/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function deepEqualValues(a, b) {
  return JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
}

export async function renderSettings(container, { isStale }) {
  container.innerHTML = `
    <div class="page-header-bar">
      <div>
        <h1 class="page-title">Settings</h1>
        <p class="page-subtitle">Configure persistent workspace settings, inspect engine guarantees, browse CLI help, and view product metadata.</p>
      </div>
    </div>

    <div class="settings-layout">
      <nav class="settings-nav" aria-label="Settings sections">
        <button class="settings-tab-btn active" data-set-tab="project" type="button">Project</button>
        <button class="settings-tab-btn" data-set-tab="analysis" type="button">Analysis</button>
        <button class="settings-tab-btn" data-set-tab="contracts" type="button">Contracts</button>
        <button class="settings-tab-btn" data-set-tab="remediation" type="button">Remediation</button>
        <button class="settings-tab-btn" data-set-tab="plugins" type="button">Plugins &amp; External</button>
        <button class="settings-tab-btn" data-set-tab="help" type="button">Help</button>
        <button class="settings-tab-btn" data-set-tab="about" type="button">About</button>
      </nav>

      <div id="settings-panel-host" class="panel panel-body">
        <div class="text-muted">Loading workspace configuration…</div>
      </div>
    </div>
  `;

  const host = document.getElementById("settings-panel-host");
  let activeTab = "project";
  let savedPayload = null;
  let draftValues = null;
  let isSaving = false;
  let errorMsg = "";
  let rescanPending = false;
  let tabSeq = 0;

  let healthData = null;
  let auditData = null;
  let remRulesData = null;
  let contractTypesData = null;
  let extDepsData = null;

  function cloneValues(vals) {
    return JSON.parse(JSON.stringify(vals));
  }

  function getDirtyUpdates() {
    if (!savedPayload || !draftValues) return {};
    const changed = {};
    for (const key of Object.keys(draftValues)) {
      if (!deepEqualValues(draftValues[key], savedPayload.values[key])) {
        changed[key] = draftValues[key];
      }
    }
    return changed;
  }

  function syncSaveBar() {
    const bar = document.getElementById("settings-unsaved-bar");
    if (!bar) return;
    const dirtyKeys = Object.keys(getDirtyUpdates());
    bar.hidden = dirtyKeys.length === 0 || !CONFIG_TABS.has(activeTab);
    const label = document.getElementById("settings-unsaved-count");
    if (label) {
      label.textContent = `${dirtyKeys.length} unsaved change${dirtyKeys.length === 1 ? "" : "s"}`;
    }
  }

  async function refreshPanelData() {
    const [health, audit, contractTypes, extDeps] = await Promise.all([
      store.ensureHealth(),
      API.auditContracts().catch(() => null),
      API.getContractTypes().catch(() => ({ types: [] })),
      API.getExternalDependencies().catch(() => null),
    ]);
    if (isStale()) return;
    healthData = health;
    auditData = audit;
    contractTypesData = contractTypes;
    extDepsData = extDeps;
  }

  async function refreshAllData() {
    const [settingsRes, health, audit, remRules, contractTypes, extDeps] = await Promise.all([
      API.getSettings(),
      store.ensureHealth(),
      API.auditContracts().catch(() => null),
      API.getRemediationRules().catch(() => ({ rules: [] })),
      API.getContractTypes().catch(() => ({ types: [] })),
      API.getExternalDependencies().catch(() => null),
    ]);
    if (isStale()) return;

    savedPayload = settingsRes;
    draftValues = cloneValues(settingsRes.values);
    healthData = health;
    auditData = audit;
    remRulesData = remRules;
    contractTypesData = contractTypes;
    extDepsData = extDeps;
  }

  async function handleSave() {
    if (isSaving) return;
    const dirty = getDirtyUpdates();
    if (Object.keys(dirty).length === 0) return;

    isSaving = true;
    errorMsg = "";
    const saveBtn = document.getElementById("btn-settings-save");
    const discardBtn = document.getElementById("btn-settings-discard");
    if (saveBtn) {
      saveBtn.disabled = true;
      saveBtn.textContent = "Saving…";
    }
    if (discardBtn) discardBtn.disabled = true;

    try {
      const res = await API.updateSettings(dirty);
      if (isStale()) return;

      savedPayload = res.settings;
      draftValues = cloneValues(res.settings.values);
      rescanPending = Boolean(res.rescan_required);
      store.invalidateCache();
      await Promise.all([store.ensureProject(true), refreshPanelData()]);
      if (isStale()) return;
      showToast("Settings saved", `Persisted to ${savedPayload.config_format}.`, "pass");
      renderTab();
    } catch (err) {
      if (isStale()) return;
      errorMsg = err.message || "Failed to save configuration.";
      showToast("Validation failed", errorMsg, "err");
      renderTab();
    } finally {
      isSaving = false;
    }
  }

  function handleDiscard() {
    if (!savedPayload) return;
    draftValues = cloneValues(savedPayload.values);
    errorMsg = "";
    renderTab();
  }

  function renderBannerShell(innerHtml) {
    const dirtyCount = Object.keys(getDirtyUpdates()).length;
    const isConfigTab = CONFIG_TABS.has(activeTab);

    const saveBarHtml = isConfigTab
      ? `
      <div id="settings-unsaved-bar" class="settings-save-bar" ${dirtyCount === 0 ? "hidden" : ""}>
        <span id="settings-unsaved-count" style="font-size:12.5px; font-weight:600; color:var(--text-strong);">
          ${dirtyCount} unsaved change${dirtyCount === 1 ? "" : "s"}
        </span>
        <div style="display:flex; gap:8px;">
          <button id="btn-settings-discard" class="btn btn-secondary btn-sm" type="button">Discard Changes</button>
          <button id="btn-settings-save" class="btn btn-primary btn-sm" type="button">Save Changes</button>
        </div>
      </div>
    `
      : "";

    const errorHtml = errorMsg
      ? `<div id="settings-error-banner" class="settings-banner err"><strong>Save rejected:</strong> ${escapeHtml(errorMsg)}</div>`
      : "";

    const rescanHtml = rescanPending
      ? `
      <div id="settings-rescan-banner" class="settings-banner warn">
        <span>Updated structural discovery or analysis settings require a workspace rescan to refresh graph results.</span>
        <button id="btn-settings-rescan-now" class="btn btn-secondary btn-sm" type="button">Rescan Now</button>
      </div>
    `
      : "";

    host.innerHTML = `${saveBarHtml}${errorHtml}${rescanHtml}${innerHtml}`;

    document.getElementById("btn-settings-save")?.addEventListener("click", handleSave);
    document.getElementById("btn-settings-discard")?.addEventListener("click", handleDiscard);
    document.getElementById("btn-settings-rescan-now")?.addEventListener("click", async () => {
      try {
        const res = await API.scanProject(true);
        store.invalidateCache();
        await Promise.all([store.ensureProject(true), store.ensureCheck(true), refreshPanelData()]);
        rescanPending = false;
        showToast("Rescan complete", `${res.total_modules} modules indexed.`, "pass");
        renderTab();
      } catch (err) {
        showToast("Rescan failed", err.message, "err");
      }
    });
  }

  function envLockHtml(key) {
    const env = savedPayload?.env_overrides?.[key];
    if (!env) return "";
    return `<div class="setting-meta-hint text-warn">Controlled by environment variable <code>${escapeHtml(env.env_var)}</code>. Unset it to edit here.</div>`;
  }

  function bindListInput(id, key) {
    document.getElementById(id)?.addEventListener("input", (e) => {
      draftValues[key] = parseMultilineList(e.target.value);
      syncSaveBar();
    });
  }

  function bindTextInput(id, key) {
    document.getElementById(id)?.addEventListener("input", (e) => {
      const val = e.target.value.trim();
      draftValues[key] = val === "" ? null : val;
      syncSaveBar();
    });
  }

  function bindBoolInput(id, key) {
    document.getElementById(id)?.addEventListener("change", (e) => {
      draftValues[key] = Boolean(e.target.checked);
      syncSaveBar();
    });
  }

  async function renderTab() {
    const seq = ++tabSeq;
    const isTabStale = () => isStale() || seq !== tabSeq;

    if (activeTab === "help") {
      await renderHelpSection(host, { isStale: isTabStale });
      return;
    }
    if (activeTab === "about") {
      await renderAboutSection(host, { isStale: isTabStale });
      return;
    }

    if (!savedPayload || !draftValues) {
      host.innerHTML = errorMsg
        ? `<div class="panel-surface panel-body text-err">${escapeHtml(errorMsg)}</div>`
        : `<div class="text-muted">Loading workspace configuration…</div>`;
      return;
    }

    const ro = savedPayload.readonly || {};
    const envs = savedPayload.env_overrides || {};

    if (activeTab === "project") {
      renderBannerShell(`
        <h2 class="settings-section-title">Editable Project Discovery Settings (${escapeHtml(savedPayload.config_format)})</h2>
        <div>
          <div class="setting-field">
            <div>
              <label for="set-source-roots" class="setting-meta-label">Source Roots</label>
              <div class="setting-meta-desc">Directories scanned as Python source roots (one path per line).</div>
              ${ro.source_roots_auto_discovered ? `<div class="setting-meta-hint">Currently auto-discovered; saving pins explicit roots.</div>` : ""}
            </div>
            <textarea id="set-source-roots" class="textarea mono" placeholder="src">${escapeHtml((draftValues.source_roots || []).join("\n"))}</textarea>
          </div>

          <div class="setting-field">
            <div>
              <label for="set-project-packages" class="setting-meta-label">Project Packages</label>
              <div class="setting-meta-desc">Top-level Python package names owned by this repository.</div>
            </div>
            <textarea id="set-project-packages" class="textarea mono" placeholder="myapp">${escapeHtml((draftValues.project_packages || []).join("\n"))}</textarea>
          </div>

          <div class="setting-field">
            <div>
              <label for="set-cache-dir" class="setting-meta-label">Cache Directory</label>
              <div class="setting-meta-desc">Custom relative directory for SQLite AST cache artifacts (defaults to <code>.buttress/cache</code> when empty).</div>
              ${envLockHtml("cache_dir")}
            </div>
            <input id="set-cache-dir" class="input mono" type="text" value="${escapeHtml(draftValues.cache_dir || "")}" placeholder=".buttress/cache" ${envs.cache_dir ? "disabled" : ""}>
          </div>

          <div class="setting-field">
            <div>
              <label for="set-baseline-file" class="setting-meta-label">Baseline File Path</label>
              <div class="setting-meta-desc">Path to snapshot violations JSON (defaults to <code>buttress.baseline.json</code>).</div>
            </div>
            <input id="set-baseline-file" class="input mono" type="text" value="${escapeHtml(draftValues.baseline_file || "")}" placeholder="buttress.baseline.json">
          </div>
        </div>

        <h2 class="settings-section-title" style="margin-top:20px;">Read-Only Workspace Metadata</h2>
        <div class="kv-list">
          <div class="kv-row"><span class="kv-key">Project Name (derived from directory)</span><span class="kv-val mono">${escapeHtml(ro.project_name || "—")}</span></div>
          <div class="kv-row"><span class="kv-key">Project Root</span><span class="kv-val mono">${escapeHtml(ro.project_root || "—")}</span></div>
          <div class="kv-row"><span class="kv-key">Active Config File</span><span class="kv-val mono">${escapeHtml(savedPayload.config_file || "—")}${savedPayload.config_exists ? "" : " (will be created on save)"}</span></div>
          <div class="kv-row"><span class="kv-key">Persistent AST Cache Runtime</span><span class="kv-val">${ro.cache_enabled ? "Enabled (override via CLI --no-cache)" : "Disabled"}</span></div>
        </div>
        <div style="margin-top:14px; display:flex; justify-content:flex-end;">
          <button id="set-force-scan" class="btn btn-secondary btn-sm" type="button">Force Rescan Project</button>
        </div>
      `);

      bindListInput("set-source-roots", "source_roots");
      bindListInput("set-project-packages", "project_packages");
      bindTextInput("set-cache-dir", "cache_dir");
      bindTextInput("set-baseline-file", "baseline_file");

      document.getElementById("set-force-scan")?.addEventListener("click", async () => {
        try {
          const res = await API.scanProject(true);
          store.invalidateCache();
          await Promise.all([store.ensureProject(true), store.ensureCheck(true), refreshPanelData()]);
          showToast("Scan complete", `${res.total_modules} modules re-indexed.`, "pass");
          renderTab();
        } catch (err) {
          showToast("Scan failed", err.message, "err");
        }
      });
    } else if (activeTab === "analysis") {
      const formulas = healthData?.formulas || {};
      renderBannerShell(`
        <h2 class="settings-section-title">Static Analysis &amp; Resolution Settings</h2>
        <div>
          <div class="setting-field">
            <div>
              <label for="set-strict" class="setting-meta-label">Strict Import Resolution</label>
              <div class="setting-meta-desc">Treat incomplete analysis or unresolvable imports as errors.</div>
              ${envLockHtml("strict")}
            </div>
            <label class="setting-checkbox-row">
              <input id="set-strict" type="checkbox" ${draftValues.strict ? "checked" : ""} ${envs.strict ? "disabled" : ""}>
              <span>Enable strict mode</span>
            </label>
          </div>

          <div class="setting-field">
            <div>
              <label for="set-type-checking" class="setting-meta-label">Analyze TYPE_CHECKING Blocks</label>
              <div class="setting-meta-desc">Include imports guarded by <code>if TYPE_CHECKING:</code> in graph and contract checks.</div>
              ${envLockHtml("include_type_checking")}
            </div>
            <label class="setting-checkbox-row">
              <input id="set-type-checking" type="checkbox" ${draftValues.include_type_checking ? "checked" : ""} ${envs.include_type_checking ? "disabled" : ""}>
              <span>Extract TYPE_CHECKING imports</span>
            </label>
          </div>

          <div class="setting-field">
            <div>
              <label for="set-include-ext" class="setting-meta-label">Track External Dependencies</label>
              <div class="setting-meta-desc">Include third-party package imports in dependency graph inspection and contract checks.</div>
            </div>
            <label class="setting-checkbox-row">
              <input id="set-include-ext" type="checkbox" ${draftValues.include_external ? "checked" : ""}>
              <span>Include external packages</span>
            </label>
          </div>

          <div class="setting-field">
            <div>
              <label for="set-exclude-patterns" class="setting-meta-label">Exclude Glob Patterns</label>
              <div class="setting-meta-desc">File and directory globs skipped during repository discovery (one per line).</div>
            </div>
            <textarea id="set-exclude-patterns" class="textarea mono">${escapeHtml((draftValues.exclude_patterns || []).join("\n"))}</textarea>
          </div>
        </div>

        <h2 class="settings-section-title" style="margin-top:20px;">Engine &amp; Precedence (Read-Only)</h2>
        <div class="kv-list">
          <div class="kv-row"><span class="kv-key">Static Analyzer</span><span class="kv-val mono">${escapeHtml(ro.analysis_engine || "AST + LibCST + Tarjan SCC")}</span></div>
          <div class="kv-row"><span class="kv-key">Instability Formula</span><span class="kv-val mono">${escapeHtml(formulas.instability || "I = Ce / (Ca + Ce)")}</span></div>
          <div class="kv-row"><span class="kv-key">Cycle Density Formula</span><span class="kv-val mono">${escapeHtml(formulas.cycle_density || "cyclic_modules / total_modules")}</span></div>
        </div>
      `);

      bindBoolInput("set-strict", "strict");
      bindBoolInput("set-type-checking", "include_type_checking");
      bindBoolInput("set-include-ext", "include_external");
      bindListInput("set-exclude-patterns", "exclude_patterns");
    } else if (activeTab === "contracts") {
      renderBannerShell(`
        <h2 class="settings-section-title">Global Contract Evaluation Preferences</h2>
        <div>
          <div class="setting-field">
            <div>
              <label for="set-warnings-errors" class="setting-meta-label">Treat Warnings as Errors</label>
              <div class="setting-meta-desc">Fail checks when any contract produces a <code>warning</code> finding instead of only <code>error</code>.</div>
              ${envLockHtml("treat_warnings_as_errors")}
            </div>
            <label class="setting-checkbox-row">
              <input id="set-warnings-errors" type="checkbox" ${draftValues.treat_warnings_as_errors ? "checked" : ""} ${envs.treat_warnings_as_errors ? "disabled" : ""}>
              <span>Fail check on warning findings</span>
            </label>
          </div>

          <div class="setting-field">
            <div>
              <label for="set-includes" class="setting-meta-label">Included Config Files</label>
              <div class="setting-meta-desc">Additional TOML files whose contracts and module policies merge into this configuration (one relative path per line).</div>
            </div>
            <textarea id="set-includes" class="textarea mono" placeholder="config/extra_contracts.toml">${escapeHtml((draftValues.includes || []).join("\n"))}</textarea>
          </div>
        </div>

        <h2 class="settings-section-title" style="margin-top:20px;">Policy Audit &amp; Profiles</h2>
        <div class="kv-list" style="margin-bottom:12px;">
          <div class="kv-row"><span class="kv-key">Active Contracts (managed in Contracts view)</span><span class="kv-val mono">${auditData?.total_contracts ?? ro.contracts_count ?? 0}</span></div>
          <div class="kv-row"><span class="kv-key">Explicit Module Policies</span><span class="kv-val mono">${ro.modules_count ?? 0}</span></div>
          <div class="kv-row"><span class="kv-key">Configured Profiles (select via CLI <code>--profile</code>)</span><span class="kv-val mono">${(ro.profiles || []).length ? escapeHtml(ro.profiles.join(", ")) : "(none)"}</span></div>
          <div class="kv-row"><span class="kv-key">Consistency Audit</span><span class="kv-val ${auditData?.healthy ? "text-pass" : "text-warn"}">${auditData ? (auditData.healthy ? "Healthy" : "Warnings Present") : "Unknown"}</span></div>
        </div>
        <button id="set-open-contracts" class="btn btn-secondary btn-sm" type="button">Manage Individual Contracts</button>
      `);

      bindBoolInput("set-warnings-errors", "treat_warnings_as_errors");
      bindListInput("set-includes", "includes");
      document.getElementById("set-open-contracts")?.addEventListener("click", () => store.navigate("contracts"));
    } else if (activeTab === "remediation") {
      const rules = remRulesData?.rules || [];
      renderBannerShell(`
        <h2 class="settings-section-title">Remediation Safety Guarantees (Enforced Invariants)</h2>
        <p class="setting-meta-desc" style="margin-bottom:12px;">
          Buttress auto-remediation does not expose bypass toggles for backups, conflict detection, or SHA-256 verification.
          Repairs must be explicitly triggered via the Remediation workbench or <code>buttress fix --apply</code>.
        </p>
        <div class="kv-list" style="margin-bottom:18px;">
          <div class="kv-row"><span class="kv-key">Pre-Edit Backup Directory</span><span class="kv-val mono">${escapeHtml(ro.remediation_backup_dir || ".buttress/backups")}</span></div>
          <div class="kv-row"><span class="kv-key">Transaction Audit Ledger</span><span class="kv-val mono">${escapeHtml(ro.remediation_history_file || ".buttress/remediation_history.json")}</span></div>
          <div class="kv-row"><span class="kv-key">Stale File Protection</span><span class="kv-val">SHA-256 verification before write &amp; rollback</span></div>
          <div class="kv-row"><span class="kv-key">Post-Fix Verification</span><span class="kv-val">Re-scans workspace &amp; checks remaining findings</span></div>
        </div>

        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px;">
          <h2 class="settings-section-title" style="margin:0;">Registered Remediation Rules (${rules.length})</h2>
          <button id="set-open-rem" class="btn btn-secondary btn-sm" type="button">Open Remediation Workbench</button>
        </div>
        ${
          rules.length === 0
            ? emptyStateHtml("No Remediation Rules Reported", "Active remediation metadata could not be enumerated.")
            : `
          <div class="table-scroll">
            <table class="data-table">
              <thead><tr><th scope="col">Rule ID</th><th scope="col">Description</th><th scope="col">Safety</th></tr></thead>
              <tbody>
                ${rules
                  .map(
                    (r) => `
                  <tr>
                    <td class="mono text-strong">${escapeHtml(r.rule_id || r.name || "rule")}</td>
                    <td class="text-secondary">${escapeHtml(r.description || "")}</td>
                    <td class="mono text-secondary">${escapeHtml(r.safety || "safe")}</td>
                  </tr>
                `
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        `
        }
      `);
      document.getElementById("set-open-rem")?.addEventListener("click", () => store.navigate("remediation"));
    } else {
      const allTypes = contractTypesData?.types || [];
      const builtins = allTypes.filter((t) => t.is_builtin || t.contract_type === "custom" || t.contract_type === "declarative");
      const customPlugins = allTypes.filter((t) => !t.is_builtin && t.contract_type !== "custom" && t.contract_type !== "declarative");

      renderBannerShell(`
        <h2 class="settings-section-title">Custom Contract Plugin Discovery</h2>
        <div class="setting-field">
          <div>
            <label for="set-plugins" class="setting-meta-label">Configured Plugin Paths / Modules</label>
            <div class="setting-meta-desc">Relative <code>.py</code> files or dotted Python modules subclassing <code>BaseContract</code> (one per line). Validated via <code>PluginLoader</code> before save.</div>
          </div>
          <textarea id="set-plugins" class="textarea mono" placeholder="plugins/custom_contract.py">${escapeHtml((draftValues.plugins || []).join("\n"))}</textarea>
        </div>

        <div class="bento-grid-2" style="margin-top:16px;">
          <div class="panel-surface panel-body">
            <div class="settings-section-title">Built-in Contract Types (${builtins.length})</div>
            <div class="mono text-secondary" style="font-size:11.5px; display:flex; flex-direction:column; gap:4px;">
              ${builtins.map((b) => `<div>${escapeHtml(b.contract_type)} (${escapeHtml(b.class_name)})</div>`).join("")}
            </div>
          </div>

          <div class="panel-surface panel-body">
            <div class="settings-section-title">External Contract Plugins (${customPlugins.length})</div>
            ${
              customPlugins.length === 0
                ? `<div class="text-muted" style="font-size:12px;">No external contract plugins loaded.</div>`
                : `<div class="mono text-strong" style="font-size:11.5px; display:flex; flex-direction:column; gap:4px;">${customPlugins
                    .map((p) => `<div>${escapeHtml(p.contract_type)} (${escapeHtml(p.class_name)})</div>`)
                    .join("")}</div>`
            }
          </div>
        </div>

        <h2 class="settings-section-title" style="margin-top:20px;">Third-Party Manifest Audit (Read-Only Query)</h2>
        <div class="kv-list">
          <div class="kv-row"><span class="kv-key">Manifest Sources</span><span class="kv-val mono">${(extDepsData?.manifest_sources || []).length ? escapeHtml(extDepsData.manifest_sources.join(", ")) : "None detected"}</span></div>
          <div class="kv-row"><span class="kv-key">Undeclared External Imports</span><span class="kv-val mono ${(extDepsData?.undeclared_modules || []).length ? "text-err" : "text-pass"}">${(extDepsData?.undeclared_modules || []).length}</span></div>
          <div class="kv-row"><span class="kv-key">Uninstalled Dependencies</span><span class="kv-val mono">${(extDepsData?.uninstalled_modules || []).length}</span></div>
        </div>
      `);

      bindListInput("set-plugins", "plugins");
    }
  }

  container.querySelectorAll("[data-set-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      activeTab = btn.getAttribute("data-set-tab");
      errorMsg = "";
      container.querySelectorAll("[data-set-tab]").forEach((b) => b.classList.toggle("active", b === btn));
      const rendering = renderTab();
      const seq = tabSeq;
      rendering.catch((err) => {
        if (!isStale() && seq === tabSeq) {
          host.innerHTML = `<div class="panel-surface panel-body text-err">${escapeHtml(err.message)}</div>`;
        }
      });
    });
  });

  try {
    await refreshAllData();
  } catch (err) {
    if (isStale()) return;
    errorMsg = err?.message || "Failed to load workspace settings.";
    if (CONFIG_TABS.has(activeTab) || activeTab === "remediation") {
      host.innerHTML = `<div class="panel-surface panel-body text-err">${escapeHtml(errorMsg)}</div>`;
    }
    return;
  }
  if (!isStale()) {
    await renderTab();
  }
}
