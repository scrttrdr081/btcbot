"""Risk limits for a later live phase.

Phase 1 leaves them off. The collector records the config and the dashboard
shows it. Paper orders are rejected by these checks only when
RISK_LIMITS_ENABLED is true. The three-losing-day pause is the rule in the
Gazi post's Risk bot; it is wired here and still disabled by default.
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
        if daily_pnl <= -self.max_daily_loss_usdc:
            return False, "max daily loss reached"
        if losing_days >= self.pause_after_losing_days:
            return False, f"{losing_days} losing days in a row"
        return True, "ok"
