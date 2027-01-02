"""Unit tests for core domain models."""

from datetime import date, timedelta
from pathlib import Path

import pytest

from buttress.domain.finding import Finding, Severity
from buttress.domain.module import (
    Module,
    ModuleId,
    Project,
    SourceFile,
    SourceLocation,
)
from buttress.domain.policy import DeprecatedDependency, ModulePolicy
from buttress.domain.suppression import (
    Suppression,
    SuppressionKind,
    SuppressionManager,
)


class TestSourceLocation:
    def test_valid_location(self) -> None:
        loc = SourceLocation(Path("foo/bar.py"), 10, 4, 10, 20)
        assert loc.file_path == Path("foo/bar.py")
        assert loc.line == 10
        assert loc.column == 4
        assert loc.format_coordinates() == "foo/bar.py:10:4"

    def test_invalid_line_or_column(self) -> None:
        with pytest.raises(ValueError, match="Line number must be >= 1"):
            SourceLocation(Path("foo.py"), 0, 0)

        with pytest.raises(ValueError, match="Column number must be >= 0"):
            SourceLocation(Path("foo.py"), 1, -1)


class TestModuleId:
    def test_module_id_properties(self) -> None:
        mod = ModuleId("myapp.domain.entities.user")
        assert mod.name == "myapp.domain.entities.user"
        assert mod.parts == ("myapp", "domain", "entities", "user")
        assert not mod.is_root
        assert mod.parent == ModuleId("myapp.domain.entities")
        assert mod.root() == ModuleId("myapp")

    def test_root_module(self) -> None:
        mod = ModuleId("myapp")
        assert mod.is_root
        assert mod.parent is None
        assert mod.root() == mod

    def test_is_submodule_of(self) -> None:
        user_mod = ModuleId("myapp.domain.user")
        domain_mod = ModuleId("myapp.domain")
        root_mod = ModuleId("myapp")
        other_mod = ModuleId("other.pkg")

        assert user_mod.is_submodule_of(domain_mod)
        assert user_mod.is_submodule_of(root_mod)
        assert not domain_mod.is_submodule_of(user_mod)
        assert not user_mod.is_submodule_of(user_mod)
        assert not user_mod.is_submodule_of(other_mod)

    def test_is_sibling_of(self) -> None:
        user_mod = ModuleId("myapp.domain.user")
        order_mod = ModuleId("myapp.domain.order")
        service_mod = ModuleId("myapp.services.user_service")

        assert user_mod.is_sibling_of(order_mod)
        assert order_mod.is_sibling_of(user_mod)
        assert not user_mod.is_sibling_of(service_mod)
        assert not user_mod.is_sibling_of(user_mod)

    def test_matches_pattern(self) -> None:
        mod = ModuleId("myapp.services.auth.jwt")

        assert mod.matches_pattern("*")
        assert mod.matches_pattern("myapp.services.auth.jwt")
        assert mod.matches_pattern("myapp.services.auth.*")
        assert mod.matches_pattern("myapp.**")
        assert mod.matches_pattern("myapp.services.**")
        assert not mod.matches_pattern("myapp.domain.*")
        assert not mod.matches_pattern("other.**")

    @pytest.mark.parametrize(
        ("module_name", "pattern", "expected"),
        [
            ("app.a.b.c", "app.a.*", False),
            ("app.a.b", "app.a.*", True),
            ("app.c", "app.**.c", True),
            ("app.x.c", "app.**.c", True),
            ("app.x.y.c", "app.**.c", True),
            ("app.domain", "app.domain.**", True),
            ("app.domain.sub", "app.domain.**", True),
            ("app.domain_other", "app.domain.**", False),
            ("app.a.b.c", "app.*.**.c", True),
            ("app.a.c", "app.*.**.c", True),
            ("app.c", "app.*.**.c", False),
            ("c", "**.c", True),
            ("app.c", "**.c", True),
            ("app.x.c", "**.c", True),
            ("xc", "**.c", False),
            ("app.xc", "**.c", False),
            ("app.c", "app.**.**.c", True),
            ("app.x.y.c", "app.**.**.c", True),
            ("app", "app.**.**", True),
            ("app.sub1.mod", "app.sub*.mod", True),
            ("app.sub.a.mod", "app.sub*.mod", False),
            ("app.a", "app.a.*", False),
            ("MyApp.Domain.Models", "myapp.domain.*", False),
        ],
    )
    def test_matches_pattern_unified_globs(
        self, module_name: str, pattern: str, expected: bool
    ) -> None:
        assert ModuleId(module_name).matches_pattern(pattern) is expected

    def test_matches_pattern_is_case_sensitive(self) -> None:
        mod = ModuleId("MyApp.Domain.Models")

        assert mod.matches_pattern("MyApp.Domain.*")
        assert not mod.matches_pattern("myapp.domain.*")
        assert not mod.matches_pattern("MYAPP.DOMAIN.*")


class TestProjectAndModule:
    def test_project_module_lookup(self) -> None:
        root = Path("/repo")
        src_file = SourceFile(
            path=Path("/repo/src/pkg/mod.py"),
            relative_path=Path("pkg/mod.py"),
            module_id=ModuleId("pkg.mod"),
            source_root=Path("/repo/src"),
            is_package_init=False,
        )
        mod = Module(id=ModuleId("pkg.mod"), source_files=(src_file,))
        project = Project(
            root_path=root,
            source_roots=(Path("/repo/src"),),
            modules={"pkg.mod": mod},
        )

        assert project.contains_module("pkg.mod")
        assert not project.contains_module("pkg.other")
        assert project.get_module("pkg.mod") == mod
        assert project.matching_modules("pkg.*") == [mod]
        assert project.matching_modules("other.*") == []


class TestModulePolicy:
    def test_module_policy_semantics(self) -> None:
        policy = ModulePolicy(
            path="myapp.domain",
            depends_on=("myapp.utils",),
            cannot_depend_on=("myapp.infrastructure",),
            visibility=("myapp.*",),
        )

        assert policy.matches_source("myapp.domain")
        assert policy.matches_source("myapp.domain.models")
        assert not policy.matches_source("myapp.services")

        assert policy.allows_dependency("myapp.utils")
        assert policy.allows_dependency("myapp.utils.helpers")
        assert not policy.allows_dependency("myapp.infrastructure")
        assert not policy.allows_dependency("myapp.services")

        assert policy.allows_dependent("myapp.services")
        assert not policy.allows_dependent("external.lib")

    def test_policy_and_deprecated_matching_are_case_sensitive(self) -> None:
        policy = ModulePolicy(
            path="app",
            depends_on=("pkg.HTTP*",),
            cannot_depend_on=("pkg.Secret*",),
            visibility=("pkg.Web*",),
        )

        assert policy.allows_dependency("pkg.HTTPClient")
        assert not policy.allows_dependency("pkg.httpclient")

        assert policy.forbids_dependency("pkg.Secrets")
        assert not policy.forbids_dependency("pkg.secrets")

        assert policy.allows_dependent("pkg.WebAPI")
        assert not policy.allows_dependent("pkg.webapi")

        dep = DeprecatedDependency(source="pkg.Old*", target="pkg.Legacy*")
        assert dep.matches("pkg.OldService", "pkg.LegacyDB")
        assert not dep.matches("pkg.oldservice", "pkg.LegacyDB")
        assert not dep.matches("pkg.OldService", "pkg.legacydb")


class TestSuppression:
    def test_inline_suppression_matching(self) -> None:
        loc = SourceLocation(Path("src/a.py"), 15, 0)
        supp = Suppression(
            kind=SuppressionKind.INLINE_COMMENT,
            source_module="pkg.a",
            location=loc,
            rule_name="LayerRule",
        )

        finding_matching = Finding(
            id="f1",
            rule_name="LayerRule",
            contract_type="layers",
            severity=Severity.ERROR,
            message="Violation",
            location=loc,
            import_chain=("pkg.a", "pkg.b"),
        )
        finding_different_line = Finding(
            id="f2",
            rule_name="LayerRule",
            contract_type="layers",
            severity=Severity.ERROR,
            message="Violation",
            location=SourceLocation(Path("src/a.py"), 20, 0),
            import_chain=("pkg.a", "pkg.b"),
        )

        assert supp.matches(finding_matching)
        assert not supp.matches(finding_different_line)

    def test_expiration(self) -> None:
        past_date = (date.today() - timedelta(days=1)).isoformat()
        future_date = (date.today() + timedelta(days=10)).isoformat()

        expired_supp = Suppression(
            kind=SuppressionKind.CONFIG_RULE,
            source_module="pkg.a",
            expires=past_date,
        )
        valid_supp = Suppression(
            kind=SuppressionKind.CONFIG_RULE,
            source_module="pkg.a",
            expires=future_date,
        )

        assert expired_supp.is_expired()
        assert not valid_supp.is_expired()

    @pytest.mark.parametrize("expires", ["not-a-date", "2025/01/01", "2025-13-01", "20250101"])
    def test_expiration_rejects_malformed_date(self, expires: str) -> None:
        supp = Suppression(
            kind=SuppressionKind.CONFIG_RULE,
            source_module="pkg.a",
            expires=expires,
        )
        with pytest.raises(ValueError, match="Invalid suppression expiration date"):
            supp.is_expired()

    def test_expiration_empty_never_expires(self) -> None:
        for expires in (None, ""):
            supp = Suppression(
                kind=SuppressionKind.CONFIG_RULE,
                source_module="pkg.a",
                expires=expires,
            )
            assert supp.is_expired() is False

    def test_suppression_manager(self) -> None:
        supp = Suppression(
            kind=SuppressionKind.CONFIG_RULE,
            source_module="pkg.a",
            target_module="pkg.b",
        )
        mgr = SuppressionManager([supp])

        f1 = Finding(
            id="f1",
            rule_name="forbidden",
            contract_type="forbidden",
            severity=Severity.ERROR,
            message="err",
            import_chain=("pkg.a", "pkg.b"),
        )
        f2 = Finding(
            id="f2",
            rule_name="forbidden",
            contract_type="forbidden",
            severity=Severity.ERROR,
            message="err",
            import_chain=("pkg.a", "pkg.c"),
        )

        active, suppressed = mgr.filter_findings([f1, f2])
        assert len(active) == 1
        assert active[0].id == "f2"
        assert len(suppressed) == 1
        assert suppressed[0].id == "f1"
        assert supp.is_used
        assert len(mgr.get_unmatched_suppressions()) == 0

    def test_suppression_manager_resets_is_used_across_evaluations(self) -> None:
        supp = Suppression(
            kind=SuppressionKind.CONFIG_RULE,
            source_module="pkg.a",
            target_module="pkg.b",
        )
        mgr = SuppressionManager([supp])

        matching = Finding(
            id="f1",
            rule_name="forbidden",
            contract_type="forbidden",
            severity=Severity.ERROR,
            message="err",
            import_chain=("pkg.a", "pkg.b"),
        )
        non_matching = Finding(
            id="f2",
            rule_name="forbidden",
            contract_type="forbidden",
            severity=Severity.ERROR,
            message="err",
            import_chain=("pkg.a", "pkg.c"),
        )

        active1, suppressed1 = mgr.filter_findings([matching])
        assert active1 == []
        assert [f.id for f in suppressed1] == ["f1"]
        assert supp.is_used is True
        assert mgr.get_unmatched_suppressions() == []
        assert mgr.audit_summary() == {
            "total_suppressions": 1,
            "used_suppressions": 1,
            "unmatched_suppressions": 0,
            "expired_suppressions": 0,
        }

        active2, suppressed2 = mgr.filter_findings([non_matching])
        assert [f.id for f in active2] == ["f2"]
        assert suppressed2 == []
        assert supp.is_used is False
        assert mgr.get_unmatched_suppressions() == [supp]
        assert mgr.audit_summary() == {
            "total_suppressions": 1,
            "used_suppressions": 0,
            "unmatched_suppressions": 1,
            "expired_suppressions": 0,
        }

    def test_config_suppression_matching_is_case_sensitive(self) -> None:
        supp = Suppression(
            kind=SuppressionKind.CONFIG_RULE,
            source_module="pkg.Service*",
            target_module="pkg.Repo*",
            rule_name="forbidden",
        )
        exact_case = Finding(
            id="f1",
            rule_name="forbidden",
            contract_type="forbidden",
            severity=Severity.ERROR,
            message="err",
            import_chain=("pkg.ServiceA", "pkg.RepoB"),
        )
        wrong_source_case = Finding(
            id="f2",
            rule_name="forbidden",
            contract_type="forbidden",
            severity=Severity.ERROR,
            message="err",
            import_chain=("pkg.servicea", "pkg.RepoB"),
        )
        wrong_target_case = Finding(
            id="f3",
            rule_name="forbidden",
            contract_type="forbidden",
            severity=Severity.ERROR,
            message="err",
            import_chain=("pkg.ServiceA", "pkg.repob"),
        )

        assert supp.matches(exact_case)
        assert not supp.matches(wrong_source_case)
        assert not supp.matches(wrong_target_case)

