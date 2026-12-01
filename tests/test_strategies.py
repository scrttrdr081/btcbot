from decimal import Decimal

from btc_paper.probs import p_finish_up, prior_sigma_per_sqrt_second
from btc_paper.strategies import GaziPosted, GaziWallet, DoNothing
from btc_paper.types import Holding, MarketView, SideBook


def book(ask, size="100", bid=None):
    ask_d = Decimal(ask)
    bids = () if bid is None else ((ask_d - Decimal("0.01"), Decimal(size)),)
    return SideBook(bids, ((ask_d, Decimal(size)),))


def view(**overrides) -> MarketView:
    base = dict(
        condition_id="c1",
        duration="5m",
        title="Bitcoin Up or Down",
        tte_seconds=120,
        elapsed_seconds=180,
        price_to_beat=Decimal("60000"),
        spot=Decimal("60000"),
        spot_twap=Decimal("60000"),
        sigma_per_sqrt_s=prior_sigma_per_sqrt_second(0.60),
        lookback_seconds=60,
        up=book("0.55"),
        down=book("0.45"),
        fee_rate=Decimal("0.05"),
        fee_exponent=Decimal("1"),
        tick=Decimal("0.01"),
        min_size=Decimal("5"),
        holdings={},
        now_ms=1_000_000,
    )
    base.update(overrides)
    return MarketView(**base)


def test_probability_is_half_at_the_strike_and_certain_when_time_is_gone():
    sigma = prior_sigma_per_sqrt_second(0.60)
    assert abs(p_finish_up(60000, 60000, sigma, 120, 60) - 0.5) < 1e-9
    assert p_finish_up(60100, 60000, sigma, 0, 60) == 1
    assert p_finish_up(59900, 60000, sigma, 0, 60) == 0
    # A two-hundred-dollar lead with little time left is not a coin flip.
    assert p_finish_up(60600, 60400, sigma, 100, 60) > 0.9


def test_posted_rule_buys_the_underdog_only_inside_the_window_and_under_70c():
    strategy = GaziPosted()
    # $10 under the open, two minutes left. Underdog is Up, offered at 30 cents.
    cheap = view(
        spot=Decimal("60390"),
        spot_twap=Decimal("60390"),
        price_to_beat=Decimal("60400"),
        up=book("0.30"),
        down=book("0.72"),
        tte_seconds=120,
    )
    intents = strategy.decide(cheap)
    assert len(intents) == 1
    assert intents[0].outcome == "Up"
    assert intents[0].max_price <= Decimal("0.70")
    assert intents[0].edge >= Decimal("0.05")

    assert strategy.decide(view(tte_seconds=20, up=book("0.30"), down=book("0.72"),
                                 spot_twap=Decimal("60390"), price_to_beat=Decimal("60400"))) == []
    assert strategy.decide(view(duration="15m")) == []
    # Leader is 80 cents. The post refuses that price even if the model likes it.
    rich = view(
        spot_twap=Decimal("60600"),
        price_to_beat=Decimal("60400"),
        tte_seconds=120,
        up=book("0.80"),
        down=book("0.22"),
    )
    assert strategy.decide(rich) == []


def test_posted_rule_skips_a_fair_price():
    # At the strike the model is ~0.50. A 48 cent ask is not 5 cents cheap after fees.
    assert GaziPosted().decide(view(up=book("0.48"), down=book("0.52"))) == []


def test_wallet_opens_only_on_a_cheap_early_ask_and_completes_under_the_cap():
    strategy = GaziWallet()
    early = view(elapsed_seconds=40, tte_seconds=260, up=book("0.42"), down=book("0.60"), now_ms=10_000)
    opened = strategy.decide(early)
    assert [item.outcome for item in opened] == ["Up"]
    assert opened[0].size == Decimal("10")

    # Same second, cooldown blocks a repeat.
    assert strategy.decide(early) == []

    held = view(
        elapsed_seconds=50,
        tte_seconds=250,
        now_ms=20_000,
        up=book("0.42"),
        down=book("0.40"),
        holdings={"Up": Holding(Decimal("10"), Decimal("4.32"))},
    )
    completed = strategy.decide(held)
    assert [item.outcome for item in completed] == ["Down"]

    expensive_second_leg = view(
        elapsed_seconds=50,
        tte_seconds=250,
        now_ms=30_000,
        down=book("0.70"),
        holdings={"Up": Holding(Decimal("10"), Decimal("4.32"))},
    )
    assert strategy.decide(expensive_second_leg) == []


def test_wallet_rebalances_the_light_side_and_stops_when_matched():
    light = view(
        elapsed_seconds=80,
        tte_seconds=220,
        now_ms=50_000,
        up=book("0.40"),
        down=book("0.45"),
        holdings={
            "Up": Holding(Decimal("10"), Decimal("4.2")),
            "Down": Holding(Decimal("20"), Decimal("9.0")),
        },
    )
    assert [item.outcome for item in GaziWallet().decide(light)] == ["Up"]
    matched = view(
        elapsed_seconds=80,
        tte_seconds=220,
        now_ms=60_000,
        up=book("0.40"),
        down=book("0.40"),
        holdings={
            "Up": Holding(Decimal("10"), Decimal("4.2")),
            "Down": Holding(Decimal("10"), Decimal("4.2")),
        },
    )
    assert GaziWallet().decide(matched) == []


def test_wallet_does_not_open_late_or_above_49_cents():
    strategy = GaziWallet()
    assert strategy.decide(view(elapsed_seconds=200, up=book("0.40"))) == []
    assert strategy.decide(view(elapsed_seconds=40, up=book("0.55"), down=book("0.55"))) == []
    assert DoNothing().decide(view()) == []
