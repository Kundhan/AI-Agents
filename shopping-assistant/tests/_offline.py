"""Keeps the test suite offline: link checks only validate URL shape.

Import this module (``import _offline``) in any test that runs find_deals.
The real network check stays available as ``linkcheck.network_check_link``
for tests that exercise it with a mock transport.
"""

from agent.tools import linkcheck

if not hasattr(linkcheck, "network_check_link"):
    linkcheck.network_check_link = linkcheck.check_link

    async def _shape_only(url, client):
        return "ok" if linkcheck.well_formed(url) else "dead"

    linkcheck.check_link = _shape_only
