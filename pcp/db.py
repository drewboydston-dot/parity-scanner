"""SQLite storage. One file holds every scan and every strike pair checked."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (
    id              INTEGER PRIMARY KEY,
    scanned_at      TEXT NOT NULL,     -- UTC, ISO format
    ticker          TEXT NOT NULL,
    market_state    TEXT,
    stock_bid       REAL,
    stock_ask       REAL,
    irx_quote       REAL,
    rate            REAL,
    pairs_seen      INTEGER,
    pairs_usable    INTEGER,
    flagged         INTEGER,
    mid_flagged     INTEGER,   -- would be flagged using mid prices
    edge_vanished   INTEGER,   -- flagged at mid but NOT at bid/ask
    confirmed       INTEGER,   -- flagged AND freshness = CONFIRMED
    band_violations INTEGER,   -- strikes whose call - put (mid) sits outside the American band
    note            TEXT
);

-- Strike pairs that passed the filters, with all the math.
CREATE TABLE IF NOT EXISTS opportunities (
    id               INTEGER PRIMARY KEY,
    scan_id          INTEGER NOT NULL REFERENCES scans(id),
    ticker           TEXT NOT NULL,
    expiry           TEXT NOT NULL,
    strike           REAL NOT NULL,
    years_to_expiry  REAL,
    stock_bid REAL, stock_ask REAL,
    call_bid REAL, call_ask REAL,
    put_bid  REAL, put_ask  REAL,
    call_symbol TEXT, put_symbol TEXT,
    pv_dividends     REAL,
    dividend_source  TEXT,
    conversion_profit REAL,
    reversal_profit   REAL,
    conversion_mid    REAL,
    reversal_mid      REAL,
    best_strategy     TEXT,      -- 'conversion' or 'reversal'
    best_profit       REAL,
    flagged           INTEGER,   -- 1 if best_profit >= min_profit
    early_exercise_risk INTEGER,
    lower_bound REAL, upper_bound REAL, c_minus_p_mid REAL,
    fees REAL,                   -- $ per position
    borrow REAL,                 -- $ per position, only charged on reversals
    out_of_band INTEGER,         -- -1 below the band, 0 inside, 1 above
    freshness TEXT,              -- CONFIRMED / FROZEN / UNCONFIRMED (flagged rows only)
    prev_opportunity_id INTEGER  -- same strike in the scan used for the freshness check
);

-- Strike pairs the filters threw out, and why.
CREATE TABLE IF NOT EXISTS skipped (
    id       INTEGER PRIMARY KEY,
    scan_id  INTEGER NOT NULL REFERENCES scans(id),
    ticker   TEXT NOT NULL,
    expiry   TEXT NOT NULL,
    strike   REAL NOT NULL,
    leg      TEXT,               -- 'call' or 'put': the first leg that failed
    reason   TEXT NOT NULL
);
"""

# Columns added after the first version. Older databases get them on connect.
ADDED_COLUMNS = {
    "scans": {"confirmed": "INTEGER", "band_violations": "INTEGER"},
    "opportunities": {
        "fees": "REAL", "borrow": "REAL", "out_of_band": "INTEGER",
        "freshness": "TEXT", "prev_opportunity_id": "INTEGER",
    },
}


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    for table, cols in ADDED_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, typ in cols.items():
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")
    conn.commit()
    return conn
