"""How often each process is allowed to do heavy work.

The runner still fills and settles every second. Full strategy decisions are
less frequent. Research, review, and evolution run on a slow clock and only
when a new trade has settled. Nothing here calls a language model.
"""

from __future__ import annotations

from decimal import Decimal

from btc_paper.clock import mst_day

# Flat markets are re-decided on this cadence, or sooner if the book or spot
# has actually moved. A market we already hold is checked faster so a stop
# can fire.
FLAT_EVERY_MS = 45_000
HELD_EVERY_MS = 5_000
FLAT_TICK = Decimal("0.02")
HELD_TICK = Decimal("0.01")
SPOT_MOVE = Decimal("50")

RELOAD_S = 180
FAIR_OPT_S = 180
RESEARCH_S = 600
REVIEW_S = 600
EVOLVE_S = 900
WALLET_S = 900

# One pass per interval, plus a little slack, for a full MST day.
# A tight loop cannot multiply that.
DAILY_CAPS = {
    "evolve": 96,
    "research": 144,
    "review": 144,
    "wallet": 96,
    "fair_opt": 480,
}


def _moved(previous: tuple, current: tuple, tick: Decimal) -> bool:
    for left, right in zip(previous, current):
        if left is None and right is None:
            continue
        if left is None or right is None:
            return True
        if abs(Decimal(left) - Decimal(right)) >= tick:
            return True
    return False


def should_evaluate(clock: dict, condition_id: str, touch: tuple, spot, held: bool, now_ms: int) -> bool:
    """True when this market needs a full strategy pass."""
    last = clock.get(condition_id)
    if last is None:
        clock[condition_id] = (now_ms, spot, touch)
        return True
    then_ms, then_spot, then_touch = last
    age = now_ms - then_ms
    tick = HELD_TICK if held else FLAT_TICK
    book_moved = _moved(then_touch, touch, tick)
    spot_moved = (
        spot is not None
        and then_spot is not None
        and abs(Decimal(spot) - Decimal(then_spot)) >= SPOT_MOVE
    )
    due = age >= (HELD_EVERY_MS if held else FLAT_EVERY_MS)
    if book_moved or spot_moved or due:
        clock[condition_id] = (now_ms, spot, touch)
        return True
    return False


def budget_open(db, kind: str, now_ms: int) -> bool:
    cap = DAILY_CAPS[kind]
    row = db.conn.execute(
        "SELECT calls FROM usage_budget WHERE day=? AND kind=?",
        (mst_day(now_ms), kind),
    ).fetchone()
    used = 0 if row is None else int(row["calls"])
    return used < cap


def consume_budget(db, kind: str, now_ms: int) -> None:
    day = mst_day(now_ms)
    db.conn.execute(
        """
        INSERT INTO usage_budget (day, kind, calls) VALUES (?, ?, 1)
        ON CONFLICT(day, kind) DO UPDATE SET calls = calls + 1
        """,
        (day, kind),
    )
    db.conn.commit()


def settlement_token(db) -> str:
    row = db.conn.execute(
        "SELECT COUNT(*) AS n, COALESCE(MAX(id), 0) AS last_id FROM trade_journal"
    ).fetchone()
    return f"{int(row['n'])}:{int(row['last_id'])}"


def settlements_changed(db, component: str) -> bool:
    """True when a trade has settled since this process last did its heavy pass."""
    token = settlement_token(db)
    row = db.conn.execute(
        "SELECT detail FROM health WHERE component=?",
        (f"learn-{component}",),
    ).fetchone()
    return row is None or row["detail"] != token


def mark_settlements(db, component: str, now_ms: int) -> None:
    db.set_health(f"learn-{component}", "ok", settlement_token(db), now_ms)
