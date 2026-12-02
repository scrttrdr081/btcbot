"""Desk clock. America/Phoenix is MST all year; it does not observe daylight saving."""

from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

MST = ZoneInfo("America/Phoenix")


def now_mst() -> datetime:
    return datetime.now(MST)


def mst_day(ms: int | None = None) -> str:
    """Calendar day in MST. Used for the daily P&L bucket."""
    moment = now_mst() if ms is None else datetime.fromtimestamp(ms / 1000, tz=MST)
    return moment.date().isoformat()


def configure_logging(level: int = logging.INFO) -> None:
    """Log timestamps in MST."""
    logging.Formatter.converter = lambda *args: now_mst().timetuple()
    logging.basicConfig(level=level, format="%(asctime)s MST %(levelname)s %(name)s %(message)s")
