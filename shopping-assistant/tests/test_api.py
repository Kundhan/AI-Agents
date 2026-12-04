"""API tests with the sign-in check, Firestore, geocoding and the agent all faked."""

import asyncio
import unittest
from datetime import datetime, timezone
from unittest import mock

from fastapi.testclient import TestClient

from api import config, geo
from api.agent_client import text_from_event
from api.auth import current_user_id
from api.limits import usage_doc_id
from api.main import app, get_agent, get_limiter


class FakeLimiter:
    def __init__(self):
        self.counts = {}

    async def try_consume(self, user_id, counter, cap):
        key = (user_id, counter)
        if self.counts.get(key, 0) >= cap:
            return False
        self.counts[key] = self.counts.get(key, 0) + 1
        return True


class FakeAgent:
    def __init__(self):
        self.sessions = []
        self.fail = False

    async def create_session(self, user_id, state):
        self.sessions.append((user_id, state))
        return "sess-1"

    async def stream_reply(self, user_id, session_id, message):
        if self.fail:
            raise RuntimeError("boom")
        yield "deals", {"query": "jacket", "deals": [{"title": "Jacket", "price": 99.0}]}
        yield "text", "Here are "
        yield "text", "two deals."


GEOCODE_AUSTIN = {
    "status": "OK",
    "results": [{"address_components": [
        {"long_name": "Austin", "short_name": "Austin", "types": ["locality", "political"]},
        {"long_name": "Texas", "short_name": "TX", "types": ["administrative_area_level_1"]},
        {"long_name": "United States", "short_name": "US", "types": ["country"]},
    ]}],
}
GEOCODE_TORONTO = {
    "status": "OK",
    "results": [{"address_components": [
        {"long_name": "Toronto", "short_name": "Toronto", "types": ["locality"]},
        {"long_name": "Ontario", "short_name": "ON", "types": ["administrative_area_level_1"]},
        {"long_name": "Canada", "short_name": "CA", "types": ["country"]},
    ]}],
}


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.limiter, self.agent = FakeLimiter(), FakeAgent()
        app.dependency_overrides[current_user_id] = lambda: "uid-1"
        app.dependency_overrides[get_limiter] = lambda: self.limiter
        app.dependency_overrides[get_agent] = lambda: self.agent
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()

    def test_requires_sign_in(self):
        app.dependency_overrides.pop(current_user_id)
        resp = self.client.post("/api/chat", json={"session_id": "s", "message": "hi"})
        self.assertEqual(resp.status_code, 401)

    def test_session_with_typed_zip(self):
        resp = self.client.post("/api/session", json={"typed_location": "78701"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"session_id": "sess-1", "location": "78701, United States"})
        self.assertEqual(self.agent.sessions[0], ("uid-1", {"display": "cards", "location": "78701, United States"}))

    def test_session_with_coords_uses_geocoder(self):
        async def fake_city(lat, lng, key):
            return "Austin, Texas, United States"

        with mock.patch.object(geo, "city_for_coords", fake_city):
            resp = self.client.post("/api/session", json={"lat": 30.267153, "lng": -97.743057})
        self.assertEqual(resp.json()["location"], "Austin, Texas, United States")
        self.assertEqual(self.agent.sessions[0][1]["coords"], {"lat": 30.27, "lng": -97.74},
                         "only rounded coordinates reach the agent")

    def test_session_without_location(self):
        resp = self.client.post("/api/session", json={})
        self.assertEqual(resp.json()["location"], None)
        self.assertEqual(self.agent.sessions[0][1], {"display": "cards"})

    def test_bad_typed_location(self):
        resp = self.client.post("/api/session", json={"typed_location": "<script>"})
        self.assertEqual(resp.status_code, 400)

    def test_chat_streams_text_then_done(self):
        resp = self.client.post("/api/chat", json={"session_id": "sess-1", "message": "jackets"})
        self.assertEqual(resp.status_code, 200)
        self.assertIn('"type": "deals"', resp.text)
        self.assertLess(resp.text.index('"type": "deals"'), resp.text.index('"text": "Here are "'))
        self.assertIn('"text": "Here are "', resp.text)
        self.assertIn('"text": "two deals."', resp.text)
        self.assertTrue(resp.text.strip().endswith('data: {"type": "done"}'))

    def test_chat_cap_stops_the_user(self):
        with mock.patch.object(config, "DAILY_MESSAGE_CAP", 2):
            codes = [
                self.client.post("/api/chat", json={"session_id": "s", "message": "hi"}).status_code
                for _ in range(3)
            ]
        self.assertEqual(codes, [200, 200, 429])

    def test_chat_error_is_reported_in_stream(self):
        self.agent.fail = True
        resp = self.client.post("/api/chat", json={"session_id": "s", "message": "hi"})
        self.assertIn('"type": "error"', resp.text)
        self.assertNotIn("boom", resp.text)

    def test_message_too_long(self):
        resp = self.client.post("/api/chat", json={"session_id": "s", "message": "x" * 1001})
        self.assertEqual(resp.status_code, 422)


class GeoTests(unittest.TestCase):
    def test_rounding_is_about_one_km(self):
        self.assertEqual(geo.round_coords(30.267153, -97.743057), (30.27, -97.74))
        with self.assertRaises(geo.LocationError):
            geo.round_coords(91, 0)

    def test_city_from_geocode(self):
        self.assertEqual(geo.city_from_geocode(GEOCODE_AUSTIN), "Austin, Texas, United States")
        self.assertIsNone(geo.city_from_geocode({"status": "ZERO_RESULTS", "results": []}))
        with self.assertRaises(geo.LocationError):
            geo.city_from_geocode(GEOCODE_TORONTO)

    def test_no_key_means_no_lookup(self):
        geo._cache.clear()
        self.assertIsNone(asyncio.run(geo.city_for_coords(30.2672, -97.7431, "")))

    def test_typed_location(self):
        self.assertEqual(geo.clean_typed_location(" Austin,  TX "), "Austin, TX")
        with self.assertRaises(geo.LocationError):
            geo.clean_typed_location("x")


class SmallPieces(unittest.TestCase):
    def test_usage_doc_id(self):
        now = datetime(2026, 11, 15, 23, 59, tzinfo=timezone.utc)
        self.assertEqual(usage_doc_id("uid-1", now), "uid-1_2026-11-15")

    def test_text_from_event(self):
        text = {"content": {"role": "model", "parts": [{"text": "Hello"}]}}
        call = {"content": {"role": "model", "parts": [{"function_call": {"name": "find_deals"}}]}}
        result = {"content": {"role": "user", "parts": [{"function_response": {}}]}}
        flat = {"role": "model", "parts": [{"text": "Hi"}]}
        self.assertEqual(text_from_event(text), "Hello")
        self.assertEqual(text_from_event(call), "")
        self.assertEqual(text_from_event(result), "")
        self.assertEqual(text_from_event(flat), "Hi")


if __name__ == "__main__":
    unittest.main()

