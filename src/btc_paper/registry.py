"""Strategy registry. Status is candidate, paper, or retired.

The runner only executes rows whose status is paper. A retired row is not
put back to paper when the process restarts. Version changes append a row
to strategy_versions.
"""

from __future__ import annotations

import json
import time

from btc_paper.db import Database


def _text(strategy, attr: str, fallback: str = "") -> str:
    value = getattr(strategy, attr, fallback)
    if not isinstance(value, str):
        return fallback
    return value.strip()


def sync_registry(db: Database, strategies: list, note: str = "process start") -> None:
    now = int(time.time() * 1000)
    for strategy in strategies:
        params = {}
        if hasattr(strategy, "params") and hasattr(strategy.params, "as_dict"):
            params = strategy.params.as_dict()
        db.upsert_strategy(
            name=strategy.name,
            status=getattr(strategy, "status", "paper"),
            version=str(getattr(strategy, "version", "1")),
            thesis=_text(strategy, "thesis", _text(strategy, "blurb")),
            params_json=json.dumps(params),
            now_ms=now,
            note=note,
            keep_status=bool(getattr(strategy, "managed", False)),
        )


def active_strategies(db: Database, strategies: list) -> list:
    allowed = db.paper_names()
    if not allowed:
        return list(strategies)
    return [strategy for strategy in strategies if strategy.name in allowed]
