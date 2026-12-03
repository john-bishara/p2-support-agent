"""WooCommerce shop client: the ShopClient protocol over the WooCommerce REST API v3. Read-only (GET requests only).

Chosen with SUPPORT_AGENT_SHOP_BACKEND=woocommerce (default: fixtures). It returns exactly the dicts the fixture
client returns (same keys, same values, same key order), so the tool results, and therefore the prompts built from
them, are byte-identical between the two backends (tests/test_shop_contract.py).

Calls (`_fields` asks only for what the mapping reads):
    GET {base}/wp-json/wc/v3/orders?order_number=<n>&_fields=...       the shop's order number (see below)
    GET {base}/wp-json/wc/v3/products?sku=<sku>&context=edit&_fields=...
Authentication: over https, HTTP basic auth with the consumer key and secret (WooCommerce's documented way). Over
plain http WooCommerce refuses basic auth and only accepts one-legged OAuth 1.0a with signed query parameters, so
that is used there (the local Docker test store).

Where the fixture fields live in WooCommerce (core has no tracking, no "shipped/delivered/returned" status and no
second-language product names):
- order number: order meta `_order_number`. WooCommerce assigns its own order ids; a store-side helper
  (scripts/woocommerce/mu-plugins/order-number-lookup.php, or any custom-order-number plugin doing the same) lets
  the REST API filter by it. The client only accepts an order whose `_order_number` meta equals the number asked for.
- status: meta `_shipment_status`; without it, derived from the core status.
- tracking: meta `_tracking_carrier`, `_tracking_number`, `_shipped_at`, `_estimated_delivery`, `_delivered_at`.
- customer: billing name (the company for B2B orders), email, phone; is_b2b = a billing company is set.
- product: name / description = German; meta `_name_en`, `_description_en`; first category slug; stock fields.
Policies are not shop data in WooCommerce: they come from fixtures/policies, as for the fixture client.

Errors (same style as intercom.py): 401/403 -> "auth" (not retried); 429, 5xx and network errors or timeouts ->
retried with exponential backoff (1 s, 2 s, 4 s; a 429's Retry-After is respected up to 30 s), then "rate_limited" /
"server" / "timeout". GET has no side effects, so read timeouts are retried too. Other 4xx and unreadable answers ->
"rejected". A failure always raises WooCommerceError: it is never reported as "order not found".
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import time
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from .shop_client import ORDER_ID_RE, SKU_RE, TRACKING_KEYS, load_policies

# httpx logs every request URL at INFO; over plain http that URL carries oauth_consumer_key and oauth_signature.
logging.getLogger("httpx").setLevel(logging.WARNING)

API_PREFIX = "/wp-json/wc/v3"
ORDER_FIELDS = "id,number,status,date_created,total,shipping_total,billing,line_items,meta_data"
PRODUCT_FIELDS = "id,sku,name,description,regular_price,price,categories,stock_status,stock_quantity,meta_data"
MAX_RETRY_AFTER_S = 30.0
CORE_STATUS = {"processing": "processing", "on-hold": "processing", "pending": "processing",
               "completed": "delivered", "cancelled": "cancelled", "failed": "cancelled", "refunded": "returned"}

_MESSAGES = {
    "auth": "WooCommerce refused the REST key (401/403). Check SUPPORT_AGENT_WOO_CONSUMER_KEY / _SECRET and that the "
            "key has read access.",
    "rate_limited": "WooCommerce rate limit (429) still hit after retries. Try again in a minute.",
    "server": "WooCommerce had a server error or could not be reached after retries. Try again later.",
    "timeout": "WooCommerce did not answer in time after retries. Try again later.",
    "rejected": "WooCommerce rejected the request or sent an answer that is not the expected JSON.",
    "insecure_http": "The WooCommerce URL uses plain http for a host that is not this machine: the order data would "
                     "travel unencrypted. Use https, or set SUPPORT_AGENT_WOO_ALLOW_INSECURE_HTTP=1 for a trusted "
                     "private network.",
    "bad_scheme": "The WooCommerce URL must start with https:// (or http:// for a local test store).",
    "not_configured": "WooCommerce is not configured: set SUPPORT_AGENT_WOO_BASE_URL, SUPPORT_AGENT_WOO_CONSUMER_KEY "
                      "and SUPPORT_AGENT_WOO_CONSUMER_SECRET.",
}


class WooCommerceError(Exception):
    def __init__(self, kind: str, status: int | None = None, attempts: int = 1, detail: str = "") -> None:
        super().__init__(_MESSAGES[kind] + (f" ({detail})" if detail else ""))
        self.kind = kind
        self.status = status
        self.attempts = attempts


def _pct(value: str) -> str:
    """PHP rawurlencode (RFC 3986): what WooCommerce uses to normalise OAuth parameters."""
    return quote(value, safe="-._~")


def oauth1_params(method: str, url: str, params: dict[str, str], consumer_key: str, consumer_secret: str,
                  timestamp: int | None = None, nonce: str | None = None) -> dict[str, str]:
    """One-legged OAuth 1.0a (HMAC-SHA256) the way WooCommerce checks it over plain http: the signature base string
    is METHOD & encoded URL & the parameters sorted by name, each "name=value" (both encoded) encoded again and
    joined with %26; the HMAC key is "<secret>&"."""
    signed = {**params, "oauth_consumer_key": consumer_key, "oauth_signature_method": "HMAC-SHA256",
              "oauth_timestamp": str(timestamp if timestamp is not None else int(time.time())),
              "oauth_nonce": nonce or secrets.token_hex(16)}
    pairs = [_pct(f"{_pct(k)}={_pct(v)}") for k, v in sorted(signed.items())]
    base = "&".join([method.upper(), _pct(url), "%26".join(pairs)])
    digest = hmac.new(f"{consumer_secret}&".encode(), base.encode(), hashlib.sha256).digest()
    return {**signed, "oauth_signature": base64.b64encode(digest).decode()}


def _is_loopback(host: str) -> bool:
    """localhost, 127.0.0.0/8 or ::1: the only hosts plain http is accepted for without an explicit opt-in."""
    host = host.lower().strip("[]")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _meta(obj: dict[str, Any], key: str) -> Any:
    for m in obj.get("meta_data") or []:
        if isinstance(m, dict) and m.get("key") == key:
            return m.get("value")
    return None


def _meta_or_none(obj: dict[str, Any], key: str) -> str | None:
    value = _meta(obj, key)
    return str(value) if value not in (None, "") else None


def _eur(value: Any) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.01")))


def map_order(o: dict[str, Any]) -> dict[str, Any]:
    """A WooCommerce REST v3 order -> the fixture order dict (same keys, same order, same values)."""
    billing = o.get("billing") or {}
    company = str(billing.get("company") or "").strip()
    name = company or f"{billing.get('first_name', '')} {billing.get('last_name', '')}".strip()
    status = _meta_or_none(o, "_shipment_status")
    if status is None:
        core = str(o.get("status", ""))
        status = CORE_STATUS.get(core, "processing")
        if status == "delivered" and _meta_or_none(o, "_delivered_at") is None:
            status = "shipped"
    items = [{"sku": str(li.get("sku", "")), "name": str(li.get("name", "")), "qty": int(li.get("quantity", 0)),
              "unit_price_eur": _eur(Decimal(str(li.get("subtotal", "0"))) / max(int(li.get("quantity", 1)), 1))}
             for li in o.get("line_items") or []]
    return {
        "order_id": str(_meta(o, "_order_number")),
        "customer": {"name": name, "email": str(billing.get("email", "")), "phone": str(billing.get("phone", ""))},
        "is_b2b": bool(company),
        "created_at": str(o.get("date_created", ""))[:10],
        "status": status,
        "items": items,
        "total_eur": _eur(o.get("total", "0")),
        "shipping_eur": _eur(o.get("shipping_total", "0")),
        "carrier": _meta_or_none(o, "_tracking_carrier"),
        "tracking_id": _meta_or_none(o, "_tracking_number"),
        "shipped_at": _meta_or_none(o, "_shipped_at"),
        "estimated_delivery": _meta_or_none(o, "_estimated_delivery"),
        "delivered_at": _meta_or_none(o, "_delivered_at"),
    }


def map_product(p: dict[str, Any]) -> dict[str, Any]:
    """A WooCommerce REST v3 product (context=edit: raw text, no HTML) -> the fixture product dict."""
    categories = p.get("categories") or [{}]
    qty = p.get("stock_quantity")
    return {
        "sku": str(p.get("sku", "")),
        "name_de": str(p.get("name", "")),
        "name_en": str(_meta(p, "_name_en") or ""),
        "category": str(categories[0].get("slug", "")),
        "price_eur": _eur(p.get("regular_price") or p.get("price") or "0"),
        "in_stock": p.get("stock_status") == "instock",
        "stock_qty": int(qty) if qty is not None else 0,
        "description_de": str(p.get("description", "")),
        "description_en": str(_meta(p, "_description_en") or ""),
    }


class WooCommerceShopClient:
    """ShopClient over the WooCommerce REST API. Read-only: only GET requests, no mutating methods."""

    def __init__(self, base_url: str, consumer_key: str, consumer_secret: str, fixtures_dir: Path,
                 timeout_s: float = 10.0, max_attempts: int = 4, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep, allow_insecure_http: bool = False) -> None:
        if not (base_url and consumer_key and consumer_secret):
            raise WooCommerceError("not_configured")
        self.base_url = base_url.rstrip("/")
        url = httpx.URL(self.base_url)
        scheme = url.scheme.lower()
        if scheme not in ("http", "https"):
            raise WooCommerceError("bad_scheme", detail=f"scheme {scheme!r}")
        if scheme == "http" and not (allow_insecure_http or _is_loopback(url.host)):
            raise WooCommerceError("insecure_http", detail=f"scheme 'http', host {url.host!r}")
        self.max_attempts = max_attempts
        self._key, self._secret = consumer_key, consumer_secret
        self._oauth = scheme == "http"  # never basic auth (the secret in clear text) over plain http
        self._sleep = sleep
        self._http = httpx.Client(timeout=timeout_s, transport=transport, headers={"Accept": "application/json"},
                                  auth=None if self._oauth else httpx.BasicAuth(consumer_key, consumer_secret))
        self._policies = load_policies(fixtures_dir)

    # ---- ShopClient ----
    def get_order(self, order_id: str) -> dict[str, Any] | None:
        raw = self._find_order(order_id)
        return map_order(raw) if raw is not None else None

    def get_tracking(self, order_id: str) -> dict[str, Any] | None:
        order = self.get_order(order_id)
        return {k: order[k] for k in TRACKING_KEYS} if order is not None else None

    def get_product(self, sku: str) -> dict[str, Any] | None:
        if not isinstance(sku, str) or not SKU_RE.match(sku):
            return None
        found = self._get_list("/products", {"sku": sku, "context": "edit", "_fields": PRODUCT_FIELDS})
        matches = [p for p in found if p.get("sku") == sku]
        return map_product(matches[0]) if matches else None

    def list_policies(self) -> list[dict[str, str]]:
        return [dict(p) for p in self._policies]

    # ---- HTTP ----
    def _find_order(self, order_id: str) -> dict[str, Any] | None:
        if not isinstance(order_id, str) or not ORDER_ID_RE.match(order_id):
            return None  # never build a request from an unexpected id
        found = self._get_list("/orders", {"order_number": order_id, "_fields": ORDER_FIELDS})
        # Exact match only. A store without the order-number helper ignores the filter and lists other orders:
        # that is a setup error, raised (never shown as "order not found", never a wrong order).
        matches = [o for o in found if str(_meta(o, "_order_number")) == order_id]
        if len(matches) > 1 or (found and not matches):
            raise WooCommerceError("rejected")
        return matches[0] if matches else None

    def _get_list(self, path: str, params: dict[str, str]) -> list[dict[str, Any]]:
        data = self._get(path, params)
        if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
            raise WooCommerceError("rejected")
        return data

    def _get(self, path: str, params: dict[str, str]) -> Any:
        url = f"{self.base_url}{API_PREFIX}{path}"
        last_kind, last_status = "timeout", None
        for attempt in range(1, self.max_attempts + 1):
            wait = 2.0 ** (attempt - 1)  # 1, 2, 4 s
            query = oauth1_params("GET", url, params, self._key, self._secret) if self._oauth else params
            try:
                res = self._http.get(url, params=query)
            except httpx.TimeoutException:
                last_kind, last_status = "timeout", None
            except httpx.TransportError:
                last_kind, last_status = "server", None
            else:
                if res.status_code < 300:
                    try:
                        return res.json()
                    except ValueError as e:
                        raise WooCommerceError("rejected", res.status_code, attempt) from e
                last_status = res.status_code
                if res.status_code in (401, 403):
                    raise WooCommerceError("auth", res.status_code, attempt)
                if res.status_code == 429:
                    last_kind = "rate_limited"
                    wait = max(wait, _retry_after(res))
                elif res.status_code >= 500:
                    last_kind = "server"
                else:
                    raise WooCommerceError("rejected", res.status_code, attempt)
            if attempt < self.max_attempts:
                self._sleep(wait)
        raise WooCommerceError(last_kind, last_status, self.max_attempts)


def _retry_after(res: httpx.Response) -> float:
    try:
        return min(float(res.headers.get("Retry-After", "0")), MAX_RETRY_AFTER_S)
    except ValueError:
        return 0.0


# ---- recorded responses (offline tests and CI: no Docker) ----
def request_key(request: httpx.Request) -> str:
    """"GET /wp-json/wc/v3/orders?_fields=...&order_number=1043": the request without auth parameters, sorted."""
    params = sorted((k, v) for k, v in request.url.params.multi_items() if not k.startswith("oauth_"))
    return f"{request.method} {request.url.path}?{urlencode(params)}"


def replay_transport(recordings_file: Path) -> httpx.MockTransport:
    """Answers requests from responses recorded from the real local store (scripts/record_woocommerce.py). A request
    that was not recorded fails loudly; so does one without OAuth parameters (the client must always sign)."""
    responses: dict[str, dict[str, Any]] = json.loads(recordings_file.read_text(encoding="utf-8"))["responses"]

    def handle(request: httpx.Request) -> httpx.Response:
        if "oauth_signature" not in request.url.params:
            return httpx.Response(401, json={"code": "woocommerce_rest_authentication_error"})
        key = request_key(request)
        if key not in responses:
            raise AssertionError(f"no recorded WooCommerce response for {key}")
        recorded = responses[key]
        return httpx.Response(int(recorded["status"]), json=recorded["body"])

    return httpx.MockTransport(handle)
