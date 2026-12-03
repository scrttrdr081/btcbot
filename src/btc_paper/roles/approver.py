"""Risk approver. Every proposed paper order is accepted or rejected here, with a reason.

The approver never forwards an order to the live module. A kill switch or a
stake above the cap rejects the order. The running paper P&L does not. This
desk is searching for a profitable strategy, and the summed result is not an
account balance. When RISK_LIMITS_ENABLED is false the stake cap is not
applied. The kill switch still rejects.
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
        # daily_pnl and losing_days are the running paper result. They do not block.
        return Approval(True, "within the stake cap")
