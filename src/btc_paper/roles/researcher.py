"""Researcher process. Reads stored books, writes a research log, does not trade.

Each pass records spread and cheap-side frequency, then walks the recent
snapshots through the paper strategies in memory and counts the signals.
That count is a signal backtest, not a P&L backtest: fills still happen
only in the paper runner.
"""

from __future__ import annotations

import json
import logging
import time
from collections import Counter

from btc_paper.config import Settings
from btc_paper.db import Database
from btc_paper.registry import sync_registry
from btc_paper.strategies import build_strategies
from btc_paper.backtest import _market

log = logging.getLogger("btc_paper.researcher")


def scan(db: Database, since_ms: int) -> list[str]:
    stats = db.spread_stats(since_ms)
    n = int(stats.get("n") or 0)
    findings = [
        (
            f"{n} snapshots since the window. "
            f"Mean Up spread {stats.get('up_spread')}. "
            f"Asks at or under 10 cents: Up {stats.get('cheap_up')}, Down {stats.get('cheap_down')}."
        )
    ]
    snaps = [row for row in db.snapshots_between(since_ms)]
    markets = {row["condition_id"]: row for row in db.conn.execute("SELECT * FROM markets")}
    strategies = build_strategies(data_dir=db.path.parent)
    counts: Counter[str] = Counter()
    for snap in snaps[-400:]:
        row = markets.get(snap["condition_id"])
        if row is None or not snap.get("book_json"):
            continue
        try:
            market = _market(dict(row), snap)
        except (KeyError, ValueError, json.JSONDecodeError):
            continue
        from btc_paper.engine import make_view
        from decimal import Decimal

        spot = Decimal(snap["spot"]) if snap.get("spot") else None
        twap = float(snap["spot_twap"]) if snap.get("spot_twap") else None
        sigma = float(snap["sigma"]) if snap.get("sigma") else 0.0001
        view = make_view(market, spot, twap, sigma, snap.get("spot_source") or "", {}, int(snap["ts_ms"]))
        for strategy in strategies:
            try:
                intents = strategy.decide(view)
            except Exception:
                continue
            if intents:
                counts[strategy.name] += len(intents)
    if counts:
        findings.append(
            "Signals on the last stored snapshots (not fills): "
            + ", ".join(f"{name} {count}" for name, count in counts.most_common())
        )
    else:
        findings.append("No new signals in the scanned snapshots.")
    resolved = db.conn.execute("SELECT COUNT(*) AS n FROM markets WHERE winner IS NOT NULL").fetchone()["n"]
    findings.append(f"{resolved} markets in the database have a recorded winner.")
    from btc_paper.research_setups import propose_from_journal
    findings.extend(propose_from_journal(db, int(__import__("time").time() * 1000)))
    return findings


def main() -> None:
    from btc_paper.clock import configure_logging
    configure_logging()
    settings = Settings.from_env()
    db = Database(settings.db_path)
    sync_registry(db, build_strategies(settings.paper_stake_usdc, settings.data_dir), "researcher")
    log.info("researcher writing to %s", settings.db_path)
    while True:
        now = int(time.time() * 1000)
        try:
            from btc_paper.cadence import budget_open, consume_budget, mark_settlements, settlements_changed

            if budget_open(db, "research", now) and settlements_changed(db, "research"):
                for body in scan(db, now - 60 * 60 * 1000):
                    db.add_research(now, "scan", "Hourly book scan", body)
                    log.info("%s", body)
                consume_budget(db, "research", now)
                mark_settlements(db, "research", now)
        except Exception:
            log.exception("research scan failed")
        time.sleep(600)


if __name__ == "__main__":
    main()
