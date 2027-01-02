"""Unit tests for custom contract TOML configuration and semantic validation (Milestone M5)."""

from __future__ import annotations

from pathlib import Path

import pytest

from buttress.configuration.loader import load_config
from buttress.configuration.models import ButtressConfig
from buttress.domain.exceptions import (
    ConflictingConfigurationError,
    UnknownContractTypeError,
)


def test_config_model_supports_plugins_field() -> None:
    """Test ButtressConfig model accepts and parses the plugins field."""
    config = ButtressConfig(
        plugins=["plugins/naming_contract.py", "my_pkg.contracts"],
        contracts=[
            {"name": "test_rule", "type": "forbidden", "source_modules": ["a"], "forbidden_modules": ["b"]}
        ],
    )
    assert config.plugins == ["plugins/naming_contract.py", "my_pkg.contracts"]


def test_load_config_with_custom_plugin_and_contract(tmp_path: Path) -> None:
    """Test loading a buttress.toml that defines custom plugins and custom contracts."""
    # Write plugin file
    plugin_file = tmp_path / "custom_rule.py"
    plugin_file.write_text(
        """from buttress.contracts.base import ContractBase

class CustomRule(ContractBase):
    contract_type = "custom_rule"
    required_fields = ("max_threshold",)

    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)
""",
        encoding="utf-8",
    )

    # Write buttress.toml
    config_file = tmp_path / "buttress.toml"
    config_file.write_text(
        """plugins = ["custom_rule.py"]

[[contracts]]
name = "My Custom Architecture Rule"
type = "custom_rule"
max_threshold = 42
severity = "ERROR"
""",
        encoding="utf-8",
    )

    config = load_config(config_file, allow_plugins=True)
    assert config.plugins == ["custom_rule.py"]
    assert len(config.contracts) == 1
    assert config.contracts[0]["name"] == "My Custom Architecture Rule"
    assert config.contracts[0]["type"] == "custom_rule"
    assert config.contracts[0]["max_threshold"] == 42


def test_custom_contract_missing_required_field_raises(tmp_path: Path) -> None:
    """Test that a custom contract missing required fields raises ConflictingConfigurationError."""
    plugin_file = tmp_path / "custom_rule.py"
    plugin_file.write_text(
        """from buttress.contracts.base import ContractBase

class CustomRule(ContractBase):
    contract_type = "custom_rule"
    required_fields = ("max_threshold", "target_tier")

    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)
""",
        encoding="utf-8",
    )

    config_file = tmp_path / "buttress.toml"
    config_file.write_text(
        """plugins = ["custom_rule.py"]

[[contracts]]
name = "Incomplete Rule"
type = "custom_rule"
max_threshold = 10
# missing 'target_tier'
""",
        encoding="utf-8",
    )

    with pytest.raises(ConflictingConfigurationError, match="requires field 'target_tier'"):
        load_config(config_file, allow_plugins=True)


def test_unknown_custom_contract_type_raises_unknown_type(tmp_path: Path) -> None:
    """Test that an unregistered contract type without plugin declaration raises UnknownContractTypeError."""
    config_file = tmp_path / "buttress.toml"
    config_file.write_text(
        """[[contracts]]
name = "Unregistered Rule"
type = "nonexistent_rule"
""",
        encoding="utf-8",
    )

    with pytest.raises(UnknownContractTypeError, match="nonexistent_rule"):
        load_config(config_file)


def test_duplicate_custom_contract_names_rejected(tmp_path: Path) -> None:
    """Test that duplicate contract names raise ConflictingConfigurationError even with custom types."""
    plugin_file = tmp_path / "custom_rule.py"
    plugin_file.write_text(
        """from buttress.contracts.base import ContractBase

class CustomRule(ContractBase):
    contract_type = "custom_rule"
    def evaluate(self, graph, context=None):
        return self.create_result(passed=True)
""",
        encoding="utf-8",
    )

    config_file = tmp_path / "buttress.toml"
    config_file.write_text(
        """plugins = ["custom_rule.py"]

[[contracts]]
name = "Duplicate Rule"
type = "custom_rule"

[[contracts]]
name = "Duplicate Rule"
type = "forbidden"
source_modules = ["a"]
forbidden_modules = ["b"]
""",
        encoding="utf-8",
    )

    with pytest.raises(ConflictingConfigurationError, match="Duplicate contract name detected"):
        load_config(config_file, allow_plugins=True)
