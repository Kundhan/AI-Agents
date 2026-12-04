"""Deal ranking: wishlist matches, then favorite brands, then discount and distance.

Commission and which store pays are never ranking inputs.
"""

from __future__ import annotations


def _contains(haystack: str, needle: str | None) -> bool:
    return bool(needle) and needle.strip().lower() in haystack


def matches_wishlist_item(deal: dict, item: dict) -> bool:
    """True if the deal fits a wishlist entry (type, and brand/color/price if set)."""
    title = (deal.get("title") or "").lower()
    item_type = (item.get("item_type") or "").lower().split()
    if not item_type or not all(word in title for word in item_type):
        return False
    if item.get("brand") and not _contains(title, item["brand"]):
        return False
    if item.get("color") and not _contains(title, item["color"]):
        return False
    max_price = item.get("max_price")
    price = deal.get("price")
    if max_price is not None and (price is None or price > max_price):
        return False
    return True


def rank_deals(
    deals: list[dict],
    wishlist: list[dict] | None = None,
    favorite_brands: list[str] | None = None,
) -> list[dict]:
    """Return deals sorted best first, each annotated with why it ranked."""
    active = [w for w in (wishlist or []) if w.get("status", "active") == "active"]
    brands = [b.strip().lower() for b in (favorite_brands or []) if b and b.strip()]

    ranked = []
    for deal in deals:
        deal = dict(deal)
        title = (deal.get("title") or "").lower()
        match = next((w for w in active if matches_wishlist_item(deal, w)), None)
        deal["wishlist_match"] = match["id"] if match else None
        deal["favorite_brand"] = any(b in title for b in brands)
        ranked.append(deal)

    def sort_key(d: dict):
        distance = d.get("distance_miles")
        return (
            0 if d["wishlist_match"] else 1,
            0 if d["favorite_brand"] else 1,
            -(d.get("discount_percent") or 0),
            distance if distance is not None else float("inf"),
        )

    ranked.sort(key=sort_key)
    return ranked
