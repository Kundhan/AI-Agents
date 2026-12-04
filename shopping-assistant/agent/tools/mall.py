"""Mall mode: compare deals across the stores inside one mall.

Flow:
  1. find_mall: spot the mall from the shopper's rounded location, or look it up
     by the name they give (Google Places). The agent confirms it with them.
  2. web_search: the mall's store directory.
  3. set_mall: save the mall and its stores for this visit.
  4. find_deals(in_mall_only=True): nearby results from those stores, each store
     checked against Places for a branch inside the mall, with phone and hours.

If Places is unavailable (no key, quota or billing errors, daily budget used),
find_mall says so and the agent asks the shopper for the mall's name and city;
find_deals then skips the branch check. That is the original route.

The mall is kept in unprefixed session state, so it lasts for this visit only.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Optional

from google.adk.tools.tool_context import ToolContext

from . import places

MALL_STATE_KEY = "mall"
CANDIDATES_STATE_KEY = "mall_candidates"
COORDS_STATE_KEY = "coords"
LOCATION_STATE_KEY = "location"
MAX_STORES = 300
MAX_NAME_CHARS = 80

_DROP_TOKENS = {"the", "com", "store", "stores", "inc", "co"}

FALLBACK_MESSAGE = (
    "Mall lookup is unavailable right now. Ask the shopper for the mall's name "
    "and city, then continue with web_search and set_mall."
)


def normalize_store(name: str) -> str:
    """Normalizes a store name so "Macy's", "Macys.com" and "MACY'S" match."""
    text = (name or "").lower().replace("&", " and ")
    text = re.sub(r"['’]", "", text)
    tokens = re.sub(r"[^a-z0-9]+", " ", text).split()
    tokens = [t for t in tokens if t not in _DROP_TOKENS]
    return " ".join(tokens)


def filter_to_mall(deals: list[dict], store_names: list[str]) -> list[dict]:
    """Keeps deals that are tagged as nearby and sold by a store in the mall."""
    wanted = {normalize_store(s) for s in store_names if normalize_store(s)}
    kept = []
    for deal in deals:
        if not deal.get("nearby"):
            continue
        if normalize_store(deal.get("store") or "") in wanted:
            kept.append(deal)
    return kept


def _city_from_address(address: str | None) -> str | None:
    """"2901 S Capital of Texas Hwy, Austin, TX 78746, USA" -> "Austin, TX"."""
    parts = [p.strip() for p in (address or "").split(",")]
    if len(parts) >= 3:
        state = parts[-2].split()[0] if parts[-2] else ""
        return f"{parts[-3]}, {state}".strip(", ")
    return None


async def find_mall(tool_context: ToolContext, mall_name: Optional[str] = None) -> dict:
    """Finds the shopping mall the shopper is at.

    With no mall_name, it checks for malls within about 1.5 km of the shopper's
    current location. With a mall_name, it looks the mall up by name. Always
    confirm the mall with the shopper before calling set_mall.

    Args:
        mall_name: The mall's name if the shopper gave one, e.g. "Barton Creek".

    Returns:
        Up to five candidate malls with place_id, name, address and distance.
    """
    coords = tool_context.state.get(COORDS_STATE_KEY) or {}
    lat, lng = coords.get("lat"), coords.get("lng")

    if mall_name:
        malls = await places.malls_by_name(
            mall_name, near=tool_context.state.get(LOCATION_STATE_KEY), lat=lat, lng=lng
        )
    elif lat is not None and lng is not None:
        malls = await places.malls_near(lat, lng)
    else:
        return {
            "status": "error",
            "message": "The shopper's location is not known. Ask which mall they are at.",
        }

    if malls is None:
        return {"status": "unavailable", "message": FALLBACK_MESSAGE}
    tool_context.state[CANDIDATES_STATE_KEY] = malls
    if not malls:
        return {
            "status": "success",
            "malls": [],
            "message": "No mall found. Ask the shopper which mall they are at.",
        }
    return {"status": "success", "malls": malls}


def set_mall(
    mall_name: str,
    city: str,
    store_names: list[str],
    tool_context: ToolContext,
    place_id: Optional[str] = None,
) -> dict:
    """Records the mall the shopper is at and the stores inside it.

    Call this after the shopper confirms the mall and you have looked up its
    store directory with web_search. Include only clothing, shoe and
    department stores.

    Args:
        mall_name: The mall's name, for example "Barton Creek Square".
        city: The mall's city and state, for example "Austin, Texas".
        store_names: Store names from the mall's directory, as written there.
        place_id: The place_id from find_mall, if the mall came from there.
            This lets find_deals check each store's branch inside the mall.

    Returns:
        The saved mall, or an error.
    """
    mall_name = " ".join((mall_name or "").split())[:MAX_NAME_CHARS]
    city = " ".join((city or "").split())[:MAX_NAME_CHARS]
    if not mall_name:
        return {"status": "error", "message": "mall_name is required."}

    candidate = None
    if place_id:
        candidate = next(
            (m for m in tool_context.state.get(CANDIDATES_STATE_KEY) or []
             if m.get("place_id") == place_id),
            None,
        )
        if candidate is None:
            return {"status": "error", "message": "Unknown place_id. Call find_mall first."}
        city = city or _city_from_address(candidate.get("address")) or ""
    if not city:
        return {"status": "error", "message": "city is required."}

    stores, seen = [], set()
    for name in store_names or []:
        name = " ".join(str(name).split())[:MAX_NAME_CHARS]
        key = normalize_store(name)
        if key and key not in seen:
            seen.add(key)
            stores.append(name)
    if not stores:
        return {"status": "error", "message": "store_names must list at least one store."}
    stores = stores[:MAX_STORES]

    mall = {
        "name": mall_name,
        "city": city,
        "stores": stores,
        "place_id": candidate.get("place_id") if candidate else None,
        "address": candidate.get("address") if candidate else None,
        "lat": candidate.get("lat") if candidate else None,
        "lng": candidate.get("lng") if candidate else None,
        "set_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    tool_context.state[MALL_STATE_KEY] = mall
    return {
        "status": "success",
        "mall": mall_name,
        "city": city,
        "store_count": len(stores),
        "branch_check": mall["lat"] is not None,
    }


def clear_mall(tool_context: ToolContext) -> dict:
    """Turns mall mode off, for when the shopper leaves the mall."""
    tool_context.state[MALL_STATE_KEY] = None
    return {"status": "success"}
