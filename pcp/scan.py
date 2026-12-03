"""The `scan` command: pull chains, check every strike for parity violations."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from . import market
from .config import Config
from .dividends import ExpectedDividend, project_dividends
from .filters import skip_reason
from .freshness import CONFIRMED, QUOTE_FIELDS, freshness_status
from .parity import (
    CONTRACT_MULTIPLIER,
    Dividend,
    american_parity_bounds,
    borrow_cost,
    call_early_exercise_risk,
    conversion_profit,
    position_fees,
    pv_dividends,
    put_early_exercise_risk,
    reversal_profit,
)

NY = ZoneInfo("America/New_York")
SECONDS_PER_YEAR = 365 * 86400


def expiry_datetime(expiry: str) -> datetime:
    """US equity options stop trading at 4:00 pm New York time on expiry day."""
    return datetime.combine(date.fromisoformat(expiry), time(16, 0), NY).astimezone(timezone.utc)


def years_between(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / SECONDS_PER_YEAR


@dataclass
class PairResult:
    expiry: str
    strike: float
    years_to_expiry: float
    stock_bid: float
    stock_ask: float
    call_bid: float
    call_ask: float
    put_bid: float
    put_ask: float
    call_symbol: str
    put_symbol: str
    pv_dividends: float
    dividend_source: str
    conversion_profit: float
    reversal_profit: float
    conversion_mid: float
    reversal_mid: float
    best_strategy: str
    best_profit: float
    flagged: int
    early_exercise_risk: int
    lower_bound: float
    upper_bound: float
    c_minus_p_mid: float
    fees: float
    borrow: float
    out_of_band: int
    freshness: str | None = None
    prev_opportunity_id: int | None = None


@dataclass
class SkippedPair:
    expiry: str
    strike: float
    leg: str
    reason: str


def evaluate_pair(
    cfg: Config,
    expiry: str,
    strike: float,
    T: float,
    r: float,
    s_bid: float,
    s_ask: float,
    c_bid: float,
    c_ask: float,
    p_bid: float,
    p_ask: float,
    dividends: list[Dividend],
    dividend_source: str,
    call_symbol: str = "",
    put_symbol: str = "",
) -> PairResult:
    """Run both strategies on one strike/expiry. Pure math, no downloads."""
    fees = position_fees(cfg.option_fee, cfg.stock_commission)
    pv_div = pv_dividends(dividends, r, T)
    s_mid, c_mid, p_mid = (s_bid + s_ask) / 2, (c_bid + c_ask) / 2, (p_bid + p_ask) / 2

    conv = conversion_profit(s_ask, p_ask, c_bid, strike, r, T, pv_div, fees)
    rev = reversal_profit(s_bid, p_bid, c_ask, strike, r, T, pv_div, fees, cfg.borrow_rate)
    conv_mid = conversion_profit(s_mid, p_mid, c_mid, strike, r, T, pv_div, fees)
    rev_mid = reversal_profit(s_mid, p_mid, c_mid, strike, r, T, pv_div, fees, cfg.borrow_rate)

    if conv >= rev:
        best, best_profit = "conversion", conv
        risk = call_early_exercise_risk(s_mid, strike, r, T, p_mid, dividends)
    else:
        best, best_profit = "reversal", rev
        risk = put_early_exercise_risk(s_mid, strike, r, T, p_mid)

    lo, hi = american_parity_bounds(s_mid, strike, r, T, pv_div)
    cp = c_mid - p_mid
    out = -1 if cp < lo else (1 if cp > hi else 0)
    return PairResult(
        expiry=expiry, strike=strike, years_to_expiry=T,
        stock_bid=s_bid, stock_ask=s_ask,
        call_bid=c_bid, call_ask=c_ask, put_bid=p_bid, put_ask=p_ask,
        call_symbol=call_symbol, put_symbol=put_symbol,
        pv_dividends=pv_div, dividend_source=dividend_source if pv_div else "none",
        conversion_profit=conv, reversal_profit=rev,
        conversion_mid=conv_mid, reversal_mid=rev_mid,
        best_strategy=best, best_profit=best_profit,
        flagged=int(best_profit >= cfg.min_profit),
        early_exercise_risk=int(risk),
        lower_bound=lo, upper_bound=hi, c_minus_p_mid=cp,
        fees=fees, borrow=borrow_cost(s_bid, cfg.borrow_rate, T) * CONTRACT_MULTIPLIER,
        out_of_band=out,
    )


def pick_expiries(all_expiries: list[str], now: datetime, cfg: Config) -> list[str]:
    keep = [
        e for e in all_expiries
        if (expiry_datetime(e) - now).total_seconds() >= cfg.min_days_to_expiry * 86400
    ]
    return keep[: cfg.expiry_count]


def _ts(x) -> datetime | None:
    if x is None or pd.isna(x):
        return None
    return pd.Timestamp(x).tz_convert("UTC").to_pydatetime()


def check_pair(row, now: datetime, cfg: Config) -> SkippedPair | None:
    """Apply the filters to both legs; return why the pair is skipped, or None."""
    for leg, side in (("call", "_c"), ("put", "_p")):
        reason = skip_reason(
            getattr(row, "bid" + side), getattr(row, "ask" + side),
            getattr(row, "openInterest" + side), _ts(getattr(row, "lastTradeDate" + side)),
            now, cfg.min_open_interest, cfg.max_spread_pct, cfg.max_days_since_trade,
        )
        if reason:
            return SkippedPair("", float(row.strike), leg, reason)
    return None


def scan_ticker(cfg: Config, ticker: str, conn, irx_quote: float, r: float, now: datetime | None = None) -> dict:
    """Scan one ticker, save everything to the database, return a summary dict."""
    now = now or market.utcnow()
    stock = market.stock_quote(ticker)
    notes = []
    if stock.market_state != "REGULAR":
        notes.append(f"market state is {stock.market_state}: quotes may be stale or zero")
    results: list[PairResult] = []
    skipped: list[SkippedPair] = []
    pairs_seen = 0

    stock_spread = stock.ask - stock.bid
    if stock.bid <= 0 or stock.ask <= 0:
        notes.append("stock bid/ask missing; skipped")
    elif stock_spread > cfg.max_stock_spread_pct * (stock.bid + stock.ask) / 2:
        notes.append(f"stock quote looks broken (bid {stock.bid:.2f} / ask {stock.ask:.2f}, a ${stock_spread:.2f} spread, "
                     f"over the {cfg.max_stock_spread_pct:.1%} limit); skipped. Try again in a few minutes")
    else:
        expiries = pick_expiries(market.expirations(ticker), now, cfg)
        past, declared = market.past_dividends(ticker)
        horizon = expiry_datetime(expiries[-1]) if expiries else now
        expected: list[ExpectedDividend] = project_dividends(past, now, horizon, declared)

        for expiry in expiries:
            calls, puts, _ = market.option_chain(ticker, expiry)
            exp_dt = expiry_datetime(expiry)
            T = years_between(now, exp_dt)
            divs = [Dividend(years_between(now, d.ex_date), d.amount) for d in expected if d.ex_date < exp_dt]
            div_source = ",".join(sorted({d.source for d in expected if d.ex_date < exp_dt})) or "none"

            merged = calls.merge(puts, on="strike", suffixes=("_c", "_p"))
            for row in merged.itertuples(index=False):
                pairs_seen += 1
                bad = check_pair(row, now, cfg)
                if bad:
                    bad.expiry = expiry
                    skipped.append(bad)
                    continue
                results.append(evaluate_pair(
                    cfg, expiry, float(row.strike), T, r, stock.bid, stock.ask,
                    float(row.bid_c), float(row.ask_c), float(row.bid_p), float(row.ask_p),
                    divs, div_source, row.contractSymbol_c, row.contractSymbol_p,
                ))

    apply_freshness(conn, cfg, ticker, now, stock.bid, stock.ask, results)
    return save_scan(conn, cfg, now, ticker, stock, irx_quote, r, results, skipped, pairs_seen, "; ".join(notes))


def apply_freshness(conn, cfg: Config, ticker: str, now: datetime, s_bid: float, s_ask: float,
                    results: list[PairResult]) -> None:
    """Set .freshness on every flagged result by comparing with the previous scan."""
    flagged = [p for p in results if p.flagged]
    if not flagged:
        return
    since = (now - timedelta(minutes=cfg.freshness_window_minutes)).isoformat()
    prev = conn.execute(
        "SELECT id, stock_bid, stock_ask FROM scans WHERE ticker = ? AND scanned_at >= ? AND scanned_at < ? "
        "ORDER BY scanned_at DESC LIMIT 1",
        (ticker, since, now.isoformat()),
    ).fetchone()
    stock_mid = (s_bid + s_ask) / 2
    for p in flagged:
        prev_row = None
        if prev is not None:
            prev_row = conn.execute(
                "SELECT * FROM opportunities WHERE scan_id = ? AND expiry = ? AND strike = ?",
                (prev["id"], p.expiry, p.strike),
            ).fetchone()
        p.prev_opportunity_id = prev_row["id"] if prev_row else None
        p.freshness = freshness_status(
            p.strike, stock_mid,
            (prev["stock_bid"] + prev["stock_ask"]) / 2 if prev else None,
            {f: getattr(p, f) for f in QUOTE_FIELDS},
            {f: prev_row[f] for f in QUOTE_FIELDS} if prev_row else None,
        )


def save_scan(conn, cfg: Config, now, ticker, stock, irx_quote, r, results, skipped, pairs_seen, note) -> dict:
    min_profit = cfg.min_profit
    flagged = sum(p.flagged for p in results)
    mid_flagged = sum(max(p.conversion_mid, p.reversal_mid) >= min_profit for p in results)
    vanished = sum(max(p.conversion_mid, p.reversal_mid) >= min_profit and not p.flagged for p in results)
    confirmed = sum(1 for p in results if p.flagged and p.freshness == CONFIRMED)
    band_violations = sum(1 for p in results if p.out_of_band != 0)
    cur = conn.execute(
        """INSERT INTO scans (scanned_at, ticker, market_state, stock_bid, stock_ask, irx_quote, rate,
           pairs_seen, pairs_usable, flagged, mid_flagged, edge_vanished, confirmed, band_violations, note)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (now.isoformat(), ticker, stock.market_state, stock.bid, stock.ask, irx_quote, r,
         pairs_seen, len(results), flagged, mid_flagged, vanished, confirmed, band_violations, note),
    )
    scan_id = cur.lastrowid
    for p in results:
        d = asdict(p)
        conn.execute(
            f"INSERT INTO opportunities (scan_id, ticker, {', '.join(d)}) VALUES (?, ?, {', '.join('?' * len(d))})",
            (scan_id, ticker, *d.values()),
        )
    conn.executemany(
        "INSERT INTO skipped (scan_id, ticker, expiry, strike, leg, reason) VALUES (?,?,?,?,?,?)",
        [(scan_id, ticker, s.expiry, s.strike, s.leg, s.reason) for s in skipped],
    )
    conn.commit()
    return {
        "scan_id": scan_id, "ticker": ticker, "stock": stock, "rate": r, "irx": irx_quote,
        "pairs_seen": pairs_seen, "results": results, "skipped": skipped, "flagged": flagged,
        "mid_flagged": mid_flagged, "vanished": vanished, "confirmed": confirmed,
        "band_violations": band_violations, "note": note,
    }
