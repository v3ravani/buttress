/**
 * Shared DOM, escaping, clipboard, modal, and notification helpers.
 */

export function escapeHtml(str) {
  if (str === null || str === undefined) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

export function debounce(fn, delayMs = 150) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), delayMs);
  };
}

export function showToast(title, message = "", variant = "info") {
  const region = document.getElementById("toast-region");
  if (!region) return;
  const el = document.createElement("div");
  el.className = `toast ${variant}`;
  el.innerHTML = `
    <div class="toast-title">${escapeHtml(title)}</div>
    ${message ? `<div class="toast-msg">${escapeHtml(message)}</div>` : ""}
  `;
  region.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 4200);
}

export async function copyToClipboard(text, label = "Copied") {
  try {
    await navigator.clipboard.writeText(text);
    showToast(label, "Copied to clipboard.", "pass");
  } catch (_err) {
    showToast("Copy failed", "Clipboard unavailable in this browser context.", "err");
  }
}

export function openConfirmModal({ title, bodyHtml, confirmLabel = "Confirm", dangerous = false }) {
  return new Promise((resolve) => {
    const previouslyFocused = document.activeElement;
    const backdrop = document.getElementById("confirm-modal-backdrop");
    const titleEl = document.getElementById("confirm-modal-title");
    const bodyEl = document.getElementById("confirm-modal-body");
    const btnClose = document.getElementById("confirm-modal-close");
    const btnCancel = document.getElementById("confirm-modal-cancel");
    const btnAccept = document.getElementById("confirm-modal-accept");

    titleEl.textContent = title;
    bodyEl.innerHTML = bodyHtml;
    btnAccept.textContent = confirmLabel;
    btnAccept.className = dangerous ? "btn btn-danger-outline btn-sm" : "btn btn-primary btn-sm";
    backdrop.hidden = false;
    (dangerous ? btnCancel : btnAccept).focus();

    function cleanup(result) {
      backdrop.hidden = true;
      btnClose.removeEventListener("click", onCancel);
      btnCancel.removeEventListener("click", onCancel);
      btnAccept.removeEventListener("click", onAccept);
      backdrop.removeEventListener("click", onBackdrop);
      document.removeEventListener("keydown", onKey);
      if (previouslyFocused && document.contains(previouslyFocused) && typeof previouslyFocused.focus === "function") {
        previouslyFocused.focus();
      }
      resolve(result);
    }

    function onCancel() { cleanup(false); }
    function onAccept() { cleanup(true); }
    function onBackdrop(e) {
      if (e.target === backdrop) cleanup(false);
    }
    function onKey(e) {
      if (e.key === "Escape") cleanup(false);
    }

    btnClose.addEventListener("click", onCancel);
    btnCancel.addEventListener("click", onCancel);
    btnAccept.addEventListener("click", onAccept);
    backdrop.addEventListener("click", onBackdrop);
    document.addEventListener("keydown", onKey);
  });
}

export function emptyStateHtml(title, description, actionHtml = "") {
  return `
    <div class="empty-state">
      <div class="empty-state-title">${escapeHtml(title)}</div>
      <p class="empty-state-desc">${escapeHtml(description)}</p>
      ${actionHtml}
    </div>
  `;
}

export function severityDotHtml(severity) {
  const sev = String(severity || "info").toLowerCase();
  const cls = sev === "error" ? "err" : sev === "warning" ? "warn" : "";
  const label = sev.charAt(0).toUpperCase() + sev.slice(1);
  return `<span class="status-indicator ${cls}"><span class="status-dot"></span>${escapeHtml(label)}</span>`;
}

export function mountProgressLoader(container, label = "Loading…") {
  if (!container) return { setProgress: () => {}, done: () => {} };
  let pct = 14;
  container.innerHTML = `
    <div class="panel panel-body" style="display:flex; flex-direction:column; gap:10px;">
      <div style="display:flex; justify-content:space-between; align-items:center; font-size:12.5px;">
        <span class="text-secondary">${escapeHtml(label)}</span>
        <span class="mono text-strong" data-progress-pct style="font-weight:600;">${pct}%</span>
      </div>
      <div class="bar-track" style="height:6px;">
        <div class="bar-fill" data-progress-bar style="width:${pct}%;"></div>
      </div>
    </div>
  `;

  const pctEl = () => container.querySelector("[data-progress-pct]");
  const barEl = () => container.querySelector("[data-progress-bar]");

  function setProgress(nextPct, nextLabel) {
    pct = Math.max(0, Math.min(100, Math.round(nextPct)));
    const pe = pctEl();
    const be = barEl();
    if (pe) pe.textContent = `${pct}%`;
    if (be) be.style.width = `${pct}%`;
    if (nextLabel && container.querySelector(".text-secondary")) {
      container.querySelector(".text-secondary").textContent = nextLabel;
    }
  }

  const timer = setInterval(() => {
    if (pct < 88) {
      setProgress(pct + Math.max(3, Math.round((90 - pct) * 0.25)));
    }
  }, 160);

  return {
    setProgress,
    done() {
      clearInterval(timer);
      setProgress(100);
    },
    stop() {
      clearInterval(timer);
    },
  };
}
