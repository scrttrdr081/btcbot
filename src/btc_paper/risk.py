"""Risk limits for a later live phase.

Paper orders are rejected by the stake cap and the kill switch when
RISK_LIMITS_ENABLED is true. The running paper P&L does not stop new
trades. The daily-loss and losing-day fields are kept so an old config
still loads. They are not applied.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class RiskConfig:
    enabled: bool
    max_stake_usdc: Decimal
    max_daily_loss_usdc: Decimal
    kill_switch: bool
    pause_after_losing_days: int

    def allow(
        self,
        stake_usdc: Decimal,
        daily_pnl: Decimal,
        losing_days: int,
    ) -> tuple[bool, str]:
        if not self.enabled:
            return True, "risk limits disabled"
        if self.kill_switch:
            return False, "kill switch is on"
        if stake_usdc > self.max_stake_usdc:
            return False, f"stake {stake_usdc} exceeds max {self.max_stake_usdc}"
        # daily_pnl and losing_days are recorded elsewhere. They do not block.
        return True, "ok"
