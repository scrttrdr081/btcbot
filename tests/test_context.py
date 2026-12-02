import json
from datetime import datetime, timezone
from decimal import Decimal

from btc_paper.clock import mst_hour
from btc_paper.context import backfill_trade_context, liquidity_bucket
from btc_paper.db import Database


def test_buckets_follow_the_ask_we_can_lift():
    assert liquidity_bucket(Decimal("24.99")) == "thin"
    assert liquidity_bucket(Decimal("25")) == "normal"
    assert liquidity_bucket(Decimal("199.99")) == "normal"
    assert liquidity_bucket(Decimal("200")) == "deep"
    assert liquidity_bucket(None) == "unknown"


def test_hour_is_mst():
    moment = datetime(2026, 12, 2, 14, 40, tzinfo=timezone.utc)
    assert mst_hour(int(moment.timestamp() * 1000)) == 7


def test_a_fill_keeps_the_book_and_the_hour(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    opened = int(datetime(2026, 12, 2, 14, 40, tzinfo=timezone.utc).timestamp() * 1000)
    book = {
        "up": {"bids": [["0.78", "100"]], "asks": [["0.80", "40"]]},
        "down": {"bids": [["0.18", "80"]], "asks": [["0.20", "30"]]},
    }
    db.insert_snapshot({
        "ts_ms": opened - 200,
        "condition_id": "c1",
        "book_json": json.dumps(book),
        "down_ask": "0.20",
        "down_ask_sz": "30",
    })
    db.add_leg(
        run_id="live", strategy="moonshot", condition_id="c1", duration="5m",
        title="Bitcoin", outcome="Down", size=Decimal("25"), notional=Decimal("5"),
        fee=Decimal("0.02"), edge=Decimal("0.1"), model_prob=0.2, reason="test",
        now_ms=opened,
    )
    position = db.conn.execute("SELECT * FROM positions").fetchone()
    assert position["hour_mst"] == 7
    assert position["liq_bucket"] == "thin"
    assert Decimal(position["liq_touch"]) == Decimal("6")
    db.settle("c1", "Down", opened + 60_000, "live")
    journal = db.conn.execute("SELECT * FROM trade_journal").fetchone()
    assert journal["hour_mst"] == 7
    assert journal["liq_bucket"] == "thin"
    rolled = db.conn.execute(
        "SELECT trades, wins, pnl FROM strategy_conditions WHERE strategy='moonshot' AND kind='hour' AND bucket='07'"
    ).fetchone()
    assert rolled["trades"] == 1
    assert rolled["wins"] == 1
    db.close()


def test_backfill_tags_a_trade_that_was_opened_earlier(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    opened = int(datetime(2026, 12, 2, 20, 0, tzinfo=timezone.utc).timestamp() * 1000)
    db.conn.execute(
        """
        INSERT INTO positions (
          run_id, strategy, condition_id, duration, title, outcome, size, notional, fees,
          avg_price, opened_ms, pnl, winner, status, closed_ms
        ) VALUES ('live', 'fair_value', 'c2', '15m', 'Bitcoin', 'Up', '10', '4', '0.1',
                  '0.40', ?, '2', 'Up', 'settled', ?)
        """,
        (opened, opened + 1000),
    )
    db.conn.commit()
    book = {"up": {"bids": [["0.50", "10"]], "asks": [["0.55", "400"]]}, "down": {"bids": [], "asks": []}}
    db.insert_snapshot({"ts_ms": opened, "condition_id": "c2", "book_json": json.dumps(book)})
    db.backfill_journal()
    assert backfill_trade_context(db) == 1
    journal = db.conn.execute("SELECT hour_mst, liq_bucket, liq_touch FROM trade_journal").fetchone()
    assert journal["hour_mst"] == 13
    assert journal["liq_bucket"] == "deep"
    assert Decimal(journal["liq_touch"]) == Decimal("220")
    db.close()
