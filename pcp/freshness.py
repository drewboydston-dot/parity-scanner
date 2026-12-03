"""The two-scan freshness check.

Yahoo sometimes keeps serving an old quote for an option after the market
has moved. Comparing a stale option price with a live stock price creates
fake "arbitrage". The fix: look at the same strike in the previous scan.

The leg that matters is the in-the-money one (the call if the strike is
below the stock price, otherwise the put). An in-the-money option moves
almost cent for cent with the stock, so if the stock moved and that
option's bid and ask did not change at all, its quote is frozen.
"""

from __future__ import annotations

CONFIRMED = "CONFIRMED"
FROZEN = "FROZEN"
UNCONFIRMED = "UNCONFIRMED"

QUOTE_FIELDS = ("call_bid", "call_ask", "put_bid", "put_ask")


def freshness_status(
    strike: float,
    stock_mid_now: float,
    stock_mid_prev: float | None,
    quotes_now: dict,
    quotes_prev: dict | None,
) -> str:
    """CONFIRMED, FROZEN or UNCONFIRMED for one flagged strike pair.

    quotes_* are dicts with call_bid, call_ask, put_bid, put_ask.
    quotes_prev is None if there was no recent scan, or the strike
    didn't pass the filters in it.
    """
    if quotes_prev is None or stock_mid_prev is None:
        return UNCONFIRMED
    stock_moved = abs(stock_mid_now - stock_mid_prev) >= 0.005
    itm_leg = "call" if strike < stock_mid_now else "put"
    itm_same = all(quotes_now[f"{itm_leg}_{s}"] == quotes_prev[f"{itm_leg}_{s}"] for s in ("bid", "ask"))
    if stock_moved and itm_same:
        return FROZEN
    nothing_moved = not stock_moved and all(quotes_now[f] == quotes_prev[f] for f in QUOTE_FIELDS)
    if nothing_moved:
        return UNCONFIRMED  # the market sat still, so we can't tell either way
    return CONFIRMED
