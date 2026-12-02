from datetime import datetime
from zoneinfo import ZoneInfo

from btc_paper.clock import window_mst


def test_et_midnight_window_is_two_hours_earlier_in_mst():
    # 12:30–12:45 AM ET on Dec 2, 2026 is 10:30–10:45 PM MST on Dec 1.
    start = int(datetime(2026, 12, 2, 0, 30, tzinfo=ZoneInfo("America/New_York")).timestamp())
    end = int(datetime(2026, 12, 2, 0, 45, tzinfo=ZoneInfo("America/New_York")).timestamp())
    assert window_mst(start, end) == "December 1, 10:30PM-10:45PM MST"
