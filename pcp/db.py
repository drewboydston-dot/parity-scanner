"""SQLite storage. One file holds every scan and every opportunity checked."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (
    id              INTEGER PRIMARY KEY,
    scanned_at      TEXT NOT NULL,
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
    note            TEXT
);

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
    lower_bound REAL, upper_bound REAL, c_minus_p_mid REAL
);
"""


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn
