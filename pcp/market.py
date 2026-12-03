"""All yfinance calls live here, so the rest of the code never touches the internet."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

import pandas as pd
import yfinance as yf

from .rates import irx_to_continuous


@dataclass
class StockQuote:
    ticker: str
    bid: float
    ask: float
    last: float
    market_state: str
    fetched_at: datetime


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def risk_free_rate() -> tuple[float, float]:
    """Return (raw ^IRX quote, continuous rate)."""
    closes = yf.Ticker("^IRX").history(period="5d")["Close"].dropna()
    if closes.empty:
        raise RuntimeError("Could not download ^IRX (13-week T-bill yield)")
    quote = float(closes.iloc[-1])
    return quote, irx_to_continuous(quote)


def stock_quote(ticker: str) -> StockQuote:
    info = yf.Ticker(ticker).info
    return StockQuote(
        ticker=ticker,
        bid=float(info.get("bid") or 0),
        ask=float(info.get("ask") or 0),
        last=float(info.get("regularMarketPrice") or 0),
        market_state=str(info.get("marketState") or "UNKNOWN"),
        fetched_at=utcnow(),
    )


def past_dividends(ticker: str) -> tuple[list[tuple[datetime, float]], datetime | None]:
    """(past dividends oldest first, declared next ex-date or None)."""
    t = yf.Ticker(ticker)
    divs = t.dividends
    past = [(ts.to_pydatetime().astimezone(timezone.utc), float(a)) for ts, a in divs.items()]
    declared = None
    ex = t.info.get("exDividendDate")
    if ex:
        declared = datetime.fromtimestamp(int(ex), tz=timezone.utc)
    return past, declared


def expirations(ticker: str) -> list[str]:
    return list(yf.Ticker(ticker).options)


def option_chain(ticker: str, expiry: str) -> tuple[pd.DataFrame, pd.DataFrame, datetime]:
    """(calls, puts, fetched_at) for one expiration date."""
    ch = yf.Ticker(ticker).option_chain(expiry)
    return ch.calls, ch.puts, utcnow()
