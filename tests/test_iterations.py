from decimal import Decimal

from btc_paper.db import Database
from btc_paper.iterations import FilteredStrategy, profitable_slices, spawn_iteration
from btc_paper.types import Intent, MarketView, SideBook


def test_settlement_is_kept_in_the_journal(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    db.conn.execute(
        """
        INSERT INTO positions (
          run_id, strategy, condition_id, duration, title, outcome, size, notional, fees,
          avg_price, edge, reason, status
        ) VALUES (
          'live', 'fair_value', 'c1', '15m', 'Bitcoin', 'Up', '10', '4', '0.12',
          '0.40', '0.05', 'fair Up p=0.50 ask=0.40 edge=0.050 tte=400s', 'open'
        )
        """
    )
    db.conn.commit()
    assert db.settle("c1", "Up", 5_000, "live") == 1
    row = db.conn.execute("SELECT winner, pnl, entry, strategy FROM trade_journal").fetchone()
    assert row["strategy"] == "fair_value"
    assert row["winner"] == "Up"
    assert Decimal(row["entry"]) == Decimal("0.40")
    assert Decimal(row["pnl"]) > 0
    assert db.backfill_journal() == 0


def test_prune_keeps_books_for_markets_we_traded(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    db.conn.execute(
        "INSERT INTO snapshots (ts_ms, condition_id) VALUES (1, 'traded'), (1, 'untouched')"
    )
    db.conn.execute(
        """
        INSERT INTO positions (
          run_id, strategy, condition_id, outcome, size, notional, fees, status
        ) VALUES ('live', 'fair_value', 'traded', 'Up', '10', '4', '0.1', 'settled')
        """
    )
    db.conn.commit()
    removed = db.prune_snapshots(10_000)
    left = {row["condition_id"] for row in db.conn.execute("SELECT condition_id FROM snapshots")}
    assert removed == 1
    assert left == {"traded"}


def test_a_certain_loss_starts_an_iteration_only_from_profitable_slices(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    losing = [{"duration": "5m", "outcome": "Down", "pnl": "-2"} for _ in range(8)]
    winning = [{"duration": "15m", "outcome": "Up", "pnl": "3"} for _ in range(8)]
    assert profitable_slices(losing) == []
    assert profitable_slices(losing + winning) == [("15m", "Up")]
    for index, row in enumerate(losing + winning):
        db.conn.execute(
            """
            INSERT INTO trade_journal (
              position_id, closed_ms, run_id, strategy, condition_id, duration, outcome, pnl
            ) VALUES (?, 1, 'live', 'late_momentum', ?, ?, ?, ?)
            """,
            (index + 1, f"c{index}", row["duration"], row["outcome"], row["pnl"]),
        )
    db.conn.commit()
    note = spawn_iteration(db, "late_momentum", 1_000)
    assert note and "late_momentum_v2" in note
    assert "15m Up" in note
    assert spawn_iteration(db, "late_momentum", 2_000) is None
    parent = type("Parent", (), {})()
    parent.name = "late_momentum"
    parent.label = "Late momentum"
    parent.repeatable = False

    def decide(view):
        return [Intent("Up", Decimal("10"), Decimal("0.4"), None, None, "up"),
                Intent("Down", Decimal("10"), Decimal("0.4"), None, None, "down")]

    parent.decide = decide
    child = FilteredStrategy(parent, "late_momentum_v2", {("15m", "Up")}, "note")
    up_only = MarketView(
        condition_id="c", duration="15m", title="", tte_seconds=100, elapsed_seconds=10,
        price_to_beat=None, spot=None, spot_twap=None, sigma_per_sqrt_s=0.0,
        lookback_seconds=60, up=SideBook((), ()), down=SideBook((), ()),
        fee_rate=Decimal("0.05"), fee_exponent=Decimal("1"), tick=Decimal("0.01"),
        min_size=Decimal("5"),
    )
    assert [item.outcome for item in child.decide(up_only)] == ["Up"]
    five = MarketView(
        condition_id="c", duration="5m", title="", tte_seconds=100, elapsed_seconds=10,
        price_to_beat=None, spot=None, spot_twap=None, sigma_per_sqrt_s=0.0,
        lookback_seconds=60, up=SideBook((), ()), down=SideBook((), ()),
        fee_rate=Decimal("0.05"), fee_exponent=Decimal("1"), tick=Decimal("0.01"),
        min_size=Decimal("5"),
    )
    assert child.decide(five) == []


def test_no_iteration_when_every_slice_lost(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    for index in range(8):
        db.conn.execute(
            """
            INSERT INTO trade_journal (
              position_id, closed_ms, run_id, strategy, condition_id, duration, outcome, pnl
            ) VALUES (?, 1, 'live', 'maker_quote', ?, '5m', 'Down', '-1')
            """,
            (index + 1, f"c{index}"),
        )
    db.conn.commit()
    note = spawn_iteration(db, "maker_quote", 1_000)
    assert "No iteration" in note
    assert db.conn.execute("SELECT COUNT(*) AS n FROM strategy_iterations").fetchone()["n"] == 0
