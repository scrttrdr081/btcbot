"""Shared view handed to every strategy. Strategies do not touch the network."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal


@dataclass(frozen=True)
class SideBook:
    bids: tuple[tuple[Decimal, Decimal], ...]  # price, size, best first
    asks: tuple[tuple[Decimal, Decimal], ...]

    @property
    def bid(self) -> Decimal | None:
        return self.bids[0][0] if self.bids else None

    @property
    def ask(self) -> Decimal | None:
        return self.asks[0][0] if self.asks else None

    @property
    def ask_size(self) -> Decimal:
        return self.asks[0][1] if self.asks else Decimal("0")

    @property
    def bid_size(self) -> Decimal:
        return self.bids[0][1] if self.bids else Decimal("0")


@dataclass(frozen=True)
class Holding:
    size: Decimal
    cost: Decimal  # notional plus fees already paid

    @property
    def avg(self) -> Decimal | None:
        if self.size <= 0:
            return None
        return self.cost / self.size


@dataclass(frozen=True)
class MarketView:
    condition_id: str
    duration: str
    title: str
    tte_seconds: float
    elapsed_seconds: float
    price_to_beat: Decimal | None
    spot: Decimal | None
    spot_twap: Decimal | None
    sigma_per_sqrt_s: float
    lookback_seconds: int
    up: SideBook
    down: SideBook
    fee_rate: Decimal
    fee_exponent: Decimal
    tick: Decimal
    min_size: Decimal
    holdings: dict[str, Holding] = field(default_factory=dict)
    now_ms: int = 0
    sibling_duration: str | None = None
    sibling_up_mid: Decimal | None = None
    sibling_tte: float | None = None
    opened: bool = False

    def held(self, outcome: str) -> Holding:
        return self.holdings.get(outcome, Holding(Decimal("0"), Decimal("0")))


@dataclass(frozen=True)
class Intent:
    """A proposed paper order.

    ``max_price`` is the most a buy will pay, or the least a sell will accept.
    ``style`` is ``taker`` (cross the book) or ``maker`` (rest, back of queue).
    ``action`` is ``buy`` or ``sell``. Live routing is not an action this type can express.
    """

    outcome: str
    size: Decimal
    max_price: Decimal
    edge: Decimal | None
    model_prob: float | None
    reason: str
    action: str = "buy"
    style: str = "taker"


def sort_levels(
    raw: list[tuple[object, object]] | list[dict],
    *,
    descending: bool,
) -> tuple[tuple[Decimal, Decimal], ...]:
    levels: list[tuple[Decimal, Decimal]] = []
    for item in raw:
        if isinstance(item, dict):
            price = Decimal(str(item["price"]))
            size = Decimal(str(item["size"]))
        else:
            price = Decimal(str(item[0]))
            size = Decimal(str(item[1]))
        if size > 0 and price > 0:
            levels.append((price, size))
    levels.sort(key=lambda level: level[0], reverse=descending)
    return tuple(levels)
