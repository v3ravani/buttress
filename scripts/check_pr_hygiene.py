"""Automated pull request hygiene checks for Buttress.

Validates:
1. Version consistency between pyproject.toml and src/buttress/version.py.
2. CHANGELOG.md structure and [Unreleased] entry requirement for relevant changes.
3. CONTRIBUTORS.md formatting, alphabetical ordering, duplicate check, and preservation
   of existing entries.
4. Forbidden generated directories (demo/, audit/, dist/, build/) in the Git diff.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - Python 3.10 fallback
    import tomli as tomllib

FORBIDDEN_ALL_CHANGES_DIRS = ("demo/", "dist/", "build/")
FORBIDDEN_NEW_ONLY_DIRS = ("audit/",)
SKIP_CHANGELOG_LABELS = frozenset({"no-changelog", "skip-changelog", "ci", "maintenance"})
ALLOW_CONTRIBUTOR_EDIT_LABELS = frozenset({"allow-contributor-edit"})
OWNER_USERNAME = "v3ravani"
OWNER_ENTRY_PREFIX = f"- [{OWNER_USERNAME}](https://github.com/{OWNER_USERNAME})"
CONTRIBUTOR_LINE_RE = re.compile(
    r"^- \[([A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)\]"
    r"\(https://github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)/?\)"
    r"(?:\s+\(Repository Owner\))?$"
)
H2_RE = re.compile(r"^##\s+(.+?)\s*$")
UNRELEASED_H2_RE = re.compile(r"^##\s+\[Unreleased\]\s*$", re.IGNORECASE)
VERSION_H2_RE = re.compile(r"^##\s+\[\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?\]")
FENCE_RE = re.compile(r"^\s*(```|~~~)")


@dataclass(frozen=True)
class ChangedFile:
    """Represents a single entry from `git diff --name-status`."""

    status: str
    path: str
    old_path: str | None = None

    @property
    def status_code(self) -> str:
        return self.status[:1]


@dataclass(frozen=True)
class HygieneResult:
    """Aggregated errors and informational notes from hygiene checks."""

    errors: list[str]
    notes: list[str]

    @property
    def ok(self) -> bool:
        return not self.errors


def _run_git(repo_root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed ({proc.returncode}): {proc.stderr.strip()}")
    return proc.stdout


def read_git_file(repo_root: Path, rev: str, rel_path: str) -> str | None:
    """Read a UTF-8 file from a Git revision, returning None if absent."""
    proc = subprocess.run(
        ["git", "show", f"{rev}:{rel_path}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout


def parse_name_status_z(raw: str) -> list[ChangedFile]:
    """Parse `git diff --name-status -M -z` output into ChangedFile objects."""
    if not raw:
        return []
    tokens = raw.split("\0")
    if tokens and tokens[-1] == "":
        tokens.pop()
    entries: list[ChangedFile] = []
    idx = 0
    while idx < len(tokens):
        status = tokens[idx]
        idx += 1
        code = status[:1]
        if code in ("R", "C"):
            if idx + 1 >= len(tokens):
                raise ValueError(f"Truncated git diff rename/copy entry for status '{status}'")
            old_path = tokens[idx].replace("\\", "/")
            new_path = tokens[idx + 1].replace("\\", "/")
            entries.append(ChangedFile(status=status, path=new_path, old_path=old_path))
            idx += 2
        else:
            if idx >= len(tokens):
                raise ValueError(f"Truncated git diff entry for status '{status}'")
            path = tokens[idx].replace("\\", "/")
            entries.append(ChangedFile(status=status, path=path))
            idx += 1
    return entries


def get_changed_files(repo_root: Path, base_ref: str, head_ref: str) -> list[ChangedFile]:
    """Return changed files between merge-base(base_ref, head_ref) and head_ref."""
    raw = _run_git(repo_root, "diff", "--name-status", "-M", "-z", f"{base_ref}...{head_ref}")
    return parse_name_status_z(raw)


def parse_pyproject_version(pyproject_text: str) -> str:
    """Parse [project].version from pyproject.toml text."""
    try:
        data: dict[str, Any] = tomllib.loads(pyproject_text)
    except Exception as exc:
        raise ValueError(f"Failed to parse pyproject.toml: {exc}") from exc
    project = data.get("project")
    if not isinstance(project, dict):
        raise ValueError("pyproject.toml is missing a [project] table.")
    version = project.get("version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError("pyproject.toml [project].version must be a non-empty string.")
    return version.strip()


def parse_version_py(version_py_text: str) -> str:
    """Parse top-level __version__ string literal from src/buttress/version.py."""
    try:
        tree = ast.parse(version_py_text)
    except SyntaxError as exc:
        raise ValueError(f"Failed to parse src/buttress/version.py: {exc}") from exc

    values: list[str] = []
    for node in tree.body:
        target_name: str | None = None
        value_node: ast.expr | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id == "__version__":
                target_name = target.id
                value_node = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == "__version__":
                target_name = node.target.id
                value_node = node.value

        if target_name == "__version__":
            if isinstance(value_node, ast.Constant) and isinstance(value_node.value, str):
                ver = value_node.value.strip()
                if not ver:
                    raise ValueError("src/buttress/version.py __version__ must be non-empty.")
                values.append(ver)
            else:
                raise ValueError(
                    "src/buttress/version.py __version__ must be assigned a string literal."
                )

    if not values:
        raise ValueError("src/buttress/version.py is missing a top-level __version__ assignment.")
    if len(values) > 1:
        raise ValueError("src/buttress/version.py contains multiple __version__ assignments.")
    return values[0]


def check_version_consistency(pyproject_text: str | None, version_py_text: str | None) -> list[str]:
    """Validate that pyproject.toml and src/buttress/version.py declare matching versions."""
    if pyproject_text is None:
        return ["Missing pyproject.toml."]
    if version_py_text is None:
        return ["Missing src/buttress/version.py."]
    errors: list[str] = []
    pyproject_ver: str | None = None
    module_ver: str | None = None
    try:
        pyproject_ver = parse_pyproject_version(pyproject_text)
    except ValueError as exc:
        errors.append(str(exc))
    try:
        module_ver = parse_version_py(version_py_text)
    except ValueError as exc:
        errors.append(str(exc))
    if pyproject_ver is not None and module_ver is not None and pyproject_ver != module_ver:
        errors.append(
            f"Version mismatch: pyproject.toml has '{pyproject_ver}' "
            f"but src/buttress/version.py has '{module_ver}'."
        )
    return errors


def _extract_unreleased_section(changelog_text: str) -> tuple[bool, bool, str]:
    """Return (has_unreleased, appears_before_first_release, body_text)."""
    lines = changelog_text.splitlines()
    in_fence = False
    unreleased_idx: int | None = None
    first_release_idx: int | None = None
    end_idx = len(lines)

    for idx, line in enumerate(lines):
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if UNRELEASED_H2_RE.match(line):
            if unreleased_idx is None:
                unreleased_idx = idx
            continue
        if unreleased_idx is not None and idx > unreleased_idx and H2_RE.match(line):
            end_idx = idx
            if first_release_idx is None and VERSION_H2_RE.match(line):
                first_release_idx = idx
            break
        if first_release_idx is None and VERSION_H2_RE.match(line):
            first_release_idx = idx

    if unreleased_idx is None:
        return False, False, ""
    before_release = first_release_idx is None or unreleased_idx < first_release_idx
    body = "\n".join(lines[unreleased_idx + 1 : end_idx])
    return True, before_release, body


def _non_heading_content_lines(section_body: str) -> list[str]:
    """Extract normalized non-empty, non-heading lines from a Markdown section."""
    result: list[str] = []
    in_fence = False
    for line in section_body.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        stripped = line.strip()
        if not stripped:
            continue
        if not in_fence and stripped.startswith("###"):
            continue
        result.append(stripped)
    return result


def changelog_required_for_changes(changed_files: Sequence[ChangedFile], labels: set[str]) -> bool:
    """Determine whether the PR diff requires a CHANGELOG.md [Unreleased] update."""
    lower_labels = {label.strip().lower() for label in labels}
    if lower_labels & SKIP_CHANGELOG_LABELS:
        return False
    for item in changed_files:
        if item.status_code == "D":
            continue
        if item.path.startswith("src/") or item.path == "pyproject.toml":
            return True
    return False


def check_changelog(
    head_changelog: str | None,
    base_changelog: str | None,
    changed_files: Sequence[ChangedFile],
    labels: set[str],
) -> tuple[list[str], list[str]]:
    """Validate CHANGELOG.md structure and require [Unreleased] updates for relevant PRs."""
    errors: list[str] = []
    notes: list[str] = []
    if head_changelog is None:
        return ["Missing CHANGELOG.md."], notes

    has_unreleased, before_release, head_body = _extract_unreleased_section(head_changelog)
    if not has_unreleased:
        errors.append("CHANGELOG.md is missing an '## [Unreleased]' section.")
        return errors, notes
    if not before_release:
        errors.append("CHANGELOG.md '## [Unreleased]' section must appear before released versions.")

    needs_entry = changelog_required_for_changes(changed_files, labels)
    if not needs_entry:
        notes.append("CHANGELOG.md entry check skipped (no runtime/packaging changes or skip label set).")
        return errors, notes

    head_lines = _non_heading_content_lines(head_body)
    if not head_lines:
        errors.append(
            "CHANGELOG.md '## [Unreleased]' section is empty, but this PR modifies src/ or pyproject.toml. "
            "Add an entry or apply the 'no-changelog' label if no user-facing change occurred."
        )
        return errors, notes

    if base_changelog is not None:
        base_has_unreleased, _, base_body = _extract_unreleased_section(base_changelog)
        if base_has_unreleased:
            base_lines = _non_heading_content_lines(base_body)
            if head_lines == base_lines:
                errors.append(
                    "PR modifies src/ or pyproject.toml without adding an entry under "
                    "CHANGELOG.md '## [Unreleased]'. Document the change or apply the "
                    "'no-changelog' label if no user-facing change occurred."
                )
    return errors, notes


def _parse_contributors_list(content: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Parse contributor entries under '## Contributor List'.

    Returns (entries, format_errors) where each entry is (username, full_stripped_line).
    """
    lines = content.splitlines()
    start_idx: int | None = None
    for idx, line in enumerate(lines):
        if re.match(r"^##\s+Contributor List\s*$", line.strip()):
            start_idx = idx + 1
            break
    if start_idx is None:
        return [], ["CONTRIBUTORS.md is missing the '## Contributor List' heading."]

    entries: list[tuple[str, str]] = []
    errors: list[str] = []
    for line_no, raw_line in enumerate(lines[start_idx:], start=start_idx + 1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        if H2_RE.match(stripped):
            break
        match = CONTRIBUTOR_LINE_RE.match(stripped)
        if not match:
            errors.append(
                f"CONTRIBUTORS.md line {line_no} does not match expected format "
                f"'- [username](https://github.com/username)': {stripped}"
            )
            continue
        display_user, url_user = match.group(1), match.group(2)
        if display_user.lower() != url_user.lower():
            errors.append(
                f"CONTRIBUTORS.md line {line_no} has mismatched display name '{display_user}' "
                f"and GitHub profile URL user '{url_user}'."
            )
            continue
        entries.append((display_user, stripped))
    return entries, errors


def check_contributors(
    head_contributors: str | None,
    base_contributors: str | None,
    labels: set[str],
) -> tuple[list[str], list[str]]:
    """Validate CONTRIBUTORS.md format, sorting, uniqueness, and preservation of existing entries."""
    notes: list[str] = []
    if head_contributors is None:
        return ["Missing CONTRIBUTORS.md."], notes

    head_entries, errors = _parse_contributors_list(head_contributors)
    if not head_entries:
        if not errors:
            errors.append("CONTRIBUTORS.md '## Contributor List' contains no contributor entries.")
        return errors, notes

    first_user, first_line = head_entries[0]
    if first_user.lower() != OWNER_USERNAME.lower() or not first_line.startswith(OWNER_ENTRY_PREFIX):
        errors.append(
            f"CONTRIBUTORS.md must list repository owner '{OWNER_USERNAME}' first "
            f"({OWNER_ENTRY_PREFIX} (Repository Owner))."
        )

    seen: set[str] = set()
    non_owner_users: list[str] = []
    for username, _line in head_entries:
        lower = username.lower()
        if lower in seen:
            errors.append(f"CONTRIBUTORS.md contains duplicate contributor entry: '{username}'.")
        seen.add(lower)
        if lower != OWNER_USERNAME.lower():
            non_owner_users.append(username)

    expected_order = sorted(non_owner_users, key=str.casefold)
    if non_owner_users != expected_order:
        for actual, expected in zip(non_owner_users, expected_order, strict=True):
            if actual != expected:
                errors.append(
                    "CONTRIBUTORS.md entries after the repository owner must be sorted "
                    f"alphabetically (case-insensitive). Found '{actual}' where '{expected}' was expected."
                )
                break

    lower_labels = {label.strip().lower() for label in labels}
    if base_contributors is not None and not (lower_labels & ALLOW_CONTRIBUTOR_EDIT_LABELS):
        base_entries, base_errors = _parse_contributors_list(base_contributors)
        if not base_errors:
            head_by_key = {user.lower(): line for user, line in head_entries}
            for base_user, base_line in base_entries:
                key = base_user.lower()
                if key not in head_by_key:
                    errors.append(
                        f"CONTRIBUTORS.md removes or renames existing contributor '{base_user}'. "
                        "Preserve existing entries or apply the 'allow-contributor-edit' label for intentional corrections."
                    )
                elif head_by_key[key] != base_line:
                    errors.append(
                        f"CONTRIBUTORS.md modifies existing entry for '{base_user}' "
                        f"('{base_line}' -> '{head_by_key[key]}'). "
                        "Preserve existing entries or apply the 'allow-contributor-edit' label for intentional corrections."
                    )
    elif lower_labels & ALLOW_CONTRIBUTOR_EDIT_LABELS:
        notes.append("Existing CONTRIBUTORS.md edit check bypassed via 'allow-contributor-edit' label.")

    return errors, notes


def check_forbidden_paths(changed_files: Sequence[ChangedFile]) -> list[str]:
    """Fail if the PR diff introduces or modifies files in forbidden generated directories."""
    errors: list[str] = []
    for item in changed_files:
        code = item.status_code
        if code == "D":
            continue
        norm_path = item.path.replace("\\", "/")
        if any(norm_path.startswith(prefix) for prefix in FORBIDDEN_ALL_CHANGES_DIRS):
            errors.append(
                f"Forbidden generated/local path in PR diff ({item.status}): '{norm_path}'. "
                "Remove tracked files under demo/, dist/, or build/."
            )
            continue
        if any(norm_path.startswith(prefix) for prefix in FORBIDDEN_NEW_ONLY_DIRS):
            if code in ("A", "C", "R"):
                errors.append(
                    f"Newly added file in forbidden directory '{norm_path}' ({item.status}). "
                    "Do not commit new local files under audit/."
                )
    return errors


def _parse_labels(raw_labels: str | None) -> set[str]:
    if not raw_labels:
        return set()
    raw = raw_labels.strip()
    if not raw:
        return set()
    if raw.startswith("["):
        parsed = json.loads(raw)
        if not isinstance(parsed, list):
            raise ValueError("Labels JSON must be a list of strings.")
        return {str(item) for item in parsed}
    return {part.strip() for part in raw.split(",") if part.strip()}


def run_checks(
    repo_root: Path,
    base_ref: str,
    head_ref: str,
    labels: set[str],
) -> HygieneResult:
    """Execute all PR hygiene checks against a Git repository."""
    changed_files = get_changed_files(repo_root, base_ref, head_ref)
    errors: list[str] = []
    notes: list[str] = [f"Inspected {len(changed_files)} changed file(s) ({base_ref}...{head_ref})."]

    pyproject_head = read_git_file(repo_root, head_ref, "pyproject.toml")
    version_head = read_git_file(repo_root, head_ref, "src/buttress/version.py")
    errors.extend(check_version_consistency(pyproject_head, version_head))

    changelog_head = read_git_file(repo_root, head_ref, "CHANGELOG.md")
    changelog_base = read_git_file(repo_root, base_ref, "CHANGELOG.md")
    cl_errors, cl_notes = check_changelog(changelog_head, changelog_base, changed_files, labels)
    errors.extend(cl_errors)
    notes.extend(cl_notes)

    contrib_head = read_git_file(repo_root, head_ref, "CONTRIBUTORS.md")
    contrib_base = read_git_file(repo_root, base_ref, "CONTRIBUTORS.md")
    ct_errors, ct_notes = check_contributors(contrib_head, contrib_base, labels)
    errors.extend(ct_errors)
    notes.extend(ct_notes)

    errors.extend(check_forbidden_paths(changed_files))

    return HygieneResult(errors=errors, notes=notes)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Buttress PR hygiene checks.")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd(), help="Path to Git repository root.")
    parser.add_argument("--base", required=True, help="Base Git ref or SHA (e.g., origin/main).")
    parser.add_argument("--head", default="HEAD", help="Head Git ref or SHA (default: HEAD).")
    parser.add_argument(
        "--labels",
        default=os.environ.get("PR_LABELS", ""),
        help="PR labels as JSON array or comma-separated string (defaults to $PR_LABELS).",
    )
    args = parser.parse_args(argv)

    try:
        labels = _parse_labels(args.labels)
        result = run_checks(args.repo_root.resolve(), args.base, args.head, labels)
    except Exception as exc:
        print(f"PR hygiene check failed to run: {exc}", file=sys.stderr)
        return 2

    for note in result.notes:
        print(f"[info] {note}")

    if result.errors:
        print(f"\nPR hygiene check found {len(result.errors)} error(s):", file=sys.stderr)
        for err in result.errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print("\nPR hygiene checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
