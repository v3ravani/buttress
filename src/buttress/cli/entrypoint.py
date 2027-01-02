"""Root CLI entrypoint and global option handling for Buttress."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Optional, Sequence

import click
from rich.console import Console
from rich.markup import escape

from buttress.application.context import ApplicationContext
from buttress.cli.commands.architecture_cmd import architecture_group, diff_cmd
from buttress.cli.commands.baseline_cmd import baseline_group
from buttress.cli.commands.cache_cmd import cache_group
from buttress.cli.commands.check_cmd import check_cmd
from buttress.cli.commands.check_external_cmd import check_external_cmd
from buttress.cli.commands.config_cmd import config_group
from buttress.cli.commands.configure_cmd import configure_cmd
from buttress.cli.commands.contracts_cmd import contracts_group
from buttress.cli.commands.deadcode_cmd import deadcode_group
from buttress.cli.commands.doctor_cmd import doctor_cmd
from buttress.cli.commands.explain_cmd import explain_cmd
from buttress.cli.commands.fix_cmd import fix_cmd
from buttress.cli.commands.graph_cmd import graph_cmd
from buttress.cli.commands.init_cmd import init_cmd
from buttress.cli.commands.install_cmd import install_group
from buttress.cli.commands.map_cmd import map_cmd
from buttress.cli.commands.mod_cmd import mod_cmd
from buttress.cli.commands.report_cmd import report_cmd
from buttress.cli.commands.scan_cmd import scan_cmd
from buttress.cli.commands.show_cmd import show
from buttress.cli.commands.sync_cmd import sync_cmd
from buttress.cli.commands.test_cmd import test_cmd
from buttress.cli.errors import get_exit_code_and_title
from buttress.domain.exceptions import ButtressError, ConfigurationError
from buttress.version import __version__

console = Console()
err_console = Console(stderr=True)


def _get_exit_code_and_title(exc: ButtressError) -> tuple[int, str]:
    return get_exit_code_and_title(exc)


def _handle_buttress_error(exc: ButtressError, verbose: bool = False) -> None:
    exit_code, title = _get_exit_code_and_title(exc)
    err_console.print(f"[bold red]{title} [{exc.error_code}]:[/bold red] {escape(exc.message)}")
    if exc.resource:
        err_console.print(f"[dim]Resource:[/dim] {escape(str(exc.resource))}")
    if exc.remediation:
        err_console.print(f"[yellow]Remediation:[/yellow] {escape(str(exc.remediation))}")
    if verbose:
        import traceback
        err_console.print("\n[dim]Diagnostic Traceback:[/dim]")
        traceback.print_exc(file=sys.stderr)
    raise click.exceptions.Exit(exit_code)


def _handle_unexpected_error(exc: Exception, verbose: bool = False) -> None:
    err_console.print(f"[bold red]Unexpected Internal Failure:[/bold red] {escape(str(exc))}")
    if verbose:
        import traceback
        err_console.print("\n[dim]Diagnostic Traceback:[/dim]")
        traceback.print_exc(file=sys.stderr)
    else:
        err_console.print("[dim]Run with -v / --verbose for diagnostic traceback.[/dim]")
    raise click.exceptions.Exit(5)


def _option_nargs(cmd: click.Command) -> dict[str, int]:
    """Build a mapping from Click option switches on cmd to how many value tokens each consumes."""
    nargs_map: dict[str, int] = {}
    for param in cmd.params:
        if isinstance(param, click.Option):
            consumed = 0 if param.is_flag else max(1, int(param.nargs or 1))
            for opt in (*param.opts, *param.secondary_opts):
                nargs_map[opt] = consumed
    return nargs_map


def _reorder_global_args(
    args: Optional[Sequence[str]],
    root_group: Optional[click.Group] = None,
) -> Optional[list[str]]:
    """Reorder global root arguments that appear after subcommands to the front.

    Respects POSIX '--', Click subcommand option names (so e.g. 'check -c' stays
    scoped to 'check --contract'), and argument values consumed by subcommand options
    (so e.g. 'test --pytest-args -v' does not hoist '-v' to root '--verbose').
    """
    if args is None:
        args = sys.argv[1:]
    if not args:
        return list(args)

    global_options_with_value = {"--root", "-r", "--config", "-c", "--cache-dir", "--profile"}
    global_flags = {"--verbose", "-v", "--quiet", "-q", "--no-cache", "--allow-plugins"}
    group_ref = root_group if root_group is not None else globals().get("cli")

    extracted: list[str] = []
    remaining: list[str] = []
    current_cmd: Optional[click.Command] = group_ref if isinstance(group_ref, click.Group) else None
    i = 0

    # 1. Keep leading root options (and their values) before the first subcommand
    while i < len(args) and args[i].startswith("-"):
        arg = args[i]
        if arg == "--":
            remaining.extend(args[i:])
            return extracted + remaining
        remaining.append(arg)
        opt_name = arg.split("=", 1)[0] if "=" in arg else arg
        if "=" not in arg and opt_name in global_options_with_value and i + 1 < len(args):
            i += 1
            remaining.append(args[i])
        i += 1

    # Advance into first subcommand if present
    if i < len(args):
        first_tok = args[i]
        remaining.append(first_tok)
        if isinstance(current_cmd, click.Group):
            current_cmd = current_cmd.commands.get(first_tok)
        i += 1

    # 2. Scan remaining tokens within the active subcommand context
    while i < len(args):
        arg = args[i]
        if arg == "--":
            remaining.extend(args[i:])
            break

        sub_nargs = _option_nargs(current_cmd) if current_cmd is not None else {}
        opt_name = arg.split("=", 1)[0] if arg.startswith("-") and "=" in arg else arg

        if arg.startswith("-") and opt_name in sub_nargs:
            remaining.append(arg)
            if "=" not in arg:
                consume_count = min(sub_nargs[opt_name], len(args) - i - 1)
                for _ in range(consume_count):
                    i += 1
                    remaining.append(args[i])
            i += 1
        elif arg in global_options_with_value and i + 1 < len(args):
            extracted.extend([arg, args[i + 1]])
            i += 2
        elif "=" in arg and opt_name in global_options_with_value:
            extracted.append(arg)
            i += 1
        elif arg in global_flags:
            extracted.append(arg)
            i += 1
        else:
            if not arg.startswith("-") and isinstance(current_cmd, click.Group) and arg in current_cmd.commands:
                current_cmd = current_cmd.commands[arg]
            remaining.append(arg)
            i += 1

    return extracted + remaining


class ButtressCLI(click.Group):
    """Custom Click Group that intercepts Buttress and system exceptions and maps them to standard exit codes."""

    def invoke(self, ctx: click.Context) -> Any:
        try:
            return super().invoke(ctx)
        except click.exceptions.Exit:
            raise
        except click.exceptions.Abort:
            raise
        except click.ClickException:
            raise
        except ButtressError as exc:
            verbose = False
            if ctx.obj and hasattr(ctx.obj, "verbose"):
                verbose = ctx.obj.verbose
            _handle_buttress_error(exc, verbose=verbose)
        except KeyboardInterrupt:
            err_console.print("\n[yellow]Execution interrupted by user.[/yellow]")
            raise click.exceptions.Exit(130) from None
        except Exception as exc:
            verbose = False
            if ctx.obj and hasattr(ctx.obj, "verbose"):
                verbose = ctx.obj.verbose
            _handle_unexpected_error(exc, verbose=verbose)

    def main(
        self,
        args: Optional[Any] = None,
        prog_name: Optional[str] = None,
        complete_var: Optional[str] = None,
        standalone_mode: bool = True,
        **extra: Any,
    ) -> Any:
        reordered_args = _reorder_global_args(args, root_group=self)
        try:
            return super().main(
                args=reordered_args,
                prog_name=prog_name,
                complete_var=complete_var,
                standalone_mode=standalone_mode,
                **extra,
            )
        except click.exceptions.Exit:
            raise
        except click.exceptions.Abort:
            if not standalone_mode:
                raise
            sys.exit(1)
        except click.ClickException as exc:
            if not standalone_mode:
                raise
            exc.show(file=sys.stderr)
            sys.exit(exc.exit_code)
        except ButtressError as exc:
            if not standalone_mode:
                raise
            _handle_buttress_error(exc, verbose=False)
        except KeyboardInterrupt:
            if not standalone_mode:
                raise
            err_console.print("\n[yellow]Execution interrupted by user.[/yellow]")
            sys.exit(130)
        except Exception as exc:
            if not standalone_mode:
                raise
            _handle_unexpected_error(exc, verbose=False)


@click.group(
    cls=ButtressCLI,
    context_settings={"help_option_names": ["-h", "--help"]},
    invoke_without_command=True,
)
@click.option(
    "-c",
    "--config",
    "config_path",
    type=click.Path(file_okay=True, dir_okay=False, path_type=Path),
    help="Path to buttress.toml or pyproject.toml configuration file.",
)
@click.option(
    "--profile",
    "profile_name",
    type=str,
    default=None,
    help="Activate a named [profiles.<name>] configuration override profile.",
)
@click.option(
    "-r",
    "--root",
    "project_root",
    type=click.Path(exists=True, file_okay=False, dir_okay=True, path_type=Path),
    default=Path.cwd,
    help="Project root directory (defaults to current working directory).",
)
@click.option(
    "-v",
    "--verbose",
    is_flag=True,
    help="Enable verbose output and diagnostic logging.",
)
@click.option(
    "-q",
    "--quiet",
    is_flag=True,
    help="Suppress non-essential output; only show violations or fatal errors.",
)
@click.option(
    "--no-cache",
    is_flag=True,
    help="Bypass and do not write to the analysis cache.",
)
@click.option(
    "--cache-dir",
    type=click.Path(file_okay=False, dir_okay=True, path_type=Path),
    default=None,
    help="Custom directory for cache artifacts (defaults to .buttress/cache).",
)
@click.option(
    "--allow-plugins",
    is_flag=True,
    default=False,
    help="Explicitly allow executing repository-defined plugins from configuration.",
)
@click.version_option(
    version=__version__,
    prog_name="buttress",
    message="%(prog)s version %(version)s",
)
@click.pass_context
def cli(
    ctx: click.Context,
    config_path: Optional[Path],
    profile_name: Optional[str],
    project_root: Path,
    verbose: bool,
    quiet: bool,
    no_cache: bool,
    cache_dir: Optional[Path],
    allow_plugins: bool,
) -> None:
    """Buttress — Enterprise-grade Python architecture analysis and enforcement."""
    if profile_name is not None and not profile_name.strip():
        raise ConfigurationError(
            "Configuration profile name cannot be empty.",
            remediation="Specify a valid profile name via --profile NAME, or omit the flag.",
        )

    resolved_root = project_root.resolve()
    if config_path is None:
        resolved_config = None
    elif config_path.is_absolute():
        resolved_config = config_path
    else:
        resolved_config = config_path.resolve() if config_path.exists() else (resolved_root / config_path).resolve()
    app_context = ApplicationContext(
        project_root=resolved_root,
        config_path=resolved_config,
        profile=profile_name.strip() if profile_name is not None else None,
        cache_dir=cache_dir or (resolved_root / ".buttress" / "cache"),
        cache_dir_explicit=cache_dir is not None,
        cache_enabled=not no_cache,
        verbose=verbose,
        quiet=quiet,
        allow_plugins=True if allow_plugins else None,
    )
    ctx.obj = app_context

    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


# Register all subcommands
cli.add_command(init_cmd)
cli.add_command(install_group)
cli.add_command(configure_cmd)
cli.add_command(scan_cmd)
cli.add_command(check_cmd)
cli.add_command(explain_cmd)
cli.add_command(report_cmd)
cli.add_command(map_cmd)
cli.add_command(graph_cmd)
cli.add_command(sync_cmd)
cli.add_command(fix_cmd)
cli.add_command(mod_cmd)
cli.add_command(check_external_cmd)
cli.add_command(baseline_group)
cli.add_command(test_cmd)
cli.add_command(deadcode_group)
cli.add_command(config_group)
cli.add_command(architecture_group)
cli.add_command(diff_cmd)
cli.add_command(cache_group)
cli.add_command(contracts_group)
cli.add_command(doctor_cmd)
cli.add_command(show)

from buttress.server.api.metadata import register_cli_root  # noqa: E402

register_cli_root(cli)


def main() -> None:
    """Executable main wrapper with graceful error formatting and standard exit codes."""
    cli()
