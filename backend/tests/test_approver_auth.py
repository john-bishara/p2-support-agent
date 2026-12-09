"""SA-03: every approver has an identity. Approver tokens are HS256 JWTs signed with P2V2_APPROVER_SIGNING_KEY (not
the session secret), audience "p2v2-approver", subject = the approver id, and the id must be listed in
P2V2_APPROVER_IDS (removing it revokes the approver). A session token never works as an approver token, nor the
reverse."""

import time

import jwt
import pytest

from support_v2.core.approver_auth import (
    AUDIENCE,
    ApproverAuthError,
    issue_approver_token,
    main,
    verify_approver_token,
)
from support_v2.core.jwt_auth import AuthError, issue_session_jwt, verify_session_jwt

KEY = "approver-signing-key-" + "k" * 24  # pragma: allowlist secret
SESSION_SECRET = "session-secret-" + "s" * 24  # pragma: allowlist secret
IDS = frozenset({"alice", "bob"})


def test_a_valid_token_names_its_approver() -> None:
    token = issue_approver_token("alice", KEY)
    assert verify_approver_token(token, KEY, IDS).approver_id == "alice"


def test_an_unlisted_approver_is_refused() -> None:
    token = issue_approver_token("mallory", KEY)
    with pytest.raises(ApproverAuthError):
        verify_approver_token(token, KEY, IDS)


def test_another_key_expiry_and_algorithm_none_are_refused() -> None:
    with pytest.raises(ApproverAuthError):
        verify_approver_token(issue_approver_token("alice", "other-" + "k" * 40), KEY, IDS)
    with pytest.raises(ApproverAuthError):
        verify_approver_token(issue_approver_token("alice", KEY, ttl_s=1, now=int(time.time()) - 10), KEY, IDS)
    unsigned = jwt.encode(
        {"sub": "alice", "aud": AUDIENCE, "iss": "p2v2-admin", "exp": int(time.time()) + 60, "iat": int(time.time())},
        None,
        algorithm="none",
    )
    with pytest.raises(ApproverAuthError):
        verify_approver_token(unsigned, KEY, IDS)


def test_a_session_token_is_never_an_approver_token_and_the_reverse() -> None:
    session = issue_session_jwt("c-0123456789", "s-1", KEY)  # even signed with the same key
    with pytest.raises(ApproverAuthError):
        verify_approver_token(session, KEY, IDS)
    approver = issue_approver_token("alice", SESSION_SECRET)
    with pytest.raises(AuthError):
        verify_session_jwt(approver, SESSION_SECRET)


def test_bad_ids_and_short_keys_are_refused_at_issue() -> None:
    with pytest.raises(ValueError):
        issue_approver_token("Alice Smith", KEY)
    with pytest.raises(ValueError):
        issue_approver_token("alice", "short")
    with pytest.raises(ValueError):
        issue_approver_token("alice", KEY, ttl_s=40 * 24 * 3600)


def test_the_cli_issues_a_token_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("P2V2_APPROVER_SIGNING_KEY", KEY)
    assert main(["issue", "bob", "--hours", "2"]) == 0
    token = capsys.readouterr().out.strip()
    assert verify_approver_token(token, KEY, IDS).approver_id == "bob"
    monkeypatch.delenv("P2V2_APPROVER_SIGNING_KEY")
    assert main(["issue", "bob"]) == 1
