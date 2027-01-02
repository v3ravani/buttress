"""Regression tests covering issues discovered during the pre-UI-2.0 engineering audit."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from buttress.analysis.extractor import extract_source_imports
from buttress.analysis.resolver import ImportResolver
from buttress.api.project import Project
from buttress.configuration.loader import load_config
from buttress.contracts.analyzer import ContractAnalyzer
from buttress.contracts.layers import LayersContract
from buttress.domain.exceptions import InvalidRelativeImportError
from buttress.domain.import_statement import ImportKind, ImportStatement
from buttress.domain.module import Module, ModuleId, SourceLocation
from buttress.domain.module import Project as DomainProject
from buttress.infrastructure.vcs.git_adapter import GitAdapter
from buttress.remediation.transformer import SourceCodeTransformer
from buttress.server.api.handlers import register_api_routes
from buttress.server.router import Request, Router
from buttress.server.server import ButtressServer

_COAUTHOR = "Co-authored-by: copilot-swe-agent[bot] <198982749+Copilot@users.noreply.github.com>"


def test_type_checking_else_branch_not_marked_type_checking() -> None:
    """Runtime imports in the `else:` branch of `if TYPE_CHECKING:` must not be tagged TYPE_CHECKING."""
    code = (
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    import pkg.type_only\n"
        "else:\n"
        "    import pkg.runtime_fallback\n"
    )
    stmts, _ = extract_source_imports(code, Path("pkg/mod.py"), "pkg.mod")
    by_target = {s.target_module: s for s in stmts}
    assert by_target["pkg.type_only"].is_type_checking is True
    assert by_target["pkg.runtime_fallback"].is_type_checking is False


def test_out_of_bounds_relative_import_at_root_raises() -> None:
    """Relative import escaping top-level non-package module must raise InvalidRelativeImportError."""
    proj = DomainProject(
        root_path=Path("."),
        source_roots=(Path("."),),
        modules={"topmod": Module(id=ModuleId("topmod"), is_package=False)},
    )
    resolver = ImportResolver(proj)
    stmt = ImportStatement(
        source_module="topmod",
        target_module=".sibling",
        location=SourceLocation(Path("topmod.py"), 1, 0),
        kind=ImportKind.RELATIVE,
        raw_statement="from . import sibling",
    )
    with pytest.raises(InvalidRelativeImportError):
        resolver.resolve(stmt)


def test_layers_dimensions_dict_shorthand_validation(tmp_path: Path) -> None:
    """Validation must accept dict-of-layer-lists shorthand in layers.dimensions."""
    cfg_file = tmp_path / "buttress.toml"
    cfg_file.write_text(
        '[[contracts]]\nname = "DimLayers"\ntype = "layers"\n'
        'dimensions = { technical = ["api", "domain"] }\n',
        encoding="utf-8",
    )
    cfg = load_config(cfg_file)
    assert len(cfg.contracts) == 1


def test_layers_audit_supports_containers() -> None:
    """ContractAnalyzer must prepend configured containers when auditing LayersContract modules."""
    contract = LayersContract(
        name="LayerRule",
        containers=["myapp"],
        layers=["api", "services", "domain"],
    )
    known = {"myapp.api", "myapp.services", "myapp.domain"}
    warnings = ContractAnalyzer.detect_ineffective_contracts([contract], known_modules=known)
    assert warnings == []


def test_project_check_enforces_global_deprecated_dependencies(tmp_path: Path) -> None:
    """Project.check() must forward global deprecated_dependencies like CLI check_cmd does."""
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "old.py").write_text("VAL = 1\n", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "user.py").write_text("from pkg import old\n", encoding="utf-8")
    (tmp_path / "buttress.toml").write_text(
        'source_roots = ["src"]\n'
        '[[deprecated_dependencies]]\n'
        'source = "pkg.user"\n'
        'target = "pkg.old"\n'
        'reason = "Migrate to pkg.new"\n',
        encoding="utf-8",
    )
    proj = Project.open(root=tmp_path)
    active, _, _ = proj.check()
    assert len(active) == 1
    assert "Deprecated dependency" in active[0].message


def test_git_adapter_uncommitted_preserves_leading_status_space(tmp_path: Path) -> None:
    """GitAdapter.get_uncommitted_changes must not truncate unstaged ` M path` filenames."""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "alpha.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True, check=True)
    subprocess.run(["git", "config", "user.email", "t@e.st"], cwd=tmp_path, capture_output=True, check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=tmp_path, capture_output=True, check=True)
    subprocess.run(
        ["git", "config", "commit.gpgsign", "false"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
    )
    subprocess.run(["git", "add", "."], cwd=tmp_path, capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "init", "-m", _COAUTHOR],
        cwd=tmp_path,
        capture_output=True,
        check=True,
    )

    (tmp_path / "pkg" / "alpha.py").write_text("x = 2\n", encoding="utf-8")
    changes = GitAdapter().get_uncommitted_changes(tmp_path)
    assert [p.relative_to(tmp_path).as_posix() for p in changes] == ["pkg/alpha.py"]
    assert all(p.exists() for p in changes)


def test_wrap_in_type_checking_line_one_has_no_leading_blank_line() -> None:
    """Wrapping a lone line-1 import must not introduce an extra leading blank line."""
    src = "from pkg.db import Session\n\ndef fn(s: 'Session') -> None:\n    pass\n"
    modified, _ = SourceCodeTransformer.wrap_in_type_checking(Path("a.py"), src, target_line=1)
    assert not modified.startswith("\n")
    assert "if TYPE_CHECKING:\n    from pkg.db import Session" in modified


def test_server_stop_without_serve_forever_does_not_hang(tmp_path: Path) -> None:
    """Calling ButtressServer.stop() after start() without serve_forever() must return immediately."""
    proj = Project(root=tmp_path, config=load_config(tmp_path / "buttress.toml") if (tmp_path / "buttress.toml").exists() else Project.open(tmp_path).config)
    srv = ButtressServer(proj, host="127.0.0.1", port=0)
    srv.start(auto_port=False)
    srv.stop()


def test_api_check_passed_respects_inline_suppressions(tmp_path: Path) -> None:
    """POST /api/v1/check `passed` must be True when all error violations are suppressed inline."""
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "b.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "a.py").write_text("import pkg.b  # buttress: ignore\n", encoding="utf-8")
    (tmp_path / "buttress.toml").write_text(
        'source_roots = ["src"]\n'
        '[[contracts]]\n'
        'name = "NoAToB"\n'
        'type = "forbidden"\n'
        'source_modules = ["pkg.a"]\n'
        'forbidden_modules = ["pkg.b"]\n',
        encoding="utf-8",
    )
    proj = Project.open(root=tmp_path)
    router = Router()
    register_api_routes(router, proj)
    resp = router.dispatch(Request(method="POST", path="/api/v1/check", query_params={}, headers={}, body_bytes=b""))
    payload = json.loads(resp.body.decode("utf-8"))
    assert payload["active_count"] == 0
    assert payload["suppressed_count"] == 1
    assert payload["passed"] is True


def test_pyproject_subtable_discovery(tmp_path: Path) -> None:
    """find_config_file must recognize pyproject.toml with [tool.buttress.contracts] subtables."""
    from buttress.configuration.discovery import find_config_file

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\n[[tool.buttress.contracts]]\nname = "C"\ntype = "forbidden"\n'
        'source_modules = ["a"]\nforbidden_modules = ["b"]\n',
        encoding="utf-8",
    )
    found = find_config_file(tmp_path)
    assert found == (tmp_path / "pyproject.toml").resolve()


def test_domain_relative_depends_on_resolution(tmp_path: Path) -> None:
    """DomainConfigDiscovery must resolve dot-prefixed relative depends_on entries using module_prefix."""
    from buttress.configuration.domain import DomainConfigDiscovery

    dom_file = tmp_path / "domain.toml"
    dom_file.write_text(
        '[domain]\nname = "orders"\nmodule_prefix = "myapp.orders"\n'
        '[[modules]]\npath = "api"\ndepends_on = [".service", "myapp.shared"]\n',
        encoding="utf-8",
    )
    dom = DomainConfigDiscovery.load_domain_file(dom_file, tmp_path)
    assert dom.modules[0].path == "myapp.orders.api"
    assert dom.modules[0].depends_on == ["myapp.orders.service", "myapp.shared"]


def test_scan_report_explain_cache_and_diff_cli_flags(tmp_path: Path) -> None:
    """CLI flags --scope, --module, --direct-only, cache verify, and git edge diff work end-to-end."""
    from click.testing import CliRunner

    from buttress.cli.entrypoint import cli

    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "c.py").write_text("Z = 1\n", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "b.py").write_text("import pkg.c\n", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "a.py").write_text("import pkg.b\n", encoding="utf-8")
    (tmp_path / "buttress.toml").write_text('source_roots = ["src"]\n', encoding="utf-8")

    subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True, check=True)
    subprocess.run(["git", "config", "user.email", "t@e.st"], cwd=tmp_path, capture_output=True, check=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=tmp_path, capture_output=True, check=True)
    subprocess.run(
        ["git", "config", "commit.gpgsign", "false"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
    )
    subprocess.run(["git", "add", "."], cwd=tmp_path, capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "v1", "-m", _COAUTHOR],
        cwd=tmp_path,
        capture_output=True,
        check=True,
    )

    # Add edge pkg.a -> pkg.c in v2 commit
    (tmp_path / "src" / "pkg" / "a.py").write_text("import pkg.b\nimport pkg.c\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=tmp_path, capture_output=True, check=True)
    subprocess.run(
        ["git", "commit", "-m", "v2", "-m", _COAUTHOR],
        cwd=tmp_path,
        capture_output=True,
        check=True,
    )

    runner = CliRunner()
    res_scan = runner.invoke(cli, ["-r", str(tmp_path), "scan", "--module", "pkg.a", "-f", "json"])
    assert res_scan.exit_code == 0
    assert json.loads(res_scan.output)["graph_nodes"] == 1

    res_direct_no = runner.invoke(cli, ["-r", str(tmp_path), "explain", "pkg.b", "pkg.a", "--direct-only", "-f", "json"])
    assert res_direct_no.exit_code == 0
    assert json.loads(res_direct_no.output)["connected"] is False

    res_direct_yes = runner.invoke(cli, ["-r", str(tmp_path), "explain", "pkg.a", "pkg.c", "--direct-only", "-f", "json"])
    assert res_direct_yes.exit_code == 0
    assert json.loads(res_direct_yes.output)["connected"] is True

    res_diff = runner.invoke(cli, ["-r", str(tmp_path), "diff", "--base", "HEAD~1", "--head", "HEAD", "-f", "json"])
    assert res_diff.exit_code == 0
    diff_data = json.loads(res_diff.output)
    assert diff_data["base_graph_available"] is True
    assert "pkg.a -> pkg.c" in diff_data["added_edges"]

    # Corrupt cache database -> cache verify must detect corruption and exit non-zero
    cache_db = tmp_path / ".buttress" / "cache" / "metadata.sqlite3"
    cache_db.parent.mkdir(parents=True, exist_ok=True)
    cache_db.write_bytes(b"not a valid sqlite database")
    res_verify = runner.invoke(cli, ["-r", str(tmp_path), "cache", "verify"])
    assert res_verify.exit_code == 5


def test_custom_contract_remediation_and_stale_inline_audit(tmp_path: Path) -> None:
    """Declarative custom contracts support auto-remediation and audit_contracts flags stale inline ignores."""
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "secret.py").write_text("S = 1\n", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "consumer.py").write_text(
        "import pkg.secret\nimport math  # buttress: ignore[forbidden]\n",
        encoding="utf-8",
    )
    (tmp_path / "buttress.toml").write_text(
        'source_roots = ["src"]\n'
        '[[contracts]]\n'
        'name = "NoSecret"\n'
        'type = "custom"\n'
        'capability = "forbidden_dependencies"\n'
        'source_modules = ["pkg.consumer"]\n'
        'forbidden_modules = ["pkg.secret"]\n',
        encoding="utf-8",
    )
    proj = Project.open(root=tmp_path)
    plan = proj.evaluate_remediations()
    assert len(plan.eligible_proposals) == 1
    assert plan.eligible_proposals[0].rule_id == "remove_unused_forbidden_import"

    audit = proj.audit_contracts()
    assert len(audit["stale_suppressions"]) == 1
    assert audit["healthy"] is False


def test_wrap_in_type_checking_adds_future_annotations() -> None:
    """wrap_in_type_checking injects `from __future__ import annotations` when absent."""
    src = "from pkg.db import DbSession\n\ndef make(x: DbSession) -> None:\n    pass\n"
    modified, _ = SourceCodeTransformer.wrap_in_type_checking(Path("a.py"), src, target_line=1)
    assert modified.startswith("from __future__ import annotations\n")
    assert "if TYPE_CHECKING:\n    from pkg.db import DbSession" in modified


def test_api_dependency_path_and_module_in_cycle(tmp_path: Path) -> None:
    """API exposes shortest dependency path and real module cycle status."""
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "a.py").write_text("import pkg.b\n", encoding="utf-8")
    (tmp_path / "src" / "pkg" / "b.py").write_text("import pkg.a\n", encoding="utf-8")
    (tmp_path / "buttress.toml").write_text('source_roots = ["src"]\n', encoding="utf-8")

    proj = Project.open(root=tmp_path)
    router = Router()
    register_api_routes(router, proj)

    path_resp = router.dispatch(
        Request(method="GET", path="/api/v1/dependencies/path", query_params={"source": ["pkg.a"], "target": ["pkg.b"]}, headers={}, body_bytes=b"")
    )
    assert path_resp is not None and path_resp.status_code == 200
    path_data = json.loads(path_resp.body.decode("utf-8"))
    assert path_data["connected"] is True
    assert path_data["chain"] == ["pkg.a", "pkg.b"]

    mod_resp = router.dispatch(
        Request(method="GET", path="/api/v1/modules/pkg.a", query_params={}, headers={}, body_bytes=b"", path_params={"module_id": "pkg.a"})
    )
    assert mod_resp is not None and mod_resp.status_code == 200
    assert json.loads(mod_resp.body.decode("utf-8"))["in_cycle"] is True


def test_audit_contracts_surfaces_evaluation_errors_and_avoids_false_healthy_or_stale(
    tmp_path: Path,
) -> None:
    """Contract evaluate() crashes must mark healthy=False, report errors, and avoid false stale suppressions."""
    from click.testing import CliRunner

    from buttress.cli.entrypoint import cli

    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "bad.py").write_text("", encoding="utf-8")
    (pkg / "app.py").write_text(
        "import pkg.bad  # buttress: ignore[NoBad]\n"
        "import os  # buttress: ignore[ExplodingCustom]\n"
        "import sys  # buttress: ignore[NoBad]\n",
        encoding="utf-8",
    )
    (tmp_path / "broken_plugin.py").write_text(
        "from buttress.contracts.base import ContractBase\n"
        "class ExplodingCustomContract(ContractBase):\n"
        "    contract_type = 'broken_custom'\n"
        "    def evaluate(self, graph, context=None):\n"
        "        raise RuntimeError('Contract evaluation crashed!')\n",
        encoding="utf-8",
    )
    (tmp_path / "buttress.toml").write_text(
        'source_roots = ["."]\n'
        'plugins = ["broken_plugin.py"]\n\n'
        '[[contracts]]\n'
        'name = "NoBad"\n'
        'type = "forbidden"\n'
        'source_modules = ["pkg.app"]\n'
        'forbidden_modules = ["pkg.bad"]\n\n'
        '[[contracts]]\n'
        'name = "ExplodingCustom"\n'
        'type = "broken_custom"\n',
        encoding="utf-8",
    )

    proj = Project.open(root=tmp_path, allow_plugins=True)
    audit = proj.audit_contracts()
    assert audit["healthy"] is False
    assert len(audit["evaluation_errors"]) == 1
    assert audit["evaluation_errors"][0]["contract"] == "ExplodingCustom"
    assert "Contract evaluation crashed!" in audit["evaluation_errors"][0]["error"]
    # Suppression targeting the crashed contract must not be flagged stale, whereas unmatched NoBad ignore IS stale
    stale_rules = [s["rule_name"] for s in audit["stale_suppressions"]]
    assert "ExplodingCustom" not in stale_rules
    assert stale_rules == ["NoBad"]

    # CLI contracts audit (terminal + JSON) must exit 4 and surface evaluation errors
    runner = CliRunner()
    res_cli = runner.invoke(cli, ["--root", str(tmp_path), "--allow-plugins", "contracts", "audit"])
    assert res_cli.exit_code == 4
    assert "Contract Evaluation Errors" in res_cli.output

    res_json = runner.invoke(cli, ["--root", str(tmp_path), "--allow-plugins", "contracts", "audit", "--json"])
    assert res_json.exit_code == 4
    parsed_json = json.loads(res_json.output)
    assert parsed_json["healthy"] is False
    assert len(parsed_json["evaluation_errors"]) == 1

    # Even without any inline suppressions, evaluate() crashes still fail audit_contracts()
    (pkg / "app.py").write_text("import os\n", encoding="utf-8")
    proj_no_supp = Project.open(root=tmp_path, allow_plugins=True)
    audit_no_supp = proj_no_supp.audit_contracts()
    assert audit_no_supp["healthy"] is False
    assert len(audit_no_supp["evaluation_errors"]) == 1
