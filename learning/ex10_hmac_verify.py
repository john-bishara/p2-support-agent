"""Exercise 10: verify a webhook signature, as the SIMULATED WhatsApp webhook does.

Meta signs every delivery: header `X-Hub-Signature-256: sha256=<hex>`, where <hex> is HMAC-SHA256 of the RAW request
body (the exact bytes, before any JSON parsing) keyed with the app secret.
Return True only if `header` is exactly "sha256=" followed by the matching lowercase hex digest.
- An empty secret or a missing/empty header is always False (fail closed, never "no secret = accept").
- Compare with hmac.compare_digest, never ==: == stops at the first differing byte, which leaks timing.
Hint: hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
"""


def verify_signature(raw_body: bytes, header: str | None, secret: str) -> bool:
    """True if `header` is the sha256 HMAC of `raw_body` under `secret`."""
    raise NotImplementedError(
        "John: fail closed on empty secret/header; build 'sha256=' + hexdigest; compare with hmac.compare_digest"
    )
