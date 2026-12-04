"""Looser paper copies of fair value and maker quote.

Originals stay as they are. Share sizing is the parent rule: fair value
still spends its stake, maker quote still rests 5 shares. These copies
only change the edge, the clock, the price floor, or whether spot is
sitting near a round-number level.

Asks under 30 cents are skipped here so the other side can still be
taken. The engine blocks that band for every name that has not already
shown it makes money.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal

from btc_paper.strategies_phase2 import FairValue, MakerQuote
from btc_paper.types import Intent, MarketView, SideBook

_EMPTY = SideBook((), ())


def nearest_level(spot: Decimal, step: Decimal) -> tuple[Decimal, Decimal]:
    """Nearest multiple of ``step`` and the signed distance. Positive means spot is above it."""
    units = (spot / step).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    level = units * step
    return level, spot - level


def zone_role(outcome: str, above: bool) -> str:
    """Break trades through the level. Fade bets it holds."""
    if above:
        return "break" if outcome == "Up" else "fade"
    return "break" if outcome == "Down" else "fade"


def _near(spot: Decimal | None, step: Decimal, band: Decimal) -> tuple[Decimal, bool] | None:
    if spot is None or spot <= 0:
        return None
    level, dist = nearest_level(spot, step)
    if abs(dist) > band:
        return None
    return level, dist >= 0


@dataclass(frozen=True)
class FairSpec:
    name: str
    label: str
    blurb: str
    min_edge: Decimal
    duration: str | None = None
    elapsed_max: float | None = None
    tte_lo: float | None = None
    tte_hi: float | None = None
    windows: dict | None = None
    skip_15m_mid: bool = False
    open_late: bool = False
    min_book_usdc: Decimal | None = None
    max_ask: Decimal = Decimal("0.92")


@dataclass(frozen=True)
class MakerSpec:
    name: str
    label: str
    blurb: str
    fair_gap: Decimal
    duration: str | None = None
    elapsed_max: float | None = None
    skip_15m_mid: bool = False
    spread_ticks: int = 1


def _clock_ok(spec, view: MarketView) -> bool:
    if spec.duration and view.duration != spec.duration:
        return False
    if spec.elapsed_max is not None and view.elapsed_seconds > spec.elapsed_max:
        return False
    if getattr(spec, "tte_lo", None) is not None and view.tte_seconds < spec.tte_lo:
        return False
    if getattr(spec, "tte_hi", None) is not None and view.tte_seconds > spec.tte_hi:
        return False
    windows = getattr(spec, "windows", None)
    if windows is not None:
        band = windows.get(view.duration)
        if band is None or not (band[0] <= view.tte_seconds <= band[1]):
            return False
    if spec.skip_15m_mid and view.duration == "15m" and 300.0 <= view.tte_seconds <= 600.0:
        return False
    if getattr(spec, "open_late", False):
        if view.duration != "15m":
            return False
        if not (view.elapsed_seconds <= 180.0 or view.tte_seconds <= 240.0):
            return False
    return True


class TunedFairValue(FairValue):
    """Fair value with one looser clock, edge, or book gate. Stake math is unchanged."""

    def __init__(self, spec: FairSpec, stake: Decimal) -> None:
        super().__init__(stake)
        self.spec = spec
        self.name = spec.name
        self.label = spec.label
        self.blurb = spec.blurb
        self.thesis = spec.blurb
        self.min_edge = spec.min_edge
        self.min_ask = Decimal("0.30")
        self.max_ask = spec.max_ask
        self.status = "paper"
        self.version = "1"
        self.repeatable = False

    def decide(self, view: MarketView) -> list[Intent]:
        if not _clock_ok(self.spec, view):
            return []
        intents = FairValue.decide(self, view)
        if self.spec.min_book_usdc is None:
            return _tag(intents, self.name)
        kept = []
        for intent in intents:
            book = view.up if intent.outcome == "Up" else view.down
            if book.ask is None or book.ask * book.ask_size < self.spec.min_book_usdc:
                continue
            kept.append(intent)
        return _tag(kept, self.name)


class TunedMaker(MakerQuote):
    """Maker quote with a looser gap. Still 5 shares, and no bid under 30 cents."""

    def __init__(self, spec: MakerSpec) -> None:
        self.spec = spec
        self.name = spec.name
        self.label = spec.label
        self.blurb = spec.blurb
        self.fair_gap = spec.fair_gap
        self.spread_ticks = spec.spread_ticks
        self.shares = Decimal("5")
        self.status = "paper"
        self.version = "1"
        self.repeatable = True

    @property
    def thesis(self) -> str:
        return self.blurb

    def decide(self, view: MarketView) -> list[Intent]:
        if not _clock_ok(self.spec, view):
            return []
        if view.tte_seconds < 25 or view.held("Up").size or view.held("Down").size:
            return []
        return _maker_quotes(self, view, gap_for=lambda _outcome: self.fair_gap, tag=self.name)


class LiquidityFair(FairValue):
    """Fair value only near a round BTC level. A fade needs more edge. A break needs less."""

    def __init__(
        self,
        name: str,
        label: str,
        blurb: str,
        stake: Decimal,
        step: Decimal,
        band: Decimal,
        mode: str,
        duration: str | None,
        fade_edge: Decimal,
        break_edge: Decimal,
    ) -> None:
        super().__init__(stake)
        self.name = name
        self.label = label
        self.blurb = blurb
        self.thesis = blurb
        self.step = step
        self.band = band
        self.mode = mode
        self.duration = duration
        self.fade_edge = fade_edge
        self.break_edge = break_edge
        self.min_ask = Decimal("0.30")
        self.max_ask = Decimal("0.92")
        self.status = "paper"
        self.version = "1"
        self.repeatable = False

    def decide(self, view: MarketView) -> list[Intent]:
        if self.duration and view.duration != self.duration:
            return []
        if view.tte_seconds < 20 or view.held("Up").size or view.held("Down").size:
            return []
        near = _near(view.spot, self.step, self.band)
        if near is None:
            return []
        level, above = near
        best: Intent | None = None
        for outcome in ("Up", "Down"):
            role = zone_role(outcome, above)
            if self.mode not in ("both", role):
                continue
            self.min_edge = self.fade_edge if role == "fade" else self.break_edge
            alt = replace(view, down=_EMPTY) if outcome == "Up" else replace(view, up=_EMPTY)
            found = FairValue.decide(self, alt)
            if not found or found[0].outcome != outcome:
                continue
            intent = replace(found[0], reason=f"{self.name} {role} ${level} {found[0].reason}")
            if best is None or (intent.edge or 0) > (best.edge or 0):
                best = intent
        return [] if best is None else [best]


class LiquidityMaker(MakerQuote):
    """Maker quote only near a round BTC level. A fade rests further from fair. A break rests closer."""

    def __init__(
        self,
        name: str,
        label: str,
        blurb: str,
        step: Decimal,
        band: Decimal,
        mode: str,
        duration: str | None,
        fade_gap: Decimal,
        break_gap: Decimal,
    ) -> None:
        self.name = name
        self.label = label
        self.blurb = blurb
        self.step = step
        self.band = band
        self.mode = mode
        self.duration = duration
        self.fade_gap = fade_gap
        self.break_gap = break_gap
        self.shares = Decimal("5")
        self.spread_ticks = 1
        self.status = "paper"
        self.version = "1"
        self.repeatable = True

    @property
    def thesis(self) -> str:
        return self.blurb

    def decide(self, view: MarketView) -> list[Intent]:
        if self.duration and view.duration != self.duration:
            return []
        if view.tte_seconds < 25 or view.held("Up").size or view.held("Down").size:
            return []
        near = _near(view.spot, self.step, self.band)
        if near is None:
            return []
        _level, above = near

        def gap_for(outcome: str) -> Decimal | None:
            role = zone_role(outcome, above)
            if self.mode not in ("both", role):
                return None
            return self.fade_gap if role == "fade" else self.break_gap

        return _maker_quotes(self, view, gap_for=gap_for, tag=f"{self.name} ${near[0]}")


def _maker_quotes(strategy, view: MarketView, gap_for, tag: str) -> list[Intent]:
    from btc_paper.strategies_phase2 import _prob

    prob = _prob(view)
    if prob is None:
        return []
    intents = []
    for outcome, fair, book in (
        ("Up", Decimal(f"{prob:.4f}"), view.up),
        ("Down", Decimal(f"{1 - prob:.4f}"), view.down),
    ):
        gap = gap_for(outcome)
        if gap is None or book.bid is None or book.ask is None:
            continue
        if book.ask - book.bid < view.tick * strategy.spread_ticks:
            continue
        price = book.bid
        if price < Decimal("0.30") or price > Decimal("0.95") or price >= book.ask:
            continue
        if fair < price + gap:
            continue
        intents.append(Intent(
            outcome=outcome,
            size=strategy.shares,
            max_price=price,
            edge=fair - price,
            model_prob=float(fair),
            reason=f"{tag} bid {outcome} at {price} fair={fair}",
            style="maker",
        ))
    intents.sort(key=lambda item: item.edge or 0, reverse=True)
    return intents[:1]


def _tag(intents: list[Intent], name: str) -> list[Intent]:
    return [replace(intent, reason=f"{name} {intent.reason}") for intent in intents]


def _fair_specs() -> list[FairSpec]:
    e2 = Decimal("0.02")
    e3 = Decimal("0.03")
    e5 = Decimal("0.05")
    d8 = Decimal("8")
    d12 = Decimal("12")
    wide = {"5m": (40.0, 240.0), "15m": (90.0, 750.0)}
    mid_band = {"5m": (50.0, 200.0), "15m": (100.0, 700.0)}
    return [
        FairSpec("fair_value_edge02", "Fair value edge 2", "Fair value, 2-cent edge, asks 30–92 cents, both windows.", e2),
        FairSpec("fair_value_edge03", "Fair value edge 3", "Fair value, 3-cent edge, asks 30–92 cents, both windows.", e3),
        FairSpec("fair_value_edge05", "Fair value edge 5", "Fair value, 5-cent edge, asks 30–92 cents, both windows.", e5),
        FairSpec("fair_value_5m_edge02", "Fair value 5m edge 2", "Fair value on 5-minute markets, 2-cent edge, asks from 30 cents.", e2, duration="5m"),
        FairSpec("fair_value_5m_floor_edge03", "Fair value 5m floor", "Fair value on 5-minute markets, 3-cent edge, asks from 30 cents.", e3, duration="5m"),
        FairSpec("fair_value_floor30_edge02", "Fair value floor edge 2", "Fair value, 2-cent edge, hard skip under 30 cents.", e2),
        FairSpec("fair_value_early_edge02", "Fair value early edge 2", "Fair value in the first 2 minutes, 2-cent edge, asks from 30 cents.", e2, elapsed_max=120),
        FairSpec("fair_value_skip_mid15", "Fair value skip mid 15", "Fair value, 3-cent edge, skipping the middle 5 minutes of a 15-minute window.", e3, skip_15m_mid=True),
        FairSpec("fair_value_15m_edge02", "Fair value 15m edge 2", "15-minute fair value, 2-cent edge, asks from 30 cents.", e2, duration="15m"),
        FairSpec("fair_value_15m_edge03", "Fair value 15m edge 3", "15-minute fair value, 3-cent edge, asks from 30 cents.", e3, duration="15m"),
        FairSpec("fair_value_15m_early", "Fair value 15m early", "15-minute fair value in the first 2 minutes, 2-cent edge.", e2, duration="15m", elapsed_max=120),
        FairSpec("fair_value_15m_skip_mid", "Fair value 15m skip mid", "15-minute fair value, 2-cent edge, skipping the middle 5 minutes.", e2, duration="15m", skip_15m_mid=True),
        FairSpec("fair_value_15m_floor30_edge03", "Fair value 15m floor", "15-minute fair value, 3-cent edge, asks from 30 cents.", e3, duration="15m"),
        FairSpec("fair_value_15m_open_late", "Fair value 15m open late", "15-minute fair value in the first 3 minutes or the last 4, 2-cent edge.", e2, open_late=True),
        FairSpec("fair_value_15m_edge02_wide", "Fair value 15m wide", "15-minute fair value, 2-cent edge, asks from 30 to 95 cents.", e2, duration="15m", max_ask=Decimal("0.95")),
        FairSpec("fair_value_15m_early_edge03", "Fair value 15m early 3", "15-minute fair value in the first 3 minutes, 3-cent edge.", e3, duration="15m", elapsed_max=180),
        FairSpec("fair_value_book_d8_edge02", "Fair value book $8", "Fair value when at least $8 sits on the ask, 2-cent edge.", e2, min_book_usdc=d8),
        FairSpec("fair_value_book_d12_edge03", "Fair value book $12", "Fair value when at least $12 sits on the ask, 3-cent edge.", e3, min_book_usdc=d12),
        FairSpec("fair_value_book_5m_edge02", "Fair value book 5m", "5-minute fair value, $8 on the ask, 2-cent edge.", e2, duration="5m", min_book_usdc=d8),
        FairSpec("fair_value_book_15m_edge02", "Fair value book 15m", "15-minute fair value, $8 on the ask, 2-cent edge.", e2, duration="15m", min_book_usdc=d8),
        FairSpec("fair_value_book_early", "Fair value book early", "Fair value in the first 2.5 minutes, $8 on the ask, 2-cent edge.", e2, elapsed_max=150, min_book_usdc=d8),
        FairSpec("fair_value_book_floor30", "Fair value book floor", "Fair value, $10 on the ask, 3-cent edge, asks from 30 cents.", e3, min_book_usdc=Decimal("10")),
        FairSpec("fair_value_book_skip_mid", "Fair value book skip mid", "Fair value, $8 on the ask, skipping the middle of a 15-minute window.", e2, skip_15m_mid=True, min_book_usdc=d8),
        FairSpec("fair_value_book_15m_early", "Fair value book 15m early", "15-minute fair value in the first 3 minutes, $8 on the ask, 2-cent edge.", e2, duration="15m", elapsed_max=180, min_book_usdc=d8),
        FairSpec("fair_value_mid_wide_edge02", "Fair value mid wide 2", "Wider middle: 40–240s left on 5m, 90–750s on 15m, 2-cent edge.", e2, windows=wide),
        FairSpec("fair_value_mid_wide_edge03", "Fair value mid wide 3", "Same wider middle, 3-cent edge.", e3, windows=wide),
        FairSpec("fair_value_mid_5m_edge02", "Fair value mid 5m", "5-minute fair value with 30–250s left, 2-cent edge.", e2, duration="5m", windows={"5m": (30.0, 250.0)}),
        FairSpec("fair_value_mid_15m_open", "Fair value mid 15m open", "15-minute fair value in the first 3 minutes, 2-cent edge.", e2, duration="15m", elapsed_max=180),
        FairSpec("fair_value_mid_floor30", "Fair value mid floor", "Middle band, asks 30–80 cents, 3-cent edge.", e3, windows=mid_band, max_ask=Decimal("0.80")),
        FairSpec("fair_value_mid_early", "Fair value mid early", "Fair value in the first 2 minutes of either window, 2-cent edge.", e2, elapsed_max=120),
    ]


def _maker_specs() -> list[MakerSpec]:
    g1 = Decimal("0.01")
    g15 = Decimal("0.015")
    g2 = Decimal("0.02")
    return [
        MakerSpec("maker_quote_gap01", "Maker quote gap 1", "Maker quote, 1-cent fair gap, 1-tick spread, bids from 30 cents. Still 5 shares.", g1),
        MakerSpec("maker_quote_gap015", "Maker quote gap 1.5", "Maker quote, 1.5-cent fair gap, 1-tick spread, bids from 30 cents. Still 5 shares.", g15),
        MakerSpec("maker_quote_5m_gap01", "Maker quote 5m gap 1", "5-minute maker quote, 1-cent gap, bids from 30 cents. Still 5 shares.", g1, duration="5m"),
        MakerSpec("maker_quote_early", "Maker quote early", "Maker quote in the first 2.5 minutes, 1-cent gap. Still 5 shares.", g1, elapsed_max=150),
        MakerSpec("maker_quote_floor30", "Maker quote floor", "Maker quote, 2-cent gap, 1-tick spread, no bid under 30 cents. Still 5 shares.", g2),
        MakerSpec("maker_quote_skip_mid15", "Maker quote skip mid", "Maker quote, 1-cent gap, skipping the middle of a 15-minute window. Still 5 shares.", g1, skip_15m_mid=True),
        MakerSpec("maker_quote_15m_gap01", "Maker quote 15m gap 1", "15-minute maker quote, 1-cent gap, bids from 30 cents. Still 5 shares.", g1, duration="15m"),
        MakerSpec("maker_quote_15m_early", "Maker quote 15m early", "15-minute maker quote in the first 3 minutes, 1-cent gap. Still 5 shares.", g1, duration="15m", elapsed_max=180),
        MakerSpec("maker_quote_15m_floor30", "Maker quote 15m floor", "15-minute maker quote, 1.5-cent gap, no bid under 30 cents. Still 5 shares.", g15, duration="15m"),
        MakerSpec("maker_quote_15m_skip_mid", "Maker quote 15m skip mid", "15-minute maker quote, 1-cent gap, skipping the middle 5 minutes. Still 5 shares.", g1, duration="15m", skip_15m_mid=True),
    ]


def mutation_strategies(stake: Decimal = Decimal("15")) -> list:
    """Ten level overlays plus forty looser copies. All of them can enter."""
    step100 = Decimal("100")
    band100 = Decimal("35")
    step250 = Decimal("250")
    band250 = Decimal("60")
    fade = Decimal("0.05")
    break_edge = Decimal("0.02")
    fade_gap = Decimal("0.03")
    break_gap = Decimal("0.01")
    made: list = []
    for duration in ("5m", "15m"):
        made.append(LiquidityFair(
            f"fair_value_liq_fade_{duration}",
            f"Fair value fade {duration}",
            f"Fair value fading a nearby $100 level on {duration}. Needs 5 cents of edge. Asks from 30 cents.",
            stake, step100, band100, "fade", duration, fade, break_edge,
        ))
        made.append(LiquidityFair(
            f"fair_value_liq_break_{duration}",
            f"Fair value break {duration}",
            f"Fair value trading with a break of a nearby $100 level on {duration}. Needs 2 cents of edge.",
            stake, step100, band100, "break", duration, fade, break_edge,
        ))
        made.append(LiquidityMaker(
            f"maker_quote_liq_fade_{duration}",
            f"Maker quote fade {duration}",
            f"Maker quote fading a nearby $100 level on {duration}. Fair value must be 3 cents above the bid. Still 5 shares.",
            step100, band100, "fade", duration, fade_gap, break_gap,
        ))
        made.append(LiquidityMaker(
            f"maker_quote_liq_break_{duration}",
            f"Maker quote break {duration}",
            f"Maker quote trading with a break of a nearby $100 level on {duration}. 1-cent gap. Still 5 shares.",
            step100, band100, "break", duration, fade_gap, break_gap,
        ))
    made.append(LiquidityFair(
        "fair_value_liq_round250",
        "Fair value $250 level",
        "Fair value within $60 of a $250 level, either window. A fade needs 5 cents. A break needs 2.",
        stake, step250, band250, "both", None, fade, break_edge,
    ))
    made.append(LiquidityMaker(
        "maker_quote_liq_round250",
        "Maker quote $250 level",
        "Maker quote within $60 of a $250 level, either window. Fade gap 3 cents, break gap 1 cent. Still 5 shares.",
        step250, band250, "both", None, fade_gap, break_gap,
    ))
    made.extend(TunedFairValue(spec, stake) for spec in _fair_specs())
    made.extend(TunedMaker(spec) for spec in _maker_specs())
    return made
