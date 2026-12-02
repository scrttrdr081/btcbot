"""Grade a proposed buy, resize it, then let the reviewer veto it.

The strategy still chooses the setup and the starting share count. This step
runs before the paper executor:

- A is the best structural setup. It may be up to 50% more shares than that
  starting count, and only the portion justified by the slice's win rate.
- B keeps the starting count.
- C is 12.5% smaller.
- D is 25% smaller.
- The reviewer vetoes a buy when that slice has eight or more settled trades
  and they lost money, or when the resized order is below the minimum size.
  A veto never reaches the executor. Sells are not resized and are not vetoed.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_DOWN

from btc_paper.types import Intent, MarketView

_LETTERS = "ABCD"
_FACTOR = {
    "B": Decimal("1"),
    "C": Decimal("0.875"),
    "D": Decimal("0.75"),
}


@dataclass(frozen=True)
class SetupGrade:
    letter: str
    outcome: str
    win_rate: float | None
    sample: int
    pnl: Decimal
    base_size: Decimal
    sized_size: Decimal
    allowed: bool
    reason: str
    intent: Intent | None


def _ask(view: MarketView, intent: Intent) -> Decimal:
    book = view.up if intent.outcome == "Up" else view.down
    return book.ask if book.ask is not None else intent.max_price


def structural_grade(view: MarketView, intent: Intent) -> str:
    """Letter from the book and the clock, before the settled win rate."""
    ask = _ask(view, intent)
    other = view.down if intent.outcome == "Up" else view.up
    edge = intent.edge
    if ask < Decimal("0.20") or ask > Decimal("0.90"):
        return "D"
    if other.ask is not None and other.ask >= Decimal("0.90"):
        return "D"
    if view.duration == "5m" and intent.outcome == "Down":
        return "D"
    if edge is not None and edge >= Decimal("0.15"):
        return "D"
    late_five = view.duration == "5m" and view.tte_seconds < 60
    modest_edge = edge is None or (Decimal("0.04") <= edge < Decimal("0.10"))
    if Decimal("0.30") <= ask <= Decimal("0.50") and modest_edge and not late_five:
        return "A"
    if Decimal("0.30") <= ask <= Decimal("0.75") and (edge is None or edge < Decimal("0.10")) and not late_five:
        return "B"
    return "C"


def _raise_letter(letter: str) -> str:
    index = _LETTERS.index(letter)
    return _LETTERS[max(0, index - 1)]


def apply_history(letter: str, win_rate: float | None, sample: int, pnl: Decimal) -> str:
    if sample < 8 or win_rate is None:
        return letter
    if pnl <= 0 or win_rate <= 0.40:
        return "D"
    if win_rate >= 0.60 and pnl > 0:
        return _raise_letter(letter)
    return letter


def size_for_grade(base_size: Decimal, letter: str, win_rate: float | None, sample: int, price: Decimal, max_stake: Decimal) -> Decimal:
    """Shares after the grade. Never more than 50% above the starting size."""
    if letter == "A":
        lift = Decimal("0")
        if sample >= 8 and win_rate is not None and win_rate > 0.5:
            lift = Decimal(str(min(1.0, (win_rate - 0.5) / 0.5)))
        factor = Decimal("1") + Decimal("0.5") * lift
    else:
        factor = _FACTOR[letter]
    shares = (base_size * factor).to_integral_value(rounding=ROUND_DOWN)
    ceiling = (base_size * Decimal("1.5")).to_integral_value(rounding=ROUND_DOWN)
    shares = min(shares, ceiling)
    if price > 0 and max_stake > 0:
        stake_cap = (max_stake / price).to_integral_value(rounding=ROUND_DOWN)
        shares = min(shares, stake_cap)
    if shares < 0:
        return Decimal("0")
    return shares


def review_setup(letter: str, shares: Decimal, min_size: Decimal, sample: int, pnl: Decimal) -> tuple[bool, str]:
    """Second step. A losing settled slice, or a size under the minimum, is a veto."""
    if sample >= 8 and pnl <= 0:
        return False, f"veto: {sample} similar trades lost {pnl:.2f}"
    if shares < min_size:
        return False, f"veto: {shares} shares is below the minimum {min_size}"
    return True, f"review passed grade {letter}"


def _similar(history: list[dict], strategy: str, duration: str, outcome: str, ask: Decimal) -> tuple[float | None, int, Decimal]:
    same = [
        row for row in history
        if row["strategy"] == strategy and row["duration"] == duration and row["outcome"] == outcome
    ]
    close = [row for row in same if abs(Decimal(str(row["ask"])) - ask) <= Decimal("0.10")]
    chosen = close if len(close) >= 8 else same
    if len(chosen) < 8:
        return None, len(chosen), sum((Decimal(str(row["pnl"])) for row in chosen), Decimal("0"))
    pnl = sum((Decimal(str(row["pnl"])) for row in chosen), Decimal("0"))
    wins = sum(1 for row in chosen if Decimal(str(row["pnl"])) > 0)
    return wins / len(chosen), len(chosen), pnl


class SetupGrader:
    def __init__(self, db=None, max_stake: Decimal = Decimal("25"), history: list[dict] | None = None) -> None:
        self.db = db
        self.max_stake = max_stake
        self.history = list(history or [])
        self._loaded_ms = 0
        self._veto_log: dict[tuple, int] = {}

    def refresh(self, now_ms: int) -> None:
        if self.db is None or now_ms - self._loaded_ms < 30_000:
            return
        rows = self.db.conn.execute(
            """
            SELECT strategy, duration, outcome, avg_price, pnl
            FROM positions
            WHERE run_id='live' AND status IN ('settled', 'closed') AND pnl IS NOT NULL
            """
        )
        self.history = [
            {
                "strategy": row["strategy"],
                "duration": row["duration"] or "",
                "outcome": row["outcome"] or "",
                "ask": row["avg_price"] or "0",
                "pnl": row["pnl"],
            }
            for row in rows
        ]
        self._loaded_ms = now_ms

    def grade_buy(self, view: MarketView, strategy: str, intent: Intent) -> SetupGrade:
        ask = _ask(view, intent)
        win_rate, sample, pnl = _similar(self.history, strategy, view.duration, intent.outcome, ask)
        if strategy == "moonshot":
            from btc_paper.strategies_phase2 import moonshot_letter, moonshot_shares

            model = Decimal(str(intent.model_prob if intent.model_prob is not None else "0"))
            letter = apply_history(moonshot_letter(model, ask), win_rate, sample, pnl)
            book = view.up if intent.outcome == "Up" else view.down
            shares = moonshot_shares(letter, ask, self.max_stake, book.ask_size)
        else:
            letter = apply_history(structural_grade(view, intent), win_rate, sample, pnl)
            shares = size_for_grade(intent.size, letter, win_rate, sample, intent.max_price, self.max_stake)
        allowed, review = review_setup(letter, shares, view.min_size, sample, pnl)
        win_text = "no settled sample" if win_rate is None else f"win {win_rate:.0%} on {sample}"
        reason = (
            f"grade {letter} {win_text} size {shares} from {intent.size}. {review}"
        )
        resized = None
        if allowed:
            resized = replace(intent, size=shares, reason=f"{reason} | {intent.reason}")
        return SetupGrade(letter, intent.outcome, win_rate, sample, pnl, intent.size, shares, allowed, reason, resized)

    def prepare(self, view: MarketView, strategy: str, intents: list[Intent], now_ms: int) -> tuple[list[Intent], list[SetupGrade]]:
        """Resize every buy. One veto in a buy batch stops the whole batch.

        A two-sided order uses the worse letter for both legs, so the share
        counts stay matched.
        """
        self.refresh(now_ms)
        sells = [intent for intent in intents if intent.action != "buy"]
        buys = [intent for intent in intents if intent.action == "buy"]
        if not buys:
            return sells, []
        graded = [(intent, self.grade_buy(view, strategy, intent)) for intent in buys]
        if len(graded) > 1:
            worst = max(grade.letter for _, grade in graded)
            graded = [
                (intent, self._at_letter(view, intent, grade, worst))
                for intent, grade in graded
            ]
        if any(not grade.allowed for _, grade in graded):
            vetoed = []
            for _, grade in graded:
                if grade.allowed:
                    grade = SetupGrade(
                        grade.letter, grade.outcome, grade.win_rate, grade.sample, grade.pnl,
                        grade.base_size, grade.sized_size, False,
                        f"veto: another leg in this setup was rejected. {grade.reason}",
                        None,
                    )
                if self._should_log(strategy, view, grade, now_ms):
                    vetoed.append(grade)
            return sells, vetoed
        accepted = [grade.intent for _, grade in graded if grade.intent is not None]
        return sells + accepted, [grade for _, grade in graded]

    def _at_letter(self, view: MarketView, intent: Intent, grade: SetupGrade, letter: str) -> SetupGrade:
        shares = size_for_grade(intent.size, letter, grade.win_rate, grade.sample, intent.max_price, self.max_stake)
        allowed, review = review_setup(letter, shares, view.min_size, grade.sample, grade.pnl)
        win_text = "no settled sample" if grade.win_rate is None else f"win {grade.win_rate:.0%} on {grade.sample}"
        reason = f"grade {letter} batch {win_text} size {shares} from {intent.size}. {review}"
        resized = replace(intent, size=shares, reason=f"{reason} | {intent.reason}") if allowed else None
        return SetupGrade(letter, intent.outcome, grade.win_rate, grade.sample, grade.pnl, intent.size, shares, allowed, reason, resized)

    def _should_log(self, strategy: str, view: MarketView, grade: SetupGrade, now_ms: int) -> bool:
        if grade.allowed:
            return True
        key = (strategy, view.condition_id, grade.letter)
        previous = self._veto_log.get(key, 0)
        if now_ms - previous < 60_000:
            return False
        self._veto_log[key] = now_ms
        return True
