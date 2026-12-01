from decimal import Decimal

from btc_paper.db import Database
from btc_paper.experiments import LeaderHold, TightPair, replay_rule
from btc_paper.registry import sync_registry
from btc_paper.roles.evolver import demote_unproven, promote, retire_losers


def _register(db: Database, strategy, status: str = "candidate") -> None:
    strategy.status = status
    sync_registry(db, [strategy], "test")


def _market(db: Database, condition: str, winner: str) -> None:
    db.conn.execute(
        """
        INSERT INTO markets (
          condition_id, duration, start_ts, end_ts, tick, min_size, fee_rate, fee_exponent,
          price_to_beat, winner, closed
        ) VALUES (?, '5m', 1000, 1300, '0.01', '5', '0.05', '1', '60000', ?, 1)
        """,
        (condition, winner),
    )
    db.conn.commit()


def _snap(db: Database, condition: str, **cols) -> None:
    base = {
        "ts_ms": 1_100_000,
        "condition_id": condition,
        "tte_seconds": 80,
        "price_to_beat": "60000",
        "spot": "60100",
        "up_ask": "0.62",
        "up_ask_sz": "20",
        "down_ask": "0.40",
        "down_ask_sz": "20",
    }
    base.update(cols)
    columns = ", ".join(base)
    marks = ", ".join("?" for _ in base)
    db.conn.execute(f"INSERT INTO snapshots ({columns}) VALUES ({marks})", tuple(base.values()))
    db.conn.commit()


def test_leader_hold_replay_pays_the_winner_after_fees(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    _market(db, "c1", "Up")
    _snap(db, "c1")
    rule = LeaderHold("leader_hold", "Leader hold", Decimal("0.55"), Decimal("0.80"), 40, 150)
    report = replay_rule(db, rule)
    assert report["trades"] == 1
    assert report["pnl"] > 0
    assert report["proven"] is False
    assert "Not proven" in report["verdict"]


def test_leader_hold_skips_a_cheap_ask(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    _market(db, "c1", "Down")
    _snap(db, "c1", up_ask="0.99", up_ask_sz="100", down_ask="0.02", down_ask_sz="100", spot="59000")
    rule = LeaderHold("leader_hold", "Leader hold", Decimal("0.55"), Decimal("0.80"), 40, 150)
    assert replay_rule(db, rule)["trades"] == 0


def test_promote_requires_the_later_markets_to_be_ahead(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    early = LeaderHold("holdout_5m", "Holdout 5m", Decimal("0.60"), Decimal("0.85"), 90, 220, Decimal("5"), ("5m",))
    mined = LeaderHold("leader_open", "Leader open", Decimal("0.55"), Decimal("0.70"), 90, 220, Decimal("5"))
    mined.selectable = False
    late_loss = LeaderHold("holdout_15m", "Holdout 15m", Decimal("0.60"), Decimal("0.85"), 90, 220, Decimal("5"), ("15m",))
    for strategy in (early, mined, late_loss):
        _register(db, strategy, status="paper" if strategy is mined else "candidate")
    notes = promote(db, [
        (early, {"trades": 13, "pnl": 12.0, "early_pnl": 4.0, "late_trades": 6, "late_pnl": 8.0, "verdict": "later ahead"}),
        (mined, {"trades": 8, "pnl": 13.0, "early_pnl": 7.0, "late_trades": 4, "late_pnl": 6.0, "verdict": "mined"}),
        (late_loss, {"trades": 4, "pnl": 3.0, "early_pnl": 4.0, "late_trades": 2, "late_pnl": -1.0, "verdict": "later behind"}),
    ], 1_000)
    assert db.strategy("holdout_5m")["status"] == "paper"
    assert db.strategy("leader_open")["status"] == "paper"
    assert db.strategy("holdout_15m")["status"] == "candidate"
    assert any("Holdout 5m" in line for line in notes)
    paused = demote_unproven(db, [
        (mined, {"trades": 8, "pnl": 13.0, "late_trades": 4, "late_pnl": 6.0, "verdict": "mined"}),
    ], 2_000)
    assert db.strategy("leader_open")["status"] == "candidate"
    assert paused and "Paused" in paused[0]


def test_promote_turns_on_every_positive_replay_and_leaves_a_loser(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    leader = LeaderHold("leader_hold", "Leader hold", Decimal("0.55"), Decimal("0.80"), 40, 150)
    other = LeaderHold("leader_late", "Leader late", Decimal("0.60"), Decimal("0.85"), 20, 75)
    pair = TightPair("tight_pair", "Tight pair", Decimal("0.95"))
    for strategy in (leader, other, pair):
        _register(db, strategy)
    notes = promote(db, [
        (leader, {"trades": 4, "pnl": 3.5, "proven": False, "verdict": "leader ahead"}),
        (other, {"trades": 2, "pnl": 1.0, "proven": False, "verdict": "late ahead"}),
        (pair, {"trades": 3, "pnl": -0.4, "proven": False, "verdict": "pair behind"}),
    ], 1_000)
    assert db.strategy("leader_hold")["status"] == "paper"
    assert db.strategy("leader_late")["status"] == "paper"
    assert db.strategy("tight_pair")["status"] == "candidate"
    assert any("Leader hold" in line for line in notes)
    assert any("Leader late" in line for line in notes)
    # A later registry sync must not demote a rule the evolver turned on.
    leader.status = "candidate"
    sync_registry(db, [leader], "restart")
    assert db.strategy("leader_hold")["status"] == "paper"


def test_demote_stops_a_rule_whose_replay_turns_negative(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    rule = LeaderHold("leader_open", "Leader open", Decimal("0.55"), Decimal("0.70"), 90, 220, Decimal("5"))
    _register(db, rule, status="paper")
    notes = demote_unproven(db, [
        (rule, {"trades": 8, "pnl": -1.2, "proven": False, "verdict": "now behind"}),
    ], 5_000)
    assert db.strategy("leader_open")["status"] == "candidate"
    assert notes and "Paused" in notes[0]


def test_retire_waits_for_thirty_markets(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    db.upsert_strategy("fair_value", "paper", "3", "thesis", "{}", 1, "test")
    for index in range(5):
        db.conn.execute(
            """
            INSERT INTO positions (
              run_id, strategy, condition_id, outcome, size, notional, fees, pnl, closed_ms, winner, status
            ) VALUES ('live', 'fair_value', ?, 'Up', '10', '8', '0.1', '-1', ?, 'Down', 'settled')
            """,
            (f"c{index}", 1_000 + index),
        )
    db.conn.commit()
    assert retire_losers(db, 2_000) == []
    assert db.strategy("fair_value")["status"] == "paper"

    for index in range(5, 30):
        db.conn.execute(
            """
            INSERT INTO positions (
              run_id, strategy, condition_id, outcome, size, notional, fees, pnl, closed_ms, winner, status
            ) VALUES ('live', 'fair_value', ?, 'Up', '10', '8', '0.1', '-1', ?, 'Down', 'settled')
            """,
            (f"c{index}", 1_000 + index),
        )
    db.conn.commit()
    notes = retire_losers(db, 3_000)
    assert db.strategy("fair_value")["status"] == "retired"
    assert notes and "fair_value" in notes[0]
    assert db.set_strategy_status("fair_value", "paper", "no", 4_000) is False
