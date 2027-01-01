/**
 * Settings > Help Subsection — Live CLI Command Reference, Getting Started,
 * Troubleshooting Guide, Configuration Reference & Documentation Links.
 */
import { API } from "../core/api.js";
import { copyToClipboard, emptyStateHtml, escapeHtml } from "../core/dom.js";

const GETTING_STARTED_STEPS = [
  {
    step: "1. Install Buttress",
    cmd: "pip install buttress",
    desc: "Install Buttress in your Python >= 3.10 environment so CLI commands and the pytest plugin are available.",
  },
  {
    step: "2. Initialize Project Configuration",
    cmd: "buttress init",
    desc: "Auto-discover source roots (`src/` or flat packages) and generate `buttress.toml`.",
  },
  {
    step: "3. Run Initial Scan",
    cmd: "buttress scan --full",
    desc: "Index Python source files statically via AST/LibCST without executing any project code.",
  },
  {
    step: "4. Inspect the Architecture Graph",
    cmd: "buttress graph --format mermaid",
    desc: "Export dependency topology or launch `buttress show` to explore package clusters visually.",
  },
  {
    step: "5. Explore Module Dependencies",
    cmd: "buttress explain myapp.web myapp.db",
    desc: "Trace shortest dependency paths or inspect inbound/outbound module links via `buttress map`.",
  },
  {
    step: "6. Create and Audit Contracts",
    cmd: "buttress contracts audit",
    desc: "Define layer, forbidden, protected, custom, or module boundary rules and verify rule consistency.",
  },
  {
    step: "7. Evaluate Violations",
    cmd: "buttress check --fail-on error",
    desc: "Validate contracts in CI or locally; returns exit code 1 when architectural violations fail the configured threshold.",
  },
  {
    step: "8. Preview and Apply Remediation",
    cmd: "buttress fix --preview",
    desc: "Review surgical LibCST source diffs cleanly before applying atomic fixes (`buttress fix --apply`, reversible via `--undo`).",
  },
  {
    step: "9. Track Baselines & Drift",
    cmd: "buttress baseline diff",
    desc: "Freeze pre-existing debt in `buttress.baseline.json` and catch only newly introduced boundary violations.",
  },
  {
    step: "10. Export CI Reports",
    cmd: "buttress check -f sarif -o buttress.sarif",
    desc: "Export JSON, SARIF 2.1.0, Graphviz DOT, or Mermaid reports from the Reports view or CLI.",
  },
];

export async function renderHelpSection(host, { isStale }) {
  host.innerHTML = `
    <div style="display:flex; flex-direction:column; gap:14px;">
      <div style="display:flex; align-items:center; justify-content:space-between; flex-wrap:wrap; gap:10px;">
        <div>
          <h2 class="panel-title">Help &amp; CLI Reference</h2>
          <p class="setting-meta-desc">Live command introspection, onboarding workflow, troubleshooting, and verified docs.</p>
        </div>
        <div class="tab-bar" role="tablist" aria-label="Help sections">
          <button class="tab-btn active" data-help-tab="cli" type="button">CLI Reference</button>
          <button class="tab-btn" data-help-tab="start" type="button">Getting Started</button>
          <button class="tab-btn" data-help-tab="troubleshoot" type="button">Troubleshooting</button>
          <button class="tab-btn" data-help-tab="config" type="button">Configuration</button>
          <button class="tab-btn" data-help-tab="docs" type="button">Documentation</button>
        </div>
      </div>

      <div id="help-tab-body" class="text-muted">Loading CLI metadata…</div>
      <div id="help-doc-reader" class="panel" hidden></div>
    </div>
  `;

  let cliData;
  let aboutData;
  try {
    [cliData, aboutData] = await Promise.all([
      API.getHelpCli(),
      API.getAbout().catch(() => ({ docs: [] })),
    ]);
  } catch (err) {
    if (isStale()) return;
    const bodyEl = document.getElementById("help-tab-body");
    if (bodyEl) {
      bodyEl.innerHTML = `<div class="panel-surface panel-body text-err">Failed to load CLI reference: ${escapeHtml(err?.message || "Unknown error")}</div>`;
    }
    return;
  }
  if (isStale()) return;

  let activeHelpTab = "cli";
  const bodyEl = document.getElementById("help-tab-body");
  const readerEl = document.getElementById("help-doc-reader");

  function renderCliTab() {
    const commands = cliData?.commands || [];
    const categories = Array.from(new Set(commands.map((c) => c.category)));

    bodyEl.innerHTML = `
      <div style="display:flex; gap:8px; flex-wrap:wrap; margin-bottom:12px;">
        <input id="help-cli-search" class="input input-sm mono" type="search" placeholder="Search commands, flags, or descriptions…" style="flex:1; min-width:200px;">
        <select id="help-cli-cat" class="select select-sm" aria-label="Filter CLI category">
          <option value="all">All Categories (${commands.length})</option>
          ${categories.map((cat) => `<option value="${escapeHtml(cat)}">${escapeHtml(cat)}</option>`).join("")}
        </select>
      </div>

      <details class="panel-surface panel-body" style="margin-bottom:12px;">
        <summary style="cursor:pointer; font-size:12px; font-weight:600; color:var(--text-strong);">
          Global Root Options (${(cliData.global_options || []).length} options · buttress v${escapeHtml(cliData.version || "")})
        </summary>
        <div class="table-scroll" style="margin-top:8px;">
          <table class="data-table">
            <thead><tr><th scope="col">Flag</th><th scope="col">Description</th></tr></thead>
            <tbody>
              ${(cliData.global_options || [])
        .map(
          (opt) => `
                <tr>
                  <td class="mono text-strong" style="white-space:nowrap;">${escapeHtml(opt.flags.join(", "))}</td>
                  <td class="text-secondary">${escapeHtml(opt.help)}</td>
                </tr>
              `
        )
        .join("")}
            </tbody>
          </table>
        </div>
      </details>

      <div id="help-cli-list"></div>
    `;

    const searchInput = document.getElementById("help-cli-search");
    const catSelect = document.getElementById("help-cli-cat");
    const listEl = document.getElementById("help-cli-list");

    function renderCommands() {
      const q = searchInput.value.trim().toLowerCase();
      const cat = catSelect.value;
      const filtered = commands.filter((c) => {
        if (cat !== "all" && c.category !== cat) return false;
        if (!q) return true;
        const paramText = [...(c.arguments || []), ...(c.options || [])]
          .map((p) => `${p.flags.join(" ")} ${p.help}`)
          .join(" ")
          .toLowerCase();
        return (
          c.name.toLowerCase().includes(q) ||
          c.description.toLowerCase().includes(q) ||
          c.category.toLowerCase().includes(q) ||
          paramText.includes(q)
        );
      });

      if (filtered.length === 0) {
        listEl.innerHTML = emptyStateHtml("No Matching Commands", "Adjust your search term or category filter.");
        return;
      }

      listEl.innerHTML = filtered
        .map((c) => {
          const allParams = [...(c.arguments || []), ...(c.options || [])];
          return `
          <div class="cli-cmd-card" data-cli-cmd="${escapeHtml(c.name)}">
            <div class="cli-cmd-head">
              <div>
                <span class="mono text-strong" style="font-size:13px; font-weight:600;">${escapeHtml(c.name)}</span>
                <span class="text-muted" style="font-size:11.5px; margin-left:8px;">${escapeHtml(c.category)}</span>
              </div>
              <button class="btn btn-secondary btn-sm btn-copy-cli" data-cmd="${escapeHtml(c.example)}" type="button">Copy Example</button>
            </div>
            <p class="text-secondary" style="font-size:12px; margin-top:4px;">${escapeHtml(c.description || c.summary)}</p>
            <div class="cli-cmd-usage">
              <span>${escapeHtml(c.usage)}</span>
              <span class="text-muted" style="font-size:11px;">Example: <code>${escapeHtml(c.example)}</code></span>
            </div>
            ${allParams.length > 0
              ? `
              <details style="margin-top:8px;">
                <summary style="cursor:pointer; font-size:11.5px; color:var(--text-secondary);">Arguments &amp; Flags (${allParams.length})</summary>
                <div class="table-scroll" style="margin-top:6px;">
                  <table class="data-table">
                    <thead><tr><th scope="col">Param</th><th scope="col">Requirement / Default</th><th scope="col">Details</th></tr></thead>
                    <tbody>
                      ${allParams
                .map((p) => {
                  const reqLabel = p.required
                    ? "Required"
                    : p.default !== null && p.default !== undefined
                      ? `Optional (default: ${p.default})`
                      : "Optional";
                  const choicesStr = p.choices ? ` [${p.choices.join("|")}]` : "";
                  return `
                          <tr>
                            <td class="mono text-strong" style="white-space:nowrap;">${escapeHtml(p.flags.join(", "))}${escapeHtml(choicesStr)}</td>
                            <td class="text-muted" style="white-space:nowrap;">${escapeHtml(reqLabel)}</td>
                            <td class="text-secondary">${escapeHtml(p.help)}</td>
                          </tr>
                        `;
                })
                .join("")}
                    </tbody>
                  </table>
                </div>
              </details>
            `
              : ""
            }
          </div>
        `;
        })
        .join("");

      listEl.querySelectorAll(".btn-copy-cli").forEach((btn) => {
        btn.addEventListener("click", () => copyToClipboard(btn.getAttribute("data-cmd"), "Command copied"));
      });
    }

    searchInput.addEventListener("input", renderCommands);
    catSelect.addEventListener("change", renderCommands);
    renderCommands();
  }

  function renderGettingStartedTab() {
    bodyEl.innerHTML = `
      <div style="display:flex; flex-direction:column; gap:10px;">
        ${GETTING_STARTED_STEPS.map(
      (item) => `
          <div class="cli-cmd-card">
            <div class="cli-cmd-head">
              <span style="font-weight:600; font-size:12.5px; color:var(--text-strong);">${escapeHtml(item.step)}</span>
              <button class="btn btn-secondary btn-sm btn-copy-step" data-cmd="${escapeHtml(item.cmd)}" type="button">Copy</button>
            </div>
            <p class="text-secondary" style="font-size:12px; margin-top:4px;">${escapeHtml(item.desc)}</p>
            <div class="cli-cmd-usage"><span>${escapeHtml(item.cmd)}</span></div>
          </div>
        `
    ).join("")}
      </div>
    `;
    bodyEl.querySelectorAll(".btn-copy-step").forEach((btn) => {
      btn.addEventListener("click", () => copyToClipboard(btn.getAttribute("data-cmd"), "Command copied"));
    });
  }

  function renderTroubleshootTab() {
    const items = cliData?.troubleshooting || [];
    bodyEl.innerHTML = `
      <input id="help-ts-search" class="input input-sm" type="search" placeholder="Search error code, symptom, or topic…" style="width:100%; margin-bottom:12px;">
      <div id="help-ts-list"></div>
    `;
    const input = document.getElementById("help-ts-search");
    const listEl = document.getElementById("help-ts-list");

    function draw() {
      const q = input.value.trim().toLowerCase();
      const filtered = items.filter(
        (t) =>
          !q ||
          t.category.toLowerCase().includes(q) ||
          t.symptom.toLowerCase().includes(q) ||
          t.cause.toLowerCase().includes(q) ||
          t.resolution.toLowerCase().includes(q)
      );
      if (filtered.length === 0) {
        listEl.innerHTML = emptyStateHtml("No Troubleshooting Matches", "Try another keyword or error code (e.g. CFG_MISSING, PLG_LOAD_FAILED).");
        return;
      }
      listEl.innerHTML = filtered
        .map(
          (t) => `
        <div class="cli-cmd-card">
          <div class="cli-cmd-head">
            <div>
              <span style="font-weight:600; color:var(--text-strong);">${escapeHtml(t.symptom)}</span>
              <span class="text-muted" style="font-size:11px; margin-left:8px;">${escapeHtml(t.category)}</span>
            </div>
            <button class="btn btn-secondary btn-sm btn-copy-ts" data-cmd="${escapeHtml(t.command)}" type="button">Copy Fix Cmd</button>
          </div>
          <div class="kv-list" style="margin-top:8px;">
            <div class="kv-row"><span class="kv-key">Likely Cause</span><span class="kv-val" style="text-align:right; max-width:65%;">${escapeHtml(t.cause)}</span></div>
            <div class="kv-row"><span class="kv-key">Diagnose</span><span class="kv-val" style="text-align:right; max-width:65%;">${escapeHtml(t.diagnose)}</span></div>
            <div class="kv-row"><span class="kv-key">Resolution</span><span class="kv-val" style="text-align:right; max-width:65%;">${escapeHtml(t.resolution)}</span></div>
          </div>
          <div class="cli-cmd-usage"><span>${escapeHtml(t.command)}</span></div>
        </div>
      `
        )
        .join("");
      listEl.querySelectorAll(".btn-copy-ts").forEach((btn) => {
        btn.addEventListener("click", () => copyToClipboard(btn.getAttribute("data-cmd"), "Command copied"));
      });
    }

    input.addEventListener("input", draw);
    draw();
  }

  function renderConfigGuideTab() {
    const envs = cliData?.env_vars || [];
    const exampleToml = `source_roots = ["src"]\nproject_packages = ["myapp"]\nstrict = true\ninclude_type_checking = true\n\n[[contracts]]\nname = "Core Layering"\ntype = "layers"\ncontainers = ["myapp"]\nlayers = ["web", "services", "domain", "models"]`;
    bodyEl.innerHTML = `
      <div style="display:flex; flex-direction:column; gap:14px;">
        <div class="panel-surface panel-body">
          <div class="settings-section-title">Configuration Files &amp; 5-Tier Precedence</div>
          <p class="text-secondary" style="margin-bottom:8px;">
            Buttress discovers standalone <code>buttress.toml</code> first, then <code>[tool.buttress]</code> in <code>pyproject.toml</code>:
          </p>
          <div class="mono text-strong" style="font-size:12px;">
            1. CLI options &gt; 2. BUTTRESS_* environment variables &gt; 3. Selected profile &gt; 4. Project configuration merged over includes &gt; 5. Built-in defaults
          </div>
        </div>

        <div>
          <div class="settings-section-title">Supported Environment Variables</div>
          <div class="table-scroll">
            <table class="data-table">
              <thead><tr><th scope="col">Variable</th><th scope="col">Effect</th></tr></thead>
              <tbody>
                ${envs
        .map(
          (e) => `
                  <tr>
                    <td class="mono text-strong">${escapeHtml(e.name)}</td>
                    <td class="text-secondary">${escapeHtml(e.effect)}</td>
                  </tr>
                `
        )
        .join("")}
              </tbody>
            </table>
          </div>
        </div>

        <div class="panel-surface panel-body">
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:8px;">
            <span class="settings-section-title" style="margin:0;">Example buttress.toml</span>
            <button id="btn-copy-toml-ex" class="btn btn-secondary btn-sm" type="button">Copy TOML</button>
          </div>
          <pre class="code-preview-box">${escapeHtml(exampleToml)}</pre>
        </div>
      </div>
    `;
    document.getElementById("btn-copy-toml-ex")?.addEventListener("click", () => copyToClipboard(exampleToml, "Example TOML copied"));
  }

  function renderDocsTab() {
    const docs = aboutData?.docs || [];
    if (docs.length === 0) {
      bodyEl.innerHTML = emptyStateHtml("Documentation Catalog Unavailable", "No repository documentation links were detected.");
      return;
    }

    const ghIcon = `<svg viewBox="0 0 16 16" width="13" height="13" fill="currentColor" aria-hidden="true"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27s1.36.09 2 .27c1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8Z"/></svg>`;

    bodyEl.innerHTML = `
      <div class="table-scroll">
        <table class="data-table">
          <thead><tr><th scope="col">Document</th><th scope="col">Coverage</th><th scope="col" style="text-align:right;">Open</th></tr></thead>
          <tbody>
            ${docs
        .map(
          (d) => `
              <tr>
                <td class="text-strong" style="font-weight:600;">${escapeHtml(d.title)}<div class="mono text-muted" style="font-size:11px;">${escapeHtml(d.rel_path)}</div></td>
                <td class="text-secondary">${escapeHtml(d.topic)}</td>
                <td style="text-align:right; white-space:nowrap;">
                  <a class="btn btn-secondary btn-sm btn-github-doc" style="display:inline-flex; align-items:center; gap:6px;" href="${escapeHtml(d.github_url)}" target="_blank" rel="noopener noreferrer">${ghIcon}<span>GitHub</span></a>
                </td>
              </tr>
            `
        )
        .join("")}
          </tbody>
        </table>
      </div>
    `;
  }

  function drawHelpTab() {
    readerEl.hidden = true;
    if (activeHelpTab === "cli") renderCliTab();
    else if (activeHelpTab === "start") renderGettingStartedTab();
    else if (activeHelpTab === "troubleshoot") renderTroubleshootTab();
    else if (activeHelpTab === "config") renderConfigGuideTab();
    else renderDocsTab();
  }

  host.querySelectorAll("[data-help-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      activeHelpTab = btn.getAttribute("data-help-tab");
      host.querySelectorAll("[data-help-tab]").forEach((b) => b.classList.toggle("active", b === btn));
      drawHelpTab();
    });
  });

  drawHelpTab();
}
