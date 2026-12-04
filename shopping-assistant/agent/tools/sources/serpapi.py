"""SerpApi DealSource: Google Shopping search and Google Immersive Product offers.

References:
  https://serpapi.com/google-shopping-api
  https://serpapi.com/google-immersive-product-api
Response shapes: tests/fixtures/*_sample.json (anonymized from real responses).
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import quote

import httpx

from . import OffersResult, SearchResult, SourceError

SERPAPI_URL = "https://serpapi.com/search"
MIN_NEARBY_BEFORE_SECOND_SEARCH = 3

_NEARBY_RE = re.compile(r"nearby(?:,\s*([\d.]+)\s*mi)?", re.IGNORECASE)

# Marketplaces where a listing may be used or resale; the response does not say.
RESALE_MARKETPLACES = {"ebay", "poshmark", "mercari", "thredup", "depop", "grailed",
                       "therealreal", "vestiaire collective", "tradesy", "facebook marketplace"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean_link(link: str | None) -> str | None:
    """Keeps only http(s) links and percent-encodes raw spaces and similar."""
    if not link or not link.startswith(("https://", "http://")):
        return None
    return quote(link, safe=":/?&=%#,;|+@!$()*~-._")


def resale_possible(store: str | None) -> bool:
    return (store or "").strip().lower() in RESALE_MARKETPLACES


def _parse_distance(extensions: list) -> tuple[bool, float | None]:
    """Reads a tag such as "Nearby, 3 mi" from a result's extensions."""
    for ext in extensions or []:
        m = _NEARBY_RE.search(str(ext))
        if m:
            return True, float(m.group(1)) if m.group(1) else None
    return False, None


def _all_results(raw: dict) -> list[dict]:
    """Main results plus grouped ones (e.g. "In stores nearby"), deduplicated.

    Seen live: grouped results include nearby items missing from the main list.
    """
    seen, out = set(), []
    groups = [raw.get("shopping_results") or []]
    groups += [g.get("shopping_results") or [] for g in raw.get("categorized_shopping_results") or []]
    for group in groups:
        for r in group:
            key = r.get("product_id") or (r.get("title"), r.get("source"), r.get("extracted_price"))
            if key in seen:
                continue
            seen.add(key)
            out.append(r)
    return out


def normalize_results(raw: dict, fetched_at: str) -> list[dict]:
    """Turns a Google Shopping response into Deal dicts."""
    deals = []
    for r in _all_results(raw):
        price = r.get("extracted_price")
        link = clean_link(r.get("product_link") or r.get("link"))
        if price is None or not link or not r.get("title"):
            continue  # a deal without a price or a source link is never shown
        old_price = r.get("extracted_old_price")
        discount = None
        if old_price and old_price > price:
            discount = round((old_price - price) / old_price * 100)
        nearby, distance = _parse_distance(r.get("extensions"))
        deals.append({
            "title": r["title"],
            "store": r.get("source"),
            "price": price,
            "price_text": r.get("price"),
            "previous_price": old_price,
            "discount_percent": discount,
            "tag": r.get("tag"),
            "nearby": nearby,
            "distance_miles": distance,
            "product_id": r.get("product_id"),
            # Fetches every store's offer for this product (card tap, deal check).
            "offers_token": r.get("immersive_product_page_token"),
            # Google Shopping product page, not the retailer's own page.
            "link": link,
            "link_kind": "google_shopping" if "google.com/" in link else "store",
            # No image: Google Shopping thumbnails are licensed content and are
            # not republished. Images come later from licensed feeds (affiliate).
            "delivery": r.get("delivery"),
            "fetched_at": fetched_at,
            "source": "serpapi",
        })
    return deals


def nearby_token(raw: dict) -> str | None:
    """Finds the "Nearby" filter token in a response's filter options."""
    for f in raw.get("filters") or []:
        for opt in f.get("options") or []:
            if "nearby" in str(opt.get("text", "")).lower() and opt.get("shoprs"):
                return opt["shoprs"]
    return None


def normalize_offers(raw: dict, fetched_at: str) -> OffersResult:
    """Turns a Google Immersive Product response into an OffersResult.

    Keep in step with api/offers.py; tests/test_deal_check.py checks they agree.
    """
    product = raw.get("product_results") or {}
    stores = []
    for s in product.get("stores") or []:
        link = clean_link(s.get("link"))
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
            "resale_possible": resale_possible(s["name"]),
        })
    stores.sort(key=lambda s: (s["total"] if s["total"] is not None else s["price"]))
    about = product.get("about_the_product") or {}
    return {
        "title": product.get("title"),
        "brand": product.get("brand"),
        "description": (about.get("description") or "")[:800] or None,
        "stores": stores,
        "fetched_at": fetched_at,
    }


async def _get(params: dict) -> dict:
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(SERPAPI_URL, params=params)
        resp.raise_for_status()
        return resp.json()


class SerpApiSource:
    name = "serpapi"

    def _key(self) -> str:
        key = os.getenv("SERPAPI_API_KEY", "")
        if not key:
            raise SourceError("Deal search is not configured (no search API key).")
        return key

    async def _call(self, params: dict) -> dict:
        try:
            raw = await _get(params)
        except httpx.HTTPError as exc:
            raise SourceError(f"Deal search failed: {type(exc).__name__}.")
        if raw.get("error"):
            raise SourceError(f"Deal search failed: {raw['error']}")
        return raw

    async def search(
        self,
        query: str,
        location: str = "",
        max_price: Optional[float] = None,
        on_sale_only: bool = True,
        nearby_only: bool = False,
    ) -> SearchResult:
        params = {"engine": "google_shopping", "q": query, "gl": "us", "hl": "en",
                  "api_key": self._key()}
        if location:
            params["location"] = location
        if max_price is not None:
            params["max_price"] = max_price
        if on_sale_only:
            params["on_sale"] = "true"

        raw = await self._call(params)
        nearby_applied = False
        if nearby_only:
            # The first response often carries an "In stores nearby" group;
            # spend a second search only when it has too few.
            first_nearby = sum(1 for d in normalize_results(raw, "") if d["nearby"])
            token = nearby_token(raw)
            if first_nearby < MIN_NEARBY_BEFORE_SECOND_SEARCH and token:
                raw = await self._call({**params, "shoprs": token})
                nearby_applied = True

        fetched_at = _now()
        deals = normalize_results(raw, fetched_at)
        if nearby_only and not nearby_applied:
            deals = [d for d in deals if d["nearby"]]
        return {"deals": deals, "fetched_at": fetched_at, "nearby_filter_applied": nearby_applied}

    async def offers(self, offers_token: str) -> OffersResult:
        params = {"engine": "google_immersive_product", "page_token": offers_token,
                  "more_stores": "true", "api_key": self._key()}
        raw = await self._call(params)
        return normalize_offers(raw, _now())
