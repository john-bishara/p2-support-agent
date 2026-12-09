import hashlib
import hmac
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ex10_hmac_verify import verify_signature  # noqa: E402

SECRET = "exercise-secret"  # pragma: allowlist secret
BODY = b'{"object":"whatsapp_business_account"}'
GOOD = "sha256=" + hmac.new(SECRET.encode(), BODY, hashlib.sha256).hexdigest()


def test_matching_signature_is_accepted():
    assert verify_signature(BODY, GOOD, SECRET) is True


def test_one_changed_body_byte_is_refused():
    assert verify_signature(BODY.replace(b"whatsapp", b"WhatsApp"), GOOD, SECRET) is False


def test_other_secret_is_refused():
    assert verify_signature(BODY, GOOD, "another-secret") is False


def test_missing_prefix_or_header_is_refused():
    assert verify_signature(BODY, GOOD.removeprefix("sha256="), SECRET) is False
    assert verify_signature(BODY, None, SECRET) is False
    assert verify_signature(BODY, "", SECRET) is False


def test_empty_secret_fails_closed():
    unsigned = "sha256=" + hmac.new(b"", BODY, hashlib.sha256).hexdigest()
    assert verify_signature(BODY, unsigned, "") is False
