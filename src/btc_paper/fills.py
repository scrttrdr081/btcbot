"""Taker fills against a recorded book.

A buy lifts asks up to max_price. Size that is not on the book is not
invented. A fill smaller than the market minimum is rejected. The fee is
charged per price level, then summed. Latency is the caller's job: pass the
book from the later snapshot, not the book the strategy just looked at.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from btc_paper.fees import taker_fee


@dataclass(frozen=True)
class LegFill:
    price: Decimal
    size: Decimal
    notional: Decimal
    fee: Decimal


@dataclass(frozen=True)
class FillResult:
    status: str  # filled, partial, rejected
    legs: tuple[LegFill, ...]
    reason: str

    @property
    def size(self) -> Decimal:
        return sum((leg.size for leg in self.legs), Decimal("0"))

    @property
    def notional(self) -> Decimal:
        return sum((leg.notional for leg in self.legs), Decimal("0"))

    @property
    def fee(self) -> Decimal:
        return sum((leg.fee for leg in self.legs), Decimal("0"))

    @property
    def avg_price(self) -> Decimal | None:
        if self.size <= 0:
            return None
        return self.notional / self.size


def simulate_buy(
    asks: tuple[tuple[Decimal, Decimal], ...] | list[tuple[Decimal, Decimal]],
    size: Decimal,
    max_price: Decimal,
    *,
    fee_rate: Decimal,
    fee_exponent: Decimal,
    min_size: Decimal,
) -> FillResult:
    if size <= 0:
        return FillResult("rejected", (), "size is zero")
    remaining = size
    legs: list[LegFill] = []
    for price, available in asks:
        if remaining <= 0:
            break
        if price > max_price:
            break
        take = min(remaining, available)
        if take <= 0:
            continue
        notional = price * take
        fee = taker_fee(take, price, fee_rate, fee_exponent)
        legs.append(LegFill(price=price, size=take, notional=notional, fee=fee))
        remaining -= take
    filled = sum((leg.size for leg in legs), Decimal("0"))
    if filled <= 0:
        return FillResult("rejected", (), "no size at or under the max price")
    if filled < min_size:
        return FillResult("rejected", (), f"fill {filled} is under the minimum {min_size}")
    status = "filled" if filled + Decimal("0.0000001") >= size else "partial"
    return FillResult(status, tuple(legs), status)


def simulate_sell(
    bids: tuple[tuple[Decimal, Decimal], ...] | list[tuple[Decimal, Decimal]],
    size: Decimal,
    min_price: Decimal,
    *,
    fee_rate: Decimal,
    fee_exponent: Decimal,
    min_size: Decimal,
) -> FillResult:
    """Hit bids at or above min_price. Same partial-fill and minimum rules as a buy."""
    if size <= 0:
        return FillResult("rejected", (), "size is zero")
    remaining = size
    legs: list[LegFill] = []
    for price, available in bids:
        if remaining <= 0:
            break
        if price < min_price:
            break
        take = min(remaining, available)
        if take <= 0:
            continue
        notional = price * take
        fee = taker_fee(take, price, fee_rate, fee_exponent)
        legs.append(LegFill(price=price, size=take, notional=notional, fee=fee))
        remaining -= take
    filled = sum((leg.size for leg in legs), Decimal("0"))
    if filled <= 0:
        return FillResult("rejected", (), "no bid at or above the limit")
    if filled < min_size:
        return FillResult("rejected", (), f"fill {filled} is under the minimum {min_size}")
    status = "filled" if filled + Decimal("0.0000001") >= size else "partial"
    return FillResult(status, tuple(legs), status)


def maker_bid_traded_through(
    our_price: Decimal,
    best_bid: Decimal | None,
    best_ask: Decimal | None,
) -> bool:
    """Back-of-queue rule.

    A resting bid fills only when the market trades through it: the best bid
    is now strictly below our price, or the best ask has crossed down to it.
    A shrink of the size at our price is not a fill. Those shares can be
    cancels, and a late joiner would not have been hit.
    """
    if best_bid is not None and best_bid < our_price:
        return True
    if best_ask is not None and best_ask <= our_price:
        return True
    return False
