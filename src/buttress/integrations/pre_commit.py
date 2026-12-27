"""Pre-commit integration and hook installer for Buttress.

Provides programmatic configuration generation, hook detection, and safe installation
into local .pre-commit-config.yaml files.
"""

from __future__ import annotations

from pathlib import Path

DEFAULT_PRE_COMMIT_CONFIG = """repos:
  - repo: local
    hooks:
      - id: buttress
        name: Buttress Architecture Check
        entry: buttress check
        language: system
        types_or: [python, pyi, toml]
        always_run: true
        pass_filenames: false
"""

LOCAL_HOOK_SNIPPET = """  - repo: local
    hooks:
      - id: buttress
        name: Buttress Architecture Check
        entry: buttress check
        language: system
        types_or: [python, pyi, toml]
        always_run: true
        pass_filenames: false
"""


LOCAL_HOOK_ENTRY_LINES = (
    "- id: buttress",
    "  name: Buttress Architecture Check",
    "  entry: buttress check",
    "  language: system",
    "  types_or: [python, pyi, toml]",
    "  always_run: true",
    "  pass_filenames: false",
)


def _is_buttress_hook_block(lines: list[str]) -> bool:
    text = "\n".join(lines)
    return "id: buttress" in text or "entry: buttress" in text


def _block_end(lines: list[str], start: int, item_indent: int) -> int:
    """Return exclusive end index of a YAML list-item block starting at `start`."""
    idx = start + 1
    while idx < len(lines):
        stripped = lines[idx].strip()
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue
        indent = len(lines[idx]) - len(lines[idx].lstrip(" "))
        if indent <= item_indent:
            break
        idx += 1
    # Exclude trailing blank lines from the item block so surrounding spacing stays intact
    while idx > start + 1 and not lines[idx - 1].strip():
        idx -= 1
    return idx


def _replace_buttress_hook(content: str) -> tuple[str, bool]:
    """Replace existing Buttress hook entry/block(s) in-place without duplicating.

    Returns:
        tuple[str, bool]: (updated content, whether a block was matched and replaced).
    """
    lines = content.splitlines()
    out: list[str] = []
    replaced = False
    i = 0

    while i < len(lines):
        line = lines[i]
        stripped = line.lstrip(" ")
        indent = len(line) - len(stripped)

        if stripped.startswith("- repo:"):
            repo_end = _block_end(lines, i, indent)
            repo_block = lines[i:repo_end]

            if _is_buttress_hook_block(repo_block):
                # Locate individual hook list items under `hooks:` inside this repo block
                hooks_idx: int | None = None
                for k in range(1, len(repo_block)):
                    if repo_block[k].lstrip(" ").startswith("hooks:"):
                        hooks_idx = k
                        break

                if hooks_idx is not None:
                    hooks_indent = len(repo_block[hooks_idx]) - len(
                        repo_block[hooks_idx].lstrip(" ")
                    )
                    hook_ranges: list[tuple[int, int, bool, int]] = []
                    k = hooks_idx + 1
                    while k < len(repo_block):
                        hs = repo_block[k].lstrip(" ")
                        hi = len(repo_block[k]) - len(hs)
                        if hs.startswith("-") and hi >= hooks_indent:
                            h_end = _block_end(repo_block, k, hi)
                            hook_ranges.append(
                                (k, h_end, _is_buttress_hook_block(repo_block[k:h_end]), hi)
                            )
                            k = h_end
                        else:
                            k += 1

                    if hook_ranges:
                        has_non_buttress = any(not is_b for _, _, is_b, _ in hook_ranges)
                        if not has_non_buttress:
                            # Entire `- repo: local` block only holds buttress hook(s)
                            if not replaced:
                                prefix = " " * indent
                                snippet_lines = LOCAL_HOOK_SNIPPET.splitlines()
                                base_indent = len(snippet_lines[0]) - len(
                                    snippet_lines[0].lstrip(" ")
                                )
                                for sl in snippet_lines:
                                    rel = sl[base_indent:] if len(sl) >= base_indent else sl.lstrip(" ")
                                    out.append(f"{prefix}{rel}")
                                replaced = True
                            i = repo_end
                            continue

                        # Shared `- repo: local` block: replace only the buttress hook item(s)
                        pos = 0
                        for h_start, h_end, is_b, h_indent in hook_ranges:
                            out.extend(repo_block[pos:h_start])
                            if is_b:
                                if not replaced:
                                    h_prefix = " " * h_indent
                                    out.extend(
                                        f"{h_prefix}{entry}" for entry in LOCAL_HOOK_ENTRY_LINES
                                    )
                                    replaced = True
                            else:
                                out.extend(repo_block[h_start:h_end])
                            pos = h_end
                        out.extend(repo_block[pos:])
                        i = repo_end
                        continue

            out.extend(repo_block)
            i = repo_end
            continue

        out.append(line)
        i += 1

    if not replaced:
        return content, False
    return "\n".join(out).rstrip() + "\n", True


def generate_pre_commit_config() -> str:
    """Generate default standalone .pre-commit-config.yaml configuration."""
    return DEFAULT_PRE_COMMIT_CONFIG


def is_pre_commit_installed(project_root: Path) -> bool:
    """Check if .pre-commit-config.yaml exists and contains a Buttress hook entry."""
    config_file = project_root / ".pre-commit-config.yaml"
    if not config_file.exists():
        return False
    try:
        content = config_file.read_text(encoding="utf-8")
        return "id: buttress" in content or "entry: buttress" in content
    except OSError:
        return False


def install_pre_commit_hook(
    project_root: Path,
    force: bool = False,
) -> tuple[bool, str]:
    """Install Buttress pre-commit hook into .pre-commit-config.yaml.

    Returns:
        tuple[bool, str]: (Success boolean, human-readable status message).
    """
    config_file = project_root / ".pre-commit-config.yaml"

    if not config_file.exists():
        try:
            config_file.write_text(DEFAULT_PRE_COMMIT_CONFIG, encoding="utf-8")
            return True, f"Created new '{config_file.name}' with Buttress check hook."
        except OSError as exc:
            return False, f"Failed to create '{config_file.name}': {exc}"

    # File exists, check if already installed
    try:
        content = config_file.read_text(encoding="utf-8")
    except OSError as exc:
        return False, f"Could not read '{config_file.name}': {exc}"

    if "id: buttress" in content or "entry: buttress" in content:
        if not force:
            return False, f"Buttress hook is already configured in '{config_file.name}'."
        updated_content, replaced = _replace_buttress_hook(content)
        if not replaced:
            return True, f"Buttress hook is already configured in '{config_file.name}'."
        try:
            config_file.write_text(updated_content, encoding="utf-8")
            return True, f"Successfully updated Buttress hook in '{config_file.name}'."
        except OSError as exc:
            return False, f"Failed to update '{config_file.name}': {exc}"

    # Append local repo hook
    if "repos:" in content:
        new_content = content.rstrip() + "\n" + LOCAL_HOOK_SNIPPET
    else:
        new_content = content.rstrip() + "\n\n" + DEFAULT_PRE_COMMIT_CONFIG

    try:
        config_file.write_text(new_content, encoding="utf-8")
        return True, f"Successfully added Buttress hook to '{config_file.name}'."
    except OSError as exc:
        return False, f"Failed to update '{config_file.name}': {exc}"

