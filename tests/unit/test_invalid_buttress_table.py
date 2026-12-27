from pathlib import Path

import pytest

from buttress.configuration.loader import (
    extract_buttress_section,
    load_config,
)
from buttress.domain.exceptions import ConfigurationError


@pytest.mark.parametrize(
    "content",
    [
        '[tool]\nbuttress = ["invalid"]\n',
        '[tool]\nbuttress = "invalid"\n',
        '[tool]\nbuttress = 123\n',
        '[tool]\nbuttress = false\n',
    ],
)
def test_invalid_buttress_table(
    tmp_path: Path, content: str
) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(
        ConfigurationError,
        match=r"\[tool\.buttress\].*must be a TOML table",
    ):
        load_config(path)


@pytest.mark.parametrize(
    "content",
    [
        'tool = ["invalid"]\n',
        'tool = "invalid"\n',
        'tool = 123\n',
        'tool = false\n',
    ],
)
def test_invalid_tool_table(
    tmp_path: Path, content: str
) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(
        ConfigurationError,
        match=r"\[tool\].*must be a TOML table",
    ):
        load_config(path)


def test_valid_buttress_table(tmp_path: Path) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text("[tool.buttress]\n", encoding="utf-8")

    load_config(path)


def test_missing_buttress_table() -> None:
    with pytest.raises(
        ConfigurationError,
        match=r"No \[tool\.buttress\] table found",
    ):
        extract_buttress_section(
            {"tool": {}}, Path("pyproject.toml")
        )


def test_standalone_config_unchanged() -> None:
    raw_data = {"strict": True}

    assert extract_buttress_section(
        raw_data, Path("buttress.toml")
    ) == raw_data
