"""Short state the researcher, reviewer, and evolver are allowed to carry.

Ranking and promotion use settled count, expectancy, and the last 50 only.
A why-it-works pass reads one strategy. Nothing here loads a full log.
"""

from __future__ import annotations

from decimal import Decimal

from btc_paper.db import Database

RULES = (
    "Context: ranking uses settled count, expectancy, and the last 50. "
    "A why-it-works pass reads one strategy. Do not load every strategy or a full log."
)

_STATUS = {
    "proven": "proven, both halves positive",
    "focus": "eligible, full sample and last 50 positive",
    "pause": "pause, negative after 100",
    "keep": "keep size, not eligible until 150 with a positive last 50",
    "collect": "collecting, do not size up",
}


def _num(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.3f}"


def line(row: dict) -> str:
    """One strategy: name, settled count, expectancy, win rate, status."""
    win = "n/a" if row.get("win_rate") is None else f"{row['win_rate'] * 100:.0f}%"
    recent = ""
    if row.get("trades", 0) >= 50 and row.get("recent_pnl") is not None:
        recent = f" last50={_num(row['recent_pnl'])}"
    status = _STATUS.get(row.get("verdict"), row.get("verdict") or "collecting")
    return (
        f"{row['strategy']} n={row.get('trades', 0)} exp={_num(row.get('mean_pnl'))} "
        f"wr={win}{recent} {row.get('status', '')} {status}"
    )


def paragraph(rows: list[dict]) -> str:
    """The whole desk as one block. This replaces the prior history."""
    if not rows:
        return "State: no strategies registered."
    return "State: " + " | ".join(line(row) for row in rows)


def rank_lines(rows: list[dict], minimum: int = 150) -> list[str]:
    """Settled count, expectancy, and the last 50. Nothing else."""
    ranked = [row for row in rows if row.get("trades", 0) >= minimum]
    if not ranked:
        return [f"No strategy has {minimum} settled markets."]
    lines = []
    for row in ranked:
        lines.append(
            f"{row['strategy']} n={row['trades']} exp={_num(row.get('mean_pnl'))} "
            f"last50={_num(row.get('recent_pnl'))} {row.get('verdict')}"
        )
    return lines


def strategy_slices(db: Database, name: str) -> list[str]:
    """Settled trades for one strategy, grouped. Not the rest of the book."""
    grouped: dict[tuple[str, str, str], list[Decimal]] = {}
    for row in db.conn.execute(
        """
        SELECT duration, outcome, avg_price, pnl
        FROM positions
        WHERE strategy=? AND status IN ('settled', 'closed') AND pnl IS NOT NULL
        """,
        (name,),
    ):
        price = Decimal(str(row["avg_price"] or "0"))
        if price < Decimal("0.30"):
            band = "<0.30"
        elif price < Decimal("0.60"):
            band = "0.30-0.60"
        else:
            band = ">=0.60"
        key = (row["duration"] or "?", row["outcome"] or "?", band)
        grouped.setdefault(key, []).append(Decimal(str(row["pnl"])))
    if not grouped:
        return [f"{name}: no settled trades."]
    lines = []
    for (duration, outcome, band), pnls in sorted(grouped.items(), key=lambda item: sum(item[1]) / len(item[1]), reverse=True):
        n = len(pnls)
        wins = sum(1 for pnl in pnls if pnl > 0)
        exp = sum(pnls, Decimal("0")) / n
        lines.append(f"{name} {duration} {outcome} {band} n={n} exp={exp:+.3f} wr={wins / n:.0%}")
    return lines
