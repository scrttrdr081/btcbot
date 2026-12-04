"""One payload for the paper desk. Numbers come from settled markets, not a mock."""

from __future__ import annotations

import time
from decimal import Decimal

from btc_paper.clock import now_mst
from btc_paper.db import Database
from btc_paper.metrics import combine_positions
from btc_paper.strategies import build_strategies

PROVEN = 300
FOCUS = 150
PAUSE = 100

# Elapsed share of that market's own window. A 5-minute market and a
# 15-minute market both split into the same five slices.
SLICES = (
    (0.0, 0.2, "0–20%"),
    (0.2, 0.4, "20–40%"),
    (0.4, 0.6, "40–60%"),
    (0.6, 0.8, "60–80%"),
    (0.8, 1.01, "80–100%"),
)
LEFT = (
    (0, 60, "0–1m"),
    (60, 180, "1–3m"),
    (180, 300, "3–5m"),
    (300, 600, "5–10m"),
    (600, 10**9, "10m+"),
)


def _f(value: Decimal | None) -> float | None:
    if value is None:
        return None
    return float(value)


def _mean(pnls: list[Decimal]) -> float | None:
    if not pnls:
        return None
    return float(sum(pnls, Decimal("0")) / len(pnls))


def _rate(pnls: list[Decimal]) -> float | None:
    if not pnls:
        return None
    return sum(1 for pnl in pnls if pnl > 0) / len(pnls)


def _cell(pnls: list[Decimal]) -> dict:
    return {"n": len(pnls), "expectancy": _mean(pnls), "win_rate": _rate(pnls)}


def _verdict(n: int, mean: float | None, recent: float | None, first: float | None, second: float | None) -> str:
    if n >= PROVEN and first is not None and second is not None and first > 0 and second > 0:
        return "proven"
    if n >= FOCUS and mean is not None and mean > 0 and recent is not None and recent > 0:
        return "focus"
    if n >= PAUSE and mean is not None and mean <= 0:
        return "pause"
    if mean is not None and mean > 0:
        return "keep"
    if n == 0:
        return "watching"
    return "collect"


def _parent(name: str, linked: dict[str, str]) -> str | None:
    if name in linked:
        return linked[name]
    if name.startswith("fair_value_"):
        return "fair_value"
    if name.startswith("maker_quote_"):
        return "maker_quote"
    if name.startswith("late_momentum_"):
        return "late_momentum"
    if name.startswith("pair_arb_"):
        return "pair_arb"
    if name.startswith("optimal2-15m-maker"):
        return "maker_quote"
    if name.startswith("optimal2-"):
        return "fair_value"
    if name.startswith("research_"):
        return "journal"
    return None


def _slice(elapsed: float) -> str | None:
    if elapsed < 0:
        return None
    for lo, hi, label in SLICES:
        if lo <= elapsed < hi:
            return label
    return None


def _left(tte: float) -> str | None:
    if tte < 0:
        return None
    for lo, hi, label in LEFT:
        if lo <= tte < hi:
            return label
    return None


def build_board(db: Database, run_id: str = "live") -> dict:
    """Overview, ranking, timing, and iterations for the desk."""
    now_ms = int(time.time() * 1000)
    catalog = {item.name: item for item in build_strategies()}
    registry = {row["name"]: row for row in db.strategies()}
    labels = {name: getattr(item, "label", name) for name, item in catalog.items()}
    blurbs = {name: (getattr(item, "blurb", "") or "").strip() for name, item in catalog.items()}
    for name, row in registry.items():
        labels.setdefault(name, name)
        if row.get("thesis"):
            blurbs.setdefault(name, row["thesis"])

    results = combine_positions(db.positions(run_id))
    grouped: dict[str, list] = {}
    for result in results:
        grouped.setdefault(result.strategy, []).append(result)

    books = {row["condition_id"]: row for row in db.latest_snapshots()}
    held: dict[str, list] = {}
    for row in db.open_positions(run_id):
        held.setdefault(row["strategy"], []).append(row)

    from btc_paper.dashboard.server import _leg_mark

    rows = []
    for name, meta in registry.items():
        chosen = sorted(grouped.get(name, []), key=lambda item: item.settled_ms)
        pnls = [item.pnl for item in chosen]
        n = len(pnls)
        half = n // 2
        mean = _mean(pnls)
        recent = _mean(pnls[-50:]) if n else None
        last20 = [float(pnl) for pnl in pnls[-20:]]
        open_mark = Decimal("0")
        unmarked = False
        for leg in held.get(name, []):
            mark = _leg_mark(leg, books.get(leg["condition_id"]))
            if mark is None:
                unmarked = True
            else:
                open_mark += mark
        settled = sum(pnls, Decimal("0"))
        rows.append({
            "strategy": name,
            "label": labels.get(name, name),
            "blurb": blurbs.get(name, ""),
            "status": meta.get("status") or "paper",
            "trades": n,
            "wins": sum(1 for pnl in pnls if pnl > 0),
            "win_rate": _rate(pnls),
            "expectancy": mean,
            "recent50": recent,
            "first_half": _mean(pnls[:half]) if half else None,
            "second_half": _mean(pnls[half:]) if n - half else None,
            "last20": last20,
            "settled_pnl": _f(settled),
            "live_pnl": _f(settled + open_mark),
            "open_count": len(held.get(name, [])),
            "unmarked": unmarked,
            "verdict": _verdict(n, mean, recent, _mean(pnls[:half]) if half else None, _mean(pnls[half:]) if n - half else None),
        })

    def sort_key(row: dict) -> tuple:
        exp = row["expectancy"]
        return (exp is not None, exp or 0, row["trades"])

    rows.sort(key=sort_key, reverse=True)
    active = [row for row in rows if row["status"] != "retired"]
    retired = [row for row in rows if row["status"] == "retired"]
    paper_live = sum((Decimal(str(row["live_pnl"] or 0)) for row in active), Decimal("0"))
    paper_settled = sum((Decimal(str(row["settled_pnl"] or 0)) for row in active), Decimal("0"))

    qualified = [row for row in active if row["trades"] >= 50]
    top = qualified[:4] or [row for row in active if row["trades"] > 0][:4]
    proven = [row for row in active if row["verdict"] == "proven"]
    racers = sorted([row for row in active if row["trades"] > 0], key=lambda row: row["trades"], reverse=True)[:2]

    clocks = {
        row["condition_id"]: row
        for row in db.conn.execute("SELECT condition_id, start_ts, end_ts, duration FROM markets")
    }
    timing_pnls: dict[tuple[str, str], list[Decimal]] = {}
    left_pnls: dict[tuple[str, str], list[Decimal]] = {}
    phase_pnls: dict[tuple[str, str], list[Decimal]] = {}
    entries = db.conn.execute(
        """
        SELECT strategy, condition_id, MIN(opened_ms) AS opened_ms
        FROM positions
        WHERE run_id=? AND status IN ('settled', 'closed') AND opened_ms IS NOT NULL
        GROUP BY strategy, condition_id
        """,
        (run_id,),
    )
    entry_at = {(row["strategy"], row["condition_id"]): int(row["opened_ms"]) for row in entries}
    for result in results:
        if registry.get(result.strategy, {}).get("status") == "retired":
            continue
        clock = clocks.get(result.condition_id)
        opened = entry_at.get((result.strategy, result.condition_id))
        if clock is None or opened is None or not clock["start_ts"] or not clock["end_ts"]:
            continue
        start = int(clock["start_ts"])
        end = int(clock["end_ts"])
        if end <= start:
            continue
        opened_s = opened / 1000
        elapsed = (opened_s - start) / (end - start)
        tte = end - opened_s
        age = opened_s - start
        label = _slice(elapsed)
        if label:
            timing_pnls.setdefault((result.strategy, label), []).append(result.pnl)
            timing_pnls.setdefault(("*", label), []).append(result.pnl)
        band = _left(tte)
        if band:
            left_pnls.setdefault((result.strategy, band), []).append(result.pnl)
        phase = "early" if age < 120 else "later"
        phase_pnls.setdefault((result.strategy, phase), []).append(result.pnl)

    def grid_row(title: str, key: str) -> dict:
        cells = []
        for _, _, label in SLICES:
            cells.append({"label": label, **_cell(timing_pnls.get((key, label), []))})
        return {"label": title, "cells": cells}

    groups = [grid_row("All paper", "*"), grid_row("Fair value", "fair_value"), grid_row("Maker quote", "maker_quote")]
    early = timing_pnls.get(("*", "0–20%"), [])
    mid = timing_pnls.get(("*", "20–40%"), []) + timing_pnls.get(("*", "40–60%"), [])
    early_exp = _mean(early)
    mid_exp = _mean(mid)
    if early_exp is None or mid_exp is None:
        takeaway = "Not enough timed entries yet to compare the open with the middle of the window."
    elif early_exp > mid_exp:
        takeaway = (
            f"Entries in the first 20% of the window average ${early_exp:+.2f} "
            f"({len(early)} markets). The middle of the window averages ${mid_exp:+.2f} "
            f"({len(mid)} markets)."
        )
    else:
        takeaway = (
            f"The middle of the window averages ${mid_exp:+.2f} ({len(mid)} markets). "
            f"The first 20% averages ${early_exp:+.2f} ({len(early)} markets)."
        )

    detail = []
    for row in qualified:
        name = row["strategy"]
        buckets = []
        for _, _, label in LEFT:
            buckets.append({"label": label, **_cell(left_pnls.get((name, label), []))})
        detail.append({
            "strategy": name,
            "label": row["label"],
            "buckets": buckets,
            "first_two_min": _cell(phase_pnls.get((name, "early"), [])),
            "after_two_min": _cell(phase_pnls.get((name, "later"), [])),
        })

    linked = {
        row["name"]: row["parent"]
        for row in db.conn.execute("SELECT name, parent FROM strategy_iterations")
    }
    iterations = []
    for row in rows:
        parent = _parent(row["strategy"], linked)
        if parent is None:
            continue
        iterations.append({
            "strategy": row["strategy"],
            "label": row["label"],
            "parent": parent,
            "parent_label": labels.get(parent, parent),
            "rule": row["blurb"],
            "status": row["status"],
            "trades": row["trades"],
            "expectancy": row["expectancy"],
            "win_rate": row["win_rate"],
            "recent50": row["recent50"],
            "live_pnl": row["live_pnl"],
            "verdict": row["verdict"],
        })

    series = []
    for row in racers:
        count = 0
        points = []
        for result in sorted(grouped.get(row["strategy"], []), key=lambda item: item.settled_ms):
            count += 1
            points.append([result.settled_ms, count])
        series.append({
            "strategy": row["strategy"],
            "label": row["label"],
            "trades": row["trades"],
            "points": points,
        })

    spot = None
    spot_ms = None
    for snap in books.values():
        if snap.get("spot") in (None, "") or snap.get("ts_ms") is None:
            continue
        if spot_ms is None or int(snap["ts_ms"]) > spot_ms:
            spot_ms = int(snap["ts_ms"])
            spot = str(snap["spot"])
    now_s = now_ms / 1000
    active_market = None
    for market in db.conn.execute(
        """
        SELECT slug, title, duration, start_ts, end_ts, price_to_beat
        FROM markets
        WHERE start_ts <= ? AND end_ts >= ?
        ORDER BY duration
        LIMIT 1
        """,
        (now_s + 5, now_s - 5),
    ):
        active_market = {
            "slug": market["slug"],
            "title": market["title"],
            "duration": market["duration"],
            "tte": None if not market["end_ts"] else round(market["end_ts"] - now_s, 1),
            "price_to_beat": market["price_to_beat"],
        }
    health = []
    paper_ok = False
    for item in db.health():
        age = None if not item["updated_ms"] else round((now_ms - int(item["updated_ms"])) / 1000, 1)
        health.append({
            "component": item["component"],
            "status": item["status"],
            "detail": item["detail"],
            "age_s": age,
        })
        if item["component"] == "paper" and item["status"] == "ok":
            paper_ok = True
    feed_age = None if spot_ms is None else round((now_ms - spot_ms) / 1000, 1)
    live = bool(paper_ok and feed_age is not None and feed_age < 30)

    return {
        "now": now_mst().isoformat(timespec="seconds"),
        "live": live,
        "feed_age_s": feed_age,
        "spot": spot,
        "paper_pnl": _f(paper_live),
        "settled_pnl": _f(paper_settled),
        "starting_balance": 5000,
        "equity": _equity_curve(results, {name for name, meta in registry.items() if meta.get("status") == "retired"}),
        "orders_off": True,
        "proven_bar": PROVEN,
        "focus_bar": FOCUS,
        "active_market": active_market,
        "health": health,
        "strategies": active,
        "retired": retired,
        "top": top,
        "proven_count": len(proven),
        "paper_count": sum(1 for row in active if row["status"] == "paper"),
        "racers": series,
        "racer_settled": sum(row["trades"] for row in racers),
        "racer_target": PROVEN * max(1, len(racers)),
        "timing": {
            "columns": [label for _, _, label in SLICES],
            "rows": groups,
            "takeaway": takeaway,
        },
        "timing_detail": detail,
        "iterations": iterations,
        "latest": latest_settled(db, run_id),
    }


def latest_settled(db: Database, run_id: str = "live") -> list[dict]:
    """The newest settled 5-minute market and the newest settled 15-minute market."""
    from btc_paper.clock import window_mst

    found: dict[str, dict] = {}
    for row in db.conn.execute(
        """
        SELECT condition_id, duration, start_ts, end_ts, winner
        FROM markets
        WHERE duration IN ('5m', '15m') AND winner IS NOT NULL AND winner != ''
        ORDER BY end_ts DESC
        """
    ):
        if row["duration"] in found:
            continue
        pnl_row = db.conn.execute(
            """
            SELECT
              COALESCE(SUM(CAST(pnl AS REAL)), 0) AS pnl,
              COALESCE(SUM(CAST(notional AS REAL)), 0) AS notional,
              COALESCE(SUM(CAST(fees AS REAL)), 0) AS fees
            FROM positions
            WHERE run_id=? AND condition_id=? AND status IN ('settled', 'closed')
              AND pnl IS NOT NULL
            """,
            (run_id, row["condition_id"]),
        ).fetchone()
        pnl = float(pnl_row["pnl"] or 0)
        cost = float(pnl_row["notional"] or 0) + float(pnl_row["fees"] or 0)
        found[row["duration"]] = {
            "duration": row["duration"],
            "window": window_mst(row["start_ts"], row["end_ts"]) if row["start_ts"] and row["end_ts"] else "",
            "result": row["winner"],
            "pnl": pnl,
            "percent": None if cost <= 0 else pnl / cost,
        }
        if len(found) == 2:
            break
    return [found[key] for key in ("5m", "15m") if key in found]


def _equity_curve(results: list, retired: set[str]) -> list[list[float]]:
    """Cumulative settled P&L, one point per settle. The desk adds the $5,000 start."""
    events = [
        (result.settled_ms, result.pnl)
        for result in results
        if result.strategy not in retired and result.settled_ms > 0
    ]
    events.sort(key=lambda item: item[0])
    total = Decimal("0")
    points: list[list[float]] = []
    for settled_ms, pnl in events:
        total += pnl
        stamp = int(settled_ms)
        if points and points[-1][0] == stamp:
            points[-1][1] = float(total)
        else:
            points.append([stamp, float(total)])
    return points


def settlement_cursor(db: Database, run_id: str = "live") -> str:
    """Cheap watermark. Changes only when a settled row is written."""
    row = db.conn.execute(
        """
        SELECT COUNT(*) AS n, COALESCE(MAX(closed_ms), 0) AS last
        FROM positions
        WHERE run_id=? AND status IN ('settled', 'closed')
        """,
        (run_id,),
    ).fetchone()
    return f"{int(row['n'])}:{int(row['last'] or 0)}"


def live_tick(db: Database, run_id: str = "live") -> dict:
    """Spot, open marks, and the settlement watermark. Does not rank strategies."""
    now_ms = int(time.time() * 1000)
    snap = db.conn.execute(
        "SELECT spot, ts_ms FROM snapshots ORDER BY id DESC LIMIT 1"
    ).fetchone()
    spot = None if snap is None or snap["spot"] in (None, "") else str(snap["spot"])
    feed_age = None if snap is None or not snap["ts_ms"] else round((now_ms - int(snap["ts_ms"])) / 1000, 1)
    paper = db.conn.execute("SELECT status FROM health WHERE component='paper'").fetchone()
    paper_ok = paper is not None and paper["status"] == "ok"
    retired = {
        row["name"]
        for row in db.conn.execute("SELECT name FROM strategy_registry WHERE status='retired'")
    }
    opens = [row for row in db.open_positions(run_id) if row["strategy"] not in retired]
    books: dict[str, dict] = {}
    for condition_id in {row["condition_id"] for row in opens}:
        book = db.conn.execute(
            """
            SELECT up_bid, down_bid
            FROM snapshots
            WHERE condition_id=?
            ORDER BY ts_ms DESC
            LIMIT 1
            """,
            (condition_id,),
        ).fetchone()
        if book is not None:
            books[condition_id] = dict(book)
    windows = {}
    if opens:
        ids = list({row["condition_id"] for row in opens})
        marks = ",".join("?" for _ in ids)
        for row in db.conn.execute(
            f"SELECT condition_id, start_ts, end_ts FROM markets WHERE condition_id IN ({marks})",
            ids,
        ):
            windows[row["condition_id"]] = row
    from btc_paper.clock import window_mst
    from btc_paper.dashboard.server import _leg_mark

    now_s = now_ms / 1000
    totals: dict[str, Decimal] = {}
    trades = []
    for row in opens:
        window = windows.get(row["condition_id"])
        # The list is the live market, not the settlement write. A window
        # that has reached its end is no longer a trade, even if the winner
        # has not been recorded yet.
        if window and window["end_ts"] and int(window["end_ts"]) <= now_s:
            continue
        mark = _leg_mark(row, books.get(row["condition_id"]))
        if mark is not None:
            totals[row["strategy"]] = totals.get(row["strategy"], Decimal("0")) + mark
        if window and window["start_ts"] and window["end_ts"]:
            title = window_mst(window["start_ts"], window["end_ts"])
        else:
            title = row["title"] or ""
        trades.append({
            "strategy": row["strategy"],
            "duration": row["duration"] or "",
            "title": title,
            "outcome": row["outcome"],
            "entry": row["avg_price"],
            "shares": float(Decimal(str(row["size"] or "0"))),
            "live_pnl": None if mark is None else float(mark),
        })
    return {
        "cursor": settlement_cursor(db, run_id),
        "now": now_mst().isoformat(timespec="seconds"),
        "spot": spot,
        "feed_age_s": feed_age,
        "live": bool(paper_ok and feed_age is not None and feed_age < 30),
        "marks": {name: float(value) for name, value in totals.items()},
        "trades": trades,
    }
