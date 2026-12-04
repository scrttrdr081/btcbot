"""Reviewer process. Ranks strategies by expectancy per settled market.

A strategy is not sized up until it has 150 settled markets and a positive
expectancy on the full sample and on the most recent 50. It is proven only
at 300 settled markets with both halves positive. A negative expectancy
after 100 settled markets is a pause. The reviewer does not place orders.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from decimal import Decimal

from btc_paper.briefs import paragraph
from btc_paper.config import Settings
from btc_paper.db import Database
from btc_paper.metrics import combine_positions, mean_pnl_interval, wilson_interval

log = logging.getLogger("btc_paper.reviewer")

MIN_PAUSE = 100
MIN_FOCUS = 150
MIN_PROVEN = 300


def _mean(pnls: list[Decimal]) -> float | None:
    if not pnls:
        return None
    return float(sum(pnls, Decimal("0")) / len(pnls))


def scorecard(db: Database, run_id: str = "live") -> dict:
    grouped: dict[str, list] = defaultdict(list)
    for result in combine_positions(db.positions(run_id)):
        grouped[result.strategy].append(result)
    rows = []
    for meta in db.strategies():
        results = sorted(grouped.get(meta["name"], []), key=lambda item: item.settled_ms)
        pnls = [item.pnl for item in results]
        wins = sum(1 for item in pnls if item > 0)
        n = len(pnls)
        half = n // 2
        mean = _mean(pnls)
        recent = _mean(pnls[-50:]) if n else None
        first = _mean(pnls[:half]) if half else None
        second = _mean(pnls[half:]) if n - half else None
        win_ci = wilson_interval(wins, n)
        mean_ci = mean_pnl_interval(pnls)
        if n >= MIN_PROVEN and first is not None and second is not None and first > 0 and second > 0:
            verdict = "proven"
            suggestion = f"{n} settled. Both halves positive. Proven."
        elif n >= MIN_FOCUS and mean is not None and mean > 0 and recent is not None and recent > 0:
            verdict = "focus"
            suggestion = (
                f"{n} settled, expectancy {mean:.3f}, last 50 {recent:.3f}. "
                "Eligible to keep and to size up. Not proven until 300."
            )
        elif n >= MIN_PAUSE and mean is not None and mean <= 0:
            verdict = "pause"
            suggestion = f"{n} settled, expectancy {mean:.3f}. Pause. Negative after 100."
        elif mean is not None and mean > 0:
            recent_text = "n/a" if recent is None else f"{recent:.3f}"
            verdict = "keep"
            suggestion = (
                f"{n} settled, expectancy {mean:.3f}, last 50 {recent_text}. "
                "Keep the current size. Not eligible until 150 with a positive recent 50."
            )
        else:
            verdict = "collect"
            suggestion = f"{n} settled. Still collecting. Do not size this up."
        rows.append({
            "strategy": meta["name"],
            "version": meta["version"],
            "status": meta["status"],
            "trades": n,
            "wins": wins,
            "win_rate": None if n == 0 else wins / n,
            "win_ci": win_ci,
            "mean_pnl": mean,
            "recent_pnl": recent,
            "first_half": first,
            "second_half": second,
            "mean_ci": mean_ci,
            "total_pnl": float(sum(pnls, Decimal("0"))),
            "verdict": verdict,
            "suggestion": suggestion,
        })
    rows.sort(key=lambda item: (item["mean_pnl"] is not None, item["mean_pnl"] or 0, item["trades"]), reverse=True)
    return {
        "run_id": run_id,
        "rows": rows,
        "brief": paragraph(rows),
        "min_pause": MIN_PAUSE,
        "min_focus": MIN_FOCUS,
        "min_proven": MIN_PROVEN,
    }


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
                db.add_research(now_ms, "review", "State", card["brief"])
                consume_budget(db, "review", now_ms)
                mark_settlements(db, "review", now_ms)
                log.info("%s", card["brief"])
        except Exception:
            log.exception("scorecard failed")
        time.sleep(600)


if __name__ == "__main__":
    main()
