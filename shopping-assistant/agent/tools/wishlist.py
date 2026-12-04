"""Wishlist tools. The wishlist is an exact list kept in `user:` session state."""

from __future__ import annotations

import uuid
from typing import Optional

from google.adk.tools.tool_context import ToolContext

WISHLIST_KEY = "user:wishlist"
MAX_ITEMS = 50


def _load(tool_context: ToolContext) -> list[dict]:
    return list(tool_context.state.get(WISHLIST_KEY) or [])


def _save(tool_context: ToolContext, items: list[dict]) -> None:
    # Assign a new list so the change is recorded in the event's state delta.
    tool_context.state[WISHLIST_KEY] = items


def add_wishlist_item(
    item_type: str,
    tool_context: ToolContext,
    brand: Optional[str] = None,
    color: Optional[str] = None,
    size: Optional[str] = None,
    max_price: Optional[float] = None,
) -> dict:
    """Saves an item the shopper wants to their wishlist.

    Args:
        item_type: What the item is, for example "blazer" or "running shoes".
        brand: Brand the shopper wants, if they named one.
        color: Color the shopper wants, if they named one.
        size: Size the shopper wants, if they named one.
        max_price: The most the shopper will pay, in US dollars.

    Returns:
        The saved item, or an error.
    """
    item_type = (item_type or "").strip()
    if not item_type:
        return {"status": "error", "message": "item_type is required."}
    if max_price is not None and max_price <= 0:
        return {"status": "error", "message": "max_price must be above zero."}

    items = _load(tool_context)
    if len(items) >= MAX_ITEMS:
        return {"status": "error", "message": f"The wishlist is full ({MAX_ITEMS} items)."}

    item = {
        "id": uuid.uuid4().hex[:8],
        "item_type": item_type,
        "brand": brand,
        "color": color,
        "size": size,
        "max_price": max_price,
        "status": "active",
    }
    _save(tool_context, items + [item])
    return {"status": "success", "item": item}


def list_wishlist(tool_context: ToolContext) -> dict:
    """Returns every item on the shopper's wishlist."""
    return {"status": "success", "items": _load(tool_context)}


def remove_wishlist_item(item_id: str, tool_context: ToolContext) -> dict:
    """Removes an item from the wishlist.

    Args:
        item_id: The id of the wishlist item, as returned by list_wishlist.
    """
    items = _load(tool_context)
    kept = [i for i in items if i.get("id") != item_id]
    if len(kept) == len(items):
        return {"status": "error", "message": f"No wishlist item with id {item_id}."}
    _save(tool_context, kept)
    return {"status": "success", "removed": item_id}


def mark_wishlist_item_bought(item_id: str, tool_context: ToolContext) -> dict:
    """Marks a wishlist item as bought so it no longer affects deal ranking.

    Args:
        item_id: The id of the wishlist item, as returned by list_wishlist.
    """
    items = _load(tool_context)
    if not any(i.get("id") == item_id for i in items):
        return {"status": "error", "message": f"No wishlist item with id {item_id}."}
    updated = [
        {**i, "status": "bought"} if i.get("id") == item_id else i for i in items
    ]
    _save(tool_context, updated)
    return {"status": "success", "item_id": item_id, "new_status": "bought"}
