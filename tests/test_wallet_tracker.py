from btc_paper.roles.wallet_tracker import classify_positions, suggestion_for, window_minutes


def test_window_minutes_reads_five_and_fifteen():
    assert window_minutes("Bitcoin Up or Down - December 1, 1:55PM-2:00PM ET") == 5
    assert window_minutes("Bitcoin Up or Down - December 1, 3:30PM-3:45PM ET") == 15
    assert window_minutes("no clock") is None


def test_classify_splits_pairs_from_one_sided_bets():
    positions = [
        {"title": "Bitcoin Up or Down - December 1, 1:55PM-2:00PM ET", "outcome": "Up", "avg_price": 0.40, "realized_pnl": 6},
        {"title": "Bitcoin Up or Down - December 1, 1:55PM-2:00PM ET", "outcome": "Down", "avg_price": 0.50, "realized_pnl": -5},
        {"title": "Bitcoin Up or Down - December 1, 2:00PM-2:05PM ET", "outcome": "Up", "avg_price": 0.70, "realized_pnl": -7},
        {"title": "Will it rain?", "outcome": "Yes", "avg_price": 0.2, "realized_pnl": 10},
    ]
    report = classify_positions(positions)
    assert report["btc_markets"] == 2
    assert report["pair_markets"] == 1
    assert report["median_pair_cost"] == 0.90
    assert report["one_sided"] == 1
    assert report["pair_pnl"] == 1
    assert report["one_sided_pnl"] == -7


def test_suggestion_does_not_call_a_small_replay_proven():
    report = {
        "btc_markets": 8,
        "pair_markets": 6,
        "median_pair_cost": 0.96,
        "one_sided": 2,
        "pair_pnl": 40,
        "one_sided_pnl": -10,
    }
    text = suggestion_for(report, {
        "verdict": "Leader-hold replay on our books: 4 markets, P&L 1.20 after taker fees. Not proven. The bar is 30 winning markets.",
    })
    assert "Not proven" in text
    assert "pairs bought under $1" in text
