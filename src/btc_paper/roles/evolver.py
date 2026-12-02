"""Turn on rules that make money on the later markets, not just the full sample.

A rule is papered only when the earlier 60% of resolved markets and the
later 40% are both ahead after taker fees, with at least two later fills.
Bands that were picked by scanning the full sample are taken off paper.
A paper rule is retired only when 30 settled markets have a mean P&L
interval entirely below zero. This process never places an order.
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
            from btc_paper.iterations import spawn_iteration
            successor = spawn_iteration(db, row["strategy"], now_ms)
            if successor:
                notes.append(successor)
    return notes


def demote_unproven(db: Database, replays: list[tuple], now_ms: int) -> list[str]:
    """Take a mined band off, and take a holdout rule off when the later markets lose.

    Once a rule has 15 of its own settled markets, the reviewer owns the
    decision and the 30-market bar is what retires it.
    """
    settled = {row["strategy"]: row["trades"] for row in scorecard(db)["rows"]}
    notes = []
    for strategy, report in replays:
        if not getattr(strategy, "selectable", True):
            note = "Paused. This band was chosen on the same markets used to score it."
            if db.set_strategy_status(strategy.name, "candidate", note, now_ms):
                notes.append(f"Paused {strategy.label}. {note}")
            continue
        late_n = report.get("late_trades", report["trades"])
        late_pnl = report.get("late_pnl", report["pnl"])
        if late_n < 2 or late_pnl > 0:
            continue
        if settled.get(strategy.name, 0) >= 15:
            continue
        note = f"Back to candidate. Later markets are not ahead. {report['verdict']}"
        if db.set_strategy_status(strategy.name, "candidate", note, now_ms):
            notes.append(f"Paused {strategy.label}. {report['verdict']}")
    return notes


def promote(db: Database, replays: list[tuple], now_ms: int) -> list[str]:
    """Paper a rule only when the earlier and the later markets are both ahead."""
    paper = db.paper_names()
    notes = []
    ordered = sorted(replays, key=lambda item: (item[1]["pnl"], item[1]["trades"]), reverse=True)
    for strategy, report in ordered:
        if strategy.name in paper or not getattr(strategy, "selectable", True):
            continue
        early_pnl = report.get("early_pnl", report["pnl"])
        late_n = report.get("late_trades", report["trades"])
        late_pnl = report.get("late_pnl", report["pnl"])
        if report["trades"] < 1 or early_pnl <= 0 or late_n < 2 or late_pnl <= 0:
            continue
        note = f"Promoted to paper. {report['verdict']}"
        if db.set_strategy_status(strategy.name, "paper", note, now_ms):
            notes.append(f"Promoted {strategy.label}. {report['verdict']}")
    if not notes:
        notes.append("No new rule was ahead on both the earlier and the later markets.")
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
    from btc_paper.research_setups import try_proposals
    notes.extend(try_proposals(db, now_ms))
    return notes


def main() -> None:
    from btc_paper.cadence import EVOLVE_S, budget_open, consume_budget, mark_settlements, settlements_changed
    from btc_paper.clock import configure_logging
    configure_logging()
    settings = Settings.from_env()
    db = Database(settings.db_path)
    log.info("evolver writing to %s", settings.db_path)
    while True:
        now_ms = int(time.time() * 1000)
        try:
            if budget_open(db, "evolve", now_ms) and settlements_changed(db, "evolver"):
                for line in evolve_once(db):
                    db.add_research(now_ms, "evolve", "Evolver", line)
                    log.info("%s", line)
                consume_budget(db, "evolve", now_ms)
                mark_settlements(db, "evolver", now_ms)
        except Exception:
            log.exception("evolve pass failed")
        time.sleep(EVOLVE_S)


if __name__ == "__main__":
    main()
