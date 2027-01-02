"""Unit tests for dependency deprecation warnings, conflict detection, and ineffective contract alerting."""

from __future__ import annotations

from pathlib import Path

from buttress.contracts.analyzer import ContractAnalyzer
from buttress.contracts.forbidden import ForbiddenContract
from buttress.contracts.layers import LayersContract
from buttress.contracts.module_policy import ModulePolicyContract
from buttress.contracts.protected import ProtectedContract
from buttress.domain.graph import DependencyGraph
from buttress.domain.import_statement import ImportKind, ImportStatement
from buttress.domain.module import SourceLocation
from buttress.domain.policy import DeprecatedDependency, ModulePolicy


def _make_graph_with_edge(src: str, tgt: str) -> DependencyGraph:
    loc = SourceLocation(Path("test.py"), line=1, column=0)
    stmt = ImportStatement(
        source_module=src,
        target_module=tgt,
        location=loc,
        kind=ImportKind.DIRECT,
    )
    return DependencyGraph.from_import_statements([stmt])


def test_deprecated_dependency_warning() -> None:
    dep = DeprecatedDependency(
        source="app.services",
        target="app.legacy",
        reason="Migrate to app.domain",
        remove_by="2099-12-31",  # Far future -> not expired
    )
    policy = ModulePolicy(
        path="app.services",
        depends_on=("app.legacy",),
        deprecated_dependencies=(dep,),
    )
    contract = ModulePolicyContract(policies=[policy])
    graph = _make_graph_with_edge("app.services.order", "app.legacy.util")

    res = contract.evaluate(graph)
    # Deprecated dependency is allowed, but emits a WARNING finding
    assert res.passed  # Warnings do not fail pass/fail status
    assert len(res.findings) == 1
    finding = res.findings[0]
    assert finding.severity.value == "warning"
    assert "Deprecated dependency" in finding.message
    assert "Migrate to app.domain" in finding.message


def test_expired_deprecated_dependency_error() -> None:
    dep = DeprecatedDependency(
        source="app.services",
        target="app.legacy",
        reason="Deadline has elapsed",
        remove_by="2020-01-01",  # Past -> expired!
    )
    policy = ModulePolicy(
        path="app.services",
        depends_on=("app.legacy",),
        deprecated_dependencies=(dep,),
    )
    contract = ModulePolicyContract(policies=[policy])
    graph = _make_graph_with_edge("app.services.order", "app.legacy.util")

    res = contract.evaluate(graph)
    # Expired deprecated dependency must fail as an ERROR
    assert not res.passed
    assert len(res.findings) == 1
    finding = res.findings[0]
    assert finding.severity.value == "error"
    assert "Expired deprecated dependency" in finding.message


def test_conflict_detector_cannot_depend_and_depends_on() -> None:
    policy = ModulePolicy(
        path="app.billing",
        depends_on=("app.database", "app.domain"),
        cannot_depend_on=("app.database",),
    )
    conflicts = ContractAnalyzer.detect_conflicts(
        contracts=[],
        module_policies=[policy],
    )
    assert len(conflicts) == 1
    assert "Contradiction in module policy 'app.billing'" in conflicts[0]
    assert "app.database" in conflicts[0]


def test_conflict_detector_layers_vs_forbidden() -> None:
    layers_contract = LayersContract(
        name="LayerArch",
        layers=["presentation", "application", "domain"],
    )
    forbidden_contract = ForbiddenContract(
        name="NoApplicationFromPresentation",
        source_modules=["presentation"],
        forbidden_modules=["application"],
    )
    conflicts = ContractAnalyzer.detect_conflicts(
        contracts=[layers_contract, forbidden_contract]
    )
    assert len(conflicts) == 1
    assert "Contradiction between Layers contract 'LayerArch' and Forbidden contract" in conflicts[0]


def test_conflict_detector_dedupes_policy_and_detects_sibling_layers() -> None:
    policy = ModulePolicy(
        path="app.a",
        depends_on=("app.b",),
        cannot_depend_on=("app.b",),
    )
    # audit_contracts() supplies the same policy both inside a ModulePolicyContract and via module_policies
    layers_contract = LayersContract(
        name="L",
        layers=[["app.api", "app.cli"], "app.db"],
    )
    forbidden_contract = ForbiddenContract(
        name="F",
        source_modules=["app.api"],
        forbidden_modules=["app.db"],
    )
    conflicts = ContractAnalyzer.detect_conflicts(
        contracts=[ModulePolicyContract(policies=[policy]), layers_contract, forbidden_contract],
        module_policies=[policy],
    )
    policy_conflicts = [c for c in conflicts if "Contradiction in module policy 'app.a'" in c]
    assert len(policy_conflicts) == 1, conflicts
    sibling_conflicts = [c for c in conflicts if "Layers contract 'L'" in c]
    assert len(sibling_conflicts) == 1, conflicts
    assert "'app.api' is ordered above 'app.db'" in sibling_conflicts[0]


def test_conflict_detector_detects_dimension_layers_vs_forbidden() -> None:
    # Dimensions-only LayersContract: l_c.layers is empty, so the conflict must come from dimension_defs.
    layers_contract = LayersContract(
        name="Planes",
        dimensions={"Technical": {"layers": ["app.ui", "app.store"]}},
    )
    forbidden_contract = ForbiddenContract(
        name="NoStoreFromUi",
        source_modules=["app.ui"],
        forbidden_modules=["app.store"],
    )
    conflicts = ContractAnalyzer.detect_conflicts(
        contracts=[layers_contract, forbidden_contract]
    )
    assert len(conflicts) == 1, conflicts
    assert "Layers contract 'Planes' (dimension 'Technical')" in conflicts[0]
    assert "'app.ui' is ordered above 'app.store'" in conflicts[0]


def test_ineffective_contract_detector() -> None:
    forbidden = ForbiddenContract(
        name="DeadContract",
        source_modules=["nonexistent.source"],
        forbidden_modules=["nonexistent.target"],
    )
    layers = LayersContract(
        name="DeadLayers",
        layers=["phantom_layer_1", "phantom_layer_2"],
    )
    known = {"app.main", "app.services", "app.domain"}

    warnings = ContractAnalyzer.detect_ineffective_contracts([forbidden, layers], known)
    assert len(warnings) >= 3
    assert any("source module 'nonexistent.source' matches zero" in w for w in warnings)
    assert any("forbidden module 'nonexistent.target' matches zero" in w for w in warnings)
    assert any("layer 'phantom_layer_1' matches zero" in w for w in warnings)


def test_ineffective_declarative_contract_detector() -> None:
    from buttress.contracts.declarative import DeclarativeCapability, DeclarativeContract

    custom_forbidden = DeclarativeContract(
        name="CustomDeadForbidden",
        capability=DeclarativeCapability.FORBIDDEN_DEPENDENCIES.value,
        source_modules=["missing.source"],
        forbidden_modules=["missing.target"],
    )
    custom_allowed = DeclarativeContract(
        name="CustomDeadAllowed",
        capability=DeclarativeCapability.ALLOWED_DEPENDENCIES.value,
        source_modules=["missing.client"],
        allowed_targets=["missing.allowed"],
    )
    known = {"app.main", "app.services", "app.domain"}

    warnings = ContractAnalyzer.detect_ineffective_contracts([custom_forbidden, custom_allowed], known)
    assert len(warnings) == 4
    assert any("source module 'missing.source' matches zero" in w for w in warnings)
    assert any("forbidden module 'missing.target' matches zero" in w for w in warnings)
    assert any("source module 'missing.client' matches zero" in w for w in warnings)
    assert any("allowed target 'missing.allowed' matches zero" in w for w in warnings)


def test_ineffective_protected_contract_detector() -> None:
    protected = ProtectedContract(
        name="DeadProtected",
        packages=["nonexistent.pkg", "*", "**", "app", "app.a"],
        allowed_importers=["app.x", "*", "**", "app", "app.a"],
    )
    warnings = ContractAnalyzer.detect_ineffective_contracts([protected], {"app.a"})
    assert len(warnings) == 2
    assert any("protected package 'nonexistent.pkg' matches zero" in w for w in warnings)
    assert any("allowed importer 'app.x' matches zero" in w for w in warnings)
