"""Unit tests for the agent tools. No network and no model calls.

Run from the repo root:  .venv\\Scripts\\python.exe -m unittest discover tests -v
"""

import asyncio
import os
import unittest
from unittest import mock

import _offline  # noqa: F401  (keeps link checks offline)
from agent.tools import deals
from agent.tools.sources import serpapi
from agent.tools.deals import find_deals, normalize_results
from agent.tools.ranking import matches_wishlist_item, rank_deals
from agent.tools.wishlist import (
    add_wishlist_item,
    list_wishlist,
    mark_wishlist_item_bought,
    remove_wishlist_item,
)


class FakeContext:
    """Stands in for ADK's ToolContext; tools only use `.state`."""

    def __init__(self, state=None):
        self.state = dict(state or {})


RAW = {
    "filters": [
        {"type": "Refine", "options": [
            {"text": "On sale", "shoprs": "TOKEN_SALE"},
            {"text": "Nearby", "shoprs": "TOKEN_NEARBY"},
        ]}
    ],
    "shopping_results": [
        {
            "title": "Levi's Men's Trucker Jacket",
            "source": "Macy's",
            "price": "$59.99",
            "extracted_price": 59.99,
            "old_price": "$98.00",
            "extracted_old_price": 98.0,
            "product_link": "https://example.com/trucker",
            "extensions": ["Nearby, 3 mi"],
            "thumbnail": "https://example.com/t.jpg",
        },
        {
            "title": "Navy Wool Blazer",
            "source": "Nordstrom Rack",
            "price": "$110.00",
            "extracted_price": 110.0,
            "product_link": "https://example.com/blazer",
            "extensions": ["Free delivery"],
        },
        {"title": "No price item", "product_link": "https://example.com/x"},
        {"title": "No link item", "extracted_price": 10.0},
    ],
}


class NormalizeTests(unittest.TestCase):
    def test_drops_results_without_price_or_link(self):
        out = normalize_results(RAW, "2026-11-15T00:00:00+00:00")
        self.assertEqual([d["title"] for d in out],
                         ["Levi's Men's Trucker Jacket", "Navy Wool Blazer"])

    def test_fields(self):
        jacket, blazer = normalize_results(RAW, "T")
        self.assertEqual(jacket["discount_percent"], 39)
        self.assertTrue(jacket["nearby"])
        self.assertEqual(jacket["distance_miles"], 3.0)
        self.assertEqual(jacket["fetched_at"], "T")
        self.assertEqual(jacket["link"], "https://example.com/trucker")
        self.assertIsNone(blazer["discount_percent"])
        self.assertFalse(blazer["nearby"])


class RankingTests(unittest.TestCase):
    def setUp(self):
        self.deals = normalize_results(RAW, "T")

    def test_wishlist_match_goes_first(self):
        wishlist = [{"id": "w1", "item_type": "blazer", "color": "navy",
                     "max_price": 120, "status": "active"}]
        ranked = rank_deals(self.deals, wishlist)
        self.assertEqual(ranked[0]["title"], "Navy Wool Blazer")
        self.assertEqual(ranked[0]["wishlist_match"], "w1")

    def test_price_above_max_is_not_a_match(self):
        item = {"id": "w1", "item_type": "blazer", "max_price": 100}
        self.assertFalse(matches_wishlist_item(self.deals[1], item))

    def test_bought_items_are_ignored(self):
        wishlist = [{"id": "w1", "item_type": "blazer", "status": "bought"}]
        ranked = rank_deals(self.deals, wishlist)
        self.assertIsNone(ranked[0]["wishlist_match"])

    def test_favorite_brand_beats_discount(self):
        extra = dict(self.deals[1], title="Acme Blazer", discount_percent=80)
        ranked = rank_deals([extra] + self.deals, favorite_brands=["Levi's"])
        self.assertEqual(ranked[0]["title"], "Levi's Men's Trucker Jacket")

    def test_discount_orders_the_rest(self):
        ranked = rank_deals(self.deals)
        self.assertEqual(ranked[0]["title"], "Levi's Men's Trucker Jacket")


class WishlistTests(unittest.TestCase):
    def test_add_list_mark_remove(self):
        ctx = FakeContext()
        added = add_wishlist_item("blazer", ctx, color="navy", max_price=120)
        self.assertEqual(added["status"], "success")
        item_id = added["item"]["id"]
        self.assertEqual(len(list_wishlist(ctx)["items"]), 1)

        self.assertEqual(mark_wishlist_item_bought(item_id, ctx)["status"], "success")
        self.assertEqual(list_wishlist(ctx)["items"][0]["status"], "bought")

        self.assertEqual(remove_wishlist_item(item_id, ctx)["status"], "success")
        self.assertEqual(list_wishlist(ctx)["items"], [])

    def test_errors(self):
        ctx = FakeContext()
        self.assertEqual(add_wishlist_item("  ", ctx)["status"], "error")
        self.assertEqual(add_wishlist_item("hat", ctx, max_price=0)["status"], "error")
        self.assertEqual(remove_wishlist_item("nope", ctx)["status"], "error")
        self.assertEqual(mark_wishlist_item_bought("nope", ctx)["status"], "error")


class FindDealsTests(unittest.TestCase):
    def setUp(self):
        deals._cache.clear()

    def run_tool(self, *args, **kwargs):
        return asyncio.run(find_deals(*args, **kwargs))

    def test_no_api_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            out = self.run_tool("jacket", FakeContext())
        self.assertEqual(out["status"], "error")

    def test_search_uses_state_location_and_caches(self):
        calls = []

        async def fake_search(params):
            calls.append(params)
            return RAW

        ctx = FakeContext({"location": "Austin, Texas"})
        with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "k"}), \
                mock.patch.object(serpapi, "_get", fake_search):
            first = self.run_tool("men's jacket", ctx, max_price=150)
            second = self.run_tool("Men's Jacket", ctx, max_price=150)

        self.assertEqual(first["status"], "success")
        self.assertEqual(first["total_found"], 2)
        self.assertEqual(len(calls), 1, "second identical query should hit the cache")
        self.assertEqual(calls[0]["location"], "Austin, Texas")
        self.assertEqual(calls[0]["on_sale"], "true")
        self.assertEqual(calls[0]["max_price"], 150)
        self.assertEqual(second["fetched_at"], first["fetched_at"])
        for d in first["deals"]:
            self.assertTrue(d["link"] and d["fetched_at"])

    def test_nearby_only_applies_filter_token(self):
        calls = []

        async def fake_search(params):
            calls.append(params)
            return RAW

        with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "k"}), \
                mock.patch.object(serpapi, "_get", fake_search):
            self.run_tool("jacket", FakeContext(), nearby_only=True)

        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["shoprs"], "TOKEN_NEARBY")

    def test_api_error_is_reported(self):
        async def fake_search(params):
            return {"error": "Your account has run out of searches."}

        with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "k"}), \
                mock.patch.object(serpapi, "_get", fake_search):
            out = self.run_tool("jacket", FakeContext())
        self.assertEqual(out["status"], "error")
        self.assertIn("run out of searches", out["message"])


if __name__ == "__main__":
    unittest.main()
