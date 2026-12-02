"""A new version of a strategy that has been shown to lose.

The parent is retired only after 30 settled markets have a mean P&L interval
entirely below zero. The next version trades only the slices of that record
that were still profitable, and only when a slice has at least eight trades.
"""

from __future__ import annotations

import json
from collections import defaultdict
from decimal import Decimal

from btc_paper.db import Database
from btc_paper.types import Intent, MarketView

MIN_SLICE = 8


class FilteredStrategy:
    """Parent logic, with buys limited to the slices that made money."""

    managed = True
    status = "paper"
    repeatable = False

    def __init__(self, parent, name: str, allowed: set[tuple[str, str]], note: str) -> None:
        self.parent = parent
        self.name = name
        self.label = f"{getattr(parent, 'label', parent.name)} v{name.rsplit('v', 1)[-1]}"
        self.allowed = allowed
        self.version = name.rsplit("v", 1)[-1]
        self.repeatable = bool(getattr(parent, "repeatable", False))
        self.blurb = note
        self.thesis = note

    def decide(self, view: MarketView) -> list[Intent]:
        kept = []
        for intent in self.parent.decide(view):
            if intent.action != "buy" or (view.duration, intent.outcome) in self.allowed:
                kept.append(intent)
        return kept


def profitable_slices(rows: list[dict]) -> list[tuple[str, str]]:
    """Duration and side pairs with at least eight trades and a positive total."""
    grouped: dict[tuple[str, str], list[Decimal]] = defaultdict(list)
    for row in rows:
        if row.get("status") not in {"settled", "closed"} and "pnl" in row:
            # Journal rows are already settled and have no status.
            pass
        pnl = row.get("pnl")
        if pnl in (None, ""):
            continue
        grouped[(row.get("duration") or "", row.get("outcome") or "")].append(Decimal(str(pnl)))
    kept = []
    for key, pnls in grouped.items():
        if len(pnls) >= MIN_SLICE and sum(pnls, Decimal("0")) > 0:
            kept.append(key)
    return sorted(kept)


def spawn_iteration(db: Database, parent: str, now_ms: int) -> str | None:
    """Start the next version, or say why there is nothing left to try."""
    if parent == "do_nothing":
        return None
    existing = db.conn.execute(
        "SELECT name FROM strategy_iterations WHERE parent=? AND name NOT IN (SELECT name FROM strategy_registry WHERE status='retired')",
        (parent,),
    ).fetchone()
    if existing is not None:
        return None
    rows = [
        dict(row)
        for row in db.conn.execute(
            """
            SELECT duration, outcome, pnl FROM trade_journal WHERE strategy=?
            UNION ALL
            SELECT duration, outcome, pnl FROM positions
            WHERE strategy=? AND status IN ('settled', 'closed')
              AND id NOT IN (SELECT position_id FROM trade_journal WHERE position_id IS NOT NULL)
            """,
            (parent, parent),
        )
    ]
    allowed = profitable_slices(rows)
    if not allowed:
        return (
            f"No iteration of {parent}. No slice has eight trades and a positive total, "
            "so a tighter copy would repeat a loss."
        )
    version = 2
    while db.conn.execute("SELECT 1 FROM strategy_iterations WHERE name=?", (f"{parent}_v{version}",)).fetchone():
        version += 1
    name = f"{parent}_v{version}"
    note = (
        f"Iteration of {parent} after it was certainly unprofitable. "
        f"Trades only {', '.join(f'{duration} {side}' for duration, side in allowed)}."
    )
    db.conn.execute(
        """
        INSERT INTO strategy_iterations (name, parent, allowed_json, note, created_ms)
        VALUES (?, ?, ?, ?, ?)
        """,
        (name, parent, json.dumps(allowed), note, now_ms),
    )
    db.conn.commit()
    return f"Started {name}. {note}"


def attach_iterations(db: Database, strategies: list) -> list:
    by_name = {strategy.name: strategy for strategy in strategies}
    attached = list(strategies)
    for row in db.conn.execute("SELECT * FROM strategy_iterations"):
        if row["name"] in by_name:
            continue
        parent = by_name.get(row["parent"])
        if parent is None:
            continue
        allowed = {tuple(item) for item in json.loads(row["allowed_json"])}
        child = FilteredStrategy(parent, row["name"], allowed, row["note"] or "")
        attached.append(child)
        by_name[child.name] = child
    return attached
