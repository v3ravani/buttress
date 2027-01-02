"""Unit tests for custom contract plugin discovery and local class loader (Milestone M4)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from buttress.contracts.registry import ContractRegistry
from buttress.domain.exceptions import PluginLoadError, SecurityTraversalError
from buttress.plugins.loader import PluginLoader


def test_load_valid_file_contract(tmp_path: Path) -> None:
    """Test loading a valid contract class from a python file."""
    plugin_file = tmp_path / "custom_contract.py"
    plugin_file.write_text(
        """from buttress.contracts.base import ContractBase, ContractResult

class NamingRuleContract(ContractBase):
    contract_type = "naming_rule"
    description = "Enforces naming rules on modules"
    required_fields = ("prefix",)

    def __init__(self, name: str, prefix: str = "app_", **kwargs):
        super().__init__(name, **kwargs)
        self.prefix = prefix

    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)
""",
        encoding="utf-8",
    )

    registry = ContractRegistry(discover_entrypoints=False)
    loader = PluginLoader(registry=registry, project_root=tmp_path)

    classes = loader.load_file("custom_contract.py")
    assert len(classes) == 1
    assert classes[0].__name__ == "NamingRuleContract"

    assert registry.is_registered("naming_rule")
    meta = registry.get_metadata("naming_rule")
    assert meta is not None
    assert meta.description == "Enforces naming rules on modules"
    assert meta.required_fields == ("prefix",)
    assert not meta.is_builtin


def test_load_file_with_explicit_class_name(tmp_path: Path) -> None:
    """Test loading a specific class using target_class or path:Class syntax."""
    plugin_file = tmp_path / "multi_contracts.py"
    plugin_file.write_text(
        """from buttress.contracts.base import ContractBase

class FirstContract(ContractBase):
    contract_type = "first_rule"
    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)

class SecondContract(ContractBase):
    contract_type = "second_rule"
    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)
""",
        encoding="utf-8",
    )

    registry = ContractRegistry(discover_entrypoints=False)
    loader = PluginLoader(registry=registry, project_root=tmp_path)

    # Load only SecondContract via load_target("multi_contracts.py:SecondContract")
    classes = loader.load_target("multi_contracts.py:SecondContract")
    assert len(classes) == 1
    assert classes[0].__name__ == "SecondContract"
    assert registry.is_registered("second_rule")
    assert not registry.is_registered("first_rule")


def test_load_file_with_register_contracts_hook(tmp_path: Path) -> None:
    """Test loading a file that declares a register_contracts hook function."""
    plugin_file = tmp_path / "hook_plugin.py"
    plugin_file.write_text(
        """from buttress.contracts.base import ContractBase

class HookedContract(ContractBase):
    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)

def register_contracts(registry):
    registry.register("hooked_rule", HookedContract, description="Registered via hook")
""",
        encoding="utf-8",
    )

    registry = ContractRegistry(discover_entrypoints=False)
    loader = PluginLoader(registry=registry, project_root=tmp_path)

    loader.load_file("hook_plugin.py")
    assert registry.is_registered("hooked_rule")
    meta = registry.get_metadata("hooked_rule")
    assert meta is not None
    assert meta.description == "Registered via hook"


def test_path_traversal_prevention(tmp_path: Path) -> None:
    """Test that attempting to load a plugin outside the project root raises SecurityTraversalError."""
    inside_dir = tmp_path / "project"
    inside_dir.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    outside_file = outside_dir / "malicious.py"
    outside_file.write_text("class Evil: pass\n", encoding="utf-8")

    loader = PluginLoader(project_root=inside_dir, allow_external_paths=False)

    with pytest.raises(SecurityTraversalError, match="outside project root"):
        loader.load_file("../outside/malicious.py")


def test_nonexistent_file_raises_plugin_load_error(tmp_path: Path) -> None:
    """Test that loading a non-existent file raises PluginLoadError."""
    loader = PluginLoader(project_root=tmp_path)
    with pytest.raises(PluginLoadError, match="does not exist"):
        loader.load_file("missing_plugin.py")


def test_non_python_extension_raises_plugin_load_error(tmp_path: Path) -> None:
    """Test that loading a non-.py file raises PluginLoadError."""
    txt_file = tmp_path / "rules.txt"
    txt_file.write_text("not python", encoding="utf-8")

    loader = PluginLoader(project_root=tmp_path)
    with pytest.raises(PluginLoadError, match="must have a '.py' extension"):
        loader.load_file("rules.txt")


def test_syntax_error_in_plugin_raises_plugin_load_error(tmp_path: Path) -> None:
    """Test that syntax errors in plugin files raise PluginLoadError with context."""
    bad_file = tmp_path / "broken.py"
    bad_file.write_text("def broken_syntax(:\n", encoding="utf-8")

    loader = PluginLoader(project_root=tmp_path)
    with pytest.raises(PluginLoadError, match="Error executing plugin file"):
        loader.load_file("broken.py")


def test_not_subclass_of_base_contract_raises(tmp_path: Path) -> None:
    """Test that classes not subclassing BaseContract are rejected."""
    bad_file = tmp_path / "not_a_contract.py"
    bad_file.write_text(
        """class PlainObject:
    pass
""",
        encoding="utf-8",
    )

    loader = PluginLoader(project_root=tmp_path)
    with pytest.raises(PluginLoadError, match="No valid concrete BaseContract subclasses"):
        loader.load_file("not_a_contract.py")


def test_abstract_class_raises(tmp_path: Path) -> None:
    """Test that abstract contracts without evaluate cannot be loaded directly."""
    abstract_file = tmp_path / "abstract_plugin.py"
    abstract_file.write_text(
        """from buttress.contracts.base import BaseContract

class IncompleteContract(BaseContract):
    contract_type = "incomplete"
""",
        encoding="utf-8",
    )

    loader = PluginLoader(project_root=tmp_path)
    with pytest.raises(PluginLoadError, match="is abstract"):
        loader.load_file("abstract_plugin.py", target_class="IncompleteContract")


def test_load_all_multiple_targets(tmp_path: Path) -> None:
    """Test loading multiple contract plugins in batch."""
    p1 = tmp_path / "rule_one.py"
    p1.write_text(
        """from buttress.contracts.base import ContractBase
class RuleOne(ContractBase):
    contract_type = "rule_one"
    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)
""",
        encoding="utf-8",
    )

    p2 = tmp_path / "rule_two.py"
    p2.write_text(
        """from buttress.contracts.base import ContractBase
class RuleTwo(ContractBase):
    contract_type = "rule_two"
    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)
""",
        encoding="utf-8",
    )

    registry = ContractRegistry(discover_entrypoints=False)
    loader = PluginLoader(registry=registry, project_root=tmp_path)

    loaded_types = loader.load_all(["rule_one.py", "rule_two.py"])
    assert loaded_types == ["rule_one", "rule_two"]
    assert registry.is_registered("rule_one")
    assert registry.is_registered("rule_two")


def _plugin_module_entries() -> set[str]:
    return {name for name in sys.modules if name.startswith("_buttress_plugin_")}


def test_failed_plugin_execution_removes_sys_modules_entry(tmp_path: Path) -> None:
    """A plugin that raises during exec_module must not leave a module in sys.modules."""
    plugin_file = tmp_path / "broken_plugin.py"
    plugin_file.write_text("raise RuntimeError('boom')\n", encoding="utf-8")

    loader = PluginLoader(project_root=tmp_path)
    before = _plugin_module_entries()

    with pytest.raises(PluginLoadError, match="Error executing plugin file"):
        loader.load_file("broken_plugin.py")

    after = _plugin_module_entries()
    assert before == after, f"sys.modules leaked entries: {after - before}"


def test_successful_plugin_execution_not_affected(tmp_path: Path) -> None:
    """Successfully loaded plugins remain registered and do not leave stale entries."""
    plugin_file = tmp_path / "good_plugin.py"
    plugin_file.write_text(
        """from buttress.contracts.base import ContractBase

class GoodContract(ContractBase):
    contract_type = "good_rule"
    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)
""",
        encoding="utf-8",
    )

    registry = ContractRegistry(discover_entrypoints=False)
    loader = PluginLoader(registry=registry, project_root=tmp_path)

    classes = loader.load_file("good_plugin.py")
    assert len(classes) == 1
    assert classes[0].__name__ == "GoodContract"
    assert registry.is_registered("good_rule")


def test_repeated_failed_plugin_loading_does_not_accumulate_entries(
    tmp_path: Path,
) -> None:
    """Loading the same broken plugin multiple times must not accumulate sys.modules entries."""
    plugin_file = tmp_path / "broken_plugin.py"
    plugin_file.write_text("raise RuntimeError('boom')\n", encoding="utf-8")

    loader = PluginLoader(project_root=tmp_path)
    before = _plugin_module_entries()
    for _ in range(3):
        with pytest.raises(PluginLoadError, match="Error executing plugin file"):
            loader.load_file("broken_plugin.py")

    leaked = _plugin_module_entries() - before
    assert not leaked, f"sys.modules entries accumulated: {leaked}"


def test_failed_plugin_execution_preserves_original_exception(tmp_path: Path) -> None:
    """Cleanup must not replace or swallow the original plugin execution error."""
    plugin_file = tmp_path / "broken_plugin.py"
    plugin_file.write_text("raise RuntimeError('boom')\n", encoding="utf-8")

    loader = PluginLoader(project_root=tmp_path)
    with pytest.raises(PluginLoadError, match="Error executing plugin file") as exc_info:
        loader.load_file("broken_plugin.py")

    assert isinstance(exc_info.value.__cause__, RuntimeError)
    assert str(exc_info.value.__cause__) == "boom"


def test_failed_plugin_base_exception_cleans_up_sys_modules(tmp_path: Path) -> None:
    """BaseException failures (such as SystemExit) must also clean up sys.modules."""
    plugin_file = tmp_path / "exit_plugin.py"
    plugin_file.write_text("raise SystemExit(2)\n", encoding="utf-8")

    loader = PluginLoader(project_root=tmp_path)
    before = _plugin_module_entries()
    with pytest.raises(SystemExit):
        loader.load_file("exit_plugin.py")

    after = _plugin_module_entries()
    assert before == after, f"sys.modules leaked entries: {after - before}"


def test_failed_plugin_reload_restores_previous_sys_modules_entry(tmp_path: Path) -> None:
    """Reloading an edited plugin that fails must preserve the prior module entry."""
    plugin_file = tmp_path / "reload_plugin.py"
    plugin_file.write_text(
        """from buttress.contracts.base import ContractBase

class ReloadContract(ContractBase):
    contract_type = "reload_rule"
    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)
""",
        encoding="utf-8",
    )

    registry = ContractRegistry(discover_entrypoints=False)
    loader = PluginLoader(registry=registry, project_root=tmp_path)
    loader.load_file("reload_plugin.py")
    module_name, original_module = next(
        (name, mod)
        for name, mod in sys.modules.items()
        if name.startswith("_buttress_plugin_reload_plugin_")
    )

    plugin_file.write_text("raise RuntimeError('broken reload')\n", encoding="utf-8")
    with pytest.raises(PluginLoadError, match="broken reload"):
        loader.load_file("reload_plugin.py")

    assert sys.modules.get(module_name) is original_module


def test_failed_plugin_extraction_removes_module_registrations(
    tmp_path: Path,
) -> None:
    """A rejected plugin must not remain in either module registry."""
    plugin_file = tmp_path / "rejected_plugin.py"
    plugin_file.write_text(
        "class PlainObject:\n    pass\n",
        encoding="utf-8",
    )

    loader = PluginLoader(project_root=tmp_path)
    source_key = str(plugin_file.resolve())
    before = _plugin_module_entries()

    with pytest.raises(
        PluginLoadError,
        match="No valid concrete BaseContract subclasses",
    ):
        loader.load_file("rejected_plugin.py")

    after = _plugin_module_entries()

    assert before == after
    assert source_key not in loader._loaded_modules


def test_load_target_propagates_fallback_plugin_load_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fallback must propagate its actual PluginLoadError."""
    module_name = f"fallback_target_{tmp_path.name.replace('-', '_')}"

    plugin_file = tmp_path / f"{module_name}.py"
    plugin_file.write_text(
        """from buttress.contracts.base import BaseContract

class IncompleteContract(BaseContract):
    contract_type = "incomplete"
""",
        encoding="utf-8",
    )

    monkeypatch.syspath_prepend(str(tmp_path))
    sys.modules.pop(module_name, None)

    loader = PluginLoader()

    try:
        with pytest.raises(PluginLoadError, match="is abstract"):
            loader.load_target(f"{module_name}.IncompleteContract")
    finally:
        sys.modules.pop(module_name, None)


def test_failed_plugin_reload_extraction_restores_previous_registrations(
    tmp_path: Path,
) -> None:
    """Reloading a valid plugin into an invalid one must restore prior module entries."""
    plugin_file = tmp_path / "reload_extract_plugin.py"
    plugin_file.write_text(
        """from buttress.contracts.base import ContractBase

class ReloadExtractContract(ContractBase):
    contract_type = "reload_extract_rule"
    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)
""",
        encoding="utf-8",
    )

    registry = ContractRegistry(discover_entrypoints=False)
    loader = PluginLoader(registry=registry, project_root=tmp_path)
    source_key = str(plugin_file.resolve())
    loader.load_file("reload_extract_plugin.py")

    module_name, original_module = next(
        (name, mod)
        for name, mod in sys.modules.items()
        if name.startswith("_buttress_plugin_reload_extract_plugin_")
    )
    assert loader._loaded_modules.get(source_key) is original_module

    plugin_file.write_text("class PlainObject:\n    pass\n", encoding="utf-8")
    with pytest.raises(PluginLoadError, match="No valid concrete BaseContract subclasses"):
        loader.load_file("reload_extract_plugin.py")

    assert sys.modules.get(module_name) is original_module
    assert loader._loaded_modules.get(source_key) is original_module


def test_load_target_preserves_submodule_failure_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real submodule that fails to load must keep its own error instead of falling back to the package."""
    pkg_name = f"plugin_pkg_{tmp_path.name.replace('-', '_')}"
    pkg_dir = tmp_path / pkg_name
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "broken_dep.py").write_text(
        "import nonexistent_dep_for_267\n",
        encoding="utf-8",
    )
    (pkg_dir / "no_contracts.py").write_text("MARKER = 1\n", encoding="utf-8")

    monkeypatch.syspath_prepend(str(tmp_path))
    loader = PluginLoader()
    try:
        with pytest.raises(PluginLoadError, match="nonexistent_dep_for_267"):
            loader.load_target(f"{pkg_name}.broken_dep")
        with pytest.raises(PluginLoadError, match="No valid concrete BaseContract subclasses"):
            loader.load_target(f"{pkg_name}.no_contracts")
    finally:
        for name in list(sys.modules):
            if name == pkg_name or name.startswith(f"{pkg_name}."):
                sys.modules.pop(name, None)


@pytest.mark.parametrize(
    "hook_name",
    ["register_remediation_rules", "register_remediations"],
)
def test_remediation_only_hook_plugin_loads_without_registry(
    tmp_path: Path,
    hook_name: str,
) -> None:
    """Remediation-only plugins pass validation when no registry is supplied.

    Configuration validation loads plugins without a remediation registry, so
    the hook must not be called there, but its presence alone is a valid
    plugin contribution and must not raise PluginLoadError.
    """
    plugin_file = tmp_path / f"{hook_name}_plugin.py"
    plugin_file.write_text(
        f"""def {hook_name}(registry):
    raise AssertionError("hook must not run without a remediation registry")
""",
        encoding="utf-8",
    )

    loader = PluginLoader(project_root=tmp_path)

    assert loader.load_file(plugin_file.name) == []


def test_empty_plugin_still_raises_without_registry(tmp_path: Path) -> None:
    """A plugin with no contracts, rules, or hooks is still rejected."""
    plugin_file = tmp_path / "empty_plugin.py"
    plugin_file.write_text('"""No plugin contributions."""\n', encoding="utf-8")

    loader = PluginLoader(project_root=tmp_path)

    with pytest.raises(PluginLoadError, match="No valid concrete BaseContract subclasses"):
        loader.load_file("empty_plugin.py")
