/**
 * Remediation Workbench — 3-Pane Suggestions + Unified AST Diff + Impact Summary, Boundary Sync & Rollback History.
 */
import { API } from "../core/api.js";
import { store } from "../core/state.js";
import { emptyStateHtml, escapeHtml, openConfirmModal, showToast } from "../core/dom.js";
import { renderDiffViewerHtml } from "../components/diff_viewer.js";

function fixabilityLabel(fixability) {
  if (fixability === "automatic") return { cls: "pass", label: "Auto-Fixable" };
  if (fixability === "requires_input") return { cls: "warn", label: "Needs Input" };
  if (fixability === "blocked") return { cls: "err", label: "Blocked" };
  return { cls: "", label: "Manual Fix" };
}

function showRemediationApplyToast(res, actionLabel) {
  const txId = res?.transaction?.tx_id || "Transaction";
  const verification = res?.verification;
  if (verification?.passed === true) {
    const message = verification.message || "Post-fix checks passed.";
    showToast(
      actionLabel,
      `${txId}: Transaction was applied and verified: ${message}`,
      "pass"
    );
    return;
  }

  const verificationAvailable = Boolean(verification);
  const title = verificationAvailable
    ? `${actionLabel}, verification failed`
    : `${actionLabel}, verification unavailable`;
  const message =
    verification?.message ||
    (verificationAvailable
      ? "Post-fix verification did not pass."
      : "No verification result was returned.");
  const result = verificationAvailable ? "did not pass" : "is unavailable";
  showToast(
    title,
    `${txId}: Transaction was applied. Verification ${result}: ${message}`,
    "err"
  );
}

export async function renderRemediation(container, { isStale }) {
  container.innerHTML = `
    <div class="page-header-bar">
      <div>
        <h1 class="page-title">Auto-Remediation</h1>
        <p class="page-subtitle">Review suggested architectural fixes, inspect AST source diffs, apply atomic transactions, or synchronize module boundaries.</p>
      </div>
      <div class="tab-bar" role="tablist">
        <button class="tab-btn active" data-rem-mode="fixes" type="button">AST Fixes</button>
        <button class="tab-btn" data-rem-mode="sync" type="button">Boundary Sync</button>
        <button class="tab-btn" data-rem-mode="history" type="button">History &amp; Undo</button>
      </div>
    </div>

    <div id="rem-mode-fixes" style="display:flex; flex-direction:column; gap:16px;">
      <div class="panel" style="padding:10px 14px; display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:10px;">
        <div style="display:flex; align-items:center; gap:10px; flex-wrap:wrap; min-width:0; max-width:100%;">
          <select id="sel-rem-scope" class="select select-sm" aria-label="Remediation scope">
            <option value="project">Scope: Entire Project</option>
            <option value="file">Scope: File</option>
            <option value="contract">Scope: Contract</option>
          </select>
          <select id="sel-rem-file" class="select select-sm mono" aria-label="Filter by file" style="max-width:100%; min-width:0;" hidden>
            <option value="">Select file…</option>
          </select>
          <select id="sel-rem-contract" class="select select-sm" aria-label="Filter by contract" style="max-width:100%; min-width:0;" hidden>
            <option value="">Select contract…</option>
          </select>
          <label style="display:inline-flex; align-items:center; gap:6px; font-size:12px; cursor:pointer;">
            <input id="chk-rem-include-stale" type="checkbox">
            <span>Include stale ignores</span>
          </label>
          <span class="text-secondary mono" id="rem-plan-stats" style="font-size:12px;">Evaluating proposals…</span>
        </div>
        <div style="display:flex; gap:8px;">
          <button id="btn-apply-single-fix" class="btn btn-secondary btn-sm" type="button" disabled>Apply Selected Fix</button>
          <button id="btn-fix-all" class="btn btn-primary btn-sm" type="button" disabled>Apply All Safe (0)</button>
        </div>
      </div>

      <div class="split-workbench-3">
        <!-- Left Suggestions List -->
        <div class="panel">
          <div class="panel-header">
            <span class="panel-title">Suggestions</span>
          </div>
          <div id="rem-suggestions-list" class="item-list">
            <div class="panel-body text-muted">Loading suggestions…</div>
          </div>
        </div>

        <!-- Center Diff Viewer -->
        <div id="rem-diff-container">
          ${renderDiffViewerHtml(null)}
        </div>

        <!-- Right Impact Summary -->
        <div class="panel">
          <div class="panel-header">
            <span class="panel-title">Impact &amp; Safety</span>
          </div>
          <div class="panel-body" id="rem-impact-summary">
            <div class="text-muted">Select a proposal to review impact.</div>
          </div>
        </div>
      </div>
    </div>

    <!-- Boundary Sync Mode -->
    <div id="rem-mode-sync" style="display:none;" class="panel">
      <div class="panel-header">
        <span class="panel-title" id="rem-sync-title">Configuration Boundary Sync</span>
        <button id="btn-apply-sync" class="btn btn-primary btn-sm" type="button">Apply Sync Changes</button>
      </div>
      <div id="sync-proposals-panel" class="panel-body">
        <div class="text-muted">Computing dependency synchronization proposals…</div>
      </div>
    </div>

    <!-- History & Undo Mode -->
    <div id="rem-mode-history" style="display:none;" class="panel">
      <div class="panel-header">
        <span class="panel-title">Remediation Transaction History</span>
        <button id="btn-refresh-history" class="btn btn-secondary btn-sm" type="button">Refresh</button>
      </div>
      <div id="remediation-history-container">
        <div class="panel-body text-muted">Loading transactions…</div>
      </div>
    </div>
  `;

  let currentPlan = null;
  let activeProposal = null;
  let selectedFindingId = store.get().selectedFindingId;
  let proposalSeq = 0;
  let planSeq = 0;
  let syncSeq = 0;
  let historySeq = 0;
  let fileOptSeq = 0;
  let contractOptSeq = 0;
  let includeStaleSeq = 0;
  let fileCacheGeneration = 0;
  let contractOptionsPromise = null;
  const fileOptionsCache = new Map();
  const fileOptionsInFlight = new Map();

  const scopeSelect = document.getElementById("sel-rem-scope");
  const fileSelect = document.getElementById("sel-rem-file");
  const contractSelect = document.getElementById("sel-rem-contract");
  const includeStaleCheck = document.getElementById("chk-rem-include-stale");
  const suggestionsList = document.getElementById("rem-suggestions-list");
  const diffContainer = document.getElementById("rem-diff-container");
  const impactSummary = document.getElementById("rem-impact-summary");
  const btnApplySingle = document.getElementById("btn-apply-single-fix");
  const btnFixAll = document.getElementById("btn-fix-all");

  function extractPlanFiles(plan) {
    const files = new Set();
    for (const p of plan?.proposals || []) {
      if (!p?.file_path) continue;
      const posix = String(p.file_path).replace(/\\/g, "/").trim();
      if (posix) files.add(posix);
    }
    return Array.from(files).sort();
  }

  function renderFileOptions(files) {
    const previous = fileSelect.value;
    const optionFiles = previous && !files.includes(previous) ? [...files, previous].sort() : files;
    fileSelect.innerHTML =
      `<option value="">Select file…</option>` +
      optionFiles.map((f) => `<option value="${escapeHtml(f)}">${escapeHtml(f)}</option>`).join("");
    fileSelect.value = previous || "";
  }

  function renderContractOptions(contracts) {
    const names = [];
    const seen = new Set();
    for (const c of contracts || []) {
      const name = typeof c?.name === "string" ? c.name.trim() : "";
      if (name && !seen.has(name)) {
        seen.add(name);
        names.push(name);
      }
    }
    const previous = contractSelect.value;
    if (previous && !seen.has(previous)) {
      seen.add(previous);
      names.push(previous);
    }
    contractSelect.innerHTML =
      `<option value="">Select contract…</option>` +
      names.map((n) => `<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`).join("");
    contractSelect.value = previous || "";
  }

  function fetchProjectPlanForCache(includeStale) {
    const gen = fileCacheGeneration;
    const inFlight = fileOptionsInFlight.get(includeStale);
    if (inFlight && inFlight.gen === gen) {
      return inFlight.promise;
    }
    const promise = API.getRemediationPlan({
      scope: "project",
      include_stale: includeStale,
    })
      .then((plan) => {
        if (gen === fileCacheGeneration) {
          fileOptionsCache.set(includeStale, extractPlanFiles(plan));
        }
        return plan;
      })
      .finally(() => {
        if (fileOptionsInFlight.get(includeStale)?.promise === promise) {
          fileOptionsInFlight.delete(includeStale);
        }
      });
    fileOptionsInFlight.set(includeStale, { gen, promise });
    return promise;
  }

  async function ensureFileOptions(includeStale) {
    const seq = ++fileOptSeq;
    if (fileOptionsCache.has(includeStale)) {
      renderFileOptions(fileOptionsCache.get(includeStale));
      return;
    }
    try {
      await fetchProjectPlanForCache(includeStale);
      if (isStale() || seq !== fileOptSeq) return;
      renderFileOptions(fileOptionsCache.get(includeStale) || []);
    } catch (_err) {
      if (!isStale() && seq === fileOptSeq) {
        renderFileOptions([]);
      }
    }
  }

  async function ensureContractOptions() {
    const seq = ++contractOptSeq;
    try {
      if (!contractOptionsPromise) {
        contractOptionsPromise = store.ensureContracts().finally(() => {
          contractOptionsPromise = null;
        });
      }
      const res = await contractOptionsPromise;
      if (isStale() || seq !== contractOptSeq) return;
      renderContractOptions(res?.contracts || []);
    } catch (_err) {
      if (!isStale() && seq === contractOptSeq) {
        renderContractOptions([]);
      }
    }
  }

  function syncScopeControls() {
    const scope = scopeSelect.value;
    fileSelect.hidden = scope !== "file";
    contractSelect.hidden = scope !== "contract";
    if (scope === "file") {
      void ensureFileOptions(Boolean(includeStaleCheck?.checked));
    } else if (scope === "contract") {
      void ensureContractOptions();
    }
  }

  function resetOptionsAfterMutation() {
    fileCacheGeneration += 1;
    store.invalidateCache();
    fileOptionsCache.clear();
    fileOptionsInFlight.clear();
    clearPlanAndPreviewState({
      statsText: "Refreshing proposals…",
      impactText: "Refreshing proposals…",
    });
    if (scopeSelect.value === "file") {
      return ensureFileOptions(Boolean(includeStaleCheck?.checked));
    }
    return Promise.resolve();
  }

  async function selectProposal(findingId) {
    const seq = ++proposalSeq;
    selectedFindingId = findingId;
    store.set({ selectedFindingId: findingId });

    suggestionsList.querySelectorAll(".item-list-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-fid") === findingId);
    });

    const fallback = (currentPlan?.proposals || []).find((p) => p.finding_id === findingId) || null;
    let proposal = fallback;
    try {
      proposal = await API.getRemediationPreview(findingId);
    } catch (_err) {
      // Use plan proposal if preview unavailable
    }
    if (isStale() || seq !== proposalSeq) return;

    activeProposal = proposal;
    diffContainer.innerHTML = renderDiffViewerHtml(proposal);
    btnApplySingle.disabled = !(proposal && proposal.fixability === "automatic");

    if (!proposal) {
      impactSummary.innerHTML = `<div class="text-muted">No proposal details available.</div>`;
      return;
    }

    const fixMeta = fixabilityLabel(proposal.fixability);
    impactSummary.innerHTML = `
      <div style="display:flex; flex-direction:column; gap:12px;">
        <div>
          <span class="status-indicator ${fixMeta.cls}"><span class="status-dot"></span>${escapeHtml(fixMeta.label)}</span>
          <div class="mono text-strong" style="font-weight:600; margin-top:6px;">${escapeHtml(proposal.rule_name)}</div>
          <div class="text-secondary" style="font-size:12.5px; margin-top:4px;">${escapeHtml(proposal.explanation || "")}</div>
        </div>
        <div class="kv-list">
          <div class="kv-row"><span class="kv-key">File</span><span class="kv-val mono">${escapeHtml(proposal.file_path || "N/A")}</span></div>
          <div class="kv-row"><span class="kv-key">Safety</span><span class="kv-val">${escapeHtml(proposal.safety || "safe")}</span></div>
          <div class="kv-row"><span class="kv-key">Added Lines</span><span class="kv-val text-pass">+${proposal.diff?.added_lines ?? 0}</span></div>
          <div class="kv-row"><span class="kv-key">Removed Lines</span><span class="kv-val text-err">-${proposal.diff?.removed_lines ?? 0}</span></div>
        </div>
        ${proposal.blocked_reason
        ? `<div class="panel-surface panel-body text-err" style="font-size:12px; padding:10px;">Blocked: ${escapeHtml(proposal.blocked_reason)}</div>`
        : ""
      }
      </div>
    `;
  }

  function clearPlanAndPreviewState({
    statsText = "Evaluating proposals…",
    impactText = "Select a proposal to review impact.",
  } = {}) {
    currentPlan = null;
    activeProposal = null;
    ++proposalSeq;
    document.getElementById("rem-plan-stats").textContent = statsText;
    btnFixAll.textContent = "Apply All Safe (0)";
    btnFixAll.disabled = true;
    btnApplySingle.disabled = true;
    diffContainer.innerHTML = renderDiffViewerHtml(null);
    impactSummary.innerHTML = `<div class="text-muted">${escapeHtml(impactText)}</div>`;
  }

  function renderAwaitingFilterSelection(scope) {
    const label = scope === "file" ? "file" : "contract";
    const title = scope === "file" ? "Select a File" : "Select a Contract";
    const desc =
      scope === "file"
        ? "Choose a file from the dropdown above to load remediation proposals for that file."
        : "Choose a contract from the dropdown above to load remediation proposals for that contract.";
    clearPlanAndPreviewState({
      statsText: `Select a ${label} to evaluate proposals.`,
      impactText: `Select a ${label} and proposal to review impact.`,
    });
    suggestionsList.innerHTML = emptyStateHtml(title, desc);
  }

  async function loadPlan() {
    const seq = ++planSeq;
    const scope = scopeSelect.value;
    const includeStale = Boolean(includeStaleCheck?.checked);

    if (scope === "file" && !fileSelect.value) {
      renderAwaitingFilterSelection("file");
      return;
    }
    if (scope === "contract" && !contractSelect.value) {
      renderAwaitingFilterSelection("contract");
      return;
    }

    const planParams = {
      scope,
      include_stale: includeStale,
    };
    if (scope === "file") {
      planParams.file = fileSelect.value;
    } else if (scope === "contract") {
      planParams.contract = contractSelect.value;
    }

    clearPlanAndPreviewState({
      statsText: "Evaluating proposals…",
      impactText: "Loading proposals…",
    });
    suggestionsList.innerHTML = `<div class="panel-body text-muted">Evaluating proposals…</div>`;
    try {
      const nextPlan =
        scope === "project"
          ? await fetchProjectPlanForCache(includeStale)
          : await API.getRemediationPlan(planParams);
      if (isStale() || seq !== planSeq) return;
      currentPlan = nextPlan;

      const rawProposals = currentPlan.proposals || [];
      const order = { automatic: 0, requires_input: 1, blocked: 2, manual: 3 };
      const proposals = rawProposals.slice().sort((a, b) => (order[a.fixability] ?? 9) - (order[b.fixability] ?? 9));
      const eligibleCount = currentPlan.eligible_proposals_count || 0;
      const safeProposals = proposals.filter((p) => p.fixability === "automatic" && p.safety === "safe" && !p.blocked_reason);
      const safeCount = currentPlan.safe_eligible_proposals_count ?? safeProposals.length;
      document.getElementById("rem-plan-stats").textContent =
        `${proposals.length} proposal${proposals.length === 1 ? "" : "s"} · ${safeCount} safe (${eligibleCount} auto-fixable) across ${currentPlan.total_files || 0} file(s)`;
      btnFixAll.textContent = `Apply All Safe (${safeCount})`;
      btnFixAll.disabled = safeCount === 0;

      if (proposals.length === 0) {
        activeProposal = null;
        ++proposalSeq;
        btnFixAll.disabled = true;
        btnApplySingle.disabled = true;
        diffContainer.innerHTML = renderDiffViewerHtml(null);
        if (scope === "file" || scope === "contract") {
          const targetDesc =
            scope === "file"
              ? "No remediation proposals matched the selected file."
              : "No remediation proposals matched the selected contract.";
          suggestionsList.innerHTML = emptyStateHtml("No proposals for this target", targetDesc);
          impactSummary.innerHTML = `<div class="text-muted">No pending remediations for this target.</div>`;
        } else {
          suggestionsList.innerHTML = emptyStateHtml("Zero Active Proposals", "All contracts are clean or have no actionable violations.");
          impactSummary.innerHTML = `<div class="text-muted">No pending remediations.</div>`;
        }
        return;
      }

      suggestionsList.innerHTML = proposals
        .map((p) => {
          const meta = fixabilityLabel(p.fixability);
          return `
          <button class="item-list-btn" data-fid="${escapeHtml(p.finding_id)}" type="button">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
              <span class="mono text-strong truncate" style="font-size:12px; font-weight:600;">${escapeHtml(p.rule_name)}</span>
              <span class="status-indicator ${meta.cls}" style="font-size:11px;"><span class="status-dot"></span>${escapeHtml(meta.label)}</span>
            </div>
            <span class="mono text-muted truncate" style="font-size:11px;">${escapeHtml(p.file_path || p.explanation)}</span>
          </button>
        `;
        })
        .join("");

      suggestionsList.querySelectorAll(".item-list-btn").forEach((btn) => {
        btn.addEventListener("click", () => selectProposal(btn.getAttribute("data-fid")));
      });

      const initialId =
        (selectedFindingId && proposals.some((p) => p.finding_id === selectedFindingId) && selectedFindingId) ||
        proposals[0].finding_id;
      await selectProposal(initialId);
    } catch (err) {
      if (!isStale() && seq === planSeq) {
        clearPlanAndPreviewState({
          statsText: "Failed to evaluate proposals.",
          impactText: "Proposal evaluation failed.",
        });
        suggestionsList.innerHTML = `<div class="panel-body text-err">${escapeHtml(err.message)}</div>`;
      }
    }
  }

  async function loadSyncProposals() {
    const seq = ++syncSeq;
    const panel = document.getElementById("sync-proposals-panel");
    try {
      const res = await API.getSyncPreview();
      if (isStale() || seq !== syncSeq) return;
      const configFileLabel = res.config_file || store.get().project?.config_file || "configuration file";
      const syncTitleEl = document.getElementById("rem-sync-title");
      if (syncTitleEl) syncTitleEl.textContent = `Configuration Boundary Sync (${configFileLabel})`;
      const entries = Object.entries(res.proposals || {});
      if (entries.length === 0 || res.changed === false) {
        panel.innerHTML = emptyStateHtml("Boundaries Synchronized", `Declared module dependencies in ${configFileLabel} match actual static imports.`);
        return;
      }
      panel.innerHTML = `
        <div class="table-scroll">
          <table class="data-table">
            <thead><tr><th scope="col">Module</th><th scope="col">Detected Dependencies</th><th scope="col">Status</th></tr></thead>
            <tbody>
              ${entries
          .map(
            ([mod, deps]) => `
                <tr>
                  <td class="mono text-strong" style="font-weight:600;">${escapeHtml(mod)}</td>
                  <td class="mono text-secondary">${escapeHtml((deps || []).join(", ") || "(none)")}</td>
                  <td><span class="status-indicator warn"><span class="status-dot"></span>Pending Sync</span></td>
                </tr>
              `
          )
          .join("")}
            </tbody>
          </table>
        </div>
      `;
    } catch (err) {
      if (!isStale() && seq === syncSeq) {
        panel.innerHTML = `<div class="text-err">${escapeHtml(err.message)}</div>`;
      }
    }
  }

  async function loadHistory() {
    const seq = ++historySeq;
    const host = document.getElementById("remediation-history-container");
    try {
      const res = await API.getRemediationHistory();
      if (isStale() || seq !== historySeq) return;
      const txs = res.transactions || [];
      if (txs.length === 0) {
        host.innerHTML = `<div class="panel-body">${emptyStateHtml("No Transactions Recorded", "Applied auto-remediation patches are logged here for safe one-click rollback.")}</div>`;
        return;
      }
      host.innerHTML = `
        <div class="table-scroll">
          <table class="data-table">
            <thead>
              <tr>
                <th scope="col">Transaction ID</th>
                <th scope="col">Timestamp</th>
                <th scope="col">Files Modified</th>
                <th scope="col">Status</th>
                <th scope="col" style="text-align:right;">Action</th>
              </tr>
            </thead>
            <tbody>
              ${txs
          .map((t) => {
            const dt = new Date((t.timestamp || 0) * 1000).toLocaleString();
            return `
                  <tr>
                    <td class="mono text-strong">${escapeHtml(t.tx_id)}</td>
                    <td class="mono text-secondary">${escapeHtml(dt)}</td>
                    <td class="mono text-secondary">${escapeHtml((t.modified_files || []).join(", "))}</td>
                    <td>${t.rolled_back ? `<span class="status-indicator err"><span class="status-dot"></span>Rolled Back</span>` : `<span class="status-indicator pass"><span class="status-dot"></span>Applied</span>`}</td>
                    <td style="text-align:right;">
                      ${!t.rolled_back ? `<button class="btn btn-secondary btn-sm btn-undo-tx" data-tx-id="${escapeHtml(t.tx_id)}" type="button">Undo</button>` : `<span class="text-muted">Restored</span>`}
                    </td>
                  </tr>
                `;
          })
          .join("")}
            </tbody>
          </table>
        </div>
      `;
      host.querySelectorAll(".btn-undo-tx").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const txId = btn.getAttribute("data-tx-id");
          const ok = await openConfirmModal({
            title: "Rollback Remediation Transaction",
            bodyHtml: `Restore all files modified by transaction <code class="mono">${escapeHtml(txId)}</code> to their pre-remediation state?`,
            confirmLabel: "Rollback Transaction",
            dangerous: true,
          });
          if (!ok) return;
          try {
            const resUndo = await API.undoRemediation(txId);
            await resetOptionsAfterMutation();
            const verification = resUndo.verification;
            if (verification?.passed === true) {
              showToast("Rollback complete", verification.message || `Restored ${txId}`, "pass");
            } else {
              const verificationAvailable = Boolean(verification);
              showToast(
                verificationAvailable ? "Rollback complete, verification failed" : "Rollback complete, verification unavailable",
                verification?.message || `Restored ${txId}, but post-rollback verification ${verificationAvailable ? "did not pass" : "is unavailable"}.`,
                "err"
              );
            }
            loadPlan();
            loadHistory();
          } catch (err) {
            showToast("Rollback failed", err.message, "err");
          }
        });
      });
    } catch (err) {
      if (!isStale() && seq === historySeq) {
        host.innerHTML = `<div class="panel-body text-err">${escapeHtml(err.message)}</div>`;
      }
    }
  }

  btnApplySingle.addEventListener("click", async () => {
    if (!activeProposal) return;
    const proposal = activeProposal;
    const needsReview = proposal.safety !== "safe";
    const warning = needsReview
      ? `<p class="text-err"><strong>Warning: ${escapeHtml(proposal.safety || "unknown")}</strong>. Review the diff before applying this fix.</p>`
      : "";
    const ok = await openConfirmModal({
      title: "Apply Remediation Patch",
      bodyHtml: `${warning}Apply automated AST fix for <code class="mono">${escapeHtml(proposal.rule_name)}</code> in <code class="mono">${escapeHtml(proposal.file_path || "")}</code>?`,
      confirmLabel: "Apply Fix",
      dangerous: needsReview,
    });
    if (!ok) return;
    try {
      const res = await API.applyRemediation({ finding_id: proposal.finding_id });
      await resetOptionsAfterMutation();
      showRemediationApplyToast(res, "Fix applied");
      await Promise.all([loadPlan(), loadHistory()]);
    } catch (err) {
      showToast("Apply failed", err.message, "err");
    }
  });

  btnFixAll.addEventListener("click", async () => {
    const scope = scopeSelect.value;
    if ((scope === "file" && !fileSelect.value) || (scope === "contract" && !contractSelect.value)) {
      return;
    }
    const safeProposals = (currentPlan?.proposals || []).filter(
      (p) => p.fixability === "automatic" && p.safety === "safe" && !p.blocked_reason
    );
    const safeCount = currentPlan?.safe_eligible_proposals_count ?? safeProposals.length;
    if (!currentPlan || safeCount === 0) return;
    const ok = await openConfirmModal({
      title: "Apply All Safe Remediations",
      bodyHtml: `Apply all <strong>${safeCount}</strong> safe auto-fixable patches atomically? Every transaction can be rolled back later.`,
      confirmLabel: "Apply All Safe",
    });
    if (!ok) return;
    try {
      const applyPayload = {
        scope,
        include_stale: Boolean(includeStaleCheck?.checked),
        safe_only: true,
        selected_proposal_ids: safeProposals.map((p) => p.proposal_id),
      };
      if (scope === "file") {
        applyPayload.file = fileSelect.value;
      } else if (scope === "contract") {
        applyPayload.contract = contractSelect.value;
      }
      const res = await API.applyRemediation(applyPayload);
      await resetOptionsAfterMutation();
      showRemediationApplyToast(res, "Batch fix applied");
      await Promise.all([loadPlan(), loadHistory()]);
    } catch (err) {
      showToast("Batch apply failed", err.message, "err");
    }
  });

  document.getElementById("btn-apply-sync").addEventListener("click", async () => {
    const configFileLabel = store.get().project?.config_file || "configuration file";
    const ok = await openConfirmModal({
      title: "Synchronize Module Boundaries",
      bodyHtml: `Write computed dependency boundaries into <code>${escapeHtml(configFileLabel)}</code>?`,
      confirmLabel: "Apply Sync",
    });
    if (!ok) return;
    try {
      const res = await API.applySync();
      const targetLabel = res.config_file || configFileLabel;
      store.invalidateCache();
      showToast("Sync applied", res.changed ? `Updated ${targetLabel} boundaries.` : "Configuration already up to date.", "pass");
      await loadSyncProposals();
    } catch (err) {
      showToast("Sync failed", err.message, "err");
    }
  });

  scopeSelect.addEventListener("change", () => {
    syncScopeControls();
    loadPlan();
  });
  fileSelect.addEventListener("change", loadPlan);
  contractSelect.addEventListener("change", loadPlan);
  includeStaleCheck?.addEventListener("change", async () => {
    const staleSeq = ++includeStaleSeq;
    const expectedScope = scopeSelect.value;
    const expectedIncludeStale = Boolean(includeStaleCheck.checked);
    if (expectedScope === "file") {
      await ensureFileOptions(expectedIncludeStale);
      if (
        isStale() ||
        staleSeq !== includeStaleSeq ||
        scopeSelect.value !== expectedScope ||
        Boolean(includeStaleCheck?.checked) !== expectedIncludeStale
      ) {
        return;
      }
    }
    await loadPlan();
  });
  document.getElementById("btn-refresh-history").addEventListener("click", loadHistory);

  container.querySelectorAll("[data-rem-mode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const mode = btn.getAttribute("data-rem-mode");
      container.querySelectorAll("[data-rem-mode]").forEach((b) => b.classList.toggle("active", b === btn));
      document.getElementById("rem-mode-fixes").style.display = mode === "fixes" ? "flex" : "none";
      document.getElementById("rem-mode-sync").style.display = mode === "sync" ? "block" : "none";
      document.getElementById("rem-mode-history").style.display = mode === "history" ? "block" : "none";
    });
  });

  await Promise.all([loadPlan(), loadSyncProposals(), loadHistory()]);
}
