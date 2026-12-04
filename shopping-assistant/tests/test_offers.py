"""Deal cards and store offers (Option C).

Uses anonymized samples of real SerpApi responses:
  tests/fixtures/shopping_search_sample.json  (shopping search)
  tests/fixtures/product_offers_sample.json    (immersive product, store offers)
"""

import asyncio
import json
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import _offline  # noqa: F401  (keeps link checks offline)
from agent.tools.deals import normalize_results
from api import config, offers
from api.agent_client import CARD_FIELDS, deals_from_event
from api.auth import current_user_id
from api.main import app, get_agent, get_limiter
from agent.tools import deals
from agent.tools.deals import find_deals
from agent.tools.sources import serpapi
import os


class FakeContext:
    def __init__(self, state=None):
        self.state = dict(state or {})

FIXTURES = Path(__file__).parent / "fixtures"
SHOPPING = json.loads((FIXTURES / "shopping_search_sample.json").read_text("utf-8"))
OFFERS = json.loads((FIXTURES / "product_offers_sample.json").read_text("utf-8"))
TOKEN = SHOPPING["shopping_results"][0]["immersive_product_page_token"]


class NormalizeOffersTests(unittest.TestCase):
    def setUp(self):
        self.out = offers.normalize_offers(OFFERS, "T")

    def test_key_not_saved(self):
        self.assertNotIn("api_key", json.dumps(OFFERS.get("search_parameters", {})))

    def test_stores_have_direct_links_and_prices(self):
        stores = self.out["stores"]
        self.assertEqual({s["store"] for s in stores}, {"Macy's", "Lyst", "eBay"})
        for s in stores:
            self.assertTrue(s["link"].startswith("https://"))
            self.assertNotIn("google.com/search", s["link"])
            self.assertNotIn(" ", s["link"])
            self.assertIsInstance(s["price"], (int, float))
        self.assertEqual(self.out["fetched_at"], "T")

    def test_sorted_by_total_including_shipping(self):
        totals = [s["total"] for s in self.out["stores"]]
        self.assertEqual(totals, sorted(totals))
        self.assertEqual(self.out["stores"][0]["store"], "eBay")
        lyst = next(s for s in self.out["stores"] if s["store"] == "Lyst")
        self.assertEqual(lyst["total"], 312.5)
        self.assertEqual(lyst["shipping"], "+ $15.00")

    def test_details_kept(self):
        macys = next(s for s in self.out["stores"] if s["store"] == "Macy's")
        self.assertIn("In stock online", macys["details"])
        self.assertEqual(macys["previous_price"], 595.0)

    def test_store_without_link_or_price_dropped(self):
        raw = {"product_results": {"stores": [
            {"name": "A", "link": "javascript:alert(1)", "extracted_price": 10},
            {"name": "B", "link": "https://b.example", "extracted_price": None},
            {"name": "C", "link": "https://c.example", "extracted_price": 5},
        ]}}
        self.assertEqual([s["store"] for s in offers.normalize_offers(raw, "T")["stores"]], ["C"])


class TokenTests(unittest.TestCase):
    def test_real_token_is_valid(self):
        self.assertTrue(offers.valid_token(TOKEN))

    def test_bad_tokens(self):
        for bad in ("", "short", "has spaces in it and is long enough", "a" * 4001, "x;rm -rf /" * 5):
            self.assertFalse(offers.valid_token(bad), bad)


class FetchOffersTests(unittest.TestCase):
    def setUp(self):
        offers._cache.clear()

    def test_no_key(self):
        with self.assertRaises(offers.OffersError):
            asyncio.run(offers.fetch_offers(TOKEN, ""))

    def test_fetch_and_cache(self):
        calls = []

        class FakeResp:
            def raise_for_status(self):
                pass

            def json(self):
                return OFFERS

        class FakeClient:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def get(self, url, params):
                calls.append(params)
                return FakeResp()

        with mock.patch.object(offers.httpx, "AsyncClient", FakeClient):
            first = asyncio.run(offers.fetch_offers(TOKEN, "k"))
            second = asyncio.run(offers.fetch_offers(TOKEN, "k"))
        self.assertEqual(len(calls), 1, "second tap served from cache")
        self.assertEqual(calls[0]["engine"], "google_immersive_product")
        self.assertEqual(calls[0]["more_stores"], "true")
        self.assertEqual(first, second)


class FakeLimiter:
    def __init__(self):
        self.n = 0

    async def try_consume(self, user_id, counter, cap):
        self.n += 1
        return self.n <= cap


class FakeAgent:
    """Session state lookup: only uid-1's session s1 has deal d1."""

    async def get_offers_token(self, user_id, session_id, ref):
        if (user_id, session_id, ref) == ("uid-1", "s1", "d1"):
            return TOKEN
        return None


BODY = {"session_id": "s1", "ref": "d1"}


class OffersEndpointTests(unittest.TestCase):
    def setUp(self):
        self.limiter = FakeLimiter()
        app.dependency_overrides[current_user_id] = lambda: "uid-1"
        app.dependency_overrides[get_limiter] = lambda: self.limiter
        app.dependency_overrides[get_agent] = lambda: FakeAgent()
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()

    def test_returns_offers(self):
        async def fake_fetch(token, key):
            self.assertEqual(token, TOKEN)
            return offers.normalize_offers(OFFERS, "T")

        with mock.patch.object(offers, "fetch_offers", fake_fetch):
            resp = self.client.post("/api/offers", json=BODY)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()["stores"]), 3)

    def test_unknown_ref_rejected_before_counting(self):
        resp = self.client.post("/api/offers", json={"session_id": "s1", "ref": "d7"})
        self.assertEqual(resp.status_code, 404)
        self.assertEqual(self.limiter.n, 0)

    def test_other_users_session_not_reachable(self):
        app.dependency_overrides[current_user_id] = lambda: "uid-2"
        resp = self.client.post("/api/offers", json=BODY)
        self.assertEqual(resp.status_code, 404)

    def test_malformed_ref_rejected(self):
        resp = self.client.post("/api/offers", json={"session_id": "s1", "ref": "../x"})
        self.assertEqual(resp.status_code, 422)

    def test_cap(self):
        async def fake_fetch(token, key):
            return {"stores": []}

        with mock.patch.object(offers, "fetch_offers", fake_fetch), \
                mock.patch.object(config, "DAILY_OFFERS_CAP", 1):
            codes = [self.client.post("/api/offers", json=BODY).status_code for _ in range(2)]
        self.assertEqual(codes, [200, 429])

    def test_upstream_failure_is_friendly(self):
        async def fake_fetch(token, key):
            raise offers.OffersError("Couldn't load store links. Try again.")

        with mock.patch.object(offers, "fetch_offers", fake_fetch):
            resp = self.client.post("/api/offers", json=BODY)
        self.assertEqual(resp.status_code, 502)
        self.assertIn("store links", resp.json()["detail"])


class DealCardEventTests(unittest.TestCase):
    def tool_event(self, response, name="find_deals"):
        return {"content": {"role": "user", "parts": [
            {"function_response": {"name": name, "id": "1", "response": response}}]}}

    def test_cards_from_real_find_deals_output(self):
        ctx = FakeContext()

        async def fake_get(params):
            return SHOPPING

        with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "k"}), \
                mock.patch.object(serpapi, "_get", fake_get):
            deals._cache.clear()
            result = asyncio.run(find_deals("men's leather jacket", ctx))
        event = self.tool_event(result)
        cards = deals_from_event(event)
        self.assertEqual(len(cards["deals"]), len(result["deals"]))
        for card in cards["deals"]:
            self.assertTrue(set(card) <= set(CARD_FIELDS))
            self.assertTrue(card["comparable"])
            self.assertRegex(card["ref"], r"^d\d+$")
            self.assertNotIn("offers_token", card)
        # tokens are kept in session state for /api/offers and check_deal
        first = cards["deals"][0]["ref"]
        self.assertTrue(ctx.state[deals.DEAL_REFS_KEY][first]["offers_token"])

    def test_model_sees_a_small_result(self):
        ctx = FakeContext()

        async def fake_get(params):
            return SHOPPING

        with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "k"}), \
                mock.patch.object(serpapi, "_get", fake_get):
            deals._cache.clear()
            result = asyncio.run(find_deals("men's leather jacket", ctx))
        self.assertLess(len(json.dumps(result)), 12000, "tool result sent to the model stays small")

    def test_other_tools_and_errors_ignored(self):
        self.assertIsNone(deals_from_event(self.tool_event({"status": "success"}, name="list_wishlist")))
        self.assertIsNone(deals_from_event(self.tool_event({"status": "error", "message": "x"})))
        self.assertIsNone(deals_from_event({"content": {"role": "model", "parts": [{"text": "hi"}]}}))


if __name__ == "__main__":
    unittest.main()
