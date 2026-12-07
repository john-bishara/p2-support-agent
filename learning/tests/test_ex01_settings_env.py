import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ex01_settings_env import read_int_env  # noqa: E402


def test_value_is_parsed() -> None:
    assert read_int_env({"X": "30"}, "X", 20) == 30


def test_missing_or_blank_uses_default() -> None:
    assert read_int_env({}, "X", 20) == 20
    assert read_int_env({"X": "  "}, "X", 20) == 20


def test_bad_value_names_the_variable() -> None:
    with pytest.raises(ValueError, match="X"):
        read_int_env({"X": "abc"}, "X", 20)
