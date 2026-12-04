"""Two readings of @gaziozmn1, plus a do-nothing control.

Posted rules
    The paid post (the Grok Bot $10,774 writeup) says: 5-minute BTC only,
    enter with about two minutes left, buy only when a side is at least
    5 cents too cheap after the fee, never pay above 70 cents, stake $15,
    and skip the rest. Their own post says buying every cheap side lost
    money until they added that filter.

Wallet behavior
    The linked profile viniangusso (0x03b4c58b1bb31007cb97e2c8f2216d33c805d29c)
    does not trade that way. On 1 Dec 2026 the public book showed about
    $23,042 realized after $7,285 of fees since 5 Oct 2026, plus about
    $1,158 of rebates. Recent entries were mostly in the first 90 seconds
    of the 5-minute window, not at the two-minute mark. Where both sides
    were held, the median Up+Down average price was about 98 cents.
    This strategy copies that observable behavior: open a leg only when a
    side is offered at 49 cents or less, then buy the other side only when
    the all-in pair (prices plus taker fees) stays at or under 97 cents.
    Until the second leg fills, the position is a directional bet.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_DOWN
from pathlib import Path

from btc_paper.fees import taker_fee
from btc_paper.probs import p_finish_up
from btc_paper.types import Intent, MarketView

POSTED_MIN_EDGE = Decimal("0.05")
POSTED_MAX_PRICE = Decimal("0.70")
POSTED_STAKE = Decimal("15")
WALLET_OPEN_MAX = Decimal("0.49")
WALLET_PAIR_MAX = Decimal("0.97")  # all-in, fees included
WALLET_CLIP = Decimal("10")
WALLET_MAX_PER_SIDE = Decimal("50")
WALLET_COOLDOWN_MS = 8_000


def _shares_for_stake(stake: Decimal, ask: Decimal, min_size: Decimal) -> Decimal | None:
    if ask <= 0:
        return None
    count = (stake / ask).to_integral_value(rounding=ROUND_DOWN)
    if count < min_size:
        return None
    return count


def _edge(prob: float, ask: Decimal, size: Decimal, view: MarketView) -> Decimal:
    fee = taker_fee(size, ask, view.fee_rate, view.fee_exponent)
    return Decimal(f"{prob:.6f}") - ask - (fee / size)


class DoNothing:
    name = "do_nothing"
    label = "Do nothing"
    version = "1"
    status = "paper"
    repeatable = False
    thesis = "Control. Never sends an order, so its P&L stays at zero."
    blurb = thesis

    def decide(self, view: MarketView) -> list[Intent]:
        return []


class GaziPosted:
    """The rules written in the post, not the fills in the linked wallet."""

    name = "gazi_posted"
    label = "Posted rules"
    version = "1"
    status = "paper"
    thesis = (
        "The paid Grok post's operational rule: 5-minute markets, about two "
        "minutes left, 5 cents of edge after the taker fee, never above 70 cents."
    )
    repeatable = False
    blurb = (
        "5-minute markets, about two minutes left, 5 cents of edge after the "
        "taker fee, never above 70 cents, $15. Skips everything else."
    )

    def __init__(self, stake: Decimal = POSTED_STAKE) -> None:
        self.stake = stake
        self.min_edge = POSTED_MIN_EDGE
        self.tte_lo = 90
        self.tte_hi = 150

    def decide(self, view: MarketView) -> list[Intent]:
        if view.duration != "5m":
            return []
        if not (self.tte_lo <= view.tte_seconds <= self.tte_hi):
            return []
        if view.held("Up").size > 0 or view.held("Down").size > 0:
            return []
        spot = view.spot_twap or view.spot
        if spot is None or view.price_to_beat is None or view.price_to_beat <= 0:
            return []
        p_up = p_finish_up(
            float(spot),
            float(view.price_to_beat),
            view.sigma_per_sqrt_s,
            view.tte_seconds,
            view.lookback_seconds,
        )
        candidates: list[Intent] = []
        for outcome, prob, book in (
            ("Up", p_up, view.up),
            ("Down", 1.0 - p_up, view.down),
        ):
            ask = book.ask
            if ask is None or ask > POSTED_MAX_PRICE or ask < Decimal("0.05"):
                continue
            if book.ask_size < view.min_size:
                continue
            size = _shares_for_stake(self.stake, ask, view.min_size)
            if size is None:
                continue
            size = min(size, book.ask_size)
            if size < view.min_size:
                continue
            edge = _edge(prob, ask, size, view)
            if edge < self.min_edge:
                continue
            cap = min(POSTED_MAX_PRICE, ask + view.tick)
            candidates.append(
                Intent(
                    outcome=outcome,
                    size=size,
                    max_price=cap,
                    edge=edge,
                    model_prob=prob,
                    reason=(
                        f"posted {outcome} p={prob:.2f} ask={ask} "
                        f"edge={edge:.3f} tte={view.tte_seconds:.0f}s"
                    ),
                )
            )
        if not candidates:
            return []
        candidates.sort(key=lambda item: item.edge or Decimal("0"), reverse=True)
        return [candidates[0]]


class GaziPostedWide(GaziPosted):
    """Posted rules, with a wider clock. Same stake and share math."""

    name = "gazi_posted_wide"
    label = "Posted rules wide"
    version = "1"
    blurb = "Posted rules on 5-minute markets from 60 to 210 seconds left. Same $15 stake and 5-cent edge."
    thesis = blurb

    def __init__(self, stake: Decimal = POSTED_STAKE) -> None:
        super().__init__(stake)
        self.tte_lo = 60
        self.tte_hi = 210


class GaziPostedEdge(GaziPosted):
    """Posted rules, with a 3-cent edge instead of 5. Same clock and stake."""

    name = "gazi_posted_edge"
    label = "Posted rules edge"
    version = "1"
    blurb = "Posted rules, same two-minute clock, but the model only has to beat the ask by 3 cents."
    thesis = blurb

    def __init__(self, stake: Decimal = POSTED_STAKE) -> None:
        super().__init__(stake)
        self.min_edge = Decimal("0.03")


class GaziWallet:
    """Early cheap leg, second leg only if the pair stays cheap after fees."""

    name = "gazi_wallet"
    label = "Wallet pairs"
    version = "1"
    status = "paper"
    thesis = (
        "The linked wallet buys a cheap leg early and the other side only "
        "when the all-in pair stays under 97 cents. One leg alone can lose."
    )
    repeatable = True
    blurb = (
        "What the linked wallet's recent fills look like: buy a side at 49¢ "
        "or less early in the window, then the other side only when both "
        "averages plus taker fees stay at or under 97¢. One leg alone can lose."
    )

    def __init__(self) -> None:
        self._last_ms: dict[tuple[str, str], int] = {}

    def decide(self, view: MarketView) -> list[Intent]:
        if view.duration not in {"5m", "15m"}:
            return []
        if view.tte_seconds < 45:
            return []
        up = view.held("Up")
        down = view.held("Down")
        opening = up.size == 0 and down.size == 0
        if opening and not (20 <= view.elapsed_seconds <= 100):
            return []
        choices: list[Intent] = []
        for outcome, book, mine, other in (
            ("Up", view.up, up, down),
            ("Down", view.down, down, up),
        ):
            intent = self._clip(view, outcome, book.ask, book.ask_size, mine, other, opening)
            if intent is not None:
                choices.append(intent)
        if not choices:
            return []
        # Completing a pair beats opening a second cheap leg in the same second.
        choices.sort(key=lambda item: (item.edge or Decimal("-1")), reverse=True)
        chosen = choices[0]
        self._last_ms[(view.condition_id, chosen.outcome)] = view.now_ms
        return [chosen]

    def _clip(self, view, outcome, ask, ask_size, mine, other, opening) -> Intent | None:
        if ask is None or ask_size < view.min_size:
            return None
        key = (view.condition_id, outcome)
        if view.now_ms - self._last_ms.get(key, 0) < WALLET_COOLDOWN_MS:
            return None
        room = WALLET_MAX_PER_SIDE - mine.size
        clip = min(WALLET_CLIP, ask_size, room)
        if clip < view.min_size:
            return None
        fee = taker_fee(clip, ask, view.fee_rate, view.fee_exponent)
        new_cost = mine.cost + clip * ask + fee
        new_size = mine.size + clip
        new_avg = new_cost / new_size
        if other.size == 0:
            if not opening or ask > WALLET_OPEN_MAX:
                return None
            edge = WALLET_OPEN_MAX - ask
            reason = f"open {outcome} at {ask}"
        else:
            # Catch up the smaller side. Do not keep lifting the side we already hold more of.
            if mine.size >= other.size:
                return None
            pair = new_avg + (other.cost / other.size)
            if pair > WALLET_PAIR_MAX:
                return None
            edge = Decimal(1) - pair
            reason = f"pair {outcome} at {ask}, all-in {pair:.3f}"
        return Intent(
            outcome=outcome,
            size=clip,
            max_price=ask,
            edge=edge,
            model_prob=None,
            reason=reason,
        )


def _fair_value_optimized(stake: Decimal, data_dir: Path | None):
    from btc_paper.fair_opt import FairValueOptimized
    return FairValueOptimized(stake, data_dir)


def _fair_value_optimized_edge(stake: Decimal, data_dir: Path | None):
    from btc_paper.fair_opt import FairValueOptimizedEdge
    return FairValueOptimizedEdge(stake, data_dir)


def _fair_value_optimized_open(stake: Decimal, data_dir: Path | None):
    from btc_paper.fair_opt import FairValueOptimizedOpen
    return FairValueOptimizedOpen(stake, data_dir)


def build_strategies(stake: Decimal = POSTED_STAKE, data_dir: Path | None = None) -> list:
    from btc_paper.strategies_phase2 import (
        CrossWindow,
        FairValue,
        FairValueFloor30,
        FairValueSides,
        FairValueSidesLoose,
        FairValueNoChase,
        FairValueLoose,
        Optimal215mDown,
        Optimal215mDownLoose,
        Optimal2NearStrike,
        Optimal2NearStrikeLoose,
        Optimal215mMakerDown,
        Optimal215mMakerDownLoose,
        FairValue15m,
        FairValue15mLoose,
        FairValue5m,
        FairValue5mEdge04,
        FairValue5mEdge03,
        FairValueBook,
        FairValueBookLoose,
        FairValueMid,
        FairValueMidLoose,
        FairValueLastCall,
        FairValueLastCallWide,
        FairValueLastCallEdge03,
        LateMomentum,
        LateMomentum15m,
        LateMomentumWide,
        LateMomentumOpen,
        LateMomentum15mWide,
        LateMomentum15mOpen,
        Moonshot,
        MakerQuote,
        MakerQuoteLoose,
        MakerQuote15m,
        MakerQuote15mLoose,
        PairArb,
        PairArbLoose,
        PairArbLooser,
        PairArb15m,
        PairArb15mLoose,
        PairArb15mLooser,
        CrossWindowGap04,
        CrossWindowEarly,
        ReversalParams,
        ReversalScalp,
        ReversalScalpWide,
        ReversalScalpEasy,
        Research5mUpWide,
        Research5mUpEarly,
    )

    from btc_paper.experiments import evolved_strategies
    from btc_paper.mutations import mutation_strategies

    return [
        ReversalScalp(ReversalParams.load(data_dir)),
        ReversalScalpWide(),
        ReversalScalpEasy(),
        Research5mUpWide(stake),
        Research5mUpEarly(stake),
        FairValue(stake),
        FairValueLoose(stake),
        FairValueFloor30(stake),
        FairValueSides(stake),
        FairValueSidesLoose(stake),
        FairValueNoChase(stake),
        Optimal215mDown(stake),
        Optimal215mDownLoose(stake),
        Optimal2NearStrike(stake),
        Optimal2NearStrikeLoose(stake),
        Optimal215mMakerDown(),
        Optimal215mMakerDownLoose(),
        _fair_value_optimized(stake, data_dir),
        _fair_value_optimized_edge(stake, data_dir),
        _fair_value_optimized_open(stake, data_dir),
        FairValue15m(stake),
        FairValue15mLoose(stake),
        FairValue5m(stake),
        FairValue5mEdge04(stake),
        FairValue5mEdge03(stake),
        FairValueBook(stake),
        FairValueBookLoose(stake),
        FairValueMid(stake),
        FairValueMidLoose(stake),
        FairValueLastCall(stake),
        FairValueLastCallWide(stake),
        FairValueLastCallEdge03(stake),
        Moonshot(data_dir),
        LateMomentum(stake),
        LateMomentum15m(stake),
        LateMomentumWide(stake),
        LateMomentumOpen(stake),
        LateMomentum15mWide(stake),
        LateMomentum15mOpen(stake),
        CrossWindow(stake),
        CrossWindowGap04(stake),
        CrossWindowEarly(stake),
        PairArb(),
        PairArbLoose(),
        PairArbLooser(),
        PairArb15m(),
        PairArb15mLoose(),
        PairArb15mLooser(),
        MakerQuote(),
        MakerQuoteLoose(),
        MakerQuote15m(),
        MakerQuote15mLoose(),
        GaziPosted(stake=stake),
        GaziPostedWide(stake=stake),
        GaziPostedEdge(stake=stake),
        GaziWallet(),
        DoNothing(),
        *mutation_strategies(stake),
        *evolved_strategies(),
    ]
