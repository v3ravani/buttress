"""Unit tests for configuration migration, decentralized domains, path normalization, and visual layer trees."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest

from buttress.analysis.discovery import SourceInventoryScanner
from buttress.analysis.extractor import extract_inline_suppressions_libcst
from buttress.cli.formatters.console import build_layer_tree, render_layer_tree_text
from buttress.configuration.domain import DomainConfig, DomainConfigDiscovery
from buttress.configuration.migration import (
    migrate_import_linter_ini,
    migrate_tach_toml,
    render_to_toml_string,
)
from buttress.configuration.models import ModuleConfig
from buttress.domain.exceptions import ConfigurationError, SecurityTraversalError
from buttress.domain.module import ModuleId
from buttress.utils.path_utils import (
    is_safe_subpath,
    module_id_to_relative_path,
    normalize_path,
    path_to_module_id,
    to_posix_path,
    validate_safe_path,
)


def test_migrate_import_linter_ini() -> None:
    ini_content = """[importlinter]
root_packages =
    myapp
    shared
include_external_packages = True

[importlinter:contract:layers-rule]
name = Three-tier architecture
type = layers
layers =
    myapp.presentation
    myapp.application
    myapp.domain
containers =
    myapp
ignore_imports =
    myapp.presentation -> myapp.domain

[importlinter:contract:forbidden-rule]
name = Prohibit database direct import
type = forbidden
source_modules =
    myapp.presentation
forbidden_modules =
    myapp.infrastructure
allow_indirect = True
"""
    migrated = migrate_import_linter_ini(ini_content)
    assert migrated["project_packages"] == ["myapp", "shared"]
    assert migrated["include_external"] is True
    assert len(migrated["contracts"]) == 2

    layers_c = next(c for c in migrated["contracts"] if c["type"] == "layers")
    assert layers_c["name"] == "Three-tier architecture"
    assert layers_c["layers"] == ["myapp.presentation", "myapp.application", "myapp.domain"]
    assert layers_c["containers"] == ["myapp"]
    assert layers_c["ignore_imports"] == ["myapp.presentation -> myapp.domain"]

    forbidden_c = next(c for c in migrated["contracts"] if c["type"] == "forbidden")
    assert forbidden_c["name"] == "Prohibit database direct import"
    assert forbidden_c["source_modules"] == ["myapp.presentation"]
    assert forbidden_c["forbidden_modules"] == ["myapp.infrastructure"]
    assert forbidden_c["allow_indirect"] is True

    toml_text = render_to_toml_string(migrated)
    assert "[tool.buttress]" in toml_text
    assert "project_packages" in toml_text


@pytest.mark.parametrize(
    ("option", "value", "expected"),
    [
        ("allow_indirect_imports", "True", True),
        ("allow_indirect_imports", "False", False),
        ("allow_indirect", "True", True),
    ],
)
def test_migrate_import_linter_ini_allow_indirect_imports(
    option: str, value: str, expected: bool
) -> None:
    ini = "\n".join(
        [
            "[importlinter]",
            "root_package = app",
            "",
            "[importlinter:contract:f]",
            "name = F",
            "type = forbidden",
            "source_modules =",
            "    app.a",
            "forbidden_modules =",
            "    app.b",
            f"{option} = {value}",
        ]
    )
    contract = migrate_import_linter_ini(ini)["contracts"][0]
    assert contract["allow_indirect"] is expected


def test_migrate_import_linter_ini_allow_indirect_imports_precedence() -> None:
    ini = "\n".join(
        [
            "[importlinter]",
            "root_package = app",
            "",
            "[importlinter:contract:f]",
            "name = F",
            "type = forbidden",
            "source_modules =",
            "    app.a",
            "forbidden_modules =",
            "    app.b",
            "allow_indirect_imports = False",
            "allow_indirect = True",
        ]
    )
    contract = migrate_import_linter_ini(ini)["contracts"][0]
    assert contract["allow_indirect"] is False


def test_migrate_import_linter_ini_keeps_a_percent_in_a_contract_name() -> None:
    """Import Linter allows a bare '%' in a value; configparser interpolation used to reject it."""
    ini_content = """[importlinter]
root_package = app

[importlinter:contract:1]
name = 50% rule
type = forbidden
source_modules = app.a
forbidden_modules = app.b
"""
    migrated = migrate_import_linter_ini(ini_content)

    assert len(migrated["contracts"]) == 1
    assert migrated["contracts"][0]["name"] == "50% rule"
    assert migrated["contracts"][0]["source_modules"] == ["app.a"]


def test_migrate_import_linter_ini_translates_sibling_optional_and_closed_layers() -> None:
    ini_content = """[importlinter]
root_packages =
    myapp

[importlinter:contract:layers-rule]
name = Tiers
type = layers
layers =
    myapp.presentation | myapp.api
    (myapp.application)
    myapp.domain
closed = True
"""
    migrated = migrate_import_linter_ini(ini_content)
    layers_c = migrated["contracts"][0]

    assert layers_c["layers"] == [
        ["myapp.presentation", "myapp.api"],
        "myapp.application",
        "myapp.domain",
    ]
    assert layers_c["optional_layers"] == ["myapp.application"]
    assert layers_c["closed"] is True


def test_migrate_import_linter_ini_merges_parenthesized_and_explicit_optional_layers() -> None:
    ini_content = """[importlinter]
root_package = myapp

[importlinter:contract:layers-rule]
name = Tiers
type = layers
layers =
    (myapp.web)
    (myapp.opt)
    myapp.domain
optional_layers =
    myapp.opt
    myapp.extra
"""
    layers_c = migrate_import_linter_ini(ini_content)["contracts"][0]
    assert layers_c["optional_layers"] == ["myapp.web", "myapp.opt", "myapp.extra"]


def test_migrate_import_linter_ini_maps_acyclic_siblings_ancestors_and_depth() -> None:
    ini_content = """[importlinter]
root_packages =
    myapp

[importlinter:contract:acyclic]
name = Siblings
type = acyclic_siblings
ancestors =
    myapp
depth = 2
"""
    migrated = migrate_import_linter_ini(ini_content)
    contract = migrated["contracts"][0]

    assert contract["type"] == "acyclic_siblings"
    assert contract["parent_package"] == "myapp"
    assert contract["max_depth"] == 2
    assert "ancestors" not in contract


def test_migrate_import_linter_ini_parses_optional_sibling_groups() -> None:
    ini_content = """[importlinter]
root_package = myapp

[importlinter:contract:layers-rule]
name = Tiers
type = layers
layers =
    myapp.web
    (myapp.api | myapp.worker)
    (myapp.cache) | myapp.db
    myapp.domain
"""
    layers_c = migrate_import_linter_ini(ini_content)["contracts"][0]

    assert layers_c["layers"] == [
        "myapp.web",
        ["myapp.api", "myapp.worker"],
        ["myapp.cache", "myapp.db"],
        "myapp.domain",
    ]
    assert layers_c["optional_layers"] == ["myapp.api", "myapp.worker", "myapp.cache"]


def test_migrate_import_linter_ini_keeps_every_ancestor_when_there_are_several() -> None:
    ini_content = """[importlinter]
root_packages =
    myapp

[importlinter:contract:acyclic]
name = Siblings
type = acyclic_siblings
ancestors =
    myapp.api
    myapp.core
    myapp.api
ignore_imports =
    myapp.api.a -> myapp.api.b
"""
    contracts = migrate_import_linter_ini(ini_content)["contracts"]

    assert [contract["parent_package"] for contract in contracts] == [
        "myapp.api",
        "myapp.core",
    ]
    assert [contract["name"] for contract in contracts] == [
        "Siblings",
        "Siblings (myapp.core)",
    ]
    assert all("ancestors" not in contract for contract in contracts)
    assert all("_ancestors" not in contract for contract in contracts)
    assert contracts[0]["ignore_imports"] is not contracts[1]["ignore_imports"]


def test_migrate_tach_toml() -> None:
    tach_dict = {
        "source_roots": ["src", "libs"],
        "modules": [
            {
                "path": "app.domain",
                "depends_on": ["app.common"],
                "visibility": ["app.*"],
                "utility": False,
                "unchecked": False,
                "cannot_depend_on": ["app.ui"],
            }
        ],
        "interfaces": [
            {
                "root": "app.domain",
                "expose": ["Service", "Model"],
            }
        ],
    }
    migrated = migrate_tach_toml(tach_dict)
    assert migrated["source_roots"] == ["src", "libs"]
    assert len(migrated["modules"]) == 1
    mod = migrated["modules"][0]
    assert mod["path"] == "app.domain"
    assert mod["depends_on"] == ["app.common"]
    assert mod["cannot_depend_on"] == ["app.ui"]
    assert mod["public_interface"] == ["Service", "Model"]
    assert mod["exclusive_interface"] is True


def test_migrate_tach_toml_normalizes_dict_depends_on_entries() -> None:
    from buttress.configuration.models import ButtressConfig

    migrated = migrate_tach_toml({
        "modules": [
            {
                "path": "app.api",
                "depends_on": [
                    {"path": "app.core", "deprecated": True},
                    {"path": "app.shared"},
                    "app.utils",
                ],
            }
        ]
    })
    mod = migrated["modules"][0]
    assert mod["depends_on"] == ["app.core", "app.shared", "app.utils"]
    assert mod["deprecated_dependencies"] == [{"target": "app.core"}]

    cfg = ButtressConfig(**migrated)
    assert cfg.modules[0].depends_on == ["app.core", "app.shared", "app.utils"]
    assert cfg.modules[0].deprecated_dependencies == [{"target": "app.core"}]


def test_domain_config_discovery() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        pkg_dir = root / "packages" / "billing"
        pkg_dir.mkdir(parents=True)

        domain_file = pkg_dir / "domain.toml"
        domain_file.write_text(
            """[domain]
name = "billing"
module_prefix = "company.billing"
owner = "billing-team"

[[domain.modules]]
path = "api"
depends_on = ["services"]

[[domain.modules]]
path = "services"
depends_on = ["company.shared"]
""",
            encoding="utf-8",
        )

        domains = DomainConfigDiscovery.discover_domains(root)
        assert len(domains) == 1
        d = domains[0]
        assert d.name == "billing"
        assert d.owner == "billing-team"
        assert len(d.modules) == 2

        # Check canonicalization
        api_mod = next(m for m in d.modules if "api" in m.path)
        assert api_mod.path == "company.billing.api"
        assert api_mod.domain == "billing"

        aggregated = DomainConfigDiscovery.resolve_cross_domain_policies(domains)
        assert len(aggregated) == 2


def test_domain_config_root_wildcard_and_cannot_depend_on() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        domain_file = root / "domain.toml"
        domain_file.write_text(
            """[domain]
name = "billing"
module_prefix = "company.billing"

[[domain.modules]]
path = "company.billing"
depends_on = ["company.shared"]
cannot_depend_on = [".legacy", "company.other"]

[[domain.modules]]
path = "*"
cannot_depend_on = [".legacy"]

[[domain.modules]]
path = "**"

[[domain.modules]]
path = ""
cannot_depend_on = [".legacy"]
""",
            encoding="utf-8",
        )

        dom = DomainConfigDiscovery.load_domain_file(domain_file, root)
        root_mod, star_mod, double_star_mod, empty_mod = dom.modules
        assert root_mod.path == "company.billing"
        assert root_mod.depends_on == ["company.shared"]
        assert root_mod.cannot_depend_on == ["company.billing.legacy", "company.other"]
        assert star_mod.path == "*"
        assert star_mod.cannot_depend_on == ["company.billing.legacy"]
        assert double_star_mod.path == "**"
        assert empty_mod.path == "company.billing"
        assert empty_mod.cannot_depend_on == ["company.billing.legacy"]


def test_domain_config_duplicate_rejection() -> None:
    d1 = DomainConfig(name="d1", root_path=Path("."), modules=(ModuleConfig(path="common.mod"),))
    d2 = DomainConfig(name="d2", root_path=Path("."), modules=(ModuleConfig(path="common.mod"),))
    with pytest.raises(ConfigurationError, match="Duplicate module declaration"):
        DomainConfigDiscovery.resolve_cross_domain_policies([d1, d2])


def test_visual_layer_tree_builder() -> None:
    layers = ["presentation", "application", "domain", "infrastructure"]
    tree = build_layer_tree(layers, containers=["myapp"], rule_name="CleanArchitecture")
    assert tree.label is not None
    text = render_layer_tree_text(layers, containers=["myapp"], rule_name="CleanArchitecture")
    assert "CleanArchitecture" in text
    assert "[Layer 1]" in text
    assert "presentation" in text
    assert "infrastructure" in text
    assert "(can import: application, domain, infrastructure)" in text
    assert "(base layer: cannot import higher layers)" in text


def test_visual_layer_tree_builder_escapes_sibling_groups() -> None:
    layers: list[str | list[str]] = ["api", ["auth", "billing"], "shared"]
    text = render_layer_tree_text(layers, containers=["acme"], rule_name="CoreLayers")
    assert "[Layer 1] api (can import: [auth, billing], shared)" in text
    assert "[Layer 2] [auth, billing] (can import: shared)" in text
    assert "[Layer 3] shared (base layer: cannot import higher layers)" in text


def test_path_utils_normalizer() -> None:
    # to_posix_path
    assert to_posix_path("src\\app\\main.py") == "src/app/main.py"
    assert to_posix_path(Path("src/app/main.py")) == "src/app/main.py"
    assert to_posix_path(r"\\server\share\file.py") == "//server/share/file.py"
    assert to_posix_path("//server//share///file.py") == "//server/share/file.py"
    assert to_posix_path("/usr//local/bin") == "/usr/local/bin"
    assert to_posix_path("///usr//local/bin") == "/usr/local/bin"

    # path_to_module_id
    src_root = Path("src")
    assert path_to_module_id("src/app/main.py", src_root) == ModuleId("app.main")
    assert path_to_module_id("src/app/__init__.py", src_root) == ModuleId("app")
    assert path_to_module_id("src/app/types.pyi", src_root) == ModuleId("app.types")
    assert path_to_module_id("src/app/__init__.pyi", src_root) == ModuleId("app")

    # module_id_to_relative_path
    assert module_id_to_relative_path("app.main") == Path("app/main.py")
    assert module_id_to_relative_path("app", is_package=True) == Path("app/__init__.py")
    assert module_id_to_relative_path("app.types", is_stub=True) == Path("app/types.pyi")

    # safe path validation
    with tempfile.TemporaryDirectory() as tmpdir:
        base = Path(tmpdir)
        safe = base / "safe" / "child.txt"
        safe.parent.mkdir()
        safe.touch()

        assert is_safe_subpath(safe, base)
        assert validate_safe_path(safe, base) == normalize_path(safe)

        unsafe = base / ".." / "escaped.txt"
        assert not is_safe_subpath(unsafe, base)
        with pytest.raises(SecurityTraversalError):
            validate_safe_path(unsafe, base)


def test_multi_root_namespace_synthesis() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        src1 = root / "src1"
        src2 = root / "src2"

        # Create multi-root namespace pkg 'company.namespace'
        file1 = src1 / "company" / "pkg_a" / "mod1.py"
        file1.parent.mkdir(parents=True)
        file1.write_text("x = 1\n", encoding="utf-8")

        file2 = src2 / "company" / "pkg_b" / "mod2.py"
        file2.parent.mkdir(parents=True)
        file2.write_text("y = 2\n", encoding="utf-8")

        scanner = SourceInventoryScanner(
            project_root=root,
            source_roots=[src1, src2],
        )
        project = scanner.scan_project()

        # Both submodules discovered
        assert project.contains_module("company.pkg_a.mod1")
        assert project.contains_module("company.pkg_b.mod2")

        # PEP 420 multi-root namespace packages synthesized
        assert project.contains_module("company")
        assert project.get_module("company").is_package
        assert project.contains_module("company.pkg_a")
        assert project.contains_module("company.pkg_b")


def test_precision_libcst_comment_extractor() -> None:
    code = """import os # buttress: ignore[Layers]
from sys import argv # buttress: ignore
x = 1
"""
    suppressions = extract_inline_suppressions_libcst(
        code_text=code,
        file_path=Path("foo.py"),
        source_module="foo",
    )
    assert len(suppressions) == 2
    assert suppressions[0].rule_name == "Layers"
    assert suppressions[0].location.line == 1
    assert suppressions[0].location.column == 10
    assert suppressions[0].location.end_line == 1
    assert suppressions[0].location.end_column == 36

    assert suppressions[1].rule_name is None
    assert suppressions[1].location.line == 2
    assert suppressions[1].location.column == 21


def test_path_containment_fails_closed_on_resolve_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "base"
    base.mkdir()
    inside = base / "sub" / "mod.py"
    inside.parent.mkdir()
    inside.touch()
    outside = tmp_path / "outside.py"
    outside.touch()
    escaping_traversal = base / ".." / "outside.py"

    # 1-3. Normal inside, outside, and '..' escaping paths
    assert is_safe_subpath(inside, base) is True
    assert validate_safe_path(inside, base) == normalize_path(inside)
    assert is_safe_subpath(outside, base) is False
    with pytest.raises(SecurityTraversalError):
        validate_safe_path(outside, base)
    assert is_safe_subpath(escaping_traversal, base) is False
    with pytest.raises(SecurityTraversalError):
        validate_safe_path(escaping_traversal, base)

    # Preserve existing normalize_path() behavior on valid paths and direct fallback
    assert normalize_path(base / "sub" / ".." / "sub" / "mod.py") == normalize_path(inside)

    orig_resolve = Path.resolve

    # 4-5. Target Path.resolve() raising OSError or RuntimeError fails closed
    for exc_factory in (lambda: OSError("ELOOP: too many symbolic links"), lambda: RuntimeError("Symlink loop")):
        target_calls = 0

        def _mock_target_resolve(
            self: Path, strict: bool = False, _make_exc: object = exc_factory
        ) -> Path:
            nonlocal target_calls
            if self == escaping_traversal:
                target_calls += 1
                assert callable(_make_exc)
                raise _make_exc()  # type: ignore[misc]
            return orig_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", _mock_target_resolve)
        assert is_safe_subpath(escaping_traversal, base) is False
        assert target_calls == 1
        with pytest.raises(SecurityTraversalError):
            validate_safe_path(escaping_traversal, base)
        assert target_calls == 2
        # Direct normalize_path() still preserves its fallback on error
        assert normalize_path(escaping_traversal) == escaping_traversal
        monkeypatch.undo()

    # 6. Base Path.resolve() raising OSError or RuntimeError also fails closed
    for exc_factory in (lambda: OSError("EACCES: permission denied"), lambda: RuntimeError("Base loop")):
        base_calls = 0

        def _mock_base_resolve(
            self: Path, strict: bool = False, _make_exc: object = exc_factory
        ) -> Path:
            nonlocal base_calls
            if self == base:
                base_calls += 1
                assert callable(_make_exc)
                raise _make_exc()  # type: ignore[misc]
            return orig_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "resolve", _mock_base_resolve)
        assert is_safe_subpath(inside, base) is False
        assert base_calls == 1
        with pytest.raises(SecurityTraversalError):
            validate_safe_path(inside, base)
        assert base_calls == 2
        monkeypatch.undo()


def test_import_linter_migration_rejects_unclosed_optional_group() -> None:
    from buttress.configuration.migration import migrate_import_linter_ini

    ini = """
[importlinter]
root_package = app

[importlinter:contract:layers]
name = Layers
type = layers
layers =
    app.web
    (app.api | app.worker
"""
    with pytest.raises(ValueError, match="Unclosed optional layer group"):
        migrate_import_linter_ini(ini)


def test_import_linter_migration_avoids_generated_contract_name_collision() -> None:
    from buttress.configuration.migration import migrate_import_linter_ini

    ini = """
[importlinter]
root_package = app

[importlinter:contract:cycles]
name = Cycles
type = acyclic_siblings
ancestors =
    app.a
    app.b

[importlinter:contract:explicit]
name = Cycles (app.b)
type = independence
modules =
    app.x
    app.y
"""
    migrated = migrate_import_linter_ini(ini)
    names = [c["name"] for c in migrated["contracts"]]
    assert len(names) == len(set(names))
    assert "Cycles" in names
    assert "Cycles (app.b)" in names
    assert "Cycles (app.b) #2" in names
