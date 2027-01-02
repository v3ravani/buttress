# Architectural Contracts & Policy Specification

Buttress enforces architectural boundaries through declarative configuration (`buttress.toml` or `[tool.buttress]` in `pyproject.toml`), inline code suppressions, rule audits, and optional Python plugins. This document specifies every supported contract type, field schema, evaluation semantic, and troubleshooting nuance.

## 1. Contract Declaration Formats

Contracts may be declared as TOML array-of-tables (`[[contracts]]`) or grouped by type (`[contracts.<type>]`). Explicit module boundary policies can also be declared directly at the top level via `[[modules]]`.

Standard optional metadata fields shared across contracts:
- `name` (string): Human-readable identifier displayed in findings, CLI output, and the Web UI.
- `severity` (`"error" | "warning" | "info" | "hint"`, default `"error"`): Determines violation severity and CI failure eligibility (`treat_warnings_as_errors`).
- `rationale` (string): Architectural rationale surfaced in `buttress explain` and remediation impact panes.
- `ignore_imports` (list of strings): Import edges exempted from this contract (`"source.mod -> target.mod"` or a single module pattern). Unmatched exemptions are flagged during `buttress contracts audit`.
- `unmatched_ignore_severity` (`"error" | "warning" | "info" | "hint"`, default `"warning"`): Severity for `ignore_imports` entries that match no import. The Web UI Contract Builder exposes both fields for `layers`, `forbidden`, `protected`, `independence`, `acyclic_siblings`, and declarative `custom` contracts.

---

## 2. Built-in Contract Types

### 2.1 `forbidden` (`ForbiddenContract`)

Prevents source modules or packages from importing designated forbidden targets either directly or transitively.

- **Required fields:** `source_modules` (list), `forbidden_modules` (list)
- **Optional fields:** `allow_indirect` (bool, default `false`), `as_packages` (bool, default `true`), `ignore_imports`, `severity`

When `allow_indirect = false`, even transitive chains (`source -> helper -> forbidden`) fail evaluation. Set `as_packages = true` to match subpackages beneath a prefix automatically.

```toml
[[contracts]]
name = "Domain Cannot Depend on Web Framework"
type = "forbidden"
rationale = "Keep core domain logic decoupled from HTTP handlers and FastAPI."
source_modules = ["ecommerce.domain"]
forbidden_modules = ["ecommerce.web", "fastapi"]
allow_indirect = false
as_packages = true
ignore_imports = ["ecommerce.domain.legacy_bridge -> ecommerce.web.schemas"]
severity = "error"
```

### 2.2 `protected` (`ProtectedContract`)

Protects internal or security-sensitive packages so that only explicitly authorized callers may import them.

- **Required fields:** `packages` (list), `allowed_importers` (list)
- **Optional fields:** `ignore_imports`, `severity`

```toml
[[contracts]]
name = "Protect Payment Credentials Vault"
type = "protected"
rationale = "Only auth and payment gateway services may access raw credentials."
packages = ["ecommerce.internal.vault"]
allowed_importers = ["ecommerce.payments.gateway", "ecommerce.auth"]
severity = "error"
```

### 2.3 `layers` (`LayersContract`)

Enforces unidirectional downward dependency flow across ordered architectural tiers. Modules in higher layers may import lower layers, and modules within the same layer may import each other. Lower layers cannot import higher layers.

- **Required/Primary fields:** `layers` (ordered list top-to-bottom) or `dimensions` (list of multi-dimensional layer sets)
- **Optional fields:** `containers` (list of package prefixes), `optional_layers` (list), `exhaustive` (bool), `exhaustive_ignores` (list), `closed` (bool), `ignore_imports`, `unmatched_ignore_severity`, `severity`

```toml
[[contracts]]
name = "Layered Monolith Flow"
type = "layers"
containers = ["ecommerce"]
layers = [
  "web",
  "services",
  "domain",
  "models",
]
closed = false
exhaustive = false
optional_layers = ["web"]
```

Notes on advanced `layers` options:
- `closed = true`: Prevents skipping layers, so a module may only import from its own layer or the one immediately below, unless exempted.
- `exhaustive = true`: Flags subpackages inside `containers` that are missing from the declared `layers` list.
- `optional_layers`: In closed mode, a tier is skipped only if all its members are optional and absent from the importing module's container.
- Both standard layers and dimensions check imports across configured containers. More specific package paths take precedence over their parents.
- `exhaustive_ignores`: Exact module names, container-relative names, package prefixes, or glob patterns (`*`) exempted from exhaustive layer checks.
- `dimensions`: Multi-dimensional layer planes, either as a mapping of dimension names to layer lists (or per-dimension option tables modeled by `DimensionOptionsConfig`) or as a list of `DimensionConfig` tables with explicit non-empty `name`, `layers`, and optional `containers`, `optional_layers`, `exhaustive`, `exhaustive_ignores`, and `closed`. A `dimensions`-only contract does not need top-level `layers`. Sibling layers that share a tier are nested lists, for example `layers = ["web", ["services", "workers"], "domain"]`.
- Backend semantic validation (`src/buttress/configuration/validator.py`) requires explicit non-empty `name` strings on list-form dimensions, normalizes whitespace before duplicate checks across layers, string lists, and dimension names, and scopes `ignore_imports` / `unmatched_ignore_severity` validation to contract types that support them (`forbidden`, `protected`, `layers`, `independence`, `acyclic_siblings`, `module_policy`, `public_interface`, `custom`, `declarative`).
- The Web UI Contract Builder edits all of these under **Advanced / Multi-Dimensional**, preserves the existing mapping or list form of `dimensions`, omits cleared optional fields instead of writing empty arrays, keeps shared `ignore_imports` and `unmatched_ignore_severity` values when switching between supported contract types while dropping incompatible fields from the previous type, removes renamed/deleted layers from optional-layer selections immediately (while displaying manually written stale entries as `(not in layers)` and blocking save until resolved), ignores blank separator lines in multiline inputs, labels its save button dynamically for the active configuration file (`Save to buttress.toml`, `Save to pyproject.toml`, etc.), and validates dimension names, layer counts, duplicates, and blank entries before saving.
- In the **Violations** table, findings without an import chain or source location (such as unmatched-ignore `hint` findings) display their diagnostic message in the **Violation Path** column and `Config rule` (or `No source location`) in the **Location** column without fabricating file paths, line numbers, or import chains.

### 2.4 `independence` (`IndependenceContract`)

Asserts complete mutual isolation among sibling packages or bounded contexts (`A` may not import `B`, `B` may not import `A`).

- **Required fields:** `modules` (list of two or more isolated package paths)
- **Optional fields:** `ignore_imports`, `severity`

```toml
[[contracts]]
name = "Isolated Vertical Feature Slices"
type = "independence"
modules = [
  "ecommerce.billing",
  "ecommerce.inventory",
  "ecommerce.notifications",
]
```

### 2.5 `acyclic_siblings` (`AcyclicSiblingsContract`)

Prohibits dependency cycles among peer subpackages under a declared parent package root.

- **Required fields:** `parent_package` (string)
- **Optional fields:** `recursive` (bool, default `true`), `max_depth` (int), `ignore_imports`, `severity`

```toml
[[contracts]]
name = "Acyclic Domain Subpackages"
type = "acyclic_siblings"
parent_package = "ecommerce.domain"
recursive = true
```

### 2.6 `module_policy` (`ModulePolicyContract` & `[[modules]]`)

Evaluates fine-grained, per-module dependency policies (`depends_on`, `cannot_depend_on`, `visibility`, `public_interface`, `exclusive_interface`, `domain`, and `deprecated_dependencies`). Can be authored cleanly via top-level `[[modules]]` tables or consolidated inside a `module_policy` contract.

On a `module_policy` contract, `ignore_imports` exempts matching imports from both source and target checks. For both `module_policy` and `public_interface`, every rule matching the same import counts as used. Rules that match no imports are reported at `unmatched_ignore_severity` (default `warning`).

```toml
[[modules]]
path = "ecommerce.models"
depends_on = []
cannot_depend_on = ["ecommerce.web", "ecommerce.services"]

[[modules]]
path = "ecommerce.internal.legacy"
visibility = ["ecommerce.services.adapter"]
deprecated_dependencies = [
  { target = "ecommerce.old_db", reason = "Use ecommerce.storage instead", remove_by = "2026-06-01" }
]
```

Use `buttress sync` to keep `[[modules]]` `depends_on` arrays synchronized with actual imports in the repository.

### 2.7 `public_interface` (`PublicInterfaceContract`)

Restricts external callers of a module or package to explicitly exported public symbols (`__all__` or `public_interface`), preventing fragile deep imports into private helpers.

- **Required fields:** `module_path` (string), `public_interface` (list of exported symbol names)
- **Optional fields:** `exclusive` (bool — when `true`, rejects direct imports from internal submodules outside the package root, including public-symbol imports, unless the submodule itself is explicitly listed in `public_interface`), `ignore_imports`, `unmatched_ignore_severity`, `severity`

```toml
[[contracts]]
name = "Public Auth API Surface"
type = "public_interface"
module_path = "ecommerce.auth"
public_interface = ["authenticate_user", "SessionToken"]
exclusive = true
```

---

## 3. Declarative Custom Contracts (`custom` / `declarative`)

`DeclarativeContract` allows teams to author specialized governance rules in TOML or through the Web UI Contract Builder without packaging Python code.

Supported capabilities (`DeclarativeCapability` in `src/buttress/contracts/declarative.py`):

| Capability | Use Case | Relevant Fields |
| --- | --- | --- |
| `forbidden_dependencies` | Block imports matching source and target glob patterns | `source_pattern`, `forbidden_pattern`, `allow_indirect`, `as_packages`, `exceptions` |
| `allowed_dependencies` | Allow matched modules to import only approved targets | `source_modules`, `source_pattern`, `allowed_targets`, `as_packages`, `exceptions` |
| `max_dependency_limit` | Limit coupling fan-out (`efferent`, `afferent`, or `total`); populates `details.targets` | `module_pattern`, `metric`, `max_count` |
| `naming_convention` | Enforce module naming prefixes, suffixes, or regexes (on `leaf` or `full_path`) | `module_pattern`, `required_prefix`, `required_suffix`, `regex_pattern`, `match_target`, `match_full_path` |
| `module_ownership` | Restrict cross-boundary calls between ownership teams/zones | `ownership_map`, `disallow_cross_boundary`, `allowed_cross_boundary` |
| `restricted_imports` | Enforce allowlisted callers on targeted modules | `restricted_targets`, `allowed_importers`, `exceptions` |

Example declarative naming and coupling limits:

```toml
[[contracts]]
name = "Limit Service Fan-Out"
type = "custom"
capability = "max_dependency_limit"
module_pattern = "ecommerce.services.*"
metric = "efferent"
max_count = 8
severity = "warning"

[[contracts]]
name = "Enforce Handler Naming"
type = "custom"
capability = "naming_convention"
module_pattern = "ecommerce.web.*"
required_suffix = "_handler"
severity = "warning"
```

---

## 4. Python Entry-Point Contract Plugins

Custom evaluators can subclass `BaseContract` (`src/buttress/domain/contract.py`) and register via Python entry points:

```toml
[project.entry-points."buttress.contracts"]
my_custom_rule = "my_plugin.contracts:CustomRuleContract"
```

Alternatively, reference plugin files or module paths directly inside `buttress.toml` via `plugins = ["plugins/my_rules.py"]`. Because repository-defined plugins execute arbitrary Python code, Buttress disables them by default and requires explicit opt-in via `--allow-plugins`, `BUTTRESS_TRUST_PLUGINS=1`, or `allow_plugins=True` in the Python API (`Project.open()`, `check_project()`, `load_config()`).

Broken or invalid `buttress.contracts` entry points are isolated and logged via `buttress.contracts` warnings so healthy plugins continue loading; failures remain inspectable via `ContractRegistry.entry_point_errors` and `PluginManager.discovery_errors` (or call `PluginManager.discover_entry_points(strict=True)` to raise `PluginLoadError` immediately).

---

## 5. Inline Suppressions & Consistency Auditing

### Inline Suppressions

Exempt a single import line using an inline comment:

```python
from ecommerce.web.serializer import dump_json  # buttress: ignore[Layered Monolith Flow]
```

Or suppress without restricting by contract name:

```python
from ecommerce.legacy import helper  # buttress: ignore
```

### Auditing Rules for Conflicts and Stale Exemptions

Run `buttress contracts audit` (or `buttress contracts audit -f json --strict`, or click **Audit Rules** in the Contracts view) to inspect your rule set via `ContractAnalyzer`:
1. **Conflicting rules:** Identifies overlapping allow and forbid constraints across `forbidden`, `layers`, `protected`, and `module_policy`.
2. **Ineffective rules:** Warns when configured module names or glob patterns match zero discovered modules in the project graph.
3. **Stale exemptions:** Flags `ignore_imports` entries and `# buttress: ignore` source comments whose violations no longer occur so technical debt cleanups stay accurate. Unmatched inline suppressions can also be auto-removed via `buttress fix --include-stale`.
4. **Contract evaluation errors:** Captures exceptions raised when a contract evaluator fails during auditing (not architectural violations themselves) in `evaluation_errors` with the contract name, contract type, and error details. Evaluation errors mark the audit unhealthy (`healthy: false`) and are rendered in the Contracts Web UI audit panel so users can identify and diagnose the failing contract.
