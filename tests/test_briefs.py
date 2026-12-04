from btc_paper.briefs import line, paragraph, rank_lines


def test_line_keeps_only_the_ranking_fields():
    text = line({
        "strategy": "fair_value",
        "trades": 157,
        "mean_pnl": 1.259,
        "win_rate": 0.57,
        "recent_pnl": -0.237,
        "status": "paper",
        "verdict": "keep",
        "suggestion": "a long note that must not appear",
        "total_pnl": 197.6,
    })
    assert text == (
        "fair_value n=157 exp=+1.259 wr=57% last50=-0.237 paper "
        "keep size, not eligible until 150 with a positive last 50"
    )
    assert "197" not in text
    assert "long note" not in text


def test_rank_lines_skip_strategies_under_150():
    rows = [
        {"strategy": "fair_value", "trades": 157, "mean_pnl": 1.2, "recent_pnl": -0.2, "verdict": "keep"},
        {"strategy": "moonshot", "trades": 12, "mean_pnl": -1.0, "recent_pnl": None, "verdict": "collect"},
    ]
    ranked = rank_lines(rows)
    assert ranked == ["fair_value n=157 exp=+1.200 last50=-0.200 keep"]
    assert paragraph(rows).startswith("State: fair_value ")
