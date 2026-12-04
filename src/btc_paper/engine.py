"""Apply strategy intents to a later order book and persist the result."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from btc_paper.collector import TrackedMarket
from btc_paper.db import Database
from btc_paper.fills import maker_bid_traded_through, simulate_buy, simulate_sell
from btc_paper.roles.approver import Approver
from btc_paper.types import Holding, Intent, MarketView, SideBook

# Sub-30 cent buys lost about $306 on 90 legs. These names are the exception:
# maker_quote is +$0.80 on 12 settles, maker_quote_15m is +$9.40 on 5,
# pair_arb is +$1.52 on 9, and reversal only buys the 5–10 cent band
# (2 settles, +$0.09). Blocking that band would delete the scalp.
CHEAP_OK = frozenset({
    "maker_quote",
    "maker_quote_15m",
    "pair_arb",
    "pair_arb_15m",
    "pair_arb_loose",
    "pair_arb_looser",
    "pair_arb_15m_loose",
    "pair_arb_15m_looser",
    "reversal_scalp",
    "reversal_scalp_wide",
    "reversal_scalp_easy",
})
CHEAP_FLOOR = Decimal("0.30")


def cheap_buy_blocked(strategy_name: str, view: MarketView, intent: Intent) -> bool:
    """True when a buy is under 30 cents and this strategy has no profitable record there."""
    if intent.action != "buy" or strategy_name in CHEAP_OK:
        return False
    book = view.up if intent.outcome == "Up" else view.down
    price = book.bid if intent.style == "maker" else book.ask
    if price is None:
        price = intent.max_price
    return price < CHEAP_FLOOR


def make_view(
    market: TrackedMarket,
    spot: Decimal | None,
    spot_twap: float | None,
    sigma: float,
    _source: str,
    holdings: dict[str, Holding],
    now_ms: int,
    sibling_duration: str | None = None,
    sibling_up_mid: Decimal | None = None,
    sibling_tte: float | None = None,
    opened: bool = False,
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
        sibling_duration=sibling_duration,
        sibling_up_mid=sibling_up_mid,
        sibling_tte=sibling_tte,
        opened=opened,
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
    action: str = "buy"
    style: str = "taker"
    version: str = ""


@dataclass
class PaperSession:
    db: Database
    run_id: str
    latency_ms: int
    approver: Approver
    pending: list[Pending] = field(default_factory=list)
    latched: set[tuple[str, str]] = field(default_factory=set)
    daily_pnl: Decimal = Decimal("0")
    losing_days: int = 0
    grader: object | None = None

    def fill_due(self, now_ms: int, books: dict[str, dict[str, SideBook]]) -> int:
        ready = [item for item in self.pending if item.ready_ms <= now_ms]
        self.pending = [item for item in self.pending if item.ready_ms > now_ms]
        filled = 0
        for order in ready:
            book = books.get(order.condition_id, {}).get(order.outcome)
            if order.style == "maker":
                if now_ms - order.ready_ms > 20 * 60 * 1000:
                    self.db.set_order_status(order.order_id, "expired")
                    continue
                through = book is not None and maker_bid_traded_through(
                    order.max_price, book.bid, book.ask
                )
                if not through:
                    self.pending.append(order)
                    continue
                notional = order.max_price * order.size
                self.db.set_order_status(order.order_id, "filled")
                self.db.insert_fill(order.order_id, now_ms, order.max_price, order.size, notional, Decimal("0"))
                self.db.add_leg(
                    run_id=self.run_id,
                    strategy=order.strategy,
                    condition_id=order.condition_id,
                    duration=order.duration,
                    title=order.title,
                    outcome=order.outcome,
                    size=order.size,
                    notional=notional,
                    fee=Decimal("0"),
                    edge=order.edge,
                    model_prob=order.model_prob,
                    reason=order.reason + " | maker fill, fee 0, rebate not credited",
                    now_ms=now_ms,
                )
                filled += 1
                continue
            if book is None:
                self.db.set_order_status(order.order_id, "rejected")
                continue
            if order.action == "sell":
                result = simulate_sell(
                    book.bids,
                    order.size,
                    order.max_price,
                    fee_rate=order.fee_rate,
                    fee_exponent=order.fee_exponent,
                    min_size=order.min_size,
                )
            else:
                result = simulate_buy(
                    book.asks,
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
            if order.action == "sell":
                self.db.reduce_leg(
                    run_id=self.run_id,
                    strategy=order.strategy,
                    condition_id=order.condition_id,
                    outcome=order.outcome,
                    size=result.size,
                    proceeds=result.notional,
                    fee=result.fee,
                    now_ms=now_ms,
                    reason=order.reason,
                )
            else:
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
            item.strategy == strategy_name and item.condition_id == view.condition_id and item.style != "maker"
            for item in self.pending
        ):
            return
        version = getattr(self, "_versions", {}).get(strategy_name, "")
        if self.grader is not None:
            intents, reports = self.grader.prepare(view, strategy_name, intents, now_ms)
            for report in reports:
                self._record_grade(view, strategy_name, version, report, now_ms)
            if not intents:
                if not repeatable:
                    self.latched.add(key)
                return
        for intent in intents:
            if cheap_buy_blocked(strategy_name, view, intent):
                continue
            if intent.style == "maker":
                self._rest_maker(view, strategy_name, intent, now_ms, version)
                continue
            stake = intent.size * intent.max_price
            decision = self.approver.review(
                stake_usdc=stake,
                daily_pnl=self.daily_pnl,
                losing_days=self.losing_days,
                action=intent.action,
            )
            self.db.record_approval({
                "ts_ms": now_ms,
                "run_id": self.run_id,
                "strategy": strategy_name,
                "version": version,
                "condition_id": view.condition_id,
                "outcome": intent.outcome,
                "action": intent.action,
                "approved": decision.approved,
                "limit_reason": decision.reason,
                "signal_reason": intent.reason,
            })
            if not decision.approved:
                self.db.insert_order(self._order_row(
                    view, strategy_name, intent, now_ms, now_ms, f"risk: {decision.reason}", "rejected",
                ))
                if not repeatable:
                    self.latched.add(key)
                    break
                continue
            order_id = self.db.insert_order(self._order_row(
                view, strategy_name, intent, now_ms, now_ms + self.latency_ms, intent.reason, "pending",
            ))
            self.pending.append(self._pending(order_id, view, strategy_name, intent, now_ms + self.latency_ms, version))
            if not repeatable:
                self.latched.add(key)
                break

    def _record_grade(self, view, strategy_name, version, report, now_ms: int) -> None:
        self.db.record_setup({
            "ts_ms": now_ms,
            "run_id": self.run_id,
            "strategy": strategy_name,
            "condition_id": view.condition_id,
            "outcome": report.outcome,
            "grade": report.letter,
            "win_rate": report.win_rate,
            "sample": report.sample,
            "base_size": report.base_size,
            "sized_size": report.sized_size,
            "allowed": report.allowed,
            "reason": report.reason,
        })
        if report.allowed:
            return
        self.db.record_approval({
            "ts_ms": now_ms,
            "run_id": self.run_id,
            "strategy": strategy_name,
            "version": version,
            "condition_id": view.condition_id,
            "outcome": report.outcome,
            "action": "buy",
            "approved": False,
            "limit_reason": report.reason,
            "signal_reason": report.reason,
        })

    def _rest_maker(self, view, strategy_name, intent, now_ms, version) -> None:
        same = [
            item for item in self.pending
            if item.style == "maker" and item.strategy == strategy_name
            and item.condition_id == view.condition_id and item.outcome == intent.outcome
        ]
        if same and same[0].max_price == intent.max_price:
            return
        for old in same:
            self.pending.remove(old)
            self.db.set_order_status(old.order_id, "cancelled")
        stake = intent.size * intent.max_price
        decision = self.approver.review(stake, self.daily_pnl, self.losing_days, intent.action)
        self.db.record_approval({
            "ts_ms": now_ms,
            "run_id": self.run_id,
            "strategy": strategy_name,
            "version": version,
            "condition_id": view.condition_id,
            "outcome": intent.outcome,
            "action": intent.action,
            "approved": decision.approved,
            "limit_reason": decision.reason,
            "signal_reason": intent.reason,
        })
        if not decision.approved:
            self.db.insert_order(self._order_row(
                view, strategy_name, intent, now_ms, now_ms, f"risk: {decision.reason}", "rejected",
            ))
            return
        order_id = self.db.insert_order(self._order_row(
            view, strategy_name, intent, now_ms, now_ms + self.latency_ms, intent.reason, "pending",
        ))
        self.pending.append(self._pending(order_id, view, strategy_name, intent, now_ms + self.latency_ms, version))

    def _order_row(self, view, strategy_name, intent, decision_ms, ready_ms, reason, status) -> dict:
        return {
            "run_id": self.run_id,
            "strategy": strategy_name,
            "condition_id": view.condition_id,
            "outcome": intent.outcome,
            "decision_ms": decision_ms,
            "ready_ms": ready_ms,
            "size": intent.size,
            "max_price": intent.max_price,
            "edge": intent.edge,
            "model_prob": intent.model_prob,
            "reason": reason,
            "status": status,
            "action": intent.action,
            "style": intent.style,
        }

    def _pending(self, order_id, view, strategy_name, intent, ready_ms, version) -> Pending:
        return Pending(
            order_id=order_id,
            strategy=strategy_name,
            condition_id=view.condition_id,
            duration=view.duration,
            title=view.title,
            outcome=intent.outcome,
            size=intent.size,
            max_price=intent.max_price,
            ready_ms=ready_ms,
            fee_rate=Decimal("0") if intent.style == "maker" else view.fee_rate,
            fee_exponent=view.fee_exponent,
            min_size=view.min_size,
            edge=intent.edge,
            model_prob=intent.model_prob,
            reason=intent.reason,
            action=intent.action,
            style=intent.style,
            version=version,
        )
