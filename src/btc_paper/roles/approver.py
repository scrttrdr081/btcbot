"""Risk approver. Every proposed paper order is accepted or rejected here, with a reason.

The approver never forwards an order to the live module. A kill switch, a
stake above the cap, a daily loss past the cap, or three losing days reject
the order. When RISK_LIMITS_ENABLED is false the numeric caps are not applied,
and the log says so. The kill switch still rejects.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from btc_paper.risk import RiskConfig


@dataclass(frozen=True)
class Approval:
    approved: bool
    reason: str


class Approver:
    def __init__(self, limits: RiskConfig) -> None:
        self.limits = limits

    def review(
        self,
        stake_usdc: Decimal,
        daily_pnl: Decimal,
        losing_days: int,
        action: str,
    ) -> Approval:
        if action not in {"buy", "sell"}:
            return Approval(False, "only paper buy and sell are allowed; live routing is disabled")
        if self.limits.kill_switch:
            return Approval(False, "kill switch is on")
        if not self.limits.enabled:
            return Approval(True, "approved; numeric limits are not enforced")
        if stake_usdc > self.limits.max_stake_usdc:
            return Approval(
                False,
                f"stake {stake_usdc:.2f} exceeds max {self.limits.max_stake_usdc}",
            )
        if daily_pnl <= -self.limits.max_daily_loss_usdc:
            return Approval(False, "max daily loss reached")
        if losing_days >= self.limits.pause_after_losing_days:
            return Approval(False, f"{losing_days} losing days in a row")
        return Approval(True, "within stake, daily loss, and losing-day limits")
