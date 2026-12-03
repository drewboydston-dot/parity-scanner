"""Put-call parity math.

Everything in this file is "pure": numbers in, numbers out, no internet and
no database. That makes it easy to check by hand and to unit test.

Conventions
-----------
* Prices are per share (that's how option quotes are shown).
* One option contract covers 100 shares, so a position is
  100 shares + 1 call contract + 1 put contract.
* Dollar results returned by the *_profit functions are per position
  (i.e. already multiplied by 100 and with fees subtracted).
* r is a continuously compounded annual rate (0.05 = 5%).
* T and dividend times are in years from today.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

CONTRACT_MULTIPLIER = 100  # shares per option contract


@dataclass(frozen=True)
class Dividend:
    """One expected dividend: paid to whoever holds the stock on the ex-date."""

    t_ex: float  # years from today until the ex-dividend date
    amount: float  # dollars per share


def discount(amount: float, r: float, t: float) -> float:
    """Present value of `amount` received t years from now.

    Plain English: $100 a year from now is worth a bit less than $100
    today, because today's money could earn interest in the meantime.
    """
    return amount * math.exp(-r * t)


def pv_dividends(dividends: list[Dividend], r: float, T: float) -> float:
    """Present value of dividends whose ex-date falls before expiry T.

    Only those matter: they are the ones the stock holder collects
    while the options are still alive.
    """
    return sum(discount(d.amount, r, d.t_ex) for d in dividends if 0 < d.t_ex < T)


def position_fees(option_fee: float, stock_commission: float = 0.0) -> float:
    """Total fees for one position: two option contracts + the stock trade."""
    return 2 * option_fee + stock_commission


def borrow_cost(stock_price: float, borrow_rate: float, T: float) -> float:
    """Estimated per-share cost of borrowing stock to short it for T years."""
    return stock_price * borrow_rate * T


def conversion_profit(
    s_ask: float,
    p_ask: float,
    c_bid: float,
    K: float,
    r: float,
    T: float,
    pv_div: float,
    fees: float,
) -> float:
    """Locked-in profit (dollars per position, today's value) of a conversion.

    Trade today: buy stock at the ask, buy put at the ask, sell call at the bid.
    At expiry you deliver the stock for exactly K no matter where it ends up
    (if it's above K the call is exercised against you; if below, you
    exercise your put). Along the way you collect any dividends.

        profit = PV(K) + PV(dividends) - (S_ask + P_ask - C_bid) - fees
    """
    cost_today = s_ask + p_ask - c_bid
    per_share = discount(K, r, T) + pv_div - cost_today
    return per_share * CONTRACT_MULTIPLIER - fees


def reversal_profit(
    s_bid: float,
    p_bid: float,
    c_ask: float,
    K: float,
    r: float,
    T: float,
    pv_div: float,
    fees: float,
    borrow_rate: float,
) -> float:
    """Locked-in profit (dollars per position, today's value) of a reversal.

    Trade today: short stock at the bid, sell put at the bid, buy call at the ask.
    At expiry you buy the stock back for exactly K, and you owe the lender
    any dividends paid while you were short. Borrowing the shares costs a fee.

        profit = (S_bid + P_bid - C_ask) - PV(K) - PV(dividends) - fees - borrow
    """
    cash_today = s_bid + p_bid - c_ask
    per_share = cash_today - discount(K, r, T) - pv_div - borrow_cost(s_bid, borrow_rate, T)
    return per_share * CONTRACT_MULTIPLIER - fees


def american_parity_bounds(
    s: float, K: float, r: float, T: float, pv_div: float
) -> tuple[float, float]:
    """Range that C - P must sit in for American options (per share).

    European options give an exact equality: C - P = S - PV(div) - PV(K).
    American options can be exercised early, so parity loosens into a band:

        S - PV(div) - K  <=  C - P  <=  S - PV(K)
    """
    return s - pv_div - K, s - discount(K, r, T)


def call_early_exercise_risk(
    s: float,
    K: float,
    r: float,
    T: float,
    p_mid: float,
    dividends: list[Dividend],
) -> bool:
    """Risk that the SHORT CALL in a conversion is exercised early.

    Someone holding an in-the-money call may exercise just before an
    ex-dividend date to grab the dividend. That's worth it for them when the
    dividend is bigger than the call's remaining time value, which (by parity)
    is roughly the put's value plus the interest on K until expiry. If they
    do, we lose the dividend we were counting on.
    """
    if s <= K:
        return False
    for d in dividends:
        if 0 < d.t_ex < T:
            time_value_left = p_mid + K * (1 - math.exp(-r * (T - d.t_ex)))
            if d.amount > time_value_left:
                return True
    return False


def put_early_exercise_risk(s: float, K: float, r: float, T: float, p_mid: float) -> bool:
    """Risk that the SHORT PUT in a reversal is exercised early.

    A deep in-the-money put holder may prefer K in cash now (and earn
    interest on it) over waiting. That's tempting when the put's time value
    (price minus what it's worth if exercised right now) is smaller than
    the interest K would earn until expiry.
    """
    if s >= K:
        return False
    time_value = p_mid - (K - s)
    return time_value < K * (1 - math.exp(-r * T))
