"""Turn on every paper rule our own books support.

Reads the wallet scout's latest pass for context, replays the experiment
queue on stored books, and promotes each rule whose replay is ahead after
taker fees. A negative replay stays a candidate. A paper rule is retired
only when 30 settled markets have a mean P&L interval entirely below zero.
The pass runs every minute. This process never places an order.
"""

from __future__ import annotations

import logging
import time

from btc_paper.config import Settings
from btc_paper.db import Database
from btc_paper.experiments import evolved_strategies, replay_rule
from btc_paper.registry import sync_registry
from btc_paper.roles.reviewer import scorecard

log = logging.getLogger("btc_paper.evolver")


def wallet_hint(db: Database) -> str:
    rows = db.wallet_reports(40)
    if not rows:
        return "No wallet pass yet. Not copying anyone."
    latest = rows[0]["ts_ms"]
    positive = []
    for row in rows:
        if row["ts_ms"] != latest or row.get("realized_pnl") in (None, ""):
            continue
        try:
            account = float(row["realized_pnl"])
        except ValueError:
            continue
        if account > 0:
            positive.append(row)
    if not positive:
        return "No wallet in the latest pass is positive all-time. Not copying a losing account."
    pair = sum(float(row["pair_pnl"] or 0) for row in positive)
    one = sum(float(row["one_sided_pnl"] or 0) for row in positive)
    return (
        f"Positive all-time wallets in the latest pass: {len(positive)}. "
        f"Their recent pair P&L {pair:.0f}, one-sided {one:.0f}."
    )


def retire_losers(db: Database, now_ms: int) -> list[str]:
    notes = []
    for row in scorecard(db)["rows"]:
        if row["verdict"] != "losing" or row["status"] != "paper" or row["strategy"] == "do_nothing":
            continue
        note = f"Retired. {row['suggestion']} n={row['trades']} total {row['total_pnl']:.2f}."
        if db.set_strategy_status(row["strategy"], "retired", note, now_ms):
            notes.append(note.replace("Retired.", f"Retired {row['strategy']}.", 1))
    return notes


def demote_unproven(db: Database, replays: list[tuple], now_ms: int) -> list[str]:
    """Take a rule off paper when the replay is no longer ahead and live n is under 15.

    Once a rule has 15 of its own settled markets, the reviewer owns the
    decision and the 30-market bar is what retires it.
    """
    settled = {row["strategy"]: row["trades"] for row in scorecard(db)["rows"]}
    notes = []
    for strategy, report in replays:
        if report["trades"] >= 1 and report["pnl"] > 0:
            continue
        if settled.get(strategy.name, 0) >= 15:
            continue
        note = f"Back to candidate. {report['verdict']}"
        if db.set_strategy_status(strategy.name, "candidate", note, now_ms):
            notes.append(f"Paused {strategy.label}. {report['verdict']}")
    return notes


def promote(db: Database, replays: list[tuple], now_ms: int) -> list[str]:
    """Paper every replay that is ahead after fees. A negative one stays off."""
    paper = db.paper_names()
    notes = []
    ordered = sorted(replays, key=lambda item: (item[1]["pnl"], item[1]["trades"]), reverse=True)
    for strategy, report in ordered:
        if strategy.name in paper:
            continue
        if report["trades"] < 1 or report["pnl"] <= 0:
            continue
        note = f"Promoted to paper. {report['verdict']}"
        if db.set_strategy_status(strategy.name, "paper", note, now_ms):
            notes.append(f"Promoted {strategy.label}. {report['verdict']}")
    if not notes:
        notes.append("No new rule cleared a positive replay on our books this pass.")
    return notes


def evolve_once(db: Database) -> list[str]:
    now_ms = int(time.time() * 1000)
    queue = evolved_strategies()
    sync_registry(db, queue, "evolver")
    notes = [wallet_hint(db)]
    notes.extend(retire_losers(db, now_ms))
    replays = [(strategy, replay_rule(db, strategy)) for strategy in queue]
    notes.extend(demote_unproven(db, replays, now_ms))
    for _strategy, report in replays:
        notes.append(report["verdict"])
    notes.extend(promote(db, replays, now_ms))
    return notes


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings.from_env()
    db = Database(settings.db_path)
    log.info("evolver writing to %s", settings.db_path)
    while True:
        try:
            for line in evolve_once(db):
                db.add_research(int(time.time() * 1000), "evolve", "Evolver", line)
                log.info("%s", line)
        except Exception:
            log.exception("evolve pass failed")
        time.sleep(60)


if __name__ == "__main__":
    main()
