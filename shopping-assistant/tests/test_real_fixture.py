"""Tests against an anonymized sample of a real SerpApi response.

Query: "men's leather jacket", location Austin, Texas, on_sale=true.
File: tests/fixtures/shopping_search_sample.json (IDs, links and images replaced).
"""

import asyncio
import json
import os
import unittest
from pathlib import Path
from unittest import mock

import _offline  # noqa: F401  (keeps link checks offline)
from agent.tools import deals, places
from agent.tools.sources import serpapi
from agent.tools.deals import find_deals, normalize_results
from agent.tools.mall import filter_to_mall

RAW = json.loads(
    (Path(__file__).parent / "fixtures" / "shopping_search_sample.json").read_text("utf-8")
)


class FakeContext:
    def __init__(self, state=None):
        self.state = dict(state or {})


class RealResponseTests(unittest.TestCase):
    def setUp(self):
        self.deals = normalize_results(RAW, "T")

    def test_key_not_saved(self):
        self.assertNotIn("api_key", json.dumps(RAW["search_parameters"]))

    def test_grouped_results_are_merged_without_duplicates(self):
        main = len(RAW["shopping_results"])
        self.assertGreater(len(self.deals), main, "nearby group adds new items")
        ids = [d["product_id"] for d in self.deals]
        self.assertEqual(len(ids), len(set(ids)))

    def test_every_deal_has_price_link_and_fetch_time(self):
        for d in self.deals:
            self.assertIsInstance(d["price"], (int, float))
            self.assertTrue(d["link"].startswith("https://"))
            self.assertEqual(d["fetched_at"], "T")

    def test_no_google_shopping_images(self):
        """Shopping thumbnails are licensed content; they must never reach a card."""
        for d in self.deals:
            self.assertNotIn("image", d)
            self.assertNotIn("gstatic.com", str(d))

    def test_links_have_no_raw_spaces(self):
        for d in self.deals:
            self.assertNotIn(" ", d["link"])

    def test_previous_price_and_discount(self):
        with_old = [d for d in self.deals if d["previous_price"]]
        self.assertGreater(len(with_old), 30)
        for d in with_old:
            self.assertGreaterEqual(d["previous_price"], d["price"])
            self.assertIsNotNone(d["discount_percent"])
        self.assertTrue(any(d["tag"] and d["tag"].endswith("% OFF") for d in self.deals))

    def test_nearby_tags_parsed(self):
        nearby = [d for d in self.deals if d["nearby"]]
        self.assertGreaterEqual(len(nearby), 6)
        self.assertTrue(all(d["distance_miles"] for d in nearby))
        self.assertIn("Old Navy", {d["store"] for d in nearby})

    def test_nearby_filter_token_found(self):
        self.assertTrue(serpapi.nearby_token(RAW))

    def test_mall_filter_on_real_store_names(self):
        kept = filter_to_mall(self.deals, ["Macy's", "Old Navy", "Dillard's"])
        self.assertTrue(kept)
        self.assertEqual({d["store"] for d in kept}, {"Macy's", "Old Navy"})

    def test_nearby_only_skips_second_search_when_enough_nearby(self):
        calls = []

        async def fake_search(params):
            calls.append(params)
            return RAW

        deals._cache.clear()
        places._cache.clear()
        with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "k"}, clear=False), \
                mock.patch.dict(os.environ, {"PLACES_API_KEY": ""}), \
                mock.patch.object(serpapi, "_get", fake_search):
            out = asyncio.run(find_deals("men's leather jacket", FakeContext(), nearby_only=True))
        self.assertEqual(len(calls), 1, "nearby group was enough; no second search")
        self.assertEqual(out["status"], "success")
        self.assertTrue(all(d["nearby"] for d in out["deals"]))


if __name__ == "__main__":
    unittest.main()
