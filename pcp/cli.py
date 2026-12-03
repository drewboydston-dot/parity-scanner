"""Command-line entry point: python -m pcp <command>."""

from __future__ import annotations

import argparse
import sys
from collections import Counter

import pandas as pd

from . import db, market
from .config import load_config
from .report import write_report
from .scan import scan_ticker


def cmd_scan(args, cfg) -> int:
    tickers = args.tickers or cfg.tickers
    conn = db.connect(cfg.database)
    irx, r = market.risk_free_rate()
    print(f"Risk-free rate: ^IRX {irx:.3f}% -> {r:.4%} continuous")
    print(f"Filters: OI >= {cfg.min_open_interest}, spread <= {cfg.max_spread_pct:.0%}, "
          f"traded within {cfg.max_days_since_trade}d; flag if profit >= ${cfg.min_profit:.2f}/position\n")

    for ticker in tickers:
        s = scan_ticker(cfg, ticker, conn, irx, r)
        st = s["stock"]
        print(f"=== {ticker}  bid {st.bid:.2f} / ask {st.ask:.2f}  [{st.market_state}]  scan #{s['scan_id']}")
        if s["note"]:
            print(f"  NOTE: {s['note']}")
        rej = Counter(x.reason for x in s["skipped"])
        print(f"  strike pairs seen: {s['pairs_seen']}, passed filters: {len(s['results'])}"
              + (f"  (rejected: {', '.join(f'{k} {v}' for k, v in rej.most_common())})" if rej else ""))
        print(f"  flagged: {s['flagged']}, confirmed fresh: {s['confirmed']}, "
              f"parity-band violations at mid: {s['band_violations']}")
        print(f"  would be flagged using mid prices: {s['mid_flagged']}  "
              f"(edge vanished at bid/ask: {s['vanished']})")
        if cfg.report_html:
            path = write_report(conn, s["scan_id"], cfg)
            print(f"  report: {path}  (also {path.parent / 'latest.html'})")
        if not s["results"]:
            print()
            continue
        df = pd.DataFrame([vars(p) for p in s["results"]])
        df = df.sort_values("best_profit", ascending=False).head(args.top)
        show = pd.DataFrame({
            "expiry": df.expiry,
            "strike": df.strike,
            "call b/a": df.call_bid.map("{:.2f}".format) + "/" + df.call_ask.map("{:.2f}".format),
            "put b/a": df.put_bid.map("{:.2f}".format) + "/" + df.put_ask.map("{:.2f}".format),
            "conv $": df.conversion_profit.round(2),
            "rev $": df.reversal_profit.round(2),
            "best mid $": df[["conversion_mid", "reversal_mid"]].max(axis=1).round(2),
            "div": df.dividend_source,
            "flag": df.flagged.map({1: "YES", 0: ""}),
            "fresh": df.freshness.fillna(""),
            "early-ex": df.early_exercise_risk.map({1: "RISK", 0: ""}),
        })
        print(f"  top {len(show)} by profit at bid/ask ($ per position, after costs):")
        print("  " + show.to_string(index=False).replace("\n", "\n  "))
        print()
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pcp", description="Put-call parity scanner with paper trading")
    ap.add_argument("--config", default="config.yaml")
    sub = ap.add_subparsers(dest="command", required=True)
    sp = sub.add_parser("scan", help="find parity violations")
    sp.add_argument("--tickers", nargs="+", help="override tickers from config")
    sp.add_argument("--top", type=int, default=10, help="rows to show per ticker")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    if args.command == "scan":
        return cmd_scan(args, cfg)
    return 1


if __name__ == "__main__":
    sys.exit(main())
