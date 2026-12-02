"""Entry context that stays on the trade after the book snapshot is gone.

Two facts are stored for every fill. The hour is MST. The liquidity is the
USDC sitting on the ask we bought, plus the visible bid and ask depth on
both sides of that BTC contract. Win rate changes with both, so the raw
numbers are kept and also rolled up by strategy.
"""

from __future__ import annotations

import json
from decimal import Decimal

from btc_paper.clock import mst_hour

# Touch size is the ask we actually lift. These cuts sit around the thin,
# middle, and deep parts of the books we have recorded.
THIN_BELOW = Decimal("25")
DEEP_FROM = Decimal("200")


def liquidity_bucket(touch_usdc: Decimal | None) -> str:
    if touch_usdc is None:
        return "unknown"
    if touch_usdc < THIN_BELOW:
        return "thin"
    if touch_usdc < DEEP_FROM:
        return "normal"
    return "deep"


def _level_notional(levels) -> Decimal:
    total = Decimal("0")
    for level in levels or []:
        if len(level) < 2:
            continue
        price = Decimal(str(level[0]))
        size = Decimal(str(level[1]))
        if price > 0 and size > 0:
            total += price * size
    return total


def measure_snapshot(snap: dict | None, outcome: str) -> dict[str, Decimal | None]:
    """USDC on the ask we buy, and USDC visible on both sides of the book."""
    if not snap:
        return {"liq_touch": None, "liq_book": None}
    side = "up" if outcome == "Up" else "down"
    book = {}
    raw = snap.get("book_json")
    if raw:
        try:
            book = json.loads(raw) if isinstance(raw, str) else raw
        except json.JSONDecodeError:
            book = {}
    asks = (book.get(side) or {}).get("asks") or []
    touch = _level_notional(asks[:1]) if asks else None
    if touch is None:
        price = snap.get(f"{side}_ask")
        size = snap.get(f"{side}_ask_sz")
        if price not in (None, "") and size not in (None, ""):
            touch = Decimal(str(price)) * Decimal(str(size))
    depth = Decimal("0")
    saw_level = False
    for name in ("up", "down"):
        side_book = book.get(name) or {}
        for key in ("asks", "bids"):
            levels = side_book.get(key) or []
            if levels:
                saw_level = True
            depth += _level_notional(levels)
    return {
        "liq_touch": touch,
        "liq_book": depth if saw_level else None,
    }


def context_for(db, condition_id: str, outcome: str, opened_ms: int) -> dict:
    """Hour plus the book closest to the fill. Missing books stay unknown."""
    snap = db.conn.execute(
        """
        SELECT book_json, up_ask, up_ask_sz, down_ask, down_ask_sz
        FROM snapshots
        WHERE condition_id=? AND ABS(ts_ms - ?) <= 30000
        ORDER BY ABS(ts_ms - ?)
        LIMIT 1
        """,
        (condition_id, opened_ms, opened_ms),
    ).fetchone()
    measured = measure_snapshot(dict(snap) if snap is not None else None, outcome)
    touch = measured["liq_touch"]
    book = measured["liq_book"]
    return {
        "hour_mst": mst_hour(opened_ms),
        "liq_touch": touch,
        "liq_book": book,
        "liq_bucket": liquidity_bucket(touch),
    }


def _text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return format(value, "f")


def stamp_position(db, position_id: int, ctx: dict) -> None:
    db.conn.execute(
        """
        UPDATE positions
        SET hour_mst=?, liq_touch=?, liq_book=?, liq_bucket=?
        WHERE id=?
        """,
        (ctx["hour_mst"], _text(ctx["liq_touch"]), _text(ctx["liq_book"]), ctx["liq_bucket"], position_id),
    )


def refresh_conditions(db) -> None:
    """Rebuild strategy × hour and strategy × liquidity from the journal."""
    grouped: dict[tuple[str, str, str], list] = {}
    for row in db.conn.execute(
        """
        SELECT strategy, hour_mst, liq_bucket, pnl
        FROM trade_journal
        WHERE pnl IS NOT NULL AND strategy IS NOT NULL
        """
    ):
        pnl = Decimal(str(row["pnl"]))
        win = 1 if pnl > 0 else 0
        keys = []
        if row["hour_mst"] is not None:
            keys.append((row["strategy"], "hour", f"{int(row['hour_mst']):02d}"))
        if row["liq_bucket"]:
            keys.append((row["strategy"], "liquidity", row["liq_bucket"]))
        for key in keys:
            acc = grouped.setdefault(key, [0, 0, Decimal("0")])
            acc[0] += 1
            acc[1] += win
            acc[2] += pnl
    db.conn.execute("DELETE FROM strategy_conditions")
    db.conn.executemany(
        """
        INSERT INTO strategy_conditions (strategy, kind, bucket, trades, wins, pnl)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        [
            (strategy, kind, bucket, trades, wins, format(pnl, "f"))
            for (strategy, kind, bucket), (trades, wins, pnl) in grouped.items()
        ],
    )
    db.conn.commit()


def backfill_trade_context(db) -> int:
    """Fill hour and liquidity on trades that were opened before this log existed."""
    rows = db.conn.execute(
        """
        SELECT id, condition_id, outcome, opened_ms
        FROM positions
        WHERE opened_ms IS NOT NULL AND (hour_mst IS NULL OR liq_bucket IS NULL)
        """
    ).fetchall()
    for row in rows:
        ctx = context_for(db, row["condition_id"], row["outcome"], int(row["opened_ms"]))
        stamp_position(db, row["id"], ctx)
    if rows:
        db.conn.commit()
    db.conn.execute(
        """
        UPDATE trade_journal
        SET hour_mst = (SELECT hour_mst FROM positions WHERE positions.id = trade_journal.position_id),
            liq_touch = (SELECT liq_touch FROM positions WHERE positions.id = trade_journal.position_id),
            liq_book = (SELECT liq_book FROM positions WHERE positions.id = trade_journal.position_id),
            liq_bucket = (SELECT liq_bucket FROM positions WHERE positions.id = trade_journal.position_id)
        WHERE position_id IS NOT NULL
          AND (hour_mst IS NULL OR liq_bucket IS NULL)
        """
    )
    db.conn.commit()
    refresh_conditions(db)
    return len(rows)


def condition_report(rows: list[dict]) -> list[dict]:
    """Rows the research page can show without knowing the bucket codes."""
    hour_names = {
        f"{hour:02d}": datetime_label(hour) for hour in range(24)
    }
    liquidity_names = {
        "thin": "Thin, under $25 on the ask",
        "normal": "Normal, $25 to $200 on the ask",
        "deep": "Deep, $200 or more on the ask",
        "unknown": "No book was stored at the fill",
    }
    report = []
    for row in rows:
        kind = row["kind"]
        bucket = row["bucket"]
        trades = int(row["trades"])
        wins = int(row["wins"])
        report.append({
            "strategy": row["strategy"],
            "kind": kind,
            "bucket": bucket,
            "when": hour_names.get(bucket, liquidity_names.get(bucket, bucket)),
            "trades": trades,
            "wins": wins,
            "win_rate": None if trades == 0 else wins / trades,
            "pnl": row["pnl"],
        })
    return report


def datetime_label(hour: int) -> str:
    shown = hour % 12 or 12
    suffix = "AM" if hour < 12 else "PM"
    return f"{shown} {suffix} MST"
