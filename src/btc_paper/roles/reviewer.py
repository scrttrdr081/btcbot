"""Reviewer process. Ranks paper strategies and says when a sample is too small.

It does not retire anything by itself. A strategy whose mean P&L interval
lies entirely below zero, with at least 30 settled markets, is flagged
"suggest retire". Fewer markets stay "insufficient" so a handful of trades
cannot knock a strategy out.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict

from btc_paper.config import Settings
from btc_paper.db import Database
from btc_paper.metrics import combine_positions, mean_pnl_interval, wilson_interval

log = logging.getLogger("btc_paper.reviewer")

MIN_RETIRE = 30
MIN_TUNE = 15


def scorecard(db: Database, run_id: str = "live") -> dict:
    grouped: dict[str, list] = defaultdict(list)
    for result in combine_positions(db.positions(run_id)):
        grouped[result.strategy].append(result)
    rows = []
    for meta in db.strategies():
        results = grouped.get(meta["name"], [])
        pnls = [item.pnl for item in results]
        wins = sum(1 for item in pnls if item > 0)
        n = len(pnls)
        win_ci = wilson_interval(wins, n)
        mean_ci = mean_pnl_interval(pnls)
        mean = float(sum(pnls, 0) / n) if n else None
        if n < MIN_TUNE:
            verdict = "insufficient"
            suggestion = f"{n} settled markets. Do not rank this yet."
        elif mean_ci is not None and mean_ci[1] < 0 and n >= MIN_RETIRE:
            verdict = "losing"
            suggestion = "Mean P&L interval is below zero. Suggest retiring or a new version."
        elif mean is not None and mean < 0:
            verdict = "soft"
            suggestion = "Negative so far, and the interval still includes zero or the sample is under 30. Suggest tuning, not retirement."
        else:
            verdict = "hold"
            suggestion = "No retirement flag. Keep it on paper."
        rows.append({
            "strategy": meta["name"],
            "version": meta["version"],
            "status": meta["status"],
            "trades": n,
            "wins": wins,
            "win_rate": None if n == 0 else wins / n,
            "win_ci": win_ci,
            "mean_pnl": mean,
            "mean_ci": mean_ci,
            "total_pnl": float(sum(pnls, 0)),
            "verdict": verdict,
            "suggestion": suggestion,
        })
    rows.sort(key=lambda item: (item["trades"], item["total_pnl"]), reverse=True)
    return {"run_id": run_id, "rows": rows, "min_retire": MIN_RETIRE, "min_tune": MIN_TUNE}


def main() -> None:
    from btc_paper.clock import configure_logging
    configure_logging()
    settings = Settings.from_env()
    db = Database(settings.db_path)
    log.info("reviewer writing to %s", settings.db_path)
    while True:
        now_ms = int(time.time() * 1000)
        try:
            from btc_paper.cadence import budget_open, consume_budget, mark_settlements, settlements_changed

            if budget_open(db, "review", now_ms) and settlements_changed(db, "review"):
                card = scorecard(db)
                db.add_scorecard(now_ms, card)
                consume_budget(db, "review", now_ms)
                mark_settlements(db, "review", now_ms)
                for row in card["rows"]:
                    log.info("%s %s n=%s %s", row["strategy"], row["verdict"], row["trades"], row["suggestion"])
        except Exception:
            log.exception("scorecard failed")
        time.sleep(600)


if __name__ == "__main__":
    main()
