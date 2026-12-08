import pytest
import redis.asyncio as aioredis

from support_v2.cache.faq import FaqEntry, load_faq
from support_v2.cache.redis_policy_cache import PolicyCache, cacheable
from support_v2.core.config import REPO_ROOT
from support_v2.core.limits import MAX_INPUT_CHARS
from support_v2.core.redis_guard import GuardrailUnavailable

FAQ = [
    FaqEntry(
        "en/returns.md#return-window",
        "en",
        "Return window",
        "You can return items within 30 days.",
        "en/returns.md#return-window",
    ),
    FaqEntry(
        "en/shipping.md#shipping-costs",
        "en",
        "Shipping costs",
        "Shipping costs four ninety.",
        "en/shipping.md#shipping-costs",
    ),
    FaqEntry(
        "de/rueckgabe.md#rueckgabefrist",
        "de",
        "Rückgabefrist",
        "Sie können Artikel innerhalb von 30 Tagen zurückgeben.",
        "de/rueckgabe.md#rueckgabefrist",
    ),
]


@pytest.fixture
def cache(redis_client, redis_prefix):
    return PolicyCache(redis_client, FAQ, prefix=redis_prefix)


@pytest.mark.parametrize(
    "text",
    [
        "What is the return window?",
        "Wie lange habe ich Zeit zum Zurückschicken?",
        "Do you ship to Austria for 30 days?",
    ],
)
def test_cacheable_general_questions(text):
    assert cacheable(text)


@pytest.mark.parametrize(
    "text",
    [
        "Bestellung 1043 zurückgeben?",
        "Where is order #1043?",
        "Tracking DE12345678901",
        "mail me at a@b.de",
        "Ich möchte Termin 12 ändern",
        "can I get slot 3?",
        "Refund 49,99 EUR please",
        "ist 20 € zu viel?",
        "Hallo [NAME], wie geht's",
        "x" * (MAX_INPUT_CHARS + 1),
    ],
)
def test_not_cacheable_when_specific(text):
    assert not cacheable(text)


async def test_exact_hit_on_same_masked_text(cache):
    q = "What is the return window?"
    await cache.store_exact(q, FAQ[1])  # deliberately a different entry: the stored FAQ id wins
    hit = await cache.lookup("  what IS the   return window? ", "en")
    assert hit is not None and hit.kind == "exact" and hit.faq_id == FAQ[1].id and hit.answer == FAQ[1].answer


async def test_exact_key_includes_lang(cache, redis_client, redis_prefix):
    await cache.store_exact("Return window", FAQ[0])
    assert await cache.lookup("Return window", "de") is None


async def test_order_text_never_touches_redis(redis_prefix):
    class Boom:
        def __getattr__(self, name):
            raise AssertionError("redis used")

    c = PolicyCache(Boom(), FAQ, prefix=redis_prefix)  # type: ignore[arg-type]
    assert await c.lookup("Bestellung 1043 return window", "en") is None


async def test_cached_looking_order_question_gets_no_hit_even_if_stored_text_matches(cache):
    await cache.store_exact("What is the return window for order 1043?", FAQ[0])  # refused: not cacheable
    assert await cache.lookup("What is the return window for order 1043?", "en") is None


async def test_no_semantic_tier_a_paraphrase_is_a_miss(cache):
    """The embedding tier was removed (0/46 hits at 0.94, held-out spent): only an exact repeat is a hit."""
    await cache.store_exact("What is the return window?", FAQ[0])
    assert await cache.lookup("How long is the return window?", "en") is None
    assert not hasattr(cache, "semantic_lookup") and not hasattr(cache, "best_match")


async def test_store_exact_ttl_and_key_layout(cache, redis_client, redis_prefix):
    await cache.store_exact("What is the return window?", FAQ[0])
    keys = [k async for k in redis_client.scan_iter(match=f"{redis_prefix}:cache:exact:*")]
    assert len(keys) == 1
    assert 86300 < await redis_client.ttl(keys[0]) <= 86400


async def test_redis_down_fails_closed():
    dead = aioredis.from_url("redis://127.0.0.1:1/0", socket_connect_timeout=0.5, socket_timeout=0.5)
    c = PolicyCache(dead, FAQ)
    with pytest.raises(GuardrailUnavailable, match="policy cache"):
        await c.lookup("What is the return window?", "en")
    await dead.aclose()


def test_faq_built_from_v1_passages_verbatim():
    faq = load_faq(REPO_ROOT / "fixtures" / "kb")
    assert len(faq) >= 10 and {e.lang for e in faq} == {"de", "en"}
    e = next(x for x in faq if x.id == "en/shipping.md#delivery-countries")
    assert e.question == "Delivery countries" and "Austria costs €9.90" in e.answer and e.source == e.id


@pytest.mark.parametrize("text", ["what is 1043", "Is 49,90 ok?", "refund of 49.90", "call 0301234567"])
def test_not_cacheable_long_numbers_and_bare_amounts(text):
    assert not cacheable(text)


@pytest.mark.parametrize("raw", ["not json{", "[1, 2]", '{"faq_id": 5}', '{"other": 1}', '{"faq_id": "nope"}'])
async def test_corrupt_exact_value_is_a_miss(cache, redis_client, redis_prefix, raw):
    q = "What is the return window?"
    await redis_client.set(cache._key(q, "en"), raw)
    assert await cache.lookup(q, "en") is None  # a miss, never a crash
