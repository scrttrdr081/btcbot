from decimal import Decimal

from btc_paper.fair_opt import FairValueOptimized, learn_profile, refresh_profile, trades_from_rows
from btc_paper.strategies_phase2 import FairValue
from btc_paper.types import MarketView, SideBook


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


def _trade(duration, outcome, ask, edge, pnl, tte=100):
    return {
        "duration": duration,
        "outcome": outcome,
        "ask": Decimal(ask),
        "edge": Decimal(edge),
        "tte": tte,
        "pnl": Decimal(pnl),
    }


def test_priors_block_the_slices_fair_value_lost():
    trades = [_trade("5m", "Down", "0.36", "0.05", "-15", tte=40) for _ in range(8)]
    trades += [_trade("15m", "Up", "0.36", "0.12", "-15", tte=400) for _ in range(8)]
    profile = learn_profile(trades)
    assert ("5m", "Down") in profile.blocked
    assert profile.max_edge == Decimal("0.10")
    assert profile.min_tte_5m == 60
    assert profile.min_ask == Decimal("0.40")


def test_eight_winning_trades_remove_a_block():
    trades = [_trade("5m", "Down", "0.36", "0.05", "10") for _ in range(8)]
    profile = learn_profile(trades)
    assert ("5m", "Down") not in profile.blocked


def test_a_losing_ask_band_raises_the_floor():
    trades = [_trade("15m", "Up", "0.32", "0.05", "-15") for _ in range(8)]
    profile = learn_profile(trades)
    assert profile.min_ask == Decimal("0.40")


def test_optimized_skips_the_trade_fair_value_still_takes():
    market = view()
    assert [item.outcome for item in FairValue().decide(market)] == ["Up"]
    assert FairValueOptimized(profile=learn_profile([])).decide(market) == []


def test_optimized_takes_a_modest_15m_edge_and_refuses_5m_down():
    profile = learn_profile([])
    strategy = FairValueOptimized(profile=profile)
    modest = view(
        duration="15m",
        tte_seconds=800,
        spot=Decimal("59963"),
        spot_twap=Decimal("59963"),
        up=book("0.34", "0.36"),
        down=book("0.62", "0.66"),
    )
    taken = strategy.decide(modest)
    assert [item.outcome for item in taken] == ["Up"]
    assert Decimal("0.04") <= taken[0].edge < Decimal("0.10")
    five_down = view(
        duration="5m",
        tte_seconds=90,
        spot=Decimal("59963"),
        spot_twap=Decimal("59963"),
        up=book("0.62", "0.66"),
        down=book("0.34", "0.36"),
    )
    assert strategy.decide(five_down) == []


def test_profile_file_reloads_and_logs_only_when_the_gates_change(tmp_path):
    from btc_paper.db import Database

    db = Database(tmp_path / "paper.sqlite")
    for index in range(8):
        db.conn.execute(
            """
            INSERT INTO positions (
              run_id, strategy, condition_id, duration, outcome, size, notional, fees,
              avg_price, pnl, status, reason, edge
            ) VALUES (
              'live', 'fair_value', ?, '5m', 'Down', '40', '15', '0.2',
              '0.36', '-15', 'settled', 'fair Down p=0.45 ask=0.36 edge=0.050 tte=90s', '0.05'
            )
            """,
            (f"c{index}",),
        )
    db.conn.commit()
    first = refresh_profile(db, tmp_path)
    assert first and "Block 5m Down" in first
    assert refresh_profile(db, tmp_path) is None
    loaded = FairValueOptimized(data_dir=tmp_path).current_profile()
    assert ("5m", "Down") in loaded.blocked
    parsed = trades_from_rows([{
        "strategy": "fair_value",
        "status": "settled",
        "duration": "15m",
        "outcome": "Up",
        "avg_price": "0.36",
        "edge": "0.05",
        "pnl": "4",
        "reason": "fair Up p=0.42 ask=0.36 edge=0.050 tte=400s",
    }])
    assert parsed[0]["ask"] == Decimal("0.36")
    assert parsed[0]["tte"] == 400
