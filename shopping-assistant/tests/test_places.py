"""Places API tests: mall detection, branch checks, and the fallback route.

No network: HTTP calls are faked.
"""

import asyncio
import os
import unittest
from unittest import mock

import httpx

import _offline  # noqa: F401  (keeps link checks offline)
from agent.tools import deals, places
from agent.tools.sources import serpapi
from agent.tools.deals import find_deals
from agent.tools.mall import find_mall, set_mall

MALL_CENTER = (33.0985, -96.8115)  # a made-up mall centre

MALL_PLACE = {
    "id": "mall-1",
    "displayName": {"text": "Barton Creek Square"},
    "formattedAddress": "2901 S Capital of Texas Hwy, Austin, TX 78746, USA",
    "location": {"latitude": MALL_CENTER[0], "longitude": MALL_CENTER[1]},
}


def store_place(name, lat, lng, phone="(972) 555-0100"):
    return {
        "id": f"p-{name}",
        "displayName": {"text": name},
        "formattedAddress": f"{name}, 2901 S Capital of Texas Hwy, Austin, TX 78746, USA",
        "location": {"latitude": lat, "longitude": lng},
        "nationalPhoneNumber": phone,
        "googleMapsUri": f"https://maps.google.com/?cid={abs(hash(name))}",
        "businessStatus": "OPERATIONAL",
        "currentOpeningHours": {"openNow": True, "weekdayDescriptions": ["Monday: 10 AM-9 PM"]},
    }


class FakeContext:
    def __init__(self, state=None):
        self.state = dict(state or {})


def reset_places():
    places._cache.clear()
    places._disabled_until = 0.0
    places._usage.update(day="", count=0)


class HelperTests(unittest.TestCase):
    def test_distance(self):
        # 0.01 degrees of latitude is about 1.1 km
        self.assertAlmostEqual(places.distance_m(33.0, -96.0, 33.01, -96.0), 1112, delta=5)

    def test_name_matches(self):
        self.assertTrue(places.name_matches("Macy's", "Macy's"))
        self.assertTrue(places.name_matches("Macy's", "Macy's Barton Creek"))
        self.assertTrue(places.name_matches("H&M", "H&M"))
        self.assertFalse(places.name_matches("Nordstrom", "Rack Room Shoes"))
        self.assertFalse(places.name_matches("Gap", "Gapco Outlet"))


class PostTests(unittest.TestCase):
    """The low-level call: key check, quota breaker and daily budget."""

    def setUp(self):
        reset_places()

    def _run_with_status(self, status):
        def handler(request):
            return httpx.Response(status, json={"places": []})

        transport = httpx.MockTransport(handler)
        real_client = httpx.AsyncClient

        def client_factory(*a, **kw):
            kw["transport"] = transport
            return real_client(*a, **kw)

        with mock.patch.dict(os.environ, {"PLACES_API_KEY": "k"}), \
                mock.patch.object(places.httpx, "AsyncClient", client_factory):
            return asyncio.run(places._post(places.TEXT_URL, {}, "places.id"))

    def test_no_key_means_unavailable(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(asyncio.run(places._post(places.TEXT_URL, {}, "places.id")))

    def test_ok(self):
        self.assertEqual(self._run_with_status(200), {"places": []})

    def test_quota_error_trips_breaker(self):
        self.assertIsNone(self._run_with_status(429))
        with mock.patch.dict(os.environ, {"PLACES_API_KEY": "k"}):
            self.assertFalse(places.available())

    def test_billing_error_trips_breaker(self):
        self.assertIsNone(self._run_with_status(403))
        with mock.patch.dict(os.environ, {"PLACES_API_KEY": "k"}):
            self.assertFalse(places.available())

    def test_daily_budget(self):
        with mock.patch.dict(os.environ, {"PLACES_DAILY_BUDGET": "1"}):
            self.assertEqual(self._run_with_status(200), {"places": []})
            self.assertIsNone(self._run_with_status(200))


class FindMallTests(unittest.TestCase):
    def setUp(self):
        reset_places()

    def test_detects_mall_from_location(self):
        async def fake_post(url, body, mask):
            self.assertEqual(url, places.NEARBY_URL)
            self.assertEqual(body["includedTypes"], ["shopping_mall"])
            return {"places": [MALL_PLACE]}

        ctx = FakeContext({"coords": {"lat": 33.10, "lng": -96.81}})
        with mock.patch.object(places, "_post", fake_post):
            out = asyncio.run(find_mall(ctx))
        self.assertEqual(out["status"], "success")
        self.assertEqual(out["malls"][0]["name"], "Barton Creek Square")
        self.assertIn("distance_m", out["malls"][0])

    def test_by_name(self):
        async def fake_post(url, body, mask):
            self.assertEqual(url, places.TEXT_URL)
            self.assertIn("Barton Creek", body["textQuery"])
            return {"places": [MALL_PLACE]}

        with mock.patch.object(places, "_post", fake_post):
            out = asyncio.run(find_mall(FakeContext(), mall_name="Barton Creek"))
        self.assertEqual(out["malls"][0]["place_id"], "mall-1")

    def test_falls_back_when_places_unavailable(self):
        async def fake_post(url, body, mask):
            return None

        ctx = FakeContext({"coords": {"lat": 33.10, "lng": -96.81}})
        with mock.patch.object(places, "_post", fake_post):
            out = asyncio.run(find_mall(ctx))
        self.assertEqual(out["status"], "unavailable")
        self.assertIn("Ask the shopper", out["message"])

    def test_no_location_and_no_name(self):
        out = asyncio.run(find_mall(FakeContext()))
        self.assertEqual(out["status"], "error")

    def test_set_mall_with_place_id_fills_city_and_coords(self):
        async def fake_post(url, body, mask):
            return {"places": [MALL_PLACE]}

        ctx = FakeContext({"coords": {"lat": 33.10, "lng": -96.81}})
        with mock.patch.object(places, "_post", fake_post):
            asyncio.run(find_mall(ctx))
        out = set_mall("Barton Creek Square", "", ["Macy's"], ctx, place_id="mall-1")
        self.assertEqual(out["status"], "success")
        self.assertTrue(out["branch_check"])
        self.assertEqual(ctx.state["mall"]["city"], "Austin, TX")
        self.assertEqual(ctx.state["mall"]["lat"], MALL_CENTER[0])

    def test_set_mall_rejects_unknown_place_id(self):
        out = set_mall("X", "Austin, TX", ["Macy's"], FakeContext(), place_id="nope")
        self.assertEqual(out["status"], "error")


SERP_RAW = {
    "filters": [{"options": [{"text": "Nearby", "shoprs": "TOKEN_NEARBY"}]}],
    "shopping_results": [
        {"title": "Leather Moto Jacket", "source": "Macy's", "extracted_price": 189.0,
         "product_link": "https://example.com/a", "extensions": ["Nearby, 2 mi"]},
        {"title": "Faux Leather Jacket", "source": "Dillard's", "extracted_price": 99.0,
         "product_link": "https://example.com/b", "extensions": ["Nearby, 2 mi"]},
    ],
}


class FindDealsBranchTests(unittest.TestCase):
    def setUp(self):
        reset_places()
        deals._cache.clear()

    def mall_context(self):
        return FakeContext({"mall": {
            "name": "Barton Creek Square", "city": "Austin, TX",
            "stores": ["Macy's", "Dillard's"],
            "lat": MALL_CENTER[0], "lng": MALL_CENTER[1],
        }})

    def run_with(self, ctx, fake_post, **kwargs):
        async def fake_search(params):
            return SERP_RAW

        with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "k"}), \
                mock.patch.object(serpapi, "_get", fake_search), \
                mock.patch.object(places, "_post", fake_post):
            return asyncio.run(find_deals("leather jacket", ctx, **kwargs))

    def test_branch_confirmed_inside_mall(self):
        async def fake_post(url, body, mask):
            if body["textQuery"] == "Macy's":
                # 100 m from the mall centre: inside
                return {"places": [store_place("Macy's", MALL_CENTER[0] + 0.0009, MALL_CENTER[1])]}
            # Dillard's nearest branch is 5 km away: not in this mall
            return {"places": [store_place("Dillard's", MALL_CENTER[0] + 0.045, MALL_CENTER[1])]}

        out = self.run_with(self.mall_context(), fake_post, in_mall_only=True)
        by_store = {d["store"]: d for d in out["deals"]}
        self.assertEqual(out["branch_check"], "done")
        self.assertTrue(by_store["Macy's"]["branch_confirmed"])
        self.assertEqual(by_store["Macy's"]["store_info"]["phone"], "(972) 555-0100")
        self.assertTrue(by_store["Macy's"]["store_info"]["open_now"])
        self.assertTrue(by_store["Macy's"]["store_info"]["in_mall"])
        self.assertFalse(by_store["Dillard's"]["branch_confirmed"])
        self.assertNotIn("store_info", by_store["Dillard's"])
        self.assertIn("phone", out["stock_note"])

    def test_falls_back_when_places_unavailable(self):
        async def fake_post(url, body, mask):
            return None

        out = self.run_with(self.mall_context(), fake_post, in_mall_only=True)
        self.assertEqual(out["status"], "success")
        self.assertEqual(out["branch_check"], "unavailable")
        self.assertIn("could not be checked", out["branch_note"])
        self.assertEqual(len(out["deals"]), 2, "deals still shown without branch check")

    def test_nearby_deals_outside_mall_get_store_info(self):
        async def fake_post(url, body, mask):
            name = body["textQuery"]
            return {"places": [store_place(name, 33.12, -96.80)]}

        ctx = FakeContext({"coords": {"lat": 33.10, "lng": -96.81}})
        out = self.run_with(ctx, fake_post)
        self.assertTrue(all(d["branch_confirmed"] for d in out["deals"]))
        self.assertTrue(all("phone" in d["store_info"] for d in out["deals"]))
        self.assertNotIn("in_mall", out["deals"][0]["store_info"])


if __name__ == "__main__":
    unittest.main()
