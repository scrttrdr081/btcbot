"""Live order routing. Disabled in phase 1.

This module does not import a trading client and does not build or sign
orders. `submit_live_order` raises before any network call.

A later phase would use the official Python client (`polymarket-client`,
`AsyncSecureClient.create`) or `py-clob-client-v2`. Credentials, all via the
environment, never a file in the repo:

  POLYMARKET_PRIVATE_KEY     signer key
  POLYMARKET_FUNDER          deposit / proxy wallet that holds USDC
  POLYMARKET_SIGNATURE_TYPE  0 EOA, 1 email proxy, 2 Safe, 3 deposit wallet
  POLYMARKET_API_KEY         optional if the client derives them
  POLYMARKET_API_SECRET
  POLYMARKET_API_PASSPHRASE
  CHAINLINK_API_KEY          only for the PolyBolt Chainlink TWAP stream

Polymarket International refuses US persons. This module will not add a
geo workaround. Polymarket US is a separate exchange with a different fee
schedule; these 5m/15m markets were read from the international Gamma API.

Even if LIVE_TRADING_ENABLED=true, phase 1 raises NotImplementedError.
"""

from __future__ import annotations

import os


class LiveTradingDisabled(RuntimeError):
    pass


def live_trading_enabled() -> bool:
    return os.environ.get("LIVE_TRADING_ENABLED", "false").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def submit_live_order(*_args: object, **_kwargs: object) -> None:
    """Refuse to place an order. There is no success path."""
    if not live_trading_enabled():
        raise LiveTradingDisabled(
            "LIVE_TRADING_ENABLED is not true. Phase 1 does not place orders."
        )
    raise NotImplementedError(
        "Phase 1 has no live order path. Set the flag does not enable trading; "
        "the client is intentionally not called."
    )
