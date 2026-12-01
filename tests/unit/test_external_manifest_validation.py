"""Comprehensive unit and integration tests for external dependency discovery and validation.

Validates ManifestParser (pyproject.toml PEP 621, Poetry, Flit, requirements.txt, setup.cfg),
canonical distribution/import mapping, undeclared/uninstalled package diagnostics, and CLI check-external.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from buttress.analysis.manifest_parser import (
    ManifestParser,
)
from buttress.application.analysis_service import AnalysisService
from buttress.application.context import ApplicationContext
from buttress.cli.commands.check_external_cmd import check_external_cmd
from buttress.domain.exceptions import ManifestParseError, SecurityTraversalError
from buttress.domain.graph import DependencyGraph
from buttress.domain.import_statement import ImportKind, ImportStatement
from buttress.domain.module import Project, SourceLocation


def _make_stmt(src: str, tgt: str, is_cond: bool = False) -> ImportStatement:
    return ImportStatement(
        source_module=src,
        target_module=tgt,
        location=SourceLocation(Path(f"{src.replace('.', '/')}.py"), 1, 0),
        kind=ImportKind.DIRECT,
        is_conditional=is_cond,
    )


class TestManifestParser:
    """Test suite for ManifestParser across different manifest formats."""

    def test_parse_pep_621_pyproject(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            """
[project]
name = "my-app"
version = "1.0.0"
dependencies = [
    "requests >= 2.28.0",
    "PyYAML >= 6.0",
    "click[extra] ~= 8.0",
]

[project.optional-dependencies]
dev = ["pytest >= 7.0", "ruff"]
docs = ["sphinx"]
""",
            encoding="utf-8",
        )

        parser = ManifestParser(tmp_path)
        deps = parser.parse_pyproject(pyproject)

        assert "requests" in deps.production
        assert "pyyaml" in deps.production
        assert "click" in deps.production
        assert "pytest" in deps.development
        assert "ruff" in deps.development
        assert "sphinx" in deps.optional

        # Check normalization
        assert deps.contains("pyyaml")
        assert deps.contains("yaml")  # Import mapping
        assert deps.contains("requests")
        assert not deps.contains("pandas")

    def test_parse_poetry_pyproject(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            """
[tool.poetry]
name = "poetry-app"

[tool.poetry.dependencies]
python = "^3.10"
fastapi = "^0.100.0"
pillow = "^10.0.0"

[tool.poetry.group.dev.dependencies]
mypy = "^1.0.0"
""",
            encoding="utf-8",
        )

        parser = ManifestParser(tmp_path)
        deps = parser.parse_pyproject(pyproject)

        assert "fastapi" in deps.production
        assert "pillow" in deps.production
        assert "python" not in deps.production
        assert "mypy" in deps.development

        # PIL mapping
        assert deps.contains("PIL")

    def test_parse_requirements_file_with_nested_includes(self, tmp_path: Path) -> None:
        base_req = tmp_path / "base.txt"
        base_req.write_text("requests>=2.0\n# comment\nurllib3<2.0\n", encoding="utf-8")

        main_req = tmp_path / "requirements.txt"
        main_req.write_text("-r base.txt\nclick\n", encoding="utf-8")

        parser = ManifestParser(tmp_path)
        deps = parser.parse_requirements_file(main_req)

        assert "requests" in deps.production
        assert "urllib3" in deps.production
        assert "click" in deps.production

    def test_parse_requirements_file_rejects_nested_traversal_outside_workspace(
        self, tmp_path: Path
    ) -> None:
        ws = tmp_path / "project"
        ws.mkdir()
        outside = tmp_path / "outside_secret.txt"
        outside.write_text("evil-secret-pkg>=1.0\n", encoding="utf-8")

        for directive in (
            "-r ../outside_secret.txt\n",
            "--requirement ../outside_secret.txt\n",
            "--requirement=../outside_secret.txt\n",
            '-r "../outside_secret.txt" # comment\n',
            f"-r {outside}\n",
            "-r../outside_secret.txt\n",
        ):
            req_file = ws / "requirements.txt"
            req_file.write_text(f"{directive}requests>=2.0\n", encoding="utf-8")

            parser = ManifestParser(ws)
            with pytest.raises(SecurityTraversalError):
                parser.parse_requirements_file(req_file)
            with pytest.raises(SecurityTraversalError):
                parser.parse_all()

    def test_parse_requirements_file_allows_intra_workspace_parent_includes(
        self, tmp_path: Path
    ) -> None:
        ws = tmp_path / "project"
        req_dir = ws / "requirements"
        req_dir.mkdir(parents=True)
        (ws / "requirements.txt").write_text("requests>=2.0\n", encoding="utf-8")
        dev_req = req_dir / "dev.txt"
        dev_req.write_text("-r ../requirements.txt\n# -r ../outside.txt\npytest>=8.0\n", encoding="utf-8")

        parser = ManifestParser(ws)
        deps = parser.parse_requirements_file(dev_req)
        assert "requests" in deps.production
        assert "pytest" in deps.development

    def test_parse_setup_cfg(self, tmp_path: Path) -> None:
        setup_cfg = tmp_path / "setup.cfg"
        setup_cfg.write_text(
            """
[options]
install_requires =
    scikit-learn>=1.0
    networkx

[options.extras_require]
test =
    pytest
""",
            encoding="utf-8",
        )

        parser = ManifestParser(tmp_path)
        deps = parser.parse_setup_cfg(setup_cfg)

        assert "scikit-learn" in deps.production
        assert "networkx" in deps.production
        assert "pytest" in deps.development
        # sklearn mapping
        assert deps.contains("sklearn")


class TestPep735DependencyGroupIncludes:
    """Test PEP 735 group include expansion and validation."""

    @pytest.mark.parametrize(
        "group_name",
        [
            "dev",
            "Dev",
            "dev_test",
            "dev.test",
            "dev-test",
            "dev__test",
            "dev..test",
            "dev--test",
        ],
    )
    def test_valid_dependency_group_names_are_accepted(
        self, tmp_path: Path, group_name: str
    ) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            f'[dependency-groups]\n"{group_name}" = ["pytest"]\n',
            encoding="utf-8",
        )

        deps = ManifestParser(tmp_path).parse_pyproject(pyproject)

        assert deps.dependency_group_requirements == [(group_name, ["pytest"])]

    @pytest.mark.parametrize(
        "group_name",
        [
            "my group",
            "dev@tools",
            "group/name",
            "-dev",
            "dev-",
            "",
            " ",
            " dev",
            "dev ",
            "café",
        ],
    )
    def test_invalid_dependency_group_names_are_rejected(
        self, tmp_path: Path, group_name: str
    ) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            f'[dependency-groups]\n"{group_name}" = ["pytest"]\n',
            encoding="utf-8",
        )

        with pytest.raises(ManifestParseError, match="Invalid dependency-group name"):
            ManifestParser(tmp_path).parse_pyproject(pyproject)

    def test_includes_expand_in_place_and_preserve_specifiers(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            """
[project]
dependencies = ["requests>=2"]

[project.optional-dependencies]
docs = ["sphinx"]

[dependency-groups]
lint = ["ruff>=0.1", "mypy"]
dev = ["before>=1", { include-group = "lint" }, "pytest", "ruff<1"]
""",
            encoding="utf-8",
        )

        deps = ManifestParser(tmp_path).parse_pyproject(pyproject)
        resolved = dict(deps.dependency_group_requirements)

        assert resolved["lint"] == ["ruff>=0.1", "mypy"]
        assert resolved["dev"] == [
            "before>=1",
            "ruff>=0.1",
            "mypy",
            "pytest",
            "ruff<1",
        ]
        assert deps.development == {"before", "ruff", "mypy", "pytest"}
        assert deps.production == {"requests"}
        assert deps.optional == {"sphinx"}

    def test_nested_and_repeated_includes_preserve_order_and_duplicates(
        self, tmp_path: Path
    ) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            """
[dependency-groups]
base = ["ruff>=1", "pytest"]
lint = [{ include-group = "base" }, "ruff<2"]
dev = ["before", { include-group = "lint" }, { include-group = "base" }, "after"]
""",
            encoding="utf-8",
        )

        deps = ManifestParser(tmp_path).parse_pyproject(pyproject)
        resolved = dict(deps.dependency_group_requirements)

        assert resolved["dev"] == [
            "before",
            "ruff>=1",
            "pytest",
            "ruff<2",
            "ruff>=1",
            "pytest",
            "after",
        ]
        assert resolved["dev"].count("ruff>=1") == 2
        assert deps.development == {"ruff", "pytest", "before", "after"}

    def test_group_names_are_normalized_for_include_resolution(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            """
[dependency-groups]
"Lint.Tools" = ["ruff"]
dev = [{ include-group = "lint_tools" }]
""",
            encoding="utf-8",
        )

        deps = ManifestParser(tmp_path).parse_pyproject(pyproject)
        assert dict(deps.dependency_group_requirements)["dev"] == ["ruff"]

    def test_repeated_internal_separators_are_valid_and_normalized_for_includes(
        self, tmp_path: Path
    ) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            """
[dependency-groups]
"lint__tools" = ["ruff"]
dev = [{ include-group = "LINT..--TOOLS" }]
""",
            encoding="utf-8",
        )

        deps = ManifestParser(tmp_path).parse_pyproject(pyproject)

        assert dict(deps.dependency_group_requirements)["dev"] == ["ruff"]

    def test_duplicate_group_names_after_normalization_are_rejected(
        self, tmp_path: Path
    ) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            """
[dependency-groups]
"lint_tools" = ["ruff"]
"lint-tools" = ["mypy"]
""",
            encoding="utf-8",
        )

        with pytest.raises(ManifestParseError, match="normalize to the same name 'lint-tools'"):
            ManifestParser(tmp_path).parse_pyproject(pyproject)

    def test_missing_group_reference_names_both_groups(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            '[dependency-groups]\ndev = [{ include-group = "missing" }]\n',
            encoding="utf-8",
        )

        with pytest.raises(ManifestParseError) as error:
            ManifestParser(tmp_path).parse_pyproject(pyproject)
        assert "Dependency group 'dev'" in str(error.value)
        assert "missing group 'missing'" in str(error.value)

    @pytest.mark.parametrize(
        "included_name",
        [
            "my group",
            "dev@tools",
            "group/name",
            "-dev",
            "dev-",
            " ",
            " dev",
            "dev ",
            "café",
        ],
    )
    def test_invalid_include_group_names_are_rejected_before_resolution(
        self, tmp_path: Path, included_name: str
    ) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            "[dependency-groups]\n"
            'dev = ["pytest"]\n'
            f"consumer = [{{ include-group = {json.dumps(included_name)} }}]\n",
            encoding="utf-8",
        )

        with pytest.raises(ManifestParseError, match="Invalid include-group target name"):
            ManifestParser(tmp_path).parse_pyproject(pyproject)

    @pytest.mark.parametrize(
        ("dependency_groups", "cycle"),
        [
            ('a = [{ include-group = "a" }]\n', "'a' -> 'a'"),
            (
                'a = [{ include-group = "b" }]\n'
                'b = [{ include-group = "c" }]\n'
                'c = [{ include-group = "a" }]\n',
                "'a' -> 'b' -> 'c' -> 'a'",
            ),
        ],
    )
    def test_direct_and_indirect_cycles_are_reported(
        self,
        tmp_path: Path,
        dependency_groups: str,
        cycle: str,
    ) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(f"[dependency-groups]\n{dependency_groups}", encoding="utf-8")

        with pytest.raises(ManifestParseError, match="Dependency-group include cycle") as error:
            ManifestParser(tmp_path).parse_pyproject(pyproject)
        assert cycle in str(error.value)

    @pytest.mark.parametrize(
        ("manifest", "message"),
        [
            ("dependency-groups = []\n", "Expected [dependency-groups] to be a table."),
            (
                '[dependency-groups]\ndev = "pytest"\n',
                "Expected list in [dependency-groups.dev].",
            ),
            (
                '[dependency-groups]\ndev = [{ include-group = 1 }]\n',
                "'include-group' must be a non-empty string.",
            ),
            (
                '[dependency-groups]\ndev = [{ include-group = "" }]\n',
                "'include-group' must be a non-empty string.",
            ),
            (
                '[dependency-groups]\ndev = [{ include-group = "lint", extra = true }]\n',
                "the table must contain only 'include-group'.",
            ),
            (
                "[dependency-groups]\ndev = [1]\n",
                "Invalid entry in [dependency-groups.dev].",
            ),
            (
                '[dependency-groups]\ndev = [{ other = "lint" }]\n',
                "Invalid entry in [dependency-groups.dev].",
            ),
            (
                "[dependency-groups]\ndev = [{ include-group = }]\n",
                "Failed to parse manifest",
            ),
        ],
    )
    def test_invalid_dependency_group_structures_raise_manifest_errors(
        self,
        tmp_path: Path,
        manifest: str,
        message: str,
    ) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(manifest, encoding="utf-8")

        with pytest.raises(ManifestParseError) as error:
            ManifestParser(tmp_path).parse_pyproject(pyproject)
        assert message in str(error.value)


class TestExternalDependencyValidation:
    """Test suite for AnalysisService.check_external_dependencies."""

    def test_declared_dependency_passes(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            '[project]\nname="test"\nversion="0.1"\ndependencies=["click", "rich"]\n',
            encoding="utf-8",
        )

        service = AnalysisService()
        proj = Project(root_path=tmp_path, source_roots=(tmp_path,), modules={})

        # Simulated imports
        ext_stmts = [
            _make_stmt("app.cli", "click"),
            _make_stmt("app.ui", "rich.table"),
        ]

        from buttress.analysis.scanner import ScanResult
        scan_res = ScanResult(
            project=proj,
            imports=[],
            suppressions=[],
            graph=DependencyGraph.from_import_statements([]),
            external_imports=ext_stmts,
        )

        result = service.check_external_dependencies(scan_res, workspace_root=tmp_path)
        assert len(result.undeclared_modules) == 0
        assert "click" in result.used_external_modules
        assert "rich" in result.used_external_modules

    def test_undeclared_dependency_fails(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            '[project]\nname="test"\nversion="0.1"\ndependencies=["click"]\n',
            encoding="utf-8",
        )

        service = AnalysisService()
        proj = Project(root_path=tmp_path, source_roots=(tmp_path,), modules={})

        ext_stmts = [
            _make_stmt("app.cli", "click"),
            _make_stmt("app.db", "psycopg2"),  # undeclared
        ]

        from buttress.analysis.scanner import ScanResult
        scan_res = ScanResult(
            project=proj,
            imports=[],
            suppressions=[],
            graph=DependencyGraph.from_import_statements([]),
            external_imports=ext_stmts,
        )

        result = service.check_external_dependencies(scan_res, workspace_root=tmp_path)
        assert "psycopg2" in result.undeclared_modules
        assert "click" not in result.undeclared_modules
        assert "psycopg2" in result.occurrences

    def test_name_mismatch_and_alias_mapping(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            '[project]\nname="test"\nversion="0.1"\ndependencies=["PyYAML", "Pillow"]\n',
            encoding="utf-8",
        )

        service = AnalysisService()
        proj = Project(root_path=tmp_path, source_roots=(tmp_path,), modules={})

        # Code imports yaml and PIL
        ext_stmts = [
            _make_stmt("app.parser", "yaml"),
            _make_stmt("app.img", "PIL.Image"),
        ]

        from buttress.analysis.scanner import ScanResult
        scan_res = ScanResult(
            project=proj,
            imports=[],
            suppressions=[],
            graph=DependencyGraph.from_import_statements([]),
            external_imports=ext_stmts,
        )

        result = service.check_external_dependencies(scan_res, workspace_root=tmp_path)
        assert len(result.undeclared_modules) == 0


class TestCliCheckExternal:
    """Test suite for CLI check-external command."""

    def test_cli_check_external_clean_project(self, tmp_path: Path) -> None:
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname="sample"\nversion="0.1"\ndependencies=["click"]\n',
            encoding="utf-8",
        )
        (tmp_path / "buttress.toml").write_text('packages = ["sample"]\n', encoding="utf-8")
        src_dir = tmp_path / "sample"
        src_dir.mkdir()
        (src_dir / "__init__.py").write_text("", encoding="utf-8")
        (src_dir / "main.py").write_text("import click\n", encoding="utf-8")

        ctx = ApplicationContext(project_root=tmp_path)
        runner = CliRunner()
        result = runner.invoke(check_external_cmd, obj=ctx)
        assert result.exit_code == 0
        assert "All external imports are installed and declared" in result.output

    def test_cli_check_external_undeclared_failure(self, tmp_path: Path) -> None:
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname="sample"\nversion="0.1"\ndependencies=[]\n',
            encoding="utf-8",
        )
        (tmp_path / "buttress.toml").write_text('packages = ["sample"]\n', encoding="utf-8")
        src_dir = tmp_path / "sample"
        src_dir.mkdir()
        (src_dir / "__init__.py").write_text("", encoding="utf-8")
        (src_dir / "main.py").write_text("import click\n", encoding="utf-8")

        ctx = ApplicationContext(project_root=tmp_path)
        runner = CliRunner()
        result = runner.invoke(check_external_cmd, obj=ctx)
        assert result.exit_code == 1
        assert "Undeclared Modules" in result.output
        assert "click" in result.output

    def test_cli_check_external_manifest_respects_flags_and_setup_cfg(self, tmp_path: Path) -> None:
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname="sample"\nversion="0.1"\n'
            'dependencies=["click"]\n'
            '[project.optional-dependencies]\nextra=["requests"]\n'
            '[dependency-groups]\ndev=["pytest"]\n',
            encoding="utf-8",
        )
        (tmp_path / "setup.cfg").write_text(
            "[options]\ninstall_requires =\n    click\n[options.extras_require]\ndev =\n    pytest\n",
            encoding="utf-8",
        )
        (tmp_path / "buttress.toml").write_text('packages = ["sample"]\n', encoding="utf-8")
        src_dir = tmp_path / "sample"
        src_dir.mkdir()
        (src_dir / "__init__.py").write_text("", encoding="utf-8")
        (src_dir / "main.py").write_text("import click\nimport requests\nimport pytest\n", encoding="utf-8")

        ctx = ApplicationContext(project_root=tmp_path)
        runner = CliRunner()

        # --manifest pyproject.toml --no-optional must flag 'requests' and 'pytest' as undeclared
        res_no_opt = runner.invoke(
            check_external_cmd,
            ["--manifest", str(tmp_path / "pyproject.toml"), "--no-optional", "--no-dev"],
            obj=ctx,
        )
        assert res_no_opt.exit_code == 1
        assert "requests" in res_no_opt.output
        assert "pytest" in res_no_opt.output

        # --manifest pyproject.toml --include-dev must declare pytest too
        res_with_dev = runner.invoke(
            check_external_cmd,
            ["--manifest", str(tmp_path / "pyproject.toml"), "--include-dev"],
            obj=ctx,
        )
        assert res_with_dev.exit_code == 0

        # --manifest setup.cfg must parse setup.cfg directly (NOT fallback to parse_all picking up pyproject extras)
        res_cfg = runner.invoke(
            check_external_cmd,
            ["--manifest", str(tmp_path / "setup.cfg"), "--no-dev"],
            obj=ctx,
        )
        assert res_cfg.exit_code == 1
        assert "requests" in res_cfg.output
        assert "pytest" in res_cfg.output

    def test_cli_check_external_uninstalled_non_strict_does_not_claim_success(self, tmp_path: Path) -> None:
        """Non-strict mode must not print the green success line when an import is uninstalled."""
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname="sample"\nversion="0.1"\ndependencies=["nonexistent-xyz123"]\n',
            encoding="utf-8",
        )
        (tmp_path / "buttress.toml").write_text('packages = ["sample"]\n', encoding="utf-8")
        src_dir = tmp_path / "sample"
        src_dir.mkdir()
        (src_dir / "__init__.py").write_text("", encoding="utf-8")
        (src_dir / "main.py").write_text("import nonexistent_xyz123\n", encoding="utf-8")

        ctx = ApplicationContext(project_root=tmp_path)
        runner = CliRunner()
        result = runner.invoke(check_external_cmd, obj=ctx)
        assert result.exit_code == 0
        assert "All external imports are installed and declared" not in result.output
        assert "Uninstalled external imports found" in result.output
        assert "nonexistent_xyz123" in result.output

    def test_cli_check_external_uninstalled_strict_fails(self, tmp_path: Path) -> None:
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname="sample"\nversion="0.1"\ndependencies=["nonexistent-xyz123"]\n',
            encoding="utf-8",
        )
        (tmp_path / "buttress.toml").write_text('packages = ["sample"]\n', encoding="utf-8")
        src_dir = tmp_path / "sample"
        src_dir.mkdir()
        (src_dir / "__init__.py").write_text("", encoding="utf-8")
        (src_dir / "main.py").write_text("import nonexistent_xyz123\n", encoding="utf-8")

        ctx = ApplicationContext(project_root=tmp_path)
        runner = CliRunner()
        result = runner.invoke(check_external_cmd, ["--strict"], obj=ctx)
        assert result.exit_code == 1
        assert "External dependency check failed" in result.output

    def test_check_external_include_dev_expands_groups_without_changing_other_dependencies(
        self, tmp_path: Path
    ) -> None:
        from buttress.cli.entrypoint import cli

        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname="sample"\nversion="0.1"\ndependencies=["requests"]\n'
            '[project.optional-dependencies]\ndocs=["sphinx"]\n'
            '[dependency-groups]\nlint=["ruff"]\n'
            'dev=[{ include-group = "lint" }, "pytest"]\n',
            encoding="utf-8",
        )
        (tmp_path / "buttress.toml").write_text('packages = ["sample"]\n', encoding="utf-8")
        src_dir = tmp_path / "sample"
        src_dir.mkdir()
        (src_dir / "__init__.py").write_text("", encoding="utf-8")
        (src_dir / "main.py").write_text(
            "import pytest\nimport requests\nimport ruff\nimport sphinx\n",
            encoding="utf-8",
        )

        runner = CliRunner()
        included = runner.invoke(
            cli,
            ["--root", str(tmp_path), "check-external", "--include-dev", "--format", "json"],
        )
        assert included.exit_code == 0
        included_report = json.loads(included.output)
        assert included_report["undeclared_modules"] == []
        assert {"requests", "ruff", "pytest", "sphinx"} <= set(
            included_report["declared_dependencies"]
        )

        excluded = runner.invoke(
            cli,
            ["--root", str(tmp_path), "check-external", "--no-dev", "--format", "json"],
        )
        assert excluded.exit_code == 1
        excluded_report = json.loads(excluded.output)
        assert excluded_report["undeclared_modules"] == ["pytest", "ruff"]
        assert "requests" not in excluded_report["undeclared_modules"]
        assert "sphinx" not in excluded_report["undeclared_modules"]

    def test_check_external_reports_missing_included_group_as_configuration_error(
        self, tmp_path: Path
    ) -> None:
        from buttress.cli.entrypoint import cli

        (tmp_path / "pyproject.toml").write_text(
            '[dependency-groups]\ndev = [{ include-group = "missing" }]\n',
            encoding="utf-8",
        )
        (tmp_path / "buttress.toml").write_text('packages = ["sample"]\n', encoding="utf-8")
        src_dir = tmp_path / "sample"
        src_dir.mkdir()
        (src_dir / "__init__.py").write_text("", encoding="utf-8")

        result = CliRunner().invoke(
            cli,
            ["--root", str(tmp_path), "check-external", "--include-dev"],
        )
        assert result.exit_code == 3
        normalized_output = " ".join(result.output.split())
        assert "Dependency group 'dev' includes missing group 'missing'." in normalized_output
        assert (
            "Remediation: Define the referenced group in the dependency-groups table or "
            "correct the include-group name."
        ) in normalized_output

    def test_check_external_reports_invalid_include_target_as_configuration_error(
        self, tmp_path: Path
    ) -> None:
        from buttress.cli.entrypoint import cli

        (tmp_path / "pyproject.toml").write_text(
            '[dependency-groups]\ndev = ["pytest"]\n'
            'consumer = [{ include-group = "dev " }]\n',
            encoding="utf-8",
        )
        (tmp_path / "buttress.toml").write_text('packages = ["sample"]\n', encoding="utf-8")
        src_dir = tmp_path / "sample"
        src_dir.mkdir()
        (src_dir / "__init__.py").write_text("", encoding="utf-8")

        result = CliRunner().invoke(
            cli,
            ["--root", str(tmp_path), "check-external", "--include-dev"],
        )

        assert result.exit_code == 3
        normalized_output = " ".join(result.output.split())
        assert "Invalid include-group target name 'dev '" in normalized_output


class TestManifestParserErrorHandling:
    """Issue #28: ManifestParser must surface malformed, unreadable, and missing manifest errors."""

    def test_malformed_pyproject_raises_manifest_parse_error(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text("[project\nbroken toml = !!!\n", encoding="utf-8")

        parser = ManifestParser(tmp_path)
        with pytest.raises(ManifestParseError):
            parser.parse_pyproject(pyproject)
        with pytest.raises(ManifestParseError):
            parser.parse_all()

    def test_malformed_setup_cfg_raises_manifest_parse_error(self, tmp_path: Path) -> None:
        setup_cfg = tmp_path / "setup.cfg"
        setup_cfg.write_text("[metadata\nbroken ini\n", encoding="utf-8")

        parser = ManifestParser(tmp_path)
        with pytest.raises(ManifestParseError):
            parser.parse_setup_cfg(setup_cfg)
        with pytest.raises(ManifestParseError):
            parser.parse_all()

    def test_invalid_utf8_requirements_raises_manifest_parse_error(self, tmp_path: Path) -> None:
        req = tmp_path / "requirements.txt"
        req.write_bytes(b"\xff\xfe\xfd invalid utf8\n")

        parser = ManifestParser(tmp_path)
        with pytest.raises(ManifestParseError):
            parser.parse_requirements_file(req)
        with pytest.raises(ManifestParseError):
            parser.parse_all()

    def test_missing_nested_requirement_include_raises_manifest_parse_error(self, tmp_path: Path) -> None:
        req = tmp_path / "requirements.txt"
        req.write_text("-r nonexistent_nested.txt\nclick>=8.0\n", encoding="utf-8")

        parser = ManifestParser(tmp_path)
        with pytest.raises(ManifestParseError):
            parser.parse_requirements_file(req)
        with pytest.raises(ManifestParseError):
            parser.parse_all()

    def test_cyclic_requirement_includes_do_not_error(self, tmp_path: Path) -> None:
        a = tmp_path / "requirements.txt"
        b = tmp_path / "base.txt"
        a.write_text("-r base.txt\nclick>=8.0\n", encoding="utf-8")
        b.write_text("-r requirements.txt\nrequests>=2.28\n", encoding="utf-8")

        parser = ManifestParser(tmp_path)
        deps = parser.parse_requirements_file(a)
        assert "click" in deps.production
        assert "requests" in deps.production

    def test_empty_directory_without_manifests_returns_empty_dependencies(self, tmp_path: Path) -> None:
        parser = ManifestParser(tmp_path)
        deps = parser.parse_all()
        assert deps.all_declared == set()
        assert deps.manifest_sources == []

    def test_discover_manifests_oserror_raises_manifest_parse_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        parser = ManifestParser(tmp_path)

        def _fail_glob(*_args: object, **_kwargs: object) -> list[Path]:
            raise OSError("permission denied")

        monkeypatch.setattr(Path, "glob", _fail_glob)
        with pytest.raises(ManifestParseError):
            parser.discover_manifests(tmp_path)

    def test_cli_project_and_http_surface_manifest_parse_error(self, tmp_path: Path) -> None:
        from buttress.api.project import Project
        from buttress.cli.entrypoint import cli
        from buttress.server.api.handlers import register_api_routes
        from buttress.server.router import Request, Router

        (tmp_path / "buttress.toml").write_text('packages = ["sample"]\n', encoding="utf-8")
        src = tmp_path / "sample"
        src.mkdir()
        (src / "__init__.py").write_text("", encoding="utf-8")
        (src / "app.py").write_text("import click\n", encoding="utf-8")
        (tmp_path / "pyproject.toml").write_text("[project\nbroken = !!!\n", encoding="utf-8")

        # 1. CLI exits cleanly with configuration error code 3
        runner = CliRunner()
        res_cli = runner.invoke(cli, ["--root", str(tmp_path), "check-external"])
        assert res_cli.exit_code == 3

        # 2. Project API raises ManifestParseError on missing explicit manifest or malformed auto-manifest
        proj = Project.open(tmp_path)
        with pytest.raises(ManifestParseError):
            proj.check_external_dependencies()
        with pytest.raises(ManifestParseError):
            proj.check_external_dependencies(manifest_path="does_not_exist.txt")

        # 3. HTTP GET /api/v1/dependencies/external returns 400 CFG_MANIFEST_INVALID
        router = Router()
        register_api_routes(router, proj)
        req = Request(
            method="GET",
            path="/api/v1/dependencies/external",
            query_params={},
            headers={},
            body_bytes=b"",
        )
        resp = router.dispatch(req)
        assert resp is not None
        assert resp.status_code == 400
        assert b"CFG_MANIFEST_INVALID" in resp.body
