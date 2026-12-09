"""Session JWT: HS256 only. `sub` = customer_id, `sid` = session_id, `iss` = "p2v2", `aud` = "p2v2-session" (so an
approver token or any other HS256 token of ours never passes as a session), `jti` = a random id per token (SA-15: the
current one per session is kept in Redis by core/session_store.py, so a refresh retires the old token and a logout
revokes the session); `exp` and `iat` always required.

The customer_id the agent acts for comes ONLY from a token that passed `verify_session_jwt`.
"""

import secrets
import time
from dataclasses import dataclass

import jwt

ALGORITHM = "HS256"
MIN_SECRET_BYTES = 32  # RFC 7518 3.2: an HS256 key must be at least 256 bits
ISSUER = "p2v2"
AUDIENCE = "p2v2-session"
MAX_TTL_S = 24 * 3600  # a session token never lives longer than a day
REQUIRED_CLAIMS = ["exp", "iat", "iss", "aud", "sub", "sid", "jti"]


class AuthError(Exception):
    """The token is missing, malformed, forged, expired or uses another algorithm. Never carries token content."""


class JwtSecretError(RuntimeError):
    """The configured secret is too short (P2V2_JWT_SECRET must be at least 32 bytes)."""


@dataclass(frozen=True)
class SessionClaims:
    customer_id: str
    session_id: str
    expires_at: int = 0  # `exp` (Unix seconds); 0 only for claims built by hand in tests
    auth_time: int = 0  # `auth_time`: when the session was first issued (a refresh keeps it); 0 = `iat`
    jti: str = ""  # the token's own id; "" only for claims built by hand in tests


def _check_secret(secret: str) -> bytes:
    key = secret.encode()
    if len(key) < MIN_SECRET_BYTES:
        raise JwtSecretError(f"P2V2_JWT_SECRET must be at least {MIN_SECRET_BYTES} bytes (got {len(key)})")
    return key


def issue_session_jwt(
    customer_id: str, session_id: str, secret: str, ttl_s: int = 3600, auth_time: int | None = None
) -> str:
    """`auth_time` = the first login of this session (a refresh passes it on); a token never outlives
    auth_time + MAX_TTL_S, so refreshing cannot keep a session alive for more than a day."""
    if not customer_id or not session_id:
        raise ValueError("customer_id and session_id must be non-empty")
    if not 0 < ttl_s <= MAX_TTL_S:
        raise ValueError(f"ttl_s must be between 1 and {MAX_TTL_S} seconds")
    key = _check_secret(secret)
    now = int(time.time())
    first = now if auth_time is None else auth_time
    exp = min(now + ttl_s, first + MAX_TTL_S)
    if exp <= now:
        raise ValueError("the session is older than the maximum session life; log in again")
    claims = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": customer_id,
        "sid": session_id,
        "iat": now,
        "exp": exp,
        "auth_time": first,
        "jti": secrets.token_urlsafe(16),
    }
    return jwt.encode(claims, key, algorithm=ALGORITHM)


def verify_session_jwt(token: str, secret: str) -> SessionClaims:
    key = _check_secret(secret)
    try:
        claims = jwt.decode(
            token, key, algorithms=[ALGORITHM], issuer=ISSUER, audience=AUDIENCE, options={"require": REQUIRED_CLAIMS}
        )
    except jwt.ExpiredSignatureError:
        raise AuthError("session token expired") from None
    except jwt.InvalidTokenError as exc:
        raise AuthError(f"invalid session token ({type(exc).__name__})") from None
    sub, sid = claims.get("sub"), claims.get("sid")
    if not isinstance(sub, str) or not sub or not isinstance(sid, str) or not sid:
        raise AuthError("invalid session token (bad sub/sid)")
    auth_time = claims.get("auth_time", claims["iat"])
    if not isinstance(auth_time, int):
        raise AuthError("invalid session token (bad auth_time)")
    jti = claims.get("jti")
    if not isinstance(jti, str) or not 16 <= len(jti) <= 64:
        raise AuthError("invalid session token (bad jti)")
    return SessionClaims(customer_id=sub, session_id=sid, expires_at=int(claims["exp"]), auth_time=auth_time, jti=jti)
