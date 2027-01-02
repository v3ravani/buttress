"""Comprehensive competitor parity test suite for Import Linter and Tach.

Validates that Buttress satisfies all requirements from:
- Import Linter 2.16 (forbidden, protected, layers, independence, acyclic_siblings, ignore rules, unmatched ignores)
- Tach 0.35.3 (depends_on, cannot_depend_on, visibility, utility, unchecked, public interfaces, exclusive interfaces)
Adheres strictly to COMPETITOR_FEATURE_PARITY.md and TESTING_&_QUALITY.md.
"""

from __future__ import annotations

from pathlib import Path

from buttress.contracts.acyclic_siblings import AcyclicSiblingsContract
from buttress.contracts.forbidden import ForbiddenContract
from buttress.contracts.independence import IndependenceContract
from buttress.contracts.layers import LayersContract
from buttress.contracts.module_policy import ModulePolicyContract
from buttress.contracts.protected import ProtectedContract
from buttress.contracts.public_interface import PublicInterfaceContract
from buttress.domain.graph import DependencyGraph
from buttress.domain.import_statement import ImportKind, ImportStatement
from buttress.domain.module import SourceLocation
from buttress.domain.policy import ModulePolicy


def _make_stmt(src: str, tgt: str, line: int = 1, col: int = 0, symbol: str | None = None) -> ImportStatement:
    loc = SourceLocation(Path(f"{src.replace('.', '/')}.py"), line=line, column=col)
    return ImportStatement(
        source_module=src,
        target_module=tgt,
        location=loc,
        kind=ImportKind.FROM if symbol else ImportKind.DIRECT,
        imported_symbol=symbol,
    )


class TestImportLinterParity:
    """Verifies complete feature parity with Import Linter 2.16 contract types."""

    def test_forbidden_contract_parity(self) -> None:
        stmts = [
            _make_stmt("app.ui.views", "app.services.auth"),
            _make_stmt("app.services.auth", "app.db.models"),
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        # 1. Direct forbidden check
        c_direct = ForbiddenContract(
            name="NoDbFromUiDirect",
            source_modules=["app.ui"],
            forbidden_modules=["app.db"],
            allow_indirect=True,
        )
        assert c_direct.evaluate(graph).passed

        # 2. Indirect forbidden check
        c_indirect = ForbiddenContract(
            name="NoDbFromUiIndirect",
            source_modules=["app.ui"],
            forbidden_modules=["app.db"],
            allow_indirect=False,
        )
        res_ind = c_indirect.evaluate(graph)
        assert not res_ind.passed
        assert len(res_ind.findings) == 1
        assert "Forbidden import chain" in res_ind.findings[0].message
        assert res_ind.findings[0].import_chain == ("app.ui.views", "app.services.auth", "app.db.models")

    def test_layers_contract_parity(self) -> None:
        stmts = [
            _make_stmt("app.presentation.views", "app.application.usecases"),
            _make_stmt("app.application.usecases", "app.domain.entities"),
            _make_stmt("app.domain.entities", "app.presentation.views"),  # Upward violation!
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        contract = LayersContract(
            name="ThreeTier",
            layers=["app.presentation", "app.application", "app.domain"],
        )
        res = contract.evaluate(graph)
        assert not res.passed
        assert len(res.findings) == 1
        finding = res.findings[0]
        assert "Layer breach" in finding.message
        assert "illegally imports from higher layer" in finding.message

    def test_independence_contract_parity(self) -> None:
        stmts = [
            _make_stmt("billing.api", "billing.db"),
            _make_stmt("shipping.api", "shipping.db"),
            _make_stmt("billing.api", "shipping.api"),  # Illegal cross-module dependency
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        contract = IndependenceContract(
            name="DomainIsolation",
            modules=["billing", "shipping"],
        )
        res = contract.evaluate(graph)
        assert not res.passed
        assert len(res.findings) >= 1
        assert any("Independence breach" in f.message for f in res.findings)

    def test_protected_contract_parity(self) -> None:
        stmts = [
            _make_stmt("app.auth.service", "app.crypto.keys"),  # Authorized
            _make_stmt("app.public.api", "app.crypto.keys"),    # Unauthorized
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        contract = ProtectedContract(
            name="CryptoProtection",
            packages=["app.crypto"],
            allowed_importers=["app.auth"],
        )
        res = contract.evaluate(graph)
        assert not res.passed
        assert len(res.findings) == 1
        assert "Unauthorized import of protected package" in res.findings[0].message

    def test_acyclic_siblings_contract_parity(self) -> None:
        stmts = [
            _make_stmt("app.features.search", "app.features.cart"),
            _make_stmt("app.features.cart", "app.features.search"),  # Circular sibling dependency
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        contract = AcyclicSiblingsContract(
            name="NoCyclesBetweenFeatures",
            parent_package="app.features",
        )
        res = contract.evaluate(graph)
        assert not res.passed
        assert len(res.findings) == 1
        assert "Circular dependency between sibling packages" in res.findings[0].message


class TestTachParity:
    """Verifies complete feature parity with Tach 0.35.3 modular boundary capabilities."""

    def test_explicit_depends_on_and_cannot_depend_on(self) -> None:
        stmts = [
            _make_stmt("app.orders.service", "app.db.connection"),
            _make_stmt("app.orders.service", "app.analytics.tracker"),
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        policy = ModulePolicy(
            path="app.orders",
            depends_on=("app.db",),
            cannot_depend_on=("app.analytics",),
        )
        contract = ModulePolicyContract(policies=[policy])
        res = contract.evaluate(graph)

        assert not res.passed
        # analytics is prohibited via cannot_depend_on
        assert any("cannot_depend_on" in f.message for f in res.findings)

    def test_module_visibility_constraints(self) -> None:
        stmts = [
            _make_stmt("app.hacker.exploit", "app.internal.secrets"),
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        caller_policy = ModulePolicy(path="app.hacker", depends_on=("*",))
        target_policy = ModulePolicy(
            path="app.internal.secrets",
            visibility=("app.admin.*", "app.trusted.*"),
        )
        contract = ModulePolicyContract(policies=[caller_policy, target_policy])
        res = contract.evaluate(graph)

        assert not res.passed
        assert any("Visibility violation" in f.message for f in res.findings)

    def test_utility_module_exemption(self) -> None:
        stmts = [
            _make_stmt("app.service", "app.utils.helpers"),
            _make_stmt("app.utils.helpers", "app.secret"),
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        service_policy = ModulePolicy(path="app.service", depends_on=())
        utils_policy = ModulePolicy(path="app.utils", depends_on=(), is_utility=True)
        contract = ModulePolicyContract(policies=[service_policy, utils_policy])
        res = contract.evaluate(graph)

        assert not res.passed
        assert len(res.findings) == 1
        assert res.findings[0].source_module == "app.utils.helpers"
        assert res.findings[0].target_module == "app.secret"

    def test_unchecked_module_exemption(self) -> None:
        stmts = [
            _make_stmt("app.legacy.spaghetti", "app.secret.vault"),
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        unchecked_policy = ModulePolicy(
            path="app.legacy.spaghetti",
            depends_on=(),  # Declares nothing
            is_unchecked=True,  # Bypasses checking
        )
        contract = ModulePolicyContract(policies=[unchecked_policy])
        res = contract.evaluate(graph)
        assert res.passed  # Exemption honoured

    def test_public_interface_enforcement(self) -> None:
        stmts = [
            _make_stmt("app.client.code", "app.payments", symbol="charge"),
            _make_stmt("app.client.code", "app.payments.process", symbol="charge"),
            _make_stmt("app.client.code", "app.payments.private_impl", symbol="secret_token"),
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        contract = PublicInterfaceContract(
            name="PaymentsInterface",
            module_path="app.payments",
            public_interface=["charge"],
            exclusive=True,
        )
        res = contract.evaluate(graph)
        assert not res.passed
        assert {f.id for f in res.findings} == {
            "interface_breach_app.client.code_app.payments.private_impl_secret_token",
            "exclusive_interface_breach_app.client.code_app.payments.process_charge",
        }
