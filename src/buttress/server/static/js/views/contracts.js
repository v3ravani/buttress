/**
 * Contracts & Policies View — Monochrome Governance Catalog, Category Tabs, Health Audit & Rule Builder.
 */
import { API } from "../core/api.js";
import { store } from "../core/state.js";
import { emptyStateHtml, escapeHtml, openConfirmModal, severityDotHtml, showToast } from "../core/dom.js";

const BUILTIN_TYPES = new Set([
  "forbidden",
  "layers",
  "independence",
  "protected",
  "acyclic_siblings",
  "module_policy",
  "public_interface",
]);


const COMMON_CONTRACT_FIELDS = new Set([
  "name",
  "type",
  "severity",
  "description",
  "guidance",
  "rationale",
  "team_owner",
]);

const IGNORE_IMPORT_TYPES = new Set([
  "layers",
  "forbidden",
  "independence",
  "protected",
  "acyclic_siblings",
  "custom",
  "declarative",
]);

function stringList(value) {
  return Array.isArray(value) ? value.map((item) => String(item)) : [];
}

function ignoreImportsText(value) {
  if (typeof value === "string") return value;
  return stringList(value).join("\n");
}

function parseEntryList(rawValue, label, { comma = true } = {}) {
  const raw = String(rawValue || "");
  if (!raw.trim()) return [];
  const lines = raw.split("\n").filter((line) => line.trim() !== "");
  const values = [];
  for (const line of lines) {
    if (comma) {
      const segments = line.split(",").map((segment) => segment.trim());
      if (segments.some((segment) => !segment)) {
        throw new Error(`${label} must not contain empty entries.`);
      }
      values.push(...segments);
    } else {
      values.push(line.trim());
    }
  }
  if (new Set(values).size !== values.length) {
    throw new Error(`${label} must not contain duplicate entries.`);
  }
  return values;
}

function flattenLayerNames(layers) {
  return (layers || []).flatMap((layer) => (Array.isArray(layer) ? layer : [layer])).map((name) => String(name).trim()).filter(Boolean);
}

function formatLayerSequence(layers) {
  return (layers || []).map((layer) => (Array.isArray(layer) ? layer.join(", ") : String(layer))).join("\n");
}

function parseLayerSequence(rawValue, label) {
  const raw = String(rawValue || "");
  if (!raw.trim()) return [];
  const lines = raw.split("\n").filter((line) => line.trim() !== "");
  return lines.map((line) => {
    const siblings = line.split(",").map((name) => name.trim());
    if (siblings.some((name) => !name)) {
      throw new Error(`${label} must not contain empty layer entries.`);
    }
    return siblings.length === 1 ? siblings[0] : siblings;
  });
}

function validateLayerSequence(layers, label) {
  if (!Array.isArray(layers) || layers.length < 2) {
    throw new Error(`${label} must define at least 2 layers.`);
  }
  const names = flattenLayerNames(layers);
  if (names.some((name) => !name.trim())) {
    throw new Error(`${label} must not contain empty layer entries.`);
  }
  if (new Set(names).size !== names.length) {
    throw new Error(`${label} must not contain duplicate layer names.`);
  }
}

function collectDimensionLayerNamesFromDom() {
  const names = [];
  document.querySelectorAll(".dimension-group .dimension-layers").forEach((textarea) => {
    try {
      names.push(...flattenLayerNames(parseLayerSequence(textarea.value, "Dimension layers")));
    } catch (_err) {
      // Ignore partially edited dimension textareas while refreshing options.
    }
  });
  return [...new Set(names)];
}

function optionalLayerCheckboxesHtml(className, layerNames, selectedValues, { showStale = false } = {}) {
  const defined = [...new Set((layerNames || []).map((name) => String(name).trim()).filter(Boolean))];
  const definedSet = new Set(defined);
  const selected = new Set(stringList(selectedValues).map((name) => name.trim()).filter(Boolean));
  const stale = showStale ? [...selected].filter((name) => !definedSet.has(name)) : [];
  const names = [...defined, ...stale];
  if (!names.length) {
    return `<div class="text-muted" style="font-size:12px;">Define layers first to choose optional layers.</div>`;
  }
  return names
    .map((name) => {
      const isStale = !definedSet.has(name);
      return `
        <label style="display:flex; align-items:center; gap:6px; font-size:12px;">
          <input class="${className}" type="checkbox" value="${escapeHtml(name)}" data-stale="${isStale ? "true" : "false"}" ${selected.has(name) ? "checked" : ""}>
          <span class="mono">${escapeHtml(name)}</span>${isStale ? ` <span class="text-muted">(not in layers)</span>` : ""}
        </label>`;
    })
    .join("");
}

function refreshOptionalLayerCheckboxes(container, className, layerNames) {
  if (!container) return;
  const selected = [...container.querySelectorAll(`.${className}:checked`)].map((input) => input.value);
  container.innerHTML = optionalLayerCheckboxesHtml(className, layerNames, selected, { showStale: false });
}

function refreshTopLevelOptionalLayers() {
  const topLayersEl = document.getElementById("rule-layers");
  const container = document.getElementById("rule-optional-layers");
  if (!topLayersEl || !container) return;
  let layerNames = [];
  if (topLayersEl.value.trim()) {
    try {
      layerNames = flattenLayerNames(parseLayerSequence(topLayersEl.value, "Layers"));
    } catch (_err) {
      // Keep existing checkboxes intact while the user finishes typing a tier.
      return;
    }
  } else {
    layerNames = collectDimensionLayerNamesFromDom();
  }
  refreshOptionalLayerCheckboxes(container, "optional-layer-option", layerNames);
}

function normalizeDimensionGroups(existing) {
  const dimensions = existing?.dimensions;
  if (Array.isArray(dimensions)) {
    return {
      form: "list",
      groups: dimensions.map((dimension) => {
        const item = dimension && typeof dimension === "object" ? dimension : {};
        const { name, layers, containers, optional_layers, exhaustive, exhaustive_ignores, closed, ...extra } = item;
        return {
          name: String(name || ""),
          layers: Array.isArray(layers) ? layers : [],
          containers: stringList(containers),
          optional_layers: stringList(optional_layers),
          exhaustive: Boolean(exhaustive),
          exhaustive_ignores: stringList(exhaustive_ignores),
          closed: Boolean(closed),
          extra,
        };
      }),
    };
  }
  if (dimensions && typeof dimensions === "object") {
    return {
      form: "dict",
      groups: Object.entries(dimensions).map(([name, value]) => {
        if (value && typeof value === "object" && !Array.isArray(value)) {
          const { layers, containers, optional_layers, exhaustive, exhaustive_ignores, closed, ...extra } = value;
          return {
            name,
            layers: Array.isArray(layers) ? layers : [],
            containers: stringList(containers),
            optional_layers: stringList(optional_layers),
            exhaustive: Boolean(exhaustive),
            exhaustive_ignores: stringList(exhaustive_ignores),
            closed: Boolean(closed),
            extra,
          };
        }
        return {
          name,
          layers: Array.isArray(value) ? value : [],
          containers: [],
          optional_layers: [],
          exhaustive: false,
          exhaustive_ignores: [],
          closed: false,
          extra: {},
        };
      }),
    };
  }
  return { form: "list", groups: [] };
}

function dimensionGroupHtml(group = {}) {
  const layers = Array.isArray(group.layers) ? group.layers : [];
  return `
    <fieldset class="dimension-group panel-surface panel-body" data-extra="${escapeHtml(JSON.stringify(group.extra || {}))}" style="display:flex; flex-direction:column; gap:8px; margin:0;">
      <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
        <label style="display:block; font-size:11px; font-weight:600; color:var(--text-muted);">Dimension Name</label>
        <button class="btn btn-secondary btn-sm btn-remove-dimension" type="button">Remove Dimension</button>
      </div>
      <input class="input mono dimension-name" style="width:100%;" value="${escapeHtml(group.name || "")}" placeholder="e.g. technical">
      <label style="display:block; font-size:11px; font-weight:600; color:var(--text-muted);">Dimension Layers (one tier per line, comma-separated siblings share a tier)</label>
      <textarea class="textarea mono dimension-layers" placeholder="web&#10;services, workers&#10;domain">${escapeHtml(formatLayerSequence(layers))}</textarea>
      <label style="display:block; font-size:11px; font-weight:600; color:var(--text-muted);">Dimension Containers</label>
      <input class="input mono dimension-containers" style="width:100%;" value="${escapeHtml((group.containers || []).join(", "))}" placeholder="Container packages (comma-separated)">
      <div>
        <div style="font-size:11px; font-weight:600; color:var(--text-muted); margin-bottom:4px;">Dimension Optional Layers</div>
        <div class="dimension-optional-layers" style="display:flex; flex-wrap:wrap; gap:8px 16px;">
          ${optionalLayerCheckboxesHtml("dimension-optional-layer-option", flattenLayerNames(layers), group.optional_layers || [], { showStale: true })}
        </div>
      </div>
      <label style="display:block; font-size:11px; font-weight:600; color:var(--text-muted);">Dimension Exhaustive Ignores</label>
      <textarea class="textarea mono dimension-exhaustive-ignores" placeholder="legacy&#10;app.generated.*">${escapeHtml((group.exhaustive_ignores || []).join("\n"))}</textarea>
      <div style="display:flex; gap:16px;">
        <label style="display:flex; align-items:center; gap:6px; font-size:12px;"><input class="dimension-closed" type="checkbox" ${group.closed ? "checked" : ""}> Strict Closed Layers</label>
        <label style="display:flex; align-items:center; gap:6px; font-size:12px;"><input class="dimension-exhaustive" type="checkbox" ${group.exhaustive ? "checked" : ""}> Exhaustive</label>
      </div>
    </fieldset>
  `;
}

function advancedFieldsHtml(type, existing = {}) {
  const sections = [];
  if (type === "layers") {
    const { form, groups } = normalizeDimensionGroups(existing);
    const topLayers = flattenLayerNames(existing.layers || []);
    const availableTopLayers = topLayers.length
      ? topLayers
      : [...new Set(groups.flatMap((group) => flattenLayerNames(group.layers || [])))];
    sections.push(`
      <div>
        <div style="font-size:11px; font-weight:600; color:var(--text-muted); margin-bottom:4px;">Optional Layers</div>
        <div id="rule-optional-layers" style="display:flex; flex-wrap:wrap; gap:8px 16px;">
          ${optionalLayerCheckboxesHtml("optional-layer-option", availableTopLayers, stringList(existing.optional_layers), { showStale: true })}
        </div>
      </div>
      <div>
        <label for="rule-exhaustive-ignores" style="display:block; font-size:11px; font-weight:600; color:var(--text-muted); margin-bottom:4px;">Exhaustive Ignores</label>
        <textarea id="rule-exhaustive-ignores" class="textarea mono" style="width:100%;" placeholder="legacy&#10;app.generated.*">${escapeHtml(stringList(existing.exhaustive_ignores).join("\n"))}</textarea>
      </div>
      <div>
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-bottom:6px;">
          <span style="font-size:11px; font-weight:600; color:var(--text-muted);">Multi-Dimensional Layers</span>
          <button id="btn-add-dimension" class="btn btn-secondary btn-sm" type="button">Add Dimension</button>
        </div>
        <div id="rule-dimensions" data-form="${form}" style="display:flex; flex-direction:column; gap:10px;">
          ${groups.map((group) => dimensionGroupHtml(group)).join("")}
        </div>
      </div>
    `);
  }
  if (IGNORE_IMPORT_TYPES.has(type)) {
    const unmatchedSeverity = String(existing.unmatched_ignore_severity || "warning").toLowerCase();
    sections.push(`
      <div>
        <label for="rule-ignore-imports" style="display:block; font-size:11px; font-weight:600; color:var(--text-muted); margin-bottom:4px;">Ignore Imports</label>
        <textarea id="rule-ignore-imports" class="textarea mono" style="width:100%;" placeholder="app.legacy -&gt; app.db&#10;app.generated.*">${escapeHtml(ignoreImportsText(existing.ignore_imports))}</textarea>
      </div>
      <div>
        <label for="rule-unmatched-ignore-severity" style="display:block; font-size:11px; font-weight:600; color:var(--text-muted); margin-bottom:4px;">Unmatched Ignore Severity</label>
        <select id="rule-unmatched-ignore-severity" class="select" style="width:100%;">
          ${["error", "warning", "info", "hint"].map((severity) => `<option value="${severity}" ${unmatchedSeverity === severity ? "selected" : ""}>${severity[0].toUpperCase()}${severity.slice(1)}</option>`).join("")}
        </select>
      </div>
    `);
  }
  if (!sections.length) return "";
  const ignoreText = ignoreImportsText(existing.ignore_imports);
  const unmatchedNorm = String(existing.unmatched_ignore_severity || "").toLowerCase();
  const hasAdvancedValues = Boolean(
    (type === "layers" &&
      (existing.dimensions ||
        stringList(existing.optional_layers).length ||
        stringList(existing.exhaustive_ignores).length)) ||
      (IGNORE_IMPORT_TYPES.has(type) &&
        (ignoreText.trim().length || (unmatchedNorm && unmatchedNorm !== "warning")))
  );
  return `
    <details id="contract-advanced-fields" class="panel-surface panel-body" ${hasAdvancedValues ? "open" : ""}>
      <summary style="cursor:pointer; font-size:12px; font-weight:600;">Advanced / Multi-Dimensional</summary>
      <div style="display:flex; flex-direction:column; gap:12px; margin-top:12px;">${sections.join("")}</div>
    </details>
  `;
}

function validatePatternEntries(values, label) {
  if (values.some((value) => /\s/.test(value))) {
    throw new Error(`${label} entries must not contain spaces.`);
  }
}

function collectDimensions() {
  const container = document.getElementById("rule-dimensions");
  if (!container) return undefined;
  const groupElements = [...container.querySelectorAll(".dimension-group")];
  if (!groupElements.length) return undefined;
  const names = new Set();
  const groups = groupElements.map((groupElement, index) => {
    const name = groupElement.querySelector(".dimension-name")?.value.trim() || "";
    if (!name) throw new Error(`Dimension ${index + 1} must have a non-empty name.`);
    if (names.has(name)) throw new Error(`Dimension names must be unique: ${name}.`);
    names.add(name);
    const layers = parseLayerSequence(
      groupElement.querySelector(".dimension-layers")?.value || "",
      `Dimension '${name}' layers`
    );
    validateLayerSequence(layers, `Dimension '${name}'`);
    const containers = parseEntryList(
      groupElement.querySelector(".dimension-containers")?.value || "",
      `Dimension '${name}' containers`
    );
    const optionalLayers = [...groupElement.querySelectorAll(".dimension-optional-layer-option:checked")].map(
      (input) => input.value
    );
    const definedDimLayerSet = new Set(flattenLayerNames(layers));
    const staleOptional = optionalLayers.filter((layerName) => !definedDimLayerSet.has(layerName));
    if (staleOptional.length) {
      throw new Error(
        `Dimension '${name}' optional layers must be defined in its layers: ${staleOptional.join(", ")}.`
      );
    }
    const exhaustiveIgnores = parseEntryList(
      groupElement.querySelector(".dimension-exhaustive-ignores")?.value || "",
      `Dimension '${name}' exhaustive ignores`
    );
    validatePatternEntries(exhaustiveIgnores, `Dimension '${name}' exhaustive ignores`);
    let extra = {};
    try {
      extra = JSON.parse(groupElement.getAttribute("data-extra") || "{}");
    } catch (_err) {
      extra = {};
    }
    return {
      name,
      layers,
      containers,
      optional_layers: optionalLayers,
      exhaustive: groupElement.querySelector(".dimension-exhaustive")?.checked || false,
      exhaustive_ignores: exhaustiveIgnores,
      closed: groupElement.querySelector(".dimension-closed")?.checked || false,
      extra: extra && typeof extra === "object" && !Array.isArray(extra) ? extra : {},
    };
  });

  const dimensionPayload = (group, includeName) => {
    const payload = { ...group.extra };
    if (includeName) payload.name = group.name;
    payload.layers = group.layers;
    if (group.containers.length) payload.containers = group.containers;
    else delete payload.containers;
    if (group.optional_layers.length) payload.optional_layers = group.optional_layers;
    else delete payload.optional_layers;
    if (group.exhaustive) payload.exhaustive = true;
    else delete payload.exhaustive;
    if (group.exhaustive_ignores.length) payload.exhaustive_ignores = group.exhaustive_ignores;
    else delete payload.exhaustive_ignores;
    if (group.closed) payload.closed = true;
    else delete payload.closed;
    return payload;
  };

  if (container.getAttribute("data-form") === "dict") {
    return Object.fromEntries(
      groups.map((group) => {
        const payload = dimensionPayload(group, false);
        const hasOptions = Object.keys(payload).some((key) => key !== "layers");
        return [group.name, hasOptions ? payload : group.layers];
      })
    );
  }
  return groups.map((group) => dimensionPayload(group, true));
}

function collectAdvancedFields(type) {
  const result = {};
  if (IGNORE_IMPORT_TYPES.has(type)) {
    const ignoreImports = parseEntryList(
      document.getElementById("rule-ignore-imports")?.value || "",
      "Ignore imports",
      { comma: false }
    );
    const ignorePattern = /^[^\s]+(?:\s*->\s*[^\s]+)?$/;
    if (ignoreImports.some((entry) => !ignorePattern.test(entry))) {
      throw new Error("Ignore imports entries must use 'source -> target' or a single module pattern.");
    }
    result.ignore_imports = ignoreImports.length ? ignoreImports : undefined;
    const unmatchedSeverity = document.getElementById("rule-unmatched-ignore-severity")?.value || "warning";
    result.unmatched_ignore_severity = unmatchedSeverity === "warning" ? undefined : unmatchedSeverity;
  }

  if (type === "layers") {
    const dimensions = collectDimensions();
    const layers = parseLayerSequence(document.getElementById("rule-layers")?.value || "", "Layers");
    if (dimensions && !layers.length) {
      result.layers = undefined;
    } else {
      validateLayerSequence(layers, "Layers contract");
      result.layers = layers;
    }
    const containers = parseEntryList(document.getElementById("rule-containers")?.value || "", "Containers");
    result.containers = containers.length ? containers : undefined;
    result.closed = document.getElementById("rule-closed")?.checked ? true : undefined;
    result.exhaustive = document.getElementById("rule-exhaustive")?.checked ? true : undefined;
    const optionalLayers = [...document.querySelectorAll(".optional-layer-option:checked")].map((input) => input.value);
    const availableTopLayers = layers.length
      ? flattenLayerNames(layers)
      : dimensions
        ? [
            ...new Set(
              (Array.isArray(dimensions) ? dimensions : Object.values(dimensions)).flatMap((dim) =>
                flattenLayerNames(Array.isArray(dim) ? dim : dim.layers || [])
              )
            ),
          ]
        : [];
    const availableTopSet = new Set(availableTopLayers);
    const staleTopOptional = optionalLayers.filter((layerName) => !availableTopSet.has(layerName));
    if (staleTopOptional.length) {
      throw new Error(`Optional layers must be defined in layers: ${staleTopOptional.join(", ")}.`);
    }
    result.optional_layers = optionalLayers.length ? optionalLayers : undefined;
    const exhaustiveIgnores = parseEntryList(
      document.getElementById("rule-exhaustive-ignores")?.value || "",
      "Exhaustive ignores"
    );
    validatePatternEntries(exhaustiveIgnores, "Exhaustive ignores");
    result.exhaustive_ignores = exhaustiveIgnores.length ? exhaustiveIgnores : undefined;
    result.dimensions = dimensions;
  }
  return result;
}

function bindAdvancedFields(type) {
  if (type !== "layers") return;
  const bindDimensionGroup = (groupElement) => {
    groupElement.querySelector(".btn-remove-dimension")?.addEventListener("click", () => {
      groupElement.remove();
      refreshTopLevelOptionalLayers();
    });
    groupElement.querySelector(".dimension-layers")?.addEventListener("input", (event) => {
      let layerNames = [];
      try {
        layerNames = flattenLayerNames(parseLayerSequence(event.target.value, "Dimension layers"));
      } catch (_err) {
        // Keep existing checkboxes intact while the user finishes typing a tier.
        return;
      }
      refreshOptionalLayerCheckboxes(
        groupElement.querySelector(".dimension-optional-layers"),
        "dimension-optional-layer-option",
        layerNames
      );
      refreshTopLevelOptionalLayers();
    });
  };
  document.querySelectorAll(".dimension-group").forEach(bindDimensionGroup);
  document.getElementById("btn-add-dimension")?.addEventListener("click", () => {
    const container = document.getElementById("rule-dimensions");
    if (!container) return;
    container.insertAdjacentHTML("beforeend", dimensionGroupHtml());
    bindDimensionGroup(container.lastElementChild);
    container.lastElementChild?.querySelector(".dimension-name")?.focus();
  });
  document.getElementById("rule-layers")?.addEventListener("input", () => refreshTopLevelOptionalLayers());
}

function summarizeContract(c) {
  if (c.type === "custom" || c.type === "declarative") {
    const cap = c.capability || "forbidden_dependencies";
    if (cap === "forbidden_dependencies") {
      return `${(c.source_modules || []).join(", ") || c.source_pattern || "*"} x ${(c.forbidden_modules || []).join(", ") || c.forbidden_pattern || "*"}`;
    }
    if (cap === "allowed_dependencies") {
      return `${(c.source_modules || []).join(", ") || "*"} -> [${(c.allowed_targets || []).join(", ")}]`;
    }
    if (cap === "max_dependency_limit") {
      return `${c.module_pattern || "*"} | ${c.metric || "efferent"} <= ${c.max_count ?? 5}`;
    }
    if (cap === "naming_convention") {
      return `${c.module_pattern || "*"} naming rule`;
    }
    if (cap === "module_ownership") {
      return `${Object.keys(c.ownership_map || {}).length} team boundaries`;
    }
    return `restricted: ${(c.restricted_targets || []).join(", ") || "custom"}`;
  }
  if (c.type === "layers") {
    if (c.dimensions) {
      const dimCount = Array.isArray(c.dimensions) ? c.dimensions.length : Object.keys(c.dimensions).length;
      return `${dimCount} dimension(s)${c.layers ? ` + ${c.layers.length} layers` : ""}`;
    }
    return `layers: ${(c.layers || []).map((l) => (Array.isArray(l) ? `[${l.join(", ")}]` : l)).join(" > ")}`;
  }
  if (c.type === "forbidden") return `${(c.source_modules || []).join(", ") || "*"} -> ${(c.forbidden_modules || []).join(", ")}`;
  if (c.type === "independence") return `independent: ${(c.modules || []).join(", ")}`;
  if (c.type === "protected") return `protected: ${(c.packages || []).join(", ")}`;
  if (c.type === "acyclic_siblings") return `acyclic: ${c.parent_package || "*"}`;
  if (c.type === "public_interface") return `${c.module_path || "*"} exports`;
  return c.description || c.type;
}

export async function renderContracts(container, { isStale, onCleanup }) {
  container.innerHTML = `
    <div class="page-header-bar">
      <div>
        <h1 class="page-title">Contracts &amp; Policies</h1>
        <p id="contracts-subtitle" class="page-subtitle">Enforced architectural boundaries, layer hierarchies, declarative rules, and plugins stored in buttress.toml.</p>
      </div>
      <div class="page-actions">
        <button id="btn-audit-contracts" class="btn btn-secondary btn-sm" type="button">Audit Rules</button>
        <button id="btn-toggle-new-contract" class="btn btn-secondary btn-sm" type="button">+ New Contract</button>
        <button id="btn-run-check" class="btn btn-primary btn-sm" type="button">Run Check</button>
      </div>
    </div>

    <div id="contracts-audit-panel" style="display:none;"></div>

    <!-- Contract Editor Panel -->
    <div id="new-contract-panel" class="panel" style="display:none;">
      <div class="panel-header">
        <span class="panel-title" id="editor-title">Create Architectural Contract</span>
        <button id="btn-cancel-new-contract" class="btn btn-secondary btn-sm" type="button">Close</button>
      </div>
      <form id="create-contract-form" class="panel-body" style="display:flex; flex-direction:column; gap:14px;">
        <input type="hidden" id="is-editing" value="false">
        <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(210px, 1fr)); gap:12px;">
          <div>
            <label for="contract-name" style="display:block; font-size:11px; font-weight:600; color:var(--text-muted); margin-bottom:4px;">Contract Name</label>
            <input id="contract-name" class="input mono" type="text" style="width:100%;" placeholder="e.g. ServicesLayering" required>
          </div>
          <div>
            <label for="contract-type" style="display:block; font-size:11px; font-weight:600; color:var(--text-muted); margin-bottom:4px;">Contract Type</label>
            <select id="contract-type" class="select" style="width:100%;">
              <option value="forbidden">forbidden</option>
              <option value="layers">layers</option>
              <option value="independence">independence</option>
              <option value="protected">protected</option>
              <option value="acyclic_siblings">acyclic_siblings</option>
              <option value="public_interface">public_interface</option>
              <option value="custom" selected>custom (Declarative)</option>
              <option value="declarative">declarative (Declarative)</option>
            </select>
          </div>
          <div>
            <label for="contract-severity" style="display:block; font-size:11px; font-weight:600; color:var(--text-muted); margin-bottom:4px;">Severity</label>
            <select id="contract-severity" class="select" style="width:100%;">
              <option value="error">Error</option>
              <option value="warning">Warning</option>
              <option value="info">Info</option>
              <option value="hint">Hint</option>
            </select>
          </div>
        </div>

        <div>
          <label for="contract-desc" style="display:block; font-size:11px; font-weight:600; color:var(--text-muted); margin-bottom:4px;">Description</label>
          <input id="contract-desc" class="input" type="text" style="width:100%;" placeholder="Architectural rationale…">
        </div>

        <div id="dynamic-rule-fields" class="panel-surface panel-body"></div>

        <div id="contract-form-error" class="text-err" role="alert" style="display:none; font-size:12px;"></div>

        <div style="display:flex; justify-content:flex-end; gap:8px;">
          <button id="btn-cancel-contract-bottom" class="btn btn-secondary btn-sm" type="button">Cancel</button>
          <button id="btn-save-contract" class="btn btn-primary btn-sm" type="submit">Save to buttress.toml</button>
        </div>
      </form>
    </div>

    <div class="panel">
      <div class="filter-toolbar">
        <div class="tab-bar" role="tablist" aria-label="Contract classification">
          <button class="tab-btn active" data-contract-tab="all" type="button">All</button>
          <button class="tab-btn" data-contract-tab="builtin" type="button">Built-in</button>
          <button class="tab-btn" data-contract-tab="custom" type="button">Custom</button>
          <button class="tab-btn" data-contract-tab="plugins" type="button">Plugins</button>
        </div>
        <input id="contract-search-input" class="input input-sm" type="search" placeholder="Filter contracts…" style="width:210px;">
      </div>
      <div id="contracts-list">
        <div class="panel-body text-muted">Loading contracts…</div>
      </div>
    </div>
  `;

  // Consume a contract picked in global search so it filters this visit only.
  const { selectedContract } = store.get();
  if (selectedContract) {
    document.getElementById("contract-search-input").value = selectedContract;
    store.set({ selectedContract: null });
  }

  let loadedContracts = [];
  let availableTypes = [];
  let activeCategory = "all";
  let editingContract = null;
  let currentRenderedType = "";
  let sharedIgnoreDraft = {};
  let configFileName = store.get().project?.config_file || "buttress.toml";

  const panel = document.getElementById("new-contract-panel");
  const typeSelect = document.getElementById("contract-type");
  const dynamicFields = document.getElementById("dynamic-rule-fields");
  const isEditingInput = document.getElementById("is-editing");
  const editorTitle = document.getElementById("editor-title");
  const nameInput = document.getElementById("contract-name");
  const formError = document.getElementById("contract-form-error");
  const saveBtn = document.getElementById("btn-save-contract");
  const subtitleEl = document.getElementById("contracts-subtitle");

  function setConfigFileName(name) {
    const resolved = typeof name === "string" && name.trim() ? name.trim() : "buttress.toml";
    configFileName = resolved;
    if (saveBtn) saveBtn.textContent = `Save to ${resolved}`;
    if (subtitleEl) {
      subtitleEl.textContent = `Enforced architectural boundaries, layer hierarchies, declarative rules, and plugins stored in ${resolved}.`;
    }
  }
  setConfigFileName(configFileName);

  function clearFormError() {
    if (!formError) return;
    formError.textContent = "";
    formError.style.display = "none";
  }

  function initSharedIgnoreDraft(contract) {
    sharedIgnoreDraft = {};
    if (!contract) return;
    if (contract.ignore_imports !== undefined) {
      sharedIgnoreDraft.ignore_imports = Array.isArray(contract.ignore_imports)
        ? [...contract.ignore_imports]
        : String(contract.ignore_imports);
    }
    if (contract.unmatched_ignore_severity !== undefined) {
      sharedIgnoreDraft.unmatched_ignore_severity = String(contract.unmatched_ignore_severity).toLowerCase();
    }
  }

  function captureSharedIgnoreDraft() {
    if (!IGNORE_IMPORT_TYPES.has(currentRenderedType)) return;
    const ignoreEl = document.getElementById("rule-ignore-imports");
    const sevEl = document.getElementById("rule-unmatched-ignore-severity");
    if (ignoreEl) sharedIgnoreDraft.ignore_imports = ignoreEl.value;
    if (sevEl) sharedIgnoreDraft.unmatched_ignore_severity = sevEl.value;
  }

  function openPanel() { panel.style.display = "block"; }
  function closePanel() {
    clearFormError();
    panel.style.display = "none";
  }

  document.getElementById("btn-cancel-new-contract").addEventListener("click", closePanel);
  document.getElementById("btn-cancel-contract-bottom").addEventListener("click", closePanel);

  const onEscapeContract = (e) => {
    if (e.key === "Escape" && panel.style.display !== "none") {
      closePanel();
    }
  };
  window.addEventListener("keydown", onEscapeContract);
  onCleanup?.(() => window.removeEventListener("keydown", onEscapeContract));

  try {
    const typesRes = await API.getContractTypes();
    if (isStale()) return;
    availableTypes = typesRes.types || [];
    if (availableTypes.length > 0) {
      const builtins = availableTypes.filter((t) => t.is_builtin);
      const plugins = availableTypes.filter((t) => !t.is_builtin && t.contract_type !== "custom" && t.contract_type !== "declarative");
      let html = `<optgroup label="Built-in Contracts">`;
      builtins.forEach((t) => {
        html += `<option value="${escapeHtml(t.contract_type)}">${escapeHtml(t.contract_type)} — ${escapeHtml(t.description || t.class_name)}</option>`;
      });
      html += `</optgroup><optgroup label="Custom Rule Builder"><option value="custom" selected>custom — Declarative Rule Builder</option><option value="declarative">declarative — Declarative Rule Builder</option></optgroup>`;
      if (plugins.length > 0) {
        html += `<optgroup label="Custom Plugins">`;
        plugins.forEach((t) => {
          html += `<option value="${escapeHtml(t.contract_type)}">${escapeHtml(t.contract_type)} — ${escapeHtml(t.description || t.class_name)}</option>`;
        });
        html += `</optgroup>`;
      }
      typeSelect.innerHTML = html;
    }
  } catch (_err) {
    // Keep default fallback options
  }

  function renderDynamicFields(type, existing = {}) {
    const meta = availableTypes.find((t) => t.contract_type === type);

    if (type === "custom" || type === "declarative") {
      const cap = existing.capability || "forbidden_dependencies";
      dynamicFields.innerHTML = `
        <div style="display:flex; flex-direction:column; gap:10px;">
          <div>
            <label for="rule-custom-capability" style="display:block; font-size:11px; font-weight:600; color:var(--text-muted); margin-bottom:4px;">Rule Capability</label>
            <select id="rule-custom-capability" class="select" style="width:100%;">
              <option value="forbidden_dependencies" ${cap === "forbidden_dependencies" ? "selected" : ""}>Forbidden Dependencies</option>
              <option value="allowed_dependencies" ${cap === "allowed_dependencies" ? "selected" : ""}>Allowed Dependencies</option>
              <option value="max_dependency_limit" ${cap === "max_dependency_limit" ? "selected" : ""}>Max Dependency Limit</option>
              <option value="naming_convention" ${cap === "naming_convention" ? "selected" : ""}>Naming Convention</option>
              <option value="module_ownership" ${cap === "module_ownership" ? "selected" : ""}>Module Ownership</option>
              <option value="restricted_imports" ${cap === "restricted_imports" ? "selected" : ""}>Restricted Imports</option>
            </select>
          </div>
          <div id="custom-capability-subform"></div>
          ${advancedFieldsHtml(type, existing)}
        </div>
      `;

      const renderSub = (selectedCap) => {
        const sub = document.getElementById("custom-capability-subform");
        if (!sub) return;
        if (selectedCap === "forbidden_dependencies") {
          sub.innerHTML = `
            <div style="display:flex; flex-direction:column; gap:8px;">
              <div>
                <label style="display:block; font-size:11px; font-weight:600; color:var(--text-muted); margin-bottom:2px;">Source Patterns</label>
                <input id="custom-sources" class="input mono" style="width:100%;" value="${escapeHtml((existing.source_modules || []).join(", ") || existing.source_pattern || "")}" placeholder="app.web.*">
              </div>
              <div>
                <label style="display:block; font-size:11px; font-weight:600; color:var(--text-muted); margin-bottom:2px;">Forbidden Target Patterns</label>
                <input id="custom-forbidden" class="input mono" style="width:100%;" value="${escapeHtml((existing.forbidden_modules || []).join(", ") || existing.forbidden_pattern || "")}" placeholder="app.db.*">
              </div>
              <div style="display:flex; gap:16px;">
                <label style="display:flex; align-items:center; gap:6px; font-size:12px;"><input id="custom-allow-indirect" type="checkbox" ${existing.allow_indirect ? "checked" : ""}> Allow Indirect</label>
                <label style="display:flex; align-items:center; gap:6px; font-size:12px;"><input id="custom-as-packages" type="checkbox" ${existing.as_packages !== false ? "checked" : ""}> As Packages</label>
              </div>
            </div>
          `;
        } else if (selectedCap === "allowed_dependencies") {
          sub.innerHTML = `
            <div style="display:flex; flex-direction:column; gap:8px;">
              <div>
                <label style="display:block; font-size:11px; font-weight:600; color:var(--text-muted); margin-bottom:2px;">Source Patterns</label>
                <input id="custom-sources" class="input mono" style="width:100%;" value="${escapeHtml((existing.source_modules || []).join(", ") || existing.source_pattern || "")}" placeholder="app.domain.*">
              </div>
              <div>
                <label style="display:block; font-size:11px; font-weight:600; color:var(--text-muted); margin-bottom:2px;">Allowed Targets</label>
                <input id="custom-allowed-targets" class="input mono" style="width:100%;" value="${escapeHtml((existing.allowed_targets || []).join(", "))}" placeholder="app.common.*">
              </div>
            </div>
          `;
        } else if (selectedCap === "max_dependency_limit") {
          sub.innerHTML = `
            <div style="display:grid; grid-template-columns:2fr 1fr 1fr; gap:8px;">
              <input id="custom-module-pattern" class="input mono" value="${escapeHtml((existing.module_patterns || []).join(", ") || existing.module_pattern || "*")}" placeholder="*">
              <select id="custom-metric" class="select">
                <option value="efferent" ${(existing.metric || "efferent") === "efferent" ? "selected" : ""}>Efferent</option>
                <option value="afferent" ${existing.metric === "afferent" ? "selected" : ""}>Afferent</option>
                <option value="total" ${existing.metric === "total" ? "selected" : ""}>Total</option>
              </select>
              <input id="custom-max-count" class="input mono" type="number" min="0" value="${existing.max_count ?? 5}">
            </div>
          `;
        } else if (selectedCap === "naming_convention") {
          sub.innerHTML = `
            <div style="display:grid; grid-template-columns:1fr 1fr; gap:8px;">
              <input id="custom-module-pattern" class="input mono" value="${escapeHtml(existing.module_pattern || "app.*")}" placeholder="Module pattern">
              <input id="custom-regex" class="input mono" value="${escapeHtml(existing.regex_pattern || "")}" placeholder="Regex pattern">
              <input id="custom-prefix" class="input mono" value="${escapeHtml(existing.required_prefix || "")}" placeholder="Prefix (optional)">
              <input id="custom-suffix" class="input mono" value="${escapeHtml(existing.required_suffix || "")}" placeholder="Suffix (optional)">
            </div>
            <div style="margin-top:8px;">
              <select id="custom-match-target" class="select" aria-label="Naming match target">
                <option value="leaf" ${(existing.match_target || "leaf") === "leaf" ? "selected" : ""}>Match Target: Leaf Module Name</option>
                <option value="full_path" ${existing.match_target === "full_path" ? "selected" : ""}>Match Target: Full Dotted Module Path</option>
              </select>
            </div>
          `;
        } else if (selectedCap === "module_ownership") {
          const mapStr = Object.entries(existing.ownership_map || {}).map(([k, v]) => `${k}: ${v}`).join("\n");
          sub.innerHTML = `
            <div style="display:flex; flex-direction:column; gap:8px;">
              <textarea id="custom-ownership-map" class="textarea mono" placeholder="app.billing.*: billing_team">${escapeHtml(mapStr)}</textarea>
              <label style="display:flex; align-items:center; gap:6px; font-size:12px;"><input id="custom-disallow-cross" type="checkbox" ${existing.disallow_cross_boundary !== false ? "checked" : ""}> Disallow cross-boundary imports</label>
            </div>
          `;
        } else {
          sub.innerHTML = `
            <div style="display:flex; flex-direction:column; gap:8px;">
              <input id="custom-restricted-targets" class="input mono" value="${escapeHtml((existing.restricted_targets || []).join(", "))}" placeholder="Restricted targets (e.g. subprocess, app.legacy.*)">
              <input id="custom-allowed-importers" class="input mono" value="${escapeHtml((existing.allowed_importers || []).join(", "))}" placeholder="Allowed importers (optional)">
            </div>
          `;
        }
      };

      renderSub(cap);
      document.getElementById("rule-custom-capability")?.addEventListener("change", (e) => renderSub(e.target.value));
      bindAdvancedFields(type);
      return;
    }

    if (type === "forbidden") {
      dynamicFields.innerHTML = `
        <div style="display:flex; flex-direction:column; gap:8px;">
          <input id="rule-sources" class="input mono" value="${escapeHtml((existing.source_modules || []).join(", "))}" placeholder="Source modules (comma-separated)">
          <input id="rule-forbidden" class="input mono" value="${escapeHtml((existing.forbidden_modules || []).join(", "))}" placeholder="Forbidden target modules">
          <div style="display:flex; gap:16px;">
            <label style="display:flex; align-items:center; gap:6px; font-size:12px;"><input id="rule-indirect" type="checkbox" ${existing.allow_indirect ? "checked" : ""}> Allow Indirect</label>
            <label style="display:flex; align-items:center; gap:6px; font-size:12px;"><input id="rule-as-packages" type="checkbox" ${existing.as_packages !== false ? "checked" : ""}> As Packages</label>
          </div>
          ${advancedFieldsHtml(type, existing)}
        </div>
      `;
    } else if (type === "layers") {
      const lVal = formatLayerSequence(existing.layers || []);
      dynamicFields.innerHTML = `
        <div style="display:flex; flex-direction:column; gap:8px;">
          <label for="rule-layers" style="display:block; font-size:11px; font-weight:600; color:var(--text-muted);">Layers (one tier per line, comma-separated siblings share a tier; leave empty for dimensions only)</label>
          <textarea id="rule-layers" class="textarea mono" placeholder="web&#10;services, workers&#10;domain">${escapeHtml(lVal)}</textarea>
          <input id="rule-containers" class="input mono" value="${escapeHtml((existing.containers || []).join(", "))}" placeholder="Container packages (comma-separated)">
          <div style="display:flex; gap:16px;">
            <label style="display:flex; align-items:center; gap:6px; font-size:12px;"><input id="rule-closed" type="checkbox" ${existing.closed ? "checked" : ""}> Strict Closed Layers</label>
            <label style="display:flex; align-items:center; gap:6px; font-size:12px;"><input id="rule-exhaustive" type="checkbox" ${existing.exhaustive ? "checked" : ""}> Exhaustive</label>
          </div>
          ${advancedFieldsHtml(type, existing)}
        </div>
      `;
    } else if (type === "independence") {
      dynamicFields.innerHTML = `
        <div style="display:flex; flex-direction:column; gap:8px;">
          <input id="rule-independent-mods" class="input mono" style="width:100%;" value="${escapeHtml((existing.modules || []).join(", "))}" placeholder="Independent modules (comma-separated)">
          ${advancedFieldsHtml(type, existing)}
        </div>
      `;
    } else if (type === "protected") {
      dynamicFields.innerHTML = `
        <div style="display:flex; flex-direction:column; gap:8px;">
          <input id="rule-protected-pkgs" class="input mono" value="${escapeHtml((existing.packages || []).join(", "))}" placeholder="Protected packages">
          <input id="rule-allowed-importers" class="input mono" value="${escapeHtml((existing.allowed_importers || []).join(", "))}" placeholder="Allowed importers">
          ${advancedFieldsHtml(type, existing)}
        </div>
      `;
    } else if (type === "acyclic_siblings") {
      dynamicFields.innerHTML = `
        <div style="display:flex; flex-direction:column; gap:8px;">
          <input id="rule-parent-pkg" class="input mono" value="${escapeHtml(existing.parent_package || "")}" placeholder="Parent package root">
          <label style="display:flex; align-items:center; gap:6px; font-size:12px;"><input id="rule-recursive" type="checkbox" ${existing.recursive !== false ? "checked" : ""}> Recursive</label>
          ${advancedFieldsHtml(type, existing)}
        </div>
      `;
    } else if (type === "public_interface") {
      dynamicFields.innerHTML = `
        <div style="display:flex; flex-direction:column; gap:8px;">
          <input id="rule-interface-mod" class="input mono" value="${escapeHtml(existing.module_path || "")}" placeholder="Target module path">
          <input id="rule-interface-symbols" class="input mono" value="${escapeHtml((existing.public_interface || []).join(", "))}" placeholder="Exported symbols (comma-separated)">
          <label style="display:flex; align-items:center; gap:6px; font-size:12px;"><input id="rule-interface-exclusive" type="checkbox" ${existing.exclusive !== false ? "checked" : ""}> Exclusive</label>
        </div>
      `;
    } else {
      const reqFields = meta ? meta.required_fields : [];
      const optFields = meta ? meta.optional_fields : [];
      const allFields = [...reqFields, ...optFields];
      dynamicFields.innerHTML = `
        <div style="display:flex; flex-direction:column; gap:8px;">
          ${allFields
            .map(
              (f) => `
            <div>
              <label style="display:block; font-size:11px; font-weight:600; color:var(--text-muted);">${escapeHtml(f)}</label>
              <input class="input mono custom-field-input" data-field="${escapeHtml(f)}" style="width:100%;" value="${escapeHtml(existing[f] ?? "")}">
            </div>
          `
            )
            .join("")}
          <textarea id="rule-custom-json" class="textarea mono" placeholder='{"extra": "json"}'></textarea>
        </div>
      `;
    }
    bindAdvancedFields(type);
  }

  currentRenderedType = typeSelect.value;
  renderDynamicFields(typeSelect.value);
  typeSelect.addEventListener("change", () => {
    clearFormError();
    captureSharedIgnoreDraft();
    const nextType = typeSelect.value;
    let nextExisting = {};
    if (editingContract && editingContract.type === nextType) {
      nextExisting = { ...editingContract };
    }
    if (IGNORE_IMPORT_TYPES.has(nextType)) {
      if (sharedIgnoreDraft.ignore_imports !== undefined) {
        nextExisting.ignore_imports = sharedIgnoreDraft.ignore_imports;
      }
      if (sharedIgnoreDraft.unmatched_ignore_severity !== undefined) {
        nextExisting.unmatched_ignore_severity = sharedIgnoreDraft.unmatched_ignore_severity;
      }
    }
    currentRenderedType = nextType;
    renderDynamicFields(nextType, nextExisting);
  });

  document.getElementById("btn-toggle-new-contract").addEventListener("click", () => {
    editingContract = null;
    initSharedIgnoreDraft(null);
    clearFormError();
    isEditingInput.value = "false";
    editorTitle.textContent = "Create Architectural Contract";
    nameInput.disabled = false;
    document.getElementById("create-contract-form").reset();
    typeSelect.value = "custom";
    currentRenderedType = "custom";
    renderDynamicFields("custom");
    openPanel();
  });

  document.getElementById("create-contract-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = nameInput.value.trim();
    const type = typeSelect.value;
    const severity = document.getElementById("contract-severity").value;
    const description = document.getElementById("contract-desc").value.trim();
    const basePreserved = {};
    if (isEditingInput.value === "true" && editingContract) {
      if (editingContract.type === type) {
        Object.assign(basePreserved, editingContract);
      } else {
        COMMON_CONTRACT_FIELDS.forEach((field) => {
          if (editingContract[field] !== undefined) basePreserved[field] = editingContract[field];
        });
      }
    }
    const payload = { ...basePreserved, name, type, severity, description };
    let advancedPayload;
    try {
      advancedPayload = collectAdvancedFields(type);
      clearFormError();
    } catch (validationErr) {
      if (formError) {
        formError.textContent = validationErr.message;
        formError.style.display = "block";
      }
      showToast("Validation failed", validationErr.message, "err");
      return;
    }

    if (type === "custom" || type === "declarative") {
      const cap = document.getElementById("rule-custom-capability").value;
      payload.capability = cap;
      if (cap === "forbidden_dependencies") {
        payload.source_modules = (document.getElementById("custom-sources")?.value || "").split(/[\n,]/).map((s) => s.trim()).filter(Boolean);
        payload.forbidden_modules = (document.getElementById("custom-forbidden")?.value || "").split(/[\n,]/).map((s) => s.trim()).filter(Boolean);
        payload.allow_indirect = document.getElementById("custom-allow-indirect")?.checked ?? false;
        payload.as_packages = document.getElementById("custom-as-packages")?.checked ?? true;
        delete payload.source_pattern;
        delete payload.forbidden_pattern;
      } else if (cap === "allowed_dependencies") {
        payload.source_modules = (document.getElementById("custom-sources")?.value || "").split(/[\n,]/).map((s) => s.trim()).filter(Boolean);
        payload.allowed_targets = (document.getElementById("custom-allowed-targets")?.value || "").split(/[\n,]/).map((s) => s.trim()).filter(Boolean);
        delete payload.source_pattern;
      } else if (cap === "max_dependency_limit") {
        payload.module_pattern = document.getElementById("custom-module-pattern")?.value.trim() || "*";
        payload.metric = document.getElementById("custom-metric")?.value || "efferent";
        payload.max_count = parseInt(document.getElementById("custom-max-count")?.value || "5", 10);
        delete payload.module_patterns;
      } else if (cap === "naming_convention") {
        payload.module_pattern = document.getElementById("custom-module-pattern")?.value.trim() || "*";
        const p = document.getElementById("custom-prefix")?.value.trim();
        const s = document.getElementById("custom-suffix")?.value.trim();
        const r = document.getElementById("custom-regex")?.value.trim();
        if (p) payload.required_prefix = p;
        else delete payload.required_prefix;
        if (s) payload.required_suffix = s;
        else delete payload.required_suffix;
        if (r) payload.regex_pattern = r;
        else delete payload.regex_pattern;
        payload.match_target = document.getElementById("custom-match-target")?.value || "leaf";
      } else if (cap === "module_ownership") {
        const mapObj = {};
        (document.getElementById("custom-ownership-map")?.value || "").split("\n").forEach((line) => {
          const idx = line.indexOf(":");
          if (idx !== -1) {
            const k = line.slice(0, idx).trim();
            const v = line.slice(idx + 1).trim();
            if (k) mapObj[k] = v;
          }
        });
        payload.ownership_map = mapObj;
        payload.disallow_cross_boundary = document.getElementById("custom-disallow-cross")?.checked ?? true;
      } else {
        payload.restricted_targets = (document.getElementById("custom-restricted-targets")?.value || "").split(/[\n,]/).map((s) => s.trim()).filter(Boolean);
        payload.allowed_importers = (document.getElementById("custom-allowed-importers")?.value || "").split(/[\n,]/).map((s) => s.trim()).filter(Boolean);
      }
    } else if (type === "forbidden") {
      payload.source_modules = (document.getElementById("rule-sources")?.value || "").split(/[\n,]/).map((s) => s.trim()).filter(Boolean);
      if (payload.source_modules.length === 0) payload.source_modules = ["*"];
      payload.forbidden_modules = (document.getElementById("rule-forbidden")?.value || "").split(/[\n,]/).map((s) => s.trim()).filter(Boolean);
      payload.allow_indirect = document.getElementById("rule-indirect")?.checked ?? false;
      payload.as_packages = document.getElementById("rule-as-packages")?.checked ?? true;
    } else if (type === "layers") {
      // Advanced collection owns layers/containers/closed/exhaustive so empty
      // optional values are omitted and dimensions-only contracts stay clean.
    } else if (type === "independence") {
      payload.modules = (document.getElementById("rule-independent-mods")?.value || "").split(/[\n,]/).map((s) => s.trim()).filter(Boolean);
    } else if (type === "protected") {
      payload.packages = (document.getElementById("rule-protected-pkgs")?.value || "").split(/[\n,]/).map((s) => s.trim()).filter(Boolean);
      payload.allowed_importers = (document.getElementById("rule-allowed-importers")?.value || "").split(/[\n,]/).map((s) => s.trim()).filter(Boolean);
    } else if (type === "acyclic_siblings") {
      payload.parent_package = document.getElementById("rule-parent-pkg")?.value.trim() || "app";
      payload.recursive = document.getElementById("rule-recursive")?.checked ?? true;
    } else if (type === "public_interface") {
      payload.module_path = document.getElementById("rule-interface-mod")?.value.trim() || "";
      payload.public_interface = (document.getElementById("rule-interface-symbols")?.value || "").split(",").map((s) => s.trim()).filter(Boolean);
      payload.exclusive = document.getElementById("rule-interface-exclusive")?.checked ?? true;
    } else {
      // Collect dynamic fields generated for module_policy or third-party plugin contracts
      document.querySelectorAll(".custom-field-input").forEach((inp) => {
        const field = inp.getAttribute("data-field");
        const rawVal = inp.value.trim();
        if (!field) return;
        if (rawVal === "") {
          delete payload[field];
          return;
        }
        if (rawVal.startsWith("[") || rawVal.startsWith("{")) {
          try {
            payload[field] = JSON.parse(rawVal);
            return;
          } catch (_ignore) {
            // Fall through to plain/comma parsing
          }
        }
        payload[field] = rawVal.includes(",")
          ? rawVal.split(",").map((s) => s.trim()).filter(Boolean)
          : rawVal;
      });
      const extraJsonText = document.getElementById("rule-custom-json")?.value.trim();
      if (extraJsonText) {
        try {
          const parsedExtra = JSON.parse(extraJsonText);
          if (!parsedExtra || typeof parsedExtra !== "object" || Array.isArray(parsedExtra)) {
            showToast("Invalid JSON", "Extra JSON field must be a JSON object.", "err");
            return;
          }
          Object.assign(payload, parsedExtra);
        } catch (jsonErr) {
          showToast("Invalid JSON", `Extra JSON field error: ${jsonErr.message}`, "err");
          return;
        }
      }
    }

    Object.entries(advancedPayload).forEach(([key, value]) => {
      if (value === undefined) delete payload[key];
      else payload[key] = value;
    });

    try {
      if (isEditingInput.value === "true") {
        await API.updateContract(name, payload);
        showToast("Contract updated", `Saved updates to ${name}.`, "pass");
      } else {
        await API.createContract(payload);
        showToast("Contract created", `Persisted ${name} to ${configFileName}.`, "pass");
      }
      store.invalidateCache(["contracts", "check", "project"]);
      closePanel();
      await loadContracts();
    } catch (err) {
      showToast("Save failed", err.message, "err");
    }
  });

  let auditSeq = 0;
  document.getElementById("btn-audit-contracts").addEventListener("click", async () => {
    const seq = ++auditSeq;
    const auditPanel = document.getElementById("contracts-audit-panel");
    auditPanel.style.display = "block";
    auditPanel.innerHTML = `<div class="panel panel-body text-muted">Auditing contract consistency…</div>`;
    try {
      const audit = await API.auditContracts();
      if (isStale() || seq !== auditSeq) return;
      const evaluationErrors = Array.isArray(audit.evaluation_errors) ? audit.evaluation_errors : [];
      const isHealthy = Boolean(audit.healthy) && evaluationErrors.length === 0;
      const evaluationErrorsHtml = evaluationErrors.length
        ? `
          <div id="contracts-audit-evaluation-errors" style="margin-top:8px;">
            <div class="text-err" style="font-weight:600; margin-bottom:4px;">Contract Evaluation Errors (${evaluationErrors.length})</div>
            ${evaluationErrors
              .map((item) => {
                const contractName = escapeHtml(item?.contract || "Unknown contract");
                const contractType = escapeHtml(item?.contract_type || "unknown");
                const errorMsg = escapeHtml(item?.error || "Unknown evaluation error");
                return `
                  <div class="audit-evaluation-error" style="margin-bottom:6px;">
                    <div class="text-err"><strong>${contractName}</strong> <span class="text-secondary">Type: ${contractType}</span></div>
                    <div class="mono text-secondary" style="white-space:pre-wrap; word-break:break-word;">${errorMsg}</div>
                  </div>
                `;
              })
              .join("")}
          </div>
        `
        : "";
      auditPanel.innerHTML = `
        <div class="panel panel-body">
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:8px;">
            <span class="panel-title">Contract Consistency Audit (${audit.total_contracts} active)</span>
            <span class="status-indicator ${isHealthy ? "pass" : "warn"}"><span class="status-dot"></span>${isHealthy ? "Healthy" : "Attention Needed"}</span>
          </div>
          ${audit.conflicts?.length ? `<div class="text-err">Conflicts: ${audit.conflicts.map(escapeHtml).join(" | ")}</div>` : ""}
          ${audit.ineffective?.length ? `<div class="text-warn">Ineffective: ${audit.ineffective.map(escapeHtml).join(" | ")}</div>` : ""}
          ${(audit.stale_suppressions || []).length ? `<div class="text-warn">Stale inline suppressions (${audit.stale_suppressions.length}): ${audit.stale_suppressions.map((s) => `<span class="mono">${escapeHtml(s.rule_name || "ignore")} @ ${escapeHtml(s.file || s.source_module || "")}:${escapeHtml(String(s.line ?? ""))}</span>`).join(", ")}</div>` : ""}
          ${evaluationErrorsHtml}
          ${isHealthy ? `<div class="text-secondary">No contradicting rules, ineffective declarations, or stale suppressions found.</div>` : ""}
        </div>
      `;
    } catch (err) {
      if (isStale() || seq !== auditSeq) return;
      auditPanel.innerHTML = `<div class="panel panel-body text-err">${escapeHtml(err.message)}</div>`;
    }
  });

  document.getElementById("btn-run-check").addEventListener("click", async () => {
    try {
      const res = await store.ensureCheck(true);
      showToast(
        res.passed ? "Check passed" : "Violations detected",
        res.passed ? "0 active policy violations." : `${res.active_count} active violations found.`,
        res.passed ? "pass" : "err"
      );
    } catch (err) {
      showToast("Check failed", err.message, "err");
    }
  });

  function renderTable() {
    const listEl = document.getElementById("contracts-list");
    const q = document.getElementById("contract-search-input").value.trim().toLowerCase();

    const filtered = loadedContracts.filter((c) => {
      const isCustom = c.type === "custom" || c.type === "declarative";
      const isBuiltin = BUILTIN_TYPES.has(c.type);
      const isPlugin = !isCustom && !isBuiltin;
      if (activeCategory === "builtin" && !isBuiltin) return false;
      if (activeCategory === "custom" && !isCustom) return false;
      if (activeCategory === "plugins" && !isPlugin) return false;
      if (q && !(c.name || "").toLowerCase().includes(q) && !(c.type || "").toLowerCase().includes(q)) return false;
      return true;
    });

    if (filtered.length === 0) {
      listEl.innerHTML = emptyStateHtml("No Matching Contracts", "Adjust your category tab or add a new architectural rule.");
      return;
    }

    listEl.innerHTML = `
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th scope="col">Name</th>
              <th scope="col">Type</th>
              <th scope="col">Severity</th>
              <th scope="col">Definition</th>
              <th scope="col" style="text-align:right;">Actions</th>
            </tr>
          </thead>
          <tbody>
            ${filtered
              .map(
                (c) => `
              <tr>
                <td>
                  <div class="mono text-strong" style="font-weight:600;">${escapeHtml(c.name)}</div>
                  <div class="text-muted" style="font-size:11.5px;">${escapeHtml(c.description || "Enforced boundary rule")}</div>
                </td>
                <td class="mono text-secondary">${escapeHtml(c.type)}</td>
                <td>${severityDotHtml(c.severity || "error")}</td>
                <td class="mono text-secondary" style="font-size:11.5px;">${escapeHtml(summarizeContract(c))}</td>
                <td style="text-align:right; white-space:nowrap;">
                  <button class="btn btn-secondary btn-sm btn-edit-c" data-name="${escapeHtml(c.name)}" type="button">Edit</button>
                  <button class="btn btn-danger-outline btn-sm btn-del-c" data-name="${escapeHtml(c.name)}" type="button">Delete</button>
                </td>
              </tr>
            `
              )
              .join("")}
          </tbody>
        </table>
      </div>
    `;

    listEl.querySelectorAll(".btn-edit-c").forEach((btn) => {
      btn.addEventListener("click", () => {
        const c = loadedContracts.find((item) => item.name === btn.getAttribute("data-name"));
        if (!c) return;
        editingContract = c;
        initSharedIgnoreDraft(c);
        clearFormError();
        isEditingInput.value = "true";
        editorTitle.textContent = `Edit Contract: ${c.name}`;
        nameInput.value = c.name;
        nameInput.disabled = true;
        typeSelect.value = c.type;
        if (typeSelect.value !== c.type && c.type) {
          const extraOpt = document.createElement("option");
          extraOpt.value = c.type;
          extraOpt.textContent = c.type;
          typeSelect.appendChild(extraOpt);
          typeSelect.value = c.type;
        }
        const sevSel = document.getElementById("contract-severity");
        const normSev = String(c.severity || "error").toLowerCase();
        sevSel.value = normSev;
        if (!sevSel.value) sevSel.value = "error";
        document.getElementById("contract-desc").value = c.description || "";
        currentRenderedType = c.type;
        renderDynamicFields(c.type, c);
        openPanel();
      });
    });

    listEl.querySelectorAll(".btn-del-c").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const name = btn.getAttribute("data-name");
        const ok = await openConfirmModal({
          title: "Delete Contract",
          bodyHtml: `Permanently delete architectural contract <code class="mono">${escapeHtml(name)}</code> from <code>${escapeHtml(configFileName)}</code>?`,
          confirmLabel: "Delete Contract",
          dangerous: true,
        });
        if (!ok) return;
        try {
          await API.deleteContract(name);
          store.invalidateCache(["contracts", "check", "project"]);
          showToast("Contract deleted", `Removed ${name}.`, "pass");
          await loadContracts();
        } catch (err) {
          showToast("Delete failed", err.message, "err");
        }
      });
    });
  }

  async function loadContracts() {
    const res = await store.ensureContracts(true);
    if (isStale()) return;
    setConfigFileName(res.config_file || store.get().project?.config_file || "buttress.toml");
    loadedContracts = res.contracts || [];
    renderTable();
  }

  container.querySelectorAll("[data-contract-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      activeCategory = btn.getAttribute("data-contract-tab");
      container.querySelectorAll("[data-contract-tab]").forEach((b) => b.classList.toggle("active", b === btn));
      renderTable();
    });
  });
  document.getElementById("contract-search-input").addEventListener("input", renderTable);

  await loadContracts();
}
