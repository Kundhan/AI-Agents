"""Deal data sources.

Every provider (SerpApi today; affiliate networks later) implements DealSource
and returns normalized Deal dicts. Nothing outside this package reads a
provider's raw fields, so adding or swapping a provider touches one file.

Deal fields (all sources): title, store, price, price_text, previous_price,
discount_percent, tag, nearby, distance_miles, product_id, offers_token, link,
link_kind ("google_shopping" or "store"), image (only from
sources licensed to display it; SerpApi deals carry none), delivery,
fetched_at, source.

Offers fields (stores selling one product): store, link, price, price_text,
previous_price, shipping, total, total_text, details, tag, resale_possible.
"""

from __future__ import annotations

from typing import Optional, Protocol, TypedDict


class SourceError(Exception):
    """A provider failure; the message is safe to pass to the agent."""


class SearchResult(TypedDict):
    deals: list[dict]
    fetched_at: str
    nearby_filter_applied: bool


class OffersResult(TypedDict):
    title: Optional[str]
    brand: Optional[str]
    description: Optional[str]
    stores: list[dict]
    fetched_at: str


class DealSource(Protocol):
    name: str

    async def search(
        self,
        query: str,
        location: str = "",
        max_price: Optional[float] = None,
        on_sale_only: bool = True,
        nearby_only: bool = False,
    ) -> SearchResult: ...

    async def offers(self, offers_token: str) -> OffersResult: ...


def default_source() -> DealSource:
    from .serpapi import SerpApiSource

    return SerpApiSource()
