"""Firebase sign-in check. Every request must carry a valid Firebase ID token."""

from __future__ import annotations

import firebase_admin
from fastapi import Header, HTTPException
from fastapi.concurrency import run_in_threadpool
from firebase_admin import auth as fb_auth


def _ensure_app() -> None:
    if not firebase_admin._apps:
        firebase_admin.initialize_app()


async def current_user_id(authorization: str = Header(default="")) -> str:
    """Returns the Firebase uid, used as the opaque user ID. Never the email."""
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="Sign in to continue.")
    try:
        _ensure_app()
        claims = await run_in_threadpool(fb_auth.verify_id_token, token)
    except Exception:
        raise HTTPException(status_code=401, detail="Your sign-in has expired. Sign in again.")
    return claims["uid"]
