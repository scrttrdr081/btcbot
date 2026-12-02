"""Replay stored snapshots through the same paper session the live loop uses."""

from __future__ import annotations

import argparse
import json
import logging
from collections import defaultdict
from btc_paper.clock import now_mst
from decimal import Decimal

from btc_paper.collector import TrackedMarket
from btc_paper.config import Settings
from btc_paper.db import Database
from btc_paper.engine import PaperSession, make_view
from btc_paper.metrics import combine_positions, summarize
from btc_paper.risk import RiskConfig
from btc_paper.roles.approver import Approver
from btc_paper.strategies import build_strategies
from btc_paper.types import Holding, SideBook, sort_levels

log = logging.getLogger("btc_paper.backtest")


def _market(row: dict, snap: dict) -> TrackedMarket:
    book = json.loads(snap["book_json"] or "{}")

    def side(name: str) -> SideBook:
        raw = book.get(name) or {}
        return SideBook(
            sort_levels(raw.get("bids") or [], descending=True),
            sort_levels(raw.get("asks") or [], descending=False),
        )

    return TrackedMarket(
        condition_id=row["condition_id"],
        event_id=row.get("event_id") or "",
        slug=row.get("slug") or "",
        title=row.get("title") or "",
        duration=row.get("duration") or snap.get("duration") or "",
        up_token=row.get("up_token") or "",
        down_token=row.get("down_token") or "",
        start_ts=int(row.get("start_ts") or 0),
        end_ts=int(row.get("end_ts") or 0),
        tick=Decimal(row.get("tick") or "0.01"),
        min_size=Decimal(row.get("min_size") or "5"),
        fee_rate=Decimal(row.get("fee_rate") or "0.05"),
        fee_exponent=Decimal(row.get("fee_exponent") or "1"),
        lookback_seconds=int(row.get("lookback_seconds") or 60),
        resolution_source=row.get("resolution_source") or "",
        price_to_beat=Decimal(snap["price_to_beat"]) if snap.get("price_to_beat") else (
            Decimal(row["price_to_beat"]) if row.get("price_to_beat") else None
        ),
        up=side("up"),
        down=side("down"),
        book_ms=int(snap["ts_ms"]),
    )


def replay(db: Database, run_id: str, names: set[str] | None, latency_ms: int, stake: Decimal) -> dict:
    markets = {
        row["condition_id"]: dict(row)
        for row in db.conn.execute("SELECT * FROM markets")
    }
    snaps = db.snapshots_between()
    if not snaps:
        return {"run_id": run_id, "snapshots": 0, "results": []}
    strategies = [item for item in build_strategies(stake) if names is None or item.name in names]
    approver = Approver(RiskConfig(False, Decimal("25"), Decimal("100"), False, 3))
    session = PaperSession(db, run_id, latency_ms, approver)
    by_ts: dict[int, list[dict]] = defaultdict(list)
    for snap in snaps:
        by_ts[int(snap["ts_ms"])].append(snap)
    books: dict[str, dict[str, SideBook]] = {}
    built: dict[str, TrackedMarket] = {}
    for ts_ms in sorted(by_ts):
        for snap in by_ts[ts_ms]:
            row = markets.get(snap["condition_id"])
            if row is None:
                continue
            market = _market(row, snap)
            built[market.condition_id] = market
            books[market.condition_id] = {"Up": market.up, "Down": market.down}
        session.fill_due(ts_ms, books)
        open_rows = db.open_positions(run_id)
        for snap in by_ts[ts_ms]:
            market = built.get(snap["condition_id"])
            if market is None or market.closed:
                continue
            if not (market.start_ts <= ts_ms / 1000 < market.end_ts):
                continue
            spot = Decimal(snap["spot"]) if snap.get("spot") else None
            twap = float(snap["spot_twap"]) if snap.get("spot_twap") else None
            sigma = float(snap["sigma"]) if snap.get("sigma") else 0.0001
            for strategy in strategies:
                holdings = {}
                for pos in open_rows:
                    if pos["strategy"] == strategy.name and pos["condition_id"] == market.condition_id:
                        holdings[pos["outcome"]] = Holding(
                            Decimal(pos["size"]),
                            Decimal(pos["notional"]) + Decimal(pos["fees"]),
                        )
                opened = db.conn.execute(
                    """
                    SELECT 1 FROM orders
                    WHERE run_id=? AND strategy=? AND condition_id=?
                      AND COALESCE(action, 'buy')='buy'
                      AND status IN ('pending', 'filled', 'partial')
                    LIMIT 1
                    """,
                    (run_id, strategy.name, market.condition_id),
                ).fetchone() is not None
                view = make_view(
                    market, spot, twap, sigma, snap.get("spot_source") or "", holdings, ts_ms,
                    opened=opened,
                )
                intents = strategy.decide(view)
                if intents:
                    session.submit(view, strategy.name, strategy.repeatable, intents, ts_ms)
                    open_rows = db.open_positions(run_id)
        for condition in list(built):
            row = markets[condition]
            if row.get("winner") and ts_ms >= int(row["end_ts"]) * 1000:
                db.settle(condition, row["winner"], ts_ms, run_id)
    results = combine_positions(db.positions(run_id))
    summary = summarize(results)
    return {
        "run_id": run_id,
        "snapshots": len(snaps),
        "trades": summary.trades,
        "total_pnl": format(summary.total_pnl, "f"),
        "wins": summary.wins,
    }


def main() -> None:
    from btc_paper.clock import configure_logging
    configure_logging()
    parser = argparse.ArgumentParser(description="Replay recorded books through paper strategies.")
    parser.add_argument("--strategy", action="append", default=[], help="Strategy name. Repeatable. Default: all.")
    args = parser.parse_args()
    settings = Settings.from_env()
    db = Database(settings.db_path)
    run_id = "backtest-" + now_mst().strftime("%Y%m%dT%H%M%S")
    names = set(args.strategy) or None
    report = replay(db, run_id, names, settings.paper_latency_ms, settings.paper_stake_usdc)
    print(json.dumps(report, indent=2))
    db.close()


if __name__ == "__main__":
    main()
