"""Unit and integration tests for Tach parity features: buttress mod, sync interactive, and public interface diagnostics."""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from buttress.cli.entrypoint import cli
from buttress.configuration.loader import load_raw_toml
from buttress.contracts.module_policy import ModulePolicyContract
from buttress.domain.graph import DependencyGraph
from buttress.domain.import_statement import ImportKind, ImportStatement
from buttress.domain.module import SourceLocation
from buttress.domain.policy import ModulePolicy


def _make_stmt_with_symbol(src: str, tgt: str, symbol: str | None = None) -> ImportStatement:
    return ImportStatement(
        source_module=src,
        target_module=tgt,
        location=SourceLocation(Path(f"{src.replace('.', '/')}.py"), 1, 0),
        kind=ImportKind.DIRECT,
        imported_symbol=symbol,
    )


class TestTachModCommand:
    """Validate buttress mod CLI for managing module boundaries."""

    def test_mod_declare_and_list(self, tmp_path: Path) -> None:
        runner = CliRunner()
        (tmp_path / "buttress.toml").write_text("", encoding="utf-8")

        # Declare a new module
        res = runner.invoke(
            cli,
            [
                "--root", str(tmp_path),
                "mod", "app.billing",
                "--depends-on", "app.common",
                "--cannot-depend-on", "app.presentation",
                "--public-interface", "create_invoice",
                "--public-interface", "get_balance",
                "--exclusive",
                "--domain", "finance",
            ],
        )
        assert res.exit_code == 0
        assert "Successfully configured module boundary 'app.billing'" in res.output

        # List declared modules
        res_list = runner.invoke(cli, ["--root", str(tmp_path), "mod", "--list"])
        assert res_list.exit_code == 0
        assert "app.billing" in res_list.output
        assert "app.common" in res_list.output
        assert "finance" in res_list.output

    def test_mod_conflict_rejected(self, tmp_path: Path) -> None:
        runner = CliRunner()
        (tmp_path / "buttress.toml").write_text("", encoding="utf-8")

        # Conflicting depends_on and cannot_depend_on
        res = runner.invoke(
            cli,
            [
                "--root", str(tmp_path),
                "mod", "app.billing",
                "--depends-on", "app.common",
                "--cannot-depend-on", "app.common",
            ],
        )
        assert res.exit_code == 1
        assert "Configuration Conflict" in res.output

    def test_mod_delete(self, tmp_path: Path) -> None:
        runner = CliRunner()
        (tmp_path / "buttress.toml").write_text("""
[[modules]]
path = "app.temporary"
depends_on = []
""", encoding="utf-8")

        res = runner.invoke(cli, ["--root", str(tmp_path), "mod", "app.temporary", "--delete"])
        assert res.exit_code == 0
        assert "Successfully removed module boundary" in res.output


class TestTachSyncInteractive:
    """Validate buttress sync interactive approvals."""

    def test_sync_interactive_accept(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        src_dir = repo / "src" / "pkg"
        src_dir.mkdir(parents=True)
        (src_dir / "__init__.py").write_text("import pkg.b\n", encoding="utf-8")
        (src_dir / "b.py").write_text("X = 1\n", encoding="utf-8")

        (repo / "buttress.toml").write_text("""
source_roots = ["src"]
project_packages = ["pkg"]

[[modules]]
path = "pkg"
depends_on = []
""", encoding="utf-8")

        runner = CliRunner()
        # Non-interactive dry run
        res_dry = runner.invoke(cli, ["--root", str(repo), "sync", "--dry-run"])
        assert res_dry.exit_code == 0
        assert "No configuration changes were applied" in res_dry.output

        # Interactive with simulated inputs
        res_interactive = runner.invoke(cli, ["--root", str(repo), "sync", "--interactive"], input="y\n")
        assert res_interactive.exit_code == 0

    def test_sync_interactive_dry_run_leaves_config_unchanged(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        src_dir = repo / "src" / "pkg"
        src_dir.mkdir(parents=True)
        (src_dir / "__init__.py").write_text("", encoding="utf-8")
        (src_dir / "a.py").write_text("import pkg.b\n", encoding="utf-8")
        (src_dir / "b.py").write_text("X = 1\n", encoding="utf-8")

        config_file = repo / "buttress.toml"
        config_file.write_text("""
source_roots = ["src"]
project_packages = ["pkg"]

[[modules]]
path = "pkg.a"
depends_on = []

[[modules]]
path = "pkg.b"
depends_on = []
""", encoding="utf-8")
        original = config_file.read_bytes()

        runner = CliRunner()
        res_dry = runner.invoke(cli, ["--root", str(repo), "sync", "--interactive", "--dry-run"], input="y\n")
        assert res_dry.exit_code == 0, res_dry.output
        assert "Add dependency 'pkg.b'?" in res_dry.output
        assert "No configuration changes were applied (dry run)" in res_dry.output
        assert config_file.read_bytes() == original

        res_write = runner.invoke(cli, ["--root", str(repo), "sync", "--interactive"], input="y\n")
        assert res_write.exit_code == 0, res_write.output
        assert "Successfully applied approved dependencies" in res_write.output
        assert load_raw_toml(config_file)["modules"][0] == {"path": "pkg.a", "depends_on": ["pkg.b"]}

    def test_sync_preserves_domain_toml_ownership_and_reloads(self, tmp_path: Path) -> None:
        from buttress.api.project import Project

        repo = tmp_path / "repo"
        app_dir = repo / "src" / "app"
        app_dir.mkdir(parents=True)
        (app_dir / "__init__.py").write_text("", encoding="utf-8")
        (app_dir / "a.py").write_text("", encoding="utf-8")
        (app_dir / "domain.toml").write_text(
            '[[modules]]\npath = "app.a"\ndepends_on = []\n',
            encoding="utf-8",
        )
        root_cfg = repo / "buttress.toml"
        root_cfg.write_text(
            'source_roots = ["src"]\nproject_packages = ["app"]\n',
            encoding="utf-8",
        )

        proposals, changed = Project.open(repo).sync(dry_run=False)
        assert "app.a" in proposals
        assert changed is False
        assert "modules" not in load_raw_toml(root_cfg)
        # Reloading must succeed without ConflictingConfigurationError
        reloaded = Project.open(repo)
        assert [m.path for m in reloaded.config.modules] == ["app.a"]


class TestPublicInterfaceDiagnostics:
    """Validate public interface enforcement and private symbol diagnostics in ModulePolicyContract."""

    def test_public_interface_unexposed_symbol_breach(self) -> None:
        # app.presentation imports internal_helper from app.billing
        stmts = [_make_stmt_with_symbol("app.presentation", "app.billing", "internal_helper")]
        graph = DependencyGraph.from_import_statements(stmts)

        policy_billing = ModulePolicy(
            path="app.billing",
            depends_on=("*",),
            public_interface=("create_invoice", "get_balance"),
            exclusive_interface=True,
        )
        policy_presentation = ModulePolicy(
            path="app.presentation",
            depends_on=("app.billing",),
        )

        contract = ModulePolicyContract(policies=[policy_billing, policy_presentation])
        res = contract.evaluate(graph)

        assert not res.passed
        assert len(res.findings) == 1
        assert "Public interface violation" in res.findings[0].message
        assert "internal_helper" in res.findings[0].message

    def test_private_symbol_underscore_breach(self) -> None:
        # app.presentation imports _secret_fn from app.billing (no explicit public_interface)
        stmts = [_make_stmt_with_symbol("app.presentation", "app.billing", "_secret_fn")]
        graph = DependencyGraph.from_import_statements(stmts)

        policy_billing = ModulePolicy(
            path="app.billing",
            depends_on=("*",),
        )
        policy_presentation = ModulePolicy(
            path="app.presentation",
            depends_on=("app.billing",),
        )

        contract = ModulePolicyContract(policies=[policy_billing, policy_presentation])
        res = contract.evaluate(graph)

        # Finding severity is WARNING, contract result depends on severity threshold
        assert any(
            "Private symbol access" in f.message and "_secret_fn" in f.message
            for f in res.findings
        )
