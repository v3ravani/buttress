"""Integration test for RemediationService and PostFixVerifier on a real Python project."""

from pathlib import Path

import pytest

from buttress.api.project import Project
from buttress.remediation.models import FixabilityStatus, VerificationStatus


@pytest.fixture
def test_repo(tmp_path: Path):
    root = tmp_path / "sample_app"
    root.mkdir()

    # Source files
    pkg = root / "src" / "sample"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")

    # core.py has an unused import of forbidden.py
    (pkg / "core.py").write_text(
        "import sample.forbidden\n\n"
        "def run_core():\n"
        "    return 'core_ok'\n",
        encoding="utf-8",
    )

    (pkg / "forbidden.py").write_text(
        "def secret():\n"
        "    return 'secret'\n",
        encoding="utf-8",
    )

    # Configuration with forbidden contract
    cfg = root / "buttress.toml"
    cfg.write_text(
        '[project]\nname = "sample_app"\nsource_roots = ["src"]\n\n'
        '[[contracts]]\n'
        'name = "NoForbiddenInCore"\n'
        'type = "forbidden"\n'
        'source_modules = ["sample.core"]\n'
        'forbidden_modules = ["sample.forbidden"]\n',
        encoding="utf-8",
    )

    return root


def test_remediation_end_to_end_repair_and_verification(test_repo: Path):
    project = Project.open(test_repo)

    # 1. Check project: should fail with 1 violation
    active, _, summary = project.check()
    assert len(active) == 1
    assert active[0].rule_name == "NoForbiddenInCore"

    # 2. Evaluate remediations
    plan = project.evaluate_remediations(scope="project")
    assert plan.total_violations == 1
    assert len(plan.eligible_proposals) == 1

    prop = plan.eligible_proposals[0]
    assert prop.fixability == FixabilityStatus.AUTOMATIC
    assert prop.rule_id == "remove_unused_forbidden_import"
    assert prop.diff is not None
    assert "-import sample.forbidden" in prop.diff.unified_diff

    # 3. Apply remediation
    record, verif = project.apply_remediations(plan=plan)
    assert record.tx_id.startswith("tx_")
    assert verif.status == VerificationStatus.SUCCESS
    assert verif.passed
    assert len(verif.target_violations_resolved) == 1
    assert len(verif.new_violations) == 0

    # 4. Verify on-disk file was modified cleanly
    core_content = (test_repo / "src" / "sample" / "core.py").read_text(encoding="utf-8")
    assert "import sample.forbidden" not in core_content
    assert "def run_core():" in core_content

    # 5. Check project again: should pass with 0 active violations
    active_after, _, summary_after = project.check()
    assert len(active_after) == 0
    assert summary_after.passed

    # 6. Test rollback
    rollback_record, rollback_verif = project.rollback_remediation(record.tx_id)
    assert rollback_record.rolled_back

    # File should be restored
    restored_content = (test_repo / "src" / "sample" / "core.py").read_text(encoding="utf-8")
    assert "import sample.forbidden" in restored_content

    # Check project again: violation should be back
    active_reverted, _, _ = project.check()
    assert len(active_reverted) == 1


def test_service_create_plan_blocks_conflicting_proposals(test_repo: Path):
    """Verify that create_plan marks conflicting proposals as BLOCKED so Fix All cannot apply them."""
    from buttress.remediation.models import FileEdit, RemediationProposal, RemediationScope
    from buttress.remediation.rules.base import BaseRemediationRule
    from buttress.remediation.service import RemediationService

    service = RemediationService()

    # Create dummy finding
    from buttress.domain.finding import Finding, Severity
    from buttress.domain.module import SourceLocation

    f1 = Finding(
        id="f1",
        rule_name="rule1",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Violation 1",
        location=SourceLocation(file_path=Path("sample/core.py"), line=1, column=0),
    )
    f2 = Finding(
        id="f2",
        rule_name="rule2",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Violation 2",
        location=SourceLocation(file_path=Path("sample/core.py"), line=1, column=0),
    )

    class MockRuleA(BaseRemediationRule):
        rule_id = "rule_a"
        name = "Rule A"
        def can_remediate(self, f, ctx): return f.rule_name == "rule1"
        def evaluate(self, f, ctx):
            return RemediationProposal(
                proposal_id=f"prop_{f.id}_a",
                finding_id=f.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.AUTOMATIC,
                explanation="Fix A",
                file_path="sample/core.py",
                edits=(FileEdit(Path("sample/core.py"), start_line=1, start_col=0, end_line=3, end_col=0, replacement=""),),
            )

    class MockRuleB(BaseRemediationRule):
        rule_id = "rule_b"
        name = "Rule B"
        def can_remediate(self, f, ctx): return f.rule_name == "rule2"
        def evaluate(self, f, ctx):
            return RemediationProposal(
                proposal_id=f"prop_{f.id}_b",
                finding_id=f.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.AUTOMATIC,
                explanation="Fix B",
                file_path="sample/core.py",
                edits=(FileEdit(Path("sample/core.py"), start_line=2, start_col=0, end_line=4, end_col=0, replacement=""),),
            )

    service.registry.register(MockRuleA())
    service.registry.register(MockRuleB())

    class DummyProject:
        project_root = test_repo

    plan = service.create_plan(findings=[f1, f2], project=DummyProject(), scope=RemediationScope.PROJECT)
    assert plan.has_conflicts
    assert len(plan.conflicts) > 0

    # Conflicting proposals must be blocked with a reason
    for prop in plan.proposals:
        assert prop.fixability == FixabilityStatus.BLOCKED
        assert prop.blocked_reason is not None
        assert "Conflicting edits" in prop.blocked_reason

    # Eligible proposals for Fix All must be empty because all were conflicting!
    assert len(plan.eligible_proposals) == 0


def test_service_create_plan_deduplicates_identical_automatic_edits_across_equivalent_paths(
    test_repo: Path,
) -> None:
    """Distinct findings with identical edits on equivalent paths dedup cleanly without blocking."""
    from buttress.domain.finding import Finding, Severity
    from buttress.domain.module import SourceLocation
    from buttress.remediation.models import FileEdit, RemediationProposal, RemediationScope
    from buttress.remediation.rules.base import BaseRemediationRule
    from buttress.remediation.service import RemediationService

    f1 = Finding(
        id="f_dedup_1",
        rule_name="rule1",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Violation 1",
        location=SourceLocation(file_path=Path("a.py"), line=1, column=0),
    )
    f2 = Finding(
        id="f_dedup_2",
        rule_name="rule2",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Violation 2",
        location=SourceLocation(file_path=Path("sub/../a.py"), line=1, column=0),
    )

    class RulePlainPath(BaseRemediationRule):
        rule_id = "rule_plain"
        name = "Rule Plain"

        def can_remediate(self, f, ctx):
            return f.id == "f_dedup_1"

        def evaluate(self, f, ctx):
            return RemediationProposal(
                proposal_id="prop_plain",
                finding_id=f.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.AUTOMATIC,
                explanation="Remove import",
                file_path="a.py",
                edits=(FileEdit(Path("a.py"), 1, 0, 2, 0, ""),),
            )

    class RuleEquivalentPath(BaseRemediationRule):
        rule_id = "rule_equiv"
        name = "Rule Equivalent"

        def can_remediate(self, f, ctx):
            return f.id == "f_dedup_2"

        def evaluate(self, f, ctx):
            return RemediationProposal(
                proposal_id="prop_equiv",
                finding_id=f.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.AUTOMATIC,
                explanation="Remove import",
                file_path="sub/../a.py",
                edits=(FileEdit(Path("sub/../a.py"), 1, 0, 2, 0, ""),),
            )

    service = RemediationService()
    service.registry.register(RulePlainPath())
    service.registry.register(RuleEquivalentPath())

    class DummyProject:
        project_root = test_repo

    plan = service.create_plan(findings=[f1, f2], project=DummyProject(), scope=RemediationScope.PROJECT)
    assert not plan.has_conflicts
    assert plan.conflicts == ()
    assert len(plan.proposals) == 1
    assert plan.proposals[0].fixability == FixabilityStatus.AUTOMATIC
    assert len(plan.eligible_proposals) == 1


def test_service_create_plan_blocks_different_overlapping_edits_across_equivalent_paths(
    test_repo: Path,
) -> None:
    """Control test: distinct overlapping edits on equivalent paths are NOT deduplicated and are BLOCKED."""
    from buttress.domain.finding import Finding, Severity
    from buttress.domain.module import SourceLocation
    from buttress.remediation.models import FileEdit, RemediationProposal, RemediationScope
    from buttress.remediation.rules.base import BaseRemediationRule
    from buttress.remediation.service import RemediationService

    f1 = Finding(
        id="f_ctrl_1",
        rule_name="rule1",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Violation 1",
        location=SourceLocation(file_path=Path("a.py"), line=1, column=0),
    )
    f2 = Finding(
        id="f_ctrl_2",
        rule_name="rule2",
        contract_type="forbidden",
        severity=Severity.ERROR,
        message="Violation 2",
        location=SourceLocation(file_path=Path("sub/../a.py"), line=1, column=0),
    )

    class RuleInsertHeader(BaseRemediationRule):
        rule_id = "rule_header"
        name = "Rule Header"

        def can_remediate(self, f, ctx):
            return f.id == "f_ctrl_1"

        def evaluate(self, f, ctx):
            return RemediationProposal(
                proposal_id="prop_header",
                finding_id=f.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.AUTOMATIC,
                explanation="Insert header",
                file_path="a.py",
                edits=(FileEdit(Path("a.py"), 1, 0, 1, 0, "# header\n"),),
            )

    class RuleDeleteSpan(BaseRemediationRule):
        rule_id = "rule_delete"
        name = "Rule Delete"

        def can_remediate(self, f, ctx):
            return f.id == "f_ctrl_2"

        def evaluate(self, f, ctx):
            return RemediationProposal(
                proposal_id="prop_delete",
                finding_id=f.id,
                rule_id=self.rule_id,
                rule_name=self.name,
                fixability=FixabilityStatus.AUTOMATIC,
                explanation="Delete lines 1-2",
                file_path="sub/../a.py",
                edits=(FileEdit(Path("sub/../a.py"), 1, 0, 2, 0, ""),),
            )

    service = RemediationService()
    service.registry.register(RuleInsertHeader())
    service.registry.register(RuleDeleteSpan())

    class DummyProject:
        project_root = test_repo

    plan = service.create_plan(findings=[f1, f2], project=DummyProject(), scope=RemediationScope.PROJECT)
    assert plan.has_conflicts
    assert len(plan.conflicts) == 1
    assert len(plan.proposals) == 2
    assert all(p.fixability == FixabilityStatus.BLOCKED for p in plan.proposals)
    assert len(plan.eligible_proposals) == 0


def test_service_create_plan_file_filter_uses_exact_normalized_paths(test_repo: Path) -> None:
    """file_filter must match exact normalized paths without substring or lstrip('./') collisions."""
    from buttress.domain.finding import Finding, Severity
    from buttress.domain.module import SourceLocation
    from buttress.remediation.models import RemediationScope
    from buttress.remediation.service import RemediationService

    def _finding(fid: str, rel_path: str) -> Finding:
        return Finding(
            id=fid,
            rule_name="rule1",
            contract_type="forbidden",
            severity=Severity.ERROR,
            message=f"Violation in {rel_path}",
            location=SourceLocation(file_path=Path(rel_path), line=1, column=0),
        )

    findings = [
        _finding("f_exact", "a.py"),
        _finding("f_suffix", "beta.py"),
        _finding("f_dotfile", ".a.py"),
        _finding("f_parent", "../a.py"),
    ]

    class DummyProject:
        project_root = test_repo

    service = RemediationService()

    for query in ("a.py", "  ./a.py  ", "sub/../a.py"):
        plan = service.create_plan(
            findings=findings,
            project=DummyProject(),
            scope=RemediationScope.FILE,
            file_filter=query,
        )
        assert [p.finding_id for p in plan.proposals] == ["f_exact"], f"Failed for {query!r}"

    dot_plan = service.create_plan(
        findings=findings,
        project=DummyProject(),
        scope=RemediationScope.FILE,
        file_filter=".a.py",
    )
    assert [p.finding_id for p in dot_plan.proposals] == ["f_dotfile"]

    parent_plan = service.create_plan(
        findings=findings,
        project=DummyProject(),
        scope=RemediationScope.FILE,
        file_filter="../a.py",
    )
    assert [p.finding_id for p in parent_plan.proposals] == ["f_parent"]
