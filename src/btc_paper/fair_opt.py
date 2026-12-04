"""Fair value, with the slices that have been losing removed.

The probability model is the same as ``FairValue``. This strategy does not
change that one. Every minute the runner rebuilds the gates below from
settled fair-value and fair-value-optimized trades. A gate moves only when
a slice has at least eight settled trades. Fewer trades keep the prior.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path

from btc_paper.fees import taker_fee
from btc_paper.strategies_phase2 import _prob
from btc_paper.types import Intent, MarketView

MIN_SAMPLE = 8
_ASK = re.compile(r"ask=([0-9.]+)")
_EDGE = re.compile(r"edge=([0-9.]+)")
_TTE = re.compile(r"tte=([0-9.]+)")


@dataclass(frozen=True)
class OptProfile:
    min_ask: Decimal = Decimal("0.30")
    max_ask: Decimal = Decimal("0.90")
    min_edge: Decimal = Decimal("0.04")
    max_edge: Decimal = Decimal("0.10")
    min_tte_5m: float = 60.0
    min_tte_15m: float = 20.0
    blocked: tuple[tuple[str, str], ...] = (("5m", "Down"),)
    notes: tuple[str, ...] = field(default_factory=tuple)

    def signature(self) -> str:
        return json.dumps({
            "min_ask": format(self.min_ask, "f"),
            "max_ask": format(self.max_ask, "f"),
            "min_edge": format(self.min_edge, "f"),
            "max_edge": format(self.max_edge, "f"),
            "min_tte_5m": self.min_tte_5m,
            "min_tte_15m": self.min_tte_15m,
            "blocked": list(self.blocked),
        }, sort_keys=True)

    def summary(self) -> str:
        blocked = ", ".join(f"{duration} {side}" for duration, side in self.blocked) or "none"
        lines = [
            (
                f"Ask {self.min_ask}-{self.max_ask}, edge {self.min_edge} to {self.max_edge}, "
                f"5m needs {self.min_tte_5m:.0f}s left, 15m needs {self.min_tte_15m:.0f}s left, "
                f"blocked sides: {blocked}."
            ),
            *self.notes,
        ]
        return " ".join(lines)


def _money(trades: list[dict]) -> tuple[Decimal, int]:
    total = sum((trade["pnl"] for trade in trades), Decimal("0"))
    return total, len(trades)


def learn_profile(trades: list[dict]) -> OptProfile:
    """Turn settled trades into gates. Eight trades are required to move a prior."""
    notes: list[str] = []
    min_ask = Decimal("0.30")
    low_pnl, low_n = _money([trade for trade in trades if trade["ask"] < Decimal("0.30")])
    if low_n >= MIN_SAMPLE and low_pnl > 0:
        min_ask = Decimal("0.20")
        notes.append(f"Ask floor lowered to 0.20 after asks under 0.30 made {low_pnl:.2f} on {low_n}.")
    else:
        notes.append(f"Ask floor 0.30. Asks under 0.30: {low_n} trades, {low_pnl:.2f}.")
    for floor, previous in ((Decimal("0.40"), Decimal("0.30")), (Decimal("0.55"), Decimal("0.40"))):
        band_pnl, band_n = _money([
            trade for trade in trades if previous <= trade["ask"] < floor
        ])
        if min_ask <= previous and band_n >= MIN_SAMPLE and band_pnl <= 0:
            min_ask = floor
            notes.append(f"Ask floor raised to {floor}. {previous}-{floor}: {band_n} trades, {band_pnl:.2f}.")

    max_edge = Decimal("0.10")
    high_pnl, high_n = _money([
        trade for trade in trades if trade["edge"] is not None and trade["edge"] >= Decimal("0.10")
    ])
    if high_n >= MIN_SAMPLE and high_pnl > 0:
        max_edge = Decimal("0.15")
        notes.append(f"Edge cap raised to 0.15. Edge at or above 0.10 made {high_pnl:.2f} on {high_n}.")
        very_pnl, very_n = _money([
            trade for trade in trades if trade["edge"] is not None and trade["edge"] >= Decimal("0.15")
        ])
        if very_n >= MIN_SAMPLE and very_pnl > 0:
            max_edge = Decimal("0.20")
            notes.append(f"Edge cap raised to 0.20. Edge at or above 0.15 made {very_pnl:.2f} on {very_n}.")
    else:
        notes.append(f"Edge cap 0.10. Edge at or above 0.10: {high_n} trades, {high_pnl:.2f}.")
    mid_pnl, mid_n = _money([
        trade for trade in trades
        if trade["edge"] is not None and Decimal("0.06") <= trade["edge"] < Decimal("0.10")
    ])
    if mid_n >= MIN_SAMPLE and mid_pnl <= 0 and max_edge > Decimal("0.06"):
        max_edge = Decimal("0.06")
        notes.append(f"Edge cap lowered to 0.06. Edge 0.06-0.10: {mid_n} trades, {mid_pnl:.2f}.")

    max_ask = Decimal("0.90")
    rich_pnl, rich_n = _money([trade for trade in trades if trade["ask"] >= Decimal("0.75")])
    if rich_n >= MIN_SAMPLE and rich_pnl <= 0:
        max_ask = Decimal("0.75")
        notes.append(f"Ask cap lowered to 0.75. Asks at or above 0.75: {rich_n} trades, {rich_pnl:.2f}.")

    blocked: list[tuple[str, str]] = []
    for duration, side in (("5m", "Down"), ("5m", "Up"), ("15m", "Down"), ("15m", "Up")):
        group_pnl, group_n = _money([
            trade for trade in trades if trade["duration"] == duration and trade["outcome"] == side
        ])
        prior = duration == "5m" and side == "Down"
        if group_n >= MIN_SAMPLE and group_pnl <= 0:
            blocked.append((duration, side))
            notes.append(f"Block {duration} {side}. {group_n} trades, {group_pnl:.2f}.")
        elif group_n >= MIN_SAMPLE and group_pnl > 0:
            notes.append(f"Allow {duration} {side}. {group_n} trades, {group_pnl:.2f}.")
        elif prior:
            blocked.append((duration, side))
            notes.append(f"Block {duration} {side} until 8 trades. Now {group_n} trades, {group_pnl:.2f}.")

    min_tte_5m = 60.0
    short_pnl, short_n = _money([
        trade for trade in trades
        if trade["duration"] == "5m" and trade["tte"] is not None and trade["tte"] < 60
    ])
    if short_n >= MIN_SAMPLE and short_pnl > 0:
        min_tte_5m = 20.0
        notes.append(f"5m may enter inside 60s. That slice made {short_pnl:.2f} on {short_n}.")
    else:
        notes.append(f"5m needs 60s left. Under 60s: {short_n} trades, {short_pnl:.2f}.")

    min_tte_15m = 20.0
    early_pnl, early_n = _money([
        trade for trade in trades
        if trade["duration"] == "15m" and trade["tte"] is not None and trade["tte"] < 120
    ])
    if early_n >= MIN_SAMPLE and early_pnl <= 0:
        min_tte_15m = 120.0
        notes.append(f"15m needs 120s left. Under 120s: {early_n} trades, {early_pnl:.2f}.")

    return OptProfile(
        min_ask=min_ask,
        max_ask=max_ask,
        max_edge=max_edge,
        min_tte_5m=min_tte_5m,
        min_tte_15m=min_tte_15m,
        blocked=tuple(blocked),
        notes=tuple(notes),
    )


def _number(pattern: re.Pattern[str], text: str) -> Decimal | None:
    match = pattern.search(text or "")
    if match is None:
        return None
    return Decimal(match.group(1))


def trades_from_rows(rows: list[dict]) -> list[dict]:
    trades = []
    for row in rows:
        if row.get("status") not in {"settled", "closed"}:
            continue
        if row.get("strategy") not in {"fair_value", "fair_value_optimized"}:
            continue
        reason = row.get("reason") or ""
        ask = _number(_ASK, reason)
        if ask is None and row.get("avg_price"):
            ask = Decimal(str(row["avg_price"]))
        edge = _number(_EDGE, reason)
        if edge is None and row.get("edge") not in (None, ""):
            edge = Decimal(str(row["edge"]))
        tte_raw = _number(_TTE, reason)
        if ask is None or row.get("pnl") in (None, ""):
            continue
        trades.append({
            "duration": row.get("duration") or "",
            "outcome": row.get("outcome") or "",
            "ask": ask,
            "edge": edge,
            "tte": None if tte_raw is None else float(tte_raw),
            "pnl": Decimal(str(row["pnl"])),
        })
    return trades


def profile_path(data_dir: Path | None = None) -> Path:
    directory = data_dir or Path(os.environ.get("DATA_DIR", "data"))
    return directory / "fair_value_optimized.json"


def read_profile(path: Path) -> OptProfile | None:
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, KeyError):
        return None
    try:
        return OptProfile(
            min_ask=Decimal(raw["min_ask"]),
            max_ask=Decimal(raw["max_ask"]),
            min_edge=Decimal(raw["min_edge"]),
            max_edge=Decimal(raw["max_edge"]),
            min_tte_5m=float(raw["min_tte_5m"]),
            min_tte_15m=float(raw["min_tte_15m"]),
            blocked=tuple(tuple(item) for item in raw.get("blocked") or []),
            notes=tuple(raw.get("notes") or []),
        )
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return None


def write_profile(path: Path, profile: OptProfile) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "min_ask": format(profile.min_ask, "f"),
        "max_ask": format(profile.max_ask, "f"),
        "min_edge": format(profile.min_edge, "f"),
        "max_edge": format(profile.max_edge, "f"),
        "min_tte_5m": profile.min_tte_5m,
        "min_tte_15m": profile.min_tte_15m,
        "blocked": [list(item) for item in profile.blocked],
        "notes": list(profile.notes),
    }
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    temporary.replace(path)


def refresh_profile(db, data_dir: Path | None = None) -> str | None:
    """Rewrite the gates when the settled sample moves them. Return the note only on a change."""
    path = profile_path(data_dir or db.path.parent)
    rows = [
        dict(row)
        for row in db.conn.execute(
            """
            SELECT strategy, duration, outcome, avg_price, edge, pnl, status, reason
            FROM positions
            WHERE run_id='live' AND strategy IN ('fair_value', 'fair_value_optimized')
            """
        )
    ]
    profile = learn_profile(trades_from_rows(rows))
    previous = read_profile(path)
    if previous is not None and previous.signature() == profile.signature():
        return None
    write_profile(path, profile)
    return profile.summary()


class FairValueOptimized:
    """Same model as fair value. Only the setups the settled sample still supports."""

    name = "fair_value_optimized"
    label = "Fair value optimized"
    version = "1"
    status = "paper"
    repeatable = False
    blurb = (
        "Same volatility model as fair value. Skips asks under 30 cents, edges of "
        "10 cents or more, 5-minute Down, and the last minute of a 5-minute window. "
        "Those gates move after eight new settled trades say a slice changed."
    )
    thesis = blurb
    min_edge = Decimal("0.04")

    def __init__(self, stake: Decimal = Decimal("15"), data_dir: Path | None = None, profile: OptProfile | None = None) -> None:
        self.stake = stake
        self._path = None if profile is not None else profile_path(data_dir)
        self._fixed = profile
        self._cached: OptProfile | None = profile
        self._mtime: float | None = None

    def current_profile(self) -> OptProfile:
        if self._fixed is not None:
            return self._fixed
        path = self._path
        if path is None or not path.exists():
            return self._cached or OptProfile()
        mtime = path.stat().st_mtime
        if self._cached is not None and self._mtime == mtime:
            return self._cached
        loaded = read_profile(path)
        if loaded is None:
            return self._cached or OptProfile()
        self._cached = loaded
        self._mtime = mtime
        return loaded

    def decide(self, view: MarketView) -> list[Intent]:
        if view.tte_seconds < 20 or view.held("Up").size or view.held("Down").size:
            return []
        prob_up = _prob(view)
        if prob_up is None:
            return []
        rules = self.current_profile()
        minimum_tte = rules.min_tte_5m if view.duration == "5m" else rules.min_tte_15m
        if view.tte_seconds < minimum_tte:
            return []
        best: Intent | None = None
        for outcome, prob, book in (("Up", prob_up, view.up), ("Down", 1 - prob_up, view.down)):
            if (view.duration, outcome) in rules.blocked:
                continue
            ask = book.ask
            other = view.down if outcome == "Up" else view.up
            if ask is None or ask < rules.min_ask or ask > rules.max_ask:
                continue
            if other.ask is not None and other.ask >= Decimal("0.90"):
                continue
            if book.ask_size < view.min_size:
                continue
            shares = (self.stake / ask).to_integral_value()
            shares = min(shares, book.ask_size)
            if shares < view.min_size:
                continue
            fee = taker_fee(shares, ask, view.fee_rate, view.fee_exponent) / shares
            edge = Decimal(f"{prob:.6f}") - ask - fee
            if edge < rules.min_edge or edge >= rules.max_edge:
                continue
            intent = Intent(
                outcome=outcome,
                size=shares,
                max_price=ask + view.tick,
                edge=edge,
                model_prob=prob,
                reason=(
                    f"fair-opt {outcome} p={prob:.2f} ask={ask} edge={edge:.3f} "
                    f"tte={view.tte_seconds:.0f}s ask>={rules.min_ask} edge<{rules.max_edge}"
                ),
            )
            if best is None or (intent.edge or 0) > (best.edge or 0):
                best = intent
        return [] if best is None else [best]


class FairValueOptimizedEdge(FairValueOptimized):
    """Same optimized gates, but the minimum edge is 2 cents and the 10-cent cap is 20."""

    name = "fair_value_optimized_edge"
    label = "Fair value optimized edge"
    version = "1"
    blurb = "Fair value optimized, with the edge band widened to 2–20 cents. Same stake and share math."
    thesis = blurb

    def current_profile(self) -> OptProfile:
        rules = super().current_profile()
        return replace(
            rules,
            min_edge=min(rules.min_edge, Decimal("0.02")),
            max_edge=max(rules.max_edge, Decimal("0.20")),
        )


class FairValueOptimizedOpen(FairValueOptimized):
    """Optimized model with the blocked sides removed and the clock opened to 20 seconds."""

    name = "fair_value_optimized_open"
    label = "Fair value optimized open"
    version = "1"
    blurb = (
        "Fair value optimized, edge 2–20 cents, no blocked side, and either "
        "window can be entered with 20 seconds left. Same stake and share math."
    )
    thesis = blurb

    def current_profile(self) -> OptProfile:
        rules = super().current_profile()
        return replace(
            rules,
            min_edge=min(rules.min_edge, Decimal("0.02")),
            max_edge=max(rules.max_edge, Decimal("0.20")),
            min_tte_5m=min(rules.min_tte_5m, 20.0),
            min_tte_15m=min(rules.min_tte_15m, 20.0),
            blocked=(),
        )
