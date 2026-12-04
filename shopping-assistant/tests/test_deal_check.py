"""Deal check tests, using anonymized samples of real SerpApi responses."""

import asyncio
import json
import os
import unittest
from pathlib import Path
from unittest import mock

import _offline  # noqa: F401
from agent.tools import deal_check, deals
from agent.tools.deal_check import analyze, check_deal, title_similarity
from agent.tools.deals import find_deals
from agent.tools.sources import serpapi
from api import offers as api_offers
from api.agent_client import deal_check_from_event

FIXTURES = Path(__file__).parent / "fixtures"
SHOPPING = json.loads((FIXTURES / "shopping_search_sample.json").read_text("utf-8"))
OFFERS_RAW = json.loads((FIXTURES / "product_offers_sample.json").read_text("utf-8"))
OFFERS = serpapi.normalize_offers(OFFERS_RAW, "T")


class FakeContext:
    def __init__(self, state=None):
        self.state = dict(state or {})


async def fake_get(params):
    return OFFERS_RAW if params["engine"] == "google_immersive_product" else SHOPPING


def run(coro):
    with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "k"}), \
            mock.patch.object(serpapi, "_get", fake_get):
        return asyncio.run(coro)


class NormalizersAgreeTests(unittest.TestCase):
    def test_agent_and_api_offers_match(self):
        """api/offers.py and the agent source parse offers the same way."""
        agent_side = serpapi.normalize_offers(OFFERS_RAW, "T")["stores"]
        api_side = api_offers.normalize_offers(OFFERS_RAW, "T")["stores"]
        strip = lambda s: {k: v for k, v in s.items() if k != "resale_possible"}  # noqa: E731
        self.assertEqual([strip(s) for s in agent_side], api_side)

    def test_resale_flag_and_description(self):
        ebay = next(s for s in OFFERS["stores"] if s["store"] == "eBay")
        self.assertTrue(ebay["resale_possible"])
        self.assertIn("goat leather", OFFERS["description"])


class AnalyzeTests(unittest.TestCase):
    """Real data: Macy's $297.50 (was $595), Lyst $312.50 incl. shipping, eBay $290."""

    def test_macys_listing_is_lowest_new_price(self):
        facts = analyze({"store": "Macy's", "price": 297.5, "previous_price": 595.0}, OFFERS)
        self.assertEqual(facts["price_verdict"], "lowest_price")
        self.assertEqual(facts["lowest_new"]["store"], "Macy's")
        self.assertEqual(facts["cheaper_resale"]["store"], "eBay")
        self.assertEqual(facts["confidence"], "medium")

    def test_was_price_nobody_charges(self):
        facts = analyze({"store": "Macy's", "price": 297.5, "previous_price": 595.0}, OFFERS)
        self.assertEqual(facts["was_price_check"], "nobody_charges_it")
        self.assertTrue(any("'was' price" in s for s in facts["signals"]))

    def test_lyst_listing_is_cheaper_elsewhere(self):
        facts = analyze({"store": "Lyst", "price": 297.5, "previous_price": 595.0}, OFFERS)
        self.assertEqual(facts["price_verdict"], "cheaper_elsewhere")
        self.assertEqual(facts["saving_elsewhere"], 15.0)
        self.assertEqual(facts["listing"]["total"], 312.5, "shipping counted")

    def test_small_difference_is_fair(self):
        offers = {"stores": [
            {"store": "A", "price": 100.0, "total": 100.0, "link": "https://a.example"},
            {"store": "B", "price": 103.0, "total": 103.0, "link": "https://b.example"},
        ]}
        facts = analyze({"store": "B", "price": 103.0}, offers)
        self.assertEqual(facts["price_verdict"], "fair_price")

    def test_no_comparison(self):
        facts = analyze({"store": "X", "price": 50.0}, {"stores": []})
        self.assertEqual(facts["price_verdict"], "unknown")
        self.assertEqual(facts["confidence"], "low")

    def test_resale_never_counts_as_lowest_new(self):
        facts = analyze({"store": "Macy's", "price": 297.5}, OFFERS)
        self.assertNotEqual(facts["lowest_new"]["store"], "eBay")


class SimilarityTests(unittest.TestCase):
    def test_similarity(self):
        a = "HUGO BOSS Men's Boss Slim-fit Biker Leather Jacket"
        self.assertGreater(title_similarity("hugo boss slim fit biker leather jacket", a), 0.6)
        self.assertLess(title_similarity("old navy fleece", a), 0.1)


class CheckDealToolTests(unittest.TestCase):
    def setUp(self):
        deals._cache.clear()
        deal_check._offers_cache.clear()

    def test_by_ref_after_find_deals(self):
        ctx = FakeContext()
        found = run(find_deals("men's leather jacket", ctx))
        ref = found["deals"][0]["ref"]
        self.assertEqual(ref, "d1")
        self.assertIn(ref, ctx.state[deals.DEAL_REFS_KEY])
        out = run(check_deal(ctx, deal_ref=ref))
        self.assertEqual(out["status"], "success")
        self.assertIn(out["price_verdict"], {"lowest_price", "fair_price", "cheaper_elsewhere"})
        self.assertTrue(out["stores"])
        self.assertIn("verdict_guide", out)

    def test_refs_keep_counting_across_searches(self):
        ctx = FakeContext()
        run(find_deals("men's leather jacket", ctx))
        second = run(find_deals("leather jacket", ctx))
        self.assertEqual(second["deals"][0]["ref"], "d9", "refs continue after d1-d8")
        self.assertLessEqual(len(ctx.state[deals.DEAL_REFS_KEY]), deals.MAX_DEAL_REFS)

    def test_unknown_ref(self):
        out = run(check_deal(FakeContext(), deal_ref="d99"))
        self.assertEqual(out["status"], "error")

    def test_by_product_query(self):
        out = run(check_deal(FakeContext(), product_query="Hugo Boss slim-fit biker leather jacket",
                             listed_store="Macy's", listed_price=297.5, listed_previous_price=595))
        self.assertEqual(out["status"], "success")
        self.assertEqual(out["listing"]["store"], "Macy's")
        self.assertEqual(out["was_price_check"], "nobody_charges_it")

    def test_unmatched_query_asks_for_choice(self):
        out = run(check_deal(FakeContext(), product_query="Patagonia Nano Puff vest"))
        self.assertEqual(out["status"], "needs_choice")
        self.assertLessEqual(len(out["candidates"]), 3)

    def test_needs_ref_or_query(self):
        self.assertEqual(run(check_deal(FakeContext()))["status"], "error")

    def test_offers_cached(self):
        calls = []

        async def counting_get(params):
            calls.append(params["engine"])
            return await fake_get(params)

        ctx = FakeContext()
        with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "k"}), \
                mock.patch.object(serpapi, "_get", counting_get):
            asyncio.run(find_deals("men's leather jacket", ctx))
            asyncio.run(check_deal(ctx, deal_ref="d1"))
            asyncio.run(check_deal(ctx, deal_ref="d1"))
        self.assertEqual(calls.count("google_immersive_product"), 1)


class DealCheckEventTests(unittest.TestCase):
    def test_card_from_tool_result(self):
        ctx = FakeContext()
        deals._cache.clear()
        deal_check._offers_cache.clear()
        run(find_deals("men's leather jacket", ctx))
        result = run(check_deal(ctx, deal_ref="d1"))
        event = {"content": {"role": "user", "parts": [
            {"function_response": {"name": "check_deal", "id": "1", "response": result}}]}}
        card = deal_check_from_event(event)
        self.assertEqual(card["price_verdict"], result["price_verdict"])
        self.assertNotIn("verdict_guide", card)
        self.assertNotIn("description", card)


if __name__ == "__main__":
    unittest.main()
