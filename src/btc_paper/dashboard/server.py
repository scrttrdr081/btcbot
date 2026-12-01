"""Auto-refreshing desk. Reads SQLite. Places nothing."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

from btc_paper.config import Settings
from btc_paper.db import Database
from btc_paper.live import live_trading_enabled
from btc_paper.metrics import combine_positions, summarize
from btc_paper.strategies import build_strategies

HTML = (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")


def _d(value: object) -> str:
    if value is None or value == "":
        return ""
    return format(Decimal(str(value)), "f")


def _age(updated_ms: int | None, now_ms: int) -> float | None:
    if not updated_ms:
        return None
    return round((now_ms - int(updated_ms)) / 1000, 1)


def build_payload(db: Database, run_id: str) -> dict:
    now_ms = int(time.time() * 1000)
    now_s = now_ms / 1000
    today = datetime.now(timezone.utc).date().isoformat()
    strategies = build_strategies()
    positions = db.positions(run_id)
    results = combine_positions(positions)
    latest = {row["condition_id"]: row for row in db.latest_snapshots()}
    markets = []
    for row in db.conn.execute(
        "SELECT * FROM markets WHERE start_ts <= ? AND end_ts >= ? ORDER BY duration",
        (now_s + 5, now_s - 5),
    ):
        snap = latest.get(row["condition_id"], {})
        beat = row["price_to_beat"]
        spot = snap.get("spot")
        basis = None
        if beat and spot:
            basis = format(Decimal(spot) - Decimal(beat), "f")
        markets.append({
            "duration": row["duration"],
            "title": row["title"],
            "slug": row["slug"],
            "tte": None if not row["end_ts"] else round(row["end_ts"] - now_s, 1),
            "price_to_beat": beat,
            "final_price": row["final_price"],
            "winner": row["winner"],
            "spot": spot,
            "spot_twap": snap.get("spot_twap"),
            "spot_source": snap.get("spot_source"),
            "basis": basis,
            "up_bid": snap.get("up_bid"),
            "up_ask": snap.get("up_ask"),
            "up_ask_sz": snap.get("up_ask_sz"),
            "down_bid": snap.get("down_bid"),
            "down_ask": snap.get("down_ask"),
            "down_ask_sz": snap.get("down_ask_sz"),
            "book_age_s": _age(snap.get("ts_ms"), now_ms),
            "resolution_source": row["resolution_source"],
            "fee_rate": row["fee_rate"],
            "lookback": row["lookback_seconds"],
        })
    groups = []
    for strategy in strategies:
        for duration in ("5m", "15m", "all"):
            chosen = [
                item for item in results
                if item.strategy == strategy.name and (duration == "all" or item.duration == duration)
            ]
            summary = summarize(chosen, today)
            groups.append({
                "strategy": strategy.name,
                "label": strategy.label,
                "blurb": strategy.blurb,
                "duration": duration,
                "trades": summary.trades,
                "wins": summary.wins,
                "win_rate": summary.win_rate,
                "total_pnl": format(summary.total_pnl, "f"),
                "today_pnl": format(summary.today_pnl, "f"),
                "fees": format(summary.fees, "f"),
                "avg_edge": None if summary.avg_edge is None else format(summary.avg_edge, "f"),
                "max_drawdown": format(summary.max_drawdown, "f"),
                "sharpe": summary.sharpe,
                "sharpe_note": summary.sharpe_note,
                "curve": summary.curve,
            })
    open_rows = []
    for row in db.open_positions(run_id):
        snap = latest.get(row["condition_id"], {})
        bid = snap.get("up_bid") if row["outcome"] == "Up" else snap.get("down_bid")
        mark = None
        if bid:
            mark = format(Decimal(row["size"]) * Decimal(bid) - Decimal(row["notional"]) - Decimal(row["fees"]), "f")
        open_rows.append({
            "strategy": row["strategy"],
            "duration": row["duration"],
            "title": row["title"],
            "outcome": row["outcome"],
            "size": row["size"],
            "avg_price": row["avg_price"],
            "fees": row["fees"],
            "reason": row["reason"],
            "mark": mark,
        })
    health = []
    for row in db.health():
        health.append({
            "component": row["component"],
            "status": row["status"],
            "detail": row["detail"],
            "age_s": _age(row["updated_ms"], now_ms),
        })
    return {
        "now": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "run_id": run_id,
        "runs": db.run_ids(),
        "live_trading": live_trading_enabled(),
        "orders_sent": False,
        "snapshots_per_minute": db.snapshot_count_since(now_ms - 60_000),
        "risk": {
            "enabled": Settings.from_env().risk_limits_enabled,
            "kill_switch": Settings.from_env().kill_switch,
            "max_stake": str(Settings.from_env().max_stake_usdc),
            "max_daily_loss": str(Settings.from_env().max_daily_loss_usdc),
        },
        "health": health,
        "markets": markets,
        "groups": groups,
        "open_positions": open_rows,
        "recent": db.recent_fills(run_id, 24),
    }


def create_app(db: Database | None = None) -> FastAPI:
    settings = Settings.from_env()
    database = db or Database(settings.db_path)
    app = FastAPI(title="BTC paper desk", docs_url=None, redoc_url=None)

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return HTML

    @app.get("/api/desk")
    def desk(run: str = "live") -> JSONResponse:
        return JSONResponse(build_payload(database, run))

    return app


def main() -> None:
    import uvicorn

    settings = Settings.from_env()
    uvicorn.run(
        create_app(),
        host=settings.dashboard_host,
        port=settings.dashboard_port,
        log_level="info",
    )
