from decimal import Decimal

from btc_paper.db import Database
from btc_paper.engine import PaperSession
from btc_paper.roles.approver import Approver
from btc_paper.roles.setup_grader import SetupGrader, size_for_grade
from btc_paper.risk import RiskConfig
from btc_paper.types import Intent, MarketView, SideBook


def book(bid, ask, size="100"):
    return SideBook(((Decimal(bid), Decimal(size)),), ((Decimal(ask), Decimal(size)),))


def view(**overrides) -> MarketView:
    base = dict(
        condition_id="c", duration="15m", title="Bitcoin Up or Down",
        tte_seconds=400, elapsed_seconds=40,
        price_to_beat=Decimal("60000"), spot=Decimal("60000"), spot_twap=Decimal("60000"),
        sigma_per_sqrt_s=0.00011, lookback_seconds=60,
        up=book("0.34", "0.36"), down=book("0.60", "0.64"),
        fee_rate=Decimal("0.05"), fee_exponent=Decimal("1"),
        tick=Decimal("0.01"), min_size=Decimal("5"), holdings={}, now_ms=1_000,
    )
    base.update(overrides)
    return MarketView(**base)


def buy(size="40", edge="0.05", outcome="Up"):
    return Intent(outcome, Decimal(size), Decimal("0.36"), Decimal(edge), 0.42, "setup", "buy", "taker")


def test_a_tier_can_add_up_to_half_the_original_shares():
    grader = SetupGrader(history=[
        {"strategy": "fair_value", "duration": "15m", "outcome": "Up", "ask": "0.36", "pnl": "10"}
        for _ in range(8)
    ])
    grade = grader.grade_buy(view(), "fair_value", buy())
    assert grade.letter == "A"
    assert grade.allowed
    assert grade.sized_size == Decimal("60")
    assert grade.sized_size == (grade.base_size * Decimal("1.5"))


def test_a_tier_without_a_win_rate_keeps_the_original_size():
    grade = SetupGrader().grade_buy(view(), "fair_value", buy())
    assert grade.letter == "A"
    assert grade.sized_size == Decimal("40")


def test_d_tier_is_one_quarter_smaller_and_still_reaches_review():
    market = view(duration="5m", tte_seconds=90, up=book("0.60", "0.64"), down=book("0.34", "0.36"))
    grade = SetupGrader().grade_buy(market, "fair_value", buy(outcome="Down"))
    assert grade.letter == "D"
    assert grade.allowed
    assert grade.sized_size == Decimal("30")


def test_a_losing_sample_is_vetoed_before_any_order():
    history = [
        {"strategy": "fair_value", "duration": "15m", "outcome": "Up", "ask": "0.36", "pnl": "-15"}
        for _ in range(8)
    ]
    grader = SetupGrader(history=history)
    grade = grader.grade_buy(view(), "fair_value", buy())
    assert grade.letter == "D"
    assert grade.allowed is False
    assert "veto" in grade.reason


def test_d_tier_below_the_minimum_size_is_vetoed():
    market = view(duration="5m", tte_seconds=90, up=book("0.60", "0.64"), down=book("0.34", "0.36"))
    grade = SetupGrader().grade_buy(market, "maker_quote", buy(size="5", outcome="Down"))
    assert grade.letter == "D"
    assert grade.allowed is False
    assert grade.sized_size == Decimal("3")


def test_executor_stores_the_resized_order_and_not_a_veto(tmp_path):
    db = Database(tmp_path / "paper.sqlite")
    session = PaperSession(
        db, "live", 0,
        Approver(RiskConfig(False, Decimal("25"), Decimal("100"), False, 3)),
        grader=SetupGrader(max_stake=Decimal("25")),
    )
    session.submit(view(), "fair_value", False, [buy()], 1_000)
    order = db.conn.execute("SELECT size, status, reason FROM orders").fetchone()
    assert order["status"] == "pending"
    assert Decimal(order["size"]) == Decimal("40")
    assert order["reason"].startswith("grade A")
    stored = db.conn.execute("SELECT grade, allowed, base_size, sized_size FROM setup_grades").fetchone()
    assert stored["grade"] == "A"
    assert stored["allowed"] == 1
    assert size_for_grade(Decimal("100"), "A", 1.0, 8, Decimal("0.20"), Decimal("25")) == Decimal("125")
