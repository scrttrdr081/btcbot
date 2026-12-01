from decimal import Decimal

from btc_paper.fees import taker_fee


def test_fee_matches_the_published_curve():
    """100 shares. Docs show cents; the formula is exact to 0.00001."""
    rate = Decimal("0.05")
    cases = {
        Decimal("0.50"): Decimal("1.25000"),
        Decimal("0.40"): Decimal("1.20000"),
        Decimal("0.45"): Decimal("1.23750"),
        Decimal("0.10"): Decimal("0.45000"),
        Decimal("0.05"): Decimal("0.23750"),
        Decimal("0.01"): Decimal("0.04950"),
        Decimal("0.99"): Decimal("0.04950"),
    }
    for price, expected in cases.items():
        assert taker_fee(Decimal(100), price, rate) == expected


def test_displayed_cents_match_the_fee_table():
    # The docs round the same fee to the cent for the marketing table.
    shown = {
        Decimal("0.05"): Decimal("0.24"),
        Decimal("0.15"): Decimal("0.64"),
        Decimal("0.25"): Decimal("0.94"),
        Decimal("0.35"): Decimal("1.14"),
        Decimal("0.45"): Decimal("1.24"),
        Decimal("0.50"): Decimal("1.25"),
    }
    for price, cents in shown.items():
        fee = taker_fee(Decimal(100), price, Decimal("0.05"))
        assert fee.quantize(Decimal("0.01")) == cents


def test_dust_fee_rounds_to_zero():
    # 0.01 shares at 1 cent: 0.01 * 0.05 * 0.01 * 0.99 = 0.00000495
    assert taker_fee(Decimal("0.01"), Decimal("0.01"), Decimal("0.05")) == Decimal("0")


def test_half_up_on_the_fifth_decimal():
    # 0.03 * 0.05 * 0.25 = 0.000375 -> 0.00038
    assert taker_fee(Decimal("0.03"), Decimal("0.50"), Decimal("0.05")) == Decimal("0.00038")
