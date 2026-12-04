"""Cloud Run API in front of the agent.

Verifies the Firebase sign-in, enforces per-user daily caps, resolves the
shopper's location, and streams the agent's reply to the chat page.

Local run:  uvicorn api.main:app --reload --port 8080
"""

from __future__ import annotations

import json
import logging
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import config, geo, offers
from .agent_client import AgentClient
from .auth import current_user_id
from .limits import UsageLimiter

log = logging.getLogger("api")

app = FastAPI(title="Clothing Deals Assistant API", docs_url=None, redoc_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.ALLOWED_ORIGINS,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
)

_limiter = UsageLimiter()
_agent = AgentClient()


def get_limiter() -> UsageLimiter:
    return _limiter


def get_agent() -> AgentClient:
    return _agent


class SessionRequest(BaseModel):
    lat: Optional[float] = None
    lng: Optional[float] = None
    typed_location: Optional[str] = Field(default=None, max_length=80)


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=config.MAX_MESSAGE_CHARS)


class OffersRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=128)
    ref: str = Field(pattern=r"^d\d{1,5}$")


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


@app.get("/healthz")
async def healthz() -> dict:
    return {"ok": True}


@app.post("/api/session")
async def start_session(
    body: SessionRequest,
    user_id: str = Depends(current_user_id),
    limiter: UsageLimiter = Depends(get_limiter),
    agent: AgentClient = Depends(get_agent),
) -> dict:
    """Starts a chat session. Location is optional; without it, deals are online only."""
    location = None
    coords = None
    try:
        if body.typed_location:
            location = geo.clean_typed_location(body.typed_location)
        elif body.lat is not None and body.lng is not None:
            lat, lng = geo.round_coords(body.lat, body.lng)
            coords = {"lat": lat, "lng": lng}
            location = await geo.city_for_coords(lat, lng, config.GEOCODING_API_KEY)
    except geo.LocationError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if not await limiter.try_consume(user_id, "sessions", config.DAILY_SESSION_CAP):
        raise HTTPException(status_code=429, detail="Daily limit reached. Come back tomorrow.")

    # Only rounded coordinates (about 1 km) reach the agent, for mall detection
    # and store branch lookups.
    # This page draws deal cards, so the agent keeps its text short.
    state = {"display": "cards"}
    if location:
        state["location"] = location
    if coords:
        state["coords"] = coords
    session_id = await agent.create_session(user_id, state)
    return {"session_id": session_id, "location": location}


@app.post("/api/chat")
async def chat(
    body: ChatRequest,
    user_id: str = Depends(current_user_id),
    limiter: UsageLimiter = Depends(get_limiter),
    agent: AgentClient = Depends(get_agent),
) -> StreamingResponse:
    """Sends one message to the agent and streams the reply as server-sent events."""
    if not await limiter.try_consume(user_id, "messages", config.DAILY_MESSAGE_CAP):
        raise HTTPException(
            status_code=429,
            detail="You have reached today's message limit. Come back tomorrow.",
        )

    async def events():
        try:
            async for kind, payload in agent.stream_reply(user_id, body.session_id, body.message):
                if kind in ("deals", "deal_check"):
                    yield _sse({"type": kind, **payload})
                else:
                    yield _sse({"type": "text", "text": payload})
            yield _sse({"type": "done"})
        except Exception:
            log.exception("agent stream failed")
            yield _sse({"type": "error", "message": "Something went wrong. Try again."})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/offers")
async def store_offers(
    body: OffersRequest,
    user_id: str = Depends(current_user_id),
    limiter: UsageLimiter = Depends(get_limiter),
    agent: AgentClient = Depends(get_agent),
) -> dict:
    """Direct store links and every store's price for one product (on card tap).

    The page sends the deal's ref (e.g. "d3"); the product token is read from the
    shopper's own session, so it never has to pass through the model.
    """
    try:
        token = await agent.get_offers_token(user_id, body.session_id, body.ref)
    except Exception:
        log.exception("reading deal ref failed")
        token = None
    if not token or not offers.valid_token(token):
        raise HTTPException(status_code=404, detail="That deal is no longer available. Search again.")
    if not await limiter.try_consume(user_id, "offers", config.DAILY_OFFERS_CAP):
        raise HTTPException(
            status_code=429,
            detail="You've reached today's limit for store links. Come back tomorrow.",
        )
    try:
        return await offers.fetch_offers(token, config.SERPAPI_API_KEY)
    except offers.OffersError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
