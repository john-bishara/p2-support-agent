"""Approver identities (security audit SA-03): signed approver tokens, one per person.

An approver token is an HS256 JWT signed with P2V2_APPROVER_SIGNING_KEY (a key of its own, never the session secret):
`iss` "p2v2-admin", `aud` "p2v2-approver", `sub` = the approver id, `iat`, `exp` (at most MAX_TTL_S). Verification
also requires the id to be listed in P2V2_APPROVER_IDS, so removing an id revokes every token of that person.
Session tokens carry another audience, so neither kind of token works in the other's place.

Issue one (the key comes from the environment, never from an argument, so it stays out of shell history):
    P2V2_APPROVER_SIGNING_KEY=... python -m support_v2.core.approver_auth issue alice --hours 8
"""

import argparse
import os
import re
import sys
import time
from dataclasses import dataclass

import jwt

from support_v2.core.jwt_auth import ALGORITHM, MIN_SECRET_BYTES

ISSUER = "p2v2-admin"
AUDIENCE = "p2v2-approver"
MAX_TTL_S = 30 * 24 * 3600
DEFAULT_TTL_S = 8 * 3600
APPROVER_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_REQUIRED = ["exp", "iat", "iss", "sub", "aud"]


class ApproverAuthError(Exception):
    """Missing, malformed, forged, expired or revoked approver token. Never carries token content."""


@dataclass(frozen=True)
class ApproverClaims:
    approver_id: str
    expires_at: int


def _key(key: str) -> bytes:
    raw = key.encode()
    if len(raw) < MIN_SECRET_BYTES:
        raise ValueError(f"P2V2_APPROVER_SIGNING_KEY must be at least {MIN_SECRET_BYTES} bytes")
    return raw


def issue_approver_token(approver_id: str, key: str, ttl_s: int = DEFAULT_TTL_S, now: int | None = None) -> str:
    if not APPROVER_ID.fullmatch(approver_id):
        raise ValueError("an approver id is 1-64 characters: lower-case letters, digits, '.', '_' or '-'")
    if not 0 < ttl_s <= MAX_TTL_S:
        raise ValueError(f"ttl_s must be between 1 and {MAX_TTL_S} seconds")
    issued = int(time.time()) if now is None else now
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": approver_id, "iat": issued, "exp": issued + ttl_s}
    return jwt.encode(claims, _key(key), algorithm=ALGORITHM)


def verify_approver_token(token: str, key: str, allowed: frozenset[str]) -> ApproverClaims:
    try:
        claims = jwt.decode(
            token, _key(key), algorithms=[ALGORITHM], audience=AUDIENCE, issuer=ISSUER, options={"require": _REQUIRED}
        )
    except jwt.InvalidTokenError as exc:  # expired included
        raise ApproverAuthError(f"invalid approver token ({type(exc).__name__})") from None
    sub = claims.get("sub")
    if not isinstance(sub, str) or not APPROVER_ID.fullmatch(sub) or sub not in allowed:
        raise ApproverAuthError("approver not allowed")
    return ApproverClaims(approver_id=sub, expires_at=int(claims["exp"]))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Issue an approver token (key from P2V2_APPROVER_SIGNING_KEY).")
    sub = parser.add_subparsers(dest="command", required=True)
    issue = sub.add_parser("issue")
    issue.add_argument("approver_id")
    issue.add_argument("--hours", type=float, default=DEFAULT_TTL_S / 3600)
    args = parser.parse_args(argv)
    key = os.environ.get("P2V2_APPROVER_SIGNING_KEY", "")
    try:
        print(issue_approver_token(args.approver_id, key, ttl_s=int(args.hours * 3600)))
    except ValueError as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
