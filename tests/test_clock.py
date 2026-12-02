from datetime import datetime
from zoneinfo import ZoneInfo

from decimal import Decimal

from btc_paper.clock import window_mst
from btc_paper.dashboard.server import live_pnl_from_entry
from btc_paper.collector import winner_from_resolution


def test_et_midnight_window_is_two_hours_earlier_in_mst():
    # 12:30–12:45 AM ET on Dec 2, 2026 is 10:30–10:45 PM MST on Dec 1.
    start = int(datetime(2026, 12, 2, 0, 30, tzinfo=ZoneInfo("America/New_York")).timestamp())
    end = int(datetime(2026, 12, 2, 0, 45, tzinfo=ZoneInfo("America/New_York")).timestamp())
    assert window_mst(start, end) == "December 1, 10:30PM-10:45PM MST"


def test_live_pnl_is_entry_size_and_current_price():
    # 10 shares entered at 40 cents, market now 55 cents, 10 cents of fees.
    assert live_pnl_from_entry(Decimal("10"), Decimal("0.40"), Decimal("0.55"), Decimal("0.10")) == Decimal("1.40000")
    assert live_pnl_from_entry(Decimal("10"), Decimal("0.40"), Decimal("0.25"), Decimal("0")) == Decimal("-1.50000")


def test_resolved_prices_of_zero_and_one_name_the_winner():
    assert winner_from_resolution(["Up", "Down"], ["0", "1"], True, None, None) == "Down"
    assert winner_from_resolution(["Up", "Down"], ["1", "0"], True, None, None) == "Up"
    assert winner_from_resolution(["Up", "Down"], ["0.5", "0.5"], True, Decimal("100"), Decimal("100")) == "Up"
    assert winner_from_resolution(["Up", "Down"], ["0.4", "0.6"], False, Decimal("100"), Decimal("90")) is None
