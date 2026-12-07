import base64
import json
import sys
import time
from pathlib import Path

import jwt
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ex05_jwt_claims import read_customer_id  # noqa: E402

SECRET = "learning-secret-" + "k" * 32  # pragma: allowlist secret


def _token(**over: object) -> str:
    now = int(time.time())
    claims: dict[str, object] = {"sub": "c-1", "sid": "s-1", "iat": now, "exp": now + 60}
    claims.update(over)
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, SECRET, algorithm="HS256")


def test_valid_token_returns_sub() -> None:
    assert read_customer_id(_token(), SECRET) == "c-1"


@pytest.mark.parametrize("over", [{"exp": 1, "iat": 0}, {"sid": None}, {"exp": None}])
def test_expired_or_missing_claims_rejected(over: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        read_customer_id(_token(**over), SECRET)


def test_alg_none_rejected() -> None:
    def b64(d: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()

    unsigned = f"{b64({'alg': 'none'})}.{b64({'sub': 'c-1', 'sid': 's', 'iat': 1, 'exp': 2**31})}."
    with pytest.raises(ValueError):
        read_customer_id(unsigned, SECRET)
