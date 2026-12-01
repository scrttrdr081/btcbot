"""P&L, drawdown and a Sharpe-like ratio on settled paper results.

Win rate is the share of markets with positive combined P&L. A pair that
buys both outcomes is one market, not two coin flips.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal


@dataclass(frozen=True)
class MarketResult:
    strategy: str
    duration: str
    condition_id: str
    settled_ms: int
    pnl: Decimal
    fees: Decimal
    edge: Decimal | None
    legs: int
    won_outcome: bool


def _d(value: object) -> Decimal:
    if value is None or value == "":
        return Decimal("0")
    return Decimal(str(value))


def combine_positions(rows: list[dict]) -> list[MarketResult]:
    """Collapse legs of one strategy in one market into a single result."""
    grouped: dict[tuple, list[dict]] = defaultdict(list)
    for row in rows:
        if row.get("status") not in {"settled", "closed"}:
            continue
        key = (row["strategy"], row["condition_id"])
        grouped[key].append(row)
    results: list[MarketResult] = []
    for (strategy, condition_id), legs in grouped.items():
        pnl = sum((_d(leg["pnl"]) for leg in legs), Decimal("0"))
        fees = sum((_d(leg["fees"]) for leg in legs), Decimal("0"))
        edges = [_d(leg["edge"]) for leg in legs if leg.get("edge") not in (None, "")]
        edge = sum(edges, Decimal("0")) / len(edges) if edges else None
        settled_ms = max(int(leg["closed_ms"] or 0) for leg in legs)
        won = any(
            leg.get("outcome") == leg.get("winner") and _d(leg.get("size")) > 0
            for leg in legs
        )
        # A locked pair "wins" economically when pnl > 0, even though one leg loses.
        results.append(
            MarketResult(
                strategy=strategy,
                duration=str(legs[0].get("duration") or ""),
                condition_id=condition_id,
                settled_ms=settled_ms,
                pnl=pnl,
                fees=fees,
                edge=edge,
                legs=len(legs),
                won_outcome=won and pnl > 0,
            )
        )
    results.sort(key=lambda item: item.settled_ms)
    return results


def wilson_interval(wins: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """95% Wilson interval for a win rate. None when there are no trades."""
    if n <= 0:
        return None
    p = wins / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, center - margin), min(1.0, center + margin)


def mean_pnl_interval(pnls: list[Decimal], z: float = 1.96) -> tuple[float, float] | None:
    """Normal interval for the mean P&L per market. Needs two results."""
    if len(pnls) < 2:
        return None
    values = [float(item) for item in pnls]
    mean = sum(values) / len(values)
    var = sum((item - mean) ** 2 for item in values) / (len(values) - 1)
    half = z * math.sqrt(var / len(values))
    return mean - half, mean + half


def settle_leg(size: Decimal, notional: Decimal, fees: Decimal, outcome: str, winner: str) -> tuple[Decimal, Decimal]:
    payout = size if outcome == winner else Decimal("0")
    pnl = payout - notional - fees
    return payout, pnl


def max_drawdown(pnls: list[Decimal]) -> Decimal:
    equity = Decimal("0")
    peak = Decimal("0")
    worst = Decimal("0")
    for pnl in pnls:
        equity += pnl
        if equity > peak:
            peak = equity
        drop = peak - equity
        if drop > worst:
            worst = drop
    return worst


def sharpe_like(daily_pnls: list[Decimal]) -> tuple[float | None, str]:
    """Annualized Sharpe on daily P&L. Needs two days with variation."""
    if len(daily_pnls) < 2:
        return None, "needs at least two UTC days"
    values = [float(item) for item in daily_pnls]
    mean = sum(values) / len(values)
    var = sum((item - mean) ** 2 for item in values) / (len(values) - 1)
    if var <= 0:
        return None, "daily P&L has no variation"
    return mean / math.sqrt(var) * math.sqrt(365.0), f"{len(values)} UTC days"


def daily_pnl(results: list[MarketResult]) -> dict[str, Decimal]:
    buckets: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    for result in results:
        if result.settled_ms <= 0:
            continue
        day = datetime.fromtimestamp(result.settled_ms / 1000, tz=timezone.utc).date().isoformat()
        buckets[day] += result.pnl
    return dict(buckets)


def losing_day_streak(days: dict[str, Decimal], today: str) -> int:
    """Consecutive losing UTC days ending yesterday. Today is still open."""
    ordered = [day for day in sorted(days) if day < today]
    streak = 0
    for day in reversed(ordered):
        if days[day] < 0:
            streak += 1
        else:
            break
    return streak


@dataclass(frozen=True)
class Summary:
    trades: int
    wins: int
    win_rate: float | None
    total_pnl: Decimal
    today_pnl: Decimal
    fees: Decimal
    avg_edge: Decimal | None
    max_drawdown: Decimal
    sharpe: float | None
    sharpe_note: str
    curve: list[dict]


def summarize(results: list[MarketResult], today: str | None = None) -> Summary:
    if today is None:
        today = datetime.now(timezone.utc).date().isoformat()
    pnls = [item.pnl for item in results]
    wins = sum(1 for item in results if item.pnl > 0)
    edges = [item.edge for item in results if item.edge is not None]
    days = daily_pnl(results)
    # Include a zero day so a one-day sample still shows today's figure.
    sharpe, note = sharpe_like(list(days.values()))
    equity = Decimal("0")
    curve = [{"t": 0, "equity": "0"}] if results else []
    for item in results:
        equity += item.pnl
        curve.append({"t": item.settled_ms, "equity": format(equity, "f")})
    return Summary(
        trades=len(results),
        wins=wins,
        win_rate=(wins / len(results)) if results else None,
        total_pnl=sum(pnls, Decimal("0")),
        today_pnl=days.get(today, Decimal("0")),
        fees=sum((item.fees for item in results), Decimal("0")),
        avg_edge=(sum(edges, Decimal("0")) / len(edges)) if edges else None,
        max_drawdown=max_drawdown(pnls),
        sharpe=sharpe,
        sharpe_note=note,
        curve=curve,
    )
