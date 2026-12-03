"""Decide whether an option quote is trustworthy enough to use."""

from __future__ import annotations

from datetime import datetime


def skip_reason(
    bid: float,
    ask: float,
    open_interest: float,
    last_trade: datetime | None,
    now: datetime,
    min_open_interest: int,
    max_spread_pct: float,
    max_days_since_trade: float,
) -> str | None:
    """Return why this option should be skipped, or None if it's usable."""
    if not bid or bid <= 0:
        return "zero bid"
    if not ask or ask <= 0 or ask < bid:
        return "bad ask"
    if open_interest is None or open_interest != open_interest or open_interest < min_open_interest:
        return "low open interest"
    mid = (bid + ask) / 2
    if (ask - bid) / mid > max_spread_pct:
        return "wide spread"
    if last_trade is None or (now - last_trade).total_seconds() > max_days_since_trade * 86400:
        return "stale"
    return None
