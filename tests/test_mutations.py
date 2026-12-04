from decimal import Decimal

from btc_paper.mutations import mutation_strategies, nearest_level, zone_role
from btc_paper.strategies import DoNothing, build_strategies
from btc_paper.types import MarketView, SideBook


def book(bid, ask, size="100"):
    return SideBook(((Decimal(bid), Decimal(size)),), ((Decimal(ask), Decimal(size)),))


def view(**overrides) -> MarketView:
    base = dict(
        condition_id="c", duration="5m", title="Bitcoin Up or Down",
        tte_seconds=200, elapsed_seconds=40,
        price_to_beat=Decimal("100000"), spot=Decimal("100030"), spot_twap=Decimal("100030"),
        sigma_per_sqrt_s=0.00011, lookback_seconds=60,
        up=book("0.46", "0.48"), down=book("0.46", "0.48"),
        fee_rate=Decimal("0.05"), fee_exponent=Decimal("1"),
        tick=Decimal("0.01"), min_size=Decimal("5"), holdings={}, now_ms=1_000,
    )
    base.update(overrides)
    return MarketView(**base)


def _by_name(name):
    return next(item for item in mutation_strategies() if item.name == name)


def test_round_level_and_role():
    level, dist = nearest_level(Decimal("100030"), Decimal("100"))
    assert level == Decimal("100000")
    assert dist == Decimal("30")
    assert zone_role("Up", True) == "break"
    assert zone_role("Down", True) == "fade"
    assert zone_role("Down", False) == "break"


def test_break_takes_the_easy_side_and_fade_does_not():
    market = view()
    assert _by_name("fair_value_liq_break_5m").decide(market)[0].outcome == "Up"
    assert _by_name("fair_value_liq_fade_5m").decide(market) == []
    assert _by_name("fair_value_liq_break_15m").decide(market) == []


def test_under_30_is_skipped():
    cheap = view(up=book("0.18", "0.22"), down=book("0.70", "0.74"), spot=Decimal("99700"), spot_twap=Decimal("99700"))
    bought = _by_name("fair_value_edge02").decide(cheap)
    assert all(item.outcome != "Up" for item in bought)
    assert all(item.max_price >= Decimal("0.30") for item in bought)


def test_early_window_and_15m_middle():
    assert _by_name("fair_value_early_edge02").decide(view()) 
    assert _by_name("fair_value_early_edge02").decide(view(elapsed_seconds=200)) == []
    assert _by_name("fair_value_15m_skip_mid").decide(view(duration="15m", tte_seconds=450, elapsed_seconds=450)) == []


def test_maker_copies_stay_at_five_shares():
    quote = _by_name("maker_quote_gap01")
    assert quote.shares == Decimal("5")
    intents = quote.decide(view(up=book("0.50", "0.52"), down=book("0.46", "0.48")))
    if intents:
        assert intents[0].size == Decimal("5")
        assert intents[0].max_price >= Decimal("0.30")


def test_fifty_new_names_and_at_least_100_can_trade():
    added = mutation_strategies()
    assert len(added) == 50
    names = [item.name for item in added]
    assert len(names) == len(set(names))
    assert all(item.status == "paper" for item in added)
    catalog = build_strategies()
    assert len({item.name for item in catalog}) == len(catalog)
    tradable = [
        item for item in catalog
        if getattr(item, "status", "paper") == "paper" and not isinstance(item, DoNothing)
    ]
    assert len(tradable) >= 100
