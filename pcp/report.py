"""Build the HTML scan report: one self-contained page per ticker per scan.

Python collects every number from the database and writes the plain-English
text. The HTML template (templates/report.html) only draws it, so the page
never shows a number this scan didn't produce.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Config
from .freshness import CONFIRMED, FROZEN

NY = ZoneInfo("America/New_York")
TEMPLATE = Path(__file__).parent / "templates" / "report.html"
MONTHS = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()


def money(v: float) -> str:
    return ("−$" if v < 0 else "+$") + f"{abs(v):,.2f}"


def short_date(iso: str) -> str:
    return f"{MONTHS[int(iso[5:7]) - 1]} {iso[8:10]}"


def et_time(iso_utc: str) -> datetime:
    return datetime.fromisoformat(iso_utc).astimezone(NY)


# ---------- per-row pieces ----------

def profit_build(row: dict, rate: float) -> list[dict]:
    """The steps that add up to a trade's profit, in $ per position.

    Conversion: (PV(K) - cost today) + dividends collected - fees
    Reversal:   (cash today - PV(K)) - dividends owed - borrow - fees
    """
    T = row["years_to_expiry"]
    pv_k = row["strike"] * math.exp(-rate * T)
    div = row["pv_dividends"] * 100
    steps = []
    if row["best_strategy"] == "conversion":
        cost = row["stock_ask"] + row["put_ask"] - row["call_bid"]
        steps.append({"label": "Strike value − cost today", "value": (pv_k - cost) * 100,
                      "help": f"PV of {row['strike']:g} = {pv_k:.3f}; cost = stock ask + put ask − call bid = {cost:.2f}"})
        if div:
            steps.append({"label": "Dividends collected", "value": div, "help": "present value of dividends before expiry"})
    else:
        cash = row["stock_bid"] + row["put_bid"] - row["call_ask"]
        steps.append({"label": "Cash today − strike value", "value": (cash - pv_k) * 100,
                      "help": f"cash = stock bid + put bid − call ask = {cash:.2f}; PV of {row['strike']:g} = {pv_k:.3f}"})
        if div:
            steps.append({"label": "Dividends owed", "value": -div, "help": "you pay these to the share lender"})
        steps.append({"label": "Borrow fee", "value": -row["borrow"], "help": "cost of borrowing the 100 shares"})
    steps.append({"label": "Fees", "value": -row["fees"], "help": "commissions on the two option contracts"})
    steps.append({"label": "Net profit", "value": row["best_profit"], "help": "", "total": True})
    return steps


def legs(row: dict) -> list[dict]:
    k = f"{row['strike']:g}"
    if row["best_strategy"] == "conversion":
        return [{"side": "BUY", "what": "100 shares", "price": row["stock_ask"]},
                {"side": "BUY", "what": f"1 put · {k}", "price": row["put_ask"]},
                {"side": "SELL", "what": f"1 call · {k}", "price": row["call_bid"]}]
    return [{"side": "SHORT", "what": "100 shares", "price": row["stock_bid"]},
            {"side": "SELL", "what": f"1 put · {k}", "price": row["put_bid"]},
            {"side": "BUY", "what": f"1 call · {k}", "price": row["call_ask"]}]


def checks(row: dict, scan: dict, prev: dict | None, cfg: Config) -> list[dict]:
    """Pre-trade checklist. ok: True = pass, False = problem, None = information."""
    out = [{"ok": row["best_profit"] >= cfg.min_profit,
            "text": f"Profit {money(row['best_profit'])} clears the ${cfg.min_profit:.2f} bar at bid/ask"}]
    if row["pv_dividends"]:
        who = "you collect it" if row["best_strategy"] == "conversion" else "you owe it to the share lender"
        out.append({"ok": None, "text": f"Dividend before expiry ({row['dividend_source']}, worth "
                    f"${row['pv_dividends']:.2f}/share today): {who}. Already counted in the profit."})
    else:
        out.append({"ok": True, "text": "No dividend expected before expiry"})
    if row["best_strategy"] == "conversion":
        out.append({"ok": not row["early_exercise_risk"], "text":
                    "Short call could be assigned early before the ex-dividend date, and you'd lose the dividend"
                    if row["early_exercise_risk"] else "Low risk of the short call being assigned early"})
    else:
        out.append({"ok": not row["early_exercise_risk"], "text":
                    "Short put is deep in the money and could be assigned early"
                    if row["early_exercise_risk"] else "Low risk of the short put being assigned early"})
    status = row["freshness"]
    leg = "call" if row["strike"] < scan["stock_mid"] else "put"
    if status == CONFIRMED:
        out.append({"ok": True, "text": f"Quotes moved since scan #{prev['scan_id']} and the profit held"})
    elif status == FROZEN:
        out.append({"ok": False, "text": f"{scan['ticker']} moved since scan #{prev['scan_id']}, but the "
                    f"in-the-money {leg} quote didn't change at all. Stale quote."})
    elif prev is not None:
        out.append({"ok": None, "text": f"Nothing moved since scan #{prev['scan_id']}, so freshness can't be judged yet"})
    else:
        out.append({"ok": None, "text": f"No usable quote for this strike in a scan from the last "
                    f"{cfg.freshness_window_minutes:g} minutes. Run scan again to confirm."})
    if scan["market_state"] != "REGULAR":
        out.append({"ok": False, "text": f"Market state is {scan['market_state']}: quotes may be stale"})
    return out


def compare(row: dict, prev: dict | None, prev_scan: dict | None) -> dict | None:
    if prev is None:
        return None
    fields = [("Stock bid", "stock_bid"), ("Stock ask", "stock_ask"), ("Call bid", "call_bid"),
              ("Call ask", "call_ask"), ("Put bid", "put_bid"), ("Put ask", "put_ask")]
    return {"prev_scan": prev["scan_id"],
            "prev_time": et_time(prev_scan["scanned_at"]).strftime("%H:%M:%S") if prev_scan else "",
            "rows": [{"label": lab, "prev": prev[f], "now": row[f]} for lab, f in fields]}


# ---------- whole-scan text ----------

def summary_text(d: dict) -> str:
    s = d["scan"]
    parts = []
    if "skipped" in s["note"]:
        return f"This {s['ticker']} scan was skipped: the {s['note']}."
    if s["market_state"] != "REGULAR":
        parts.append(f"The market was {s['market_state'].lower()} at scan time, so quotes may be stale.")
    exp = ", ".join(short_date(e).title() for e in s["expiries"]) or "no expirations"
    parts.append(f"We checked {s['seen']} {s['ticker']} strike pairs across {exp}.")
    if s["seen"]:
        top = max(d["rejects"], key=lambda r: r["count"]) if d["rejects"] else None
        rej = f" Most of the rest were thrown out for {top['reason']}." if top else ""
        parts.append(f"{s['usable']} had quotes good enough to use.{rej}")
    if s["usable"]:
        parts.append(f"Using mid prices, {s['mid_flagged']} looked worth at least ${s['min_profit']:.0f}. "
                     f"Using the bid and ask you could really trade at, {s['flagged']} did.")
    if s["flagged"] == 0:
        parts.append("No trade clears the bar.")
    elif s["confirmed"] == s["flagged"]:
        parts.append(f"All {s['flagged']} passed the freshness check against the previous scan.")
    else:
        frozen = sum(1 for t in d["targets"] if t["freshness"] == FROZEN)
        unconf = s["flagged"] - s["confirmed"] - frozen
        bits = []
        if frozen:
            bits.append(f"{frozen} had a frozen quote")
        if unconf:
            bits.append(f"{unconf} couldn't be confirmed yet")
        parts.append(f"Of those, {s['confirmed']} confirmed; {' and '.join(bits)}.")
    return " ".join(parts)


def band_note(rows: list[dict], stock_mid: float, ticker: str) -> list[str]:
    """Plain-English reading of the parity band chart."""
    n = len(rows)
    if not n:
        return ["No strike pairs passed the filters, so there's nothing to plot."]
    below = [r for r in rows if r["out_of_band"] == -1]
    above = [r for r in rows if r["out_of_band"] == 1]
    if not below and not above:
        return [f"All {n} strikes sit inside their band at mid prices. Parity holds everywhere: no violations even before costs."]
    out = len(below) + len(above)
    notes = [f"{out} of {n} strikes sit outside their band at mid prices "
             f"({len(below)} below, {len(above)} above). Below the band, a reversal would profit before costs; "
             f"above it, a conversion would."]

    # How far outside, compared with what it costs to cross the spread?
    miss = sorted([r["lower_bound"] - r["c_minus_p_mid"] for r in below] + [r["c_minus_p_mid"] - r["upper_bound"] for r in above])
    spread = sorted((r["call_ask"] - r["call_bid"]) + (r["put_ask"] - r["put_bid"]) for r in rows)
    med_miss, med_spread = miss[len(miss) // 2], spread[len(spread) // 2]
    if med_miss < med_spread:
        notes.append(f"Most misses are small: the typical one is ${med_miss:.2f} per share outside the range, less than "
                     f"the ${med_spread:.2f} it typically costs to cross the call and put spreads. That's why they "
                     f"vanish once you trade at bid/ask.")
    else:
        notes.append(f"The typical miss is ${med_miss:.2f} per share outside the range, larger than the ${med_spread:.2f} "
                     f"typical cost of crossing the spreads. Check these strikes on the Targets page.")

    # Every strike leaning the same way points at timing, not at individual options.
    # European parity gives the stock price the options imply: S* = C - P + PV(K) + PV(div).
    # The upper bound is S - PV(K), so S* - S = (C - P) - upper + PV(div).
    one_side = max(len(below), len(above)) / out
    offsets = sorted(r["c_minus_p_mid"] - r["upper_bound"] + r["pv_dividends"] for r in rows)
    off = offsets[len(offsets) // 2]
    if out >= 3 and one_side >= 0.8 and abs(off) >= max(0.05, med_spread / 2):
        side = "above" if len(above) > len(below) else "below"
        notes.append(f"Nearly all of them sit {side} the range. Taken together, the option prices imply {ticker} "
                     f"≈ ${stock_mid + off:,.2f}, about ${abs(off):.2f} {'higher' if off > 0 else 'lower'} than the "
                     f"${stock_mid:,.2f} stock quote used. When every strike leans the same way, the likely cause is "
                     f"timing: the stock and option quotes were captured at different moments (Yahoo's option quotes "
                     f"can lag). Treat it as a data warning, not free money.")
        return notes
    no_divs = all(not r["pv_dividends"] for r in rows)
    if no_divs and len(above) >= 3 and len(above) / out >= 0.8:
        notes.append("This is expected. With no dividend before expiry, nobody gains by exercising a call early, so "
                     "call − put should sit right on the top edge of the range (that edge is the exact European parity "
                     "value). Tiny differences in quotes push about half the strikes a few cents over the edge. The "
                     f"option prices as a whole agree with the {ticker} quote to within ${abs(off):.2f}.")
        return notes

    itm_call_below = [r for r in below if r["strike"] < stock_mid]
    itm_put_above = [r for r in above if r["strike"] > stock_mid]
    if len(below) >= 3 and len(itm_call_below) / len(below) >= 0.7:
        notes.append(f"{len(itm_call_below)} of the {len(below)} below-band strikes are under the stock price, where "
                     f"the call is deep in the money. Those calls look too cheap compared with {ticker} itself. The "
                     f"usual cause is call quotes lagging the stock, which is the same problem the freshness check "
                     f"catches. Treat it as a data warning, not free money.")
    elif len(above) >= 3 and len(itm_put_above) / len(above) >= 0.7:
        notes.append(f"{len(itm_put_above)} of the {len(above)} above-band strikes are over the stock price, where "
                     f"the put is deep in the money. Those puts look too cheap compared with {ticker}. The usual cause "
                     f"is put quotes lagging the stock. Treat it as a data warning, not free money.")
    else:
        notes.append("The outliers don't cluster on one side of the stock price, so there's no single obvious data problem.")
    return notes


# ---------- categories ----------

# Every strike pair lands in exactly one of these, checked in this order.
CATEGORIES = [
    {"key": "target", "name": "Targets", "blurb": "Clear the profit bar at real bid/ask prices"},
    {"key": "close", "name": "Close calls", "blurb": "Profitable at bid/ask, but under the bar"},
    {"key": "spread", "name": "Spread ate it", "blurb": "Worth the bar at mid, a loss at bid/ask"},
    {"key": "fair", "name": "Fairly priced", "blurb": "No real edge, even before the spread"},
    {"key": "rejected", "name": "Rejected", "blurb": "Failed a quote-quality filter, never priced"},
]

MONEYNESS = [
    {"key": "itm_call", "name": "Calls deep in the money", "blurb": "Strike well below the stock price"},
    {"key": "atm", "name": "Near the money", "blurb": "Strike within 1.5% of the stock price"},
    {"key": "itm_put", "name": "Puts deep in the money", "blurb": "Strike well above the stock price"},
]

REASON_TEXT = {
    "zero bid": "nobody is bidding for the {leg}",
    "bad ask": "the {leg} has no usable ask price",
    "low open interest": "the {leg} has fewer than {min_oi} open contracts",
    "wide spread": "the {leg}'s bid/ask spread is wider than {spread:g}% of its price",
    "stale": "the {leg} hasn't traded in the last {days} days",
}


def categorize(real: float, mid: float, min_profit: float) -> str:
    """Sort a priced strike pair into one outcome bucket ($ per position)."""
    if real >= min_profit:
        return "target"
    if real > 0:
        return "close"
    if mid >= min_profit:
        return "spread"
    return "fair"


def moneyness(strike: float, stock: float, band: float = 0.015) -> str:
    if strike < stock * (1 - band):
        return "itm_call"
    if strike > stock * (1 + band):
        return "itm_put"
    return "atm"


def why_text(cat: str, real: float, mid: float, min_profit: float, freshness: str | None = None) -> str:
    if cat == "target":
        return f"Clears the ${min_profit:.2f} bar at bid/ask. Freshness: {freshness or 'UNCONFIRMED'}."
    if cat == "close":
        return f"Profitable at bid/ask, but ${min_profit - real:.2f} short of the ${min_profit:.2f} bar."
    if cat == "spread":
        return f"Looked like {money(mid)} at mid; crossing the spread cost ${mid - real:.2f}."
    if mid > 0:
        return f"Only {money(mid)} at mid, and that disappears once you cross the spread."
    return "No edge even at mid prices: the options are priced in line with parity."


def reject_text(reason: str, leg: str | None, cfg: Config) -> str:
    tmpl = REASON_TEXT.get(reason)
    if not tmpl:
        return reason
    return tmpl.format(leg=leg or "option", min_oi=cfg.min_open_interest,
                       spread=cfg.max_spread_pct * 100, days=cfg.max_days_since_trade).capitalize() + "."


# ---------- assembly ----------

def build_report_data(conn, scan_id: int, cfg: Config) -> dict:
    scan = dict(conn.execute("SELECT * FROM scans WHERE id = ?", (scan_id,)).fetchone())
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM opportunities WHERE scan_id = ? ORDER BY expiry, strike", (scan_id,))]
    skipped = [dict(r) for r in conn.execute(
        "SELECT expiry, strike, leg, reason FROM skipped WHERE scan_id = ? ORDER BY expiry, strike", (scan_id,))]
    rejects = Counter(r["reason"] for r in skipped)
    t = et_time(scan["scanned_at"])
    stock_mid = (scan["stock_bid"] + scan["stock_ask"]) / 2
    expiries = sorted({r["expiry"] for r in rows} | {r["expiry"] for r in skipped})
    s = {
        "id": scan_id, "ticker": scan["ticker"], "market_state": scan["market_state"] or "UNKNOWN",
        "time": t.strftime("%H:%M:%S ET"), "date": t.strftime("%d %b %Y").upper(),
        "stock_bid": scan["stock_bid"], "stock_ask": scan["stock_ask"], "stock_mid": stock_mid,
        "rate_pct": (scan["rate"] or 0) * 100, "irx": scan["irx_quote"],
        "seen": scan["pairs_seen"] or 0, "usable": scan["pairs_usable"] or 0,
        "mid_flagged": scan["mid_flagged"] or 0, "flagged": scan["flagged"] or 0,
        "confirmed": scan["confirmed"] or 0, "vanished": scan["edge_vanished"] or 0,
        "band_violations": scan["band_violations"] or 0, "note": scan["note"] or "",
        "min_profit": cfg.min_profit, "option_fee": cfg.option_fee, "borrow_pct": cfg.borrow_rate * 100,
        "window_min": cfg.freshness_window_minutes, "min_oi": cfg.min_open_interest,
        "max_spread_pct": cfg.max_spread_pct * 100, "stale_days": cfg.max_days_since_trade,
        "expiries": expiries,
    }

    def mid_best(r):
        return max(r["conversion_mid"], r["reversal_mid"])

    ids = {r["id"]: i for i, r in enumerate(rows)}
    targets = []
    for r in sorted((r for r in rows if r["flagged"]), key=lambda r: -r["best_profit"]):
        prev = prev_scan = None
        if r["prev_opportunity_id"]:
            prev = dict(conn.execute("SELECT * FROM opportunities WHERE id = ?", (r["prev_opportunity_id"],)).fetchone())
            prev_scan = dict(conn.execute("SELECT * FROM scans WHERE id = ?", (prev["scan_id"],)).fetchone())
        targets.append({
            "row": ids[r["id"]],
            "expiry": r["expiry"], "strike": r["strike"], "strategy": r["best_strategy"],
            "profit": r["best_profit"], "mid": mid_best(r), "freshness": r["freshness"] or "UNCONFIRMED",
            "legs": legs(r), "build": profit_build(r, scan["rate"]), "checks": checks(r, s, prev, cfg),
            "compare": compare(r, prev, prev_scan),
        })

    out_rows = []
    for i, r in enumerate(rows):
        mid, real = mid_best(r), r["best_profit"]
        cat = categorize(real, mid, cfg.min_profit)
        fresh = (r["freshness"] or "UNCONFIRMED") if cat == "target" else None
        out_rows.append({
            "id": i, "expiry": r["expiry"], "strike": r["strike"], "strategy": r["best_strategy"],
            "real": real, "mid": mid, "conv": r["conversion_profit"], "rev": r["reversal_profit"],
            "cb": r["call_bid"], "ca": r["call_ask"], "pb": r["put_bid"], "pa": r["put_ask"],
            "cp": r["c_minus_p_mid"], "lo": r["lower_bound"], "hi": r["upper_bound"],
            "out": r["out_of_band"] or 0, "flag": bool(r["flagged"]), "fresh": fresh,
            "cat": cat, "money": moneyness(r["strike"], stock_mid),
            "why": why_text(cat, real, mid, cfg.min_profit, fresh),
            "legs": legs(r), "build": profit_build(r, scan["rate"]),
            "early": bool(r["early_exercise_risk"]), "pv_div": r["pv_dividends"] or 0.0,
            "div_source": r["dividend_source"] or "none",
        })

    out_skipped = [{
        "expiry": k["expiry"], "strike": k["strike"], "leg": k["leg"], "reason": k["reason"],
        "money": moneyness(k["strike"], stock_mid), "why": reject_text(k["reason"], k["leg"], cfg),
    } for k in skipped]

    cat_counts = Counter(r["cat"] for r in out_rows)
    cat_counts["rejected"] = len(out_skipped)

    near = sorted((r for r in rows if not r["flagged"]), key=lambda r: -r["best_profit"])[:6]
    n = len(rows)
    avg_mid = sum(mid_best(r) for r in rows) / n if n else 0.0
    avg_real = sum(r["best_profit"] for r in rows) / n if n else 0.0
    data = {
        "scan": s,
        "categories": [dict(c, count=cat_counts.get(c["key"], 0)) for c in CATEGORIES],
        "moneyness": MONEYNESS,
        "rejects": [{"reason": k, "count": v} for k, v in rejects.most_common()],
        "edge": {"avg_mid": avg_mid, "avg_real": avg_real, "spread": avg_mid - avg_real, "n": n},
        "rows": out_rows,
        "skipped": out_skipped,
        "targets": targets,
        "near": [{
            "row": ids[r["id"]],
            "expiry": r["expiry"], "strike": r["strike"], "strategy": r["best_strategy"],
            "cb": r["call_bid"], "ca": r["call_ask"], "pb": r["put_bid"], "pa": r["put_ask"],
            "mid": mid_best(r), "real": r["best_profit"],
        } for r in near],
        "band_counts": {"below": sum(r["out_of_band"] == -1 for r in rows), "above": sum(r["out_of_band"] == 1 for r in rows),
                        "inside": sum((r["out_of_band"] or 0) == 0 for r in rows)},
        "band_note": band_note(rows, stock_mid, scan["ticker"]),
    }
    data["summary"] = summary_text(data)
    return data


def render_html(data: dict) -> str:
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    title = f"{data['scan']['ticker']} Scan #{data['scan']['id']}"
    return TEMPLATE.read_text().replace("__TITLE__", title).replace("/*__REPORT__*/null", payload)


def write_report(conn, scan_id: int, cfg: Config) -> Path:
    data = build_report_data(conn, scan_id, cfg)
    out_dir = Path(cfg.reports_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    html = render_html(data)
    path = out_dir / f"scan-{scan_id}-{data['scan']['ticker']}.html"
    path.write_text(html)
    (out_dir / "latest.html").write_text(html)
    return path
