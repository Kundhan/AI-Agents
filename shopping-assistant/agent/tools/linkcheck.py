"""Link check: drop links that are clearly dead before a shopper sees them.

Retailer sites often block automated requests (403, 429, bot pages), so only
clear failures count as dead: 404 or 410, a malformed URL, or a host that does
not resolve. Everything else is "unknown" and kept. Google Shopping links are
checked for shape only.
"""

from __future__ import annotations

import asyncio
from urllib.parse import urlparse

import httpx

TIMEOUT_SECONDS = 4.0
DEAD_STATUSES = {404, 410}
_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; deals-assistant-linkcheck)"}


def well_formed(url: str | None) -> bool:
    if not url:
        return False
    try:
        u = urlparse(url)
    except ValueError:
        return False
    return u.scheme in ("http", "https") and bool(u.netloc) and " " not in url


def _is_google_shopping(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return host.endswith("google.com") and "/search" in url


async def check_link(url: str, client: httpx.AsyncClient) -> str:
    """Returns "ok", "dead" or "unknown"."""
    if not well_formed(url):
        return "dead"
    if _is_google_shopping(url):
        return "ok"
    try:
        resp = await client.head(url, follow_redirects=True)
        if resp.status_code in (405, 501):  # HEAD not allowed: try a light GET
            resp = await client.get(url, follow_redirects=True, headers={"Range": "bytes=0-0"})
    except httpx.ConnectError:
        return "dead"  # host does not resolve or refuses connections
    except httpx.HTTPError:
        return "unknown"
    if resp.status_code in DEAD_STATUSES:
        return "dead"
    if 200 <= resp.status_code < 400:
        return "ok"
    return "unknown"


async def check_links(urls: list[str]) -> dict[str, str]:
    unique = list(dict.fromkeys(u for u in urls if u))
    out: dict[str, str] = {}
    need_network = []
    for u in unique:
        if not well_formed(u):
            out[u] = "dead"
        elif _is_google_shopping(u):
            out[u] = "ok"
        else:
            need_network.append(u)
    if need_network:  # only open a client (costly TLS setup) when needed
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, headers=_HEADERS) as client:
            results = await asyncio.gather(*(check_link(u, client) for u in need_network))
        out.update(zip(need_network, results))
    return out


async def drop_dead(items: list[dict], key: str = "link") -> list[dict]:
    """Removes items whose link is clearly dead; marks the rest with link_status."""
    statuses = await check_links([i.get(key) for i in items])
    kept = []
    for item in items:
        status = statuses.get(item.get(key), "dead")
        if status == "dead":
            continue
        item["link_status"] = status
        kept.append(item)
    return kept
