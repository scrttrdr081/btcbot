"""Rough probability that the window's ending TWAP finishes at or above the open.

Settlement is Chainlink's BTC/USD 60-second TWAP at the end versus the same
TWAP at the start (price to beat). A tie resolves Up. We do not have the
Chainlink stream (PolyBolt requires credentials), so the caller passes an
exchange proxy. The model is a zero-drift normal on the log-distance, with
the variance shrunk once part of the ending average is already in the past.
"""

from __future__ import annotations

import math

SECONDS_PER_YEAR = 365.25 * 24 * 3600


def prior_sigma_per_sqrt_second(annual_vol: float = 0.60) -> float:
    return annual_vol / math.sqrt(SECONDS_PER_YEAR)


def normal_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def p_finish_up(
    spot: float,
    strike: float,
    sigma_per_sqrt_s: float,
    tte_seconds: float,
    lookback_seconds: float,
) -> float:
    """P(ending TWAP >= strike). Tie (spot == strike at expiry) counts as Up."""
    if spot <= 0 or strike <= 0:
        return 0.5
    if tte_seconds <= 0.05:
        return 1.0 if spot >= strike else 0.0
    lookback = max(float(lookback_seconds), 1.0)
    if tte_seconds >= lookback:
        # Center of the ending window is lookback/2 before the close.
        tau = max(tte_seconds - lookback / 2.0, 1.0)
    else:
        # Only the still-open fraction of the ending TWAP can move.
        tau = max((tte_seconds / lookback) ** 2 * (tte_seconds / 3.0), 1e-6)
    sigma = max(float(sigma_per_sqrt_s), 1e-8)
    distance = math.log(spot / strike) / (sigma * math.sqrt(tau))
    distance = max(-12.0, min(12.0, distance))
    return normal_cdf(distance)


def blended_sigma(sample: float | None, sample_n: int, annual_prior: float = 0.60) -> float:
    prior = prior_sigma_per_sqrt_second(annual_prior)
    if sample is None or sample_n <= 0:
        return prior
    weight = min(1.0, sample_n / 120.0)
    return math.sqrt(weight * sample * sample + (1.0 - weight) * prior * prior)


def realized_sigma(ticks: list[tuple[int, float]]) -> tuple[float | None, int]:
    """Stdev of 1-second log returns. Returns (sigma per sqrt-second, n)."""
    if len(ticks) < 2:
        return None, 0
    by_sec: dict[int, float] = {}
    for ts_ms, price in ticks:
        if price > 0:
            by_sec[ts_ms // 1000] = price
    secs = sorted(by_sec)
    returns: list[float] = []
    for left, right in zip(secs, secs[1:]):
        if right != left + 1:
            continue
        returns.append(math.log(by_sec[right] / by_sec[left]))
    if len(returns) < 20:
        return None, len(returns)
    mean = sum(returns) / len(returns)
    var = sum((item - mean) ** 2 for item in returns) / (len(returns) - 1)
    return math.sqrt(max(var, 0.0)), len(returns)


def trailing_twap(ticks: list[tuple[int, float]], now_ms: int, window_ms: int) -> float | None:
    """Time-weighted average of an exchange print. Not the Chainlink TWAP."""
    if not ticks or window_ms <= 0:
        return None
    start = now_ms - window_ms
    carry: float | None = None
    for ts_ms, price in ticks:
        if ts_ms <= start and price > 0:
            carry = price
        elif ts_ms > start:
            break
    in_window = [(ts_ms, price) for ts_ms, price in ticks if start < ts_ms <= now_ms and price > 0]
    if carry is None:
        if not in_window:
            return None
        carry = in_window[0][1]
        start = in_window[0][0]
    acc = 0.0
    prev_t = start
    prev_p = carry
    for ts_ms, price in in_window:
        acc += prev_p * (ts_ms - prev_t)
        prev_t = ts_ms
        prev_p = price
    acc += prev_p * (now_ms - prev_t)
    span = now_ms - start
    if span <= 0:
        return None
    return acc / span
