"""Mall mode tests. No network and no model calls."""

import asyncio
import os
import unittest
from unittest import mock

import _offline  # noqa: F401  (keeps link checks offline)
from agent.tools import deals
from agent.tools.sources import serpapi
from agent.tools.deals import find_deals
from agent.tools.mall import (
    MALL_STATE_KEY,
    clear_mall,
    filter_to_mall,
    normalize_store,
    set_mall,
)


class FakeContext:
    def __init__(self, state=None):
        self.state = dict(state or {})


def result(title, source, price, nearby=True):
    return {
        "title": title,
        "source": source,
        "extracted_price": price,
        "product_link": f"https://example.com/{abs(hash(title))}",
        "extensions": ["Nearby, 2 mi"] if nearby else ["Free delivery"],
    }


RAW = {
    "filters": [{"options": [{"text": "Nearby", "shoprs": "TOKEN_NEARBY"}]}],
    "shopping_results": [
        result("Leather Moto Jacket", "Macy's", 189.0),
        result("Faux Leather Jacket", "Dillard's", 99.0),
        result("Leather Bomber", "Nordstrom Rack", 149.0),   # not in the mall list
        result("Leather Jacket", "Macys.com", 120.0, nearby=False),  # online only
        result("Suede Jacket", "MACY'S", 75.0),
    ],
}

MALL_STORES = ["Macy's", "Dillard's", "H&M", "Nordstrom"]


class NormalizeTests(unittest.TestCase):
    def test_variants_match(self):
        self.assertEqual(normalize_store("Macy's"), normalize_store("MACY'S"))
        self.assertEqual(normalize_store("Macy's"), normalize_store("Macys.com"))
        self.assertEqual(normalize_store("H&M"), "h and m")

    def test_similar_names_do_not_match(self):
        self.assertNotEqual(normalize_store("Nordstrom"), normalize_store("Nordstrom Rack"))


class SetMallTests(unittest.TestCase):
    def test_saves_and_dedupes(self):
        ctx = FakeContext()
        out = set_mall("Barton Creek Square", "Austin, Texas",
                       ["Macy's", "MACY'S", " Dillard's ", ""], ctx)
        self.assertEqual(out["status"], "success")
        self.assertEqual(out["store_count"], 2)
        self.assertEqual(ctx.state[MALL_STATE_KEY]["stores"], ["Macy's", "Dillard's"])

    def test_errors(self):
        ctx = FakeContext()
        self.assertEqual(set_mall("", "Austin, Texas", ["Macy's"], ctx)["status"], "error")
        self.assertEqual(set_mall("Mall", "", ["Macy's"], ctx)["status"], "error")
        self.assertEqual(set_mall("Mall", "Austin, Texas", [], ctx)["status"], "error")

    def test_clear(self):
        ctx = FakeContext()
        set_mall("Barton Creek Square", "Austin, Texas", ["Macy's"], ctx)
        clear_mall(ctx)
        self.assertIsNone(ctx.state[MALL_STATE_KEY])


class FilterTests(unittest.TestCase):
    def test_keeps_nearby_mall_stores_only(self):
        normalized = deals.normalize_results(RAW, "T")
        kept = filter_to_mall(normalized, MALL_STORES)
        self.assertEqual(sorted(d["title"] for d in kept),
                         ["Faux Leather Jacket", "Leather Moto Jacket", "Suede Jacket"])


class FindDealsMallTests(unittest.TestCase):
    def setUp(self):
        deals._cache.clear()

    def run_tool(self, *args, **kwargs):
        return asyncio.run(find_deals(*args, **kwargs))

    def test_needs_a_mall(self):
        with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "k"}):
            out = self.run_tool("leather jacket", FakeContext(), in_mall_only=True)
        self.assertEqual(out["status"], "error")
        self.assertIn("set_mall", out["message"])

    def test_mall_search(self):
        calls = []

        async def fake_search(params):
            calls.append(params)
            return RAW

        ctx = FakeContext({"location": "Plano, Texas, United States"})
        set_mall("Barton Creek Square", "Austin, Texas", MALL_STORES, ctx)
        with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "k"}), \
                mock.patch.object(serpapi, "_get", fake_search):
            out = self.run_tool("leather jacket", ctx, in_mall_only=True)

        self.assertEqual(out["status"], "success")
        self.assertEqual(out["mall"], "Barton Creek Square")
        self.assertEqual(calls[0]["location"], "Austin, Texas", "mall city wins")
        self.assertEqual(len(calls), 1, "4 nearby results already; no second search")
        self.assertEqual([d["price"] for d in out["deals"]], [75.0, 99.0, 189.0])
        self.assertEqual(out["stores_with_results"], ["Dillard's", "MACY'S", "Macy's"])
        self.assertIn("branch", out["branch_note"])

    def test_wishlist_match_comes_first_in_mall(self):
        async def fake_search(params):
            return RAW

        ctx = FakeContext({"user:wishlist": [
            {"id": "w1", "item_type": "moto jacket", "status": "active"}]})
        set_mall("Barton Creek Square", "Austin, Texas", MALL_STORES, ctx)
        with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "k"}), \
                mock.patch.object(serpapi, "_get", fake_search):
            out = self.run_tool("leather jacket", ctx, in_mall_only=True)
        self.assertEqual(out["deals"][0]["title"], "Leather Moto Jacket")

    def test_no_mall_results(self):
        async def fake_search(params):
            return RAW

        ctx = FakeContext()
        set_mall("Other Mall", "Austin, Texas", ["Zara"], ctx)
        with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "k"}), \
                mock.patch.object(serpapi, "_get", fake_search):
            out = self.run_tool("leather jacket", ctx, in_mall_only=True)
        self.assertEqual(out["total_found"], 0)
        self.assertIn("No nearby results", out["note"])


if __name__ == "__main__":
    unittest.main()
