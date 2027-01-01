"""Unit tests for the Python import discovery and static analysis engine."""

from pathlib import Path

import pytest

from buttress.analysis.external import ExternalDependencyResolver
from buttress.analysis.extractor import (
    extract_inline_suppressions,
    extract_inline_suppressions_libcst,
    extract_source_imports,
)
from buttress.analysis.interfaces import extract_public_interface
from buttress.analysis.resolver import ImportResolver
from buttress.analysis.scanner import ProjectScanner
from buttress.analysis.stdlib import is_stdlib_module
from buttress.configuration.models import ButtressConfig
from buttress.domain.exceptions import InvalidRelativeImportError, PythonSyntaxAnalysisError
from buttress.domain.finding import Finding, Severity
from buttress.domain.import_statement import ImportKind, ImportStatement
from buttress.domain.module import Module, ModuleId, Project, SourceLocation
from buttress.domain.suppression import SuppressionManager
from buttress.infrastructure.cache.manager import CacheManager


def _suppression_test_finding(
    finding_id: str,
    file_path: Path,
    line: int,
    rule_name: str = "NoForbidden",
) -> Finding:
    return Finding(
        id=finding_id,
        rule_name=rule_name,
        contract_type="forbidden",
        severity=Severity.ERROR,
        message=f"finding {finding_id}",
        location=SourceLocation(file_path, line, 0),
    )


class TestStdlibAndExternalClassifiers:
    def test_stdlib_detection(self) -> None:
        assert is_stdlib_module("sys")
        assert is_stdlib_module("os")
        assert is_stdlib_module("os.path")
        assert is_stdlib_module("pathlib")
        assert is_stdlib_module("ast")
        assert is_stdlib_module("json")
        assert is_stdlib_module("typing")
        assert is_stdlib_module("collections.abc")

        assert not is_stdlib_module("myapp")
        assert not is_stdlib_module("click")
        assert not is_stdlib_module("pydantic")
        assert not is_stdlib_module("non_existent_module_xyz")

    def test_external_distribution_resolver(self) -> None:
        resolver = ExternalDependencyResolver()
        # In this Python test environment, click and pydantic are installed
        assert resolver.is_installed_external("click")
        assert resolver.is_installed_external("pydantic")
        assert not resolver.is_installed_external("myapp_custom_local")


class TestSourceImportExtractor:
    def test_extract_direct_and_from_imports(self, tmp_path: Path) -> None:
        code = """
import os
import sys as system
from pathlib import Path
from math import sqrt as square_root, pi
"""
        py_file = tmp_path / "sample.py"
        py_file.write_text(code, encoding="utf-8")

        imports, suppressions = extract_source_imports(code, py_file, "myapp.sample")
        assert len(imports) == 5
        targets = [i.target_module for i in imports]
        assert "os" in targets
        assert "sys" in targets
        assert "pathlib" in targets
        assert "math" in targets

        # Check alias
        sys_imp = next(i for i in imports if i.target_module == "sys")
        assert sys_imp.alias == "system"

        # Check imported symbols
        math_imps = [i for i in imports if i.target_module == "math"]
        syms = {i.imported_symbol for i in math_imps}
        assert syms == {"sqrt", "pi"}

    def test_extract_type_checking_imports(self, tmp_path: Path) -> None:
        code = """
import typing
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import myapp.types
    from myapp.models import User
"""
        py_file = tmp_path / "typing_sample.py"
        py_file.write_text(code, encoding="utf-8")

        imports, _ = extract_source_imports(code, py_file, "myapp.typing_sample")
        tc_imports = [i for i in imports if i.is_type_checking]
        assert len(tc_imports) == 2
        tc_targets = {i.target_module for i in tc_imports}
        assert "myapp.types" in tc_targets
        assert "myapp.models" in tc_targets

    def test_extract_dynamic_imports(self, tmp_path: Path) -> None:
        code = """
import importlib

mod = importlib.import_module("myapp.plugins.foo")
dyn = __import__("myapp.dynamic")
"""
        py_file = tmp_path / "dynamic_sample.py"
        py_file.write_text(code, encoding="utf-8")

        imports, _ = extract_source_imports(code, py_file, "myapp.dynamic_sample")
        dyn_imports = [i for i in imports if i.is_dynamic]
        assert len(dyn_imports) == 2
        targets = {i.target_module for i in dyn_imports}
        assert "myapp.plugins.foo" in targets
        assert "myapp.dynamic" in targets

    def test_syntax_error_raises_exception(self, tmp_path: Path) -> None:
        code = "def invalid_python(:\n    pass\n"
        py_file = tmp_path / "invalid.py"
        py_file.write_text(code, encoding="utf-8")

        with pytest.raises(PythonSyntaxAnalysisError):
            extract_source_imports(code, py_file, "myapp.invalid")

    def test_extract_inline_suppressions(self, tmp_path: Path) -> None:
        code = """
from myapp.infra import db  # buttress: ignore
from myapp.api import routes  # buttress: ignore[LayersContract]
"""
        py_file = tmp_path / "supp_sample.py"
        py_file.write_text(code, encoding="utf-8")

        supps = extract_inline_suppressions(code, py_file, "myapp.supp_sample")
        assert len(supps) == 2
        assert supps[0].location.line == 2
        assert supps[0].rule_name is None
        assert supps[1].location.line == 3
        assert supps[1].rule_name == "LayersContract"


    @pytest.mark.parametrize("use_libcst", [False, True])
    @pytest.mark.parametrize(
        ("comment", "expected_rule_name"),
        [
            ("# buttress: ignore -- see ticket [123]", None),
            ("# [note] # buttress: ignore", None),
            ("# buttress: ignore[LayersContract]", "LayersContract"),
            ("# buttress: ignore[   ]", None),
            ("# buttress: ignore[]", None),
        ],
    )
    def test_inline_suppression_extracts_only_directive_rule_name(
        self,
        tmp_path: Path,
        use_libcst: bool,
        comment: str,
        expected_rule_name: str | None,
    ) -> None:
        code = f"x = 1  {comment}\n"
        file_path = tmp_path / "suppression_rule.py"

        extractor = (
            extract_inline_suppressions_libcst
            if use_libcst
            else extract_inline_suppressions
        )

        suppressions = extractor(code, file_path, "myapp.suppression_rule")

        assert len(suppressions) == 1
        assert suppressions[0].rule_name == expected_rule_name
        assert suppressions[0].reason == comment

    @pytest.mark.parametrize("use_libcst", [False, True])
    @pytest.mark.parametrize(
        "comment",
        [
            "# buttress: ignored",
            "# buttress: ignore_this",
            "# buttress: ignore[unclosed",
        ],
    )
    def test_inline_suppression_ignores_non_matching_or_malformed_directives(
        self,
        tmp_path: Path,
        use_libcst: bool,
        comment: str,
    ) -> None:
        code = f"import os  {comment}\n"
        file_path = tmp_path / "non_directive.py"

        extractor = (
            extract_inline_suppressions_libcst
            if use_libcst
            else extract_inline_suppressions
        )

        assert extractor(code, file_path, "myapp.non_directive") == []

    @pytest.mark.parametrize("use_libcst", [False, True])
    @pytest.mark.parametrize("encoding", ["latin-1", "ascii"])
    def test_inline_suppression_preserves_unicode_with_pep263_cookie(
        self,
        tmp_path: Path,
        use_libcst: bool,
        encoding: str,
    ) -> None:
        code = (
            f"# -*- coding: {encoding} -*-\n"
            'x = "café"  # buttress: ignore -- café\n'
        )
        file_path = tmp_path / "unicode_suppression.py"

        extractor = (
            extract_inline_suppressions_libcst
            if use_libcst
            else extract_inline_suppressions
        )

        suppressions = extractor(code, file_path, "myapp.unicode_suppression")

        assert len(suppressions) == 1
        assert suppressions[0].location.line == 2
        assert suppressions[0].location.column == 12
        assert suppressions[0].reason == "# buttress: ignore -- café"

    @pytest.mark.parametrize("use_libcst", [False, True])
    def test_intermediate_multiline_suppression_is_limited_to_enclosing_import(
        self, tmp_path: Path, use_libcst: bool
    ) -> None:
        code = (
            "from pkg.first import (\n"
            "    # buttress: ignore\n"
            "    first,\n"
            "    second,\n"
            ")\n"
            "from pkg.second import (\n"
            "    neighbor,\n"
            ")\n"
        )
        file_path = tmp_path / "intermediate.py"
        imports, suppressions = extract_source_imports(
            code, file_path, "pkg.intermediate", use_libcst=use_libcst
        )

        assert len(suppressions) == 1
        assert suppressions[0].line_span == (1, 5)
        findings = [
            _suppression_test_finding(
                stmt.imported_symbol or stmt.target_module,
                file_path,
                stmt.location.line,
            )
            for stmt in imports
        ]
        active, suppressed = SuppressionManager(suppressions).filter_findings(findings)

        assert {finding.id for finding in suppressed} == {"first", "second"}
        assert [finding.id for finding in active] == ["neighbor"]

    @pytest.mark.parametrize("use_libcst", [False, True])
    def test_opening_closing_and_alias_line_suppression_matching_is_preserved(
        self, tmp_path: Path, use_libcst: bool
    ) -> None:
        code = (
            "from pkg.opening import (  # buttress: ignore\n"
            "    open_one,\n"
            "    open_two,\n"
            ")\n"
            "from pkg.closing import (\n"
            "    close_one,\n"
            "    close_two,\n"
            ")  # buttress: ignore\n"
            "from pkg.aliases import (\n"
            "    alias_one,  # buttress: ignore\n"
            "    alias_two,\n"
            ")\n"
        )
        file_path = tmp_path / "boundaries.py"
        imports, suppressions = extract_source_imports(
            code, file_path, "pkg.boundaries", use_libcst=use_libcst
        )

        assert [suppression.line_span for suppression in suppressions] == [
            (1, 4),
            (5, 8),
            None,
        ]
        findings = [
            _suppression_test_finding(
                stmt.imported_symbol or stmt.target_module,
                file_path,
                stmt.location.line,
            )
            for stmt in imports
        ]
        active, suppressed = SuppressionManager(suppressions).filter_findings(findings)

        assert {finding.id for finding in suppressed} == {
            "open_one",
            "open_two",
            "close_one",
            "close_two",
            "alias_one",
        }
        assert [finding.id for finding in active] == ["alias_two"]

    @pytest.mark.parametrize("use_libcst", [False, True])
    def test_multiline_direct_import_boundary_suppression_matches_imports(
        self, tmp_path: Path, use_libcst: bool
    ) -> None:
        code = "import pkg.first, \\\n    pkg.second  # buttress: ignore\n"
        file_path = tmp_path / "direct_import.py"
        imports, suppressions = extract_source_imports(
            code, file_path, "pkg.direct_import", use_libcst=use_libcst
        )

        assert len(imports) == 2
        assert len(suppressions) == 1
        assert suppressions[0].line_span == (1, 2)
        findings = [
            _suppression_test_finding(
                stmt.target_module,
                file_path,
                stmt.location.line,
            )
            for stmt in imports
        ]
        active, suppressed = SuppressionManager(suppressions).filter_findings(findings)

        assert active == []
        assert {finding.id for finding in suppressed} == {"pkg.first", "pkg.second"}

    @pytest.mark.parametrize("use_libcst", [False, True])
    def test_adjacent_imports_sharing_a_line_attach_suppression_to_one_statement(
        self, tmp_path: Path, use_libcst: bool
    ) -> None:
        code = (
            "from pkg.first import (\n"
            "    first,\n"
            "); from pkg.second import (  # buttress: ignore\n"
            "    second,\n"
            ")\n"
        )
        file_path = tmp_path / "adjacent.py"
        imports, suppressions = extract_source_imports(
            code, file_path, "pkg.adjacent", use_libcst=use_libcst
        )

        assert len(imports) == 2
        assert len(suppressions) == 1
        assert suppressions[0].line_span == (3, 5)
        findings = [
            _suppression_test_finding(
                stmt.imported_symbol or stmt.target_module,
                file_path,
                stmt.location.line,
            )
            for stmt in imports
        ]
        active, suppressed = SuppressionManager(suppressions).filter_findings(findings)

        assert [finding.id for finding in active] == ["first"]
        assert [finding.id for finding in suppressed] == ["second"]

    @pytest.mark.parametrize("use_libcst", [False, True])
    def test_rule_specific_intermediate_suppression_does_not_leak(
        self, tmp_path: Path, use_libcst: bool
    ) -> None:
        code = (
            "from pkg.rules import (\n"
            "    # buttress: ignore[LayersContract]\n"
            "    restricted,\n"
            "    also_restricted,\n"
            ")\n"
            "from pkg.other import (\n"
            "    visible,\n"
            ")\n"
        )
        file_path = tmp_path / "rule_specific.py"
        imports, suppressions = extract_source_imports(
            code, file_path, "pkg.rule_specific", use_libcst=use_libcst
        )
        assert len(suppressions) == 1
        assert suppressions[0].line_span == (1, 5)
        findings = [
            _suppression_test_finding(
                "restricted_layers", file_path, 3, "LayersContract"
            ),
            _suppression_test_finding(
                "restricted_other_rule", file_path, 3, "OtherContract"
            ),
            _suppression_test_finding(
                "second_alias_layers", file_path, 4, "LayersContract"
            ),
            _suppression_test_finding(
                "neighbor_layers",
                file_path,
                next(stmt.location.line for stmt in imports if stmt.imported_symbol == "visible"),
                "LayersContract",
            ),
        ]
        active, suppressed = SuppressionManager(suppressions).filter_findings(findings)

        assert {finding.id for finding in suppressed} == {
            "restricted_layers",
            "second_alias_layers",
        }
        assert {finding.id for finding in active} == {
            "restricted_other_rule",
            "neighbor_layers",
        }

    @pytest.mark.parametrize("use_libcst", [False, True])
    def test_suppression_inside_unrelated_statement_is_not_attached_to_imports(
        self, tmp_path: Path, use_libcst: bool
    ) -> None:
        code = (
            "from pkg.first import (\n"
            "    first,\n"
            ")\n"
            "values = (\n"
            "    # buttress: ignore\n"
            "    calculate(),\n"
            ")\n"
            "from pkg.second import (\n"
            "    second,\n"
            ")\n"
        )
        file_path = tmp_path / "unrelated.py"
        imports, suppressions = extract_source_imports(
            code, file_path, "pkg.unrelated", use_libcst=use_libcst
        )

        assert len(suppressions) == 1
        assert suppressions[0].line_span is None
        findings = [
            _suppression_test_finding(
                stmt.imported_symbol or stmt.target_module,
                file_path,
                stmt.location.line,
            )
            for stmt in imports
        ]
        findings.append(_suppression_test_finding("unrelated", file_path, 6))
        active, suppressed = SuppressionManager(suppressions).filter_findings(findings)

        assert suppressed == []
        assert {finding.id for finding in active} == {
            "first",
            "second",
            "unrelated",
        }


class TestPublicInterfaceExtractor:
    def test_extract_all_list(self, tmp_path: Path) -> None:
        code = """
__all__ = ["PublicClass", "public_func"]

class PublicClass:
    pass

class InternalClass:
    pass

def public_func():
    pass
"""
        py_file = tmp_path / "interfaces.py"
        py_file.write_text(code, encoding="utf-8")

        symbols = extract_public_interface(code, py_file)
        assert symbols == ["PublicClass", "public_func"]

    def test_extract_annotated_all_list(self, tmp_path: Path) -> None:
        code = """
__all__: list[str] = ["PublicApi"]
def helper(): pass
class PublicApi: pass
"""
        py_file = tmp_path / "annotated_interfaces.py"
        py_file.write_text(code, encoding="utf-8")

        symbols = extract_public_interface(code, py_file)
        assert symbols == ["PublicApi"]

    def test_extract_fallback_public_symbols(self, tmp_path: Path) -> None:
        code = """
class MyClass:
    pass

def helper():
    pass

def _private_func():
    pass

CONST = 10
_INTERNAL_CONST = 20
"""
        py_file = tmp_path / "fallback_interfaces.py"
        py_file.write_text(code, encoding="utf-8")

        symbols = extract_public_interface(code, py_file)
        assert "MyClass" in symbols
        assert "helper" in symbols
        assert "CONST" in symbols
        assert "_private_func" not in symbols
        assert "_INTERNAL_CONST" not in symbols


class TestImportResolver:
    def test_resolve_relative_imports(self) -> None:
        # Create a mock project with modules
        mod_user = Module(id=ModuleId("pkg.domain.user"))
        mod_model = Module(id=ModuleId("pkg.domain.model"))
        mod_init = Module(id=ModuleId("pkg.domain"), is_package=True)
        project = Project(
            root_path=Path("/repo"),
            source_roots=(Path("/repo/src"),),
            modules={
                "pkg.domain.user": mod_user,
                "pkg.domain.model": mod_model,
                "pkg.domain": mod_init,
            },
        )
        resolver = ImportResolver(project)

        loc = SourceLocation(Path("src/pkg/domain/user.py"), 5, 0)
        # In pkg.domain.user: 'from .model import Model'
        stmt = ImportStatement(
            source_module="pkg.domain.user",
            target_module=".model",
            location=loc,
            kind=ImportKind.RELATIVE,
            imported_symbol="Model",
        )

        resolved = resolver.resolve(stmt)
        assert resolved.target_module == "pkg.domain.model"
        assert resolved.imported_symbol == "Model"

    @pytest.mark.parametrize(
        ("source", "call", "expected"),
        [
            ("pkg.loader", '__import__(".sub")', "<dynamic>"),
            ("pkg.loader", '__import__(".sub", level=0)', "<dynamic>"),
            ("pkg.loader", '__import__("sub", level=0)', "sub"),
            ("pkg.loader", '__import__("sub", level=1)', "pkg.sub"),
            ("pkg.inner.loader", 'builtins.__import__("sub", {}, {}, (), 2)', "pkg.sub"),
            ("pkg.loader", '__import__("sub", level=depth)', "<dynamic>"),
            ("pkg.loader", '__import__("sub", level=True)', "<dynamic>"),
            ("pkg.loader", '__import__("sub", **kwargs)', "<dynamic>"),
            ("pkg.loader", '__import__("sub", *args)', "<dynamic>"),
            ("pkg.loader", '__import__("sub", level=10_000_000)', "<dynamic>"),
            ("pkg.loader", 'importlib.import_module(".sub")', "<dynamic>"),
            ("pkg.loader", 'importlib.import_module(".sub", "other")', "other.sub"),
            ("script", 'importlib.import_module(".helper", "mypkg")', "mypkg.helper"),
            ("script", 'importlib.import_module(".helper", package="mypkg")', "mypkg.helper"),
            ("caller.nested", 'import_module(name="..helper", package="mypkg.sub")', "mypkg.helper"),
            ("caller.nested", 'importlib.import_module(".", "mypkg.sub")', "mypkg.sub"),
            ("caller.nested", 'importlib.import_module("mypkg.helper", package=unknown)', "mypkg.helper"),
            ("caller.nested", 'importlib.import_module(".helper", package=unknown)', "<dynamic>"),
            ("caller.nested", 'importlib.import_module(".helper", package=__package__)', "<dynamic>"),
            ("script", 'importlib.import_module(".helper")', "<dynamic>"),
            ("script", 'importlib.import_module(".helper", None)', "<dynamic>"),
            ("script", 'importlib.import_module(".helper", package="")', "<dynamic>"),
            ("script", 'importlib.import_module(".helper", package="   ")', "<dynamic>"),
            ("script", 'importlib.import_module(".helper", package="mypkg.")', "<dynamic>"),
            ("script", 'importlib.import_module(".helper", package=".mypkg")', "<dynamic>"),
        ],
    )
    def test_dynamic_import_package_resolution(self, source: str, call: str, expected: str) -> None:
        project = Project(Path("."), (Path("."),), {
            source: Module(ModuleId(source)),
            "mypkg.helper": Module(ModuleId("mypkg.helper")),
            "mypkg.sub": Module(ModuleId("mypkg.sub"), is_package=True),
            "caller.helper": Module(ModuleId("caller.helper")),
        })
        statements, _ = extract_source_imports(call, Path("caller.py"), source)
        resolved = ImportResolver(project).resolve(statements[0])
        assert resolved.target_module == expected
        assert resolved.source_module == source
        assert resolved.is_dynamic

    def test_dynamic_import_package_out_of_bounds(self) -> None:
        source = "caller.deep.module"
        project = Project(Path("."), (Path("."),), {source: Module(ModuleId(source))})
        statements, _ = extract_source_imports(
            'importlib.import_module("..helper", "mypkg")', Path("caller.py"), source
        )
        with pytest.raises(InvalidRelativeImportError):
            ImportResolver(project).resolve(statements[0])

    def test_relative_import_out_of_bounds_raises_error(self) -> None:
        mod = Module(id=ModuleId("pkg.user"))
        project = Project(
            root_path=Path("/repo"),
            source_roots=(Path("/repo/src"),),
            modules={"pkg.user": mod},
        )
        resolver = ImportResolver(project)

        loc = SourceLocation(Path("src/pkg/user.py"), 1, 0)
        # Attempt to go 3 levels up from pkg.user (depth 2)
        stmt = ImportStatement(
            source_module="pkg.user",
            target_module="...outside",
            location=loc,
            kind=ImportKind.RELATIVE,
        )

        with pytest.raises(InvalidRelativeImportError):
            resolver.resolve(stmt)


class TestProjectScannerIntegration:
    def test_full_project_scan(self, tmp_path: Path) -> None:
        # Setup synthetic project layout
        src = tmp_path / "src"
        src.mkdir()
        pkg = src / "demo"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")

        domain = pkg / "domain.py"
        domain.write_text(
            """
import os
from demo.utils import helper

class Entity:
    pass
""",
            encoding="utf-8",
        )

        utils = pkg / "utils.py"
        utils.write_text(
            """
def helper():
    return 42
""",
            encoding="utf-8",
        )

        config = ButtressConfig(source_roots=["src"])
        scanner = ProjectScanner()
        scan_result = scanner.scan(tmp_path, config)

        assert scan_result.scanned_files_count == 3
        assert scan_result.project.contains_module("demo")
        assert scan_result.project.contains_module("demo.domain")
        assert scan_result.project.contains_module("demo.utils")

        # Verify dependency edge in the graph
        assert scan_result.graph.has_edge("demo.domain", "demo.utils")
        assert not scan_result.graph.has_edge("demo.utils", "demo.domain")
        assert scan_result.graph.direct_dependencies("demo.domain") == {"demo.utils"}

        # Verify that edge sites have relative file paths (not absolute)
        edge = scan_result.graph.get_edge("demo.domain", "demo.utils")
        assert edge is not None and len(edge.sites) > 0
        loc_path = edge.sites[0].location.file_path
        assert not loc_path.is_absolute()
        assert loc_path.as_posix() == "src/demo/domain.py"

    def test_dynamic_relative_imports_survive_cached_scan(self, tmp_path: Path) -> None:
        src = tmp_path / "src"
        pkg = src / "mypkg"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "helper.py").write_text("", encoding="utf-8")
        (src / "caller.py").write_text(
            'importlib.import_module(".helper", package="mypkg")\n'
            'importlib.import_module(".helper", package=unknown)\n',
            encoding="utf-8",
        )
        config = ButtressConfig(source_roots=["src"])
        cache_dir = tmp_path / "cache"
        for _ in range(2):
            # A fresh manager exercises SQLite deserialization on the second scan.
            result = ProjectScanner(cache_manager=CacheManager(cache_dir)).scan(tmp_path, config)
            assert result.graph.has_edge("caller", "mypkg.helper")
            assert {stmt.target_module for stmt in result.dynamic_imports} == {
                "mypkg.helper", "<dynamic>",
            }
            assert not result.unresolved_imports

    def test_extractor_dynamic_import_with_keyword_arg(self, tmp_path: Path) -> None:
        code = """
import importlib
mod1 = importlib.import_module(name="pkg.kw_target")
mod2 = importlib.import_module(name="pkg.sub.target")
"""
        py_file = tmp_path / "dynamic_kw.py"
        py_file.write_text(code, encoding="utf-8")

        imports, _ = extract_source_imports(code, py_file, "pkg.dynamic_kw")
        dynamic_targets = [i.target_module for i in imports if i.is_dynamic]
        assert "pkg.kw_target" in dynamic_targets
        assert "pkg.sub.target" in dynamic_targets

    def test_try_except_conditional_import_classification_and_depth_restoration(self, tmp_path: Path) -> None:
        """Verify conditional classification across try/except clauses, non-import handlers, and nested scopes."""
        from buttress.analysis.extractor import ImportExtractorVisitor

        code = """
import top_before

try:
    import try_body_opt
except ImportError:
    import except_imp_fallback
except ModuleNotFoundError:
    import except_mod_fallback
else:
    import try_else_opt
finally:
    import try_finally_opt

try:
    import non_import_try_body
except ValueError:
    import non_import_handler_dep
else:
    import non_import_else_dep
finally:
    import non_import_finally_dep

if sys.version_info >= (3, 10):
    try:
        import nested_env_try_dep
    except ImportError:
        import nested_env_fallback
import after_env_guard

from typing import TYPE_CHECKING
if TYPE_CHECKING:
    try:
        import tc_try_dep
    except ImportError:
        import tc_fallback_dep

import top_after
"""
        py_file = tmp_path / "try_variants.py"
        py_file.write_text(code, encoding="utf-8")

        imports, _ = extract_source_imports(code, py_file, "pkg.try_variants")
        by_target = {imp.target_module: imp for imp in imports}

        assert by_target["top_before"].is_conditional is False
        assert by_target["try_body_opt"].is_conditional is True
        assert by_target["except_imp_fallback"].is_conditional is False
        assert by_target["except_mod_fallback"].is_conditional is False
        assert by_target["try_else_opt"].is_conditional is False
        assert by_target["try_finally_opt"].is_conditional is False

        assert by_target["non_import_try_body"].is_conditional is False
        assert by_target["non_import_handler_dep"].is_conditional is False
        assert by_target["non_import_else_dep"].is_conditional is False
        assert by_target["non_import_finally_dep"].is_conditional is False

        assert by_target["nested_env_try_dep"].is_conditional is True
        assert by_target["nested_env_fallback"].is_conditional is True
        assert by_target["after_env_guard"].is_conditional is False

        assert by_target["tc_try_dep"].is_type_checking is True
        assert by_target["tc_try_dep"].is_conditional is True
        assert by_target["tc_fallback_dep"].is_type_checking is True
        assert by_target["tc_fallback_dep"].is_conditional is False
        assert by_target["top_after"].is_conditional is False

        # Ensure _conditional_depth is restored cleanly even when child traversal raises
        visitor = ImportExtractorVisitor("pkg.err", py_file, ["try:", "    x", "except ImportError:", "    pass"])

        import ast as _ast

        def _failing_import(_node: _ast.Import) -> None:
            raise RuntimeError("traversal error")

        dummy_try = _ast.parse("try:\n    import dependency\nexcept ImportError:\n    pass\n").body[0]
        visitor.visit_Import = _failing_import  # type: ignore[method-assign]
        with pytest.raises(RuntimeError, match="traversal error"):
            visitor.visit_Try(dummy_try)  # type: ignore[arg-type]
        assert visitor._conditional_depth == 0

    def test_try_star_except_star_conditional_imports(self, tmp_path: Path) -> None:
        """Verify Python 3.11+ try/except* (ast.TryStar) conditional import classification and strict exemptions."""
        import sys

        if sys.version_info < (3, 11):
            pytest.skip("except* (PEP 654 / ast.TryStar) syntax requires Python 3.11+")

        code = """
import top_unconditional

try:
    import primary_star_opt
except* ImportError:
    import fallback_star_imp
except* ModuleNotFoundError:
    import fallback_star_mod
else:
    import star_else_opt
finally:
    import star_finally_opt

try:
    import nested_outer_star
    try:
        import nested_inner_star
    except* (ImportError, OSError):
        import nested_inner_fallback
except* ValueError:
    import outer_non_import_star_handler

try:
    import star_non_import_only
except* ValueError:
    import star_value_error_dep

import trailing_unconditional
"""
        py_file = tmp_path / "trystar_sample.py"
        py_file.write_text(code, encoding="utf-8")

        imports, _ = extract_source_imports(code, py_file, "pkg.trystar_sample")
        by_target = {imp.target_module: imp for imp in imports}

        assert by_target["top_unconditional"].is_conditional is False
        assert by_target["primary_star_opt"].is_conditional is True
        assert by_target["fallback_star_imp"].is_conditional is False
        assert by_target["fallback_star_mod"].is_conditional is False
        assert by_target["star_else_opt"].is_conditional is False
        assert by_target["star_finally_opt"].is_conditional is False

        # Inner try/except* ImportError is conditional, while outer except* ValueError is not
        assert by_target["nested_outer_star"].is_conditional is False
        assert by_target["nested_inner_star"].is_conditional is True
        assert by_target["nested_inner_fallback"].is_conditional is False
        assert by_target["outer_non_import_star_handler"].is_conditional is False

        assert by_target["star_non_import_only"].is_conditional is False
        assert by_target["star_value_error_dep"].is_conditional is False
        assert by_target["trailing_unconditional"].is_conditional is False

        # End-to-end strict policy exempts unresolved try/except* conditional imports
        from buttress.api.contracts import check_project

        star_proj = tmp_path / "star_strict_proj"
        star_pkg = star_proj / "spkg"
        star_pkg.mkdir(parents=True)
        (star_pkg / "__init__.py").write_text("", encoding="utf-8")
        (star_pkg / "app.py").write_text(
            "try:\n    import missing_opt_star\nexcept* ImportError:\n    missing_opt_star = None\n",
            encoding="utf-8",
        )
        star_cfg = star_proj / "buttress.toml"
        star_cfg.write_text('packages = ["spkg"]\nstrict = true\n', encoding="utf-8")
        assert check_project(root=star_proj, config=star_cfg).passed is True

    def test_nonexistent_submodule_and_shared_namespace_external_not_local(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Issue #13: unverified descendants of local packages must not be classified as local."""
        from buttress.api.contracts import check_project
        from buttress.domain.exceptions import UnresolvedModuleError

        # 1. Nonexistent internal submodule (e.g. import pkg.nonexistent) -> unresolved, strict=True fails
        proj = tmp_path / "nonexistent_submod_proj"
        pkg = proj / "src" / "pkg"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "a.py").write_text("import pkg.nonexistent\nfrom .nonexistent_rel import x\n", encoding="utf-8")

        scanner = ProjectScanner()
        scan_res = scanner.scan(proj, ButtressConfig(source_roots=["src"]))
        unresolved_targets = {stmt.target_module for stmt in scan_res.unresolved_imports}
        assert "pkg.nonexistent" in unresolved_targets
        assert "pkg.nonexistent_rel" in unresolved_targets
        assert "pkg.nonexistent" not in scan_res.graph.nodes
        assert "pkg.nonexistent_rel" not in scan_res.graph.nodes

        resolver = ImportResolver(scan_res.project)
        assert resolver.is_project_module("pkg") is True
        assert resolver.is_project_module("pkg.a") is True
        assert resolver.is_project_module("pkg.nonexistent") is False

        cfg_file = proj / "buttress.toml"
        cfg_file.write_text('source_roots = ["src"]\npackages = ["pkg"]\nstrict = true\n', encoding="utf-8")
        with pytest.raises(UnresolvedModuleError):
            check_project(root=proj, config=cfg_file)

        # 2. Shared namespace prefix with installed third-party distribution (e.g. google.protobuf)
        ns_proj = tmp_path / "shared_ns_proj"
        google_dir = ns_proj / "src" / "google"
        google_dir.mkdir(parents=True)
        (google_dir / "my_app.py").write_text("import google.protobuf\nimport google.protobuf.message\n", encoding="utf-8")

        ext_resolver = ExternalDependencyResolver()
        monkeypatch.setattr(ext_resolver, "_dist_map", {"google": ["protobuf"]})
        ns_scanner = ProjectScanner(external_resolver=ext_resolver)
        ns_scan = ns_scanner.scan(ns_proj, ButtressConfig(source_roots=["src"], include_external=False))

        ns_resolver = ImportResolver(ns_scan.project, external_resolver=ext_resolver)
        assert ns_resolver.is_project_module("google") is True
        assert ns_resolver.is_project_module("google.my_app") is True
        assert ns_resolver.is_project_module("google.protobuf") is False
        assert ns_resolver.is_project_module("google.protobuf.message") is False

        assert ns_scan.unresolved_imports == []
        assert {s.target_module for s in ns_scan.external_imports} == {"google.protobuf", "google.protobuf.message"}
        assert "google.protobuf" not in ns_scan.graph.nodes
        assert "google.protobuf.message" not in ns_scan.graph.nodes

    def test_multiline_inline_suppressions_and_cache_roundtrip(self, tmp_path: Path) -> None:
        """Issue #15: inline # buttress: ignore on opening/closing lines suppresses multi-line imports."""
        from buttress.domain.finding import Finding, Severity
        from buttress.domain.suppression import SuppressionManager
        from buttress.infrastructure.cache.manager import CacheManager

        proj = tmp_path / "multiline_supp_proj"
        pkg = proj / "src" / "pkg"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "forbidden.py").write_text("secret = 1\nother = 2\n", encoding="utf-8")
        (pkg / "caller_close.py").write_text(
            "from pkg.forbidden import (\n    secret,\n)  # buttress: ignore\n",
            encoding="utf-8",
        )
        (pkg / "caller_open.py").write_text(
            "from pkg.forbidden import (  # buttress: ignore[NoForbidden]\n    secret,\n    other,\n)\n",
            encoding="utf-8",
        )
        (pkg / "caller_alias.py").write_text(
            "from pkg.forbidden import (\n    secret,  # buttress: ignore\n    other,\n)\n",
            encoding="utf-8",
        )

        cache_mgr = CacheManager(cache_dir=tmp_path / "cache", enabled=True)
        scanner = ProjectScanner(cache_manager=cache_mgr)

        # First scan (cold) and second scan (warm cache) must both preserve line_span
        for scan_res in (
            scanner.scan(proj, ButtressConfig(source_roots=["src"])),
            scanner.scan(proj, ButtressConfig(source_roots=["src"])),
        ):
            supp_mgr = SuppressionManager(list(scan_res.suppressions))

            f_close = Finding(
                id="f1",
                rule_name="NoForbidden",
                contract_type="forbidden",
                severity=Severity.ERROR,
                message="forbidden",
                location=SourceLocation(Path("src/pkg/caller_close.py"), 2, 4),
            )
            f_open_1 = Finding(
                id="f2",
                rule_name="NoForbidden",
                contract_type="forbidden",
                severity=Severity.ERROR,
                message="forbidden",
                location=SourceLocation(Path("src/pkg/caller_open.py"), 2, 4),
            )
            f_open_2 = Finding(
                id="f3",
                rule_name="NoForbidden",
                contract_type="forbidden",
                severity=Severity.ERROR,
                message="forbidden",
                location=SourceLocation(Path("src/pkg/caller_open.py"), 3, 4),
            )
            f_alias_hit = Finding(
                id="f4",
                rule_name="NoForbidden",
                contract_type="forbidden",
                severity=Severity.ERROR,
                message="forbidden",
                location=SourceLocation(Path("src/pkg/caller_alias.py"), 2, 4),
            )
            f_alias_miss = Finding(
                id="f5",
                rule_name="NoForbidden",
                contract_type="forbidden",
                severity=Severity.ERROR,
                message="forbidden",
                location=SourceLocation(Path("src/pkg/caller_alias.py"), 3, 4),
            )

            active, suppressed = supp_mgr.filter_findings([f_close, f_open_1, f_open_2, f_alias_hit, f_alias_miss])
            assert [f.id for f in suppressed] == ["f1", "f2", "f3", "f4"]
            assert [f.id for f in active] == ["f5"]

    def test_editable_local_package_does_not_leak_into_external_imports(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Issue #15: editable-installed local project packages must not populate ScanResult.external_imports."""
        proj = tmp_path / "editable_proj"
        pkg = proj / "src" / "editable_pkg"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "b.py").write_text("VAL = 1\n", encoding="utf-8")
        (pkg / "a.py").write_text("import editable_pkg.b\nimport third_party_dep\n", encoding="utf-8")

        ext_resolver = ExternalDependencyResolver()
        monkeypatch.setattr(
            ext_resolver,
            "_dist_map",
            {"editable_pkg": ["editable-pkg"], "third_party_dep": ["third-party-dep"]},
        )

        scanner = ProjectScanner(external_resolver=ext_resolver)
        scan_res = scanner.scan(proj, ButtressConfig(source_roots=["src"]))

        ext_targets = {s.target_module for s in scan_res.external_imports}
        assert ext_targets == {"third_party_dep"}
        assert "editable_pkg.b" not in ext_targets
        assert scan_res.graph.has_edge("editable_pkg.a", "editable_pkg.b")

