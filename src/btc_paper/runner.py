"""Collector plus paper session. Does not place live orders."""

from __future__ import annotations

import asyncio
import json
import logging
import signal
import time
from decimal import Decimal

from btc_paper.collector import Collector, TrackedMarket
from btc_paper.config import Settings
from btc_paper.db import Database
from btc_paper.engine import PaperSession, make_view
from btc_paper.live import live_trading_enabled
from btc_paper.metrics import combine_positions, daily_pnl, losing_day_streak
from btc_paper.registry import active_strategies, sync_registry
from btc_paper.risk import RiskConfig
from btc_paper.roles.approver import Approver
from btc_paper.roles.setup_grader import SetupGrader
from btc_paper.strategies import build_strategies
from btc_paper.types import Holding

log = logging.getLogger("btc_paper")


def _market_row(market: TrackedMarket, now_ms: int) -> dict:
    return {
        "condition_id": market.condition_id,
        "event_id": market.event_id,
        "slug": market.slug,
        "title": market.title,
        "duration": market.duration,
        "up_token": market.up_token,
        "down_token": market.down_token,
        "start_ts": market.start_ts,
        "end_ts": market.end_ts,
        "tick": format(market.tick, "f"),
        "min_size": format(market.min_size, "f"),
        "fee_rate": format(market.fee_rate, "f"),
        "fee_exponent": format(market.fee_exponent, "f"),
        "lookback_seconds": market.lookback_seconds,
        "resolution_source": market.resolution_source,
        "price_to_beat": None if market.price_to_beat is None else format(market.price_to_beat, "f"),
        "final_price": None if market.final_price is None else format(market.final_price, "f"),
        "winner": market.winner,
        "closed": 1 if market.closed else 0,
        "updated_ms": now_ms,
    }


def _holdings(rows: list[dict], strategy: str, condition_id: str) -> dict[str, Holding]:
    found: dict[str, Holding] = {}
    for row in rows:
        if row["strategy"] == strategy and row["condition_id"] == condition_id:
            found[row["outcome"]] = Holding(Decimal(row["size"]), Decimal(row["notional"]) + Decimal(row["fees"]))
    return found


async def _loop(settings: Settings, db: Database, collector: Collector) -> None:
    from btc_paper.iterations import attach_iterations
    from btc_paper.research_setups import load_research_setups
    db.backfill_journal()
    from btc_paper.context import backfill_trade_context
    backfill_trade_context(db)
    strategies = attach_iterations(db, build_strategies(settings.paper_stake_usdc, settings.data_dir))
    strategies.extend(load_research_setups(db))
    sync_registry(db, strategies, "runner start")
    from btc_paper.experiments import REPLACED_IDLE
    for name in REPLACED_IDLE:
        db.set_strategy_status(
            name, "retired",
            "Replaced. It never took a trade. The slot now runs a variation of a model that has made money.",
            int(time.time() * 1000),
        )
    strategies = active_strategies(db, strategies)
    approver = Approver(RiskConfig(
        enabled=settings.risk_limits_enabled,
        max_stake_usdc=settings.max_stake_usdc,
        max_daily_loss_usdc=settings.max_daily_loss_usdc,
        kill_switch=settings.kill_switch,
        pause_after_losing_days=settings.pause_after_losing_days,
    ))
    session = PaperSession(
        db, "live", settings.paper_latency_ms, approver,
        grader=SetupGrader(db, settings.max_stake_usdc),
    )
    session._versions = {strategy.name: str(getattr(strategy, "version", "1")) for strategy in strategies}
    last_prune = 0.0
    last_reload = 0.0
    last_learn = 0.0
    eval_clock: dict = {}
    while not collector._stop.is_set():
        started = time.time()
        now_ms = int(started * 1000)
        if started - last_learn >= 180:
            from btc_paper.cadence import budget_open, consume_budget

            if budget_open(db, "fair_opt", now_ms):
                try:
                    from btc_paper.fair_opt import refresh_profile
                    note = refresh_profile(db, settings.data_dir)
                    consume_budget(db, "fair_opt", now_ms)
                    if note:
                        db.add_research(now_ms, "fair_opt", "Fair value optimized", note)
                        log.info("fair value optimized %s", note)
                except Exception:
                    log.exception("fair value optimized profile failed")
            last_learn = started
        if started - last_reload >= 180:
            # The evolver turns a candidate on by writing status=paper.
            # Pick that up without a restart, and drop anything it retired.
            from btc_paper.iterations import attach_iterations
            from btc_paper.research_setups import load_research_setups
            strategies = attach_iterations(db, build_strategies(settings.paper_stake_usdc, settings.data_dir))
            strategies.extend(load_research_setups(db))
            strategies = active_strategies(db, strategies)
            session._versions = {strategy.name: str(getattr(strategy, "version", "1")) for strategy in strategies}
            last_reload = started
        try:
            _tick(settings, db, collector, strategies, session, now_ms, eval_clock)
            db.set_health("paper", "ok", "live routing off", now_ms)
        except Exception as exc:
            log.exception("paper tick failed")
            db.set_health("paper", "down", str(exc), now_ms)
        for component, (status, detail) in collector.health.items():
            db.set_health(component, status, detail, now_ms)
        if started - last_prune > 600:
            cutoff = now_ms - settings.snapshot_retention_hours * 3600 * 1000
            removed = db.prune_snapshots(cutoff)
            if removed:
                log.info("pruned %s old snapshots", removed)
            last_prune = started
        elapsed = time.time() - started
        await asyncio.sleep(max(0.05, settings.snapshot_interval_ms / 1000 - elapsed))


def _touch(market) -> tuple:
    return (market.up.bid, market.up.ask, market.down.bid, market.down.ask)


def _tick(settings, db, collector, strategies, session, now_ms: int, eval_clock: dict) -> None:
    from btc_paper.clock import mst_day

    today = mst_day()
    results = combine_positions(db.positions("live"))
    days = daily_pnl(results)
    session.daily_pnl = days.get(today, Decimal("0"))
    session.losing_days = losing_day_streak(days, today)
    books = collector.books()
    session.fill_due(now_ms, books)
    rows = db.open_positions("live")
    for market in list(collector.markets.values()):
        db.upsert_market(_market_row(market, now_ms))
    for row in db.conn.execute(
        "SELECT condition_id, winner, slug, duration FROM markets WHERE winner IS NOT NULL AND winner != ''"
    ):
        settled = db.settle(row["condition_id"], row["winner"], now_ms, "live")
        if settled:
            log.info("settled %s %s as %s", row["duration"], row["slug"], row["winner"])
    now_s = now_ms / 1000
    opened = {
        (row["strategy"], row["condition_id"])
        for row in db.conn.execute(
            """
            SELECT strategy, condition_id FROM orders
            WHERE run_id='live' AND COALESCE(action, 'buy')='buy'
              AND status IN ('pending', 'filled', 'partial')
            """
        )
    }
    for market in list(collector.markets.values()):
        if not (market.start_ts - 5 <= now_s <= market.end_ts + 15):
            continue
        if market.book_ms <= 0 or now_ms - market.book_ms > 15_000:
            continue
        _record_snapshot(db, collector, market, now_ms)
        if market.closed or not (market.start_ts <= now_s < market.end_ts):
            continue
        from btc_paper.cadence import should_evaluate

        held = any(row["condition_id"] == market.condition_id for row in rows)
        if not should_evaluate(
            eval_clock, market.condition_id, _touch(market), collector.spot.price, held, now_ms,
        ):
            continue
        sibling = _sibling(collector, market, now_s)
        for strategy in strategies:
            view = make_view(
                market,
                collector.spot.price,
                collector.spot.twap(now_ms, market.lookback_seconds),
                collector.spot.sigma(settings.vol_prior_annual),
                collector.spot.source,
                _holdings(rows, strategy.name, market.condition_id),
                now_ms,
                sibling_duration=sibling[0],
                sibling_up_mid=sibling[1],
                sibling_tte=sibling[2],
                opened=(strategy.name, market.condition_id) in opened,
            )
            intents = strategy.decide(view)
            if intents:
                session.submit(view, strategy.name, strategy.repeatable, intents, now_ms)
                rows = db.open_positions("live")


def _sibling(collector: Collector, market: TrackedMarket, now_s: float):
    other = "5m" if market.duration == "15m" else "15m"
    for candidate in collector.markets.values():
        if candidate.duration != other or candidate.closed:
            continue
        if not (candidate.start_ts <= now_s < candidate.end_ts):
            continue
        if candidate.up.bid is None or candidate.up.ask is None:
            continue
        mid = (candidate.up.bid + candidate.up.ask) / 2
        return other, mid, candidate.end_ts - now_s
    return None, None, None


def _record_snapshot(db: Database, collector: Collector, market: TrackedMarket, now_ms: int) -> None:
    spot = collector.spot
    twap = spot.twap(now_ms, market.lookback_seconds)
    book = {
        "up": {"bids": [[str(p), str(s)] for p, s in market.up.bids], "asks": [[str(p), str(s)] for p, s in market.up.asks]},
        "down": {"bids": [[str(p), str(s)] for p, s in market.down.bids], "asks": [[str(p), str(s)] for p, s in market.down.asks]},
    }
    db.insert_snapshot({
        "ts_ms": now_ms,
        "condition_id": market.condition_id,
        "duration": market.duration,
        "tte_seconds": market.end_ts - now_ms / 1000,
        "price_to_beat": None if market.price_to_beat is None else format(market.price_to_beat, "f"),
        "spot": None if spot.price is None else format(spot.price, "f"),
        "spot_source": spot.source,
        "spot_twap": None if twap is None else f"{twap:.4f}",
        "sigma": f"{spot.sigma(collector.settings.vol_prior_annual):.8f}",
        "up_bid": None if market.up.bid is None else format(market.up.bid, "f"),
        "up_ask": None if market.up.ask is None else format(market.up.ask, "f"),
        "up_bid_sz": format(market.up.bid_size, "f"),
        "up_ask_sz": format(market.up.ask_size, "f"),
        "down_bid": None if market.down.bid is None else format(market.down.bid, "f"),
        "down_ask": None if market.down.ask is None else format(market.down.ask, "f"),
        "down_bid_sz": format(market.down.bid_size, "f"),
        "down_ask_sz": format(market.down.ask_size, "f"),
        "book_json": json.dumps(book),
    })


def main() -> None:
    from btc_paper.clock import configure_logging
    configure_logging()
    settings = Settings.from_env()
    if live_trading_enabled():
        log.warning(
            "LIVE_TRADING_ENABLED is set, but this build will not place orders. "
            "The flag does not turn trading on."
        )
    else:
        log.info("live trading off")
    db = Database(settings.db_path)
    collector = Collector(settings)
    collector.resolution_db = db
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    def _stop(*_args: object) -> None:
        collector.stop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _stop)
        except NotImplementedError:
            signal.signal(sig, lambda *_: _stop())
    try:
        loop.run_until_complete(asyncio.gather(collector.run(), _loop(settings, db, collector)))
    finally:
        collector.stop()
        db.close()
        loop.close()


if __name__ == "__main__":
    main()
