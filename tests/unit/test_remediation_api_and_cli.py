"""Unit tests for REST API endpoints and CLI commands of the auto-remediation engine."""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from buttress.api.project import Project
from buttress.cli.entrypoint import cli
from buttress.server.api.handlers import register_api_routes
from buttress.server.router import Request, Router


@pytest.fixture
def repo_with_violation(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    pkg = root / "src" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "service.py").write_text("import pkg.forbidden_module\n\ndef run():\n    return 1\n", encoding="utf-8")
    (pkg / "forbidden_module.py").write_text("def secret():\n    return 42\n", encoding="utf-8")

    cfg = root / "buttress.toml"
    cfg.write_text(
        '[project]\nname = "repo"\nsource_roots = ["src"]\n\n'
        '[[contracts]]\n'
        'name = "NoForbidden"\n'
        'type = "forbidden"\n'
        'source_modules = ["pkg.service"]\n'
        'forbidden_modules = ["pkg.forbidden_module"]\n',
        encoding="utf-8",
    )
    return root


def test_rest_api_remediations(repo_with_violation: Path):
    project = Project.open(repo_with_violation)
    router = Router()
    register_api_routes(router, project)

    # 1. GET /api/v1/remediations/rules
    req = Request(method="GET", path="/api/v1/remediations/rules", query_params={}, headers={}, body_bytes=b"")
    res = router.dispatch(req)
    assert res.status_code == 200
    data = json.loads(res.body.decode("utf-8"))
    assert data["count"] >= 6
    assert any(r["rule_id"] == "remove_unused_forbidden_import" for r in data["rules"])

    # 2. GET /api/v1/remediations/plan
    req = Request(method="GET", path="/api/v1/remediations/plan", query_params={"scope": ["project"]}, headers={}, body_bytes=b"")
    res = router.dispatch(req)
    assert res.status_code == 200
    plan_data = json.loads(res.body.decode("utf-8"))
    assert plan_data["total_proposals"] == 1
    assert plan_data["eligible_proposals_count"] == 1
    finding_id = plan_data["proposals"][0]["finding_id"]

    # 3. GET /api/v1/remediations/preview/{finding_id}
    req = Request(
        method="GET",
        path=f"/api/v1/remediations/preview/{finding_id}",
        query_params={},
        headers={},
        body_bytes=b"",
        path_params={"finding_id": finding_id},
    )
    res = router.dispatch(req)
    assert res.status_code == 200
    prev_data = json.loads(res.body.decode("utf-8"))
    assert prev_data["fixability"] == "automatic"
    assert prev_data["diff"] is not None

    # 4. POST /api/v1/remediations/apply
    apply_payload = json.dumps({"finding_id": finding_id}).encode("utf-8")
    req = Request(method="POST", path="/api/v1/remediations/apply", query_params={}, headers={}, body_bytes=apply_payload)
    res = router.dispatch(req)
    assert res.status_code == 200
    apply_data = json.loads(res.body.decode("utf-8"))
    assert apply_data["status"] == "applied"
    assert apply_data["verification"]["passed"] is True
    tx_id = apply_data["transaction"]["tx_id"]

    # 5. GET /api/v1/remediations/history
    req = Request(method="GET", path="/api/v1/remediations/history", query_params={}, headers={}, body_bytes=b"")
    res = router.dispatch(req)
    assert res.status_code == 200
    hist_data = json.loads(res.body.decode("utf-8"))
    assert hist_data["count"] >= 1
    assert hist_data["transactions"][0]["tx_id"] == tx_id

    # 6. POST /api/v1/remediations/undo
    undo_payload = json.dumps({"tx_id": tx_id}).encode("utf-8")
    req = Request(method="POST", path="/api/v1/remediations/undo", query_params={}, headers={}, body_bytes=undo_payload)
    res = router.dispatch(req)
    assert res.status_code == 200
    undo_data = json.loads(res.body.decode("utf-8"))
    assert undo_data["status"] == "rolled_back"
    assert undo_data["transaction"]["rolled_back"] is True

    # 7. POST /api/v1/remediations/undo duplicate call returns 400 error
    res_dup = router.dispatch(req)
    assert res_dup.status_code == 400
    dup_data = json.loads(res_dup.body.decode("utf-8"))
    assert "already been rolled back" in dup_data["error"]["message"]


def test_cli_fix_commands(repo_with_violation: Path):
    runner = CliRunner()

    # buttress fix --list
    res = runner.invoke(cli, ["--root", str(repo_with_violation), "fix", "--list"])
    assert res.exit_code == 0, f"STDOUT: {res.output}\nEXC: {res.exception}"
    assert "Architectural Remediation Inventory" in res.output
    assert "Automatic" in res.output

    # buttress fix --preview
    res = runner.invoke(cli, ["--root", str(repo_with_violation), "fix", "--preview"])
    assert res.exit_code == 0
    assert "Proposed Architectural Fixes" in res.output
    assert "-import pkg.forbidden_module" in res.output

    # buttress fix --apply -y
    res = runner.invoke(cli, ["--root", str(repo_with_violation), "fix", "--apply", "-y"])
    assert res.exit_code == 0
    assert "Transaction applied" in res.output
    assert "Verification Passed" in res.output

    # buttress fix --history
    res = runner.invoke(cli, ["--root", str(repo_with_violation), "fix", "--history"])
    assert res.exit_code == 0
    assert "Remediation Transaction History" in res.output
    assert "Active" in res.output

    # Extract tx_id from history output using regex
    import re
    match = re.search(r"tx_[0-9a-zA-Z_]+", res.output)
    assert match is not None
    tx_id = match.group(0)

    # buttress fix --undo
    res = runner.invoke(cli, ["--root", str(repo_with_violation), "fix", "--undo", tx_id])
    assert res.exit_code == 0, f"STDOUT: {res.output}\nEXC: {res.exception}"
    assert "Rollback successful" in res.output


def test_cli_fix_list_all_applies(repo_with_violation: Path):
    runner = CliRunner()
    res = runner.invoke(cli, ["--root", str(repo_with_violation), "fix", "--list", "--all", "-y"])
    assert res.exit_code == 0, f"STDOUT: {res.output}\nEXC: {res.exception}"
    assert "Architectural Remediation Inventory" in res.output
    assert "Transaction applied" in res.output
    service_src = (repo_with_violation / "src" / "pkg" / "service.py").read_text(encoding="utf-8")
    assert "forbidden_module" not in service_src


@pytest.mark.parametrize(
    "args",
    [
        ["fix", "--scope", "file"],
        ["fix", "--scope", "FILE"],
        ["fix", "--scope", "file", "--file", "   "],
    ],
)
def test_cli_fix_file_scope_requires_file(repo_with_violation: Path, args: list[str]):
    runner = CliRunner()

    res = runner.invoke(
        cli,
        ["--root", str(repo_with_violation), *args],
    )

    assert res.exit_code == 2
    assert "--scope file requires the --file option." in res.output


@pytest.mark.parametrize(
    "args",
    [
        ["fix", "--scope", "contract"],
        ["fix", "--scope", "CONTRACT"],
        ["fix", "--scope", "contract", "--contract", "   "],
    ],
)
def test_cli_fix_contract_scope_requires_contract(repo_with_violation: Path, args: list[str]):
    runner = CliRunner()

    res = runner.invoke(
        cli,
        ["--root", str(repo_with_violation), *args],
    )

    assert res.exit_code == 2
    assert "--scope contract requires the --contract option." in res.output


def test_cli_fix_shows_conflicts_without_eligible_proposals(
    repo_with_violation: Path,
):
    from unittest.mock import patch

    from buttress.remediation.models import (
        FileEdit,
        FixabilityStatus,
        RemediationPlan,
        RemediationProposal,
        RemediationScope,
        SafetyClassification,
    )

    blocked_proposal = RemediationProposal(
        proposal_id="p_blocked",
        finding_id="f_blocked",
        rule_id="r_blocked",
        rule_name="Blocked Rule",
        fixability=FixabilityStatus.AUTOMATIC,
        safety=SafetyClassification.SAFE,
        explanation="This fix is blocked.",
        file_path="src/pkg/service.py",
        edits=(FileEdit(Path("src/pkg/service.py"), 1, 0, 1, 1, "", "x"),),
        blocked_reason="Fix blocked due to conflict.",
    )

    plan = RemediationPlan(
        plan_id="plan_conflict",
        created_at=0.0,
        scope=RemediationScope.PROJECT,
        proposals=(blocked_proposal,),
        conflicts=("Two proposed fixes overlap.",),
    )

    with patch(
        "buttress.api.project.Project.evaluate_remediations",
        return_value=plan,
    ):
        res = CliRunner().invoke(
            cli,
            ["--root", str(repo_with_violation), "fix", "--preview"],
        )

    assert res.exit_code == 0, res.output
    assert "Warnings / Conflicts Detected:" in res.output
    assert "Two proposed fixes overlap." in res.output
    assert "No automatically fixable violations" in res.output


def test_rest_api_remediations_return_422_on_strict_unresolved_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("BUTTRESS_STRICT", raising=False)

    root = tmp_path / "strict_repo"
    pkg = root / "src" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "app.py").write_text("import pkg.nonexistent_ghost_mod\n", encoding="utf-8")
    (root / "buttress.toml").write_text(
        'strict = true\n'
        'source_roots = ["src"]\n'
        'project_packages = ["pkg"]\n',
        encoding="utf-8",
    )

    project = Project.open(root)
    assert project.config.strict is True
    router = Router()
    register_api_routes(router, project)

    requests = [
        Request(method="GET", path="/api/v1/remediations/plan", query_params={}, headers={}, body_bytes=b""),
        Request(
            method="GET",
            path="/api/v1/remediations/preview/f1",
            query_params={},
            headers={},
            body_bytes=b"",
            path_params={"finding_id": "f1"},
        ),
        Request(method="POST", path="/api/v1/remediations/apply", query_params={}, headers={}, body_bytes=b"{}"),
        Request(
            method="POST",
            path="/api/v1/remediations/apply",
            query_params={},
            headers={},
            body_bytes=json.dumps({"finding_id": "f1"}).encode("utf-8"),
        ),
    ]

    for req in requests:
        res = router.dispatch(req)
        assert res is not None
        assert res.status_code == 422
        payload = json.loads(res.body.decode("utf-8"))
        assert payload["error"]["code"] == "ANALYSIS_INCOMPLETE"
        assert payload["error"]["message"].startswith("Analysis incomplete:")
        assert "pkg.nonexistent_ghost_mod" in payload["error"]["message"]

    # Existing validation mappings remain intact
    bad_scope_res = router.dispatch(
        Request(
            method="GET",
            path="/api/v1/remediations/plan",
            query_params={"scope": ["invalid_scope"]},
            headers={},
            body_bytes=b"",
        )
    )
    assert bad_scope_res is not None
    assert bad_scope_res.status_code == 400

    bad_json_res = router.dispatch(
        Request(method="POST", path="/api/v1/remediations/apply", query_params={}, headers={}, body_bytes=b"{bad")
    )
    assert bad_json_res is not None
    assert bad_json_res.status_code == 400


def test_rest_api_remediation_preview_missing_finding_returns_404(repo_with_violation: Path) -> None:
    project = Project.open(repo_with_violation)
    router = Router()
    register_api_routes(router, project)

    res = router.dispatch(
        Request(
            method="GET",
            path="/api/v1/remediations/preview/nonexistent-id",
            query_params={},
            headers={},
            body_bytes=b"",
            path_params={"finding_id": "nonexistent-id"},
        )
    )
    assert res is not None
    assert res.status_code == 404
    payload = json.loads(res.body.decode("utf-8"))
    assert payload["error"]["code"] == "NOT_FOUND"


def test_cli_apply_yes_skips_unsafe_proposals(repo_with_violation: Path):
    runner = CliRunner()

    service_file = repo_with_violation / "src" / "pkg" / "service.py"

    original_content = (
        "import pkg.forbidden_module\n\n"
        "def run():\n"
        "    return pkg.forbidden_module.secret()\n"
    )

    service_file.write_text(original_content, encoding="utf-8")

    # Preview the non-SAFE proposal
    res = runner.invoke(
        cli, ["--root", str(repo_with_violation), "fix", "--preview"]
    )
    assert res.exit_code == 0
    assert "+    import pkg.forbidden_module" in res.output

    # Attempt to apply the fix without explicit approval
    res = runner.invoke(
        cli, ["--root", str(repo_with_violation), "fix", "--apply", "-y"]
    )

    # Verify successful execution and safety gate activation
    assert res.exit_code == 0
    assert "Safety Gate" in res.output

    # Verify that the non-SAFE fix was not applied
    assert service_file.read_text(encoding="utf-8") == original_content


@pytest.mark.parametrize("mode_flag", ["--apply", "--all"])
def test_cli_non_interactive_applies_only_safe_from_mixed_plan(
    repo_with_violation: Path, mode_flag: str
) -> None:
    from unittest.mock import Mock, patch

    from buttress.remediation.models import (
        FileEdit,
        FixabilityStatus,
        RemediationPlan,
        RemediationProposal,
        RemediationScope,
        SafetyClassification,
        VerificationStatus,
    )

    safe_prop = RemediationProposal(
        proposal_id="p_safe",
        finding_id="f_safe",
        rule_id="r_safe",
        rule_name="Safe Rule",
        fixability=FixabilityStatus.AUTOMATIC,
        safety=SafetyClassification.SAFE,
        explanation="safe fix",
        file_path="src/pkg/service.py",
        edits=(FileEdit(Path("src/pkg/service.py"), 1, 0, 1, 1, "", "x"),),
    )
    unsafe_prop = RemediationProposal(
        proposal_id="p_unsafe",
        finding_id="f_unsafe",
        rule_id="r_unsafe",
        rule_name="Unsafe Rule",
        fixability=FixabilityStatus.AUTOMATIC,
        safety=SafetyClassification.POTENTIAL_BEHAVIORAL_CHANGE,
        explanation="risky fix",
        file_path="src/pkg/service.py",
        edits=(FileEdit(Path("src/pkg/service.py"), 2, 0, 2, 1, "", "y"),),
    )
    plan = RemediationPlan(
        plan_id="plan_mixed",
        created_at=0.0,
        scope=RemediationScope.PROJECT,
        proposals=(safe_prop, unsafe_prop),
        conflicts=(),
    )
    record = Mock(tx_id="tx_mixed", modified_files=("src/pkg/service.py",))
    verif = Mock(status=VerificationStatus.SUCCESS, message="ok", new_violations=())

    with (
        patch("buttress.api.project.Project.evaluate_remediations", return_value=plan),
        patch("buttress.api.project.Project.apply_remediations", return_value=(record, verif)) as mock_apply,
    ):
        res = CliRunner().invoke(cli, ["--root", str(repo_with_violation), "fix", mode_flag, "-y"])

    assert res.exit_code == 0, res.output
    assert "Safety Gate" in res.output
    mock_apply.assert_called_once_with(plan=plan, proposal_ids=["p_safe"])


def test_cli_apply_interactive_confirmation_allows_unsafe(repo_with_violation: Path) -> None:
    service_file = repo_with_violation / "src" / "pkg" / "service.py"
    original_content = (
        "import pkg.forbidden_module\n\n"
        "def run():\n"
        "    return pkg.forbidden_module.secret()\n"
    )
    service_file.write_text(original_content, encoding="utf-8")

    res = CliRunner().invoke(
        cli,
        ["--root", str(repo_with_violation), "fix", "--apply"],
        input="y\n",
    )
    assert "Safety Gate" in res.output
    assert "Transaction applied:" in res.output
    assert "    import pkg.forbidden_module" in service_file.read_text(encoding="utf-8")
    # Post-fix verification returns exit 1 because lazy import still triggers the forbidden contract
    assert res.exit_code == 1


def test_cli_fix_escapes_rich_markup_in_dynamic_values(repo_with_violation: Path) -> None:
    """Bracketed proposal and verification text must render literally."""
    from unittest.mock import Mock, patch

    from buttress.remediation.models import (
        FileEdit,
        FixabilityStatus,
        RemediationPlan,
        RemediationProposal,
        RemediationScope,
        SafetyClassification,
        VerificationStatus,
    )

    proposal = RemediationProposal(
        proposal_id="p_markup",
        finding_id="[finding-1]",
        rule_id="r_markup",
        rule_name="Rule [alpha]",
        fixability=FixabilityStatus.AUTOMATIC,
        safety=SafetyClassification.SAFE,
        explanation="Keep [bold]literal[/bold] and [/tag] text",
        file_path="src/[pkg]/service.py",
        edits=(FileEdit(Path("src/pkg/service.py"), 1, 0, 1, 1, "", "x"),),
    )
    plan = RemediationPlan(
        plan_id="plan_markup",
        created_at=0.0,
        scope=RemediationScope.PROJECT,
        proposals=(proposal,),
        conflicts=(),
    )
    record = Mock(tx_id="tx_[1]", modified_files=("src/[pkg]/service.py",))
    verif = Mock(
        status=VerificationStatus.FAILED,
        message="Still [violation_remains] in [pkg]",
        new_violations=(),
    )

    with (
        patch("buttress.api.project.Project.evaluate_remediations", return_value=plan),
        patch("buttress.api.project.Project.apply_remediations", return_value=(record, verif)),
    ):
        runner = CliRunner(env={"COLUMNS": "200"})
        res_list = runner.invoke(cli, ["--root", str(repo_with_violation), "fix", "--list"])
        res_preview = runner.invoke(
            cli, ["--root", str(repo_with_violation), "fix", "--preview"]
        )
        res_apply = runner.invoke(
            cli, ["--root", str(repo_with_violation), "fix", "--apply", "-y"]
        )

    assert res_list.exit_code == 0, res_list.output
    assert "[finding-1]" in res_list.output
    assert "[/tag]" in res_list.output
    assert "src/[pkg]/service.py" in res_list.output
    assert res_preview.exit_code == 0, res_preview.output
    assert "[bold]literal[/bold]" in res_preview.output
    assert res_apply.exit_code == 1, res_apply.output
    assert "Verification Alert [failed]:" in res_apply.output
    assert "[violation_remains]" in res_apply.output
