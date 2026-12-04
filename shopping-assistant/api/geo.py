"""Location handling: round coordinates, then turn them into a city for deal search.

Coordinates are rounded to 2 decimal places (about 1 km) before anything else
sees them, including the Geocoding API.
Reference: https://developers.google.com/maps/documentation/geocoding/requests-reverse-geocoding
"""

from __future__ import annotations

import re

import httpx

GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
_CACHE_MAX = 2000
_cache: dict[tuple[float, float], str | None] = {}

_TYPED_LOCATION_RE = re.compile(r"^[A-Za-z0-9 .,'\-]{2,80}$")


class LocationError(Exception):
    """A location that cannot be used; the message is safe to show the shopper."""


def round_coords(lat: float, lng: float) -> tuple[float, float]:
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        raise LocationError("That location is not valid.")
    return round(lat, 2), round(lng, 2)


def clean_typed_location(text: str) -> str:
    """Validates a ZIP code or city the shopper typed."""
    text = " ".join((text or "").split())
    if not _TYPED_LOCATION_RE.match(text):
        raise LocationError("Enter a US ZIP code or a city and state.")
    if re.fullmatch(r"\d{5}", text):
        return f"{text}, United States"
    return text


def city_from_geocode(payload: dict) -> str | None:
    """Picks "City, State, United States" out of a reverse-geocoding response."""
    if payload.get("status") != "OK":
        return None
    for result in payload.get("results") or []:
        parts: dict[str, str] = {}
        for comp in result.get("address_components") or []:
            for t in comp.get("types") or []:
                parts.setdefault(t, comp.get("long_name", ""))
                if t == "country":
                    parts["country_code"] = comp.get("short_name", "")
        city = parts.get("locality") or parts.get("sublocality") or parts.get("postal_town")
        state = parts.get("administrative_area_level_1")
        if city and state:
            if parts.get("country_code") != "US":
                raise LocationError("This service covers the United States only.")
            return f"{city}, {state}, United States"
    return None


async def city_for_coords(lat: float, lng: float, api_key: str) -> str | None:
    """Returns the city for a position, or None if it cannot be worked out."""
    cell = round_coords(lat, lng)
    if cell in _cache:
        return _cache[cell]
    if not api_key:
        return None
    params = {
        "latlng": f"{cell[0]},{cell[1]}",
        "result_type": "locality|postal_code",
        "language": "en",
        "key": api_key,
    }
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(GEOCODE_URL, params=params)
            resp.raise_for_status()
            city = city_from_geocode(resp.json())
    except httpx.HTTPError:
        return None
    if len(_cache) >= _CACHE_MAX:
        _cache.clear()
    _cache[cell] = city
    return city
