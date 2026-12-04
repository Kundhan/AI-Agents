"""Link check tests with a mock transport (no network)."""

import asyncio
import unittest

import httpx

import _offline  # noqa: F401
from agent.tools import linkcheck

STATUS_BY_PATH = {"/ok": 200, "/gone": 404, "/removed": 410, "/blocked": 403,
                  "/busy": 429, "/nohead": 405, "/err": 500}


def handler(request: httpx.Request) -> httpx.Response:
    if request.url.host == "down.example":
        raise httpx.ConnectError("no such host", request=request)
    if request.url.host == "slow.example":
        raise httpx.ReadTimeout("slow", request=request)
    status = STATUS_BY_PATH.get(request.url.path, 200)
    if status == 405 and request.method == "GET":
        status = 200
    return httpx.Response(status)


def check(url):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await linkcheck.network_check_link(url, client)
    return asyncio.run(run())


class LinkCheckTests(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(check("https://shop.example/ok"), "ok")

    def test_dead(self):
        self.assertEqual(check("https://shop.example/gone"), "dead")
        self.assertEqual(check("https://shop.example/removed"), "dead")
        self.assertEqual(check("https://down.example/x"), "dead")

    def test_blocked_or_flaky_is_unknown_not_dead(self):
        for path in ("/blocked", "/busy", "/err"):
            self.assertEqual(check(f"https://shop.example{path}"), "unknown", path)
        self.assertEqual(check("https://slow.example/x"), "unknown")

    def test_head_not_allowed_falls_back_to_get(self):
        self.assertEqual(check("https://shop.example/nohead"), "ok")

    def test_malformed(self):
        for bad in ("", "ftp://x.example/a", "https://", "https://a.example/with space"):
            self.assertFalse(linkcheck.well_formed(bad), bad)

    def test_google_shopping_links_need_no_network(self):
        url = "https://www.google.com/search?ibp=oshop&q=men%27s%20jacket&prds=catalogid:1"
        self.assertEqual(asyncio.run(linkcheck.check_links([url])), {url: "ok"})

    def test_drop_dead(self):
        items = [{"link": "https://a.example/ok"}, {"link": "not a url"}, {"link": None}]
        kept = asyncio.run(linkcheck.drop_dead(items))
        self.assertEqual([i["link"] for i in kept], ["https://a.example/ok"])
        self.assertEqual(kept[0]["link_status"], "ok")


if __name__ == "__main__":
    unittest.main()
