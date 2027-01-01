"""Unit tests for scripts/check_pr_hygiene.py."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest


def _load_hygiene_module() -> ModuleType:
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "check_pr_hygiene.py"
    spec = importlib.util.spec_from_file_location("check_pr_hygiene", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["check_pr_hygiene"] = mod
    spec.loader.exec_module(mod)
    return mod


hygiene = _load_hygiene_module()

BASE_CHANGELOG = """# Changelog

## [Unreleased]

### Fixed
- Existing unreleased fix.

## [0.3.0] - 2026-12-27

### Added
- Released feature.
"""

BASE_CONTRIBUTORS = """# Contributors

## Contributor List

- [v3ravani](https://github.com/v3ravani) (Repository Owner)
- [alice](https://github.com/alice)
- [charlie](https://github.com/charlie)
"""


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Tester")
    _git(repo, "config", "user.email", "tester@example.com")

    (repo / "pyproject.toml").write_text('[project]\nname = "buttress"\nversion = "0.3.0"\n', encoding="utf-8")
    ver_dir = repo / "src" / "buttress"
    ver_dir.mkdir(parents=True)
    (ver_dir / "version.py").write_text('__version__ = "0.3.0"\n', encoding="utf-8")
    (repo / "CHANGELOG.md").write_text(BASE_CHANGELOG, encoding="utf-8")
    (repo / "CONTRIBUTORS.md").write_text(BASE_CONTRIBUTORS, encoding="utf-8")
    (repo / "audit").mkdir()
    (repo / "audit" / "existing.md").write_text("historical audit doc\n", encoding="utf-8")

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base commit")
    base_sha = _git(repo, "rev-parse", "HEAD")
    return repo, base_sha


class TestVersionConsistency:
    def test_matching_versions_pass(self) -> None:
        assert (
            hygiene.check_version_consistency(
                '[project]\nname = "buttress"\nversion = "1.2.3"\n',
                '__version__: str = "1.2.3"\n',
            )
            == []
        )

    def test_mismatched_versions_fail(self) -> None:
        errors = hygiene.check_version_consistency(
            '[project]\nversion = "1.2.3"\n',
            '__version__ = "1.2.4"\n',
        )
        assert len(errors) == 1
        assert "1.2.3" in errors[0] and "1.2.4" in errors[0]

    def test_malformed_or_missing_version_fails(self) -> None:
        assert hygiene.check_version_consistency('[project]\nname = "buttress"\n', '__version__ = "0.3.0"\n')
        assert hygiene.check_version_consistency('[project]\nversion = "0.3.0"\n', 'VERSION = "0.3.0"\n')
        assert hygiene.check_version_consistency('[project]\nversion = "0.3.0"\n', '__version__ = get_ver()\n')
        assert hygiene.check_version_consistency("not valid [toml", '__version__ = "0.3.0"\n')
        assert hygiene.check_version_consistency(None, '__version__ = "0.3.0"\n')
        assert hygiene.check_version_consistency('[project]\nversion = "0.3.0"\n', None)


class TestChangelogChecks:
    def test_valid_changelog_with_new_entry_passes(self) -> None:
        head = BASE_CHANGELOG.replace("- Existing unreleased fix.", "- Existing unreleased fix.\n- New fix.")
        changed = [hygiene.ChangedFile(status="M", path="src/buttress/cli.py")]
        errors, _notes = hygiene.check_changelog(head, BASE_CHANGELOG, changed, set())
        assert errors == []

    def test_missing_unreleased_section_fails(self) -> None:
        changed = [hygiene.ChangedFile(status="M", path="docs/cli.md")]
        errors, _notes = hygiene.check_changelog("# Changelog\n\n## [0.3.0] - 2026-12-27\n", None, changed, set())
        assert any("[Unreleased]" in err for err in errors)

    def test_unreleased_after_release_fails(self) -> None:
        bad = "# Changelog\n\n## [0.3.0] - 2026-12-27\n- Released.\n\n## [Unreleased]\n- Late.\n"
        errors, _notes = hygiene.check_changelog(bad, None, [], set())
        assert any("before released versions" in err for err in errors)

    def test_src_change_without_changelog_update_fails(self) -> None:
        changed = [hygiene.ChangedFile(status="M", path="src/buttress/cli.py")]
        errors, _notes = hygiene.check_changelog(BASE_CHANGELOG, BASE_CHANGELOG, changed, set())
        assert len(errors) == 1
        assert "no-changelog" in errors[0]

    def test_ci_only_and_skip_label_do_not_require_entry(self) -> None:
        ci_change = [hygiene.ChangedFile(status="M", path=".github/workflows/ci.yml")]
        errors, _notes = hygiene.check_changelog(BASE_CHANGELOG, BASE_CHANGELOG, ci_change, set())
        assert errors == []

        src_change = [hygiene.ChangedFile(status="M", path="src/buttress/cli.py")]
        errors, _notes = hygiene.check_changelog(BASE_CHANGELOG, BASE_CHANGELOG, src_change, {"no-changelog"})
        assert errors == []

    def test_fenced_unreleased_heading_is_ignored(self) -> None:
        bad = "# Changelog\n\n```markdown\n## [Unreleased]\n```\n\n## [0.3.0] - 2026-12-27\n"
        errors, _notes = hygiene.check_changelog(bad, None, [], set())
        assert any("missing an '## [Unreleased]'" in err for err in errors)


class TestContributorsChecks:
    def test_sorted_addition_passes(self) -> None:
        head = BASE_CONTRIBUTORS.replace(
            "- [charlie](https://github.com/charlie)\n",
            "- [Bob](https://github.com/Bob)\n- [charlie](https://github.com/charlie)\n",
        )
        errors, _notes = hygiene.check_contributors(head, BASE_CONTRIBUTORS, set())
        assert errors == []

    def test_unsorted_entries_fail(self) -> None:
        bad = BASE_CONTRIBUTORS.replace(
            "- [alice](https://github.com/alice)\n- [charlie](https://github.com/charlie)\n",
            "- [charlie](https://github.com/charlie)\n- [alice](https://github.com/alice)\n",
        )
        errors, _notes = hygiene.check_contributors(bad, None, set())
        assert any("sorted alphabetically" in err for err in errors)

    def test_duplicate_entries_fail(self) -> None:
        bad = BASE_CONTRIBUTORS + "- [Alice](https://github.com/Alice)\n"
        errors, _notes = hygiene.check_contributors(bad, None, set())
        assert any("duplicate" in err for err in errors)

    def test_removing_or_modifying_existing_contributor_fails(self) -> None:
        removed = BASE_CONTRIBUTORS.replace("- [alice](https://github.com/alice)\n", "")
        errors, _notes = hygiene.check_contributors(removed, BASE_CONTRIBUTORS, set())
        assert any("removes or renames existing contributor 'alice'" in err for err in errors)

        modified = BASE_CONTRIBUTORS.replace(
            "- [alice](https://github.com/alice)",
            "- [alice](https://github.com/alice/)",
        )
        errors, _notes = hygiene.check_contributors(modified, BASE_CONTRIBUTORS, set())
        assert any("modifies existing entry for 'alice'" in err for err in errors)

    def test_allow_contributor_edit_label_permits_intentional_fix(self) -> None:
        modified = BASE_CONTRIBUTORS.replace(
            "- [alice](https://github.com/alice)",
            "- [alice](https://github.com/alice/)",
        )
        errors, _notes = hygiene.check_contributors(modified, BASE_CONTRIBUTORS, {"allow-contributor-edit"})
        assert errors == []

    def test_owner_must_be_first_and_urls_must_match(self) -> None:
        wrong_order = """# Contributors
## Contributor List
- [alice](https://github.com/alice)
- [v3ravani](https://github.com/v3ravani) (Repository Owner)
"""
        errors, _notes = hygiene.check_contributors(wrong_order, None, set())
        assert any("repository owner 'v3ravani' first" in err for err in errors)

        mismatch = BASE_CONTRIBUTORS + "- [david](https://github.com/otheruser)\n"
        errors, _notes = hygiene.check_contributors(mismatch, BASE_CONTRIBUTORS, set())
        assert any("mismatched display name" in err for err in errors)


class TestForbiddenPaths:
    @pytest.mark.parametrize("path", ["demo/app.py", "dist/buttress-0.3.0.whl", "build/lib/a.py", "audit/new.md"])
    def test_added_forbidden_files_fail(self, path: str) -> None:
        errors = hygiene.check_forbidden_paths([hygiene.ChangedFile(status="A", path=path)])
        assert len(errors) == 1
        assert path in errors[0]

    def test_rename_into_forbidden_dir_fails_but_delete_and_rename_out_pass(self) -> None:
        into = hygiene.check_forbidden_paths([hygiene.ChangedFile(status="R100", path="dist/out.whl", old_path="out.whl")])
        assert len(into) == 1
        out = hygiene.check_forbidden_paths([hygiene.ChangedFile(status="R100", path="docs/note.md", old_path="audit/existing.md")])
        assert out == []
        deleted = hygiene.check_forbidden_paths([hygiene.ChangedFile(status="D", path="demo/old.py")])
        assert deleted == []

    def test_modifying_existing_tracked_audit_file_is_allowed(self) -> None:
        assert hygiene.check_forbidden_paths([hygiene.ChangedFile(status="M", path="audit/existing.md")]) == []
        assert len(hygiene.check_forbidden_paths([hygiene.ChangedFile(status="M", path="demo/app.py")])) == 1


class TestEndToEndGitIntegration:
    def test_run_checks_valid_feature_branch(self, tmp_path: Path) -> None:
        repo, base_sha = _init_repo(tmp_path)
        (repo / "src" / "buttress" / "feature.py").write_text("VALUE = 1\n", encoding="utf-8")
        (repo / "CHANGELOG.md").write_text(
            BASE_CHANGELOG.replace("- Existing unreleased fix.", "- Existing unreleased fix.\n- Add feature."),
            encoding="utf-8",
        )
        (repo / "CONTRIBUTORS.md").write_text(
            BASE_CONTRIBUTORS.replace(
                "- [charlie](https://github.com/charlie)\n",
                "- [bob](https://github.com/bob)\n- [charlie](https://github.com/charlie)\n",
            ),
            encoding="utf-8",
        )
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "feat: add feature")
        head_sha = _git(repo, "rev-parse", "HEAD")

        result = hygiene.run_checks(repo, base_sha, head_sha, set())
        assert result.ok, f"Unexpected errors: {result.errors}"

    def test_run_checks_catches_multiple_violations(self, tmp_path: Path) -> None:
        repo, base_sha = _init_repo(tmp_path)
        (repo / "src" / "buttress" / "version.py").write_text('__version__ = "9.9.9"\n', encoding="utf-8")
        (repo / "audit" / "leak.md").write_text("oops\n", encoding="utf-8")
        (repo / "demo").mkdir()
        (repo / "demo" / "sample.py").write_text("print('hi')\n", encoding="utf-8")
        _git(repo, "add", "-f", "audit/leak.md", "demo/sample.py", "src/buttress/version.py")
        _git(repo, "commit", "-m", "bad pr")
        head_sha = _git(repo, "rev-parse", "HEAD")

        result = hygiene.run_checks(repo, base_sha, head_sha, set())
        assert not result.ok
        joined = "\n".join(result.errors)
        assert "Version mismatch" in joined
        assert "CHANGELOG.md" in joined
        assert "audit/leak.md" in joined
        assert "demo/sample.py" in joined

    def test_parse_name_status_z_handles_renames_and_copies(self) -> None:
        raw = "M\0src/a.py\0R100\0old/x.py\0new/y.py\0C090\0src/a.py\0audit/copy.py\0D\0demo/old.py\0"
        parsed = hygiene.parse_name_status_z(raw)
        assert parsed == [
            hygiene.ChangedFile(status="M", path="src/a.py"),
            hygiene.ChangedFile(status="R100", path="new/y.py", old_path="old/x.py"),
            hygiene.ChangedFile(status="C090", path="audit/copy.py", old_path="src/a.py"),
            hygiene.ChangedFile(status="D", path="demo/old.py"),
        ]
