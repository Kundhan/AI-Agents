"""check_deal: "is this really a deal?"

The tool gathers price facts deterministically; the agent adds judgment
(material, timing, alternatives) and gives the verdict. See docs/DESIGN.md,
"Deal check".

Facts computed here:
  - every store selling the same product, sorted by total (price + shipping)
  - lowest new-item price, and how much cheaper it is than this listing
  - whether the "was" price matches what any store charges today
  - a price-only verdict: lowest_price, fair_price, cheaper_elsewhere, unknown
"""

from __future__ import annotations

import re
import time
from typing import Optional

from google.adk.tools.tool_context import ToolContext

from .deals import DEAL_REFS_KEY, LOCATION_STATE_KEY, get_source, search_cached
from .mall import normalize_store
from .sources import SourceError

CACHE_TTL_SECONDS = 6 * 60 * 60
FAIR_WITHIN = 0.05          # within 5% of the lowest new price counts as fair
MIN_SAVING_DOLLARS = 2.0
WAS_PRICE_GAP = 0.75        # nobody sells within 25% of the "was" price
MAX_STORES_RETURNED = 8
_offers_cache: dict[str, tuple[float, dict]] = {}


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (text or "").lower())) - {"men", "mens", "women", "womens", "s", "the", "and", "with"}


def title_similarity(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


async def _offers(token: str) -> dict:
    hit = _offers_cache.get(token)
    if hit and time.monotonic() - hit[0] <= CACHE_TTL_SECONDS:
        return hit[1]
    result = await get_source().offers(token)
    if len(_offers_cache) > 500:
        _offers_cache.clear()
    _offers_cache[token] = (time.monotonic(), result)
    return result


def analyze(listing: dict, offers: dict) -> dict:
    """Pure price analysis. `listing` has store, price, previous_price."""
    stores = offers.get("stores") or []
    total = lambda s: s["total"] if s.get("total") is not None else s["price"]  # noqa: E731
    new = [s for s in stores if not s.get("resale_possible")]
    resale = [s for s in stores if s.get("resale_possible")]

    listing_store = normalize_store(listing.get("store") or "")
    match = next((s for s in stores if normalize_store(s["store"]) == listing_store), None)
    listing_total = total(match) if match else listing.get("price")

    facts: dict = {
        "listing": {
            "store": listing.get("store"),
            "price": listing.get("price"),
            "total": listing_total,
            "previous_price": listing.get("previous_price"),
            "found_in_store_list": match is not None,
        },
        "stores_compared": len(stores),
        "new_store_count": len(new),
        "signals": [],
    }

    if not new or listing_total is None:
        facts["price_verdict"] = "unknown"
        facts["confidence"] = "low"
        facts["signals"].append("No other new-item offers found to compare against.")
        return facts

    lowest = min(new, key=total)
    lowest_total = total(lowest)
    facts["lowest_new"] = {"store": lowest["store"], "total": lowest_total, "link": lowest["link"]}
    facts["new_price_range"] = {"min": lowest_total, "max": max(total(s) for s in new)}

    saving = round(listing_total - lowest_total, 2)
    threshold = max(MIN_SAVING_DOLLARS, FAIR_WITHIN * lowest_total)
    if normalize_store(lowest["store"]) == listing_store or saving <= 0:
        facts["price_verdict"] = "lowest_price"
    elif saving <= threshold:
        facts["price_verdict"] = "fair_price"
        facts["saving_elsewhere"] = saving
    else:
        facts["price_verdict"] = "cheaper_elsewhere"
        facts["saving_elsewhere"] = saving
        facts["signals"].append(
            f"Same item is {saving:.2f} dollars less at {lowest['store']} (total incl. shipping)."
        )

    if resale:
        cheapest_resale = min(resale, key=total)
        if total(cheapest_resale) < lowest_total:
            facts["cheaper_resale"] = {"store": cheapest_resale["store"],
                                       "total": total(cheapest_resale),
                                       "link": cheapest_resale["link"]}
            facts["signals"].append(
                f"{cheapest_resale['store']} is cheaper but may be used or resale; check the listing's condition."
            )

    was = listing.get("previous_price")
    if was and len(new) >= 2:
        top_today = max(total(s) for s in new)
        if top_today <= was * WAS_PRICE_GAP:
            facts["was_price_check"] = "nobody_charges_it"
            facts["signals"].append(
                f"No store charges anywhere near the 'was' price ({was:.2f}) today; every new offer is "
                f"{lowest_total:.2f}-{top_today:.2f}. Treat the discount as the usual sale price, not a special deal."
            )
        else:
            facts["was_price_check"] = "plausible"

    facts["confidence"] = "high" if len(new) >= 3 else "medium" if len(new) == 2 else "low"
    return facts


async def check_deal(
    tool_context: ToolContext,
    deal_ref: Optional[str] = None,
    product_query: Optional[str] = None,
    listed_store: Optional[str] = None,
    listed_price: Optional[float] = None,
    listed_previous_price: Optional[float] = None,
) -> dict:
    """Checks whether a deal is really good: compares the same product across
    stores, checks the "was" price, and returns price facts for your verdict.

    Use deal_ref for a deal already shown (e.g. "d3"). For a product the
    shopper pasted or described, give product_query (brand and model, e.g.
    "HUGO BOSS slim-fit biker leather jacket") plus the listed store and price
    if known.

    Args:
        deal_ref: The ref of a deal from find_deals, such as "d3".
        product_query: Brand and model of the product, if there is no deal_ref.
        listed_store: Store of the listing the shopper is looking at.
        listed_price: Price on that listing, in US dollars.
        listed_previous_price: The listing's "was" price, if shown.

    Returns:
        Price facts: stores sorted by total, lowest new price, saving elsewhere,
        "was" price check, price_verdict, confidence, product description.
    """
    listing: dict
    token = None
    if deal_ref:
        ref = (tool_context.state.get(DEAL_REFS_KEY) or {}).get(deal_ref.strip().lower())
        if not ref:
            return {"status": "error",
                    "message": f"No deal {deal_ref} in this conversation. Run find_deals or describe the product."}
        listing = {"title": ref.get("title"), "store": ref.get("store"),
                   "price": ref.get("price"), "previous_price": ref.get("previous_price")}
        token = ref.get("offers_token")
    elif product_query and product_query.strip():
        location = (tool_context.state.get(LOCATION_STATE_KEY) or "").strip()
        try:
            found = await search_cached(product_query.strip(), location, None, False, False)
        except SourceError as exc:
            return {"status": "error", "message": str(exc)}
        scored = sorted(
            ((title_similarity(product_query, d["title"])
              + (0.15 if listed_store and normalize_store(d.get("store") or "") == normalize_store(listed_store) else 0), d)
             for d in found["deals"] if d.get("offers_token")),
            key=lambda x: x[0], reverse=True,
        )
        if not scored or scored[0][0] < 0.35:
            return {
                "status": "needs_choice",
                "message": "Could not match the product exactly. Ask the shopper which of these it is, or for the exact model name.",
                "candidates": [{"title": d["title"], "store": d["store"], "price": d["price"]}
                               for _, d in scored[:3]],
            }
        best = scored[0][1]
        token = best["offers_token"]
        listing = {"title": best["title"],
                   "store": listed_store or best["store"],
                   "price": listed_price if listed_price is not None else best["price"],
                   "previous_price": listed_previous_price if listed_previous_price is not None else best.get("previous_price")}
    else:
        return {"status": "error", "message": "Give a deal_ref or a product_query."}

    if not token:
        return {"status": "error", "message": "This deal cannot be compared across stores."}
    try:
        offers = await _offers(token)
    except SourceError as exc:
        return {"status": "error", "message": str(exc)}

    facts = analyze(listing, offers)
    return {
        "status": "success",
        "product": offers.get("title") or listing.get("title"),
        "brand": offers.get("brand"),
        "description": offers.get("description"),
        **facts,
        "stores": (offers.get("stores") or [])[:MAX_STORES_RETURNED],
        "fetched_at": offers.get("fetched_at"),
        "verdict_guide": (
            "Give one verdict: buy, fair price, wait, or skip, with reasons. Use only "
            "prices from this result. Judge material from the description using the "
            "material rules. Mention timing only if web_search shows a sale is coming."
        ),
    }
