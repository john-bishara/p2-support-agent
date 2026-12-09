"""Exercise 4: store only the hash of a single-use token.

`issue` must return a fresh urlsafe token (32 random bytes) and put ONLY its SHA-256 hex digest into `store`
(a dict standing in for the DB table). `redeem` must hash the presented token, look it up, and succeed once:
a second redeem of the same token must return "used", an unknown token "unknown".
"""

import hashlib  # noqa: F401  (you will need hashlib and secrets)
import secrets  # noqa: F401


def issue(store: dict[str, bool]) -> str:
    """Create a token, save `store[sha256_hex(token)] = False` (False = not used yet), return the plaintext."""
    raise NotImplementedError("John: secrets.token_urlsafe(32), then store only the sha256 hex digest")


def redeem(store: dict[str, bool], token: str) -> str:
    """Return "approved" the first time, "used" afterwards, "unknown" if the hash is not in `store`."""
    raise NotImplementedError("John: hash the token, look it up, flip the flag")
