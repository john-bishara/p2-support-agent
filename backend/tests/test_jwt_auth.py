"""Session JWT: HS256 only, exp/iat/sub/sid required, forged / expired / alg=none / alg-confusion tokens rejected."""

import base64
import hashlib
import hmac
import json
import time

import jwt
import pytest

from support_v2.core.jwt_auth import AuthError, JwtSecretError, SessionClaims, issue_session_jwt, verify_session_jwt

SECRET = "test-secret-" + "x" * 40  # pragma: allowlist secret
OTHER = "other-secret-" + "y" * 40  # pragma: allowlist secret


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _hand_made(header: dict[str, str], claims: dict[str, object], key: bytes | None, digest: str = "sha256") -> str:
    signing_input = f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(claims).encode())}"
    sig = "" if key is None else _b64(hmac.new(key, signing_input.encode(), getattr(hashlib, digest)).digest())
    return f"{signing_input}.{sig}"


def _claims(**over: object) -> dict[str, object]:
    now = int(time.time())
    base: dict[str, object] = {
        "iss": "p2v2", "aud": "p2v2-session", "sub": "c-4083483169", "sid": "s-1", "iat": now, "exp": now + 600,
        "jti": "j" * 22,  # SA-15: audience and token id are required
    }  # fmt: skip
    base.update(over)
    return base


def test_round_trip_returns_customer_and_session() -> None:
    token = issue_session_jwt("c-4083483169", "s-1", SECRET)
    claims = verify_session_jwt(token, SECRET)
    assert (claims.customer_id, claims.session_id) == ("c-4083483169", "s-1")
    assert claims.expires_at - claims.auth_time == 3600 and isinstance(claims, SessionClaims)


def test_token_carries_sub_sid_iat_exp_and_hs256_header() -> None:
    token = issue_session_jwt("c-1", "s-9", SECRET, ttl_s=60)
    assert jwt.get_unverified_header(token)["alg"] == "HS256"
    claims = jwt.decode(token, SECRET, algorithms=["HS256"], audience="p2v2-session")
    assert claims["sub"] == "c-1" and claims["sid"] == "s-9"
    assert claims["exp"] - claims["iat"] == 60
    assert claims["iss"] == "p2v2"


def test_hand_made_valid_token_accepted() -> None:
    # Guards the helpers below: a correct HS256 token built by hand passes, so the rejections test the one change.
    token = _hand_made({"alg": "HS256", "typ": "JWT"}, _claims(), SECRET.encode())
    assert verify_session_jwt(token, SECRET).customer_id == "c-4083483169"


def test_wrong_issuer_rejected() -> None:
    token = _hand_made({"alg": "HS256", "typ": "JWT"}, _claims(iss="someone-else"), SECRET.encode())
    with pytest.raises(AuthError):
        verify_session_jwt(token, SECRET)


@pytest.mark.parametrize("ttl", [0, -5, 86401])
def test_ttl_outside_one_second_to_24h_refused(ttl: int) -> None:
    with pytest.raises(ValueError):
        issue_session_jwt("c-1", "s-1", SECRET, ttl_s=ttl)


def test_ttl_of_24h_allowed() -> None:
    assert verify_session_jwt(issue_session_jwt("c-1", "s-1", SECRET, ttl_s=86400), SECRET).session_id == "s-1"


def test_forged_signature_rejected() -> None:
    token = issue_session_jwt("c-1", "s-1", OTHER)
    with pytest.raises(AuthError):
        verify_session_jwt(token, SECRET)


def test_tampered_payload_rejected() -> None:
    header, _, sig = issue_session_jwt("c-1", "s-1", SECRET).split(".")
    forged_payload = _b64(json.dumps(_claims(sub="c-victim")).encode())
    with pytest.raises(AuthError):
        verify_session_jwt(f"{header}.{forged_payload}.{sig}", SECRET)


def test_expired_rejected() -> None:
    token = _hand_made({"alg": "HS256", "typ": "JWT"}, _claims(iat=1, exp=2), SECRET.encode())
    with pytest.raises(AuthError):
        verify_session_jwt(token, SECRET)


def test_alg_none_rejected() -> None:
    token = _hand_made({"alg": "none", "typ": "JWT"}, _claims(), None)
    with pytest.raises(AuthError):
        verify_session_jwt(token, SECRET)


def test_rs256_header_with_hmac_signature_rejected() -> None:
    # Algorithm confusion: an RS256 header, signed with HMAC over the shared secret.
    token = _hand_made({"alg": "RS256", "typ": "JWT"}, _claims(), SECRET.encode())
    with pytest.raises(AuthError):
        verify_session_jwt(token, SECRET)


def test_hs384_with_same_secret_rejected() -> None:
    token = _hand_made({"alg": "HS384", "typ": "JWT"}, _claims(), SECRET.encode(), digest="sha384")
    with pytest.raises(AuthError):
        verify_session_jwt(token, SECRET)


@pytest.mark.parametrize("missing", ["exp", "iat", "sub", "sid", "iss"])
def test_missing_required_claim_rejected(missing: str) -> None:
    claims = _claims()
    del claims[missing]
    token = _hand_made({"alg": "HS256", "typ": "JWT"}, claims, SECRET.encode())
    with pytest.raises(AuthError):
        verify_session_jwt(token, SECRET)


def test_garbage_rejected_without_echoing_the_token() -> None:
    with pytest.raises(AuthError) as err:
        verify_session_jwt("not.a.jwt-secretvalue", SECRET)
    assert "secretvalue" not in str(err.value)


@pytest.mark.parametrize("bad", ["", "short", "z" * 31])
def test_secret_shorter_than_32_bytes_refused_at_issue_and_verify(bad: str) -> None:
    with pytest.raises(JwtSecretError):
        issue_session_jwt("c-1", "s-1", bad)
    with pytest.raises(JwtSecretError):
        verify_session_jwt(issue_session_jwt("c-1", "s-1", SECRET), bad)


def test_empty_ids_refused() -> None:
    with pytest.raises(ValueError):
        issue_session_jwt("", "s-1", SECRET)
    with pytest.raises(ValueError):
        issue_session_jwt("c-1", "", SECRET)


# --- refresh support (limitations sweep 2026-12-08, T10 M5) -------------------------------------------------------
def test_a_refreshed_token_keeps_auth_time_and_never_outlives_a_day() -> None:
    import time

    first_login = int(time.time()) - (24 * 3600 - 120)  # logged in almost a day ago
    token = issue_session_jwt("c-1", "s-1", SECRET, ttl_s=3600, auth_time=first_login)
    claims = verify_session_jwt(token, SECRET)
    assert claims.auth_time == first_login
    assert claims.expires_at == first_login + 24 * 3600  # capped: 120 s left, not a fresh hour


def test_a_session_older_than_a_day_cannot_be_refreshed() -> None:
    import time

    with pytest.raises(ValueError, match="log in again"):
        issue_session_jwt("c-1", "s-1", SECRET, auth_time=int(time.time()) - 24 * 3600)


def test_a_token_without_auth_time_counts_from_iat() -> None:
    now = int(time.time())
    token = jwt.encode(_claims(iat=now - 5, exp=now + 600), SECRET, algorithm="HS256")
    assert verify_session_jwt(token, SECRET).auth_time == now - 5
