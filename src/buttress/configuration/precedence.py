"""Configuration precedence resolver.

Applies the 5-tier configuration hierarchy:
CLI Options > Environment Variables > Local/Domain Config > Project Root Config > Defaults.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from buttress.application.context import ApplicationContext
from buttress.configuration.discovery import (
    discover_project_packages,
    discover_source_roots,
    find_config_file,
)
from buttress.configuration.domain import DomainConfigDiscovery
from buttress.configuration.loader import apply_env_overrides, load_config
from buttress.configuration.models import ButtressConfig
from buttress.configuration.validator import validate_configuration_semantics
from buttress.domain.exceptions import ConfigurationError
from buttress.utils.path_utils import resolve_configured_path


def resolve_project_configuration(
    context: ApplicationContext,
    *,
    profile: Optional[str] = None,
    allow_plugins: Optional[bool] = None,
) -> tuple[ButtressConfig, Path]:
    """Resolve and build the final ButtressConfig for the current application context.

    Returns the validated ButtressConfig and the Path of the active configuration file.
    """
    config_file = find_config_file(
        start_path=context.project_root,
        explicit_path=context.config_path,
    )
    effective_profile = profile if profile is not None else getattr(context, "profile", None)
    if effective_profile is not None and not str(effective_profile).strip():
        raise ConfigurationError(
            "Configuration profile name cannot be empty.",
            resource=str(config_file or context.project_root),
            remediation="Provide a non-empty profile name via --profile NAME.",
        )

    effective_allow_plugins = (
        allow_plugins if allow_plugins is not None else getattr(context, "allow_plugins", None)
    )

    if config_file:
        config = load_config(
            config_file,
            profile=effective_profile,
            project_root=context.project_root,
            allow_plugins=effective_allow_plugins,
        )
    else:
        if effective_profile:
            raise ConfigurationError(
                f"Requested configuration profile '{effective_profile}' cannot be activated because no configuration file was found.",
                resource=str(context.project_root),
                remediation="Create buttress.toml / pyproject.toml defining [profiles.<name>] or pass --config PATH.",
            )
        # Default configuration if no config file discovered, still honoring BUTTRESS_* env overrides
        config = ButtressConfig(**apply_env_overrides({}))
        config_file = context.project_root / "buttress.toml"

    # If source_roots not explicitly configured, discover them
    if not config.source_roots:
        resolved_root = context.project_root.resolve()
        discovered_roots = discover_source_roots(resolved_root)
        rels: list[str] = []
        for r in discovered_roots:
            resolved_r = r.resolve()
            if resolved_r == resolved_root:
                rels.append(".")
            else:
                try:
                    rels.append(resolved_r.relative_to(resolved_root).as_posix())
                except ValueError:
                    rels.append(resolved_r.as_posix())
        config.source_roots = rels

    # Auto-discovered roots are checked too, because a discovered 'src' can be a symlink
    source_paths = [
        resolve_configured_path(r, setting_name="source_roots", project_root=context.project_root)
        for r in config.source_roots
    ]

    # If project_packages not configured, discover them from source roots
    if not config.project_packages:
        config.project_packages = discover_project_packages(source_paths)

    # Discover decentralized domain configurations if present
    try:
        domain_configs = DomainConfigDiscovery.discover_domains(context.project_root)
        if domain_configs:
            domain_modules = DomainConfigDiscovery.resolve_cross_domain_policies(domain_configs)
            config.modules.extend(domain_modules)
            validate_configuration_semantics(
                config,
                config_file,
                allow_plugins=effective_allow_plugins,
            )
    except ConfigurationError:
        raise
    except Exception:
        # Ignore non-configuration domain discovery errors (e.g. unreadable paths)
        pass

       # Fill in the configured strict policy only when the caller did not set one
    if context.strict is None:
        context.strict = bool(config.strict)

    # Apply configured cache_dir when CLI --cache-dir was not explicitly supplied.
    # The configured value is untrusted input and must stay inside the project
    # root: `buttress cache clear` deletes this directory recursively.
    if not getattr(context, "cache_dir_explicit", False) and config.cache_dir:
        context.cache_dir = config.get_cache_path(context.project_root)

    return config, config_file

