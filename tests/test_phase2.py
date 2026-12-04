from decimal import Decimal
from pathlib import Path

from btc_paper.fills import maker_bid_traded_through, simulate_sell
from btc_paper.metrics import mean_pnl_interval, wilson_interval
from btc_paper.roles.approver import Approver
from btc_paper.risk import RiskConfig
from btc_paper.strategies_phase2 import (
    FairValue,
    FairValueLastCall,
    PairArb,
    ReversalParams,
    ReversalScalp,
)
from btc_paper.types import Holding, MarketView, SideBook


def book(bid, ask, size="100"):
    return SideBook(((Decimal(bid), Decimal(size)),), ((Decimal(ask), Decimal(size)),))


def view(**overrides) -> MarketView:
    base = dict(
        condition_id="c", duration="5m", title="Bitcoin Up or Down",
        tte_seconds=200, elapsed_seconds=40,
        price_to_beat=Decimal("60000"), spot=Decimal("60400"), spot_twap=Decimal("60400"),
        sigma_per_sqrt_s=0.00011, lookback_seconds=60,
        up=book("0.80", "0.82"), down=book("0.07", "0.08"),
        fee_rate=Decimal("0.05"), fee_exponent=Decimal("1"),
        tick=Decimal("0.01"), min_size=Decimal("5"), holdings={}, now_ms=1_000,
    )
    base.update(overrides)
    return MarketView(**base)


def test_sell_hits_bids_down_to_the_limit():
    bids = ((Decimal("0.22"), Decimal("6")), (Decimal("0.18"), Decimal("20")), (Decimal("0.10"), Decimal("50")))
    result = simulate_sell(
        bids, Decimal("30"), Decimal("0.18"),
        fee_rate=Decimal("0.05"), fee_exponent=Decimal("1"), min_size=Decimal("5"),
    )
    assert result.status == "partial"
    assert result.size == Decimal("26")
    assert [leg.price for leg in result.legs] == [Decimal("0.22"), Decimal("0.18")]


def test_maker_does_not_fill_when_the_queue_only_shrinks():
    assert maker_bid_traded_through(Decimal("0.40"), Decimal("0.40"), Decimal("0.42")) is False
    assert maker_bid_traded_through(Decimal("0.40"), Decimal("0.39"), Decimal("0.41")) is True
    assert maker_bid_traded_through(Decimal("0.40"), Decimal("0.41"), Decimal("0.40")) is True


def test_reversal_buys_the_cheap_side_and_then_sells_the_bid():
    params = ReversalParams(z_min=1.0, entry_min=Decimal("0.05"), entry_max=Decimal("0.10"), shares=Decimal("10"))
    strategy = ReversalScalp(params)
    # Spot is well above the open, so Down is the crushed side at 8 cents.
    intents = strategy.decide(view())
    assert [item.outcome for item in intents] == ["Down"]
    assert intents[0].action == "buy"
    assert Decimal("0.05") <= intents[0].max_price <= Decimal("0.10")
    holding = view(
        tte_seconds=40,
        holdings={"Down": Holding(Decimal("10"), Decimal("0.90"))},
        down=book("0.21", "0.24"),
    )
    exit_order = strategy.decide(holding)
    assert exit_order[0].action == "sell"
    assert "take-profit" in exit_order[0].reason


def test_reversal_skips_a_quiet_open():
    quiet = view(spot=Decimal("60010"), spot_twap=Decimal("60010"), down=book("0.48", "0.50"), up=book("0.48", "0.50"))
    assert ReversalScalp(ReversalParams(z_min=1.75)).decide(quiet) == []


def test_fair_value_skips_a_side_the_book_has_marked_dead():
    dead = view(
        spot=Decimal("59000"), spot_twap=Decimal("59000"),
        up=book("0.97", "0.99"), down=book("0.01", "0.02"),
        tte_seconds=80,
    )
    assert FairValue().decide(dead) == []
    live = FairValue().decide(view())
    assert [item.outcome for item in live] == ["Up"]


def test_fair_value_iterations_drop_one_bad_slice_each():
    from btc_paper.strategies_phase2 import FairValueFloor30, FairValueNoChase, FairValueSides

    cheap = view(
        tte_seconds=80,
        up=book("0.74", "0.78"),
        down=book("0.20", "0.22"),
        spot=Decimal("59000"),
        spot_twap=Decimal("59000"),
    )
    parent = FairValue().decide(cheap)
    assert parent and parent[0].outcome == "Down"
    assert FairValueFloor30().decide(cheap) == []
    assert FairValueSides().decide(cheap) == []

    # Spot is far above the strike, so a Down buy would be chasing a lead.
    chase = view(
        duration="15m",
        tte_seconds=200,
        spot=Decimal("60600"),
        spot_twap=Decimal("60600"),
        up=book("0.70", "0.74"),
        down=book("0.24", "0.26"),
    )
    chased = FairValue().decide(chase)
    if chased and chased[0].outcome == "Down":
        assert FairValueNoChase().decide(chase) == []


def test_optimal2_trades_only_the_settled_winner_slices():
    from btc_paper.strategies_phase2 import Optimal215mDown, Optimal215mMakerDown, Optimal2NearStrike

    # 20 dollars above a 60,000 strike is about 3bp. Down at 40 cents has edge.
    near = view(
        duration="15m", tte_seconds=400,
        price_to_beat=Decimal("60000"), spot=Decimal("60020"), spot_twap=Decimal("60020"),
        up=book("0.63", "0.65"), down=book("0.33", "0.35"),
    )
    down = Optimal215mDown().decide(near)
    assert [item.outcome for item in down] == ["Down"]
    assert down[0].max_price <= Decimal("0.60")
    fade = Optimal2NearStrike().decide(near)
    assert [item.outcome for item in fade] == ["Down"]

    # 50bp above the strike is outside both gates.
    far = view(
        duration="15m", tte_seconds=400,
        price_to_beat=Decimal("60000"), spot=Decimal("60300"), spot_twap=Decimal("60300"),
        up=book("0.63", "0.65"), down=book("0.33", "0.35"),
    )
    assert Optimal215mDown().decide(far) == []
    assert Optimal2NearStrike().decide(far) == []

    # 5-minute Up only when spot is just below the strike. A 15m Up fade is not this rule.
    five = view(
        duration="5m", tte_seconds=120,
        price_to_beat=Decimal("60000"), spot=Decimal("59980"), spot_twap=Decimal("59980"),
        up=book("0.30", "0.32"), down=book("0.66", "0.68"),
    )
    assert [item.outcome for item in Optimal2NearStrike().decide(five)] == ["Up"]
    assert Optimal2NearStrike().decide(view(
        duration="15m", tte_seconds=400,
        price_to_beat=Decimal("60000"), spot=Decimal("59980"), spot_twap=Decimal("59980"),
        up=book("0.33", "0.35"), down=book("0.63", "0.65"),
    )) == []

    maker = view(
        duration="15m", tte_seconds=400,
        price_to_beat=Decimal("60000"), spot=Decimal("60020"), spot_twap=Decimal("60020"),
        up=book("0.61", "0.65"), down=book("0.35", "0.39"),
    )
    quote = Optimal215mMakerDown().decide(maker)
    assert len(quote) == 1 and quote[0].outcome == "Down" and quote[0].style == "maker"
    assert Optimal215mMakerDown().decide(view(duration="5m", tte_seconds=120)) == []


def test_profitable_variations_keep_the_original_and_narrow_the_window():
    from btc_paper.strategies_phase2 import (
        FairValue15m,
        FairValueBook,
        LateMomentum,
        LateMomentum15m,
        LateMomentumWide,
    )

    five = view()
    assert FairValue().decide(five)
    assert FairValue15m().decide(five) == []
    assert [item.outcome for item in FairValue15m().decide(view(duration="15m", tte_seconds=400))] == ["Up"]

    thin = view(up=book("0.78", "0.82", "10"))
    assert FairValue().decide(thin)
    assert FairValueBook().decide(thin) == []
    assert FairValueBook().decide(five)

    late = view(tte_seconds=50)
    assert [item.outcome for item in LateMomentum().decide(late)] == ["Up"]
    assert LateMomentum15m().decide(late) == []
    assert LateMomentum().decide(view(tte_seconds=100)) == []
    wider = view(tte_seconds=100, up=book("0.68", "0.70"))
    assert [item.outcome for item in LateMomentumWide().decide(wider)] == ["Up"]


def test_last_call_waits_for_the_late_window():
    early_5m = view(duration="5m", tte_seconds=180)
    assert FairValue().decide(early_5m)
    assert FairValueLastCall().decide(early_5m) == []
    late_5m = FairValueLastCall().decide(view(duration="5m", tte_seconds=90))
    assert [item.outcome for item in late_5m] == ["Up"]
    assert late_5m[0].reason.startswith("last call ")
    assert FairValueLastCall().decide(view(duration="5m", tte_seconds=15)) == []

    early_15m = view(duration="15m", tte_seconds=400)
    assert FairValueLastCall().decide(early_15m) == []
    late_15m = FairValueLastCall().decide(view(duration="15m", tte_seconds=240))
    assert [item.outcome for item in late_15m] == ["Up"]
    held = view(
        duration="15m",
        tte_seconds=200,
        holdings={"Up": Holding(Decimal("10"), Decimal("8"))},
    )
    assert FairValueLastCall().decide(held) == []


def test_pair_arb_requires_fees_under_a_dollar():
    cheap = view(up=book("0.40", "0.42"), down=book("0.40", "0.42"))
    intents = PairArb().decide(cheap)
    assert len(intents) == 2
    rich = view(up=book("0.52", "0.55"), down=book("0.50", "0.53"))
    assert PairArb().decide(rich) == []


def test_wilson_interval_is_wide_on_a_small_sample():
    low, high = wilson_interval(2, 3)
    assert high - low > 0.4
    assert wilson_interval(0, 0) is None
    mean = mean_pnl_interval([Decimal("1"), Decimal("-1"), Decimal("1")])
    assert mean[0] < 0 < mean[1]


def test_approver_rejects_stake_and_live_actions(tmp_path: Path):
    approver = Approver(RiskConfig(True, Decimal("25"), Decimal("100"), False, 3))
    assert approver.review(Decimal("10"), Decimal("0"), 0, "buy").approved
    assert approver.review(Decimal("10"), Decimal("-500"), 9, "buy").approved
    assert approver.review(Decimal("40"), Decimal("0"), 0, "buy").approved is False
    assert approver.review(Decimal("1"), Decimal("0"), 0, "live").approved is False
    off = Approver(RiskConfig(False, Decimal("25"), Decimal("100"), True, 3))
    assert off.review(Decimal("1"), Decimal("0"), 0, "buy").approved is False
