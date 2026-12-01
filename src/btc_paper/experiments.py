"""Paper experiments the evolver can turn on together.

Each rule starts as a candidate. The evolver promotes every rule whose
replay on our own resolved books is ahead after taker fees. Nothing here
is proven until that replay covers 30 markets.
"""

from __future__ import annotations

from decimal import Decimal

from btc_paper.fees import taker_fee
from btc_paper.types import Intent, MarketView, SideBook


def _level(price: str | None, size: str | None) -> tuple[tuple[Decimal, Decimal], ...]:
    if not price or not size:
        return ()
    amount = Decimal(size)
    if amount <= 0:
        return ()
    return ((Decimal(price), amount),)


class LeaderHold:
    """Buy the side spot is already on, inside an ask band, and hold to the winner."""

    managed = True
    status = "candidate"
    family = "leader"
    repeatable = False
    version = "1"
    selectable = True

    def __init__(
        self,
        name: str,
        label: str,
        ask_lo: Decimal,
        ask_hi: Decimal,
        tte_lo: float,
        tte_hi: float,
        shares: Decimal = Decimal("10"),
        durations: tuple[str, ...] = ("5m", "15m"),
    ) -> None:
        self.name = name
        self.label = label
        self.ask_lo = ask_lo
        self.ask_hi = ask_hi
        self.tte_lo = tte_lo
        self.tte_hi = tte_hi
        self.shares = shares
        self.durations = tuple(durations)
        window = " and ".join(self.durations)
        self.blurb = (
            f"Buy the side spot is already on, ask {ask_lo}-{ask_hi}, "
            f"with {tte_lo:.0f}-{tte_hi:.0f}s left, on {window}. "
            f"Turned on only when the earlier markets and the later markets are both ahead. "
            f"Not proven under 30 markets."
        )
        self.thesis = self.blurb

    def decide(self, view: MarketView) -> list[Intent]:
        if view.duration not in self.durations:
            return []
        if view.tte_seconds < self.tte_lo or view.tte_seconds > self.tte_hi:
            return []
        if view.price_to_beat is None or view.spot is None:
            return []
        if view.held("Up").size or view.held("Down").size:
            return []
        outcome = "Up" if view.spot >= view.price_to_beat else "Down"
        book = view.up if outcome == "Up" else view.down
        ask = book.ask
        if ask is None or ask < self.ask_lo or ask > self.ask_hi:
            return []
        if book.ask_size < view.min_size:
            return []
        shares = min(self.shares, book.ask_size)
        if shares < view.min_size:
            return []
        fee = taker_fee(shares, ask, view.fee_rate, view.fee_exponent) / shares
        return [Intent(
            outcome=outcome,
            size=shares,
            max_price=ask,
            edge=Decimal("1") - ask - fee,
            model_prob=None,
            reason=(
                f"leader {outcome} ask={ask} spot={view.spot} beat={view.price_to_beat} "
                f"tte={view.tte_seconds:.0f}s"
            ),
        )]


class TightPair:
    """Buy both sides when the all-in pair, after taker fees, is under a cap."""

    managed = True
    status = "candidate"
    family = "pair"
    repeatable = False
    version = "1"

    def __init__(self, name: str, label: str, cap: Decimal, shares: Decimal = Decimal("5")) -> None:
        self.name = name
        self.label = label
        self.cap = cap
        self.shares = shares
        self.blurb = (
            f"Buy both sides when asks plus taker fees are under {cap} a pair. "
            f"The wallet sample that is positive all-time made more from pairs under $1 "
            f"than from picking a side. Not proven under 30 markets."
        )
        self.thesis = self.blurb

    def decide(self, view: MarketView) -> list[Intent]:
        if view.held("Up").size or view.held("Down").size:
            return []
        if view.up.ask is None or view.down.ask is None:
            return []
        if view.up.ask_size < view.min_size or view.down.ask_size < view.min_size:
            return []
        size = min(self.shares, view.up.ask_size, view.down.ask_size)
        if size < view.min_size:
            return []
        fee_up = taker_fee(size, view.up.ask, view.fee_rate, view.fee_exponent) / size
        fee_down = taker_fee(size, view.down.ask, view.fee_rate, view.fee_exponent) / size
        locked = view.up.ask + view.down.ask + fee_up + fee_down
        if locked > self.cap:
            return []
        edge = Decimal(1) - locked
        return [
            Intent(
                outcome="Up", size=size, max_price=view.up.ask, edge=edge, model_prob=None,
                reason=f"tight pair Up ask={view.up.ask} all-in={locked:.3f} cap={self.cap}",
            ),
            Intent(
                outcome="Down", size=size, max_price=view.down.ask, edge=edge, model_prob=None,
                reason=f"tight pair Down ask={view.down.ask} all-in={locked:.3f} cap={self.cap}",
            ),
        ]


def _mined(rule: LeaderHold) -> LeaderHold:
    """A band picked because the full sample looked good. It is not eligible to trade."""
    rule.selectable = False
    rule.blurb = (
        "Paused. This band was chosen by looking at the same markets used to score it, "
        "so a profit there is not evidence."
    )
    rule.thesis = rule.blurb
    return rule


def evolved_strategies() -> list:
    """Holdout rules can go on paper. Mined bands stay visible and do not trade."""
    return [
        LeaderHold(
            "holdout_5m", "Holdout 5m",
            Decimal("0.60"), Decimal("0.85"), 90, 220, Decimal("5"), ("5m",),
        ),
        LeaderHold(
            "holdout_15m", "Holdout 15m",
            Decimal("0.60"), Decimal("0.85"), 90, 220, Decimal("5"), ("15m",),
        ),
        _mined(LeaderHold("leader_open", "Leader open", Decimal("0.55"), Decimal("0.70"), 90, 220, Decimal("5"))),
        _mined(LeaderHold("leader_clip", "Leader clip", Decimal("0.50"), Decimal("0.70"), 20, 90, Decimal("5"))),
        _mined(LeaderHold("leader_favorite", "Leader favorite", Decimal("0.80"), Decimal("0.92"), 15, 60, Decimal("5"))),
        _mined(LeaderHold("leader_hold", "Leader hold", Decimal("0.55"), Decimal("0.80"), 40, 150)),
        _mined(LeaderHold("leader_tight", "Leader tight", Decimal("0.62"), Decimal("0.78"), 50, 120)),
        _mined(LeaderHold("leader_late", "Leader late", Decimal("0.60"), Decimal("0.85"), 20, 75)),
        TightPair("tight_pair", "Tight pair", Decimal("0.95")),
        TightPair("tighter_pair", "Tighter pair", Decimal("0.93")),
    ]


def view_from_snapshot(market: dict, snap: dict) -> MarketView:
    """The same fields a live tick would hand the strategy."""
    def book(side: str) -> SideBook:
        return SideBook(
            _level(snap.get(f"{side}_bid"), snap.get(f"{side}_bid_sz")),
            _level(snap.get(f"{side}_ask"), snap.get(f"{side}_ask_sz")),
        )

    tte = snap.get("tte_seconds")
    if tte is None and market.get("end_ts") and snap.get("ts_ms"):
        tte = int(market["end_ts"]) - int(snap["ts_ms"]) / 1000
    beat = snap.get("price_to_beat") or market.get("price_to_beat")
    spot = snap.get("spot")
    twap = snap.get("spot_twap")
    return MarketView(
        condition_id=market["condition_id"],
        duration=market.get("duration") or "",
        title=market.get("title") or "",
        tte_seconds=float(tte or 0),
        elapsed_seconds=0,
        price_to_beat=Decimal(beat) if beat else None,
        spot=Decimal(spot) if spot else None,
        spot_twap=Decimal(twap) if twap else None,
        sigma_per_sqrt_s=float(snap["sigma"]) if snap.get("sigma") else 0.0001,
        lookback_seconds=int(market.get("lookback_seconds") or 60),
        up=book("up"),
        down=book("down"),
        fee_rate=Decimal(market.get("fee_rate") or "0.05"),
        fee_exponent=Decimal(market.get("fee_exponent") or "1"),
        tick=Decimal(market.get("tick") or "0.01"),
        min_size=Decimal(market.get("min_size") or "5"),
    )


def resolved_markets(db) -> list[dict]:
    return [
        dict(row)
        for row in db.conn.execute(
            "SELECT * FROM markets WHERE winner IS NOT NULL ORDER BY end_ts, condition_id"
        )
    ]


def market_halves(markets: list[dict]) -> tuple[set[str], set[str]]:
    """Earlier 60% of resolved markets, then the later 40%. Too few markets splits empty."""
    if len(markets) < 4:
        return set(), set()
    cut = max(1, int(len(markets) * 0.6))
    early = {row["condition_id"] for row in markets[:cut]}
    late = {row["condition_id"] for row in markets[cut:]}
    return early, late


def replay_rule(db, strategy, proven_markets: int = 30, condition_ids: set[str] | None = None) -> dict:
    """Hold the strategy's first fill in each resolved market to the winner.

    When the call covers every resolved market, the result also splits into
    the earlier and later halves and into 5-minute versus 15-minute markets.
    """
    markets = resolved_markets(db)
    early_ids, late_ids = market_halves(markets)
    if condition_ids is not None:
        markets = [row for row in markets if row["condition_id"] in condition_ids]
    trades = 0
    pnl = Decimal("0")
    early_pnl = Decimal("0")
    late_pnl = Decimal("0")
    early_trades = 0
    late_trades = 0
    by_duration: dict[str, list[Decimal]] = {}
    for market in markets:
        snaps = db.conn.execute(
            "SELECT * FROM snapshots WHERE condition_id=? ORDER BY ts_ms",
            (market["condition_id"],),
        ).fetchall()
        for snap in snaps:
            view = view_from_snapshot(market, dict(snap))
            intents = strategy.decide(view)
            if not intents:
                continue
            cost = Decimal("0")
            payout = Decimal("0")
            for intent in intents:
                fee = taker_fee(intent.size, intent.max_price, view.fee_rate, view.fee_exponent)
                cost += intent.size * intent.max_price + fee
                if intent.outcome == market["winner"]:
                    payout += intent.size
            trade_pnl = payout - cost
            pnl += trade_pnl
            trades += 1
            duration = market.get("duration") or ""
            by_duration.setdefault(duration, []).append(trade_pnl)
            if market["condition_id"] in early_ids:
                early_pnl += trade_pnl
                early_trades += 1
            elif market["condition_id"] in late_ids:
                late_pnl += trade_pnl
                late_trades += 1
            break
    proven = trades >= proven_markets and pnl > 0 and late_pnl > 0
    parts = []
    for duration in ("5m", "15m"):
        chunk = by_duration.get(duration) or []
        parts.append(f"{duration} {len(chunk)} markets {sum(chunk, Decimal('0')):.2f}")
    duration_note = ", ".join(parts)
    if trades == 0:
        verdict = f"{strategy.name} replay found no fill on our resolved books."
    else:
        verdict = (
            f"{strategy.name} replay on our books: {trades} markets, P&L {pnl:.2f} after taker fees. "
            f"Earlier {early_trades} / {early_pnl:.2f}. Later {late_trades} / {late_pnl:.2f}. "
            f"{duration_note}. "
            + ("Proven on that bar." if proven else f"Not proven. The bar is {proven_markets} winning markets.")
        )
    return {
        "trades": trades,
        "pnl": float(pnl),
        "proven": proven,
        "early_trades": early_trades,
        "early_pnl": float(early_pnl),
        "late_trades": late_trades,
        "late_pnl": float(late_pnl),
        "verdict": verdict,
    }
