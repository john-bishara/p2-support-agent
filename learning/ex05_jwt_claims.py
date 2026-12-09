"""Exercise 5: read a session JWT safely.

`read_customer_id` gets a token and the shared secret. It must return the `sub` claim (the customer id) only if the
token is HS256, correctly signed, not expired and carries `exp`, `iat`, `sub` and `sid`. For any other token it must
raise `ValueError` (never return a customer id from an unverified token).
Hint: jwt.decode(token, secret, algorithms=[...], options={"require": [...]}) and catch jwt.InvalidTokenError.
"""

import jwt  # noqa: F401  (you will need jwt.decode and jwt.InvalidTokenError)


def read_customer_id(token: str, secret: str) -> str:
    """Return the verified `sub` claim, or raise ValueError("invalid token")."""
    raise NotImplementedError("John: decode with algorithms=['HS256'] and require exp, iat, sub, sid")
