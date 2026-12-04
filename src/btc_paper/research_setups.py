"""Setups mined from the trade journal, then confirmed on later markets.

The researcher writes a proposal when a slice of settled trades has at least
eight results and a positive total. The evolver replays that rule on the
stored books. It is papered only when the earlier markets and the later
markets are both ahead. A rejected proposal is kept so it is not retried
as if it were new.
"""

from __future__ import annotations

from decimal import Decimal

from btc_paper.db import Database
from btc_paper.types import Intent, MarketView

MIN_SAMPLE = 8
BANDS = (
    (Decimal("0.30"), Decimal("0.50")),
    (Decimal("0.50"), Decimal("0.75")),
    (Decimal("0.75"), Decimal("0.90")),
)


class ResearchSetup:
    """Buy one side when its ask sits in a band the journal found profitable."""

    managed = True
    status = "paper"
    repeatable = False
    version = "1"

    def __init__(self, name: str, duration: str, outcome: str, ask_lo: Decimal, ask_hi: Decimal, note: str = "") -> None:
        self.name = name
        self.label = name.replace("_", " ")
        self.duration = duration
        self.outcome = outcome
        self.ask_lo = ask_lo
        self.ask_hi = ask_hi
        self.blurb = note or (
            f"Research setup: buy {duration} {outcome} when the ask is {ask_lo}-{ask_hi}."
        )
        self.thesis = self.blurb

    def decide(self, view: MarketView) -> list[Intent]:
        if view.duration != self.duration:
            return []
        if view.held("Up").size or view.held("Down").size:
            return []
        minimum_tte = 60 if self.duration == "5m" else 20
        if view.tte_seconds < minimum_tte:
            return []
        book = view.up if self.outcome == "Up" else view.down
        ask = book.ask
        if ask is None or ask < self.ask_lo or ask > self.ask_hi or book.ask_size < view.min_size:
            return []
        shares = min((Decimal("15") / ask).to_integral_value(), book.ask_size)
        if shares < view.min_size:
            return []
        return [Intent(
            outcome=self.outcome,
            size=shares,
            max_price=ask,
            edge=None,
            model_prob=None,
            reason=f"research {self.duration} {self.outcome} ask={ask} band={self.ask_lo}-{self.ask_hi}",
        )]


def _band(entry: Decimal) -> tuple[Decimal, Decimal] | None:
    for lo, hi in BANDS:
        if lo <= entry <= hi:
            return lo, hi
    return None


def _proposal_name(duration: str, outcome: str, lo: Decimal, hi: Decimal) -> str:
    return f"research_{duration}_{outcome.lower()}_{lo}_{hi}".replace(".", "")


def propose_from_journal(db: Database, now_ms: int) -> list[str]:
    """Insert new proposals. Return one note per new slice."""
    known = {
        row["name"]
        for row in db.conn.execute("SELECT name FROM research_proposals")
    }
    grouped: dict[tuple, list[Decimal]] = {}
    for row in db.conn.execute(
        "SELECT duration, outcome, entry, pnl FROM trade_journal WHERE entry IS NOT NULL AND pnl IS NOT NULL"
    ):
        band = _band(Decimal(row["entry"]))
        if band is None or not row["duration"] or not row["outcome"]:
            continue
        grouped.setdefault((row["duration"], row["outcome"], band), []).append(Decimal(row["pnl"]))
    notes = []
    for (duration, outcome, (lo, hi)), pnls in sorted(grouped.items()):
        name = _proposal_name(duration, outcome, lo, hi)
        if name in known or len(pnls) < MIN_SAMPLE or sum(pnls, Decimal("0")) <= 0:
            continue
        total = sum(pnls, Decimal("0"))
        note = (
            f"Researcher found {duration} {outcome} entries at {lo}-{hi}: "
            f"{len(pnls)} trades, {total:.2f}. Waiting on a book replay."
        )
        db.conn.execute(
            """
            INSERT INTO research_proposals (
              name, duration, outcome, ask_lo, ask_hi, sample, pnl, status, note, created_ms
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'found', ?, ?)
            """,
            (name, duration, outcome, format(lo, "f"), format(hi, "f"), len(pnls), format(total, "f"), note, now_ms),
        )
        notes.append(note)
    if notes:
        db.conn.commit()
    return notes


def load_research_setups(db: Database) -> list[ResearchSetup]:
    """Papered proposals become runnable strategies."""
    paper = {
        row["name"]
        for row in db.conn.execute("SELECT name FROM strategy_registry WHERE status='paper'")
    }
    setups = []
    for row in db.conn.execute("SELECT * FROM research_proposals WHERE status='confirmed'"):
        if row["name"] not in paper:
            continue
        setups.append(ResearchSetup(
            row["name"], row["duration"], row["outcome"],
            Decimal(row["ask_lo"]), Decimal(row["ask_hi"]), row["note"] or "",
        ))
    return setups


def try_proposals(db: Database, now_ms: int) -> list[str]:
    """Replay each new finding. Paper it only when both halves of the books agree."""
    from btc_paper.experiments import replay_rule

    notes = []
    rows = list(db.conn.execute("SELECT * FROM research_proposals WHERE status='found'"))
    for row in rows:
        rule = ResearchSetup(
            row["name"], row["duration"], row["outcome"],
            Decimal(row["ask_lo"]), Decimal(row["ask_hi"]), row["note"] or "",
        )
        report = replay_rule(db, rule)
        # A replay is not a promotion. Paper starts only after 150 live settles.
        confirmed = False
        status = "rejected" if report["pnl"] <= 0 else "waiting"
        trades = report["trades"]
        exp = "n/a" if not trades else f"{report['pnl'] / trades:+.3f}"
        short = f"{row['name']} {status} n={trades} exp={exp}"
        db.conn.execute(
            "UPDATE research_proposals SET status=?, note=? WHERE name=?",
            (status, short, row["name"]),
        )
        if confirmed:
            db.upsert_strategy(
                name=row["name"],
                status="paper",
                version="1",
                thesis=rule.thesis,
                params_json="{}",
                now_ms=now_ms,
                note=short,
            )
            notes.append(f"Papered {short}")
        else:
            notes.append(short)
    if rows:
        db.conn.commit()
    return notes
