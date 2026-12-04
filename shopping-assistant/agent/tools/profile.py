"""Shopper profile: exact sizes and preferences in `user:` state.

Sizes must be exact, so they live in state, not in free-text memory. Memory
(Memory Bank in the cloud, SQLite locally) adds softer context from past chats.
The profile is injected into the agent instruction as {user:profile?}.
"""

from __future__ import annotations

from typing import Optional

from google.adk.tools.tool_context import ToolContext

PROFILE_KEY = "user:profile"
MAX_ENTRIES = 30
MAX_TEXT = 80


def _clean(text: Optional[str]) -> Optional[str]:
    if text is None:
        return None
    text = " ".join(str(text).split())[:MAX_TEXT]
    return text or None


def save_profile(
    tool_context: ToolContext,
    shops_for: Optional[str] = None,
    brand_sizes: Optional[dict[str, str]] = None,
    measurements: Optional[dict[str, str]] = None,
    fit_preference: Optional[str] = None,
    favorite_brands: Optional[list[str]] = None,
    budget: Optional[dict[str, str]] = None,
) -> dict:
    """Saves the shopper's sizes and preferences. Only call this after reading
    the details back to the shopper and getting their confirmation.

    Fields you pass are merged into the saved profile; fields you leave out are
    kept as they were.

    Args:
        shops_for: Who they shop for, e.g. "men's" or "women's".
        brand_sizes: Size worn in each brand, e.g. {"Levi's 511": "32x32",
            "J.Crew shirts": "M slim"}.
        measurements: Body measurements, e.g. {"chest": "40 in",
            "waist": "32 in", "inseam": "32 in", "height": "5 ft 11"}.
        fit_preference: e.g. "slim", "regular", "relaxed".
        favorite_brands: Brands they like.
        budget: Budget per category, e.g. {"jackets": "under $200"}.

    Returns:
        The saved profile.
    """
    profile = dict(tool_context.state.get(PROFILE_KEY) or {})

    def merge_map(key: str, value: Optional[dict]):
        if not value:
            return
        current = dict(profile.get(key) or {})
        for k, v in value.items():
            k, v = _clean(k), _clean(v)
            if k and v:
                current[k] = v
        profile[key] = dict(list(current.items())[-MAX_ENTRIES:])

    if shops_for:
        profile["shops_for"] = _clean(shops_for)
    if fit_preference:
        profile["fit_preference"] = _clean(fit_preference)
    merge_map("brand_sizes", brand_sizes)
    merge_map("measurements", measurements)
    merge_map("budget", budget)
    if favorite_brands:
        brands = list(dict.fromkeys(
            [*(profile.get("favorite_brands") or []), *filter(None, map(_clean, favorite_brands))]
        ))
        profile["favorite_brands"] = brands[-MAX_ENTRIES:]

    tool_context.state[PROFILE_KEY] = profile
    return {"status": "success", "profile": profile}


def forget_profile_item(
    tool_context: ToolContext,
    field: str,
    key: Optional[str] = None,
) -> dict:
    """Removes part of the profile when the shopper asks.

    Args:
        field: One of shops_for, brand_sizes, measurements, fit_preference,
            favorite_brands, budget.
        key: For brand_sizes, measurements or budget, the entry to remove
            (e.g. "Levi's 511"). For favorite_brands, the brand. Leave empty
            to clear the whole field.
    """
    profile = dict(tool_context.state.get(PROFILE_KEY) or {})
    if field not in profile:
        return {"status": "error", "message": f"Nothing saved under {field}."}
    if key is None:
        profile.pop(field)
    elif isinstance(profile[field], dict):
        if key not in profile[field]:
            return {"status": "error", "message": f"No {field} entry named {key}."}
        profile[field] = {k: v for k, v in profile[field].items() if k != key}
    elif isinstance(profile[field], list):
        profile[field] = [b for b in profile[field] if b != key]
    else:
        profile.pop(field)
    tool_context.state[PROFILE_KEY] = profile
    return {"status": "success", "profile": profile}
