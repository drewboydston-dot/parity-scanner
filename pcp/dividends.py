"""Estimate upcoming dividends.

Yahoo gives us *past* dividends (dates and amounts) and sometimes the next
declared ex-dividend date. Companies don't announce dividends far ahead, so
for anything not yet declared we project forward: assume the same spacing
between payments as recently, and the same amount as the last one.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass(frozen=True)
class ExpectedDividend:
    ex_date: datetime
    amount: float
    source: str  # "declared" or "projected"


def project_dividends(
    past: list[tuple[datetime, float]],
    now: datetime,
    horizon: datetime,
    declared_ex_date: datetime | None = None,
) -> list[ExpectedDividend]:
    """Expected dividends with ex-dates between now and horizon.

    past: (ex_date, amount) pairs, oldest first.
    declared_ex_date: next ex-date if the company has announced it.
    """
    if not past:
        return []
    last_date, last_amount = past[-1]

    recent = [d for d, _ in past[-5:]]
    if len(recent) >= 2:
        gaps = [(b - a).days for a, b in zip(recent, recent[1:])]
        gap = timedelta(days=round(sum(gaps) / len(gaps)))
    else:
        gap = timedelta(days=91)  # assume quarterly

    out: list[ExpectedDividend] = []
    next_date = last_date + gap
    if declared_ex_date is not None and declared_ex_date > last_date:
        if now < declared_ex_date <= horizon:
            out.append(ExpectedDividend(declared_ex_date, last_amount, "declared"))
        next_date = declared_ex_date + gap

    # Skip projected dates already in the past (we'd have seen them in `past`
    # if they'd happened, so the schedule probably slipped; roll forward).
    while next_date <= now:
        next_date += gap
    while next_date <= horizon:
        out.append(ExpectedDividend(next_date, last_amount, "projected"))
        next_date += gap
    return out
