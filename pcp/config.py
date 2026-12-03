"""Load config.yaml into a simple object."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class Config:
    tickers: list[str] = field(default_factory=lambda: ["SPY", "AAPL"])
    expiry_count: int = 4
    min_days_to_expiry: int = 2
    option_fee: float = 0.65
    stock_commission: float = 0.0
    borrow_rate: float = 0.005
    min_open_interest: int = 100
    max_spread_pct: float = 0.10
    max_stock_spread_pct: float = 0.001
    max_days_since_trade: float = 2
    min_profit: float = 5.0
    freshness_window_minutes: float = 15
    database: str = "paper_trades.db"
    report_html: bool = True
    reports_dir: str = "reports"


def load_config(path: str | Path = "config.yaml") -> Config:
    raw = yaml.safe_load(Path(path).read_text()) or {}
    exp = raw.get("expirations", {})
    costs = raw.get("costs", {})
    filt = raw.get("filters", {})
    d = Config()
    return Config(
        tickers=raw.get("tickers", d.tickers),
        expiry_count=exp.get("count", d.expiry_count),
        min_days_to_expiry=exp.get("min_days_to_expiry", d.min_days_to_expiry),
        option_fee=costs.get("option_fee", d.option_fee),
        stock_commission=costs.get("stock_commission", d.stock_commission),
        borrow_rate=costs.get("borrow_rate", d.borrow_rate),
        min_open_interest=filt.get("min_open_interest", d.min_open_interest),
        max_spread_pct=filt.get("max_spread_pct", d.max_spread_pct),
        max_stock_spread_pct=filt.get("max_stock_spread_pct", d.max_stock_spread_pct),
        max_days_since_trade=filt.get("max_days_since_trade", d.max_days_since_trade),
        min_profit=raw.get("min_profit", d.min_profit),
        freshness_window_minutes=raw.get("freshness_window_minutes", d.freshness_window_minutes),
        database=raw.get("database", d.database),
        report_html=raw.get("report_html", d.report_html),
        reports_dir=raw.get("reports_dir", d.reports_dir),
    )
