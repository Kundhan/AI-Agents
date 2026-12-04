"""Google Places API (New) client: find malls and confirm store branches.

Docs:
  Nearby Search  https://developers.google.com/maps/documentation/places/web-service/nearby-search
  Text Search    https://developers.google.com/maps/documentation/places/web-service/text-search

Fallback: if the key is missing, a call fails, the daily budget is used up, or
Google reports quota or billing errors, functions return None and the agent
falls back to the original route (shopper names the mall, no branch check).
After a quota or billing error, Places is switched off for an hour.
"""

from __future__ import annotations

import asyncio
import math
import os
import re
import time
from datetime import datetime, timezone

import httpx

NEARBY_URL = "https://places.googleapis.com/v1/places:searchNearby"
TEXT_URL = "https://places.googleapis.com/v1/places:searchText"

MALL_SEARCH_RADIUS_M = 1500.0  # covers the ~1 km rounding of the shopper's position
IN_MALL_RADIUS_M = 700.0       # a store this close to the mall's centre counts as inside
CACHE_TTL_SECONDS = 24 * 60 * 60
BREAKER_SECONDS = 60 * 60

MALL_FIELDS = "places.id,places.displayName,places.formattedAddress,places.location"
STORE_FIELDS = ",".join([
    "places.id",
    "places.displayName",
    "places.formattedAddress",
    "places.location",
    "places.nationalPhoneNumber",
    "places.googleMapsUri",
    "places.websiteUri",
    "places.businessStatus",
    "places.currentOpeningHours",
])

_cache: dict[tuple, tuple[float, object]] = {}
_disabled_until = 0.0
_usage = {"day": "", "count": 0}


# ---------- helpers ----------

def distance_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in metres."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _norm(name: str) -> str:
    text = (name or "").lower().replace("&", " and ")
    text = re.sub(r"['’]", "", text)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def name_matches(store: str, display_name: str) -> bool:
    """True if a Places name is that store, e.g. "Macy's" vs "Macy's Barton Creek"."""
    s, d = _norm(store), _norm(display_name)
    return bool(s) and (d == s or d.startswith(s + " "))


def _api_key() -> str:
    return os.getenv("PLACES_API_KEY", "")


def available() -> bool:
    return bool(_api_key()) and time.monotonic() >= _disabled_until


def _take_budget() -> bool:
    budget = int(os.getenv("PLACES_DAILY_BUDGET", "0") or 0)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if _usage["day"] != today:
        _usage["day"], _usage["count"] = today, 0
    if budget and _usage["count"] >= budget:
        return False
    _usage["count"] += 1
    return True


def _cache_get(key: tuple):
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] <= CACHE_TTL_SECONDS:
        return hit[1]
    return None


def _cache_put(key: tuple, value) -> None:
    if len(_cache) > 2000:
        _cache.clear()
    _cache[key] = (time.monotonic(), value)


async def _post(url: str, body: dict, field_mask: str) -> dict | None:
    """Calls Places. Returns None on any failure; trips the breaker on quota/billing."""
    global _disabled_until
    if not available() or not _take_budget():
        return None
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": _api_key(),
        "X-Goog-FieldMask": field_mask,
    }
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(url, json=body, headers=headers)
    except httpx.HTTPError:
        return None
    if resp.status_code in (403, 429):
        _disabled_until = time.monotonic() + BREAKER_SECONDS
        return None
    if resp.status_code != 200:
        return None
    return resp.json()


def _circle(lat: float, lng: float, radius: float) -> dict:
    return {"circle": {"center": {"latitude": lat, "longitude": lng}, "radius": radius}}


# ---------- malls ----------

def _mall_from_place(p: dict, origin: tuple[float, float] | None) -> dict:
    loc = p.get("location") or {}
    mall = {
        "place_id": p.get("id"),
        "name": (p.get("displayName") or {}).get("text"),
        "address": p.get("formattedAddress"),
        "lat": loc.get("latitude"),
        "lng": loc.get("longitude"),
    }
    if origin and mall["lat"] is not None:
        mall["distance_m"] = round(distance_m(origin[0], origin[1], mall["lat"], mall["lng"]))
    return mall


async def malls_near(lat: float, lng: float) -> list[dict] | None:
    """Shopping malls within about 1.5 km, nearest first. None means unavailable."""
    key = ("malls_near", round(lat, 2), round(lng, 2))
    cached = _cache_get(key)
    if cached is not None:
        return cached
    body = {
        "includedTypes": ["shopping_mall"],
        "maxResultCount": 5,
        "rankPreference": "DISTANCE",
        "locationRestriction": _circle(lat, lng, MALL_SEARCH_RADIUS_M),
    }
    data = await _post(NEARBY_URL, body, MALL_FIELDS)
    if data is None:
        return None
    malls = [_mall_from_place(p, (lat, lng)) for p in data.get("places") or []]
    _cache_put(key, malls)
    return malls


async def malls_by_name(name: str, near: str | None = None,
                        lat: float | None = None, lng: float | None = None) -> list[dict] | None:
    """Malls matching a name, such as "Barton Creek". None means unavailable."""
    query = f"{name} {near}".strip() if near else name
    key = ("malls_by_name", _norm(query), lat and round(lat, 2), lng and round(lng, 2))
    cached = _cache_get(key)
    if cached is not None:
        return cached
    body = {"textQuery": query, "pageSize": 5, "includedType": "shopping_mall"}
    if lat is not None and lng is not None:
        body["locationBias"] = _circle(lat, lng, 50000.0)
    data = await _post(TEXT_URL, body, MALL_FIELDS)
    if data is None:
        return None
    origin = (lat, lng) if lat is not None and lng is not None else None
    malls = [_mall_from_place(p, origin) for p in data.get("places") or []]
    _cache_put(key, malls)
    return malls


# ---------- stores ----------

def _store_info(p: dict, center: tuple[float, float]) -> dict:
    loc = p.get("location") or {}
    hours = p.get("currentOpeningHours") or {}
    info = {
        "name": (p.get("displayName") or {}).get("text"),
        "address": p.get("formattedAddress"),
        "phone": p.get("nationalPhoneNumber"),
        "maps_link": p.get("googleMapsUri"),
        "website": p.get("websiteUri"),
        "open_now": hours.get("openNow"),
        "hours": hours.get("weekdayDescriptions"),
        "business_status": p.get("businessStatus"),
    }
    if loc.get("latitude") is not None:
        info["distance_m"] = round(distance_m(center[0], center[1], loc["latitude"], loc["longitude"]))
    return info


async def lookup_store(store: str, lat: float, lng: float,
                       radius_m: float = IN_MALL_RADIUS_M) -> dict | None:
    """Finds the branch of `store` nearest a point, with phone, hours and map link.

    Returns {"found": False} if no branch of that store is near, or None if
    Places is unavailable (the caller falls back).
    """
    key = ("store", _norm(store), round(lat, 3), round(lng, 3), radius_m)
    cached = _cache_get(key)
    if cached is not None:
        return cached
    body = {
        "textQuery": store,
        "pageSize": 5,
        "locationBias": _circle(lat, lng, max(radius_m, 500.0)),
    }
    data = await _post(TEXT_URL, body, STORE_FIELDS)
    if data is None:
        return None

    best = None
    for p in data.get("places") or []:
        if not name_matches(store, (p.get("displayName") or {}).get("text", "")):
            continue
        if p.get("businessStatus") not in (None, "OPERATIONAL"):
            continue
        info = _store_info(p, (lat, lng))
        if info.get("distance_m") is not None and info["distance_m"] <= radius_m:
            if best is None or info["distance_m"] < best["distance_m"]:
                best = info
    result = {"found": True, **best} if best else {"found": False}
    _cache_put(key, result)
    return result


async def lookup_stores(stores: list[str], lat: float, lng: float,
                        radius_m: float = IN_MALL_RADIUS_M) -> dict[str, dict | None]:
    """lookup_store for several stores at once."""
    unique = list(dict.fromkeys(s for s in stores if s))
    results = await asyncio.gather(*(lookup_store(s, lat, lng, radius_m) for s in unique))
    return dict(zip(unique, results))
