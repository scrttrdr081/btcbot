"""Polymarket taker fees for the BTC 5m and 15m markets.

Official formula (docs.polymarket.com/trading/fees), confirmed on the live
market object as feeSchedule.rate = 0.05, exponent = 1, takerOnly = true:

    fee = shares × rate × [price × (1 − price)] ^ exponent

Rounded half-up to 0.00001 USDC. Anything that rounds below that is zero.
Makers pay nothing. This simulator is a taker, so it pays the full fee and
does not credit maker or taker rebates.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

QUANTUM = Decimal("0.00001")
# Category fallback when a market object has no feeSchedule. Live BTC 5m/15m
# markets on 2026-12-01 returned rate 0.05. The CLOB /fee-rate field base_fee
# was 1000 on those same tokens; that flag means "fees on", not a 10% rate.
BTC_UPDOWN_TAKER_RATE = Decimal("0.05")


def taker_fee(
    shares: Decimal,
    price: Decimal,
    rate: Decimal = BTC_UPDOWN_TAKER_RATE,
    exponent: Decimal = Decimal(1),
) -> Decimal:
    shares = Decimal(shares)
    price = Decimal(price)
    rate = Decimal(rate)
    exponent = Decimal(exponent)
    if shares <= 0 or rate <= 0 or price <= 0 or price >= 1:
        return Decimal("0")
    base = price * (Decimal(1) - price)
    if base <= 0:
        return Decimal("0")
    raw = shares * rate * (base ** exponent)
    rounded = raw.quantize(QUANTUM, rounding=ROUND_HALF_UP)
    if rounded < QUANTUM:
        return Decimal("0")
    return rounded
