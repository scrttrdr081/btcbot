import json
import threading
from decimal import Decimal
from pathlib import Path

import pytest

from btc_paper.backtest import replay
from btc_paper.db import Database
from btc_paper.live import LiveTradingDisabled, submit_live_order
from btc_paper.risk import RiskConfig


def test_live_path_refuses_without_the_flag(monkeypatch):
    monkeypatch.delenv("LIVE_TRADING_ENABLED", raising=False)
    with pytest.raises(LiveTradingDisabled):
        submit_live_order(token="nope", side="buy", price="0.4", size="10")


def test_live_path_still_refuses_when_the_flag_is_on(monkeypatch):
    monkeypatch.setenv("LIVE_TRADING_ENABLED", "true")
    with pytest.raises(NotImplementedError):
        submit_live_order(token="nope", side="buy", price="0.4", size="10")


def test_risk_scaffold_is_off_until_enabled():
    off = RiskConfig(False, Decimal("25"), Decimal("100"), True, 3)
    assert off.allow(Decimal("1000"), Decimal("-500"), 9)[0] is True
    on = RiskConfig(True, Decimal("25"), Decimal("100"), True, 3)
    assert on.allow(Decimal("10"), Decimal("0"), 0) == (False, "kill switch is on")
    paused = RiskConfig(True, Decimal("25"), Decimal("100"), False, 3)
    # Running P&L does not stop a paper order. The stake cap still does.
    assert paused.allow(Decimal("10"), Decimal("-100"), 3)[0] is True
    assert paused.allow(Decimal("30"), Decimal("0"), 0)[0] is False


def _book(up_ask, down_ask):
    return {
        "up": {"bids": [["0.01", "10"]], "asks": [[up_ask, "100"]]},
        "down": {"bids": [["0.01", "10"]], "asks": [[down_ask, "100"]]},
    }


def test_replay_fills_the_next_book_and_settles_pnl(tmp_path: Path):
    db = Database(tmp_path / "paper.sqlite")
    start = 1_700_000_000
    end = start + 300
    db.upsert_market({
        "condition_id": "m1",
        "event_id": "e",
        "slug": "btc-updown-5m-x",
        "title": "Bitcoin Up or Down",
        "duration": "5m",
        "up_token": "u",
        "down_token": "d",
        "start_ts": start,
        "end_ts": end,
        "tick": "0.01",
        "min_size": "5",
        "fee_rate": "0.05",
        "fee_exponent": "1",
        "lookback_seconds": 60,
        "resolution_source": "chainlink",
        "price_to_beat": "60000",
        "final_price": "60100",
        "winner": "Up",
        "closed": 1,
        "updated_ms": end * 1000,
    })

    def snap(ts_ms, up_ask, down_ask):
        db.insert_snapshot({
            "ts_ms": ts_ms,
            "condition_id": "m1",
            "duration": "5m",
            "tte_seconds": end - ts_ms / 1000,
            "price_to_beat": "60000",
            "spot": "60010",
            "spot_source": "test",
            "spot_twap": "60010",
            "sigma": "0.00010680",
            "up_bid": "0.39",
            "up_ask": up_ask,
            "up_bid_sz": "10",
            "up_ask_sz": "100",
            "down_bid": "0.39",
            "down_ask": down_ask,
            "down_bid_sz": "10",
            "down_ask_sz": "100",
            "book_json": json.dumps(_book(up_ask, down_ask)),
        })

    # 40s into the window: Up is cheap, wallet opens. Fill lands on the next snapshot.
    t0 = (start + 40) * 1000
    snap(t0, "0.40", "0.62")
    snap(t0 + 1000, "0.40", "0.62")
    # After the cooldown, Down cheapens enough to lock the pair. Needs a later book to fill.
    t1 = t0 + 12_000
    snap(t1, "0.55", "0.40")
    snap(t1 + 1000, "0.55", "0.40")
    # Past expiry so settlement runs.
    snap((end + 1) * 1000, "0.99", "0.02")

    report = replay(db, "backtest-test", {"gazi_wallet"}, latency_ms=250, stake=Decimal("15"))
    assert report["trades"] == 1
    positions = db.positions("backtest-test")
    assert {row["outcome"] for row in positions} == {"Up", "Down"}
    assert all(row["status"] == "settled" for row in positions)
    pnl = sum(Decimal(row["pnl"]) for row in positions)
    # 10 Up shares pay $10. Both legs cost about 0.40 plus a small fee.
    assert pnl > Decimal("1")
    assert Decimal(report["total_pnl"]) == pnl
    db.close()


def test_desk_reads_do_not_share_one_sqlite_connection(tmp_path):
    db = Database(tmp_path / "threads.sqlite")
    errors = []

    def read() -> None:
        try:
            for _ in range(40):
                db.positions("live")
                db.wallet_reports(5)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=read) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    db.close()
