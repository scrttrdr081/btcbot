from decimal import Decimal

from btc_paper.cadence import budget_open, consume_budget, mark_settlements, settlements_changed, should_evaluate
from btc_paper.db import Database


def test_a_quiet_book_waits_and_a_move_or_a_hold_does_not():
    clock = {}
    touch = (Decimal("0.40"), Decimal("0.42"), Decimal("0.56"), Decimal("0.58"))
    assert should_evaluate(clock, "c", touch, Decimal("90000"), False, 1_000)
    assert should_evaluate(clock, "c", touch, Decimal("90010"), False, 2_000) is False
    moved = (Decimal("0.40"), Decimal("0.44"), Decimal("0.56"), Decimal("0.58"))
    assert should_evaluate(clock, "c", moved, Decimal("90010"), False, 3_000)
    assert should_evaluate(clock, "c", moved, Decimal("90010"), False, 40_000) is False
    assert should_evaluate(clock, "c", moved, Decimal("90010"), False, 50_000)
    held_touch = (Decimal("0.40"), Decimal("0.45"), Decimal("0.56"), Decimal("0.58"))
    assert should_evaluate(clock, "c", held_touch, Decimal("90010"), True, 51_000)


def test_budget_stops_at_the_daily_cap(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    now = 1_700_000_000_000
    assert budget_open(db, "wallet", now)
    for _ in range(96):
        consume_budget(db, "wallet", now)
    assert budget_open(db, "wallet", now) is False
    db.close()


def test_learning_runs_only_after_a_new_settlement(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    assert settlements_changed(db, "evolver")
    mark_settlements(db, "evolver", 1_000)
    assert settlements_changed(db, "evolver") is False
    db.conn.execute(
        """
        INSERT INTO trade_journal (
          position_id, closed_ms, run_id, strategy, condition_id, outcome, pnl
        ) VALUES (1, 2, 'live', 'fair_value', 'c', 'Up', '1')
        """
    )
    db.conn.commit()
    assert settlements_changed(db, "evolver")
    assert settlements_changed(db, "research")
    db.close()
