"""Turn the 13-week T-bill quote (^IRX) into a continuous interest rate."""

from __future__ import annotations

import math

TBILL_DAYS = 91


def irx_to_continuous(irx_quote: float, days: int = TBILL_DAYS) -> float:
    """Convert ^IRX (a bank discount yield in percent, e.g. 4.20) to a continuous rate.

    T-bills don't pay interest; you buy them below $1 and get $1 at maturity.
    The "discount yield" quote is a money-market convention:
        price = 1 - d * days / 360
    Our formulas use e^(-rT), so we solve price = e^(-r * days/365) for r:
        r = -ln(price) / (days / 365)
    """
    d = irx_quote / 100.0
    price = 1.0 - d * days / 360.0
    if price <= 0:
        raise ValueError(f"Nonsense T-bill quote: {irx_quote}")
    return -math.log(price) / (days / 365.0)
