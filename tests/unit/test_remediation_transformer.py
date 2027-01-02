"""Unit tests for AST-aware surgical source transformations."""

import ast
from pathlib import Path

import pytest

from buttress.remediation.models import FileEdit
from buttress.remediation.transformer import SourceCodeTransformer, SourceTransformationError


def test_transformer_preserves_crlf_line_endings():
    source = "import os\r\nimport sys\r\n\r\ndef main():\r\n    return 0\r\n"
    modified, edits = SourceCodeTransformer.remove_import(Path("test.py"), source, target_line=1)
    assert "\r\n" in modified
    assert "import os" not in modified
    assert "import sys" in modified
    assert "def main():" in modified


def test_transformer_preserves_comments_and_docstrings():
    source = (
        '"""Module docstring."""\n\n'
        '# Important architecture note\n'
        'import forbidden  # inline note\n'
        'import allowed\n\n'
        'def run():\n'
        '    # inside comment\n'
        '    return 42\n'
    )
    modified, edits = SourceCodeTransformer.remove_import(Path("test.py"), source, target_line=4)
    assert '"""Module docstring."""' in modified
    assert "# Important architecture note" in modified
    assert "import forbidden" not in modified
    assert "import allowed" in modified
    assert "# inside comment" in modified


def test_transformer_removes_single_symbol_from_multi_import():
    source = (
        "from mypkg.utils import helper_a, bad_helper, helper_b\n\n"
        "def run():\n"
        "    return helper_a() + helper_b()\n"
    )
    modified, edits = SourceCodeTransformer.remove_import(
        Path("test.py"), source, target_line=1, symbol="bad_helper"
    )
    assert "bad_helper" not in modified
    assert "from mypkg.utils import helper_a, helper_b" in modified


def test_transformer_wraps_type_checking():
    source = (
        "from typing import Optional\n"
        "from mypkg.models import HeavyModel\n\n"
        "def process(item: HeavyModel) -> None:\n"
        "    pass\n"
    )
    modified, edits = SourceCodeTransformer.wrap_in_type_checking(Path("test.py"), source, target_line=2)
    assert "from typing import TYPE_CHECKING" in modified
    assert "if TYPE_CHECKING:" in modified
    assert "    from mypkg.models import HeavyModel" in modified


def test_transformer_wraps_type_checking_with_existing_block():
    source = (
        "from typing import TYPE_CHECKING\n"
        "from mypkg.models import HeavyModel\n\n"
        "if TYPE_CHECKING:\n"
        "    from mypkg.types import BaseType\n\n"
        "def process(item: HeavyModel) -> None:\n"
        "    pass\n"
    )
    modified, edits = SourceCodeTransformer.wrap_in_type_checking(Path("test.py"), source, target_line=2)
    assert "if TYPE_CHECKING:\n    from mypkg.types import BaseType\n    from mypkg.models import HeavyModel" in modified


def test_transformer_wrap_in_type_checking_handles_single_line_existing_block():
    source = "if TYPE_CHECKING: import typing_only\nimport target_mod\nx: 'target_mod.T'\n"
    modified, _ = SourceCodeTransformer.wrap_in_type_checking(
        Path("a.py"), source, target_line=2
    )
    assert "if TYPE_CHECKING: import typing_only" in modified
    assert "if TYPE_CHECKING:\n    import target_mod" in modified


@pytest.mark.parametrize(
    "nested",
    [
        'if sys.platform == "win32":\n'
        "    if TYPE_CHECKING:\n"
        "        from mypkg.types import BaseType\n",
        "try:\n"
        "    if TYPE_CHECKING:\n"
        "        from mypkg.types import BaseType\n"
        "except ImportError:\n"
        "    pass\n",
        "with suppress(ImportError):\n"
        "    if TYPE_CHECKING:\n"
        "        from mypkg.types import BaseType\n",
    ],
    ids=["if", "try", "with"],
)
def test_wrap_type_checking_creates_top_level_guard_for_nested_blocks(nested):
    model_import = "from mypkg.models import HeavyModel"
    source = (
        "import sys\n"
        "from contextlib import suppress\n"
        "from typing import TYPE_CHECKING\n\n"
        f"{nested}\n"
        f"{model_import}\n\n"
        "x: 'HeavyModel'\n"
    )
    modified, _ = SourceCodeTransformer.wrap_in_type_checking(
        Path("a.py"), source, target_line=source.splitlines().index(model_import) + 1
    )
    assert nested in modified
    assert f"\nif TYPE_CHECKING:\n    {model_import}\n" in modified
    assert modified.count(model_import) == 1


@pytest.mark.parametrize("nested_first", [True, False])
def test_wrap_type_checking_reuses_last_eligible_top_level_guard(nested_first):
    nested = (
        'if sys.platform == "win32":\n'
        "    if TYPE_CHECKING:\n"
        "        from mypkg.win import WinHandle\n"
    )
    top_level = (
        "if TYPE_CHECKING:\n"
        "    from mypkg.types import BaseType\n"
        "if typing.TYPE_CHECKING:\n"
        "        from mypkg.types import OtherType\n"
    )
    source = (
        "import sys\n"
        "import typing\n"
        "from typing import TYPE_CHECKING\n"
        "from mypkg.models import HeavyModel\n\n"
        + (nested + top_level if nested_first else top_level + nested)
        + "\nx: 'HeavyModel'\n"
    )
    modified, _ = SourceCodeTransformer.wrap_in_type_checking(
        Path("a.py"), source, target_line=4
    )
    assert nested in modified
    assert top_level + "        from mypkg.models import HeavyModel\n" in modified
    assert modified.count("from mypkg.models import HeavyModel") == 1


def test_transformer_wrap_in_type_checking_matches_tab_indented_block():
    source = (
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "\tfrom mypkg.types import BaseType\n"
        "from mypkg.models import HeavyModel\n\n"
        "x: 'HeavyModel'\n"
    )
    modified, _ = SourceCodeTransformer.wrap_in_type_checking(
        Path("a.py"), source, target_line=4
    )
    assert "\tfrom mypkg.types import BaseType\n\tfrom mypkg.models import HeavyModel" in modified


def test_transformer_wrap_in_type_checking_handles_multiline_header_inline_body():
    source = (
        "from typing import TYPE_CHECKING\n"
        "if (\n"
        "    TYPE_CHECKING\n"
        "): import typing_only\n"
        "import target_mod\n"
        "x: 'target_mod.T'\n"
    )
    modified, _ = SourceCodeTransformer.wrap_in_type_checking(
        Path("a.py"), source, target_line=5
    )
    assert "): import typing_only" in modified
    assert "if TYPE_CHECKING:\n    import target_mod" in modified


def test_transformer_wrap_in_type_checking_skips_inline_suite_after_multiline_block():
    source = (
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from mypkg.types import BaseType\n"
        "if (\n"
        "    TYPE_CHECKING\n"
        "): import typing_only\n"
        "from mypkg.models import HeavyModel\n"
        "x: 'HeavyModel'\n"
    )
    modified, _ = SourceCodeTransformer.wrap_in_type_checking(
        Path("a.py"), source, target_line=7
    )
    assert (
        "if TYPE_CHECKING:\n"
        "    from mypkg.types import BaseType\n"
        "    from mypkg.models import HeavyModel"
    ) in modified
    assert "): import typing_only" in modified


def test_transformer_replaces_module_target():
    source = (
        "from mypkg.internal.crypto import encrypt\n\n"
        "def secure_data(d):\n"
        "    return encrypt(d)\n"
    )
    modified, edits = SourceCodeTransformer.replace_module_target(
        Path("test.py"),
        source=source,
        target_line=1,
        old_module="mypkg.internal.crypto",
        new_module="mypkg.security",
    )
    assert "from mypkg.security import encrypt" in modified
    assert "mypkg.internal.crypto" not in modified


def test_transformer_removes_ignore_comment():
    source = (
        "import math  # buttress: ignore[forbidden]\n"
        "x = 10\n"
    )
    modified, edits = SourceCodeTransformer.remove_ignore_comment(Path("test.py"), source, target_line=1)
    assert "# buttress: ignore" not in modified
    assert "import math" in modified


@pytest.mark.parametrize(
    ("source", "line"),
    [
        ('msg = "a # buttress: ignore # b"\n', 1),
        ('msg = """first\n# buttress: ignore[r]\nlast"""\n', 2),
        ('msg = "# buttress: ignore"  # ordinary comment\n', 1),
        ("import a  # buttress: ignore\nimport b\n", 2),
        ("import a  # buttress: ignored\n", 1),
        ('msg = """unfinished\n# buttress: ignore\n', 2),
    ],
)
def test_remove_ignore_comment_preserves_non_directives(source, line):
    assert SourceCodeTransformer.remove_ignore_comment(Path("test.py"), source, line) == (source, [])


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("import bad  # buttress: ignore[r] because issue #123\n", "import bad\n"),
        ('msg = "é # buttress: ignore"  # buttress: ignore\n', 'msg = "é # buttress: ignore"\n'),
        ("import a  # buttress: ignore[r] see #123  # noqa: F401\r\n", "import a  # noqa: F401\r\n"),
        ("import a  # noqa  # buttress: ignore[r] see #123\n", "import a  # noqa\n"),
        ("# buttress: ignore[r] see #123\nimport a\n", "import a\n"),
        ("import a  # buttress: ignore # type: ignore", "import a  # type: ignore"),
    ],
)
def test_remove_ignore_comment_edits_only_the_directive(source, expected):
    modified, edits = SourceCodeTransformer.remove_ignore_comment(Path("test.py"), source, 1)
    assert modified == expected
    assert len(edits) == 1
    assert SourceCodeTransformer.apply_edits(source, edits) == expected


def test_transformer_rejects_syntax_errors():
    source = "def foo():\n    return 1\n"
    # An edit that creates broken syntax
    invalid_edit = FileEdit(
        file_path=Path("test.py"),
        start_line=2,
        start_col=4,
        end_line=2,
        end_col=12,
        replacement="def def broken(((",
    )
    with pytest.raises(SourceTransformationError, match="Transformation produced invalid Python syntax"):
        SourceCodeTransformer.apply_edits(source, [invalid_edit])


def test_transformer_preserves_multiline_docstring_blank_lines():
    """Verify that apply_edits does NOT mutate or collapse multi-line strings or docstrings elsewhere."""
    source = (
        'import unwanted\n\n'
        '"""\n'
        'Heading line.\n\n\n\n'
        'Paragraph after 3 blank lines.\n'
        '"""\n\n'
        'def main():\n'
        '    return 0\n'
    )
    modified, edits = SourceCodeTransformer.remove_import(Path("test.py"), source, target_line=1)
    assert "import unwanted" not in modified
    # Exact multi-line string content with consecutive newlines preserved
    assert "Heading line.\n\n\n\nParagraph after 3 blank lines." in modified
    assert "def main():" in modified


def test_transformer_remove_ignore_comment_with_reason_text():
    source = "val = 42  # buttress: ignore[forbidden] -- temporary workaround until v2\n"
    modified, edits = SourceCodeTransformer.remove_ignore_comment(Path("test.py"), source, target_line=1)
    assert "# buttress: ignore" not in modified
    assert "temporary workaround" not in modified
    assert modified.strip() == "val = 42"


def test_transformer_replace_module_target_avoids_substring_false_positive():
    source = (
        "import myapp.internal\n"
        "from myapp.internal import Service\n\n"
        "def run():\n"
        "    return Service()\n"
    )
    # Replacing 'app' should NOT touch 'myapp.internal'
    modified, edits = SourceCodeTransformer.replace_module_target(
        file_path=Path("test.py"),
        source=source,
        target_line=1,
        old_module="app",
        new_module="core",
    )
    assert "myapp.internal" in modified
    assert "mycore" not in modified


def test_transformer_removes_single_module_from_multi_import():
    source = "import bad, os\nx = os.getcwd()\n"
    modified, _ = SourceCodeTransformer.remove_import(
        Path("test.py"), source, target_line=1, symbol="bad"
    )
    assert modified == "import os\nx = os.getcwd()\n"


def test_transformer_removes_correct_dotted_alias_with_shared_root():
    source = "import pkg.good, pkg.bad\nx = 1\n"

    modified, _ = SourceCodeTransformer.remove_import(
        Path("test.py"),
        source,
        target_line=1,
        target_module="pkg.bad",
    )

    assert modified == "import pkg.good\nx = 1\n"


def test_transformer_wraps_correct_dotted_alias_with_shared_root():
    source = (
        "import pkg.good, pkg.bad\n"
        "\n"
        "def run(value: 'pkg.bad.Type'):\n"
        "    pass\n"
    )

    modified, _ = SourceCodeTransformer.wrap_in_type_checking(
        Path("test.py"),
        source,
        target_line=1,
        target_module="pkg.bad",
    )

    # The unrelated import must remain at module level.
    assert "import pkg.good" in modified

    # Only pkg.bad should be moved into TYPE_CHECKING.
    assert "if TYPE_CHECKING:\n    import pkg.bad" in modified
    assert "if TYPE_CHECKING:\n    import pkg.good" not in modified

    before_guard = modified.split("if TYPE_CHECKING:", 1)[0]
    assert "import pkg.bad" not in before_guard


def test_transformer_dotted_alias_edge_cases():
    # Exact match must beat an earlier suffix match.
    assert (
        SourceCodeTransformer.remove_import(
            Path("test.py"),
            "import a.pkg.bad, pkg.bad\n",
            target_line=1,
            target_module="pkg.bad",
        )[0]
        == "import a.pkg.bad\n"
    )

    # Distinct `as` aliases for the same module/symbol must respect `symbol`.
    assert (
        SourceCodeTransformer.remove_import(
            Path("test.py"),
            "import pkg.bad as b1, pkg.bad as b2\n",
            target_line=1,
            symbol="b2",
            target_module="pkg.bad",
        )[0]
        == "import pkg.bad as b1\n"
    )
    assert (
        SourceCodeTransformer.remove_import(
            Path("test.py"),
            "from pkg import bad as b1, bad as b2\n",
            target_line=1,
            symbol="b2",
            target_module="pkg.bad",
        )[0]
        == "from pkg import bad as b1\n"
    )

    # Message-only targeting must select the quoted dotted alias, not the shared root.
    assert (
        SourceCodeTransformer.remove_import(
            Path("test.py"),
            "import pkg.good, pkg.bad\nx = 1\n",
            target_line=1,
            message="Forbidden import 'pkg.bad'",
        )[0]
        == "import pkg.good\nx = 1\n"
    )
    wrapped_msg, _ = SourceCodeTransformer.wrap_in_type_checking(
        Path("test.py"),
        "import pkg.good, pkg.bad\n\ndef f(x: 'pkg.bad.T') -> None:\n    pass\n",
        target_line=1,
        message="Forbidden import 'pkg.bad'",
    )
    assert "import pkg.good" in wrapped_msg
    assert "if TYPE_CHECKING:\n    import pkg.bad" in wrapped_msg
    assert "import pkg.bad" not in wrapped_msg.split("if TYPE_CHECKING:", 1)[0]

    # Exact symbol match must beat root-package fallback (`import pkg.sub, pkg`).
    assert (
        SourceCodeTransformer.remove_import(
            Path("test.py"),
            "import pkg.sub, pkg\n",
            target_line=1,
            symbol="pkg",
        )[0]
        == "import pkg.sub\n"
    )

    # Aliased dotted imports, repeated imports, backslash multiline, and relative ImportFrom.
    assert (
        SourceCodeTransformer.remove_import(
            Path("test.py"),
            "import pkg.good as g, pkg.bad as b\nx = g.val\n",
            target_line=1,
            target_module="pkg.bad",
        )[0]
        == "import pkg.good as g\nx = g.val\n"
    )
    assert (
        SourceCodeTransformer.remove_import(
            Path("test.py"),
            "import pkg.good, \\\n    pkg.bad, \\\n    pkg.other\nx = 1\n",
            target_line=1,
            target_module="pkg.bad",
        )[0]
        == "import pkg.good, pkg.other\nx = 1\n"
    )
    assert (
        SourceCodeTransformer.remove_import(
            Path("test.py"),
            "import pkg.bad, pkg.good, pkg.bad\n",
            target_line=1,
            target_module="pkg.bad",
        )[0]
        == "import pkg.good, pkg.bad\n"
    )
    assert (
        SourceCodeTransformer.remove_import(
            Path("test.py"),
            "from .pkg import good, bad\n",
            target_line=1,
            target_module="app.pkg.bad",
        )[0]
        == "from .pkg import good\n"
    )
    assert (
        SourceCodeTransformer.remove_import(
            Path("test.py"),
            "import pkg.good, pkg.bad; import other\n",
            target_line=1,
            target_module="pkg.bad",
        )[0]
        == "import pkg.good; import other\n"
    )


def test_transformer_handles_semicolon_lines_in_remove_and_wrap():
    assert (
        SourceCodeTransformer.remove_import(Path("test.py"), "import bad; x = 1\n", target_line=1, symbol="bad")[0]
        == "x = 1\n"
    )
    assert (
        SourceCodeTransformer.remove_import(
            Path("test.py"), "a = 1; import bad; x = 2\n", target_line=1, symbol="bad"
        )[0]
        == "a = 1; x = 2\n"
    )
    assert (
        SourceCodeTransformer.remove_import(Path("test.py"), "a = 1; import bad\n", target_line=1, symbol="bad")[0]
        == "a = 1\n"
    )
    assert (
        SourceCodeTransformer.remove_import(
            Path("test.py"), "import good; import bad\ngood.ok()\n", target_line=1, symbol="bad"
        )[0]
        == "import good\ngood.ok()\n"
    )

    wrapped, _ = SourceCodeTransformer.wrap_in_type_checking(
        Path("test.py"),
        "import bad; x = 1\n\ndef f(y: bad.T) -> int:\n    return x\n",
        target_line=1,
        symbol="bad",
    )
    assert "from __future__ import annotations" in wrapped
    assert "if TYPE_CHECKING:\n    import bad" in wrapped
    assert "\nx = 1\n" in wrapped


def test_transformer_wrap_in_type_checking_injects_future_when_split_touches_line_one():
    source = (
        "from mod import A, B\n\n"
        "def f(x: A) -> int:\n"
        "    return B()\n"
    )
    modified, _ = SourceCodeTransformer.wrap_in_type_checking(
        Path("test.py"), source, target_line=1, symbol="A"
    )
    assert modified.startswith("from __future__ import annotations\n\nfrom mod import B")
    assert "if TYPE_CHECKING:\n    from mod import A" in modified


def test_wrap_type_checking_does_not_reuse_aliased_import():
    source = (
        "from typing import TYPE_CHECKING as TC\n"
        "from pkg.bad import Model\n"
        "\n"
        "def process(item: Model) -> None:\n"
        "    pass\n"
    )

    modified, _ = SourceCodeTransformer.wrap_in_type_checking(
        Path("test.py"), source, target_line=2
    )

    assert "from typing import TYPE_CHECKING as TC" in modified.splitlines()
    assert "from typing import TYPE_CHECKING" in modified.splitlines()
    assert "if TYPE_CHECKING:\n    from pkg.bad import Model" in modified


def test_wrap_type_checking_ignores_conditional_type_checking_import():
    source = (
        "if False:\n"
        "    from typing import TYPE_CHECKING\n"
        "from pkg.bad import Model\n"
        "\n"
        "def process(item: Model) -> None:\n"
        "    pass\n"
    )

    modified, _ = SourceCodeTransformer.wrap_in_type_checking(
        Path("test.py"), source, target_line=3
    )

    lines = modified.splitlines()
    assert "    from typing import TYPE_CHECKING" in lines
    assert "from typing import TYPE_CHECKING" in lines
    assert "if TYPE_CHECKING:\n    from pkg.bad import Model" in modified


def test_wrap_type_checking_does_not_reuse_nested_guard():
    source = (
        "def helper():\n"
        "    if TYPE_CHECKING:\n"
        "        from pkg.types import Existing\n"
        "\n"
        "from pkg.bad import Model\n"
        "\n"
        "def process(item: Model) -> None:\n"
        "    pass\n"
    )

    modified, _ = SourceCodeTransformer.wrap_in_type_checking(
        Path("test.py"), source, target_line=5
    )

    assert "if TYPE_CHECKING:" in modified.splitlines()
    assert "    if TYPE_CHECKING:" in modified.splitlines()
    assert "from typing import TYPE_CHECKING" in modified.splitlines()
    assert (
        "\nfrom typing import TYPE_CHECKING\n\n"
        "if TYPE_CHECKING:\n"
        "    from pkg.bad import Model"
    ) in modified


def test_wrap_type_checking_preserves_multiline_module_docstring():
    source = (
        '"""Line 1\n'
        'Line 2\n'
        '"""\n'
        "if True:\n"
        "    from pkg.bad import A, B\n"
    )

    modified, _ = SourceCodeTransformer.wrap_in_type_checking(
        Path("test.py"),
        source,
        target_line=5,
        symbol="A",
    )

    assert modified.startswith('"""Line 1\nLine 2\n"""\n')
    assert "from __future__ import annotations" in modified
    assert "from typing import TYPE_CHECKING" in modified
    assert "if TYPE_CHECKING:\n    from pkg.bad import A" in modified
    assert "    from pkg.bad import B" in modified
    assert modified.index("from __future__ import annotations") < modified.index(
        "from typing import TYPE_CHECKING"
    )


@pytest.mark.parametrize(
    ("source", "target", "expected"),
    [
        ("from . import db\n", "myapp.services.db", "db"),
        ("from .. import db\n", "myapp.db", "db"),
        ("from . import db as database\n", "myapp.services.db", "database"),
        ("from . import cache, db\n", "myapp.services.db", "db"),
        ("import os; from . import db\n", "myapp.services.db", "db"),
        ("from . import cache\n", "myapp.services.db", None),
        ("from . import cache as db\n", "myapp.services.db", None),
        ("import os; from . import cache as db\n", "myapp.services.db", None),
    ],
)
def test_resolve_import_target_package_relative_import(
    source: str, target: str, expected: str | None
) -> None:
    node, symbol = SourceCodeTransformer.resolve_import_target(
        ast.parse(source), 1, target_module=target
    )
    assert symbol == expected
    assert (node is None) == (expected is None)


def test_remove_package_relative_import_keeps_other_names() -> None:
    source = "from . import cache, db\n"
    result, edits = SourceCodeTransformer.remove_import(
        Path("service.py"), source, 1, target_module="myapp.services.db"
    )
    assert result == "from . import cache\n"
    assert edits
