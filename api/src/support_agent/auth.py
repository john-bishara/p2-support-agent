"""Login for the review UI: two users, `agent` and `supervisor`, each with a password hash from the environment, and a
signed session cookie. Standard library only (hashlib.scrypt, hmac), so every line can be read and explained.

Password hash format: "scrypt$<salt hex>$<hash hex>" (scrypt with n=2**14, r=8, p=1, 32-byte key).
Make one with:  uv run --project api python -m support_agent.auth hash

Session cookie: "<payload>.<signature>". payload = base64url(JSON {"u": user, "exp": unix time});
signature = HMAC-SHA256(session secret, payload). The server trusts the user name only if the signature matches and
the time has not expired. Nothing about the session is stored on the server.
"""

from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import json
import secrets
import sys
import threading
import time

USERS = ("agent", "supervisor")  # the user name is also the role
COOKIE_NAME = "sa_session"
SESSION_SECONDS = 8 * 3600
_N, _R, _P = 2**14, 8, 1

# Local demo only (docker compose / demo_local / tests): known passwords, shown on the login screen. Enabled ONLY by
# SUPPORT_AGENT_DEMO_LOGINS=1; a real deployment sets the two hashes instead.
DEMO_PASSWORDS = {"agent": "agent-demo", "supervisor": "supervisor-demo"}


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_hex, digest_hex = stored.split("$")
        if scheme != "scrypt":
            return False
        digest = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt_hex), n=_N, r=_R, p=_P, dklen=32)
    except ValueError:  # malformed hash in the environment: nobody can log in with it
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(payload: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).hexdigest()


def make_session(user: str, secret: str, now: float | None = None, ttl: int = SESSION_SECONDS) -> str:
    payload = _b64(json.dumps({"u": user, "exp": int((now or time.time()) + ttl)}).encode("utf-8"))
    return f"{payload}.{_sign(payload, secret)}"


def read_session(cookie: str | None, secret: str, now: float | None = None) -> str | None:
    """The user name in a valid, unexpired, correctly signed cookie; otherwise None."""
    if not cookie or not secret or not cookie.isascii() or cookie.count(".") != 1:
        return None  # (a non-ASCII cookie would make the HMAC comparison raise instead of saying no)
    payload, signature = cookie.split(".")
    if not hmac.compare_digest(_sign(payload, secret), signature):
        return None
    try:
        data = json.loads(_unb64(payload))
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("u") not in USERS or not isinstance(data.get("exp"), int):
        return None
    if data["exp"] < (now or time.time()):
        return None
    return str(data["u"])


class LoginThrottle:
    """At most `limit` login attempts per user name in `window` seconds (slows down password guessing).

    Every attempt counts before the password is checked, under a lock, so parallel guesses cannot all slip through
    before the first failure is recorded. A correct password clears the count. Trade-off: anyone who can reach the
    login can lock a user out for 15 minutes (docs/SECURITY.md)."""

    def __init__(self, limit: int = 5, window: float = 900.0) -> None:
        self.limit = limit
        self.window = window
        self._attempts: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def try_attempt(self, user: str, now: float | None = None) -> bool:
        """Record one attempt; False (and nothing recorded) if the user already used up the window's attempts."""
        t = now or time.time()
        with self._lock:
            recent = [x for x in self._attempts.get(user, []) if t - x < self.window]
            if len(recent) >= self.limit:
                self._attempts[user] = recent
                return False
            self._attempts[user] = [*recent, t]
            return True

    def succeeded(self, user: str) -> None:
        with self._lock:
            self._attempts.pop(user, None)


def main() -> None:
    """`python -m support_agent.auth hash`: asks for a password and prints its hash for the .env file."""
    if sys.argv[1:] != ["hash"]:
        raise SystemExit("usage: python -m support_agent.auth hash")
    password = getpass.getpass("Password: ")
    if len(password) < 12:
        raise SystemExit("use at least 12 characters")
    if getpass.getpass("Again: ") != password:
        raise SystemExit("the two passwords differ")
    print(hash_password(password))


if __name__ == "__main__":
    main()
