"""Researcher process. Writes a short state note. Does not trade.

A pass records the one-block strategy summary and any new journal slice.
It does not walk stored books or list a signal for every strategy.
"""

from __future__ import annotations

import logging
import time

from btc_paper.briefs import paragraph
from btc_paper.config import Settings
from btc_paper.db import Database
from btc_paper.registry import sync_registry
from btc_paper.roles.reviewer import scorecard
from btc_paper.strategies import build_strategies

log = logging.getLogger("btc_paper.researcher")


def scan(db: Database, since_ms: int) -> list[str]:
    del since_ms
    findings = [paragraph(scorecard(db)["rows"])]
    from btc_paper.research_setups import propose_from_journal

    findings.extend(propose_from_journal(db, int(time.time() * 1000)))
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
                    db.add_research(now, "scan", "State", body)
                    log.info("%s", body)
                consume_budget(db, "research", now)
                mark_settlements(db, "research", now)
        except Exception:
            log.exception("research scan failed")
        time.sleep(600)


if __name__ == "__main__":
    main()
