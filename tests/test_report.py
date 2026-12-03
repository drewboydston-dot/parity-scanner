"""Freshness check, rejection reasons and the HTML report, using a fake market.

The fake market has one expiry (Jan 15 2027) and five strikes around a $100 stock:
  95  -> a reversal worth about +$67 at bid/ask (the call is priced too cheaply)
  100 -> fairly priced, loses money after costs
  105 -> looks like ~+$7.88 at mid but loses ~$1.62 at bid/ask (the spread ate it)
  110 -> rejected: call open interest only 10
  90  -> rejected: call bid is zero
"""

import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from pcp import db, market
from pcp.config import Config
from pcp.freshness import CONFIRMED, FROZEN, UNCONFIRMED, freshness_status
from pcp.market import StockQuote
from pcp.report import band_note, build_report_data, categorize, moneyness, profit_build, write_report
from pcp.scan import scan_ticker

T0 = datetime(2026, 12, 3, 16, 0, tzinfo=timezone.utc)
EXPIRY = "2027-01-15"


# ---------- freshness rule on its own ----------

Q = {"call_bid": 5.00, "call_ask": 5.10, "put_bid": 0.40, "put_ask": 0.42}


def test_no_previous_scan_is_unconfirmed():
    assert freshness_status(95, 100.0, None, Q, None) == UNCONFIRMED


def test_stock_moved_but_itm_call_frozen():
    # Strike 95 < stock 100.1, so the call is the in-the-money leg
    assert freshness_status(95, 100.10, 100.00, Q, dict(Q)) == FROZEN


def test_otm_leg_unchanged_does_not_count_as_frozen():
    # Put (out of the money here) didn't move but the call did: fine
    now = dict(Q, call_bid=5.08, call_ask=5.18)
    assert freshness_status(95, 100.10, 100.00, now, Q) == CONFIRMED


def test_itm_put_frozen_above_stock_price():
    q = {"call_bid": 0.3, "call_ask": 0.32, "put_bid": 4.8, "put_ask": 4.9}
    assert freshness_status(105, 100.10, 100.00, dict(q, call_bid=0.31), q) == FROZEN


def test_nothing_moved_is_unconfirmed():
    assert freshness_status(95, 100.0, 100.0, Q, dict(Q)) == UNCONFIRMED


# ---------- full scans against a fake market ----------

def chain(t, call_ask_95=5.10):
    fresh = pd.Timestamp(t - timedelta(hours=1))
    def df(rows):
        return pd.DataFrame(rows, columns=["contractSymbol", "strike", "bid", "ask", "openInterest", "lastTradeDate"])
    calls = df([
        ["C90", 90.0, 0.00, 10.20, 500, fresh],
        ["C95", 95.0, 5.00, call_ask_95, 500, fresh],
        ["C100", 100.0, 2.50, 2.55, 500, fresh],
        ["C105", 105.0, 0.80, 0.84, 500, fresh],
        ["C110", 110.0, 0.10, 0.11, 10, fresh],
    ])
    puts = df([
        ["P90", 90.0, 0.10, 0.11, 500, fresh],
        ["P95", 95.0, 0.40, 0.42, 500, fresh],
        ["P100", 100.0, 2.05, 2.10, 500, fresh],
        ["P105", 105.0, 5.40, 5.50, 500, fresh],
        ["P110", 110.0, 9.90, 10.00, 500, fresh],
    ])
    return calls, puts


@pytest.fixture
def setup(tmp_path, monkeypatch):
    cfg = Config(database=str(tmp_path / "t.db"), reports_dir=str(tmp_path / "reports"), expiry_count=1)
    conn = db.connect(cfg.database)
    state = {"bid": 100.00, "ask": 100.05, "call_ask_95": 5.10, "now": T0}
    monkeypatch.setattr(market, "stock_quote", lambda t: StockQuote(t, state["bid"], state["ask"], state["bid"], "REGULAR", state["now"]))
    monkeypatch.setattr(market, "expirations", lambda t: [EXPIRY])
    monkeypatch.setattr(market, "past_dividends", lambda t: ([], None))
    monkeypatch.setattr(market, "option_chain", lambda t, e: (*chain(state["now"], state["call_ask_95"]), state["now"]))

    def run(minutes, **changes):
        state.update(changes)
        state["now"] = T0 + timedelta(minutes=minutes)
        return scan_ticker(cfg, "TEST", conn, 4.0, 0.04, now=state["now"])
    return cfg, conn, run


def test_skip_reasons_saved_and_counted(setup):
    cfg, conn, run = setup
    s = run(0)
    reasons = {r["reason"]: r["n"] for r in conn.execute(
        "SELECT reason, COUNT(*) n FROM skipped WHERE scan_id = ? GROUP BY reason", (s["scan_id"],))}
    assert reasons == {"low open interest": 1, "zero bid": 1}
    assert s["pairs_seen"] == 5 and len(s["results"]) == 3


def test_band_violation_count(setup):
    # Strike 95: call - put at mid = 5.05 - 0.41 = 4.64, but the lower bound is
    # S - K = 100.025 - 95 = 5.025. Below the band. 100 and 105 sit inside.
    cfg, conn, run = setup
    s = run(0)
    assert s["band_violations"] == 1
    assert conn.execute("SELECT band_violations FROM scans WHERE id = ?", (s["scan_id"],)).fetchone()[0] == 1


def test_freshness_through_three_scans(setup):
    cfg, conn, run = setup
    first = run(0)
    flagged = [p for p in first["results"] if p.flagged]
    assert [p.strike for p in flagged] == [95.0]
    assert flagged[0].freshness == UNCONFIRMED

    def status(scan):
        return {p.strike: p.freshness for p in scan["results"] if p.flagged}

    # 5 min later: stock up 10 cents, every option quote identical.
    # 95: the in-the-money call didn't follow the stock -> FROZEN.
    # 105 now *looks* profitable too, for the same reason (its in-the-money
    # put didn't follow the stock) -> also FROZEN. Exactly the fake edge we want caught.
    second = run(5, bid=100.10, ask=100.15)
    assert status(second) == {95.0: FROZEN, 105.0: FROZEN}
    assert second["confirmed"] == 0

    # 5 min later: the 95 call quote finally moves and it's still profitable -> CONFIRMED
    third = run(10, call_ask_95=5.20)
    assert status(third)[95.0] == CONFIRMED
    assert third["confirmed"] >= 1

    # 30 min later: no scan in the last 15 minutes -> UNCONFIRMED again
    late = run(40, bid=100.30, ask=100.35)
    assert set(status(late).values()) == {UNCONFIRMED}


def test_profit_build_adds_up(setup):
    cfg, conn, run = setup
    s = run(0)
    row = dict(conn.execute("SELECT * FROM opportunities WHERE scan_id = ? AND flagged = 1", (s["scan_id"],)).fetchone())
    steps = profit_build(row, 0.04)
    assert steps[-1]["total"]
    assert sum(st["value"] for st in steps[:-1]) == pytest.approx(row["best_profit"], abs=1e-6)


def test_report_builds(setup):
    cfg, conn, run = setup
    run(0)
    s = run(5, bid=100.10, ask=100.15)
    path = write_report(conn, s["scan_id"], cfg)
    html = path.read_text()
    assert path.name == f"scan-{s['scan_id']}-TEST.html"
    assert (path.parent / "latest.html").read_text() == html
    assert "/*__REPORT__*/" not in html and "__TITLE__" not in html

    data = build_report_data(conn, s["scan_id"], cfg)
    assert data["scan"]["seen"] == 5 and data["scan"]["usable"] == 3
    assert {r["reason"]: r["count"] for r in data["rejects"]} == {"low open interest": 1, "zero bid": 1}
    assert data["targets"][0]["freshness"] == FROZEN
    assert data["targets"][0]["compare"]["prev_scan"] == s["scan_id"] - 1
    assert "frozen quote" in data["summary"]
    # the embedded data is valid JSON
    payload = re.search(r"const R = (\{.*?\});\n", html, re.S).group(1)
    assert json.loads(payload)["scan"]["ticker"] == "TEST"


def test_report_with_nothing_flagged(setup):
    cfg, conn, run = setup
    s = run(0, call_ask_95=5.60)  # 95 reversal no longer profitable
    data = build_report_data(conn, s["scan_id"], cfg)
    assert data["targets"] == [] and "No trade clears the bar." in data["summary"]
    write_report(conn, s["scan_id"], cfg)


def _band_row(strike, cp, lo, hi, out):
    return {"strike": strike, "c_minus_p_mid": cp, "lower_bound": lo, "upper_bound": hi, "out_of_band": out,
            "pv_dividends": 0.0, "call_bid": 1.0, "call_ask": 1.05, "put_bid": 1.0, "put_ask": 1.05}


def test_band_note_all_inside():
    rows = [_band_row(100, 0.2, 0.0, 0.5, 0)]
    assert "Parity holds" in band_note(rows, 100.0, "TEST")[0]


def test_band_note_small_misses_above_edge_are_expected():
    # No dividends; every strike $0.03 over the top edge, spreads cost $0.10:
    # that's quote noise around exact European parity, not a timing problem.
    rows = [_band_row(k, 0.53, 0.0, 0.5, 1) for k in (90, 95, 100, 105, 110)]
    notes = " ".join(band_note(rows, 100.0, "TEST"))
    assert "5 of 5 strikes" in notes
    assert "Most misses are small" in notes
    assert "This is expected" in notes and "timing" not in notes


def test_band_note_spots_timing_when_every_strike_leans_far_one_way():
    # Every strike $0.30 over the edge -> options imply the stock is ~$0.30 higher
    rows = [_band_row(k, 0.80, 0.0, 0.5, 1) for k in (90, 95, 100, 105, 110)]
    notes = " ".join(band_note(rows, 100.0, "TEST"))
    assert "larger than the $0.10" in notes
    assert "timing" in notes and "$100.30" in notes


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_report_script_is_valid_javascript(setup, tmp_path):
    cfg, conn, run = setup
    s = run(0)
    html = write_report(conn, s["scan_id"], cfg).read_text()
    script = re.search(r"<script>(.*)</script>", html, re.S).group(1)
    js = tmp_path / "report.js"
    js.write_text(script)
    subprocess.run(["node", "--check", str(js)], check=True)


# ---------- outcome groups ----------

@pytest.mark.parametrize("real, mid, expected", [
    (67.0, 70.0, "target"),     # clears the $5 bar at bid/ask
    (5.0, 9.0, "target"),       # exactly on the bar counts
    (3.0, 9.0, "close"),        # profitable, but under the bar
    (-4.0, 12.0, "spread"),     # $12 at mid, a loss at bid/ask
    (-4.0, 2.0, "fair"),        # small edge at mid only
    (-40.0, -8.0, "fair"),      # no edge anywhere
])
def test_categorize(real, mid, expected):
    assert categorize(real, mid, 5.0) == expected


def test_moneyness_buckets():
    # 1.5% either side of a $100 stock is "near the money"
    assert moneyness(95, 100) == "itm_call"
    assert moneyness(98.6, 100) == "atm"
    assert moneyness(101.4, 100) == "atm"
    assert moneyness(105, 100) == "itm_put"


def test_every_strike_lands_in_exactly_one_group(setup):
    cfg, conn, run = setup
    s = run(0)
    data = build_report_data(conn, s["scan_id"], cfg)
    counts = {c["key"]: c["count"] for c in data["categories"]}
    # each priced row has one category; rejected ones come from the skipped table
    assert sum(counts.values()) == data["scan"]["seen"] == 5
    assert counts == {"target": 1, "close": 0, "spread": 1, "fair": 1, "rejected": 2}
    # 105 looks like about +$7.88 at mid but loses about $1.62 at bid/ask: the spread ate it
    by_strike = {r["strike"]: r["cat"] for r in data["rows"]}
    assert by_strike == {95.0: "target", 100.0: "fair", 105.0: "spread"}
    assert {k["strike"]: k["reason"] for k in data["skipped"]} == {90.0: "zero bid", 110.0: "low open interest"}
    assert "nobody is bidding for the call" in data["skipped"][0]["why"].lower()
    # the target row points at its dossier, and every row carries its own detail
    assert data["targets"][0]["row"] == next(r["id"] for r in data["rows"] if r["strike"] == 95.0)
    for r in data["rows"]:
        assert sum(st["value"] for st in r["build"][:-1]) == pytest.approx(r["real"], abs=1e-6)


def test_broken_stock_quote_skips_ticker(setup):
    # A $6.95-wide stock quote (what Yahoo returned for AAPL once) is a bad
    # quote, not a market: skip the ticker instead of pricing every strike off it.
    cfg, conn, run = setup
    s = run(0, bid=96.50, ask=103.45)
    assert s["pairs_seen"] == 0 and s["results"] == []
    assert "looks broken" in s["note"]
    data = build_report_data(conn, s["scan_id"], cfg)
    assert data["summary"].startswith("This TEST scan was skipped")
    write_report(conn, s["scan_id"], cfg)


def test_normal_stock_spread_is_fine(setup):
    cfg, conn, run = setup
    s = run(0, bid=100.00, ask=100.05)  # 0.05% wide: under the 0.1% limit
    assert s["pairs_seen"] == 5 and "broken" not in s["note"]
