"""find_deals: clothing deals from the configured DealSource (SerpApi today).

This module owns caching, ranking, mall filtering, branch checks, the link
check and deal references. Provider details live in agent/tools/sources/.
"""

from __future__ import annotations

import time
from typing import Optional

from google.adk.tools.tool_context import ToolContext

from . import linkcheck, places
from .mall import COORDS_STATE_KEY, MALL_STATE_KEY, filter_to_mall
from .ranking import rank_deals
from .sources import DealSource, SourceError, default_source
from .sources.serpapi import normalize_results  # noqa: F401  (re-exported for tests)
from .wishlist import WISHLIST_KEY

CACHE_TTL_SECONDS = 6 * 60 * 60
CACHE_MAX_ENTRIES = 500
MAX_RESULTS_RETURNED = 8
LOCATION_STATE_KEY = "location"
DEAL_REFS_KEY = "deal_refs"
DEAL_SEQ_KEY = "deal_seq"
MAX_DEAL_REFS = 40
NEARBY_STORE_RADIUS_M = 40000.0   # nearest branch within ~25 miles of the shopper
MAX_NEARBY_STORE_LOOKUPS = 3
STOCK_NOTE = (
    "Online results do not show in-store stock or sizes. The cards give each "
    "store's phone and map link; suggest calling or asking a store associate to "
    "check their size, or tapping the card for the store's own page."
)

# key -> (stored_at_monotonic, payload). Lives in process memory only.
_cache: dict[tuple, tuple[float, dict]] = {}
_source: DealSource | None = None


def get_source() -> DealSource:
    global _source
    if _source is None:
        _source = default_source()
    return _source


def _cache_get(key: tuple) -> dict | None:
    hit = _cache.get(key)
    if not hit:
        return None
    stored_at, payload = hit
    if time.monotonic() - stored_at > CACHE_TTL_SECONDS:
        _cache.pop(key, None)
        return None
    return payload


def _cache_put(key: tuple, payload: dict) -> None:
    if len(_cache) >= CACHE_MAX_ENTRIES:
        oldest = min(_cache, key=lambda k: _cache[k][0])
        _cache.pop(oldest, None)
    _cache[key] = (time.monotonic(), payload)


def _assign_refs(shown: list[dict], tool_context: ToolContext) -> None:
    """Gives each shown deal a short ref (d1, d2, ...) and remembers it for this
    visit, so "is d3 a good deal?" can be checked without the model copying tokens."""
    seq = int(tool_context.state.get(DEAL_SEQ_KEY) or 0)
    refs = dict(tool_context.state.get(DEAL_REFS_KEY) or {})
    for deal in shown:
        seq += 1
        deal["ref"] = f"d{seq}"
        refs[deal["ref"]] = {
            k: deal.get(k)
            for k in ("title", "store", "price", "previous_price", "offers_token",
                      "link", "fetched_at", "nearby")
        }
    if len(refs) > MAX_DEAL_REFS:
        for old in sorted(refs, key=lambda r: int(r[1:]))[: len(refs) - MAX_DEAL_REFS]:
            refs.pop(old)
    tool_context.state[DEAL_REFS_KEY] = refs
    tool_context.state[DEAL_SEQ_KEY] = seq

    # Offers tokens are long (~2,000 characters each, about 65% of the result
    # measured 2026-11-21) and the model never needs them. They stay in session
    # state under the ref; check_deal and the API's /api/offers read them there.
    for deal in shown:
        deal["comparable"] = bool(deal.pop("offers_token", None))


async def search_cached(query: str, location: str, max_price: Optional[float],
                        on_sale_only: bool, nearby_only: bool) -> dict:
    """Runs a source search through the 6-hour cache. Raises SourceError."""
    key = (query.lower(), location.lower(), max_price, on_sale_only, nearby_only)
    cached = _cache_get(key)
    if cached is None:
        cached = await get_source().search(query, location, max_price, on_sale_only, nearby_only)
        _cache_put(key, cached)
    return cached


async def _pick_live(ranked: list[dict]) -> list[dict]:
    """Top deals with clearly dead links removed."""
    candidates = ranked[: MAX_RESULTS_RETURNED * 2]
    return (await linkcheck.drop_dead(candidates))[:MAX_RESULTS_RETURNED]


async def find_deals(
    query: str,
    tool_context: ToolContext,
    location: Optional[str] = None,
    max_price: Optional[float] = None,
    on_sale_only: bool = True,
    nearby_only: bool = False,
    favorite_brands: Optional[list[str]] = None,
    in_mall_only: bool = False,
) -> dict:
    """Finds current clothing deals from stores nearby and online.

    Put the brand and size in the query text, for example
    "men's Levi's 511 jeans 32x32".

    Args:
        query: What to search for, including brand and size when known.
        location: City and state, such as "Austin, Texas". Leave empty to use
            the shopper's current location.
        max_price: Highest price to include, in US dollars.
        on_sale_only: Only return items marked as on sale.
        nearby_only: Only return items sold in stores near the shopper. Set it
            only when the shopper asks for in-store options.
        favorite_brands: The shopper's favorite brands, used for ranking.
        in_mall_only: Only return nearby results from stores in the mall set
            with set_mall, sorted by price. Call set_mall first.

    Returns:
        A dict with status and a ranked list of deals. Each deal has a ref
        (such as "d3") for check_deal, and carries its price, store, link and
        the time it was fetched.
    """
    query = (query or "").strip()
    if not query:
        return {"status": "error", "message": "query is required."}

    mall = tool_context.state.get(MALL_STATE_KEY) if in_mall_only else None
    if in_mall_only:
        if not mall or not mall.get("stores"):
            return {
                "status": "error",
                "message": (
                    "No mall is set. Ask which mall the shopper is at, look up its "
                    "store directory with web_search, then call set_mall."
                ),
            }
        nearby_only = True
        location = mall.get("city") or location

    location = (location or tool_context.state.get(LOCATION_STATE_KEY) or "").strip()
    wishlist = tool_context.state.get(WISHLIST_KEY) or []

    try:
        cached = await search_cached(query, location, max_price, on_sale_only, nearby_only)
    except SourceError as exc:
        return {"status": "error", "message": str(exc)}

    if mall:
        in_mall = filter_to_mall(cached["deals"], mall["stores"])
        ranked = rank_deals(in_mall, wishlist, favorite_brands)
        # For a side-by-side comparison: wishlist matches first, then cheapest.
        ranked.sort(key=lambda d: (0 if d["wishlist_match"] else 1, d["price"]))
        shown = await _pick_live(ranked)
        checked = False
        if mall.get("lat") is not None and shown:
            checked = await _attach_store_info(
                shown, mall["lat"], mall["lng"], places.IN_MALL_RADIUS_M, in_mall=True
            )
        _assign_refs(shown, tool_context)
        result = {
            "status": "success",
            "query": query,
            "mall": mall["name"],
            "location": location or None,
            "fetched_at": cached["fetched_at"],
            "total_found": len(ranked),
            "deals": shown,
            "stores_with_results": sorted({d["store"] for d in ranked}),
            "branch_check": "done" if checked else "unavailable",
            "stock_note": STOCK_NOTE,
        }
        if not checked:
            result["branch_note"] = (
                "Store branches could not be checked. Results match store names in "
                "the mall directory; tell the shopper to confirm with the store."
            )
        if not ranked:
            result["note"] = (
                f"No nearby results came from stores in {mall['name']}. Say so, then "
                "offer nearby or online deals instead."
            )
        return result

    ranked = rank_deals(cached["deals"], wishlist, favorite_brands)
    shown = await _pick_live(ranked)
    coords = tool_context.state.get(COORDS_STATE_KEY) or {}
    nearby_shown = [d for d in shown if d.get("nearby")]
    if nearby_shown and coords.get("lat") is not None:
        await _attach_store_info(
            nearby_shown, coords["lat"], coords["lng"], NEARBY_STORE_RADIUS_M,
            in_mall=False, max_stores=MAX_NEARBY_STORE_LOOKUPS,
        )
    _assign_refs(shown, tool_context)
    result = {
        "status": "success",
        "query": query,
        "location": location or None,
        "fetched_at": cached["fetched_at"],
        "total_found": len(ranked),
        "deals": shown,
    }
    if nearby_shown:
        result["stock_note"] = STOCK_NOTE
    if nearby_only and not ranked:
        result["note"] = (
            "No nearby store results. Offer online deals instead and say so plainly."
        )
    return result


async def _attach_store_info(
    deals_to_check: list[dict],
    lat: float,
    lng: float,
    radius_m: float,
    in_mall: bool,
    max_stores: int = 8,
) -> bool:
    """Adds the store's branch, phone, hours and map link to each deal.

    Returns False if Places was unavailable, so the caller can fall back.
    """
    stores = list(dict.fromkeys(d["store"] for d in deals_to_check if d.get("store")))
    lookups = await places.lookup_stores(stores[:max_stores], lat, lng, radius_m)
    if stores and all(v is None for v in lookups.values()):
        return False
    for deal in deals_to_check:
        info = lookups.get(deal.get("store"))
        if info is None:
            deal["branch_confirmed"] = None
            continue
        deal["branch_confirmed"] = info.get("found", False)
        if info.get("found"):
            deal["store_info"] = {k: v for k, v in info.items() if k != "found"}
            if in_mall:
                deal["store_info"]["in_mall"] = True
    return True
