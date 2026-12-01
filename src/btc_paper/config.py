"""Runtime settings. Secrets are never read here; phase 1 has none."""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path


def _env(name: str, default: str) -> str:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip()


def _flag(name: str, default: str = "false") -> bool:
    return _env(name, default).lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    snapshot_interval_ms: int
    paper_latency_ms: int
    paper_stake_usdc: Decimal
    book_levels: int
    snapshot_retention_hours: int
    dashboard_host: str
    dashboard_port: int
    dashboard_password: str
    live_trading_enabled: bool
    risk_limits_enabled: bool
    max_stake_usdc: Decimal
    max_daily_loss_usdc: Decimal
    kill_switch: bool
    pause_after_losing_days: int
    gamma_url: str
    clob_http_url: str
    clob_ws_url: str
    coinbase_ws_url: str
    kraken_ticker_url: str
    vol_prior_annual: float

    @property
    def db_path(self) -> Path:
        return self.data_dir / "paper.sqlite"

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            data_dir=Path(_env("DATA_DIR", "data")).expanduser(),
            snapshot_interval_ms=int(_env("SNAPSHOT_INTERVAL_MS", "1000")),
            paper_latency_ms=int(_env("PAPER_LATENCY_MS", "250")),
            paper_stake_usdc=Decimal(_env("PAPER_STAKE_USDC", "15")),
            book_levels=int(_env("BOOK_LEVELS", "8")),
            snapshot_retention_hours=int(_env("SNAPSHOT_RETENTION_HOURS", "336")),
            dashboard_host=_env("DASHBOARD_HOST", "0.0.0.0"),
            dashboard_port=int(_env("DASHBOARD_PORT", "8741")),
            dashboard_password=_env("DASHBOARD_PASSWORD", ""),
            live_trading_enabled=_flag("LIVE_TRADING_ENABLED"),
            risk_limits_enabled=_flag("RISK_LIMITS_ENABLED", "true"),
            max_stake_usdc=Decimal(_env("MAX_STAKE_USDC", "25")),
            max_daily_loss_usdc=Decimal(_env("MAX_DAILY_LOSS_USDC", "100")),
            kill_switch=_flag("KILL_SWITCH"),
            pause_after_losing_days=int(_env("PAUSE_AFTER_LOSING_DAYS", "3")),
            gamma_url=_env("GAMMA_URL", "https://gamma-api.polymarket.com").rstrip("/"),
            clob_http_url=_env("CLOB_HTTP_URL", "https://clob.polymarket.com").rstrip("/"),
            clob_ws_url=_env(
                "CLOB_WS_URL", "wss://ws-subscriptions-clob.polymarket.com/ws/market"
            ),
            coinbase_ws_url=_env(
                "COINBASE_WS_URL", "wss://ws-feed.exchange.coinbase.com"
            ),
            kraken_ticker_url=_env(
                "KRAKEN_TICKER_URL",
                "https://api.kraken.com/0/public/Ticker?pair=XBTUSD",
            ),
            vol_prior_annual=float(_env("VOL_PRIOR_ANNUAL", "0.60")),
        )
