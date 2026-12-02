"""Desk clock. America/Phoenix is MST all year; it does not observe daylight saving."""

from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

MST = ZoneInfo("America/Phoenix")


def now_mst() -> datetime:
    return datetime.now(MST)


def clock_mst(moment: datetime) -> str:
    """12-hour clock without a leading zero, such as 10:30PM."""
    text = moment.strftime("%I:%M%p")
    return text[1:] if text.startswith("0") else text


def window_mst(start_ts: int, end_ts: int) -> str:
    """Market window in MST. The exchange titles are written in ET."""
    start = datetime.fromtimestamp(int(start_ts), tz=MST)
    end = datetime.fromtimestamp(int(end_ts), tz=MST)
    if start.date() == end.date():
        return f"{start.strftime('%B')} {start.day}, {clock_mst(start)}-{clock_mst(end)} MST"
    return (
        f"{start.strftime('%B')} {start.day}, {clock_mst(start)}-"
        f"{end.strftime('%B')} {end.day}, {clock_mst(end)} MST"
    )


def mst_hour(ms: int) -> int:
    """Hour 0–23 in MST. Used to see which clock hours a strategy makes money."""
    return datetime.fromtimestamp(ms / 1000, tz=MST).hour


def mst_day(ms: int | None = None) -> str:
    """Calendar day in MST. Used for the daily P&L bucket."""
    moment = now_mst() if ms is None else datetime.fromtimestamp(ms / 1000, tz=MST)
    return moment.date().isoformat()


def configure_logging(level: int = logging.INFO) -> None:
    """Log timestamps in MST."""
    logging.Formatter.converter = lambda *args: now_mst().timetuple()
    logging.basicConfig(level=level, format="%(asctime)s MST %(levelname)s %(name)s %(message)s")
