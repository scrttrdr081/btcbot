"""Phase 2 paper strategies. Each one states its thesis on the class.

Parameters for the owner's reversal scalp come from the environment and, when
present, from ``data/strategy_params.json`` under the key ``reversal_scalp``.
The owner can tighten the band later without editing code.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_DOWN, ROUND_UP
from pathlib import Path

from btc_paper.fees import taker_fee
from btc_paper.probs import p_finish_up
from btc_paper.types import Intent, MarketView

VERSION = "2"


def _env_dec(name: str, default: str) -> Decimal:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return Decimal(default)
    return Decimal(raw.strip())


def _env_float(name: str, default: str) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return float(default)
    return float(raw.strip())


@dataclass(frozen=True)
class ReversalParams:
    entry_min: Decimal = Decimal("0.05")
    entry_max: Decimal = Decimal("0.10")
    z_min: float = 1.75
    early_lo: float = 15.0
    early_hi: float = 120.0
    take_profit: Decimal = Decimal("0.20")
    take_profit_mult: Decimal = Decimal("2")
    exit_before_s: float = 25.0
    stop_bid: Decimal = Decimal("0.02")
    shares: Decimal = Decimal("10")

    def as_dict(self) -> dict:
        return {
            "entry_min": format(self.entry_min, "f"),
            "entry_max": format(self.entry_max, "f"),
            "z_min": self.z_min,
            "early_lo": self.early_lo,
            "early_hi": self.early_hi,
            "take_profit": format(self.take_profit, "f"),
            "take_profit_mult": format(self.take_profit_mult, "f"),
            "exit_before_s": self.exit_before_s,
            "stop_bid": format(self.stop_bid, "f"),
            "shares": format(self.shares, "f"),
        }

    @classmethod
    def load(cls, data_dir: Path | None = None) -> ReversalParams:
        params = cls(
            entry_min=_env_dec("REVERSAL_ENTRY_MIN", "0.05"),
            entry_max=_env_dec("REVERSAL_ENTRY_MAX", "0.10"),
            z_min=_env_float("REVERSAL_Z", "1.75"),
            early_lo=_env_float("REVERSAL_EARLY_LO", "15"),
            early_hi=_env_float("REVERSAL_EARLY_HI", "120"),
            take_profit=_env_dec("REVERSAL_TAKE_PROFIT", "0.20"),
            take_profit_mult=_env_dec("REVERSAL_TAKE_PROFIT_MULT", "2"),
            exit_before_s=_env_float("REVERSAL_EXIT_BEFORE_S", "25"),
            stop_bid=_env_dec("REVERSAL_STOP_BID", "0.02"),
            shares=_env_dec("REVERSAL_SHARES", "10"),
        )
        path = (data_dir or Path(os.environ.get("DATA_DIR", "data"))) / "strategy_params.json"
        if not path.exists():
            return params
        try:
            overlay = json.loads(path.read_text()).get("reversal_scalp") or {}
        except (OSError, json.JSONDecodeError):
            return params
        values = params.as_dict()
        values.update({key: overlay[key] for key in overlay if key in values})
        return cls(
            entry_min=Decimal(str(values["entry_min"])),
            entry_max=Decimal(str(values["entry_max"])),
            z_min=float(values["z_min"]),
            early_lo=float(values["early_lo"]),
            early_hi=float(values["early_hi"]),
            take_profit=Decimal(str(values["take_profit"])),
            take_profit_mult=Decimal(str(values["take_profit_mult"])),
            exit_before_s=float(values["exit_before_s"]),
            stop_bid=Decimal(str(values["stop_bid"])),
            shares=Decimal(str(values["shares"])),
        )


def _spot(view: MarketView) -> Decimal | None:
    return view.spot_twap or view.spot


def _z_move(view: MarketView, seconds: float) -> float | None:
    spot = _spot(view)
    if spot is None or view.price_to_beat is None or view.price_to_beat <= 0 or spot <= 0:
        return None
    sigma = max(view.sigma_per_sqrt_s, 1e-8)
    return math.log(float(spot) / float(view.price_to_beat)) / (sigma * math.sqrt(max(seconds, 1.0)))


def _prob(view: MarketView) -> float | None:
    spot = _spot(view)
    if spot is None or view.price_to_beat is None:
        return None
    return p_finish_up(
        float(spot), float(view.price_to_beat), view.sigma_per_sqrt_s,
        view.tte_seconds, view.lookback_seconds,
    )


class ReversalScalp:
    """Buy the crushed side at 5–10 cents after a stretched early move, then sell.

    Thesis: a sharp move early in a short window often overshoots the
    short-term volatility, and the book marks the other side near zero.
    The trade is a scalp, not a hold. It sells into the bid at a configured
    take-profit, or before the close, whichever comes first.
    """

    name = "reversal_scalp"
    label = "Reversal scalp"
    version = VERSION
    status = "paper"
    repeatable = True
    blurb = (
        "Buy the 5–10 cent side after an early move that is large versus "
        "recent volatility, then sell the bid before the close."
    )

    def __init__(self, params: ReversalParams | None = None) -> None:
        self.params = params or ReversalParams.load()
        self._entered: set[str] = set()

    @property
    def thesis(self) -> str:
        return self.__doc__ or ""

    def decide(self, view: MarketView) -> list[Intent]:
        held_outcome = None
        for outcome in ("Up", "Down"):
            if view.held(outcome).size > 0:
                held_outcome = outcome
                break
        if held_outcome:
            return self._exit(view, held_outcome)
        if view.condition_id in self._entered:
            return []
        if not (self.params.early_lo <= view.elapsed_seconds <= self.params.early_hi):
            return []
        z = _z_move(view, view.elapsed_seconds)
        if z is None or abs(z) < self.params.z_min:
            return []
        outcome = "Down" if z > 0 else "Up"
        book = view.down if outcome == "Down" else view.up
        ask = book.ask
        if ask is None or ask < self.params.entry_min or ask > self.params.entry_max:
            return []
        if book.ask_size < view.min_size or self.params.shares < view.min_size:
            return []
        size = min(self.params.shares, book.ask_size)
        if size < view.min_size:
            return []
        self._entered.add(view.condition_id)
        return [Intent(
            outcome=outcome,
            size=size,
            max_price=ask,
            edge=self.params.take_profit - ask,
            model_prob=None,
            reason=(
                f"reversal buy {outcome} ask={ask} z={z:.2f} "
                f"elapsed={view.elapsed_seconds:.0f}s band={self.params.entry_min}-{self.params.entry_max}"
            ),
        )]

    def _exit(self, view: MarketView, outcome: str) -> list[Intent]:
        book = view.up if outcome == "Up" else view.down
        bid = book.bid
        if bid is None or book.bid_size <= 0:
            return []
        held = view.held(outcome)
        reason = None
        if bid >= self.params.take_profit:
            reason = f"take-profit bid {bid} >= {self.params.take_profit}"
        elif held.avg is not None and bid >= held.avg * self.params.take_profit_mult:
            reason = f"multiple bid {bid} >= {self.params.take_profit_mult}x entry"
        elif view.tte_seconds <= self.params.exit_before_s:
            reason = f"exit {view.tte_seconds:.0f}s before close"
        elif bid <= self.params.stop_bid:
            reason = f"stop bid {bid} <= {self.params.stop_bid}"
        if reason is None:
            return []
        size = min(held.size, book.bid_size)
        if size < view.min_size and held.size >= view.min_size and book.bid_size < view.min_size:
            return []
        if size <= 0:
            return []
        return [Intent(
            outcome=outcome,
            size=size,
            max_price=bid,
            edge=bid - (held.avg or bid),
            model_prob=None,
            reason=reason,
            action="sell",
        )]


class FairValue:
    """Buy the side the short-horizon model prices above the ask, after fees.

    Thesis: the book is a quote, not the probability. When spot, the published
    price to beat, time left, and recent volatility imply a probability that
    clears the ask plus the taker fee by a few cents, take it and hold to
    the resolution. The model uses an exchange proxy, so the edge has to be
    wide enough to survive the Chainlink basis.
    """

    name = "fair_value"
    label = "Fair value"
    version = "3"
    status = "paper"
    repeatable = False
    blurb = "Buy when the model beats the ask by 4 cents, and skip a side the book has already marked dead."
    thesis = blurb
    min_edge = Decimal("0.04")
    min_ask = Decimal("0.15")
    max_ask = Decimal("0.90")
    dead_other = Decimal("0.90")

    def __init__(self, stake: Decimal = Decimal("15")) -> None:
        self.stake = stake

    def decide(self, view: MarketView) -> list[Intent]:
        if view.tte_seconds < 20 or view.held("Up").size or view.held("Down").size:
            return []
        prob_up = _prob(view)
        if prob_up is None:
            return []
        best: Intent | None = None
        for outcome, prob, book in (("Up", prob_up, view.up), ("Down", 1 - prob_up, view.down)):
            ask = book.ask
            other = view.down if outcome == "Up" else view.up
            # A 2-cent ask against a 99-cent other side is the book saying this
            # side is already dead. The exchange-spot model has been wrong there
            # and the resulting share count is huge. Leave those quotes alone.
            if ask is None or ask > self.max_ask or ask < self.min_ask:
                continue
            if other.ask is not None and other.ask >= self.dead_other:
                continue
            if book.ask_size < view.min_size:
                continue
            shares = (self.stake / ask).to_integral_value()
            shares = min(shares, book.ask_size)
            if shares < view.min_size:
                continue
            fee = taker_fee(shares, ask, view.fee_rate, view.fee_exponent) / shares
            edge = Decimal(f"{prob:.6f}") - ask - fee
            if edge < self.min_edge:
                continue
            intent = Intent(
                outcome=outcome, size=shares, max_price=ask + view.tick, edge=edge,
                model_prob=prob,
                reason=f"fair {outcome} p={prob:.2f} ask={ask} edge={edge:.3f} tte={view.tte_seconds:.0f}s",
            )
            if best is None or (intent.edge or 0) > (best.edge or 0):
                best = intent
        return [] if best is None else [best]


class FairValueFloor30(FairValue):
    """Fair value, but never buy an ask under 30 cents.

    Inside the 157 settled fair-value markets, asks under 30 cents won 12%
    and lost about $7.44 a trade. The rest of the rule is unchanged.
    """

    name = "fair_value_floor30"
    label = "Fair value floor 30"
    version = "1"
    blurb = "Fair value, skipping any ask under 30 cents. Those entries won about 12%."
    thesis = blurb

    def decide(self, view: MarketView) -> list[Intent]:
        kept = []
        for intent in super().decide(view):
            book = view.up if intent.outcome == "Up" else view.down
            if book.ask is None or book.ask < Decimal("0.30"):
                continue
            kept.append(replace(intent, reason="floor30 " + intent.reason))
        return kept


class FairValueSides(FairValue):
    """Fair value only on the two sides that have paid: 15m Down and 5m Up."""

    name = "fair_value_sides"
    label = "Fair value sides"
    version = "1"
    blurb = "Fair value, but only 15-minute Down and 5-minute Up. The other two side-window pairs have lost."
    thesis = blurb

    def decide(self, view: MarketView) -> list[Intent]:
        kept = []
        for intent in super().decide(view):
            allowed = (
                (view.duration == "15m" and intent.outcome == "Down")
                or (view.duration == "5m" and intent.outcome == "Up")
            )
            if not allowed:
                continue
            kept.append(replace(intent, reason="sides " + intent.reason))
        return kept


class FairValueNoChase(FairValue):
    """Fair value, but do not buy a side spot has already left by more than 5bp."""

    name = "fair_value_no_chase"
    label = "Fair value no chase"
    version = "1"
    blurb = (
        "Fair value, skipping a buy when spot is already more than 5bp "
        "through the strike against that side."
    )
    thesis = blurb

    def decide(self, view: MarketView) -> list[Intent]:
        if view.spot is None or view.price_to_beat is None or view.price_to_beat <= 0:
            return []
        gap = (view.spot - view.price_to_beat) / view.price_to_beat
        kept = []
        for intent in super().decide(view):
            chasing = (
                (intent.outcome == "Down" and gap > Decimal("0.0005"))
                or (intent.outcome == "Up" and gap < Decimal("-0.0005"))
            )
            if chasing:
                continue
            kept.append(replace(intent, reason="no-chase " + intent.reason))
        return kept


# Spot distance from the published price to beat. 5bp and 15bp are the cuts
# in the settled fair-value book: fading a lead inside 5bp made the money,
# and a lead already past 15bp lost.
_BPS = Decimal("0.0001")
_NEAR = Decimal("5") * _BPS
_CLOSE = Decimal("15") * _BPS
_ASK_LO = Decimal("0.30")
_ASK_HI = Decimal("0.60")


def _gap(view: MarketView) -> Decimal | None:
    """(spot − strike) / strike. Positive means spot is above the line."""
    if view.spot is None or view.price_to_beat is None or view.price_to_beat <= 0:
        return None
    return (view.spot - view.price_to_beat) / view.price_to_beat


def _sized_buy(
    view: MarketView,
    outcome: str,
    book,
    prob: float,
    stake: Decimal,
    tag: str,
    edge_min: Decimal = Decimal("0.04"),
    ask_hi: Decimal = _ASK_HI,
) -> Intent | None:
    """A fair-value buy inside the price band, or nothing."""
    ask = book.ask
    if ask is None or ask < _ASK_LO or ask > ask_hi:
        return None
    if book.ask_size < view.min_size:
        return None
    shares = min((stake / ask).to_integral_value(), book.ask_size)
    if shares < view.min_size:
        return None
    fee = taker_fee(shares, ask, view.fee_rate, view.fee_exponent) / shares
    edge = Decimal(f"{prob:.6f}") - ask - fee
    if edge < edge_min:
        return None
    return Intent(
        outcome=outcome,
        size=shares,
        max_price=min(ask + view.tick, ask_hi),
        edge=edge,
        model_prob=prob,
        reason=f"{tag} {outcome} p={prob:.2f} ask={ask} edge={edge:.3f} tte={view.tte_seconds:.0f}s",
    )


class Optimal215mDown(FairValue):
    """15-minute Down, 30–60 cents, and only while spot is still within 15bp.

    Settled fair value made its money on this side and in this price band.
    A lead already wider than 15bp lost. The original fair value model is unchanged.
    """

    name = "optimal2-15m-down"
    label = "Optimal2 15m down"
    version = "1"
    blurb = (
        "15-minute Down only, ask 30–60 cents, model edge at least 4 cents, "
        "and spot within 15bp of the strike. Holds to the close."
    )
    thesis = blurb
    edge_min = Decimal("0.04")
    ask_hi = _ASK_HI

    def decide(self, view: MarketView) -> list[Intent]:
        if view.duration != "15m" or view.tte_seconds < 20:
            return []
        if view.held("Up").size or view.held("Down").size:
            return []
        gap = _gap(view)
        if gap is None or abs(gap) >= _CLOSE:
            return []
        prob_up = _prob(view)
        if prob_up is None:
            return []
        intent = _sized_buy(
            view, "Down", view.down, 1 - prob_up, self.stake, "optimal2-15m-down",
            self.edge_min, self.ask_hi,
        )
        return [] if intent is None else [intent]


class Optimal2NearStrike(FairValue):
    """Fade a lead of less than 5bp, in the 30–60 cent band.

    The two largest fair-value cells were 5-minute Up and 15-minute Down
    bought while spot was on the other side of the strike by less than 5bp.
    A wider lead lost. This trades only those two cases.
    """

    name = "optimal2-near-strike"
    label = "Optimal2 near strike"
    version = "1"
    blurb = (
        "Buy 15-minute Down when spot is above the strike by less than 5bp, "
        "or 5-minute Up when spot is below it by less than 5bp. Ask 30–60 cents."
    )
    thesis = blurb
    edge_min = Decimal("0.04")
    ask_hi = _ASK_HI

    def decide(self, view: MarketView) -> list[Intent]:
        if view.tte_seconds < 20 or view.held("Up").size or view.held("Down").size:
            return []
        gap = _gap(view)
        if gap is None:
            return []
        prob_up = _prob(view)
        if prob_up is None:
            return []
        if view.duration == "15m" and Decimal("0") < gap <= _NEAR:
            intent = _sized_buy(
                view, "Down", view.down, 1 - prob_up, self.stake, "optimal2-near-strike",
                self.edge_min, self.ask_hi,
            )
        elif view.duration == "5m" and -_NEAR <= gap < Decimal("0"):
            intent = _sized_buy(
                view, "Up", view.up, prob_up, self.stake, "optimal2-near-strike",
                self.edge_min, self.ask_hi,
            )
        else:
            return []
        return [] if intent is None else [intent]


# Last 2 minutes of a 5-minute window, last 5 minutes of a 15-minute window.
# Fair value still refuses the final 20 seconds.
LAST_CALL_WINDOW = {"5m": 120.0, "15m": 300.0}


class FairValueLastCall(FairValue):
    """Fair value, entered only once the window is almost over.

    Thesis: late momentum made money because a lead near the close has little
    time to reverse before the ending TWAP is fixed. This uses that clock and
    fair value's buy: the model must still beat the ask by 4 cents after the
    taker fee, and a side the book has marked dead is still skipped. It holds
    to resolution. It does not change the original fair value strategy.
    """

    name = "fair_value_last_call"
    label = "Fair value last call"
    version = "1"
    status = "candidate"
    repeatable = False
    blurb = (
        "Fair value's 4-cent buy, only in the last 2 minutes of a 5-minute "
        "market or the last 5 minutes of a 15-minute market. Holds to the close."
    )
    thesis = blurb

    def decide(self, view: MarketView) -> list[Intent]:
        latest = LAST_CALL_WINDOW.get(view.duration)
        if latest is None or view.tte_seconds > latest:
            return []
        return [
            replace(intent, reason="last call " + intent.reason.removeprefix("fair "))
            for intent in super().decide(view)
        ]


def _retag(intents: list[Intent], prefix: str) -> list[Intent]:
    return [replace(intent, reason=prefix + intent.reason) for intent in intents]


class FairValue15m(FairValue):
    """Fair value on 15-minute markets only. The original model is unchanged."""

    name = "fair_value_15m"
    label = "Fair value 15m"
    version = "1"
    blurb = (
        "The same 4-cent fair-value buy, 15-minute markets only. "
        "That is the window where fair value has made its money."
    )
    thesis = blurb

    def decide(self, view: MarketView) -> list[Intent]:
        if view.duration != "15m":
            return []
        return _retag(super().decide(view), "15m ")


class FairValue5m(FairValue):
    """Fair value on 5-minute markets, with a higher edge hurdle."""

    name = "fair_value_5m"
    label = "Fair value 5m"
    version = "1"
    min_edge = Decimal("0.06")
    blurb = (
        "Fair value on 5-minute markets only, and only when the model beats "
        "the ask by 6 cents after the fee. The original model still uses 4 cents."
    )
    thesis = blurb

    def decide(self, view: MarketView) -> list[Intent]:
        if view.duration != "5m":
            return []
        return _retag(super().decide(view), "5m ")


class FairValueBook(FairValue):
    """Fair value only when the ask we lift has at least $25 resting on it."""

    name = "fair_value_book"
    label = "Fair value book"
    version = "1"
    blurb = (
        "The same fair-value buy, skipped when less than $25 is sitting on "
        "the ask. Thin asks have been the noisy ones."
    )
    thesis = blurb

    def decide(self, view: MarketView) -> list[Intent]:
        kept = []
        for intent in super().decide(view):
            book = view.up if intent.outcome == "Up" else view.down
            if book.ask is None or book.ask * book.ask_size < Decimal("25"):
                continue
            kept.append(replace(intent, reason="book " + intent.reason))
        return kept


class FairValueMid(FairValue):
    """Fair value in the middle of the window, not the open and not the close."""

    name = "fair_value_mid"
    label = "Fair value mid"
    version = "1"
    blurb = (
        "Fair value with 1–3 minutes left on a 5-minute market, or 2–10 minutes "
        "left on a 15-minute market."
    )
    thesis = blurb
    _window = {"5m": (60.0, 180.0), "15m": (120.0, 600.0)}

    def decide(self, view: MarketView) -> list[Intent]:
        band = self._window.get(view.duration)
        if band is None or not (band[0] <= view.tte_seconds <= band[1]):
            return []
        return _retag(super().decide(view), "mid ")


class LateMomentum:
    """In the last minute, buy the side the remaining move already favors.

    Thesis: once little time is left, a lead of more than about one standard
    deviation is hard for the ending TWAP to give back, and the ask sometimes
    still prices a coin flip. This holds to resolution. It does not buy above
    85 cents, where one miss wipes many wins.
    """

    name = "late_momentum"
    label = "Late momentum"
    version = VERSION
    status = "paper"
    repeatable = False
    blurb = "Last 20–75 seconds: buy the leader when the remaining move is stretched and the ask is still under 85 cents."
    thesis = blurb

    def __init__(self, stake: Decimal = Decimal("15")) -> None:
        self.stake = stake
        self.tte_lo = 20.0
        self.tte_hi = 75.0
        self.z_min = 1.25
        self.max_ask = Decimal("0.85")
        self.durations = ("5m", "15m")

    def decide(self, view: MarketView) -> list[Intent]:
        if view.duration not in self.durations:
            return []
        if not (self.tte_lo <= view.tte_seconds <= self.tte_hi) or view.held("Up").size or view.held("Down").size:
            return []
        z = _z_move(view, view.tte_seconds)
        if z is None or abs(z) < self.z_min:
            return []
        outcome = "Up" if z > 0 else "Down"
        book = view.up if outcome == "Up" else view.down
        ask = book.ask
        if ask is None or ask > self.max_ask or ask < Decimal("0.15") or book.ask_size < view.min_size:
            return []
        shares = min((self.stake / ask).to_integral_value(), book.ask_size)
        if shares < view.min_size:
            return []
        prob = _prob(view)
        side_p = prob if outcome == "Up" else (None if prob is None else 1 - prob)
        return [Intent(
            outcome=outcome, size=shares, max_price=ask + view.tick,
            edge=None if side_p is None else Decimal(f"{side_p:.4f}") - ask,
            model_prob=side_p,
            reason=f"late {outcome} z={z:.2f} ask={ask} tte={view.tte_seconds:.0f}s",
        )]


class LateMomentum15m(LateMomentum):
    """Late momentum on 15-minute markets only."""

    name = "late_momentum_15m"
    label = "Late momentum 15m"
    version = "1"
    blurb = "Late momentum on 15-minute markets only. That window has been the profitable half."
    thesis = blurb

    def __init__(self, stake: Decimal = Decimal("15")) -> None:
        super().__init__(stake)
        self.durations = ("15m",)


class LateMomentumWide(LateMomentum):
    """Late momentum with a wider clock and a slightly easier stretch."""

    name = "late_momentum_wide"
    label = "Late momentum wide"
    version = "1"
    blurb = (
        "Last 20–120 seconds, a 1.0 standard-deviation lead, ask under 80 cents. "
        "Same idea as late momentum, more chances to test it."
    )
    thesis = blurb

    def __init__(self, stake: Decimal = Decimal("15")) -> None:
        super().__init__(stake)
        self.tte_hi = 120.0
        self.z_min = 1.0
        self.max_ask = Decimal("0.80")


class CrossWindow:
    """Buy the 15-minute side when the 5-minute book has already repriced and this one has not.

    Thesis: the short window is the faster quote of the same spot move. When
    its Up mid is at least 8 cents above the 15-minute Up ask, and spot is on
    the same side of the open, the 15-minute ask can still be the stale one.
    The reverse gap buys Down. One attempt per market, held to resolution.
    """

    name = "cross_window"
    label = "5m leads 15m"
    version = VERSION
    status = "paper"
    repeatable = False
    blurb = "Buy the 15-minute side when the 5-minute mid has moved at least 8 cents past its ask."
    thesis = blurb
    gap = Decimal("0.08")
    min_tte = 30

    def __init__(self, stake: Decimal = Decimal("15")) -> None:
        self.stake = stake

    def decide(self, view: MarketView) -> list[Intent]:
        if view.duration != "15m" or view.sibling_up_mid is None:
            return []
        if view.held("Up").size or view.held("Down").size or view.tte_seconds < self.min_tte:
            return []
        spot = _spot(view)
        if spot is None or view.price_to_beat is None:
            return []
        if view.sibling_up_mid >= (view.up.ask or Decimal("1")) + self.gap and spot >= view.price_to_beat:
            return self._buy(view, "Up", view.up)
        down_mid = Decimal(1) - view.sibling_up_mid
        if view.down.ask is not None and down_mid >= view.down.ask + self.gap and spot <= view.price_to_beat:
            return self._buy(view, "Down", view.down)
        return []

    def _buy(self, view: MarketView, outcome: str, book) -> list[Intent]:
        ask = book.ask
        if ask is None or ask > Decimal("0.80") or book.ask_size < view.min_size:
            return []
        shares = min((self.stake / ask).to_integral_value(), book.ask_size)
        if shares < view.min_size:
            return []
        return [Intent(
            outcome=outcome, size=shares, max_price=ask + view.tick,
            edge=self.gap, model_prob=None,
            reason=(
                f"cross {outcome} 5m mid={view.sibling_up_mid} 15m ask={ask} "
                f"gap>={self.gap}"
            ),
        )]


class PairArb:
    """Buy Up and Down together when the asks plus taker fees cost less than $1.

    Thesis: the two shares pay exactly $1 at resolution. If they can both be
    lifted for less than that after fees, the difference is locked. This is
    not the legged wallet rule. Both orders go out on the same snapshot, and
    a missed leg is a directional leftover, which the fill log will show.
    """

    name = "pair_arb"
    label = "Pair arb"
    version = VERSION
    status = "paper"
    repeatable = False
    blurb = "Buy both sides when asks plus taker fees are under 99 cents a pair."
    thesis = blurb
    cap = Decimal("0.99")

    def decide(self, view: MarketView) -> list[Intent]:
        if view.held("Up").size or view.held("Down").size:
            return []
        if view.up.ask is None or view.down.ask is None:
            return []
        if view.up.ask_size < view.min_size or view.down.ask_size < view.min_size:
            return []
        size = min(Decimal("10"), view.up.ask_size, view.down.ask_size)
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
                reason=f"pair arb Up ask={view.up.ask} all-in={locked:.3f}",
            ),
            Intent(
                outcome="Down", size=size, max_price=view.down.ask, edge=edge, model_prob=None,
                reason=f"pair arb Down ask={view.down.ask} all-in={locked:.3f}",
            ),
        ]


class PairArb15m(PairArb):
    """Pair arb on 15-minute markets only."""

    name = "pair_arb_15m"
    label = "Pair arb 15m"
    version = "1"
    blurb = "Pair arb on 15-minute markets only, still under 99 cents a pair after fees."
    thesis = blurb

    def decide(self, view: MarketView) -> list[Intent]:
        if view.duration != "15m":
            return []
        return _retag(super().decide(view), "15m ")


class MakerQuote:
    """Rest a bid one tick back, and assume we are last in the queue.

    Thesis: makers pay no fee on these markets. That is verified. A small
    account's rebate is not. The market's rebateRate (0.2 on the books we
    read) is the pool fraction, not a payment to us, and the docs tie the
    actual rebate to a volume tier we cannot see. This strategy credits
    zero rebate and zero fee. It is filled only when the best bid trades
    strictly through the resting price. A shrinking queue is not a fill.
    """

    name = "maker_quote"
    label = "Maker quote"
    version = VERSION
    status = "paper"
    repeatable = True
    blurb = "Rest behind the touch. Fill only if the bid trades through. No rebate credited."
    shares = Decimal("5")
    fair_gap = Decimal("0.02")
    spread_ticks = 2

    @property
    def thesis(self) -> str:
        return type(self).__doc__ or ""

    def decide(self, view: MarketView) -> list[Intent]:
        if view.tte_seconds < 25 or view.held("Up").size or view.held("Down").size:
            return []
        prob = _prob(view)
        if prob is None:
            return []
        intents = []
        for outcome, fair, book in (("Up", Decimal(f"{prob:.4f}"), view.up), ("Down", Decimal(f"{1-prob:.4f}"), view.down)):
            if book.bid is None or book.ask is None:
                continue
            if book.ask - book.bid < view.tick * self.spread_ticks:
                continue
            price = book.bid
            if price >= book.ask:
                continue
            if fair < price + self.fair_gap:
                continue
            if price < Decimal("0.02") or price > Decimal("0.95"):
                continue
            intents.append(Intent(
                outcome=outcome, size=self.shares, max_price=price,
                edge=fair - price, model_prob=float(fair),
                reason=f"maker bid {outcome} at {price} fair={fair} (rebate 0, back of queue)",
                style="maker",
            ))
        return intents[:1]


class MakerQuote15m(MakerQuote):
    """Maker quote on 15-minute markets only. The 5-minute maker book has lost money."""

    name = "maker_quote_15m"
    label = "Maker quote 15m"
    version = "1"
    blurb = "Maker quote on 15-minute markets only. The 5-minute version of this quote has lost money."
    thesis = blurb

    def decide(self, view: MarketView) -> list[Intent]:
        if view.duration != "15m":
            return []
        return super().decide(view)


class Optimal215mMakerDown(MakerQuote):
    """Rest a 15-minute Down bid. That side won 65% of 78 maker fills.

    Same back-of-queue rule as maker quote: no fee, no rebate, fill only if
    the bid trades through. Bids stay inside 30–60 cents, where the settled
    maker book was positive.
    """

    name = "optimal2-15m-maker-down"
    label = "Optimal2 15m maker down"
    version = "1"
    blurb = (
        "15-minute Down only. Rest a bid from 30–60 cents when the model is "
        "at least 2 cents above it. Fill only if the bid trades through."
    )
    thesis = blurb
    ask_lo = _ASK_LO
    ask_hi = _ASK_HI
    fair_gap = Decimal("0.02")
    spread_ticks = 2

    def decide(self, view: MarketView) -> list[Intent]:
        if view.duration != "15m" or view.tte_seconds < 25:
            return []
        if view.held("Up").size or view.held("Down").size:
            return []
        prob = _prob(view)
        book = view.down
        if prob is None or book.bid is None or book.ask is None:
            return []
        if book.ask - book.bid < view.tick * self.spread_ticks:
            return []
        price = book.bid
        if price < self.ask_lo or price > self.ask_hi or price >= book.ask:
            return []
        fair = Decimal(f"{1 - prob:.4f}")
        if fair < price + self.fair_gap:
            return []
        return [Intent(
            outcome="Down",
            size=self.shares,
            max_price=price,
            edge=fair - price,
            model_prob=float(fair),
            reason=f"optimal2-15m-maker-down bid {price} fair={fair}",
            style="maker",
        )]


# Last third of the window: 100s of a 5-minute market, 300s of a 15-minute market.
MOONSHOT_LAST_THIRD = {"5m": 100.0, "15m": 300.0}
MOONSHOT_MIN_P = Decimal("0.04")
MOONSHOT_MAX_ASK = Decimal("0.25")
MOONSHOT_STAKE = {
    "A": Decimal("10"),
    "B": Decimal("8"),
    "C": Decimal("6.50"),
    "D": Decimal("5"),
}


def moonshot_letter(model: Decimal, ask: Decimal) -> str:
    """Better letters are a larger chance of reversing for more than the price."""
    edge = model - ask
    if model >= Decimal("0.15") and edge >= Decimal("0.05"):
        return "A"
    if model >= Decimal("0.10") and edge >= Decimal("0"):
        return "B"
    if model >= Decimal("0.06"):
        return "C"
    return "D"


def moonshot_shares(letter: str, ask: Decimal, max_stake: Decimal, ask_size: Decimal) -> Decimal:
    if ask <= 0:
        return Decimal("0")
    stake = MOONSHOT_STAKE[letter]
    if max_stake > 0:
        stake = min(stake, max_stake)
    shares = (stake / ask).to_integral_value(rounding=ROUND_DOWN)
    return max(Decimal("0"), min(shares, ask_size))


def _quote_from_all_in(cost_per_share: Decimal, rate: Decimal) -> Decimal:
    """Undo a one-price taker fee so the double is measured on the quote."""
    if cost_per_share <= 0 or rate <= 0:
        return cost_per_share
    disc = (Decimal(1) + rate) ** 2 - 4 * rate * cost_per_share
    if disc <= 0:
        return cost_per_share
    return ((Decimal(1) + rate) - disc.sqrt()) / (2 * rate)


def _breakeven_bid(cost_per_share: Decimal, rate: Decimal) -> Decimal:
    """Bid where a sale pays the all-in cost, exit fee included."""
    if cost_per_share <= 0:
        return cost_per_share
    if rate <= 0:
        return cost_per_share
    disc = (Decimal(1) - rate) ** 2 + 4 * rate * cost_per_share
    return (-(Decimal(1) - rate) + disc.sqrt()) / (2 * rate)


def _tick_up(price: Decimal, tick: Decimal) -> Decimal:
    if tick <= 0:
        return price
    return (price / tick).to_integral_value(rounding=ROUND_UP) * tick


class Moonshot:
    """Buy a cheap side in the last third, then protect it after it doubles.

    Thesis: a contract priced under 25 cents in the last third of a 5-minute
    or 15-minute window sometimes finishes in the money more often than that
    price. It is only bought when the model still gives that side at least a
    4 percent chance, so a move that can no longer reverse is skipped. Nothing
    under 4 cents is bought. The grade sets the dollars: A is $10, B is $8,
    C is $6.50, D is $5. Once the bid is double the entry quote, a stop sits
    at the sale price that gets the cost and both taker fees back. It is not
    sold at the double. It is sold only if the bid comes back to that stop.
    """

    name = "moonshot"
    label = "Moonshot"
    version = "1"
    status = "paper"
    repeatable = True
    blurb = (
        "Last third of a 5-minute or 15-minute market. Buy 4¢ to just under 25¢ "
        "only when the model still gives that side at least a 4% chance. "
        "A grade risks $10, B $8, C $6.50, D $5. After the price doubles, "
        "stop at breakeven plus fees."
    )
    thesis = blurb

    def __init__(self, data_dir: Path | None = None) -> None:
        self._path = (data_dir or Path(os.environ.get("DATA_DIR", "data"))) / "moonshot_armed.json"
        self._armed: set[str] = set()
        if self._path.exists():
            try:
                loaded = json.loads(self._path.read_text())
                self._armed = {str(item) for item in loaded}
            except (OSError, json.JSONDecodeError, TypeError):
                self._armed = set()

    def _arm(self, condition_id: str) -> None:
        if condition_id in self._armed:
            return
        self._armed.add(condition_id)
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(sorted(self._armed)))
        except OSError:
            return

    def decide(self, view: MarketView) -> list[Intent]:
        held_outcome = next((side for side in ("Up", "Down") if view.held(side).size > 0), None)
        if held_outcome:
            return self._protect(view, held_outcome)
        if view.opened:
            return []
        latest = MOONSHOT_LAST_THIRD.get(view.duration)
        if latest is None or view.tte_seconds <= 0 or view.tte_seconds > latest:
            return []
        prob_up = _prob(view)
        if prob_up is None:
            return []
        best: Intent | None = None
        best_edge = None
        for outcome, prob in (("Up", prob_up), ("Down", 1 - prob_up)):
            book = view.up if outcome == "Up" else view.down
            ask = book.ask
            if ask is None or ask < MOONSHOT_MIN_P or ask >= MOONSHOT_MAX_ASK:
                continue
            if book.ask_size < view.min_size:
                continue
            model = Decimal(f"{prob:.6f}")
            if model < MOONSHOT_MIN_P:
                continue
            letter = moonshot_letter(model, ask)
            shares = moonshot_shares(letter, ask, Decimal("25"), book.ask_size)
            if shares < view.min_size:
                continue
            edge = model - ask
            intent = Intent(
                outcome=outcome,
                size=shares,
                max_price=ask,
                edge=edge,
                model_prob=float(model),
                reason=(
                    f"moonshot {outcome} p={model:.3f} ask={ask} grade {letter} "
                    f"${MOONSHOT_STAKE[letter]} tte={view.tte_seconds:.0f}s"
                ),
            )
            if best is None or edge > best_edge:
                best = intent
                best_edge = edge
        return [] if best is None else [best]

    def _protect(self, view: MarketView, outcome: str) -> list[Intent]:
        held = view.held(outcome)
        book = view.up if outcome == "Up" else view.down
        bid = book.bid
        if bid is None or held.avg is None or held.size <= 0:
            return []
        if view.fee_exponent == 1:
            entry = _quote_from_all_in(held.avg, view.fee_rate)
            stop = _tick_up(_breakeven_bid(held.avg, view.fee_rate), view.tick)
        else:
            entry = held.avg
            stop = _tick_up(held.avg, view.tick)
        if bid >= entry * 2:
            self._arm(view.condition_id)
        if view.condition_id not in self._armed or bid > stop:
            return []
        size = min(held.size, book.bid_size)
        if size < view.min_size:
            return []
        return [Intent(
            outcome=outcome,
            size=size,
            max_price=bid,
            edge=bid - held.avg,
            model_prob=None,
            reason=(
                f"moonshot stop {outcome} bid {bid} <= {stop} "
                f"after a double of {entry:.4f}"
            ),
            action="sell",
        )]


class FairValue5mEdge04(FairValue):
    """5-minute fair value at the original 4-cent edge, not the 6-cent hurdle."""

    name = "fair_value_5m_edge04"
    label = "Fair value 5m edge 4"
    version = "1"
    min_edge = Decimal("0.04")
    blurb = "Fair value on 5-minute markets only, at a 4-cent edge instead of 6. Same stake."
    thesis = blurb

    def decide(self, view: MarketView) -> list[Intent]:
        if view.duration != "5m":
            return []
        return _retag(super().decide(view), "5m-edge04 ")


class FairValue5mEdge03(FairValue):
    """5-minute fair value at a 3-cent edge."""

    name = "fair_value_5m_edge03"
    label = "Fair value 5m edge 3"
    version = "1"
    min_edge = Decimal("0.03")
    blurb = "Fair value on 5-minute markets only, at a 3-cent edge. Same stake and share math."
    thesis = blurb

    def decide(self, view: MarketView) -> list[Intent]:
        if view.duration != "5m":
            return []
        return _retag(super().decide(view), "5m-edge03 ")


class FairValueLastCallWide(FairValue):
    """Last call with a longer clock: last 3 minutes of a 5m, last 8 of a 15m."""

    name = "fair_value_last_call_wide"
    label = "Fair value last call wide"
    version = "1"
    blurb = "Fair value's 4-cent buy in the last 3 minutes of a 5-minute market or the last 8 of a 15-minute."
    thesis = blurb
    _window = {"5m": 180.0, "15m": 480.0}

    def decide(self, view: MarketView) -> list[Intent]:
        latest = self._window.get(view.duration)
        if latest is None or view.tte_seconds > latest:
            return []
        return _retag(super().decide(view), "last-wide ")


class FairValueLastCallEdge03(FairValueLastCall):
    """Last call's original clock, with a 3-cent edge."""

    name = "fair_value_last_call_edge03"
    label = "Fair value last call edge 3"
    version = "1"
    min_edge = Decimal("0.03")
    blurb = "Last call's clock, but the model only has to beat the ask by 3 cents."
    thesis = blurb


class LateMomentumOpen(LateMomentum):
    """Late momentum from 20 to 180 seconds, with a 0.75 standard-deviation lead."""

    name = "late_momentum_open"
    label = "Late momentum open"
    version = "1"
    blurb = "Late momentum from 20 to 180 seconds left, needing only a 0.75 standard-deviation lead."
    thesis = blurb

    def __init__(self, stake: Decimal = Decimal("15")) -> None:
        super().__init__(stake)
        self.tte_hi = 180.0
        self.z_min = 0.75


class LateMomentum15mWide(LateMomentum15m):
    """15-minute late momentum out to 3 minutes, at a 1.0 standard-deviation lead."""

    name = "late_momentum_15m_wide"
    label = "Late momentum 15m wide"
    version = "1"
    blurb = "15-minute late momentum from 20 to 180 seconds, at a 1.0 standard-deviation lead."
    thesis = blurb

    def __init__(self, stake: Decimal = Decimal("15")) -> None:
        super().__init__(stake)
        self.tte_hi = 180.0
        self.z_min = 1.0


class LateMomentum15mOpen(LateMomentum15m):
    """15-minute late momentum out to 4 minutes, at a 0.75 standard-deviation lead."""

    name = "late_momentum_15m_open"
    label = "Late momentum 15m open"
    version = "1"
    blurb = "15-minute late momentum from 20 to 240 seconds, at a 0.75 standard-deviation lead."
    thesis = blurb

    def __init__(self, stake: Decimal = Decimal("15")) -> None:
        super().__init__(stake)
        self.tte_hi = 240.0
        self.z_min = 0.75


class CrossWindowGap04(CrossWindow):
    """Cross-window lead of 4 cents instead of 8."""

    name = "cross_window_gap04"
    label = "5m leads 15m gap 4"
    version = "1"
    gap = Decimal("0.04")
    blurb = "Buy the 15-minute side when the 5-minute mid is only 4 cents past its ask."
    thesis = blurb


class CrossWindowEarly(CrossWindow):
    """A 5-cent lead, and the 15-minute market can be entered with 15 seconds left."""

    name = "cross_window_early"
    label = "5m leads 15m early"
    version = "1"
    gap = Decimal("0.05")
    min_tte = 15
    blurb = "A 5-cent lead from the 5-minute book, allowed until 15 seconds are left."
    thesis = blurb


class PairArbLoose(PairArb):
    """Pair arb when the all-in cost is under $1.00, not 99 cents."""

    name = "pair_arb_loose"
    label = "Pair arb loose"
    version = "1"
    cap = Decimal("1.00")
    blurb = "Buy both sides when asks plus fees are under $1.00. Same share count as pair arb."
    thesis = blurb


class PairArbLooser(PairArb):
    """Pair arb when the all-in cost is under $1.02."""

    name = "pair_arb_looser"
    label = "Pair arb looser"
    version = "1"
    cap = Decimal("1.02")
    blurb = "Buy both sides when asks plus fees are under $1.02. Same share count as pair arb."
    thesis = blurb


class PairArb15mLoose(PairArb15m):
    """15-minute pair arb under $1.00."""

    name = "pair_arb_15m_loose"
    label = "Pair arb 15m loose"
    version = "1"
    cap = Decimal("1.00")
    blurb = "15-minute pair arb when asks plus fees are under $1.00."
    thesis = blurb


class PairArb15mLooser(PairArb15m):
    """15-minute pair arb under $1.02."""

    name = "pair_arb_15m_looser"
    label = "Pair arb 15m looser"
    version = "1"
    cap = Decimal("1.02")
    blurb = "15-minute pair arb when asks plus fees are under $1.02."
    thesis = blurb


class ReversalScalpWide(ReversalScalp):
    """Reversal scalp that may enter until 4 minutes into the window."""

    name = "reversal_scalp_wide"
    label = "Reversal scalp wide"
    version = "1"
    blurb = "Reversal scalp with the early window extended to 4 minutes. Same share count."
    thesis = blurb

    def __init__(self, params: ReversalParams | None = None) -> None:
        base = params or ReversalParams.load()
        super().__init__(replace(base, early_hi=max(base.early_hi, 240.0)))


class ReversalScalpEasy(ReversalScalp):
    """Reversal scalp with an easier stretch and a 3-minute window."""

    name = "reversal_scalp_easy"
    label = "Reversal scalp easy"
    version = "1"
    blurb = "Reversal scalp needing a 1.25 standard-deviation move, entered through 3 minutes. Same shares."
    thesis = blurb

    def __init__(self, params: ReversalParams | None = None) -> None:
        base = params or ReversalParams.load()
        super().__init__(replace(base, z_min=min(base.z_min, 1.25), early_hi=max(base.early_hi, 180.0)))


class Research5mUpWide(FairValue):
    """The quiet 5-minute Up research band, widened. Does not use the fair-value edge test."""

    name = "research_5m_up_075_090_wide"
    label = "Research 5m up wide"
    version = "1"
    status = "paper"
    repeatable = False
    blurb = "Buy 5-minute Up when the ask is 65–90 cents, from 20 seconds left. Same $15 share math as the research rule."
    thesis = blurb

    def decide(self, view: MarketView) -> list[Intent]:
        return _research_up(view, Decimal("0.65"), Decimal("0.90"), "research-wide")


class Research5mUpEarly(FairValue):
    """5-minute Up a little cheaper than the original research band."""

    name = "research_5m_up_075_090_early"
    label = "Research 5m up early"
    version = "1"
    status = "paper"
    repeatable = False
    blurb = "Buy 5-minute Up when the ask is 70–92 cents, from 20 seconds left. Same $15 share math."
    thesis = blurb

    def decide(self, view: MarketView) -> list[Intent]:
        return _research_up(view, Decimal("0.70"), Decimal("0.92"), "research-early")


def _research_up(view: MarketView, lo: Decimal, hi: Decimal, tag: str) -> list[Intent]:
    if view.duration != "5m" or view.tte_seconds < 20:
        return []
    if view.held("Up").size or view.held("Down").size:
        return []
    ask = view.up.ask
    if ask is None or ask < lo or ask > hi or view.up.ask_size < view.min_size:
        return []
    shares = min((Decimal("15") / ask).to_integral_value(), view.up.ask_size)
    if shares < view.min_size:
        return []
    return [Intent(
        outcome="Up",
        size=shares,
        max_price=ask,
        edge=None,
        model_prob=None,
        reason=f"{tag} 5m Up ask={ask} band={lo}-{hi}",
    )]


class FairValueLoose(FairValue):
    """Fair value at a 2-cent edge, asks allowed up to 95 cents."""

    name = "fair_value_loose"
    label = "Fair value loose"
    version = "1"
    min_edge = Decimal("0.02")
    max_ask = Decimal("0.95")
    blurb = "Fair value with a 2-cent edge and asks up to 95 cents. Same stake. No buy under 30 cents."
    thesis = blurb


class FairValue15mLoose(FairValue15m):
    """15-minute fair value at a 2-cent edge, asks up to 95 cents."""

    name = "fair_value_15m_loose"
    label = "Fair value 15m loose"
    version = "1"
    min_edge = Decimal("0.02")
    max_ask = Decimal("0.95")
    blurb = "15-minute fair value, 2-cent edge, asks up to 95 cents. Same stake."
    thesis = blurb


class FairValueBookLoose(FairValueBook):
    """Fair value book gate, with a 2-cent edge and asks up to 95 cents."""

    name = "fair_value_book_loose"
    label = "Fair value book loose"
    version = "1"
    min_edge = Decimal("0.02")
    max_ask = Decimal("0.95")
    blurb = "Fair value book, 2-cent edge, asks up to 95 cents. The $25 depth check stays."
    thesis = blurb


class FairValueMidLoose(FairValueMid):
    """A wider middle of the window and a 2-cent edge."""

    name = "fair_value_mid_loose"
    label = "Fair value mid loose"
    version = "1"
    min_edge = Decimal("0.02")
    max_ask = Decimal("0.95")
    blurb = "Fair value from 30 seconds to 4 minutes left on a 5-minute market, or 1–12 minutes on a 15-minute. Edge 2 cents."
    thesis = blurb
    _window = {"5m": (30.0, 240.0), "15m": (60.0, 720.0)}


class FairValueSidesLoose(FairValueSides):
    """The two winning sides, at a 2-cent edge and asks up to 95 cents."""

    name = "fair_value_sides_loose"
    label = "Fair value sides loose"
    version = "1"
    min_edge = Decimal("0.02")
    max_ask = Decimal("0.95")
    blurb = "15-minute Down and 5-minute Up, 2-cent edge, asks up to 95 cents."
    thesis = blurb


class MakerQuoteLoose(MakerQuote):
    """Maker quote when fair value is 1 cent above the bid, on a 1-tick spread."""

    name = "maker_quote_loose"
    label = "Maker quote loose"
    version = "1"
    fair_gap = Decimal("0.01")
    spread_ticks = 1
    blurb = "Maker quote with a 1-cent fair gap and a 1-tick spread. Still 5 shares."
    thesis = blurb


class MakerQuote15mLoose(MakerQuote15m):
    """15-minute maker quote with the looser gap."""

    name = "maker_quote_15m_loose"
    label = "Maker quote 15m loose"
    version = "1"
    fair_gap = Decimal("0.01")
    spread_ticks = 1
    blurb = "15-minute maker quote, 1-cent fair gap, 1-tick spread. Still 5 shares."
    thesis = blurb


class Optimal215mDownLoose(Optimal215mDown):
    """15-minute Down with a 2-cent edge and asks from 30 to 75 cents."""

    name = "optimal2-15m-down-loose"
    label = "Optimal2 15m down loose"
    version = "1"
    edge_min = Decimal("0.02")
    ask_hi = Decimal("0.75")
    blurb = "15-minute Down, ask 30–75 cents, 2-cent edge, spot still within 15bp. Same stake."
    thesis = blurb


class Optimal2NearStrikeLoose(Optimal2NearStrike):
    """Near-strike fade with a 2-cent edge and asks up to 75 cents."""

    name = "optimal2-near-strike-loose"
    label = "Optimal2 near strike loose"
    version = "1"
    edge_min = Decimal("0.02")
    ask_hi = Decimal("0.75")
    blurb = "Near-strike fade, ask 30–75 cents, 2-cent edge. Same stake."
    thesis = blurb


class Optimal215mMakerDownLoose(Optimal215mMakerDown):
    """15-minute Down maker bid up to 75 cents, with a 1-cent fair gap."""

    name = "optimal2-15m-maker-down-loose"
    label = "Optimal2 15m maker down loose"
    version = "1"
    ask_hi = Decimal("0.75")
    fair_gap = Decimal("0.01")
    spread_ticks = 1
    blurb = "15-minute Down maker bid from 30–75 cents, fair value 1 cent above the bid. Still 5 shares."
    thesis = blurb
