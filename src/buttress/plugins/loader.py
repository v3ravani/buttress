"""Plugin loader for discovering and dynamically loading custom contracts.

Supports both file-based local contract scripts (with path traversal security checks)
and installed Python module specifications (dot-notation or entry-point notation).
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import inspect
import logging
import os
import sys
from pathlib import Path
from typing import Any, Optional, Sequence, Type

from buttress.contracts.base import BaseContract, ContractBase
from buttress.contracts.registry import ContractRegistry
from buttress.domain.exceptions import (
    ConfigurationError,
    PluginError,
    PluginLoadError,
    SecurityTraversalError,
)

logger = logging.getLogger(__name__)

TRUST_PLUGINS_ENV_VAR = "BUTTRESS_TRUST_PLUGINS"
_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes"})


def is_plugin_execution_allowed(allow_plugins: Optional[bool] = None) -> bool:
    """Return whether repository-defined plugin execution is explicitly trusted."""
    if allow_plugins is not None:
        return bool(allow_plugins)
    raw = os.environ.get(TRUST_PLUGINS_ENV_VAR, "")
    return raw.strip().lower() in _TRUTHY_ENV_VALUES


def require_plugin_trust(
    plugins: Sequence[str],
    *,
    allow_plugins: Optional[bool] = None,
    resource: Optional[str] = None,
) -> None:
    """Raise ConfigurationError if plugins are configured without explicit opt-in."""
    if not plugins or is_plugin_execution_allowed(allow_plugins):
        return
    plugin_list = ", ".join(str(p) for p in plugins)
    raise ConfigurationError(
        f"Repository configuration declares plugins ({plugin_list}), "
        "but executing repository-defined plugins is disabled by default.",
        error_code="CFG_PLUGINS_UNTRUSTED",
        resource=resource,
        details={"plugins": list(plugins)},
        remediation=(
            "Review the configured plugin files/modules and re-run with "
            f"'--allow-plugins', set {TRUST_PLUGINS_ENV_VAR}=1, or pass "
            "allow_plugins=True to the Python API."
        ),
    )


class PluginLoader:
    """Discovers, validates, and registers custom contract plugins from files and modules."""

    def __init__(
        self,
        registry: Optional[ContractRegistry] = None,
        project_root: Optional[Path | str] = None,
        allow_external_paths: bool = False,
        remediation_registry: Optional[Any] = None,
    ) -> None:
        self.registry = registry or ContractRegistry()
        self.project_root = Path(project_root).resolve() if project_root else None
        self.allow_external_paths = allow_external_paths
        self.remediation_registry = remediation_registry
        self._loaded_modules: dict[str, Any] = {}

    def _resolve_file_path(self, file_path: str | Path) -> Path:
        """Resolve a file path safely against project_root, enforcing traversal boundaries."""
        raw_path = Path(file_path)
        if raw_path.is_absolute():
            resolved = raw_path.resolve()
        elif self.project_root:
            resolved = (self.project_root / raw_path).resolve()
        else:
            resolved = raw_path.resolve()

        if self.project_root and not self.allow_external_paths:
            try:
                resolved.relative_to(self.project_root)
            except ValueError as exc:
                raise SecurityTraversalError(
                    path=str(file_path),
                    base_dir=str(self.project_root),
                    reason=f"Plugin file path '{file_path}' resolves outside project root '{self.project_root}'.",
                ) from exc

        if not resolved.exists():
            raise PluginLoadError(
                plugin_target=str(file_path),
                reason=f"Plugin file does not exist: '{resolved}'.",
            )
        if not resolved.is_file():
            raise PluginLoadError(
                plugin_target=str(file_path),
                reason=f"Plugin target '{resolved}' is a directory, expected a Python file.",
            )
        if resolved.suffix != ".py":
            raise PluginLoadError(
                plugin_target=str(file_path),
                reason=f"Plugin file '{resolved.name}' must have a '.py' extension.",
            )

        return resolved

    def _validate_contract_class(self, cls: Any, identifier: str) -> None:
        """Verify that cls is a concrete class implementing BaseContract."""
        if not inspect.isclass(cls):
            raise PluginLoadError(identifier, f"Target '{cls}' is not a class.")

        if not issubclass(cls, BaseContract):
            raise PluginLoadError(
                identifier,
                f"Class '{cls.__name__}' must inherit from buttress.contracts.base.BaseContract.",
            )

        if inspect.isabstract(cls):
            raise PluginLoadError(
                identifier,
                f"Class '{cls.__name__}' is abstract and cannot be directly registered as a contract evaluator.",
            )

    def _derive_contract_type(
        self,
        contract_cls: Type[BaseContract],
        explicit_name: Optional[str] = None,
    ) -> str:
        """Derive the canonical contract_type identifier for a contract class."""
        if explicit_name:
            return explicit_name.strip().lower()

        if "contract_type" in contract_cls.__dict__:
            c_type = contract_cls.__dict__["contract_type"]
            if c_type and isinstance(c_type, str):
                return c_type.strip().lower()

        c_type = getattr(contract_cls, "contract_type", None)
        if c_type and isinstance(c_type, str) and c_type.strip().lower() not in (
            "custom",
            "declarative",
        ):
            return c_type.strip().lower()

        name = contract_cls.__name__.lower()
        if name.endswith("contract"):
            name = name[:-8]
        return name

    def load_file(
        self,
        file_path: str | Path,
        target_class: Optional[str] = None,
    ) -> list[Type[BaseContract]]:
        """Load and register custom contract(s) from a Python source file.

        Args:
            file_path: Path to the .py file (relative to project_root or absolute).
            target_class: Optional specific class name to extract from the module.

        Returns:
            List of registered contract classes.
        """
        resolved_path = self._resolve_file_path(file_path)
        source_key = str(resolved_path)

        path_hash = hashlib.sha256(source_key.encode("utf-8")).hexdigest()[:12]
        module_name = f"_buttress_plugin_{resolved_path.stem}_{path_hash}"

        try:
            spec = importlib.util.spec_from_file_location(module_name, resolved_path)
            if spec is None or spec.loader is None:
                raise PluginLoadError(
                    source_key,
                    f"Failed to generate module specification for '{resolved_path}'.",
                )

            module = importlib.util.module_from_spec(spec)

            # Preserve existing registrations so a failed reload can restore them.
            previous_module = sys.modules.get(module_name)
            previous_loaded_module = self._loaded_modules.get(source_key)

            sys.modules[module_name] = module

            try:
                spec.loader.exec_module(module)

                # Extraction can also fail, so it must remain inside this cleanup block.
                self._loaded_modules[source_key] = module

                return self._extract_and_register(
                    module,
                    source=source_key,
                    target_class=target_class,
                )

            except BaseException:
                # Restore the previous module or remove the rejected module.
                if previous_module is not None:
                    sys.modules[module_name] = previous_module
                else:
                    sys.modules.pop(module_name, None)

                if previous_loaded_module is not None:
                    self._loaded_modules[source_key] = previous_loaded_module
                else:
                    self._loaded_modules.pop(source_key, None)

                raise

        except Exception as exc:
            if isinstance(exc, (PluginLoadError, SecurityTraversalError)):
                raise

            raise PluginLoadError(
                source_key,
                f"Error executing plugin file: {exc}",
            ) from exc

    def load_module(
        self,
        module_name: str,
        target_class: Optional[str] = None,
    ) -> list[Type[BaseContract]]:
        """Load and register custom contract(s) from an installed Python module.

        Args:
            module_name: Dotted Python module path.
            target_class: Optional specific class name to extract.

        Returns:
            List of registered contract classes.
        """
        try:
            module = importlib.import_module(module_name)
            self._loaded_modules[module_name] = module
        except Exception as exc:
            raise PluginLoadError(
                module_name,
                f"Could not import module '{module_name}': {exc}",
            ) from exc

        return self._extract_and_register(module, source=module_name, target_class=target_class)

    def _register_remediation_rule(self, rule_cls: Any, source: str) -> Any:
        """Instantiate, validate, and register a concrete BaseRemediationRule subclass."""
        assert self.remediation_registry is not None

        if inspect.isabstract(rule_cls):
            raise PluginLoadError(
                source,
                f"Class '{rule_cls.__name__}' is abstract and cannot be directly registered as a remediation rule.",
            )

        try:
            rule_inst = rule_cls()
            self.remediation_registry.register(rule_inst, allow_override=True)
            return rule_inst
        except Exception as exc:
            logger.warning(
                "Failed to instantiate or register remediation rule '%s' from '%s': %s",
                rule_cls.__name__,
                source,
                exc,
            )
            if isinstance(exc, PluginError):
                raise

            raise PluginLoadError(
                source,
                f"Failed to instantiate or register remediation rule '{rule_cls.__name__}': {exc}",
            ) from exc

    def _extract_and_register(
        self,
        module: Any,
        source: str,
        target_class: Optional[str] = None,
    ) -> list[Type[BaseContract]]:
        """Extract contract classes and remediation rules from a module, validate, and register them."""
        from buttress.remediation.rules.base import BaseRemediationRule
        from buttress.remediation.rules.custom import CustomRemediationRule

        if target_class:
            if not hasattr(module, target_class):
                raise PluginLoadError(
                    source,
                    f"Module '{source}' does not contain expected class '{target_class}'.",
                )

            cls = getattr(module, target_class)

            if inspect.isclass(cls) and issubclass(cls, BaseRemediationRule):
                if self.remediation_registry is not None:
                    self._register_remediation_rule(cls, f"{source}:{target_class}")
                return []

            self._validate_contract_class(cls, f"{source}:{target_class}")
            c_type = self._derive_contract_type(cls)
            self.registry.register(c_type, cls, source=source)
            return [cls]

        hook_executed = False
        has_remediation_hook = False
        discovered_contracts: list[Type[BaseContract]] = []

        if hasattr(module, "register_contracts") and callable(module.register_contracts):
            try:
                before_types = set(self.registry.list_types())
                module.register_contracts(self.registry)
                after_types = set(self.registry.list_types())
                new_types = after_types - before_types
                discovered_contracts.extend(
                    [self.registry.get_contract_class(t) for t in sorted(new_types)]
                )
                hook_executed = True
            except Exception as exc:
                if isinstance(exc, PluginError):
                    raise
                raise PluginLoadError(
                    source,
                    f"Contract registration hook failed: {exc}",
                ) from exc

        if hasattr(module, "register_remediation_rules") and callable(
            module.register_remediation_rules
        ):
            has_remediation_hook = True
            if self.remediation_registry is not None:
                try:
                    module.register_remediation_rules(self.remediation_registry)
                    hook_executed = True
                except Exception as exc:
                    if isinstance(exc, PluginError):
                        raise
                    raise PluginLoadError(
                        source,
                        f"Remediation registration hook failed: {exc}",
                    ) from exc

        elif hasattr(module, "register_remediations") and callable(module.register_remediations):
            has_remediation_hook = True
            if self.remediation_registry is not None:
                try:
                    module.register_remediations(self.remediation_registry)
                    hook_executed = True
                except Exception as exc:
                    if isinstance(exc, PluginError):
                        raise
                    raise PluginLoadError(
                        source,
                        f"Remediation registration hook failed: {exc}",
                    ) from exc

        if not (
            hasattr(module, "register_contracts") and callable(module.register_contracts)
        ):
            for _name, obj in inspect.getmembers(module):
                if (
                    inspect.isclass(obj)
                    and issubclass(obj, BaseContract)
                    and obj not in (BaseContract, ContractBase)
                    and not inspect.isabstract(obj)
                    and getattr(obj, "__module__", "") == module.__name__
                ):
                    c_type = self._derive_contract_type(obj)
                    if (
                        not self.registry.is_registered(c_type)
                        or self.registry.get_contract_class(c_type) != obj
                    ):
                        self.registry.register(c_type, obj, source=source)

                    if obj not in discovered_contracts:
                        discovered_contracts.append(obj)

        discovered_rules: list[BaseRemediationRule] = []

        if self.remediation_registry is not None and not has_remediation_hook:
            for _name, obj in inspect.getmembers(module):
                if (
                    inspect.isclass(obj)
                    and issubclass(obj, BaseRemediationRule)
                    and obj not in (BaseRemediationRule, CustomRemediationRule)
                    and not inspect.isabstract(obj)
                    and getattr(obj, "__module__", "") == module.__name__
                ):
                    rule_inst = self._register_remediation_rule(obj, source)
                    discovered_rules.append(rule_inst)

        # A remediation hook is a valid plugin contribution even when this
        # loader has no remediation registry to execute it against, as in
        # configuration validation. The hook runs when a registry is present.
        if (
            not discovered_contracts
            and not discovered_rules
            and not hook_executed
            and not has_remediation_hook
        ):
            raise PluginLoadError(
                source,
                f"No valid concrete BaseContract subclasses or BaseRemediationRule subclasses found in '{source}'.",
            )

        return discovered_contracts

    def load_target(self, target: str) -> list[Type[BaseContract]]:
        """Load contract(s) from a flexible target string.

        Supported target formats:
        - Relative or absolute file path: 'rules/naming.py'
        - File path with explicit class: 'rules/naming.py:NamingContract'
        - Installed module: 'my_company_rules.contracts'
        - Module with explicit class: 'my_company_rules.contracts:NamingContract'
        - Dot-syntax class reference: 'my_company_rules.contracts.NamingContract'
        """
        if not target or not isinstance(target, str):
            raise PluginLoadError(
                str(target),
                "Target specification must be a non-empty string.",
            )

        target = target.strip()
        target_class: Optional[str] = None

        last_colon_idx = target.rfind(":")

        if last_colon_idx > 1:
            specifier = target[:last_colon_idx].strip()
            target_class = target[last_colon_idx + 1:].strip()

        elif last_colon_idx == 1 and not (
            len(target) > 2 and target[0].isalpha() and target[1] == ":"
        ):
            specifier = target[:1].strip()
            target_class = target[2:].strip()

        else:
            specifier = target

        is_file = (
            specifier.endswith(".py")
            or "/" in specifier
            or "\\" in specifier
            or specifier.startswith(".")
        )

        if not is_file and self.project_root:
            candidate = (self.project_root / specifier).resolve()
            if candidate.is_file() and candidate.suffix == ".py":
                is_file = True

        if is_file:
            return self.load_file(specifier, target_class=target_class)

        if target_class:
            return self.load_module(specifier, target_class=target_class)

        # A dotted target may be either a module or module.ClassName.
        # Only fall back when the target module path itself was not found, and
        # propagate the fallback error instead of swallowing it.
        try:
            return self.load_module(specifier)
        except PluginLoadError as exc:
            if (
                "." in specifier
                and isinstance(exc.__cause__, ModuleNotFoundError)
                and exc.__cause__.name == specifier
            ):
                mod_part, cls_part = specifier.rsplit(".", 1)
                return self.load_module(mod_part, target_class=cls_part)
            raise

    def load_all(self, targets: Sequence[str]) -> list[str]:
        """Load and register all specified targets, returning registered contract type names."""
        registered_types: list[str] = []

        for target in targets:
            classes = self.load_target(target)
            for cls in classes:
                c_type = self._derive_contract_type(cls)
                if c_type not in registered_types:
                    registered_types.append(c_type)

        return registered_types
