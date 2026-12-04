"""One contract for every shop backend: the fixture client and the WooCommerce client must return exactly the same
data for the same shop (compared as JSON text, so 89 vs 89.0 or 1 vs True would fail).

Backends:
- fixtures:           FixtureShopClient (fixtures/*.json)
- woocommerce:        WooCommerceShopClient over responses recorded from the real local store
                      (fixtures/woocommerce/responses.json, replayed with an httpx MockTransport; runs in CI)
- woocommerce-live:   WooCommerceShopClient against the running local store (marker `docker`; start it with
                      scripts/seed_woocommerce.py, which writes the read-only test key to data/woocommerce_local.json)
"""

from __future__ import annotations

import json
import re
from typing import Any

import httpx
import pytest
from conftest import FIXTURES

from support_agent.config import PROJECT_ROOT, Settings
from support_agent.shop_client import FixtureShopClient, ShopClient, build_shop_client
from support_agent.woocommerce import (
    WooCommerceError,
    WooCommerceShopClient,
    map_order,
    oauth1_params,
    replay_transport,
)

RECORDED = FIXTURES / "woocommerce" / "responses.json"
LOCAL_KEYS = PROJECT_ROOT / "data" / "woocommerce_local.json"
ORDERS = json.loads((FIXTURES / "orders.json").read_text(encoding="utf-8"))
PRODUCTS = json.loads((FIXTURES / "products.json").read_text(encoding="utf-8"))
TEST_KEY, TEST_SECRET = "ck_test", "cs_test"  # pragma: allowlist secret - replay only, no real store


def recorded_woo() -> WooCommerceShopClient:
    return WooCommerceShopClient("http://localhost:8088", TEST_KEY, TEST_SECRET, FIXTURES,
                                 transport=replay_transport(RECORDED), sleep=lambda _: None)


def live_woo() -> WooCommerceShopClient:
    if not LOCAL_KEYS.is_file():
        pytest.fail("no local store keys: run `uv run --project api python scripts/seed_woocommerce.py` first")
    keys = json.loads(LOCAL_KEYS.read_text(encoding="utf-8"))
    return WooCommerceShopClient(keys["base_url"], keys["consumer_key"], keys["consumer_secret"], FIXTURES)


@pytest.fixture(params=["fixtures", "woocommerce",
                        pytest.param("woocommerce-live", marks=pytest.mark.docker)])
def shop(request: pytest.FixtureRequest) -> ShopClient:
    if request.param == "fixtures":
        return FixtureShopClient(FIXTURES)
    return recorded_woo() if request.param == "woocommerce" else live_woo()


def same(a: Any, b: Any) -> bool:
    return json.dumps(a, ensure_ascii=False) == json.dumps(b, ensure_ascii=False)


# ---- the contract (every backend) ----
@pytest.mark.parametrize("order", ORDERS, ids=[o["order_id"] for o in ORDERS])
def test_every_fixture_order_is_returned_exactly(shop: ShopClient, order: dict[str, Any]) -> None:
    assert same(shop.get_order(order["order_id"]), order)


def test_every_order_has_the_same_tracking(shop: ShopClient) -> None:
    keys = ("order_id", "status", "carrier", "tracking_id", "shipped_at", "estimated_delivery", "delivered_at")
    for order in ORDERS:
        assert same(shop.get_tracking(order["order_id"]), {k: order[k] for k in keys}), order["order_id"]


def test_every_fixture_product_is_returned_exactly(shop: ShopClient) -> None:
    for product in PRODUCTS:
        assert same(shop.get_product(product["sku"]), product), product["sku"]


@pytest.mark.parametrize("order_id", ["9999", "1000", "1061"])
def test_unknown_orders_are_none(shop: ShopClient, order_id: str) -> None:
    assert shop.get_order(order_id) is None and shop.get_tracking(order_id) is None


@pytest.mark.parametrize("bad", ["abc", "10433", "1043 OR 1=1", "", "../1043"])
def test_malformed_ids_never_reach_the_shop(shop: ShopClient, bad: str) -> None:
    assert shop.get_order(bad) is None and shop.get_product(bad) is None


def test_unknown_product_is_none(shop: ShopClient) -> None:
    assert shop.get_product("BO-TENT-999") is None


def test_policies_are_the_same(shop: ShopClient) -> None:
    assert same(shop.list_policies(), FixtureShopClient(FIXTURES).list_policies())


# ---- WooCommerce client: configuration, auth, errors ----
def test_backend_is_chosen_by_settings() -> None:
    assert isinstance(build_shop_client(Settings()), FixtureShopClient)
    with pytest.raises(WooCommerceError) as err:  # selected but not configured: a clear error, no silent fallback
        build_shop_client(Settings(shop_backend="woocommerce"))
    assert err.value.kind == "not_configured" and "SUPPORT_AGENT_WOO_BASE_URL" in str(err.value)
    woo = build_shop_client(Settings(shop_backend="woocommerce", woo_base_url="https://shop.example.com",
                                     woo_consumer_key=TEST_KEY, woo_consumer_secret=TEST_SECRET))
    assert isinstance(woo, WooCommerceShopClient)


def test_load_settings_reads_the_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    from support_agent.config import load_settings

    monkeypatch.setenv("SUPPORT_AGENT_SHOP_BACKEND", "WooCommerce")
    monkeypatch.setenv("SUPPORT_AGENT_WOO_BASE_URL", "http://localhost:8088")
    assert load_settings().shop_backend == "woocommerce"
    monkeypatch.setenv("SUPPORT_AGENT_SHOP_BACKEND", "shopify")
    with pytest.raises(ValueError, match="fixtures or woocommerce"):
        load_settings()
    monkeypatch.setenv("SUPPORT_AGENT_SHOP_BACKEND", "woocommerce")
    monkeypatch.setenv("SUPPORT_AGENT_PUBLIC_DEMO", "1")
    assert load_settings().shop_backend == "fixtures"  # the public demo never talks to a shop


class Scripted:
    """A fake store: answers from a script of statuses / exceptions, then the recorded order 1043."""

    def __init__(self, script: list[int | str]) -> None:
        self.script = script
        self.requests: list[httpx.Request] = []
        self.recorded = replay_transport(RECORDED)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.script:
            step = self.script.pop(0)
            if step == "connect":
                raise httpx.ConnectError("refused", request=request)
            if step == "read_timeout":
                raise httpx.ReadTimeout("slow", request=request)
            if step == "not_json":
                return httpx.Response(200, text="<html>maintenance</html>")
            return httpx.Response(int(step), headers={"Retry-After": "3"}, json={"code": "error"})
        return self.recorded.handle_request(request)


def scripted_client(script: list[int | str], base_url: str = "http://localhost:8088"
                    ) -> tuple[WooCommerceShopClient, Scripted, list[float]]:
    fake = Scripted(script)
    waits: list[float] = []
    client = WooCommerceShopClient(base_url, TEST_KEY, TEST_SECRET, FIXTURES,
                                   transport=httpx.MockTransport(fake), sleep=waits.append)
    return client, fake, waits


def test_429_5xx_and_network_errors_are_retried_with_backoff() -> None:
    client, fake, waits = scripted_client([429, 503, "connect"])
    assert client.get_order("1043")["tracking_id"] == "BL4410430017"
    assert len(fake.requests) == 4 and waits == [3.0, 2.0, 4.0]  # Retry-After 3 s beats the 1 s backoff


def test_read_timeouts_are_retried_because_get_has_no_side_effects() -> None:
    client, fake, _ = scripted_client(["read_timeout"])
    assert client.get_order("1043") is not None and len(fake.requests) == 2


@pytest.mark.parametrize(("script", "kind"), [([500] * 4, "server"), ([429] * 4, "rate_limited"),
                                              (["read_timeout"] * 4, "timeout"), (["connect"] * 4, "server")])
def test_errors_after_the_retries_raise_never_none(script: list[int | str], kind: str) -> None:
    client, fake, waits = scripted_client(script)
    with pytest.raises(WooCommerceError) as err:
        client.get_order("1043")
    assert err.value.kind == kind and err.value.attempts == 4 and len(fake.requests) == 4
    assert len(waits) == 3


@pytest.mark.parametrize(("script", "kind"), [([401], "auth"), ([403], "auth"), ([400], "rejected"),
                                              (["not_json"], "rejected")])
def test_auth_and_client_errors_are_not_retried(script: list[int | str], kind: str) -> None:
    client, fake, waits = scripted_client(script)
    with pytest.raises(WooCommerceError) as err:
        client.get_product("BO-TENT-001")
    assert err.value.kind == kind and len(fake.requests) == 1 and waits == []


def test_plain_http_signs_with_oauth1_and_https_uses_basic_auth() -> None:
    client, fake, _ = scripted_client([])
    client.get_order("1043")
    params = fake.requests[0].url.params
    assert params["oauth_consumer_key"] == TEST_KEY and params["oauth_signature_method"] == "HMAC-SHA256"
    assert "Authorization" not in fake.requests[0].headers
    assert TEST_SECRET not in str(fake.requests[0].url)  # the secret is never sent over plain http

    seen: list[httpx.Request] = []

    def https_store(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[])

    secure = WooCommerceShopClient("https://shop.example.com", TEST_KEY, TEST_SECRET, FIXTURES,
                                   transport=httpx.MockTransport(https_store))
    assert secure.get_order("1043") is None
    assert seen[0].headers["Authorization"].startswith("Basic ") and "oauth_signature" not in seen[0].url.params
    upper = WooCommerceShopClient("HTTP://localhost:8088", TEST_KEY, TEST_SECRET, FIXTURES,
                                  transport=httpx.MockTransport(https_store))
    upper.get_order("1043")
    assert "Authorization" not in seen[-1].headers  # an upper-case scheme is still plain http: OAuth, no basic auth
    with pytest.raises(WooCommerceError):
        WooCommerceShopClient("ftp://shop.example.com", TEST_KEY, TEST_SECRET, FIXTURES)


def test_oauth1_signature_matches_the_woocommerce_algorithm() -> None:
    """Fixed inputs -> a fixed signature, computed by hand from WooCommerce's rules (base string: METHOD & encoded
    URL & sorted params joined with %3D/%26; HMAC-SHA256 with key "<secret>&"). The live docker test proves the
    store accepts it."""
    import base64
    import hashlib
    import hmac

    signed = oauth1_params("GET", "http://localhost:8088/wp-json/wc/v3/orders",
                           {"order_number": "1043", "_fields": "id,number"},
                           TEST_KEY, TEST_SECRET, timestamp=1764590000, nonce="abc")
    # A value is encoded twice (the comma becomes %252C): WooCommerce encodes "name=value" again.
    base = ("GET&http%3A%2F%2Flocalhost%3A8088%2Fwp-json%2Fwc%2Fv3%2Forders&_fields%3Did%252Cnumber%26"
            "oauth_consumer_key%3Dck_test%26oauth_nonce%3Dabc%26oauth_signature_method%3DHMAC-SHA256%26"
            "oauth_timestamp%3D1764590000%26order_number%3D1043")
    expected = base64.b64encode(hmac.new(b"cs_test&", base.encode(), hashlib.sha256).digest()).decode()
    assert signed["oauth_signature"] == expected


def test_a_store_without_the_order_number_lookup_never_returns_a_wrong_order() -> None:
    """Without the store-side helper WooCommerce ignores `order_number` and lists recent orders: only an order whose
    `_order_number` meta equals the number asked for is accepted, and a list without it is a setup error (raised,
    not "order not found")."""
    other = json.loads(RECORDED.read_text(encoding="utf-8"))["responses"]
    some_orders = [r["body"][0] for k, r in other.items() if "/orders?" in k and r["body"]][:5]

    def ignores_filter(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=some_orders)

    client = WooCommerceShopClient("http://localhost:8088", TEST_KEY, TEST_SECRET, FIXTURES,
                                   transport=httpx.MockTransport(ignores_filter))
    wanted = next(o["order_id"] for o in ORDERS if o["order_id"] not in
                  {map_order(x)["order_id"] for x in some_orders})
    with pytest.raises(WooCommerceError) as err:
        client.get_order(wanted)
    assert err.value.kind == "rejected"
    duplicated = [some_orders[0], some_orders[0]]
    twice = WooCommerceShopClient("http://localhost:8088", TEST_KEY, TEST_SECRET, FIXTURES,
                                  transport=httpx.MockTransport(lambda _: httpx.Response(200, json=duplicated)))
    with pytest.raises(WooCommerceError):  # two orders with one number: never guess
        twice.get_order(map_order(some_orders[0])["order_id"])


def test_status_without_the_meta_falls_back_to_the_core_status() -> None:
    base = {"billing": {"first_name": "A", "last_name": "B"}, "line_items": [], "total": "10.00",
            "shipping_total": "0.00", "date_created": "2026-11-01T12:00:00",
            "meta_data": [{"key": "_order_number", "value": "1001"}]}
    assert map_order({**base, "status": "completed"})["status"] == "shipped"
    delivered = {**base, "status": "completed",
                 "meta_data": [*base["meta_data"], {"key": "_delivered_at", "value": "2026-11-03"}]}
    assert map_order(delivered)["status"] == "delivered"
    assert map_order({**base, "status": "refunded"})["status"] == "returned"
    assert map_order({**base, "status": "on-hold"})["status"] == "processing"


def test_recordings_hold_no_keys_or_signatures() -> None:
    text = RECORDED.read_text(encoding="utf-8")
    assert "oauth_" not in text and "consumer_" not in text
    assert not re.search(r"(ck|cs)_[0-9a-f]{20,}", text)  # WooCommerce key / secret shape
    assert "order_key" not in text and "wc_order_" not in text


@pytest.mark.docker
def test_live_store_refuses_a_wrong_key() -> None:
    keys = json.loads(LOCAL_KEYS.read_text(encoding="utf-8")) if LOCAL_KEYS.is_file() else {}
    if not keys:
        pytest.fail("no local store keys: run scripts/seed_woocommerce.py first")
    wrong = WooCommerceShopClient(keys["base_url"], keys["consumer_key"], "cs_wrong", FIXTURES, max_attempts=1)
    with pytest.raises(WooCommerceError) as err:
        wrong.get_order("1043")
    assert err.value.kind == "auth"


# ---- plain http only on this machine (review: credentials and data in clear text) ----
@pytest.mark.parametrize("url", ["http://localhost:8088", "http://127.0.0.5", "http://[::1]:8088",
                                 "HTTP://LOCALHOST:8088", "https://shop.example.com"])
def test_http_is_accepted_only_for_loopback_or_https(url: str) -> None:
    WooCommerceShopClient(url, TEST_KEY, TEST_SECRET, FIXTURES)


@pytest.mark.parametrize("url", ["http://shop.example.com", "http://192.168.1.10", "http://localhost.evil.com"])
def test_plain_http_to_another_host_is_a_config_error(url: str) -> None:
    with pytest.raises(WooCommerceError) as err:
        WooCommerceShopClient(url, TEST_KEY, TEST_SECRET, FIXTURES)
    assert err.value.kind == "insecure_http" and "'http'" in str(err.value)
    assert "SUPPORT_AGENT_WOO_ALLOW_INSECURE_HTTP" in str(err.value)
    WooCommerceShopClient(url, TEST_KEY, TEST_SECRET, FIXTURES, allow_insecure_http=True)  # explicit opt-in


def test_unknown_scheme_is_named_in_the_error() -> None:
    with pytest.raises(WooCommerceError) as err:
        WooCommerceShopClient("ftp://shop.example.com", TEST_KEY, TEST_SECRET, FIXTURES)
    assert err.value.kind == "bad_scheme" and "'ftp'" in str(err.value)


def test_insecure_http_opt_in_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from support_agent.config import load_settings

    monkeypatch.setenv("SUPPORT_AGENT_SHOP_BACKEND", "woocommerce")
    monkeypatch.setenv("SUPPORT_AGENT_WOO_BASE_URL", "http://shop.internal")
    monkeypatch.setenv("SUPPORT_AGENT_WOO_CONSUMER_KEY", TEST_KEY)
    monkeypatch.setenv("SUPPORT_AGENT_WOO_CONSUMER_SECRET", TEST_SECRET)
    with pytest.raises(WooCommerceError):
        build_shop_client(load_settings())
    monkeypatch.setenv("SUPPORT_AGENT_WOO_ALLOW_INSECURE_HTTP", "1")
    assert isinstance(build_shop_client(load_settings()), WooCommerceShopClient)
