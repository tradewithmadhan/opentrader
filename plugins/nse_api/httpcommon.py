"""Shared HTTP constants — no broker or market data lives here.

The core uses this for its remote scripts/watchlists GETs; broker modules use it for their own
browser-style requests. One string, so the two never drift.
"""

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")
