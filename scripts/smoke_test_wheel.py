"""Clean-environment wheel and sdist smoke test for Buttress.

Verifies:
1. Exactly one wheel (.whl) and one source distribution (.tar.gz) exist in dist/.
2. Wheel and sdist contain required runtime assets (py.typed and all server/static files).
3. Installing the wheel into a fresh isolated virtualenv succeeds with real dependencies.
4. Imports, metadata entry points, loopback static asset serving, and representative CLI
   commands all succeed outside the repository working directory.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import venv
import zipfile
from pathlib import Path
from typing import Any, Sequence

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10 fallback
    import tomli as tomllib


def _venv_bin_dir(venv_dir: Path) -> Path:
    return venv_dir / ("Scripts" if os.name == "nt" else "bin")


def _expected_static_files(repo_root: Path) -> set[str]:
    static_root = repo_root / "src" / "buttress" / "server" / "static"
    if not static_root.is_dir():
        raise RuntimeError(f"Expected static directory not found: {static_root}")
    return {
        p.relative_to(static_root).as_posix()
        for p in static_root.rglob("*")
        if p.is_file()
    }


def _read_expected_version(repo_root: Path) -> str:
    data: dict[str, Any] = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    version = data.get("project", {}).get("version")
    if not isinstance(version, str) or not version.strip():
        raise RuntimeError("Missing [project].version in pyproject.toml")
    return version.strip()


def verify_archives(dist_dir: Path, repo_root: Path) -> tuple[Path, Path]:
    """Validate built wheel and sdist archive contents."""
    wheels = sorted(dist_dir.glob("*.whl"))
    sdists = sorted(dist_dir.glob("*.tar.gz"))
    if len(wheels) != 1:
        raise RuntimeError(f"Expected exactly 1 wheel in {dist_dir}, found {len(wheels)}: {wheels}")
    if len(sdists) != 1:
        raise RuntimeError(f"Expected exactly 1 sdist in {dist_dir}, found {len(sdists)}: {sdists}")

    wheel_path, sdist_path = wheels[0], sdists[0]
    expected_static = _expected_static_files(repo_root)

    with zipfile.ZipFile(wheel_path, "r") as zf:
        wheel_names = set(zf.namelist())

    if "buttress/py.typed" not in wheel_names:
        raise RuntimeError("Wheel is missing buttress/py.typed marker file.")

    wheel_static = {
        name.removeprefix("buttress/server/static/")
        for name in wheel_names
        if name.startswith("buttress/server/static/") and not name.endswith("/")
    }
    missing_in_wheel = sorted(expected_static - wheel_static)
    if missing_in_wheel:
        raise RuntimeError(f"Wheel is missing static assets: {missing_in_wheel}")

    with tarfile.open(sdist_path, "r:gz") as tf:
        sdist_names = {
            member.name.split("/", 1)[1]
            for member in tf.getmembers()
            if member.isfile() and "/" in member.name
        }

    for required in ("pyproject.toml", "README.md", "LICENSE", "src/buttress/py.typed"):
        if required not in sdist_names:
            raise RuntimeError(f"Sdist is missing required file: {required}")

    sdist_static = {
        name.removeprefix("src/buttress/server/static/")
        for name in sdist_names
        if name.startswith("src/buttress/server/static/")
    }
    missing_in_sdist = sorted(expected_static - sdist_static)
    if missing_in_sdist:
        raise RuntimeError(f"Sdist is missing static assets: {missing_in_sdist}")

    print(f"[ok] Archive contents verified: {wheel_path.name} ({len(wheel_static)} static files), {sdist_path.name}")
    return wheel_path, sdist_path


def _clean_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env["PYTHONNOUSERSITE"] = "1"
    return env


def _run(cmd: Sequence[str], *, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Command failed ({proc.returncode}): {' '.join(cmd)}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return proc


def run_installed_smoke_test(
    wheel_path: Path,
    repo_root: Path,
    expected_version: str,
    *,
    find_links: Path | None = None,
    no_index: bool = False,
) -> None:
    """Install wheel into a fresh isolated venv and exercise imports, assets, and CLI."""
    with tempfile.TemporaryDirectory(prefix="buttress-wheel-smoke-") as tmp:
        tmp_path = Path(tmp).resolve()
        venv_dir = tmp_path / "venv"
        work_dir = tmp_path / "outside-cwd"
        sample_project = tmp_path / "sample_proj"
        work_dir.mkdir()
        pkg_dir = sample_project / "src" / "smoke_pkg"
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
        (pkg_dir / "models.py").write_text("class Item:\n    pass\n", encoding="utf-8")
        (pkg_dir / "service.py").write_text("from smoke_pkg.models import Item\n\ndef get_item() -> Item:\n    return Item()\n", encoding="utf-8")

        venv.EnvBuilder(with_pip=True, system_site_packages=False).create(venv_dir)
        bin_dir = _venv_bin_dir(venv_dir)
        venv_python = bin_dir / ("python.exe" if os.name == "nt" else "python")
        buttress_exe = bin_dir / ("buttress.exe" if os.name == "nt" else "buttress")
        env = _clean_env()

        install_cmd = [str(venv_python), "-m", "pip", "install", "--quiet"]
        if no_index:
            install_cmd.append("--no-index")
        if find_links is not None:
            install_cmd.extend(["--find-links", str(find_links)])
        install_cmd.append(str(wheel_path))
        _run(install_cmd, cwd=work_dir, env=env)

        if not buttress_exe.exists():
            raise RuntimeError(f"Console script not installed in venv: {buttress_exe}")

        probe_code = f"""
import importlib.metadata as md
import pathlib
import sys
import urllib.request

import buttress
import buttress.api as api
import buttress.cli.entrypoint as cli_mod
import buttress.integrations.pytest_plugin as pytest_plugin
from buttress.server.server import ButtressServer
from buttress.version import __version__

repo_root = pathlib.Path({str(repo_root.resolve())!r}).resolve()
venv_root = pathlib.Path({str(venv_dir.resolve())!r}).resolve()
pkg_file = pathlib.Path(buttress.__file__).resolve()

if repo_root in pkg_file.parents:
    raise AssertionError(f"buttress imported from repository instead of venv: {{pkg_file}}")
if venv_root not in pkg_file.parents:
    raise AssertionError(f"buttress not imported from fresh venv: {{pkg_file}}")
if __version__ != {expected_version!r}:
    raise AssertionError(f"Unexpected __version__: {{__version__!r}} != {expected_version!r}")

assert hasattr(api, "Project") and hasattr(api, "scan_project") and hasattr(api, "check_project")
assert hasattr(cli_mod, "cli") and hasattr(pytest_plugin, "pytest_addoption")

console_eps = [ep for ep in md.entry_points(group="console_scripts") if ep.name == "buttress"]
assert len(console_eps) == 1, f"Expected 1 console_scripts entry point, got {{console_eps}}"
console_eps[0].load()

pytest_eps = [ep for ep in md.entry_points(group="pytest11") if ep.name == "buttress"]
assert len(pytest_eps) == 1, f"Expected 1 pytest11 entry point, got {{pytest_eps}}"
pytest_eps[0].load()

project = api.Project.open(pathlib.Path({str(sample_project)!r}))
server = ButtressServer(project, host="127.0.0.1", port=0)
assert venv_root in server.static_dir.parents, f"static_dir escaped venv: {{server.static_dir}}"
url = server.start_background()
try:
    for route in ("/", "/css/tokens.css", "/js/app.js", "/img/logo.png"):
        with urllib.request.urlopen(f"{{url.rstrip('/')}}{{route}}", timeout=10) as resp:
            body = resp.read()
            assert resp.status == 200 and len(body) > 0, f"Bad response for {{route}}: {{resp.status}} ({{len(body)}} bytes)"
finally:
    server.stop()

print("SMOKE_IMPORTS_OK", pkg_file)
"""
        _run([str(venv_python), "-c", probe_code], cwd=work_dir, env=env)
        print("[ok] Isolated imports, entry points, and loopback static asset serving verified")

        ver_out = _run([str(buttress_exe), "--version"], cwd=work_dir, env=env).stdout
        if expected_version not in ver_out:
            raise RuntimeError(f"'buttress --version' missing '{expected_version}': {ver_out!r}")
        _run([str(buttress_exe), "--help"], cwd=work_dir, env=env)

        _run([str(buttress_exe), "--root", str(sample_project), "init", "--non-interactive", "--template", "default"], cwd=work_dir, env=env)
        _run([str(buttress_exe), "--root", str(sample_project), "config", "validate"], cwd=work_dir, env=env)

        schema_out = _run([str(buttress_exe), "config", "schema"], cwd=work_dir, env=env).stdout
        schema_data = json.loads(schema_out)
        if not isinstance(schema_data, dict) or "properties" not in schema_data:
            raise RuntimeError("Invalid JSON schema output from 'buttress config schema'")

        scan_out = _run([str(buttress_exe), "--root", str(sample_project), "scan", "-f", "json"], cwd=work_dir, env=env).stdout
        scan_data = json.loads(scan_out)
        if scan_data.get("files_scanned") != 3 or scan_data.get("graph_nodes") != 3 or scan_data.get("graph_edges") != 1:
            raise RuntimeError(f"Unexpected scan JSON metrics: {scan_data}")
        if scan_data.get("unresolved_imports") != 0:
            raise RuntimeError(f"Unexpected unresolved imports in scan JSON: {scan_data}")

        check_out = _run([str(buttress_exe), "--root", str(sample_project), "check", "-f", "json"], cwd=work_dir, env=env).stdout
        json.loads(check_out)

        _run([str(buttress_exe), "--root", str(sample_project), "doctor"], cwd=work_dir, env=env)
        print("[ok] Installed CLI commands verified outside repository cwd")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke test built Buttress wheel and sdist.")
    parser.add_argument("--dist-dir", type=Path, default=Path("dist"), help="Directory containing built archives.")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd(), help="Path to Buttress repository root.")
    parser.add_argument("--find-links", type=Path, default=None, help="Optional wheelhouse directory for offline testing.")
    parser.add_argument("--no-index", action="store_true", help="Disable PyPI index lookups (with --find-links).")
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    dist_dir = args.dist_dir.resolve()
    expected_version = _read_expected_version(repo_root)
    wheel_path, _sdist_path = verify_archives(dist_dir, repo_root)
    run_installed_smoke_test(
        wheel_path,
        repo_root,
        expected_version,
        find_links=args.find_links,
        no_index=args.no_index,
    )
    print(f"\nWheel smoke test passed for buttress=={expected_version}.")
    return 0


if __name__ == "__main__":
    if shutil.which("python") is None and not sys.executable:
        raise SystemExit(1)
    raise SystemExit(main())
