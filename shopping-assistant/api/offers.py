"""Store offers for one product, fetched when the shopper taps a deal card.

Uses SerpApi's Google Immersive Product engine with the product's page token
(from find_deals). Returns each store's direct link and price, so the shopper
lands on the retailer's own page and sees every store's price for that product.
Reference: https://serpapi.com/google-immersive-product-api
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from urllib.parse import quote

import httpx

SERPAPI_URL = "https://serpapi.com/search"
CACHE_TTL_SECONDS = 6 * 60 * 60
_CACHE_MAX = 1000
_cache: dict[str, tuple[float, dict]] = {}

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-=]{20,4000}$")


class OffersError(Exception):
    """A failure whose message is safe to show the shopper."""


def valid_token(token: str) -> bool:
    return bool(_TOKEN_RE.match(token or ""))


def _clean_link(link: str | None) -> str | None:
    if not link or not link.startswith(("https://", "http://")):
        return None
    return quote(link, safe=":/?&=%#,;|+@!$()*~-._")


def normalize_offers(raw: dict, fetched_at: str) -> dict:
    product = raw.get("product_results") or {}
    stores = []
    for s in product.get("stores") or []:
        link = _clean_link(s.get("link"))
        price = s.get("extracted_price")
        if not link or price is None or not s.get("name"):
            continue  # never show a store without a price and a link
        stores.append({
            "store": s["name"],
            "link": link,
            "price": price,
            "price_text": s.get("price"),
            "previous_price": s.get("extracted_original_price"),
            "shipping": s.get("shipping"),
            "total": s.get("extracted_total"),
            "total_text": s.get("total"),
            "details": [str(d) for d in (s.get("details_and_offers") or [])][:4],
            "tag": s.get("tag"),
        })
    stores.sort(key=lambda s: (s["total"] if s["total"] is not None else s["price"]))
    return {
        "title": product.get("title"),
        "brand": product.get("brand"),
        "price_range": product.get("price_range"),
        "stores": stores,
        "fetched_at": fetched_at,
    }


async def fetch_offers(token: str, api_key: str) -> dict:
    if not valid_token(token):
        raise OffersError("That product link is not valid.")
    if not api_key:
        raise OffersError("Store links are not available right now.")

    hit = _cache.get(token)
    if hit and time.monotonic() - hit[0] <= CACHE_TTL_SECONDS:
        return hit[1]

    params = {
        "engine": "google_immersive_product",
        "page_token": token,
        "more_stores": "true",
        "api_key": api_key,
    }
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(SERPAPI_URL, params=params)
            resp.raise_for_status()
            raw = resp.json()
    except (httpx.HTTPError, ValueError):
        raise OffersError("Couldn't load store links. Try again.")
    if raw.get("error"):
        raise OffersError("Couldn't load store links. Try again.")

    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    result = normalize_offers(raw, fetched_at)
    if len(_cache) >= _CACHE_MAX:
        _cache.clear()
    _cache[token] = (time.monotonic(), result)
    return result
