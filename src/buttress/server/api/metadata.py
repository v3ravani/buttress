"""Runtime introspection for CLI Reference, Troubleshooting, Product Metadata, and Documentation links."""

from __future__ import annotations

import importlib.metadata
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

import click

try:
    from click._utils import UNSET as _CLICK_UNSET_RAW

    _CLICK_UNSET: Any = _CLICK_UNSET_RAW
except ImportError:
    _CLICK_UNSET = getattr(click, "UNSET", None)

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

from buttress.version import __version__

REPO_URL = "https://github.com/v3ravani/buttress"
GITHUB_BLOB_BASE = f"{REPO_URL}/blob/main"

COMMAND_GROUPS: dict[str, tuple[str, str]] = {
    "buttress init": ("Project Discovery & Setup", "buttress init"),
    "buttress configure": ("Project Discovery & Setup", "buttress configure"),
    "buttress install pre-commit": ("Project Discovery & Setup", "buttress install pre-commit"),
    "buttress scan": ("Project Discovery & Scanning", "buttress scan --full"),
    "buttress architecture layers": ("Architecture Analysis", "buttress architecture layers"),
    "buttress architecture diff": ("Architecture Analysis", "buttress architecture diff --base HEAD~1"),
    "buttress diff": ("Architecture Analysis", "buttress diff --base HEAD~1"),
    "buttress explain": ("Graph & Dependency Inspection", "buttress explain myapp.web myapp.db"),
    "buttress map": ("Graph & Dependency Inspection", "buttress map --direction both"),
    "buttress graph": ("Graph & Dependency Inspection", "buttress graph --format mermaid"),
    "buttress report": ("Graph & Dependency Inspection", "buttress report myapp.web --format json"),
    "buttress mod": ("Contracts & Policies", "buttress mod myapp.domain --cannot-depend-on myapp.web"),
    "buttress contracts list": ("Contracts & Policies", "buttress contracts list"),
    "buttress contracts audit": ("Contracts & Policies", "buttress contracts audit"),
    "buttress check": ("Violations & Checking", "buttress check --fail-on error"),
    "buttress check-external": ("Violations & Checking", "buttress check-external --include-optional"),
    "buttress deadcode scan": ("Violations & Checking", "buttress deadcode scan --format terminal"),
    "buttress fix": ("Auto-Remediation", "buttress fix --preview"),
    "buttress sync": ("Auto-Remediation", "buttress sync --dry-run"),
    "buttress baseline create": ("Baselines & Drift", "buttress baseline create"),
    "buttress baseline diff": ("Baselines & Drift", "buttress baseline diff"),
    "buttress baseline inspect": ("Baselines & Drift", "buttress baseline inspect"),
    "buttress baseline update": ("Baselines & Drift", "buttress baseline update"),
    "buttress test": ("Test Impact", "buttress test --base HEAD~1"),
    "buttress config show": ("Configuration & Diagnostics", "buttress config show"),
    "buttress config validate": ("Configuration & Diagnostics", "buttress config validate"),
    "buttress config schema": ("Configuration & Diagnostics", "buttress config schema"),
    "buttress config migrate": ("Configuration & Diagnostics", "buttress config migrate --from-tach tach.toml"),
    "buttress cache status": ("Configuration & Diagnostics", "buttress cache status"),
    "buttress cache verify": ("Configuration & Diagnostics", "buttress cache verify"),
    "buttress cache clear": ("Configuration & Diagnostics", "buttress cache clear --all"),
    "buttress doctor": ("Configuration & Diagnostics", "buttress doctor"),
    "buttress show": ("Visual Platform", "buttress show . --port 8765"),
}

DOC_CATALOG: list[dict[str, str]] = [
    {"id": "api", "title": "API Reference", "rel_path": "docs/api-reference.md", "topic": "Python SDK & HTTP Endpoints"},
    {"id": "cli", "title": "CLI Command Reference", "rel_path": "docs/cli.md", "topic": "Commands, Flags & Exit Codes"},
    {"id": "contracts", "title": "Contracts & Policies", "rel_path": "docs/contracts.md", "topic": "Built-in, Declarative & Custom Rules"},
    {"id": "contributing", "title": "Contributing Guide", "rel_path": "docs/contributing.md", "topic": "Workflow, Standards & Plugins"},
    {"id": "dataflow", "title": "Data Flow", "rel_path": "docs/data-flow.md", "topic": "Scan, Check, Remediation & Impact Pipelines"},
    {"id": "entities", "title": "Entity Relationships", "rel_path": "docs/entity-relationship.md", "topic": "Domain Models & Persistence Schemas"},
    {"id": "remediation", "title": "Auto-Remediation Guide", "rel_path": "docs/remediation.md", "topic": "LibCST Rules, Diffs & Rollback"},
    {"id": "requirements", "title": "System Requirements", "rel_path": "docs/requirements.md", "topic": "Runtime, Dependencies & Constraints"},
    {"id": "security", "title": "Security & Threat Model", "rel_path": "docs/security.md", "topic": "Sandboxes, Host/Origin/CSP & Subprocess Safety"},
    {"id": "setup", "title": "Setup & Installation", "rel_path": "docs/setup.md", "topic": "Installation, Monorepos & Web UI Startup"},
    {"id": "architecture", "title": "System Architecture", "rel_path": "docs/system-architecture.md", "topic": "Components, Layers & Concurrency"},
    {"id": "testing", "title": "Testing & Verification", "rel_path": "docs/testing.md", "topic": "Unit, Security, Benchmark & E2E Suites"},
    {"id": "troubleshooting", "title": "Troubleshooting", "rel_path": "docs/troubleshooting.md", "topic": "Error Codes, Diagnostics & Recovery"},
]

TROUBLESHOOTING_ITEMS: list[dict[str, str]] = [
    {
        "id": "cfg-missing",
        "category": "Configuration",
        "symptom": "No configuration file found ([CFG_MISSING])",
        "cause": "Neither buttress.toml nor pyproject.toml with [tool.buttress] exists in the project root or ancestor directories.",
        "diagnose": "Run `buttress doctor` or check configuration discovery with `buttress config show`.",
        "resolution": "Run `buttress init` to auto-detect source roots and create buttress.toml, or pass `--config <path>`.",
        "command": "buttress init",
    },
    {
        "id": "cfg-invalid",
        "category": "Configuration",
        "symptom": "Validation error or TOML syntax error ([CFG_INVALID] / [CFG_UNKNOWN_CONTRACT_TYPE])",
        "cause": "Malformed TOML syntax, duplicate contract names, missing required contract fields, or unregistered contract type.",
        "diagnose": "Validate file syntax and semantic rules directly from the terminal.",
        "resolution": "Inspect field definitions via schema and fix invalid TOML or unknown contract types.",
        "command": "buttress config validate",
    },
    {
        "id": "source-roots",
        "category": "Project Discovery",
        "symptom": "Expected modules are missing from the scan or graph",
        "cause": "Source roots do not include `src/` or subpackage folders, or files match `exclude_patterns` (e.g. `tests/**`).",
        "diagnose": "Inspect effective roots and discovered module count.",
        "resolution": "Update `source_roots` in Settings > Project or verify exclusions in Settings > Analysis, then run a rescan.",
        "command": "buttress scan --full",
    },
    {
        "id": "unresolved-imports",
        "category": "Import Resolution",
        "symptom": "Cannot resolve import [RES_UNRESOLVED_MODULE] or [RES_AMBIGUOUS_MODULE]",
        "cause": "Missing third-party dependency in environment, non-standard PYTHONPATH/source_roots, or duplicate package names across roots.",
        "diagnose": "Check strict import resolution and external package manifests.",
        "resolution": "Install missing dependencies, disambiguate `source_roots`, or run `buttress check-external`.",
        "command": "buttress check-external --include-optional",
    },
    {
        "id": "relative-imports",
        "category": "Import Resolution",
        "symptom": "Relative import exceeds package depth ([RES_RELATIVE_OUT_OF_BOUNDS])",
        "cause": "A module contains more leading dots (`...`) than package nesting levels under its source root.",
        "diagnose": "Inspect the source file location reported in the error details and verify its parent `__init__.py` hierarchy.",
        "resolution": "Replace out-of-bounds relative imports with explicit absolute imports or fix package `__init__.py` structure.",
        "command": "buttress check --strict-analysis",
    },
    {
        "id": "plugin-load",
        "category": "Plugins",
        "symptom": "Failed to load contract plugin ([PLG_LOAD_FAILED] / [PLG_REGISTRATION_FAILED])",
        "cause": "Plugin file path does not exist, escapes project root ([INF_SECURITY_TRAVERSAL]), lacks `.py` extension, or class does not subclass `BaseContract`.",
        "diagnose": "Verify configured plugin paths in `buttress.toml` (`plugins = [...]`) and confirm contract type names are unique.",
        "resolution": "Ensure the plugin resides within the project boundary, subclass `BaseContract`, and avoid duplicate `contract_type` names.",
        "command": "buttress contracts list --plugins-only",
    },
    {
        "id": "cache-corrupt",
        "category": "Cache & Storage",
        "symptom": "Cache corruption detected ([INF_CACHE_CORRUPT]) or stale graph state ([GRP_INCONSISTENT_STATE])",
        "cause": "Interrupted SQLite write or stale cache metadata after external refactoring.",
        "diagnose": "Run SQLite quick integrity check against `.buttress/cache`.",
        "resolution": "Purge cache database and trigger a clean full scan (or bypass cache temporarily with `--no-cache`).",
        "command": "buttress cache clear --all",
    },
    {
        "id": "remediation-stale",
        "category": "Auto-Remediation",
        "symptom": "Remediation aborted ([STALE_FILE_CONFLICT] / [TRANSACTION_ERROR])",
        "cause": "Target source file SHA-256 changed on disk after the diff preview was generated, or another proposal conflicts on overlapping edits.",
        "diagnose": "Refresh the remediation plan so AST patches recompute against current file contents.",
        "resolution": "Re-evaluate fixes from the Remediation workbench or apply non-conflicting fixes individually.",
        "command": "buttress fix --list",
    },
    {
        "id": "vcs-baseline",
        "category": "Baselines & Git",
        "symptom": "Git diff failure ([INF_VCS_FAILED]) or unexpected baseline drift",
        "cause": "Directory is not a Git repository, reference (e.g. `HEAD~1`) does not exist in shallow clone, or new code introduced boundary violations.",
        "diagnose": "Compare active violations directly against `buttress.baseline.json`.",
        "resolution": "Ensure shallow clones have sufficient history or inspect new findings before updating baseline snapshots.",
        "command": "buttress baseline diff",
    },
    {
        "id": "lock-timeout",
        "category": "Permissions & Concurrency",
        "symptom": "Lock timeout ([INF_LOCK_TIMEOUT]) or permission errors during write",
        "cause": "Another Buttress CLI or server process holds `.buttress.toml.lock`, or filesystem lacks write permissions.",
        "diagnose": "Check running `buttress` processes and write permissions on `buttress.toml` and `.buttress/`.",
        "resolution": "Wait for concurrent operations to finish; verify OS file permissions before re-running.",
        "command": "buttress doctor",
    },
]


def _serialize_param(param: click.Parameter) -> dict[str, Any]:
    """Serialize a Click Option or Argument into JSON-safe metadata."""
    type_name = getattr(param.type, "name", type(param.type).__name__)
    choices = list(param.type.choices) if isinstance(param.type, click.Choice) else None
    default_val = None
    is_unset = _CLICK_UNSET is not None and param.default is _CLICK_UNSET
    if param.default is not None and not is_unset and not callable(param.default):
        default_val = str(param.default) if isinstance(param.default, Path) else param.default

    return {
        "name": param.name,
        "kind": "argument" if isinstance(param, click.Argument) else "option",
        "flags": list(param.opts),
        "secondary_flags": list(getattr(param, "secondary_opts", []) or []),
        "required": bool(param.required),
        "is_flag": bool(getattr(param, "is_flag", False)),
        "multiple": bool(getattr(param, "multiple", False)),
        "type": str(type_name),
        "choices": choices,
        "default": default_val,
        "help": getattr(param, "help", None) or "",
    }


def _build_usage(full_name: str, params: list[dict[str, Any]]) -> str:
    parts = [full_name]
    has_opts = any(p["kind"] == "option" for p in params)
    if has_opts:
        parts.append("[OPTIONS]")
    for p in params:
        if p["kind"] == "argument":
            token = (p["name"] or "ARG").upper()
            parts.append(token if p["required"] else f"[{token}]")
    return " ".join(parts)


_CLI_ROOT_REF: Optional[click.Group] = None


def register_cli_root(cli_root: click.Group) -> None:
    """Register live CLI root group from entrypoint without server->cli import coupling."""
    global _CLI_ROOT_REF
    _CLI_ROOT_REF = cli_root


def _resolve_cli_root() -> click.Group:
    """Resolve the live Click CLI Group via registered hook or console_scripts entry points."""
    if _CLI_ROOT_REF is not None:
        return _CLI_ROOT_REF
    eps = importlib.metadata.entry_points(group="console_scripts")
    for ep in eps:
        if ep.name == "buttress":
            loaded = ep.load()
            if isinstance(loaded, click.Group):
                return loaded
    raise RuntimeError("Could not resolve registered 'buttress' CLI entrypoint.")


def get_cli_reference() -> dict[str, Any]:
    """Introspect live registered commands and options from buttress CLI entrypoint."""
    cli = _resolve_cli_root()

    global_options = [_serialize_param(p) for p in cli.params]
    commands: list[dict[str, Any]] = []

    def _walk(group: click.Group, prefix: str) -> None:
        for name in sorted(group.commands.keys()):
            sub = group.commands[name]
            full_name = f"{prefix} {name}"
            if isinstance(sub, click.Group):
                _walk(sub, full_name)
                continue
            serialized_params = [_serialize_param(p) for p in sub.params]
            category, example = COMMAND_GROUPS.get(full_name, ("General", full_name))
            commands.append({
                "name": full_name,
                "category": category,
                "summary": sub.get_short_help_str(limit=120),
                "description": (sub.help or "").strip(),
                "usage": _build_usage(full_name, serialized_params),
                "example": example,
                "arguments": [p for p in serialized_params if p["kind"] == "argument"],
                "options": [p for p in serialized_params if p["kind"] == "option"],
            })

    _walk(cli, "buttress")

    return {
        "program": "buttress",
        "version": __version__,
        "global_options": global_options,
        "command_count": len(commands),
        "commands": commands,
        "env_vars": [
            {"name": "BUTTRESS_STRICT", "effect": "Overrides `strict` analysis setting (`1`/`true`/`yes`)."},
            {"name": "BUTTRESS_INCLUDE_TYPE_CHECKING", "effect": "Overrides `include_type_checking` AST extraction setting."},
            {"name": "BUTTRESS_TREAT_WARNINGS_AS_ERRORS", "effect": "Overrides `treat_warnings_as_errors` exit policy."},
            {"name": "BUTTRESS_CACHE_DIR", "effect": "Overrides `cache_dir` storage path."},
            {"name": "BUTTRESS_SERVER_DEBUG", "effect": "Enables HTTP request logs on local `buttress show` server."},
        ],
        "troubleshooting": TROUBLESHOOTING_ITEMS,
    }


def _is_buttress_checkout_root(candidate: Path, module_file: Path) -> bool:
    """Verify that ``candidate`` is a Buttress source checkout owning ``module_file``."""
    pyproject = candidate / "pyproject.toml"
    if not pyproject.is_file():
        return False

    package_dirs = [candidate / "src" / "buttress", candidate / "buttress"]
    owns_module = False
    for pkg_dir in package_dirs:
        if (pkg_dir / "__init__.py").is_file():
            try:
                module_file.relative_to(pkg_dir.resolve())
                owns_module = True
                break
            except ValueError:
                continue
    if not owns_module:
        return False

    try:
        raw = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except Exception:
        return False

    project_meta = raw.get("project")
    if not isinstance(project_meta, dict):
        return False
    name = project_meta.get("name")
    if not isinstance(name, str):
        return False
    return re.sub(r"[-_.]+", "-", name).lower() == "buttress"


def _find_package_root(module_file: Optional[Path] = None) -> Optional[Path]:
    """Return the verified Buttress source checkout root, or None for installed wheels."""
    here = (module_file or Path(__file__)).resolve()
    if any(part.lower() in {"site-packages", "dist-packages"} for part in here.parts):
        return None
    for parent in here.parents:
        if _is_buttress_checkout_root(parent, here):
            return parent
    return None


def _git_short_commit(repo_dir: Optional[Path]) -> Optional[str]:
    if not repo_dir or not (repo_dir / ".git").exists():
        return None
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(repo_dir),
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
        ).strip()
        return out or None
    except Exception:
        return None


def get_about_metadata(project_root: Optional[Path] = None) -> dict[str, Any]:
    """Build verified product, version, docs, and developer metadata from package/repo sources."""
    pkg_root = _find_package_root()
    author_name: Optional[str] = None
    author_email: Optional[str] = None
    description = "Python architecture governance, dependency graph analysis, and LibCST auto-remediation."
    requires_python = ">=3.10"
    license_name = "MIT"

    if pkg_root and (pkg_root / "pyproject.toml").is_file():
        try:
            raw = tomllib.loads((pkg_root / "pyproject.toml").read_text(encoding="utf-8"))
            proj = raw.get("project", {})
            description = proj.get("description") or description
            requires_python = proj.get("requires-python") or requires_python
            lic = proj.get("license")
            if isinstance(lic, dict):
                license_name = lic.get("text") or license_name
            elif isinstance(lic, str):
                license_name = lic
            authors = proj.get("authors") or []
            if authors and isinstance(authors[0], dict):
                author_name = authors[0].get("name")
                author_email = authors[0].get("email")
        except Exception:
            pass

    if not author_name or not author_email:
        try:
            meta = importlib.metadata.metadata("buttress")
            if "Summary" in meta:
                description = str(meta["Summary"]) or description
            if not author_name and "Author" in meta:
                author_name = str(meta["Author"])
            if not author_email and "Author-email" in meta:
                raw_ae = str(meta["Author-email"])
                author_email = raw_ae
                if not author_name and "<" in raw_ae and ">" in raw_ae:
                    parsed_name, parsed_addr = raw_ae.split("<", 1)
                    author_name = parsed_name.strip().strip('"') or None
                    author_email = parsed_addr.rstrip(">").strip()
        except importlib.metadata.PackageNotFoundError:
            pass

    # Derive verified GitHub profile only from verified repo URL (https://github.com/<owner>/<repo>)
    github_profile = "https://github.com/v3ravani"
    docs_entries: list[dict[str, Any]] = []
    for doc in DOC_CATALOG:
        local_available = bool(pkg_root and (pkg_root / doc["rel_path"]).is_file())
        docs_entries.append({
            **doc,
            "local_available": local_available,
            "local_api_url": f"/api/v1/docs/{doc['id']}" if local_available else None,
            "github_url": f"{GITHUB_BLOB_BASE}/{doc['rel_path']}",
        })

    return {
        "product": {
            "name": "Buttress",
            "version": __version__,
            "cli_version": __version__,
            "description": description,
            "license": license_name,
            "requires_python": requires_python,
            "git_commit": _git_short_commit(pkg_root) if pkg_root else None,
            "repository_url": REPO_URL,
        },
        "developer": {
            "name": author_name,
            "email": author_email,
            "github_url": github_profile if author_name else None,
            "linkedin_url": None,
            "bio": None,
        },
        "docs": docs_entries,
    }


def read_local_doc(doc_id: str) -> Optional[dict[str, str]]:
    """Return local documentation markdown content for a cataloged document if present."""
    pkg_root = _find_package_root()
    if not pkg_root:
        return None
    entry = next((d for d in DOC_CATALOG if d["id"] == doc_id), None)
    if not entry:
        return None
    target = (pkg_root / entry["rel_path"]).resolve()
    try:
        target.relative_to(pkg_root.resolve())
    except ValueError:
        return None
    if not target.is_file():
        return None
    return {
        "id": entry["id"],
        "title": entry["title"],
        "rel_path": entry["rel_path"],
        "content": target.read_text(encoding="utf-8"),
    }
