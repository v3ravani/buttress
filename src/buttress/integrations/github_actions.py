"""GitHub Actions workflow command and step annotation generator.

Produces workflow annotations (::error, ::warning, ::notice) matching GitHub's specification
with strict property value escaping and workspace-relative paths.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Sequence

from buttress.domain.finding import Finding, Severity


def escape_property_value(val: str) -> str:
    """Escape special characters for GitHub Actions workflow command properties."""
    return (
        val.replace("%", "%25")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
        .replace(":", "%3A")
        .replace(",", "%2C")
    )


def escape_data(val: str) -> str:
    """Escape message text for GitHub Actions workflow commands."""
    return val.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def format_github_annotation(
    finding: Finding,
    project_root: Optional[Path] = None,
) -> str:
    """Format a single Finding as a GitHub Actions workflow annotation string."""
    command = "error"
    if finding.severity == Severity.WARNING:
        command = "warning"
    elif finding.severity in (Severity.INFO, Severity.HINT):
        command = "notice"

    params: list[str] = []

    if finding.location:
        path_to_show = finding.location.file_path
        if project_root:
            try:
                path_to_show = path_to_show.resolve().relative_to(project_root.resolve())
            except ValueError:
                pass
        params.append(f"file={escape_property_value(path_to_show.as_posix())}")
        params.append(f"line={max(1, finding.location.line)}")
        params.append(f"col={max(1, (finding.location.column or 0) + 1)}")
        if finding.location.end_line:
            params.append(f"endLine={max(1, finding.location.end_line)}")
        if finding.location.end_column is not None:
            params.append(f"endColumn={max(1, finding.location.end_column + 1)}")

    title = f"Buttress [{finding.contract_type}] {finding.rule_name}"
    params.append(f"title={escape_property_value(title)}")

    params_str = f" {','.join(params)}" if params else ""
    escaped_message = escape_data(finding.message)

    return f"::{command}{params_str}::{escaped_message}"


def format_github_annotations(
    findings: Sequence[Finding],
    project_root: Optional[Path] = None,
) -> str:
    """Format a sequence of findings as newline-separated GitHub Actions workflow annotations."""
    return "\n".join(format_github_annotation(f, project_root) for f in findings)

