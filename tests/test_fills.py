from decimal import Decimal

from btc_paper.fills import simulate_buy


RATE = Decimal("0.05")
EXP = Decimal("1")
MIN = Decimal("5")


def test_walks_multiple_levels_and_stops_at_the_limit():
    asks = (
        (Decimal("0.40"), Decimal("6")),
        (Decimal("0.41"), Decimal("10")),
        (Decimal("0.50"), Decimal("100")),
    )
    result = simulate_buy(
        asks, Decimal("20"), Decimal("0.41"),
        fee_rate=RATE, fee_exponent=EXP, min_size=MIN,
    )
    assert result.status == "partial"
    assert result.size == Decimal("16")
    assert result.notional == Decimal("6") * Decimal("0.40") + Decimal("10") * Decimal("0.41")
    assert [leg.price for leg in result.legs] == [Decimal("0.40"), Decimal("0.41")]
    assert result.fee == (
        Decimal("6") * RATE * Decimal("0.40") * Decimal("0.60")
        + (Decimal("10") * RATE * Decimal("0.41") * Decimal("0.59")).quantize(Decimal("0.00001"))
    )


def test_rejects_a_fill_under_the_minimum():
    asks = ((Decimal("0.40"), Decimal("3")),)
    result = simulate_buy(
        asks, Decimal("10"), Decimal("0.40"),
        fee_rate=RATE, fee_exponent=EXP, min_size=MIN,
    )
    assert result.status == "rejected"
    assert result.size == 0


def test_rejects_when_the_book_ran_away():
    asks = ((Decimal("0.55"), Decimal("100")),)
    result = simulate_buy(
        asks, Decimal("10"), Decimal("0.42"),
        fee_rate=RATE, fee_exponent=EXP, min_size=MIN,
    )
    assert result.status == "rejected"
    assert "max price" in result.reason


def test_partial_above_the_minimum_is_kept():
    asks = ((Decimal("0.40"), Decimal("7")),)
    result = simulate_buy(
        asks, Decimal("10"), Decimal("0.40"),
        fee_rate=RATE, fee_exponent=EXP, min_size=MIN,
    )
    assert result.status == "partial"
    assert result.size == Decimal("7")
    assert result.fee == Decimal("7") * RATE * Decimal("0.40") * Decimal("0.60")
