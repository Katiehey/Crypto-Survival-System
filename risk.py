"""
risk.py — Position sizing, kill switch, and runtime risk state management.

Handles:
- Position size calculation (using Binance minimum for small accounts)
- Kill switch (file-based for manual override + drawdown-triggered)
- Daily reset logic
- Cooldown tracking
"""

import json
import logging
import os
from datetime import datetime, timezone, date
from pathlib import Path

import config

logger = logging.getLogger(__name__)


class RiskEngine:
    """
    Central risk state. Lives in memory during a session; persists to DB on trade events.
    """

    def __init__(self, starting_balance: float = None):
        bal = starting_balance or config.STARTING_CAPITAL
        self.peak_balance        = bal
        self.current_balance     = bal
        self.open_pnl            = 0.0   # unrealised PnL of an open position (trend_filter)
        self.daily_start_balance = bal
        self._daily_date         = date.today()
        self.consecutive_losses  = 0
        self.trades_today        = 0
        self.last_loss_time: datetime | None = None
        self.kill_reason         = ""
        self.kill_switch         = self._load_kill_switch()

    # ─── State snapshot for agents ───────────────────────────────────────────

    def state(self) -> dict:
        """Return a snapshot of current risk metrics for agent consumption."""
        self._maybe_daily_reset()
        return {
            "peak_balance":        self.peak_balance,
            "current_balance":     self.current_balance,
            "daily_start_balance": self.daily_start_balance,
            "consecutive_losses":  self.consecutive_losses,
            "trades_today":        self.trades_today,
            "last_loss_time":      self.last_loss_time,
            "kill_switch":         self.kill_switch,
        }

    # ─── Position sizing ──────────────────────────────────────────────────────

    def position_size_usdt(self) -> float:
        """
        For small accounts (<$100): always use Binance minimum order (~$11).
        For larger accounts: use MAX_RISK_PER_TRADE % of balance.
        """
        risk_based = self.current_balance * config.MAX_RISK_PER_TRADE
        if self.current_balance < 100:
            size = config.MIN_ORDER_USDT
        else:
            size = max(risk_based, config.MIN_ORDER_USDT)
        size = round(min(size, self.current_balance * 0.95), 2)
        pct_of_balance = size / self.current_balance if self.current_balance > 0 else 0
        if pct_of_balance > 0.15:
            logger.warning(
                f"Position size ${size:.2f} is {pct_of_balance:.0%} of balance "
                f"${self.current_balance:.2f} — Binance minimum forces outsized risk "
                f"(target was {config.MAX_RISK_PER_TRADE:.1%})"
            )
        return size

    # ─── Trade result recording ───────────────────────────────────────────────

    def record_trade(self, pnl_usdt: float):
        """Call after every closed trade with the net PnL (positive = profit)."""
        self.current_balance += pnl_usdt
        self.open_pnl         = 0.0
        self.peak_balance     = max(self.peak_balance, self.current_balance)
        self.trades_today    += 1

        if pnl_usdt < 0:
            self.consecutive_losses += 1
            self.last_loss_time      = datetime.now(timezone.utc)
            logger.info(f"Loss recorded: ${pnl_usdt:.2f} | consecutive={self.consecutive_losses}")
        else:
            self.consecutive_losses = 0
            logger.info(f"Win recorded:  ${pnl_usdt:.2f} | balance=${self.current_balance:.2f}")

        # Auto-trigger kill switch on excessive drawdown
        if self.drawdown() >= config.MAX_DRAWDOWN_KILL_SWITCH:
            self._engage_kill_switch(
                f"Drawdown {self.drawdown():.1%} exceeded {config.MAX_DRAWDOWN_KILL_SWITCH:.0%} threshold"
            )

    def drawdown(self) -> float:
        """Fall from the peak, counting unrealised PnL."""
        return (self.peak_balance - self.current_balance - self.open_pnl) / self.peak_balance

    def mark_to_market(self, balance: float, equity: float) -> bool:
        """Update from an open position. Returns True if the drawdown limit is breached.

        The peak follows equity, as in the backtests the limit was chosen from.
        """
        self.current_balance = balance
        self.open_pnl        = equity - balance
        self.peak_balance    = max(self.peak_balance, equity)
        return self.drawdown() >= config.MAX_DRAWDOWN_KILL_SWITCH

    def restore(self, state: dict) -> None:
        """Restore state from persisted trade history after a restart."""
        self.current_balance     = state["balance"]
        self.peak_balance        = state["peak_balance"]
        self.daily_start_balance = state["daily_start_balance"]
        self.trades_today        = state["trades_today"]
        self.consecutive_losses  = state["consecutive_losses"]
        logger.info(
            f"Risk state restored from {state['n_trades']} trades — "
            f"balance=${self.current_balance:.2f} peak=${self.peak_balance:.2f} "
            f"trades_today={self.trades_today} consec_losses={self.consecutive_losses}"
        )

    def update_balance(self, new_balance: float):
        """Sync balance from exchange (live mode)."""
        self.current_balance = new_balance
        self.peak_balance    = max(self.peak_balance, new_balance)

    def apply_deposit(self, amount: float, equity_before: float):
        """Add new money without changing the drawdown percentage or today's PnL.

        equity_before must include unrealised PnL: scaling by book balance while
        holding a losing position would hide part of the loss from the kill switch.
        """
        self.peak_balance        *= (equity_before + amount) / equity_before
        self.current_balance     += amount
        self.daily_start_balance += amount

    # ─── Kill switch ──────────────────────────────────────────────────────────

    def _engage_kill_switch(self, reason: str):
        self.kill_switch = True
        self.kill_reason = reason
        Path(config.KILL_SWITCH_FILE).parent.mkdir(parents=True, exist_ok=True)
        with open(config.KILL_SWITCH_FILE, "w") as f:
            json.dump({
                "active":    True,
                "reason":    reason,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }, f, indent=2)
        logger.critical(f"KILL SWITCH ENGAGED: {reason}")

    def stopped_by_drawdown(self) -> bool:
        """True for an automatic stop, which may restart itself. A manual stop may not."""
        return self.kill_switch and self.kill_reason.startswith("Drawdown")

    def disengage_kill_switch(self):
        """Resume trading — from the toggle script, or the trend filter's automatic restart."""
        self._reset_peak_after_drawdown_stop()
        self.kill_switch = False
        if os.path.exists(config.KILL_SWITCH_FILE):
            with open(config.KILL_SWITCH_FILE, "w") as f:
                json.dump({"active": False, "reason": "reset"}, f)
        logger.warning("Kill switch disengaged")

    def _reset_peak_after_drawdown_stop(self):
        """Measure drawdown afresh after a drawdown stop, or the next trade would trip it again."""
        try:
            reason = json.loads(Path(config.KILL_SWITCH_FILE).read_text()).get("reason", "")
            state  = json.loads(Path(config.TREND_STATE_FILE).read_text())
        except FileNotFoundError:
            return
        if reason.startswith("Drawdown") and state.get("position") == "flat":
            state["peak_equity"] = state["balance"]
            tmp = Path(f"{config.TREND_STATE_FILE}.tmp")
            tmp.write_text(json.dumps(state, indent=2))
            os.replace(tmp, config.TREND_STATE_FILE)

    def _load_kill_switch(self) -> bool:
        try:
            if os.path.exists(config.KILL_SWITCH_FILE):
                with open(config.KILL_SWITCH_FILE) as f:
                    data = json.load(f)
                self.kill_reason = data.get("reason", "")
                return data.get("active", False)
        except Exception:
            pass
        return False

    # ─── Daily reset ──────────────────────────────────────────────────────────

    def _maybe_daily_reset(self):
        today = date.today()
        if today != self._daily_date:
            self._daily_date         = today
            self.daily_start_balance = self.current_balance
            self.trades_today        = 0
            logger.info(f"Daily reset: start balance=${self.current_balance:.2f}")

    # ─── Diagnostics ──────────────────────────────────────────────────────────

    def summary(self) -> str:
        """Return a single-line status string suitable for Telegram heartbeats and log lines."""
        daily_pnl = self.current_balance - self.daily_start_balance
        return (
            f"Balance=${self.current_balance:.2f} | Peak=${self.peak_balance:.2f} | "
            f"Drawdown={self.drawdown():.1%} | DailyPnL=${daily_pnl:+.2f} | "
            f"Trades={self.trades_today}/{config.MAX_TRADES_PER_DAY} | "
            f"ConsecLoss={self.consecutive_losses} | KillSwitch={self.kill_switch}"
        )
