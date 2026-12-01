"""Apply strategy intents to a later order book and persist the result."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from btc_paper.collector import TrackedMarket
from btc_paper.db import Database
from btc_paper.fills import simulate_buy
from btc_paper.risk import RiskConfig
from btc_paper.types import Holding, Intent, MarketView, SideBook


def make_view(
    market: TrackedMarket,
    spot: Decimal | None,
    spot_twap: float | None,
    sigma: float,
    _source: str,
    holdings: dict[str, Holding],
    now_ms: int,
) -> MarketView:
    now_s = now_ms / 1000
    return MarketView(
        condition_id=market.condition_id,
        duration=market.duration,
        title=market.title,
        tte_seconds=market.end_ts - now_s,
        elapsed_seconds=now_s - market.start_ts,
        price_to_beat=market.price_to_beat,
        spot=spot,
        spot_twap=None if spot_twap is None else Decimal(str(round(spot_twap, 4))),
        sigma_per_sqrt_s=sigma,
        lookback_seconds=market.lookback_seconds,
        up=market.up,
        down=market.down,
        fee_rate=market.fee_rate,
        fee_exponent=market.fee_exponent,
        tick=market.tick,
        min_size=market.min_size,
        holdings=holdings,
        now_ms=now_ms,
    )


@dataclass
class Pending:
    order_id: int
    strategy: str
    condition_id: str
    duration: str
    title: str
    outcome: str
    size: Decimal
    max_price: Decimal
    ready_ms: int
    fee_rate: Decimal
    fee_exponent: Decimal
    min_size: Decimal
    edge: Decimal | None
    model_prob: float | None
    reason: str


@dataclass
class PaperSession:
    db: Database
    run_id: str
    latency_ms: int
    risk: RiskConfig
    pending: list[Pending] = field(default_factory=list)
    latched: set[tuple[str, str]] = field(default_factory=set)
    daily_pnl: Decimal = Decimal("0")
    losing_days: int = 0

    def fill_due(self, now_ms: int, books: dict[str, dict[str, SideBook]]) -> int:
        ready = [item for item in self.pending if item.ready_ms <= now_ms]
        self.pending = [item for item in self.pending if item.ready_ms > now_ms]
        filled = 0
        for order in ready:
            book = books.get(order.condition_id, {}).get(order.outcome)
            asks = book.asks if book is not None else ()
            result = simulate_buy(
                asks,
                order.size,
                order.max_price,
                fee_rate=order.fee_rate,
                fee_exponent=order.fee_exponent,
                min_size=order.min_size,
            )
            self.db.set_order_status(order.order_id, result.status)
            if result.status == "rejected":
                continue
            for leg in result.legs:
                self.db.insert_fill(
                    order.order_id, now_ms, leg.price, leg.size, leg.notional, leg.fee
                )
            self.db.add_leg(
                run_id=self.run_id,
                strategy=order.strategy,
                condition_id=order.condition_id,
                duration=order.duration,
                title=order.title,
                outcome=order.outcome,
                size=result.size,
                notional=result.notional,
                fee=result.fee,
                edge=order.edge,
                model_prob=order.model_prob,
                reason=order.reason,
                now_ms=now_ms,
            )
            filled += 1
        return filled

    def submit(
        self,
        view: MarketView,
        strategy_name: str,
        repeatable: bool,
        intents: list[Intent],
        now_ms: int,
    ) -> None:
        key = (strategy_name, view.condition_id)
        if not repeatable and key in self.latched:
            return
        if any(
            item.strategy == strategy_name and item.condition_id == view.condition_id
            for item in self.pending
        ):
            return
        for intent in intents:
            stake = intent.size * intent.max_price
            allowed, reason = self.risk.allow(stake, self.daily_pnl, self.losing_days)
            if not allowed:
                self.db.insert_order(
                    {
                        "run_id": self.run_id,
                        "strategy": strategy_name,
                        "condition_id": view.condition_id,
                        "outcome": intent.outcome,
                        "decision_ms": now_ms,
                        "ready_ms": now_ms,
                        "size": intent.size,
                        "max_price": intent.max_price,
                        "edge": intent.edge,
                        "model_prob": intent.model_prob,
                        "reason": f"risk: {reason}",
                        "status": "rejected",
                    }
                )
                if not repeatable:
                    self.latched.add(key)
                    break
                continue
            order_id = self.db.insert_order(
                {
                    "run_id": self.run_id,
                    "strategy": strategy_name,
                    "condition_id": view.condition_id,
                    "outcome": intent.outcome,
                    "decision_ms": now_ms,
                    "ready_ms": now_ms + self.latency_ms,
                    "size": intent.size,
                    "max_price": intent.max_price,
                    "edge": intent.edge,
                    "model_prob": intent.model_prob,
                    "reason": intent.reason,
                    "status": "pending",
                }
            )
            self.pending.append(
                Pending(
                    order_id=order_id,
                    strategy=strategy_name,
                    condition_id=view.condition_id,
                    duration=view.duration,
                    title=view.title,
                    outcome=intent.outcome,
                    size=intent.size,
                    max_price=intent.max_price,
                    ready_ms=now_ms + self.latency_ms,
                    fee_rate=view.fee_rate,
                    fee_exponent=view.fee_exponent,
                    min_size=view.min_size,
                    edge=intent.edge,
                    model_prob=intent.model_prob,
                    reason=intent.reason,
                )
            )
            if not repeatable:
                self.latched.add(key)
                break
