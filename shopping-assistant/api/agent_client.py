"""Thin wrapper around the agent deployed on Agent Engine.

Reference: https://adk.dev/deploy/agent-runtime/test/
"""

from __future__ import annotations

from typing import AsyncIterator

from . import config

# Deal fields the chat page needs to draw a card. Anything else stays server-side.
CARD_FIELDS = (
    "title", "store", "price", "price_text", "previous_price", "discount_percent",
    "tag", "nearby", "distance_miles", "link", "image",
    "delivery", "fetched_at", "wishlist_match", "branch_confirmed", "store_info",
    "comparable", "ref",
)

# Deal-check fields the page needs for the comparison card.
CHECK_FIELDS = (
    "product", "brand", "listing", "lowest_new", "new_price_range", "saving_elsewhere",
    "cheaper_resale", "was_price_check", "price_verdict", "confidence", "signals",
    "stores", "stores_compared", "fetched_at",
)


def deal_check_from_event(event: dict) -> dict | None:
    """Returns comparison-card data if this event is a successful check_deal result."""
    for part in _content(event).get("parts") or []:
        fr = part.get("function_response")
        if not fr or fr.get("name") != "check_deal":
            continue
        resp = fr.get("response") or {}
        if resp.get("status") != "success":
            return None
        return {k: resp[k] for k in CHECK_FIELDS if resp.get(k) is not None}
    return None


def _content(event: dict) -> dict:
    return event.get("content") or event


def text_from_event(event: dict) -> str:
    """Returns the model's visible text in a stream event, or "" if there is none.

    Tool calls and tool results are skipped; only the final answer text is shown.
    """
    content = _content(event)
    if content.get("role") not in (None, "model"):
        return ""
    chunks = []
    for part in content.get("parts") or []:
        if part.get("function_call") or part.get("function_response"):
            return ""
        if part.get("thought"):
            continue
        if part.get("text"):
            chunks.append(part["text"])
    return "".join(chunks)


def deals_from_event(event: dict) -> dict | None:
    """Returns deal-card data if this event is a successful find_deals result.

    The page draws cards from this tool output directly, so the prices shoppers
    see never pass through the model.
    """
    for part in _content(event).get("parts") or []:
        fr = part.get("function_response")
        if not fr or fr.get("name") != "find_deals":
            continue
        resp = fr.get("response") or {}
        if resp.get("status") != "success":
            return None
        return {
            "query": resp.get("query"),
            "mall": resp.get("mall"),
            "location": resp.get("location"),
            "fetched_at": resp.get("fetched_at"),
            "deals": [
                {k: d.get(k) for k in CARD_FIELDS if d.get(k) is not None}
                for d in resp.get("deals") or []
            ],
        }
    return None


class AgentClient:
    def __init__(self, resource_name: str | None = None):
        self._resource_name = resource_name or config.AGENT_ENGINE_RESOURCE
        self._app = None

    @property
    def app(self):
        if self._app is None:
            if not self._resource_name:
                raise RuntimeError("AGENT_ENGINE_RESOURCE is not set.")
            from vertexai import agent_engines

            self._app = agent_engines.get(self._resource_name)
        return self._app

    async def get_offers_token(self, user_id: str, session_id: str, ref: str) -> str | None:
        """Reads a deal's offers token from the shopper's own session state.

        Sessions are scoped by user ID, so a shopper can only reach their own deals.
        """
        session = await self.app.async_get_session(user_id=user_id, session_id=session_id)
        state = session.get("state", {}) if isinstance(session, dict) else session.state
        entry = (state.get("deal_refs") or {}).get(ref) or {}
        return entry.get("offers_token")

    async def create_session(self, user_id: str, state: dict) -> str:
        session = await self.app.async_create_session(user_id=user_id, state=state)
        return session["id"] if isinstance(session, dict) else session.id

    async def stream_reply(
        self, user_id: str, session_id: str, message: str
    ) -> AsyncIterator[tuple[str, object]]:
        """Yields ("deals", card_data) and ("text", chunk) items in order."""
        async for event in self.app.async_stream_query(
            user_id=user_id, session_id=session_id, message=message
        ):
            cards = deals_from_event(event)
            if cards and cards["deals"]:
                yield "deals", cards
                continue
            check = deal_check_from_event(event)
            if check:
                yield "deal_check", check
                continue
            text = text_from_event(event)
            if text:
                yield "text", text
