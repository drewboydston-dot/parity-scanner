"""Tests for the dividend projection, the quote filters and per-strike evaluation."""

from datetime import datetime, timedelta, timezone

import pytest

from pcp.config import Config
from pcp.dividends import project_dividends
from pcp.filters import skip_reason
from pcp.scan import evaluate_pair, expiry_datetime, pick_expiries

UTC = timezone.utc
NOW = datetime(2026, 12, 3, 16, 0, tzinfo=UTC)


# ---------- dividends ----------

QUARTERLY = [
    (datetime(2026, 3, 20, tzinfo=UTC), 1.80),
    (datetime(2026, 6, 18, tzinfo=UTC), 1.90),
    (datetime(2026, 9, 18, tzinfo=UTC), 1.89),
]


def test_projects_next_quarterly_dividend():
    # Gaps: 90 and 92 days -> average 91. 9/18 + 91 days = 12/18.
    out = project_dividends(QUARTERLY, NOW, datetime(2027, 1, 31, tzinfo=UTC))
    assert len(out) == 1
    assert out[0].ex_date.date() == datetime(2026, 12, 18).date()
    assert out[0].amount == 1.89
    assert out[0].source == "projected"


def test_no_dividend_inside_short_horizon():
    assert project_dividends(QUARTERLY, NOW, datetime(2026, 12, 10, tzinfo=UTC)) == []


def test_declared_date_wins():
    declared = datetime(2026, 12, 15, tzinfo=UTC)
    out = project_dividends(QUARTERLY, NOW, datetime(2027, 1, 31, tzinfo=UTC), declared)
    assert [d.source for d in out] == ["declared"]
    assert out[0].ex_date == declared


def test_no_history_means_no_dividends():
    assert project_dividends([], NOW, datetime(2027, 6, 1, tzinfo=UTC)) == []


# ---------- filters ----------

def _skip(**kw):
    base = dict(bid=1.00, ask=1.05, open_interest=500, last_trade=NOW - timedelta(hours=1),
                now=NOW, min_open_interest=100, max_spread_pct=0.10, max_days_since_trade=2)
    base.update(kw)
    return skip_reason(**base)


def test_good_quote_passes():
    assert _skip() is None


@pytest.mark.parametrize("kw, reason", [
    (dict(bid=0.0), "zero bid"),
    (dict(ask=0.90), "bad ask"),
    (dict(open_interest=50), "low open interest"),
    (dict(open_interest=float("nan")), "low open interest"),
    # 1.00 / 1.20: spread 0.20 / mid 1.10 = 18% > 10%
    (dict(ask=1.20), "wide spread"),
    (dict(last_trade=NOW - timedelta(days=3)), "stale"),
    (dict(last_trade=None), "stale"),
])
def test_bad_quotes_rejected(kw, reason):
    assert _skip(**kw) == reason


# ---------- expiries ----------

def test_expiry_is_4pm_new_york():
    # 4pm EST = 21:00 UTC in December
    assert expiry_datetime("2026-12-07") == datetime(2026, 12, 7, 21, 0, tzinfo=UTC)


def test_pick_expiries_skips_too_soon():
    cfg = Config(expiry_count=2, min_days_to_expiry=2)
    exps = ["2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09"]
    assert pick_expiries(exps, NOW, cfg) == ["2026-12-07", "2026-12-08"]


# ---------- one strike end to end ----------

def test_evaluate_pair_picks_reversal_and_counts_vanished_edge():
    # Same numbers as test_reversal_profitable in test_parity.py:
    # reversal = $20.42 at bid/ask.
    cfg = Config(min_profit=5.0, borrow_rate=0.005)
    res = evaluate_pair(cfg, "2027-03-01", 100.0, 0.25, 0.05,
                        s_bid=100.00, s_ask=100.10, c_bid=2.90, c_ask=3.00,
                        p_bid=2.10, p_ask=2.20, dividends=[], dividend_source="none")
    assert res.best_strategy == "reversal"
    assert res.reversal_profit == pytest.approx(20.422, abs=1e-3)
    assert res.flagged == 1
    # Using mids is always at least as good as crossing the spread
    assert res.reversal_mid > res.reversal_profit
