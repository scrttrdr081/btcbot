from decimal import Decimal

from btc_paper.roles.setup_grader import SetupGrader
from btc_paper.strategies_phase2 import Moonshot
from btc_paper.types import Holding, Intent, MarketView, SideBook


def book(bid, ask, size="200"):
    return SideBook(((Decimal(bid), Decimal(size)),), ((Decimal(ask), Decimal(size)),))


def view(**overrides) -> MarketView:
    base = dict(
        condition_id="m1", duration="5m", title="Bitcoin Up or Down",
        tte_seconds=80, elapsed_seconds=220,
        price_to_beat=Decimal("60000"), spot=Decimal("60000"), spot_twap=Decimal("60000"),
        sigma_per_sqrt_s=0.00011, lookback_seconds=60,
        up=book("0.78", "0.80"), down=book("0.18", "0.20"),
        fee_rate=Decimal("0.05"), fee_exponent=Decimal("1"),
        tick=Decimal("0.01"), min_size=Decimal("5"), holdings={}, now_ms=1_000,
    )
    base.update(overrides)
    return MarketView(**base)


def test_moonshot_buys_only_in_the_last_third_between_4_and_25_cents():
    strategy = Moonshot()
    bought = strategy.decide(view())
    assert [item.outcome for item in bought] == ["Down"]
    assert bought[0].max_price == Decimal("0.20")
    assert bought[0].size == Decimal("50")
    assert "grade A" in bought[0].reason
    assert "$10" in bought[0].reason

    assert strategy.decide(view(tte_seconds=150)) == []
    assert strategy.decide(view(duration="15m", tte_seconds=301)) == []
    assert strategy.decide(view(duration="15m", tte_seconds=300))
    assert strategy.decide(view(down=book("0.02", "0.03"))) == []
    assert strategy.decide(view(down=book("0.24", "0.25"))) == []
    assert strategy.decide(view(opened=True)) == []


def test_moonshot_skips_a_side_the_model_says_cannot_reverse():
    dead = view(spot=Decimal("60100"), spot_twap=Decimal("60100"), down=book("0.08", "0.10"))
    assert Moonshot().decide(dead) == []


def test_grader_stakes_ten_dollars_on_a_and_five_on_d():
    grader = SetupGrader(max_stake=Decimal("25"))
    strong = view()
    grade = grader.grade_buy(strong, "moonshot", Intent(
        "Down", Decimal("1"), Decimal("0.20"), Decimal("0.30"), 0.50, "setup",
    ))
    assert grade.letter == "A"
    assert grade.sized_size == Decimal("50")
    assert grade.sized_size * Decimal("0.20") == Decimal("10")

    thin = view(down=book("0.18", "0.20"))
    weak = grader.grade_buy(thin, "moonshot", Intent(
        "Down", Decimal("1"), Decimal("0.20"), Decimal("-0.15"), 0.05, "setup",
    ))
    assert weak.letter == "D"
    assert weak.sized_size == Decimal("25")
    assert weak.sized_size * Decimal("0.20") == Decimal("5")


def test_stop_arms_at_a_double_and_sells_only_back_at_breakeven(tmp_path):
    strategy = Moonshot(tmp_path)
    held = {"Down": Holding(Decimal("50"), Decimal("10.40"))}
    doubled = view(holdings=held, down=book("0.40", "0.42"))
    assert strategy.decide(doubled) == []
    assert "m1" in strategy._armed

    still_running = view(holdings=held, down=book("0.30", "0.32"))
    assert strategy.decide(still_running) == []

    stopped = view(holdings=held, down=book("0.22", "0.24"))
    sale = strategy.decide(stopped)
    assert sale[0].action == "sell"
    assert sale[0].outcome == "Down"
    assert sale[0].size == Decimal("50")
    assert sale[0].max_price == Decimal("0.22")
