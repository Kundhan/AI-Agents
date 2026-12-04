"""Per-user daily usage counters in Firestore.

One document per user per UTC day: usage/{uid}_{YYYY-MM-DD}. Increments run in
a transaction so two simultaneous requests cannot both pass the cap.
Set a Firestore TTL policy on `expires_at` to clean old documents up.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from google.cloud import firestore

COLLECTION = "usage"


def usage_doc_id(user_id: str, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    return f"{user_id}_{now:%Y-%m-%d}"


@firestore.async_transactional
async def _increment(transaction, ref, counter: str, cap: int) -> bool:
    snapshot = await ref.get(transaction=transaction)
    current = (snapshot.to_dict() or {}).get(counter, 0) if snapshot.exists else 0
    if current >= cap:
        return False
    transaction.set(
        ref,
        {
            counter: current + 1,
            "expires_at": datetime.now(timezone.utc) + timedelta(days=3),
        },
        merge=True,
    )
    return True


class UsageLimiter:
    def __init__(self, client: firestore.AsyncClient | None = None):
        self._client = client

    @property
    def client(self) -> firestore.AsyncClient:
        if self._client is None:
            self._client = firestore.AsyncClient()
        return self._client

    async def try_consume(self, user_id: str, counter: str, cap: int) -> bool:
        """Counts one use. Returns False if the user is already at the cap."""
        ref = self.client.collection(COLLECTION).document(usage_doc_id(user_id))
        return await _increment(self.client.transaction(), ref, counter, cap)

    async def delete_user(self, user_id: str) -> None:
        """Removes every usage document for a user (for "delete my data")."""
        docs = self.client.collection(COLLECTION)
        start, end = f"{user_id}_", f"{user_id}_"
        query = docs.where("__name__", ">=", docs.document(start)).where(
            "__name__", "<=", docs.document(end)
        )
        async for doc in query.stream():
            await doc.reference.delete()
