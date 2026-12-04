import time
from decimal import Decimal

from btc_paper.dashboard.board import build_board, latest_settled, live_tick, settlement_cursor
from btc_paper.db import Database


def _seed(db: Database) -> None:
    db.conn.execute(
        """
        INSERT INTO markets (
          condition_id, duration, start_ts, end_ts, tick, min_size, fee_rate, fee_exponent, price_to_beat
        ) VALUES ('c1', '15m', 1000, 1900, '0.01', '5', '0.05', '1', '60000')
        """
    )
    db.conn.execute(
        """
        INSERT INTO strategy_registry (name, status, version, thesis, params_json, updated_ms)
        VALUES ('fair_value', 'paper', '3', 'buy the edge', '{}', 1)
        """
    )
    db.conn.execute(
        """
        INSERT INTO positions (
          run_id, strategy, condition_id, duration, outcome, size, notional, fees,
          avg_price, opened_ms, closed_ms, pnl, status
        ) VALUES (
          'live', 'fair_value', 'c1', '15m', 'Down', '20', '8', '0.2',
          '0.40', 1060000, 1900000, '2.50', 'settled'
        )
        """
    )
    db.conn.commit()


def test_tick_stays_small_and_the_cursor_moves_when_a_market_settles(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    assert settlement_cursor(db) == "0:0"
    tick = live_tick(db)
    assert tick["cursor"] == "0:0"
    assert tick["trades"] == []
    assert "timing" not in tick
    assert "strategies" not in tick

    _seed(db)
    assert settlement_cursor(db) == "1:1900000"
    board = build_board(db)
    row = next(item for item in board["strategies"] if item["strategy"] == "fair_value")
    assert row["trades"] == 1
    assert row["expectancy"] == 2.5
    assert row["win_rate"] == 1
    assert board["starting_balance"] == 5000
    assert board["equity"] == [[1900000, 2.5]]
    # Opened 60s into a 900s window, so it lands in the first slice.
    early = board["timing"]["rows"][0]["cells"][0]
    assert early["n"] == 1
    assert early["expectancy"] == 2.5


def test_board_cache_rebuilds_only_after_the_cursor_changes(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    _seed(db)
    cache: dict = {"cursor": None, "body": None, "builds": 0}

    def load() -> dict:
        cursor = settlement_cursor(db)
        if cache["cursor"] != cursor or cache["body"] is None:
            body = build_board(db)
            body["cursor"] = cursor
            cache["cursor"] = cursor
            cache["body"] = body
            cache["builds"] += 1
        return cache["body"]

    first = load()
    assert load() is first
    assert cache["builds"] == 1
    db.conn.execute(
        """
        INSERT INTO positions (
          run_id, strategy, condition_id, duration, outcome, size, notional, fees,
          avg_price, opened_ms, closed_ms, pnl, status
        ) VALUES (
          'live', 'fair_value', 'c2', '15m', 'Up', '10', '5', '0.1',
          '0.50', 2000000, 2500000, '-1.00', 'settled'
        )
        """
    )
    db.conn.commit()
    second = load()
    assert second is not first
    assert cache["builds"] == 2
    assert second["cursor"] == "2:2500000"


def test_open_mark_is_on_the_tick_not_a_full_rank(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    _seed(db)
    now = int(time.time())
    db.conn.execute(
        "UPDATE markets SET start_ts=?, end_ts=? WHERE condition_id='c1'",
        (now - 60, now + 600),
    )
    db.conn.execute(
        """
        INSERT INTO snapshots (ts_ms, condition_id, spot, up_bid, up_ask, down_bid, down_ask)
        VALUES (?, 'c1', '60100', '0.55', '0.57', '0.43', '0.45')
        """,
        (int(time.time() * 1000),),
    )
    db.conn.execute(
        """
        INSERT INTO positions (
          run_id, strategy, condition_id, duration, outcome, size, notional, fees,
          avg_price, opened_ms, status
        ) VALUES (
          'live', 'fair_value', 'c1', '15m', 'Up', '10', '4', '0.10',
          '0.40', 2900000, 'open'
        )
        """
    )
    db.conn.commit()
    tick = live_tick(db)
    assert tick["spot"] == "60100"
    assert "fair_value" in tick["marks"]
    # (0.55 - 0.40) * 10 - 0.10 = 1.40
    assert tick["marks"]["fair_value"] == float(Decimal("1.40000"))
    assert tick["trades"][0]["outcome"] == "Up"
    assert tick["trades"][0]["shares"] == 10
    assert "expectancy" not in tick


def test_latest_settled_is_one_row_per_duration(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    db.conn.execute(
        """
        INSERT INTO markets (
          condition_id, duration, start_ts, end_ts, tick, min_size, fee_rate, fee_exponent, winner
        ) VALUES
          ('old5', '5m', 1000, 1300, '0.01', '5', '0.05', '1', 'Up'),
          ('new5', '5m', 1600, 1900, '0.01', '5', '0.05', '1', 'Down'),
          ('m15', '15m', 1000, 1900, '0.01', '5', '0.05', '1', 'Up')
        """
    )
    db.conn.execute(
        """
        INSERT INTO positions (
          run_id, strategy, condition_id, duration, outcome, size, notional, fees, pnl, status
        ) VALUES ('live', 'fair_value', 'new5', '5m', 'Down', '10', '4', '0.20', '1.00', 'settled')
        """
    )
    db.conn.commit()
    rows = latest_settled(db)
    assert [row["duration"] for row in rows] == ["5m", "15m"]
    five = rows[0]
    assert five["result"] == "Down"
    assert five["pnl"] == 1
    assert five["percent"] == 1 / 4.2
    assert rows[1]["result"] == "Up"
    assert rows[1]["pnl"] == 0
    assert rows[1]["percent"] is None


def test_open_position_drops_when_the_window_clock_ends(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    _seed(db)
    now = int(time.time())
    db.conn.execute(
        "UPDATE markets SET start_ts=?, end_ts=? WHERE condition_id='c1'",
        (now - 900, now - 120),
    )
    db.conn.execute(
        """
        INSERT INTO snapshots (ts_ms, condition_id, spot, up_bid, down_bid)
        VALUES (?, 'c1', '60000', '0.40', '0.60')
        """,
        (int(time.time() * 1000),),
    )
    db.conn.execute(
        """
        INSERT INTO positions (
          run_id, strategy, condition_id, duration, outcome, size, notional, fees,
          avg_price, opened_ms, status
        ) VALUES (
          'live', 'fair_value', 'c1', '15m', 'Down', '14', '6', '0.10',
          '0.43', ?, 'open'
        )
        """,
        (int((now - 200) * 1000),),
    )
    db.conn.commit()
    tick = live_tick(db)
    assert tick["trades"] == []
