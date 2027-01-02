"""Unit tests for configuration discovery, loading, semantic validation, and schema generation."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from buttress.application.context import ApplicationContext
from buttress.configuration.discovery import (
    discover_project_packages,
    discover_source_roots,
    find_config_file,
)
from buttress.configuration.loader import load_config
from buttress.configuration.models import ButtressConfig
from buttress.configuration.precedence import resolve_project_configuration
from buttress.configuration.schema import export_json_schema, generate_json_schema
from buttress.configuration.validator import validate_configuration_semantics
from buttress.domain.exceptions import (
    ConfigurationError,
    ConflictingConfigurationError,
    MissingConfigurationError,
    UnknownContractTypeError,
)


class TestConfigurationDiscovery:
    def test_find_standalone_buttress_toml(self, tmp_path: Path) -> None:
        cfg = tmp_path / "buttress.toml"
        cfg.write_text("source_roots = ['src']\n", encoding="utf-8")

        found = find_config_file(tmp_path)
        assert found == cfg

    def test_find_pyproject_toml(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text("[tool.buttress]\nsource_roots = ['src']\n", encoding="utf-8")

        found = find_config_file(tmp_path)
        assert found == pyproject

    def test_find_explicit_config(self, tmp_path: Path) -> None:
        custom = tmp_path / "custom.toml"
        custom.write_text("source_roots = ['lib']\n", encoding="utf-8")

        found = find_config_file(tmp_path, explicit_path=custom)
        assert found == custom

    def test_explicit_config_missing_raises_error(self, tmp_path: Path) -> None:
        non_existent = tmp_path / "does_not_exist.toml"
        with pytest.raises(MissingConfigurationError):
            find_config_file(tmp_path, explicit_path=non_existent)

    def test_discover_source_roots_src_layout(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        src.mkdir()
        pkg = src / "myapp"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")

        roots = discover_source_roots(tmp_path)
        assert roots == [src]
        packages = discover_project_packages(roots)
        assert packages == ["myapp"]

    def test_discover_source_roots_flat_layout(self, tmp_path: Path) -> None:
        pkg = tmp_path / "myflatpkg"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")

        roots = discover_source_roots(tmp_path)
        assert roots == [tmp_path]
        packages = discover_project_packages(roots)
        assert packages == ["myflatpkg"]


class TestConfigurationLoader:
    def test_load_standalone_buttress_toml(self, tmp_path: Path) -> None:
        cfg_file = tmp_path / "buttress.toml"
        cfg_file.write_text(
            """
source_roots = ["src"]
project_packages = ["app"]

[[contracts]]
name = "App Layers"
type = "layers"
layers = ["api", "domain", "db"]
""",
            encoding="utf-8",
        )

        config = load_config(cfg_file)
        assert config.source_roots == ["src"]
        assert config.project_packages == ["app"]
        assert len(config.contracts) == 1
        assert config.contracts[0]["name"] == "App Layers"

    def test_load_pyproject_toml(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            """
[tool.buttress]
source_roots = ["src"]

[[tool.buttress.modules]]
path = "app.domain"
depends_on = ["app.utils"]
""",
            encoding="utf-8",
        )

        config = load_config(pyproject)
        assert config.source_roots == ["src"]
        assert len(config.modules) == 1
        assert config.modules[0].path == "app.domain"
        assert config.modules[0].depends_on == ["app.utils"]

    def test_load_with_includes(self, tmp_path: Path) -> None:
        extra_file = tmp_path / "extra_contracts.toml"
        extra_file.write_text(
            """
[[contracts]]
name = "Extra Rule"
type = "forbidden"
source_modules = ["a"]
forbidden_modules = ["b"]
""",
            encoding="utf-8",
        )

        main_file = tmp_path / "buttress.toml"
        main_file.write_text(
            f"""
includes = ["{extra_file.name}"]

[[contracts]]
name = "Main Rule"
type = "forbidden"
source_modules = ["c"]
forbidden_modules = ["d"]
""",
            encoding="utf-8",
        )

        config = load_config(main_file)
        assert len(config.contracts) == 2
        names = {c["name"] for c in config.contracts}
        assert names == {"Extra Rule", "Main Rule"}

    def test_load_with_nested_and_parent_includes_inside_project_root(self, tmp_path: Path) -> None:
        shared = tmp_path / "shared.toml"
        shared.write_text('strict = true\n', encoding="utf-8")

        cfg_dir = tmp_path / "configs"
        cfg_dir.mkdir()
        sub_dir = cfg_dir / "nested"
        sub_dir.mkdir()
        leaf = sub_dir / "leaf.toml"
        leaf.write_text(
            """
[[contracts]]
name = "Leaf Rule"
type = "forbidden"
source_modules = ["a"]
forbidden_modules = ["b"]
""",
            encoding="utf-8",
        )
        main_file = cfg_dir / "buttress.toml"
        main_file.write_text(
            'includes = ["../shared.toml", "nested/leaf.toml"]\n',
            encoding="utf-8",
        )

        config = load_config(main_file, project_root=tmp_path)
        assert config.strict is True
        assert [c["name"] for c in config.contracts] == ["Leaf Rule"]

    def test_load_rejects_relative_parent_traversal_include(self, tmp_path: Path) -> None:
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        outside = tmp_path / "outside.toml"
        outside.write_text("strict = false\n", encoding="utf-8")

        main_file = project_dir / "buttress.toml"
        main_file.write_text('includes = ["../outside.toml"]\nstrict = true\n', encoding="utf-8")

        with pytest.raises(ConfigurationError, match="must stay within"):
            load_config(main_file)

        with pytest.raises(ConfigurationError, match="must stay within"):
            load_config(main_file, project_root=project_dir)

    def test_load_rejects_absolute_external_include(self, tmp_path: Path) -> None:
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        outside = tmp_path / "outside.toml"
        outside.write_text("strict = false\n", encoding="utf-8")

        main_file = project_dir / "buttress.toml"
        main_file.write_text(
            f"includes = [{json.dumps(str(outside.resolve()))}]\n",
            encoding="utf-8",
        )

        with pytest.raises(ConfigurationError, match="must stay within"):
            load_config(main_file, project_root=project_dir)

    def test_load_rejects_missing_external_include_without_existence_leak(self, tmp_path: Path) -> None:
        project_dir = tmp_path / "project"
        project_dir.mkdir()

        main_file = project_dir / "buttress.toml"
        main_file.write_text('includes = ["../does_not_exist.toml"]\n', encoding="utf-8")

        with pytest.raises(ConfigurationError, match="must stay within"):
            load_config(main_file, project_root=project_dir)

    def test_load_rejects_transitive_include_traversal(self, tmp_path: Path) -> None:
        project_dir = tmp_path / "project"
        cfg_dir = project_dir / "configs"
        cfg_dir.mkdir(parents=True)
        outside = tmp_path / "outside.toml"
        outside.write_text("strict = false\n", encoding="utf-8")

        nested = cfg_dir / "nested.toml"
        nested.write_text('includes = ["../../outside.toml"]\n', encoding="utf-8")

        main_file = project_dir / "buttress.toml"
        main_file.write_text('includes = ["configs/nested.toml"]\n', encoding="utf-8")

        with pytest.raises(ConfigurationError, match="must stay within"):
            load_config(main_file, project_root=project_dir)

    def test_load_rejects_symlink_include_escaping_root(self, tmp_path: Path) -> None:
        project_dir = tmp_path / "project"
        project_dir.mkdir()
        outside = tmp_path / "outside.toml"
        outside.write_text("strict = false\n", encoding="utf-8")

        link = project_dir / "escape.toml"
        try:
            link.symlink_to(outside)
        except OSError as exc:
            pytest.skip(f"Symlinks unavailable in this environment: {exc}")

        main_file = project_dir / "buttress.toml"
        main_file.write_text('includes = ["escape.toml"]\n', encoding="utf-8")

        with pytest.raises(ConfigurationError, match="must stay within"):
            load_config(main_file, project_root=project_dir)

    def test_load_circular_include_still_rejected(self, tmp_path: Path) -> None:
        a_file = tmp_path / "a.toml"
        b_file = tmp_path / "b.toml"
        a_file.write_text('includes = ["b.toml"]\n', encoding="utf-8")
        b_file.write_text('includes = ["a.toml"]\n', encoding="utf-8")

        with pytest.raises(ConfigurationError, match="Circular configuration include"):
            load_config(a_file, project_root=tmp_path)

    def test_load_with_profile(self, tmp_path: Path) -> None:
        cfg_file = tmp_path / "buttress.toml"
        cfg_file.write_text(
            """
strict = false

[profiles.ci]
strict = true
treat_warnings_as_errors = true
""",
            encoding="utf-8",
        )

        config_dev = load_config(cfg_file)
        assert not config_dev.strict
        assert not config_dev.treat_warnings_as_errors

        config_ci = load_config(cfg_file, profile="ci")
        assert config_ci.strict
        assert config_ci.treat_warnings_as_errors


class TestSemanticValidation:
    def test_duplicate_contract_names_rejected(self) -> None:
        config = ButtressConfig(
            contracts=[
                {"name": "RuleA", "type": "independence", "modules": ["x", "y"]},
                {"name": "RuleA", "type": "independence", "modules": ["a", "b"]},
            ]
        )
        with pytest.raises(ConflictingConfigurationError, match="Duplicate contract name"):
            validate_configuration_semantics(config)

    def test_unknown_contract_type_rejected(self) -> None:
        config = ButtressConfig(
            contracts=[
                {"name": "Mystery", "type": "non_existent_type"},
            ]
        )
        with pytest.raises(UnknownContractTypeError):
            validate_configuration_semantics(config)

    def test_layers_contract_minimum_count(self) -> None:
        config = ButtressConfig(
            contracts=[
                {"name": "OneLayer", "type": "layers", "layers": ["single_layer"]},
            ]
        )
        with pytest.raises(ConflictingConfigurationError, match="at least 2 layers"):
            validate_configuration_semantics(config)

    def test_duplicate_layer_names_rejected(self) -> None:
        config = ButtressConfig(
            contracts=[
                {"name": "DupLayers", "type": "layers", "layers": ["api", "domain", "api"]},
            ]
        )
        with pytest.raises(ConflictingConfigurationError, match="duplicate layer names"):
            validate_configuration_semantics(config)

    def test_conflicting_module_depends_and_cannot_depend(self) -> None:
        from buttress.configuration.models import ModuleConfig

        config = ButtressConfig(
            modules=[
                ModuleConfig(
                    path="app.domain",
                    depends_on=["app.infra"],
                    cannot_depend_on=["app.infra"],
                )
            ]
        )
        with pytest.raises(ConflictingConfigurationError, match="conflicting declarations"):
            validate_configuration_semantics(config)


    def test_custom_contract_semantic_validation_valid(self) -> None:
        config = ButtressConfig(
            contracts=[
                {
                    "name": "CustomRule",
                    "type": "custom",
                    "capability": "forbidden_dependencies",
                    "source_modules": ["app.web"],
                    "forbidden_modules": ["app.db"],
                }
            ]
        )
        # Should not raise
        validate_configuration_semantics(config)

    def test_custom_contract_semantic_validation_unknown_capability(self) -> None:
        config = ButtressConfig(
            contracts=[
                {
                    "name": "InvalidRule",
                    "type": "custom",
                    "capability": "non_existent_capability",
                }
            ]
        )
        with pytest.raises(ConflictingConfigurationError, match="unknown capability"):
            validate_configuration_semantics(config)

    def test_custom_contract_semantic_validation_missing_fields(self) -> None:
        config = ButtressConfig(
            contracts=[
                {
                    "name": "IncompleteRule",
                    "type": "custom",
                    "capability": "forbidden_dependencies",
                    "source_modules": ["app.web"],
                    # missing forbidden_modules/forbidden_pattern
                }
            ]
        )
        with pytest.raises(ConflictingConfigurationError, match="requires source pattern/modules and forbidden"):
            validate_configuration_semantics(config)

    def test_contracts_table_array_normalization(self) -> None:
        # Test dict structure parsing from [[contracts.forbidden]] or [[contracts.custom]]
        config = ButtressConfig(
            contracts={  # type: ignore[arg-type]
                "forbidden": [
                    {"name": "NoLegacy", "source_modules": ["app.api"], "forbidden_modules": ["app.legacy"]}
                ],
                "layers": [
                    {"name": "LayersRule", "layers": ["ui", "service", "repo"]}
                ],
            }
        )
        assert isinstance(config.contracts, list)
        assert len(config.contracts) == 2
        assert config.contracts[0]["name"] == "NoLegacy"
        assert config.contracts[0]["type"] == "forbidden"
        assert config.contracts[1]["name"] == "LayersRule"
        assert config.contracts[1]["type"] == "layers"


class TestContractNormalization:
    """Tests for strict validation of grouped dictionary-style contract configurations."""

    def test_valid_grouped_list_automatically_assigns_type(self) -> None:
        config = ButtressConfig(
            contracts={  # type: ignore[arg-type]
                "layers": [
                    {"name": "LayersRule", "layers": ["api", "service", "db"]}
                ]
            }
        )
        assert isinstance(config.contracts, list)
        assert len(config.contracts) == 1
        assert config.contracts[0]["name"] == "LayersRule"
        assert config.contracts[0]["type"] == "layers"

    def test_invalid_non_dict_list_entry_rejected(self) -> None:
        with pytest.raises(ValidationError, match="entry at index 0"):
            ButtressConfig(
                contracts={  # type: ignore[arg-type]
                    "layers": ["invalid_entry"]
                }
            )

    def test_invalid_integer_group_value_rejected(self) -> None:
        with pytest.raises(ValidationError, match="Contract group 'forbidden'"):
            ButtressConfig(
                contracts={  # type: ignore[arg-type]
                    "forbidden": 123
                }
            )

    def test_invalid_string_group_value_rejected(self) -> None:
        with pytest.raises(ValidationError, match="Contract group 'layers'"):
            ButtressConfig(
                contracts={  # type: ignore[arg-type]
                    "layers": "not_a_table"
                }
            )

    def test_invalid_boolean_group_value_rejected(self) -> None:
        with pytest.raises(ValidationError, match="Contract group 'independence'"):
            ButtressConfig(
                contracts={  # type: ignore[arg-type]
                    "independence": True
                }
            )

    def test_invalid_none_group_value_rejected(self) -> None:
        with pytest.raises(ValidationError, match="Contract group 'acyclic_siblings'"):
            ButtressConfig(
                contracts={  # type: ignore[arg-type]
                    "acyclic_siblings": None
                }
            )

    def test_mixed_valid_and_invalid_entries_rejected(self) -> None:
        with pytest.raises(ValidationError, match="entry at index 1"):
            ButtressConfig(
                contracts={  # type: ignore[arg-type]
                    "layers": [
                        {"name": "ValidRule", "layers": ["api", "db"]},
                        "invalid_entry",
                    ]
                }
            )

    def test_valid_grouped_single_dictionary_normalization(self) -> None:
        config = ButtressConfig(
            contracts={  # type: ignore[arg-type]
                "forbidden": {
                    "name": "NoLegacy",
                    "source_modules": ["app.api"],
                    "forbidden_modules": ["app.legacy"],
                }
            }
        )
        assert isinstance(config.contracts, list)
        assert len(config.contracts) == 1
        assert config.contracts[0]["name"] == "NoLegacy"
        assert config.contracts[0]["type"] == "forbidden"

    def test_existing_list_style_configuration_unaffected(self) -> None:
        config = ButtressConfig(
            contracts=[
                {"name": "RuleA", "type": "forbidden", "source_modules": ["a"], "forbidden_modules": ["b"]},
                {"name": "RuleB", "type": "independence", "modules": ["x", "y"]},
            ]
        )
        assert len(config.contracts) == 2
        assert config.contracts[0]["type"] == "forbidden"
        assert config.contracts[1]["type"] == "independence"

    def test_explicit_contract_type_not_overwritten(self) -> None:
        config = ButtressConfig(
            contracts={  # type: ignore[arg-type]
                "layers": [
                    {"name": "LayersRule", "type": "custom", "layers": ["api", "db"]}
                ]
            }
        )
        assert config.contracts[0]["type"] == "custom"

    def test_load_config_converts_validation_error_to_configuration_error(
        self, tmp_path: Path
    ) -> None:
        cfg_file = tmp_path / "buttress.toml"
        cfg_file.write_text(
            """
[contracts]
forbidden = 123
""",
            encoding="utf-8",
        )
        with pytest.raises(ConfigurationError, match="Validation error"):
            load_config(cfg_file)


class TestJsonSchemaAndPrecedence:
    def test_generate_json_schema(self) -> None:
        schema = generate_json_schema()
        assert "$defs" in schema or "properties" in schema
        assert "source_roots" in schema["properties"]
        assert "contracts" in schema["properties"]

    def test_export_json_schema(self, tmp_path: Path) -> None:
        out = tmp_path / "schema.json"
        export_json_schema(out)
        assert out.is_file()
        content = json.loads(out.read_text(encoding="utf-8"))
        assert "title" in content or "properties" in content

    def test_resolve_project_configuration(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        src.mkdir()
        pkg = src / "demo"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")

        ctx = ApplicationContext(project_root=tmp_path)
        config, path = resolve_project_configuration(ctx)
        assert config.source_roots == ["src"]
        assert config.project_packages == ["demo"]



def test_patch_toml_dict_value_keeps_following_keys_in_scope() -> None:
    import sys

    if sys.version_info >= (3, 11):
        import tomllib
    else:
        import tomli as tomllib

    from buttress.configuration.writer import patch_toml_keys_preserving_comments

    # Standalone buttress.toml: existing scalar replaced with dict, trailing keys stay at root
    original = "key = 1\nother = 2\n"
    patched = patch_toml_keys_preserving_comments(original, {"key": {"a": 1}})
    assert tomllib.loads(patched) == {"key": {"a": 1}, "other": 2}
    assert "[key]" not in patched
    assert "other = 2" in patched

    # Standalone buttress.toml: baseline dict update with inline comment preserved
    buttress_toml = '# top comment\nbaseline = { path = "a.json" }  # keep note\nstrict = true\n'
    patched_b = patch_toml_keys_preserving_comments(
        buttress_toml,
        {"baseline": {"path": "b.json"}},
    )
    assert tomllib.loads(patched_b) == {"baseline": {"path": "b.json"}, "strict": True}
    assert "# top comment" in patched_b
    assert "# keep note" in patched_b
    assert "[baseline]" not in patched_b

    # pyproject.toml: keeps patched dict and following keys inside [tool.buttress]
    pyproject_toml = (
        '[project]\nname = "demo"\n\n'
        '[tool.buttress]\nbaseline = { path = "a.json" }\nstrict = true\n'
    )
    patched_p = patch_toml_keys_preserving_comments(
        pyproject_toml,
        {"baseline": {"path": "b.json"}},
        is_pyproject=True,
    )
    parsed_p = tomllib.loads(patched_p)
    assert parsed_p == {
        "project": {"name": "demo"},
        "tool": {"buttress": {"baseline": {"path": "b.json"}, "strict": True}},
    }
    assert "[baseline]" not in patched_p


def test_patch_toml_dict_value_handles_empty_nested_and_special_values() -> None:
    import datetime
    import sys

    if sys.version_info >= (3, 11):
        import tomllib
    else:
        import tomli as tomllib

    from buttress.configuration.writer import patch_toml_keys_preserving_comments

    complex_val = {
        "nested": {"b": 2, "c": [1, 2, 3]},
        "long": "x" * 120,
        "text": 'line1\nline2 "quoted" a=b',
        "dotted.key": True,
        "when": datetime.date(2026, 12, 27),
        "arr": [{"p": 1, "q": "z" * 80}],
        "empty_inner": {},
    }
    original = "existing = 1\nstrict = false\n"
    patched = patch_toml_keys_preserving_comments(
        original,
        {"existing": {}, "meta": complex_val},
    )
    assert tomllib.loads(patched) == {
        "existing": {},
        "strict": False,
        "meta": complex_val,
    }
    assert "[existing]" not in patched
    assert "[meta]" not in patched


def test_patch_toml_ignores_table_headers_inside_multiline_strings() -> None:
    import sys

    if sys.version_info >= (3, 11):
        import tomllib
    else:
        import tomli as tomllib

    from buttress.configuration.writer import patch_toml_keys_preserving_comments

    for delimiter in ('"""', "'''"):
        original = f"notes = {delimiter}\n[tool.buttress]\n{delimiter}\nstrict = true\n"
        patched = patch_toml_keys_preserving_comments(original, {"strict": False})
        assert tomllib.loads(patched) == {
            "notes": "[tool.buttress]\n",
            "strict": False,
        }

    pyproject = (
        '[project]\nname = "demo"\n'
        'notes = """\n[tool.buttress]\n"""\n\n'
        "[tool.buttress]\nstrict = true\n"
    )
    patched_pyproject = patch_toml_keys_preserving_comments(
        pyproject,
        {"strict": False},
        is_pyproject=True,
    )
    assert tomllib.loads(patched_pyproject) == {
        "project": {"name": "demo", "notes": "[tool.buttress]\n"},
        "tool": {"buttress": {"strict": False}},
    }


def test_patch_toml_preserves_keys_after_triple_quoted_array_items() -> None:
    import sys

    if sys.version_info >= (3, 11):
        import tomllib
    else:
        import tomli as tomllib

    from buttress.configuration.writer import patch_toml_keys_preserving_comments

    for delimiter in ('"""', "'''"):
        for array_line in (
            f"items = [\n    {delimiter}a\nb{delimiter}]\n",
            f"items = [{delimiter}a\nb{delimiter}]\n",
        ):
            original = array_line + "strict = true\nother = 1\n"
            patched = patch_toml_keys_preserving_comments(original, {"items": ["x"]})
            assert tomllib.loads(patched) == {
                "items": ["x"],
                "strict": True,
                "other": 1,
            }


def test_patch_toml_handles_nested_arrays_without_corruption() -> None:
    import sys

    if sys.version_info >= (3, 11):
        import tomllib
    else:
        import tomli as tomllib

    from buttress.configuration.writer import patch_toml_keys_preserving_comments

    original = 'exclude_patterns = [\n["a"]\n]\nstrict = true\n'
    patched_strict = patch_toml_keys_preserving_comments(original, {"strict": False})
    assert tomllib.loads(patched_strict) == {
        "exclude_patterns": [["a"]],
        "strict": False,
    }
    assert '["a"]' in patched_strict

    patched_array = patch_toml_keys_preserving_comments(
        original,
        {"exclude_patterns": [["b"]]},
    )
    assert tomllib.loads(patched_array) == {
        "exclude_patterns": [["b"]],
        "strict": True,
    }


def test_patch_toml_skips_untouched_multiline_values_with_matching_key_lines() -> None:
    import sys

    if sys.version_info >= (3, 11):
        import tomllib
    else:
        import tomli as tomllib

    from buttress.configuration.writer import patch_toml_keys_preserving_comments

    for delimiter in ('"""', "'''"):
        original = f'note = {delimiter}\nstrict = true\n{delimiter}\nstrict = true\n'
        patched = patch_toml_keys_preserving_comments(original, {"strict": False})
        assert tomllib.loads(patched) == {
            "note": "strict = true\n",
            "strict": False,
        }

    nested_array = (
        "items = [\n"
        '    """\n'
        "strict = true\n"
        '""",\n'
        "]\n"
        "strict = true\n"
    )
    patched_array = patch_toml_keys_preserving_comments(nested_array, {"strict": False})
    assert tomllib.loads(patched_array) == {
        "items": ["strict = true\n"],
        "strict": False,
    }

    dotted_and_quoted = (
        'meta.note = """\n'
        "strict = true\n"
        '"""\n'
        '"quoted" = \'\'\'\n'
        "strict = true\n"
        "'''\n"
        "strict = true\n"
    )
    patched_dotted = patch_toml_keys_preserving_comments(dotted_and_quoted, {"strict": False})
    assert tomllib.loads(patched_dotted) == {
        "meta": {"note": "strict = true\n"},
        "quoted": "strict = true\n",
        "strict": False,
    }


def test_patch_toml_matches_whitespace_padded_table_headers() -> None:
    import sys

    if sys.version_info >= (3, 11):
        import tomllib
    else:
        import tomli as tomllib

    from buttress.configuration.writer import patch_toml_keys_preserving_comments

    for header in ("[ tool.buttress ]", "[ tool . buttress ]"):
        original = f"{header}\nstrict = true\n"
        patched = patch_toml_keys_preserving_comments(
            original,
            {"strict": False},
            is_pyproject=True,
        )
        assert tomllib.loads(patched) == {"tool": {"buttress": {"strict": False}}}
        assert patched.count("buttress") == 1

    original = "[ buttress ]\nstrict = true\n"
    patched = patch_toml_keys_preserving_comments(original, {"strict": False})
    assert tomllib.loads(patched) == {"buttress": {"strict": False}}
    assert patched.count("buttress") == 1

    unrelated = "[tool . butt . ress]\nstrict = true\n"
    patched_unrelated = patch_toml_keys_preserving_comments(
        unrelated,
        {"strict": False},
        is_pyproject=True,
    )
    assert tomllib.loads(patched_unrelated) == {
        "tool": {
            "butt": {"ress": {"strict": True}},
            "buttress": {"strict": False},
        },
    }
@pytest.mark.parametrize(
    ("explicit", "configured", "expected"),
    [(False, True, False), (True, False, True), (None, True, True), (None, False, False)],
)
def test_context_strict_precedence(
    tmp_path: Path, explicit: bool | None, configured: bool, expected: bool
) -> None:
    (tmp_path / "buttress.toml").write_text(f"strict = {str(configured).lower()}\n", encoding="utf-8")
    context = ApplicationContext(project_root=tmp_path, strict=explicit)
    config, _ = resolve_project_configuration(context)
    assert context.strict is expected
    assert config.strict is configured
