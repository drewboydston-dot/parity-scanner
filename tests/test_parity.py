"""Hand-checked examples for the parity math.

Shared setup for most tests: strike K = 100, r = 5% (continuous), T = 0.25
years (3 months), fees = 2 x $0.65 = $1.30 per position.

    PV(K) = 100 * e^(-0.05 * 0.25) = 100 * 0.987578 = 98.757780
"""

import math

import pytest

from pcp.parity import (
    Dividend,
    american_parity_bounds,
    borrow_cost,
    call_early_exercise_risk,
    conversion_profit,
    discount,
    position_fees,
    pv_dividends,
    put_early_exercise_risk,
    reversal_profit,
)
from pcp.rates import irx_to_continuous

K, R, T = 100.0, 0.05, 0.25
FEES = position_fees(0.65)  # 1.30
PV_K = 98.757780


def test_discount_strike():
    assert discount(K, R, T) == pytest.approx(PV_K, abs=1e-6)


def test_fees_two_option_legs():
    assert FEES == pytest.approx(1.30)
    assert position_fees(0.65, stock_commission=1.0) == pytest.approx(2.30)


def test_pv_dividends_only_counts_before_expiry():
    # $1.50 ex-div in 0.1 years: 1.50 * e^(-0.005) = 1.492519
    # $1.50 ex-div in 0.3 years is AFTER expiry (0.25) -> ignored
    divs = [Dividend(0.1, 1.50), Dividend(0.3, 1.50)]
    assert pv_dividends(divs, R, T) == pytest.approx(1.492519, abs=1e-6)


def test_conversion_profitable_with_dividend():
    # Buy stock 100.05, buy put 3.00, sell call 3.20 -> pay 99.85 today
    # Get back PV(K) 98.757780 + PV(div) 1.492519 = 100.250299
    # Per share: 100.250299 - 99.85 = 0.400299  -> x100 = 40.0299
    # Minus fees 1.30 -> 38.7299
    pv_div = pv_dividends([Dividend(0.1, 1.50)], R, T)
    profit = conversion_profit(100.05, 3.00, 3.20, K, R, T, pv_div, FEES)
    assert profit == pytest.approx(38.7299, abs=1e-3)


def test_conversion_unprofitable():
    # Same, but call bid only 2.70 -> pay 100.35 today
    # Per share: 100.250299 - 100.35 = -0.099701 -> -9.9701 - 1.30 = -11.2701
    pv_div = pv_dividends([Dividend(0.1, 1.50)], R, T)
    profit = conversion_profit(100.05, 3.00, 2.70, K, R, T, pv_div, FEES)
    assert profit == pytest.approx(-11.2701, abs=1e-3)


def test_reversal_profitable():
    # Short stock 100.00, sell put 2.10, buy call 3.00 -> receive 99.10 today
    # Owe PV(K) 98.757780, no dividends -> 0.342220 per share
    # Borrow: 100 * 0.5% * 0.25 = 0.125 per share -> 0.217220
    # x100 = 21.7220, minus fees 1.30 -> 20.4220
    profit = reversal_profit(100.00, 2.10, 3.00, K, R, T, 0.0, FEES, borrow_rate=0.005)
    assert profit == pytest.approx(20.4220, abs=1e-3)


def test_reversal_dividend_hurts():
    # Same trade, but we owe a $1.50 dividend (PV 1.492519) while short.
    # 0.217220 - 1.492519 = -1.275299 -> -127.5299 - 1.30 = -128.8299
    pv_div = pv_dividends([Dividend(0.1, 1.50)], R, T)
    profit = reversal_profit(100.00, 2.10, 3.00, K, R, T, pv_div, FEES, borrow_rate=0.005)
    assert profit == pytest.approx(-128.8299, abs=1e-3)


def test_borrow_cost():
    # $600 stock, 0.5%/yr, 3 months -> $0.75 per share
    assert borrow_cost(600, 0.005, 0.25) == pytest.approx(0.75)


def test_conversion_and_reversal_at_fair_mid_prices_lose_the_fees():
    # If every price sits exactly on European parity and there's no spread,
    # both trades make exactly zero before costs, so they lose the fees.
    s = 100.0
    c = 5.0
    p = c - (s - PV_K)  # C - P = S - PV(K)
    assert conversion_profit(s, p, c, K, R, T, 0.0, FEES) == pytest.approx(-1.30, abs=1e-3)
    assert reversal_profit(s, p, c, K, R, T, 0.0, FEES, 0.0) == pytest.approx(-1.30, abs=1e-3)


def test_american_bounds():
    # S=100, K=100, no div: lower = 100 - 0 - 100 = 0
    # upper = 100 - 98.757780 = 1.242220
    lo, hi = american_parity_bounds(100.0, K, R, T, 0.0)
    assert lo == pytest.approx(0.0)
    assert hi == pytest.approx(1.242220, abs=1e-6)


def test_call_early_exercise_flagged_for_big_dividend():
    # ITM call (S=110), $2 dividend at t=0.2. Time left after ex-date: 0.05y.
    # Interest on K: 100*(1 - e^(-0.0025)) = 0.2497. Put worth 0.10.
    # 2.00 > 0.10 + 0.2497 -> risky
    divs = [Dividend(0.2, 2.00)]
    assert call_early_exercise_risk(110, K, R, T, 0.10, divs)
    # Same but dividend only 0.20 -> not worth exercising
    assert not call_early_exercise_risk(110, K, R, T, 0.10, [Dividend(0.2, 0.20)])
    # Out-of-the-money call is never exercised
    assert not call_early_exercise_risk(95, K, R, T, 0.10, divs)


def test_put_early_exercise_flagged_when_deep_itm():
    # S=80, put worth 20.10 -> time value 0.10 < interest on K 1.2422 -> risky
    assert put_early_exercise_risk(80, K, R, T, 20.10)
    # At-the-money-ish put with plenty of time value -> fine
    assert not put_early_exercise_risk(99, K, R, T, 4.00)
    # OTM put -> fine
    assert not put_early_exercise_risk(105, K, R, T, 1.00)


def test_irx_conversion():
    # ^IRX = 4.20 -> price = 1 - 0.042*91/360 = 0.989383
    # r = -ln(0.989383) / (91/365) = 0.042811
    assert irx_to_continuous(4.20) == pytest.approx(0.042811, abs=1e-6)
    assert irx_to_continuous(0.0) == 0.0
    with pytest.raises(ValueError):
        irx_to_continuous(500)
