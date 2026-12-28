"""Unit tests for Import Linter and Tach architectural contracts."""

from pathlib import Path

import pytest

from buttress.contracts.acyclic_siblings import AcyclicSiblingsContract
from buttress.contracts.forbidden import ForbiddenContract
from buttress.contracts.independence import IndependenceContract
from buttress.contracts.layers import LayersContract
from buttress.contracts.module_policy import ModulePolicyContract
from buttress.contracts.protected import ProtectedContract
from buttress.contracts.public_interface import PublicInterfaceContract
from buttress.contracts.registry import ContractRegistry
from buttress.domain.exceptions import UnknownContractTypeError
from buttress.domain.graph import DependencyGraph
from buttress.domain.import_statement import ImportKind, ImportStatement
from buttress.domain.module import SourceLocation
from buttress.domain.policy import ModulePolicy


class TestForbiddenContract:
    def test_forbidden_direct_and_indirect(self, simple_graph: DependencyGraph) -> None:
        # simple_graph has: interfaces -> services -> domain -> infrastructure
        contract = ForbiddenContract(
            name="NoDirectInfraInInterfaces",
            source_modules=["myapp.interfaces"],
            forbidden_modules=["myapp.infrastructure"],
            allow_indirect=False,
        )
        res = contract.evaluate(simple_graph)
        assert not res.passed
        assert len(res.findings) == 1
        assert "Forbidden import chain" in res.findings[0].message
        assert res.findings[0].import_chain == (
            "myapp.interfaces",
            "myapp.services",
            "myapp.domain",
            "myapp.infrastructure",
        )

    def test_forbidden_allow_indirect_passes(self, simple_graph: DependencyGraph) -> None:
        contract = ForbiddenContract(
            name="OnlyDirectForbidden",
            source_modules=["myapp.interfaces"],
            forbidden_modules=["myapp.infrastructure"],
            allow_indirect=True,
        )
        res = contract.evaluate(simple_graph)
        # interfaces does not directly import infrastructure
        assert res.passed

    def test_forbidden_with_ignore_rule(self, simple_graph: DependencyGraph) -> None:
        contract = ForbiddenContract(
            name="IgnoredForbidden",
            source_modules=["myapp.interfaces"],
            forbidden_modules=["myapp.infrastructure"],
            ignore_imports=["myapp.services -> myapp.domain"],
        )
        res = contract.evaluate(simple_graph)
        assert res.passed

    def test_forbidden_allow_indirect_evaluates_all_overlapping_ignore_rules(self) -> None:
        loc = SourceLocation(Path("src.py"), 1, 0)
        graph = DependencyGraph.from_import_statements(
            [ImportStatement("pkg.api", "pkg.db", loc, ImportKind.DIRECT)]
        )
        contract = ForbiddenContract(
            name="NoDirectApiToDb",
            source_modules=["pkg.api"],
            forbidden_modules=["pkg.db"],
            allow_indirect=True,
            ignore_imports=[
                "pkg.api -> pkg.db",
                "pkg.* -> pkg.db",
                "pkg.missing -> pkg.db",
            ],
        )
        res = contract.evaluate(graph)
        assert res.passed
        assert [f.id for f in res.findings] == ["unmatched_ignore_pkg.missing -> pkg.db"]
        assert contract.ignore_rules[0].matched
        assert contract.ignore_rules[1].matched
        assert not contract.ignore_rules[2].matched


class TestProtectedContract:
    def test_protected_package_enforcement(self) -> None:
        loc = SourceLocation(Path("src.py"), 1, 0)
        stmts = [
            # internal import inside protected package
            ImportStatement(
                source_module="myapp.protected_pkg.sub",
                target_module="myapp.protected_pkg",
                location=loc,
                kind=ImportKind.DIRECT,
            ),
            # authorized importer
            ImportStatement(
                source_module="myapp.authorized",
                target_module="myapp.protected_pkg",
                location=loc,
                kind=ImportKind.DIRECT,
            ),
            # unauthorized importer
            ImportStatement(
                source_module="myapp.intruder",
                target_module="myapp.protected_pkg",
                location=loc,
                kind=ImportKind.DIRECT,
            ),
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        contract = ProtectedContract(
            name="ProtectCore",
            packages=["myapp.protected_pkg"],
            allowed_importers=["myapp.authorized"],
        )
        res = contract.evaluate(graph)
        assert not res.passed
        assert len(res.findings) == 1
        assert "myapp.intruder" in res.findings[0].message

    def test_protected_resets_ignore_rule_state_across_evaluations(self) -> None:
        loc = SourceLocation(Path("src.py"), 1, 0)
        ignored_stmt = ImportStatement("myapp.legacy", "myapp.protected_pkg", loc, ImportKind.DIRECT)
        bad_stmt = ImportStatement("myapp.intruder", "myapp.protected_pkg", loc, ImportKind.DIRECT)

        contract = ProtectedContract(
            name="ProtectCore",
            packages=["myapp.protected_pkg"],
            allowed_importers=["myapp.authorized"],
            ignore_imports=["myapp.legacy -> myapp.protected_pkg"],
        )

        # First evaluation: legacy edge is ignored; only intruder violation is reported
        res1 = contract.evaluate(DependencyGraph.from_import_statements([ignored_stmt, bad_stmt]))
        assert [f.id for f in res1.findings] == ["protected_myapp.intruder_myapp.protected_pkg"]

        # Second evaluation on same contract instance without the ignored edge: must surface unmatched_ignore
        res2 = contract.evaluate(DependencyGraph.from_import_statements([bad_stmt]))
        assert [f.id for f in res2.findings] == [
            "protected_myapp.intruder_myapp.protected_pkg",
            "unmatched_ignore_myapp.legacy -> myapp.protected_pkg",
        ]

    def test_protected_evaluates_all_overlapping_ignore_rules(self) -> None:
        loc = SourceLocation(Path("src.py"), 1, 0)
        stmt = ImportStatement("myapp.legacy", "myapp.protected_pkg", loc, ImportKind.DIRECT)

        contract = ProtectedContract(
            name="ProtectCore",
            packages=["myapp.protected_pkg"],
            allowed_importers=["myapp.authorized"],
            ignore_imports=[
                "myapp.legacy -> myapp.protected_pkg",
                "myapp.* -> myapp.protected_pkg",
            ],
        )

        res = contract.evaluate(DependencyGraph.from_import_statements([stmt]))
        assert res.passed
        assert res.findings == ()
        assert all(rule.matched for rule in contract.ignore_rules)


class TestLayersContract:
    def test_layers_downward_passes(self, simple_graph: DependencyGraph) -> None:
        # interfaces (0) -> services (1) -> domain (2) -> infrastructure (3)
        contract = LayersContract(
            name="LayerTest",
            layers=["myapp.interfaces", "myapp.services", "myapp.domain", "myapp.infrastructure"],
        )
        res = contract.evaluate(simple_graph)
        assert res.passed

    def test_layers_upward_breach_fails(self) -> None:
        loc = SourceLocation(Path("src.py"), 1, 0)
        # domain (lower) imports api (higher)
        stmt = ImportStatement(
            source_module="myapp.domain",
            target_module="myapp.api",
            location=loc,
            kind=ImportKind.DIRECT,
        )
        graph = DependencyGraph.from_import_statements([stmt])

        contract = LayersContract(
            name="LayerUpwardBreach",
            layers=["myapp.api", "myapp.domain"],
        )
        res = contract.evaluate(graph)
        assert not res.passed
        assert "illegally imports from higher layer" in res.findings[0].message

    def test_layers_exhaustive_validation(self) -> None:
        loc = SourceLocation(Path("src.py"), 1, 0)
        stmts = [
            ImportStatement(
                source_module="myapp.api",
                target_module="myapp.domain",
                location=loc,
                kind=ImportKind.DIRECT,
            ),
            # Unassigned submodule in container
            ImportStatement(
                source_module="myapp.rogue",
                target_module="myapp.domain",
                location=loc,
                kind=ImportKind.DIRECT,
            ),
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        contract = LayersContract(
            name="ExhaustiveLayers",
            containers=["myapp"],
            layers=["api", "domain"],
            exhaustive=True,
        )
        res = contract.evaluate(graph)
        assert not res.passed
        exhaustive_findings = [f for f in res.findings if "Exhaustive layer breach" in f.message]
        assert len(exhaustive_findings) == 1
        assert "myapp.rogue" in exhaustive_findings[0].message

    def test_layers_1d_and_dimension_evaluate_all_overlapping_ignore_rules(self) -> None:
        loc = SourceLocation(Path("src.py"), 1, 0)
        graph = DependencyGraph.from_import_statements(
            [ImportStatement("pkg.db", "pkg.api", loc, ImportKind.DIRECT)]
        )

        # 1D layers path
        contract_1d = LayersContract(
            name="Layers1DOverlap",
            layers=["pkg.api", "pkg.db"],
            ignore_imports=[
                "pkg.db -> pkg.api",
                "pkg.* -> pkg.api",
                "pkg.missing -> pkg.api",
            ],
        )
        res_1d = contract_1d.evaluate(graph)
        assert res_1d.passed
        assert [f.id for f in res_1d.findings] == ["unmatched_ignore_pkg.missing -> pkg.api"]
        assert contract_1d.ignore_rules[0].matched
        assert contract_1d.ignore_rules[1].matched
        assert not contract_1d.ignore_rules[2].matched

        # Multi-dimensional layers path
        contract_dim = LayersContract(
            name="LayersDimOverlap",
            dimensions={"technical": ["pkg.api", "pkg.db"]},
            ignore_imports=[
                "pkg.db -> pkg.api",
                "pkg.* -> pkg.api",
                "pkg.missing -> pkg.api",
            ],
        )
        res_dim = contract_dim.evaluate(graph)
        assert res_dim.passed
        assert [f.id for f in res_dim.findings] == ["unmatched_ignore_pkg.missing -> pkg.api"]
        assert contract_dim.ignore_rules[0].matched
        assert contract_dim.ignore_rules[1].matched
        assert not contract_dim.ignore_rules[2].matched


class TestDeclarativeContractIgnoreRules:
    def test_declarative_evaluates_all_overlapping_ignore_rules(self) -> None:
        from buttress.contracts.declarative import DeclarativeContract

        loc = SourceLocation(Path("src.py"), 1, 0)
        graph = DependencyGraph.from_import_statements(
            [ImportStatement("pkg.api", "pkg.db", loc, ImportKind.DIRECT)]
        )
        ignores = [
            "pkg.api -> pkg.db",
            "pkg.* -> pkg.db",
            "pkg.missing -> pkg.db",
        ]

        contracts = [
            DeclarativeContract(
                name="DeclForbiddenDirect",
                capability="forbidden_dependencies",
                source_modules=["pkg.api"],
                forbidden_modules=["pkg.db"],
                allow_indirect=True,
                ignore_imports=ignores,
            ),
            DeclarativeContract(
                name="DeclAllowed",
                capability="allowed_dependencies",
                source_modules=["pkg.api"],
                allowed_targets=["pkg.domain"],
                ignore_imports=ignores,
            ),
            DeclarativeContract(
                name="DeclOwnership",
                capability="module_ownership",
                ownership_map={"pkg.api": "team_api", "pkg.db": "team_db"},
                ignore_imports=ignores,
            ),
            DeclarativeContract(
                name="DeclRestricted",
                capability="restricted_imports",
                restricted_targets=["pkg.db"],
                allowed_importers=["pkg.repo"],
                ignore_imports=ignores,
            ),
        ]

        for contract in contracts:
            res = contract.evaluate(graph)
            assert res.passed, f"{contract.name} unexpectedly failed: {res.findings}"
            assert [f.id for f in res.findings] == ["unmatched_ignore_pkg.missing -> pkg.db"]
            assert contract.ignore_rules[0].matched
            assert contract.ignore_rules[1].matched
            assert not contract.ignore_rules[2].matched


class TestIndependenceContract:
    def test_independence_violation(self) -> None:
        loc = SourceLocation(Path("src.py"), 1, 0)
        stmt = ImportStatement(
            source_module="pkg.module_a",
            target_module="pkg.module_b",
            location=loc,
            kind=ImportKind.DIRECT,
        )
        graph = DependencyGraph.from_import_statements([stmt])

        contract = IndependenceContract(
            name="MutuallyIndependent",
            modules=["pkg.module_a", "pkg.module_b", "pkg.module_c"],
        )
        res = contract.evaluate(graph)
        assert not res.passed
        assert "Independence breach" in res.findings[0].message

    def test_ignored_direct_edge_does_not_mask_unignored_alternate_paths(self) -> None:
        """Issue #17: ignore_imports must omit matching edges before finding shortest paths."""
        from buttress.contracts.declarative import DeclarativeContract

        loc = SourceLocation(Path("src.py"), 1, 0)
        stmts = [
            ImportStatement("app.ui", "app.db", loc, ImportKind.DIRECT),
            ImportStatement("app.ui", "app.services", loc, ImportKind.DIRECT),
            ImportStatement("app.services", "app.db", loc, ImportKind.DIRECT),
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        # 1. ForbiddenContract (allow_indirect=False): ignoring direct edge must expose app.ui -> app.services -> app.db
        forbidden = ForbiddenContract(
            name="NoUiToDb",
            source_modules=["app.ui"],
            forbidden_modules=["app.db"],
            ignore_imports=["app.ui -> app.db"],
        )
        res_f = forbidden.evaluate(graph)
        assert not res_f.passed
        err_f = [f for f in res_f.findings if f.id.startswith("forbidden_")]
        assert len(err_f) == 1
        assert err_f[0].import_chain == ("app.ui", "app.services", "app.db")

        # When BOTH direct and alternate hop are ignored, contract passes cleanly without unmatched-ignore warnings
        forbidden_all_ignored = ForbiddenContract(
            name="NoUiToDbIgnoredAll",
            source_modules=["app.ui"],
            forbidden_modules=["app.db"],
            ignore_imports=["app.ui -> app.db", "app.services -> app.db"],
        )
        res_f_ok = forbidden_all_ignored.evaluate(graph)
        assert res_f_ok.passed
        assert res_f_ok.findings == ()

        # 2. IndependenceContract: ignoring app.ui -> app.db must still report alternate chain via app.services
        indep = IndependenceContract(
            name="UiDbIndep",
            modules=["app.ui", "app.db"],
            ignore_imports=["app.ui -> app.db"],
        )
        res_i = indep.evaluate(graph)
        assert not res_i.passed
        err_i = [f for f in res_i.findings if f.id.startswith("independence_")]
        assert len(err_i) == 1
        assert err_i[0].import_chain == ("app.ui", "app.services", "app.db")

        # 3. DeclarativeContract (forbidden_dependencies, allow_indirect=False): must still report alternate chain
        decl = DeclarativeContract(
            name="DeclNoUiToDb",
            capability="forbidden_dependencies",
            source_modules=["app.ui"],
            forbidden_modules=["app.db"],
            allow_indirect=False,
            ignore_imports=["app.ui -> app.db"],
        )
        res_d = decl.evaluate(graph)
        assert not res_d.passed
        err_d = [f for f in res_d.findings if f.id.startswith("forbidden_")]
        assert len(err_d) == 1
        assert err_d[0].import_chain == ("app.ui", "app.services", "app.db")


class TestAcyclicSiblingsContract:
    def test_acyclic_siblings_cycle_detected(self) -> None:
        loc = SourceLocation(Path("src.py"), 1, 0)
        stmts = [
            ImportStatement(
                source_module="myapp.features.billing.models",
                target_module="myapp.features.users.service",
                location=loc,
                kind=ImportKind.DIRECT,
            ),
            ImportStatement(
                source_module="myapp.features.users.auth",
                target_module="myapp.features.billing.helpers",
                location=loc,
                kind=ImportKind.DIRECT,
            ),
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        contract = AcyclicSiblingsContract(
            name="NoCycleBetweenFeatures",
            parent_package="myapp.features",
        )
        res = contract.evaluate(graph)
        assert not res.passed
        assert "Circular dependency between sibling packages" in res.findings[0].message

    def test_acyclic_siblings_resets_ignore_rule_state_across_evaluations(self) -> None:
        loc = SourceLocation(Path("src.py"), 1, 0)
        billing_to_users = ImportStatement(
            "myapp.features.billing.models",
            "myapp.features.users.service",
            loc,
            ImportKind.DIRECT,
        )
        users_to_billing = ImportStatement(
            "myapp.features.users.auth",
            "myapp.features.billing.helpers",
            loc,
            ImportKind.DIRECT,
        )

        contract = AcyclicSiblingsContract(
            name="NoCycleBetweenFeatures",
            parent_package="myapp.features",
            ignore_imports=["myapp.features.users.* -> myapp.features.billing.*"],
        )

        # First evaluation: cycle is broken by ignore rule; no unmatched_ignore findings
        res1 = contract.evaluate(DependencyGraph.from_import_statements([billing_to_users, users_to_billing]))
        assert res1.passed
        assert res1.findings == ()

        # Second evaluation without users_to_billing: stale ignore rule must be reported as unmatched_ignore
        res2 = contract.evaluate(DependencyGraph.from_import_statements([billing_to_users]))
        assert res2.passed
        assert [f.id for f in res2.findings] == [
            "unmatched_ignore_myapp.features.users.* -> myapp.features.billing.*",
        ]

    def test_acyclic_siblings_evaluates_all_overlapping_concrete_and_sibling_ignore_rules(self) -> None:
        loc = SourceLocation(Path("src.py"), 1, 0)
        billing_to_users = ImportStatement(
            "myapp.features.billing.models",
            "myapp.features.users.service",
            loc,
            ImportKind.DIRECT,
        )
        users_to_billing = ImportStatement(
            "myapp.features.users.auth",
            "myapp.features.billing.helpers",
            loc,
            ImportKind.DIRECT,
        )

        # Overlapping concrete-edge and collapsed sibling-package-edge rules
        contract = AcyclicSiblingsContract(
            name="NoCycleBetweenFeatures",
            parent_package="myapp.features",
            ignore_imports=[
                "myapp.features.users.auth -> myapp.features.billing.helpers",
                "myapp.features.users -> myapp.features.billing",
            ],
        )

        res = contract.evaluate(DependencyGraph.from_import_statements([billing_to_users, users_to_billing]))
        assert res.passed
        assert res.findings == ()
        assert all(rule.matched for rule in contract.ignore_rules)


class TestModulePolicyContract:
    def test_module_policy_depends_on_and_cannot_depend(self) -> None:
        loc = SourceLocation(Path("src.py"), 1, 0)
        stmts = [
            ImportStatement(
                source_module="myapp.domain.model",
                target_module="myapp.utils.helpers",
                location=loc,
                kind=ImportKind.DIRECT,
            ),
            ImportStatement(
                source_module="myapp.domain.model",
                target_module="myapp.infrastructure.db",
                location=loc,
                kind=ImportKind.DIRECT,
            ),
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        policy = ModulePolicy(
            path="myapp.domain",
            depends_on=("myapp.utils",),
            cannot_depend_on=("myapp.infrastructure",),
        )
        contract = ModulePolicyContract(
            name="DomainPolicy",
            policies=[policy],
        )
        res = contract.evaluate(graph)
        assert not res.passed
        # Should flag cannot_depend_on for infrastructure
        assert any("cannot_depend_on" in f.message for f in res.findings)

    def test_unconfigured_callers_cannot_bypass_target_visibility_or_interfaces(self) -> None:
        """Issue #16: unconfigured source modules must still be checked against target visibility/interfaces."""
        loc = SourceLocation(Path("app/rogue.py"), 1, 0)
        stmts = [
            ImportStatement("app.rogue", "app.secret", loc, ImportKind.DIRECT),
            ImportStatement("app.rogue_pub", "app.billing", loc, ImportKind.FROM, imported_symbol="internal_secret"),
            ImportStatement("app.rogue_excl", "app.billing.sub", loc, ImportKind.DIRECT),
            ImportStatement("app.rogue_priv", "app.helpers", loc, ImportKind.FROM, imported_symbol="_priv_fn"),
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        contract = ModulePolicyContract(
            policies=[
                ModulePolicy(path="app.secret", visibility=("app.admin",)),
                ModulePolicy(
                    path="app.billing",
                    public_interface=("charge",),
                    exclusive_interface=True,
                ),
                ModulePolicy(path="app.helpers"),
            ]
        )
        res = contract.evaluate(graph)
        assert not res.passed
        ids = [f.id for f in res.findings]
        assert ids == [
            "visibility_breach_app.rogue_app.secret",
            "exclusive_interface_app.rogue_excl_app.billing.sub",
            "private_symbol_app.rogue_priv_app.helpers__priv_fn",
            "public_interface_app.rogue_pub_app.billing_internal_secret",
        ]

    def test_wildcard_policy_does_not_duplicate_or_flag_internal_imports(self) -> None:
        """Issue #16: global '*' policy (e.g. from deprecated_dependencies) must not duplicate or flag internal imports."""
        from buttress.application.contract_service import ContractService
        from buttress.configuration.models import ModuleConfig

        loc = SourceLocation(Path("app/caller.py"), 1, 0)
        internal_loc = SourceLocation(Path("app/secret/sub.py"), 2, 0)
        stmts = [
            ImportStatement("app.caller", "app.secret", loc, ImportKind.FROM, imported_symbol="hidden_fn"),
            ImportStatement("app.caller", "app.legacy", loc, ImportKind.DIRECT),
            ImportStatement("app.secret.sub", "app.secret.helper", internal_loc, ImportKind.FROM, imported_symbol="_priv"),
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        contracts = ContractService().build_contracts(
            contract_dicts=[],
            module_policies=[
                ModuleConfig(path="app.caller", depends_on=["app.secret", "app.legacy"]),
                ModuleConfig(
                    path="app.secret",
                    depends_on=["*"],
                    visibility=["app.admin"],
                    public_interface=["PUBLIC_API"],
                    exclusive_interface=True,
                ),
            ],
            deprecated_dependencies=[{"source": "app.caller", "target": "app.legacy", "reason": "Use app.new"}],
        )
        assert len(contracts) == 1
        res = contracts[0].evaluate(graph)
        assert not res.passed

        vis_findings = [f for f in res.findings if f.id.startswith("visibility_breach_")]
        pub_findings = [f for f in res.findings if f.id.startswith("public_interface_")]
        excl_findings = [f for f in res.findings if f.id.startswith("exclusive_interface_")]
        dep_findings = [f for f in res.findings if f.id.startswith("deprecated_dep_")]

        assert len(vis_findings) == 1
        assert vis_findings[0].id == "visibility_breach_app.caller_app.secret"
        assert len(pub_findings) == 1
        assert pub_findings[0].id == "public_interface_app.caller_app.secret_hidden_fn"
        assert excl_findings == []
        assert len(dep_findings) == 1
        assert all("app.secret.sub" not in f.id for f in res.findings)

    def test_unchecked_policy_exempt_even_with_wildcard_policy(self) -> None:
        loc = SourceLocation(Path("app/legacy.py"), 1, 0)
        graph = DependencyGraph.from_import_statements(
            [ImportStatement("app.legacy.spaghetti", "app.secret", loc, ImportKind.DIRECT)]
        )
        contract = ModulePolicyContract(
            policies=[
                ModulePolicy(path="app.legacy", is_unchecked=True),
                ModulePolicy(path="app.secret", visibility=("app.admin",)),
                ModulePolicy(path="*", depends_on=("*",), cannot_depend_on=("app.secret",)),
            ]
        )
        res = contract.evaluate(graph)
        assert res.passed
        assert res.findings == ()


class TestPublicInterfaceContract:
    def test_public_interface_enforcement(self) -> None:
        loc = SourceLocation(Path("src/caller.py"), 10, 0)

        # Mock direct import
        stmt_good = ImportStatement(
            source_module="myapp.caller",
            target_module="myapp.api",
            imported_symbol="PublicService",
            location=loc,
            kind=ImportKind.FROM,
        )
        stmt_bad = ImportStatement(
            source_module="myapp.caller",
            target_module="myapp.api",
            imported_symbol="internal_secret_func",
            location=loc,
            kind=ImportKind.FROM,
        )
        graph = DependencyGraph.from_import_statements([stmt_good, stmt_bad])

        contract = PublicInterfaceContract(
            name="ApiPublicInterface",
            module_path="myapp.api",
            public_interface=["PublicService"],
        )
        res = contract.evaluate(graph)
        assert not res.passed
        assert len(res.findings) == 1
        assert "internal_secret_func" in res.findings[0].message

    def test_exclusive_public_interface_rejects_direct_submodule_imports(self) -> None:
        """exclusive=True rejects symbol-less import pkg.internal while allowing listed public symbols."""
        loc = SourceLocation(Path("src/caller.py"), 5, 0)
        stmts = [
            # Allowed: public symbol imported from submodule or package facade
            ImportStatement(
                source_module="myapp.caller",
                target_module="myapp.api.internal",
                imported_symbol="PublicService",
                location=loc,
                kind=ImportKind.FROM,
            ),
            # Disallowed under exclusive=True: symbol-less direct submodule import
            ImportStatement(
                source_module="myapp.caller",
                target_module="myapp.api.helpers",
                location=SourceLocation(Path("src/caller.py"), 7, 0),
                kind=ImportKind.DIRECT,
            ),
        ]
        graph = DependencyGraph.from_import_statements(stmts)

        excl_contract = PublicInterfaceContract(
            name="ApiExclusiveInterface",
            module_path="myapp.api",
            public_interface=["PublicService"],
            exclusive=True,
        )
        res_excl = excl_contract.evaluate(graph)
        assert not res_excl.passed
        assert len(res_excl.findings) == 1
        assert res_excl.findings[0].id == "exclusive_interface_breach_myapp.caller_myapp.api.helpers"
        assert "Import from 'myapp.api'" in (res_excl.findings[0].guidance or "")

        non_excl_contract = PublicInterfaceContract(
            name="ApiNonExclusiveInterface",
            module_path="myapp.api",
            public_interface=["PublicService"],
            exclusive=False,
        )
        res_non_excl = non_excl_contract.evaluate(graph)
        assert res_non_excl.passed
        assert len(res_non_excl.findings) == 0


class TestContractRegistry:
    def test_registry_factory(self) -> None:
        registry = ContractRegistry()
        contract = registry.create_contract(
            {
                "name": "MyRule",
                "type": "forbidden",
                "source_modules": ["a"],
                "forbidden_modules": ["b"],
            }
        )
        assert isinstance(contract, ForbiddenContract)
        assert contract.name == "MyRule"

    def test_registry_create_module_policy(self) -> None:
        registry = ContractRegistry()
        contract = registry.create_contract(
            {
                "name": "MyModulePolicy",
                "type": "module_policy",
                "policies": [
                    {
                        "path": "app.services",
                        "depends_on": ["app.domain"],
                        "cannot_depend_on": ["app.db"],
                    }
                ],
            }
        )
        assert isinstance(contract, ModulePolicyContract)
        assert contract.name == "MyModulePolicy"
        assert len(contract.policies) == 1
        assert contract.policies[0].path == "app.services"
        assert contract.policies[0].depends_on == ("app.domain",)
        assert contract.policies[0].cannot_depend_on == ("app.db",)

    def test_registry_unknown_type_raises_error(self) -> None:
        registry = ContractRegistry()
        with pytest.raises(UnknownContractTypeError):
            registry.create_contract({"name": "Bad", "type": "alien_contract"})

    def test_module_policy_distinct_fingerprints_across_all_violation_categories(self) -> None:
        from buttress.domain.policy import DeprecatedDependency, ModulePolicy

        loc = SourceLocation(Path("a.py"), 1, 0)
        edge_ab = DependencyGraph.from_import_statements([ImportStatement("a", "b", loc, ImportKind.DIRECT)])

        # 1. deprecated_dep vs undeclared_dep on identical (a, b, a.py)
        pol_dep_und = ModulePolicy(
            path="a",
            depends_on=(),
            deprecated_dependencies=(DeprecatedDependency(source="a", target="b", reason="old"),),
        )
        c_dep_und = ModulePolicyContract(policies=[pol_dep_und])
        res1 = c_dep_und.evaluate(edge_ab)
        res1_repeat = c_dep_und.evaluate(edge_ab)
        assert [f.fingerprint for f in res1.findings] == [f.fingerprint for f in res1_repeat.findings]
        fp_by_id = {f.id: f.fingerprint for f in res1.findings}
        assert set(fp_by_id.keys()) == {"deprecated_dep_a_b", "undeclared_dep_a_b"}
        assert fp_by_id["deprecated_dep_a_b"] != fp_by_id["undeclared_dep_a_b"]

        # 2. cannot_depend on identical (a, b, a.py)
        res_cannot = ModulePolicyContract(
            policies=[ModulePolicy(path="a", cannot_depend_on=("b",))]
        ).evaluate(edge_ab)
        fp_by_id.update({f.id: f.fingerprint for f in res_cannot.findings})
        assert "cannot_depend_a_b" in fp_by_id

        # 3. visibility_breach vs exclusive_interface on identical symbol-less edge (a, pkg.sub, a.py)
        edge_sub = DependencyGraph.from_import_statements([ImportStatement("a", "pkg.sub", loc, ImportKind.DIRECT)])
        res_vis_excl = ModulePolicyContract(
            policies=[
                ModulePolicy(
                    path="pkg",
                    visibility=("admin",),
                    public_interface=("api",),
                    exclusive_interface=True,
                )
            ]
        ).evaluate(edge_sub)
        vis_excl_fps = {f.id: f.fingerprint for f in res_vis_excl.findings}
        assert set(vis_excl_fps.keys()) == {
            "visibility_breach_a_pkg.sub",
            "exclusive_interface_a_pkg.sub",
        }
        assert vis_excl_fps["visibility_breach_a_pkg.sub"] != vis_excl_fps["exclusive_interface_a_pkg.sub"]

        # 4. public_interface vs private_symbol on identical (a, b, _priv, a.py)
        edge_priv = DependencyGraph.from_import_statements(
            [ImportStatement("a", "b", loc, ImportKind.FROM, imported_symbol="_priv")]
        )
        res_pub = ModulePolicyContract(
            policies=[ModulePolicy(path="b", public_interface=("public_fn",))]
        ).evaluate(edge_priv)
        res_priv = ModulePolicyContract(policies=[ModulePolicy(path="b")]).evaluate(edge_priv)
        fp_pub = res_pub.findings[0].fingerprint
        fp_priv = res_priv.findings[0].fingerprint
        assert res_pub.findings[0].id == "public_interface_a_b__priv"
        assert res_priv.findings[0].id == "private_symbol_a_b__priv"
        assert fp_pub != fp_priv

        all_seven = [
            fp_by_id["cannot_depend_a_b"],
            fp_by_id["deprecated_dep_a_b"],
            fp_by_id["undeclared_dep_a_b"],
            vis_excl_fps["visibility_breach_a_pkg.sub"],
            vis_excl_fps["exclusive_interface_a_pkg.sub"],
            fp_pub,
            fp_priv,
        ]
        assert len(set(all_seven)) == 7


