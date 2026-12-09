"""Exercise 1: read an environment variable with a default and a type."""

from collections.abc import Mapping


def read_int_env(env: Mapping[str, str], name: str, default: int) -> int:
    """Return env[name] as an int, or `default` when it is missing or blank.

    Raise ValueError with a message that includes `name` if the value is not a whole number.
    Example: read_int_env({"P2V2_RPM_LIMIT": "30"}, "P2V2_RPM_LIMIT", 20) == 30
    """
    raise NotImplementedError
