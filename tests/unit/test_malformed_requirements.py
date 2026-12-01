"""Malformed requirement strings must not be recorded by the regex name fallback (issue #54)."""

from __future__ import annotations

from pathlib import Path

import pytest

from buttress.analysis import manifest_parser
from buttress.analysis.manifest_parser import ManifestParser
from buttress.domain.exceptions import ManifestParseError

BAD = ["requests>>=2", "requests=>2", "requests>="]


def _write(tmp_path: Path, kind: str, req: str) -> Path:
    if kind == "pyproject":
        p = tmp_path / "pyproject.toml"
        p.write_text(f'[project]\nname = "x"\nversion = "0"\ndependencies = ["{req}"]\n')
    elif kind == "requirements":
        p = tmp_path / "requirements.txt"
        p.write_text(f"{req}\n")
    else:
        p = tmp_path / "setup.cfg"
        p.write_text(f"[options]\ninstall_requires =\n    {req}\n")
    return p


@pytest.mark.parametrize("req", BAD)
@pytest.mark.parametrize("kind", ["pyproject", "requirements", "setup"])
def test_malformed_requirement_is_rejected(tmp_path, kind, req):
    path = _write(tmp_path, kind, req)
    with pytest.raises(ManifestParseError) as exc:
        ManifestParser(tmp_path).parse_file(path)
    assert req in str(exc.value)


@pytest.mark.parametrize("kind", ["pyproject", "requirements", "setup"])
def test_valid_requirement_still_parses(tmp_path, kind):
    path = _write(tmp_path, kind, "requests[socks]>=2; python_version>='3.8'")
    deps = ManifestParser(tmp_path).parse_file(path)
    assert "requests" in deps.production


def test_fallback_regex_used_only_when_packaging_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(manifest_parser, "Requirement", None)
    assert ManifestParser(tmp_path)._extract_req_name("requests>=") == "requests"
