from decimal import Decimal

from btc_paper.db import Database
from btc_paper.research_setups import ResearchSetup, propose_from_journal
from btc_paper.types import MarketView, SideBook


def _journal(db: Database, rows: list[tuple]) -> None:
    for index, (duration, outcome, entry, pnl) in enumerate(rows):
        db.conn.execute(
            """
            INSERT INTO trade_journal (
              position_id, closed_ms, run_id, strategy, condition_id, duration, outcome, entry, pnl
            ) VALUES (?, 1, 'live', 'fair_value', ?, ?, ?, ?, ?)
            """,
            (index + 1, f"c{index}", duration, outcome, entry, pnl),
        )
    db.conn.commit()


def test_researcher_proposes_a_winning_slice_and_skips_a_losing_one(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    winning = [("15m", "Up", "0.36", "4")] * 8
    losing = [("5m", "Down", "0.36", "-3")] * 8
    _journal(db, winning + losing)
    notes = propose_from_journal(db, 1_000)
    assert len(notes) == 1
    assert "15m Up" in notes[0]
    assert propose_from_journal(db, 2_000) == []
    stored = db.conn.execute("SELECT status, sample FROM research_proposals").fetchone()
    assert stored["status"] == "found"
    assert stored["sample"] == 8


def test_research_setup_buys_only_inside_its_band():
    rule = ResearchSetup("research_15m_up_030_050", "15m", "Up", Decimal("0.30"), Decimal("0.50"))
    book = lambda bid, ask: SideBook(((Decimal(bid), Decimal("100")),), ((Decimal(ask), Decimal("100")),))
    base = dict(
        condition_id="c", title="", elapsed_seconds=30,
        price_to_beat=Decimal("60000"), spot=Decimal("60000"), spot_twap=Decimal("60000"),
        sigma_per_sqrt_s=0.0001, lookback_seconds=60,
        fee_rate=Decimal("0.05"), fee_exponent=Decimal("1"),
        tick=Decimal("0.01"), min_size=Decimal("5"), holdings={}, now_ms=1,
    )
    hit = MarketView(
        duration="15m", tte_seconds=400,
        up=book("0.34", "0.36"), down=book("0.60", "0.64"), **base,
    )
    assert [item.outcome for item in rule.decide(hit)] == ["Up"]
    miss = MarketView(
        duration="15m", tte_seconds=400,
        up=book("0.70", "0.72"), down=book("0.24", "0.26"), **base,
    )
    assert rule.decide(miss) == []
    five = MarketView(
        duration="5m", tte_seconds=90,
        up=book("0.34", "0.36"), down=book("0.60", "0.64"), **base,
    )
    assert rule.decide(five) == []
