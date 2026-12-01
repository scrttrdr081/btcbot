from decimal import Decimal

from btc_paper.metrics import (
    MarketResult,
    combine_positions,
    max_drawdown,
    settle_leg,
    sharpe_like,
    summarize,
)


def test_settle_winner_and_loser_include_fees():
    payout, pnl = settle_leg(Decimal("10"), Decimal("4"), Decimal("0.12"), "Up", "Up")
    assert payout == Decimal("10")
    assert pnl == Decimal("5.88")
    payout, pnl = settle_leg(Decimal("10"), Decimal("4"), Decimal("0.12"), "Up", "Down")
    assert payout == Decimal("0")
    assert pnl == Decimal("-4.12")


def test_drawdown_is_peak_to_trough():
    assert max_drawdown([Decimal("5"), Decimal("-3"), Decimal("-4")]) == Decimal("7")


def test_pair_is_one_market_not_two_wins():
    rows = [
        {
            "strategy": "gazi_wallet", "condition_id": "m", "duration": "5m",
            "status": "settled", "outcome": "Up", "winner": "Up",
            "size": "10", "notional": "4", "fees": "0.12", "pnl": "5.88",
            "edge": "0.03", "closed_ms": 2_000,
        },
        {
            "strategy": "gazi_wallet", "condition_id": "m", "duration": "5m",
            "status": "settled", "outcome": "Down", "winner": "Up",
            "size": "10", "notional": "4.5", "fees": "0.12", "pnl": "-4.62",
            "edge": "0.03", "closed_ms": 2_000,
        },
    ]
    combined = combine_positions(rows)
    assert len(combined) == 1
    assert combined[0].pnl == Decimal("1.26")
    assert combined[0].fees == Decimal("0.24")
    summary = summarize(combined, today="2026-12-01")
    assert summary.trades == 1
    assert summary.wins == 1
    assert summary.total_pnl == Decimal("1.26")


def test_sharpe_needs_two_different_days():
    value, note = sharpe_like([Decimal("1")])
    assert value is None
    flat, note = sharpe_like([Decimal("2"), Decimal("2")])
    assert flat is None
    assert "no variation" in note
    score, note = sharpe_like([Decimal("2"), Decimal("-1"), Decimal("2")])
    assert score is not None
    assert score > 0


def test_summary_curve_starts_at_zero():
    results = [
        MarketResult("s", "5m", "a", 1_000, Decimal("3"), Decimal("0.1"), Decimal("0.02"), 1, True),
        MarketResult("s", "5m", "b", 2_000, Decimal("-1"), Decimal("0.1"), None, 1, False),
    ]
    summary = summarize(results, today="2026-12-01")
    assert summary.curve[0]["equity"] == "0"
    assert summary.curve[-1]["equity"] == "2"
    assert summary.max_drawdown == Decimal("1")
    assert summary.avg_edge == Decimal("0.02")
