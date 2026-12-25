"""
live_engine.py — Real spot orders for the trend filter.

Same interface as PaperTradingEngine. Rules that keep it safe:
- The `orders` table is the truth. Cash and BTC held are recomputed from filled orders and
  applied deposits, so a restart can neither forget a position nor buy twice.
- Every order is saved with a unique id BEFORE it is sent. If the reply is lost, the order is
  looked up by that id. Nothing new is sent while an order's outcome is unknown.
- It only manages the money in its own ledger (STARTING_CAPITAL + deposits + results), never
  other funds in the exchange account, and never holds more than LIVE_MAX_USDT.
"""

import fcntl
import logging
import time
import uuid
from datetime import datetime, timezone

import ccxt

import config
import ledger

logger = logging.getLogger(__name__)

NOT_FOUND_AFTER = 120      # seconds before an order the exchange cannot find counts as never received
REFUSED = (ccxt.InsufficientFunds, ccxt.InvalidOrder, ccxt.AuthenticationError, ccxt.BadRequest)


class LiveOrderError(Exception):
    """Nothing was traded, or the outcome is not known yet. Safe to retry later."""


class OrderRefused(LiveOrderError):
    """Definitely not traded; needs a pause and probably a person."""


class OrderPending(LiveOrderError):
    """Outcome unknown. Must be resolved before anything else is sent."""


def single_instance_lock():
    """Two live bots would each buy. The lock is released when the process ends."""
    f = open(f"{config.DB_PATH}.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit("Another live bot is already running on this database. Not starting.")
    return f


class LiveSpotEngine:

    def __init__(self, exchange, db):
        self.exchange, self.db = exchange, db
        self.symbol = config.TRADING_PAIR
        self.base, self.quote = self.symbol.split("/")
        self.poll_seconds = 1.0
        db.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT, client_id TEXT UNIQUE NOT NULL,
                created_at REAL NOT NULL, side TEXT NOT NULL, requested REAL NOT NULL, reason TEXT,
                status TEXT NOT NULL,          -- sent | filled | refused
                filled_btc REAL, cost_usdt REAL, fee_btc REAL, fee_usdt REAL,
                booked INTEGER NOT NULL DEFAULT 0
            )""")
        db.commit()
        self.reload()

    # ─── Ledger ───────────────────────────────────────────────────────────────

    def reload(self) -> None:
        """Recompute cash, BTC and the open position from the database."""
        self.cash = config.STARTING_CAPITAL + ledger.applied_total(self.db)
        self.btc, self.in_trade, self.position, self._unbooked = 0.0, False, {}, None
        bought = spent = spent_net = got = 0.0
        for oid, ts, side, reason, btc, cost, fee_btc, fee_usdt, booked in self.db.execute(
                "SELECT id, created_at, side, reason, filled_btc, cost_usdt, fee_btc, fee_usdt, booked "
                "FROM orders WHERE status = 'filled' ORDER BY id"):
            if side == "buy":
                if not self.in_trade:
                    bought = spent = spent_net = got = 0.0
                    entered = datetime.fromtimestamp(ts, timezone.utc).isoformat()
                self.cash -= cost + fee_usdt
                self.btc  += btc - fee_btc
                bought, spent_net, spent = bought + btc, spent_net + cost, spent + cost + fee_usdt
            else:
                self.cash += cost - fee_usdt
                self.btc  -= btc
                got       += cost - fee_usdt
            # Less than the minimum order cannot be sold: it is leftover dust, not a position.
            self.in_trade = self.btc * cost / btc >= config.TREND_MIN_TOPUP_USDT
            if self.in_trade:
                entry = spent_net / bought
                self.position = {"signal": "BUY", "regime": "trend_up", "entry_price": entry,
                                 "size_usdt": self.btc * entry, "fee_paid": spent - spent_net,
                                 "stop_loss": 0, "take_profit": 0, "entered_at": entered}
            elif side == "sell":
                if not booked:
                    self._unbooked = {**self.position, "order_id": oid, "size_usdt": spent, "exit_price": cost / btc,
                                      "entry_price": spent_net / bought, "pnl_usdt": got - spent,
                                      "pnl_pct": (got / spent - 1) * 100, "exit_reason": reason}
                self.position = {}

    @property
    def balance(self) -> float:
        """Cash plus the open position at its entry price (same meaning as in paper mode)."""
        return self.cash + self.position.get("size_usdt", 0.0)

    def equity(self, price: float) -> float:
        return self.cash + (self.btc * price if self.in_trade else 0.0)

    def deposit(self, amount: float) -> None:
        self.reload()                      # already recorded in the deposits table

    def deposit_arrived(self, amount: float) -> bool:
        return self._account()[self.quote]["free"] >= (self.cash + amount) * 0.995

    def clip(self, size: float) -> float:
        """Largest allowed purchase, up to `size`."""
        return round(min(size, self.cash * 0.998, config.LIVE_MAX_USDT - self.position.get("size_usdt", 0.0)), 2)

    # ─── Trading ──────────────────────────────────────────────────────────────

    def enter(self, signal: str, price: float, size_usdt: float, levels: dict, regime: str = "") -> dict:
        if not self.in_trade:
            self._buy(size_usdt)
        return self.position

    def add(self, price: float, size_usdt: float) -> None:
        self._buy(size_usdt)

    def _buy(self, size: float) -> None:
        size = self.clip(size)
        if size < config.TREND_MIN_TOPUP_USDT:
            raise OrderRefused(f"Buy of ${size:.2f} is below the ${config.TREND_MIN_TOPUP_USDT:.0f} minimum")
        free = self._reconcile()[self.quote]["free"]
        if free < size * 1.002:
            hint = ". Move deposits from Funding to Trading" if self.exchange.id == "kucoin" else ""
            raise OrderRefused(f"Need ${size:.2f} but only ${free:.2f} {self.quote} is free{hint}")
        self._send("buy", size, "TREND_ENTRY")

    def force_exit(self, price: float, reason: str = "FORCED") -> dict:
        """Sell everything the ledger holds."""
        if not self.in_trade:
            return {}
        amount = min(self.btc, self._reconcile()[self.base]["free"])
        if amount < self.btc * 0.5:
            raise OrderRefused(f"Most of the {self.base} is locked in another order; cancel it so the bot can sell")
        self._send("sell", float(self.exchange.amount_to_precision(self.symbol, amount)), reason)
        if self.in_trade:
            raise OrderPending(f"Sale only partly filled, {self.btc:.8f} {self.base} left; retrying")
        return self.unbooked_exit()

    def unbooked_exit(self) -> dict:
        """A completed sale that is not in the trades table yet, or {}."""
        return self._unbooked or {}

    def mark_booked(self, order_id: int) -> None:
        """No commit here: log_trade commits both, so a sale is booked exactly once."""
        self.db.execute("UPDATE orders SET booked = 1 WHERE id = ?", (order_id,))
        self._unbooked = None

    # ─── Exchange ─────────────────────────────────────────────────────────────

    def _account(self) -> dict:
        try:
            self.exchange.load_markets()
            b = self.exchange.fetch_balance()
        except ccxt.AuthenticationError as e:
            raise OrderRefused(f"Exchange rejected the API key: {type(e).__name__}") from e
        except ccxt.BaseError as e:
            raise OrderPending(f"Cannot read the account: {type(e).__name__}") from e
        return {c: {k: float((b.get(c) or {}).get(k) or 0) for k in ("free", "total")}
                for c in (self.base, self.quote)}

    def key_problems(self) -> list[str]:
        """Problems with the API key's permissions (Binance only; others cannot be checked here)."""
        if self.exchange.id != "binance":
            return ["Key permissions were not checked: only supported on Binance"]
        try:
            r = self.exchange.sapiGetAccountApiRestrictions()
        except ccxt.BaseError as e:
            return [f"Could not read the key's permissions: {type(e).__name__}"]
        out = []
        if not r.get("enableSpotAndMarginTrading"):
            out.append("This API key may not trade: enable spot trading")
        if r.get("enableWithdrawals"):
            out.append("This API key can withdraw money: disable withdrawals")
        if not r.get("ipRestrict"):
            out.append("This API key works from any IP address: restrict it to the VM's address")
        return out

    def _reconcile(self) -> dict:
        """Refuse to trade if the account holds less BTC than the ledger says."""
        self.resolve()
        acct = self._account()
        if self.in_trade and acct[self.base]["total"] < self.btc * 0.995:
            raise OrderRefused(f"Records say {self.btc:.8f} {self.base} but the account holds "
                               f"{acct[self.base]['total']:.8f}. Was it moved or sold by hand?")
        return acct

    def _send(self, side: str, requested: float, reason: str) -> None:
        cid = uuid.uuid4().hex
        self.db.execute("INSERT INTO orders (client_id, created_at, side, requested, reason, status) "
                        "VALUES (?, ?, ?, ?, ?, 'sent')", (cid, time.time(), side, requested, reason))
        self.db.commit()                   # must be on disk before the exchange can see it
        params = {"clientOrderId": cid}
        try:
            if side == "buy":
                self.exchange.create_market_buy_order_with_cost(self.symbol, requested, params)
            else:
                self.exchange.create_order(self.symbol, "market", "sell", requested, None, params)
        except REFUSED as e:
            self._finish(cid, "refused")
            raise OrderRefused(f"Exchange refused the {side}: {type(e).__name__}: {e}") from e
        except ccxt.BaseError as e:
            # ccxt reports this permission refusal as a network error.
            if '"code":-2015' in str(e):
                self._finish(cid, "refused")
                raise OrderRefused("Binance refused the order: the API key may not trade. Enable spot trading "
                                   "for the key, and check its IP restrictions") from e
            logger.warning(f"[LIVE] {side} reply lost ({type(e).__name__}); looking the order up")
        self.resolve(tries=5)

    def resolve(self, tries: int = 1) -> None:
        """Settle the outstanding order, if any. Raises OrderPending while its outcome is unknown."""
        row = self.db.execute("SELECT client_id, created_at, side FROM orders WHERE status = 'sent'").fetchone()
        if not row:
            return
        cid, created, side = row
        for attempt in range(tries):
            if attempt:
                time.sleep(self.poll_seconds)
            try:
                o = self.exchange.fetch_order(None, self.symbol, {"clientOrderId": cid})
                if o.get("status") not in ("closed", "canceled", "expired", "rejected"):
                    continue
                filled, cost = float(o.get("filled") or 0), float(o.get("cost") or 0)
                if not filled:
                    self._finish(cid, "refused")
                    raise OrderRefused(f"The {side} ended {o['status']} without trading")
                fees = self._fees(o, created)
                if fees is None or not cost:
                    continue
                self._finish(cid, "filled", filled, cost, fees.get(self.base, 0.0), fees.get(self.quote, 0.0))
                logger.info(f"[LIVE] {side} filled: {filled:.8f} {self.base} for ${cost:.2f}, fees {fees}")
                return
            except ccxt.OrderNotFound:
                if time.time() - created > NOT_FOUND_AFTER:
                    self._finish(cid, "refused")
                    raise OrderRefused(f"The {side} never reached the exchange")
            except ccxt.BaseError as e:
                logger.warning(f"[LIVE] Order lookup failed: {type(e).__name__}")
        raise OrderPending(f"Waiting for the exchange to confirm a {side}; no new orders until it does")

    def _fees(self, order: dict, created: float) -> dict | None:
        """Fees by currency. None if the exchange has not published them yet."""
        fees = [f for f in (order.get("fees") or [order.get("fee")]) if f and f.get("cost") is not None]
        if not fees:                       # Binance leaves fees out of order lookups
            trades = [t for t in self.exchange.fetch_my_trades(self.symbol, int((created - 60) * 1000))
                      if t["order"] == order["id"]]
            if sum(float(t["amount"]) for t in trades) < float(order["filled"]) * 0.999:
                return None
            fees = [f for t in trades for f in (t.get("fees") or [t.get("fee")]) if f and f.get("cost") is not None]
        out = {}
        for f in fees:
            out[f["currency"]] = out.get(f["currency"], 0.0) + float(f["cost"])
        return out

    def _finish(self, cid: str, status: str, btc=None, cost=None, fee_btc=None, fee_usdt=None) -> None:
        self.db.execute("UPDATE orders SET status=?, filled_btc=?, cost_usdt=?, fee_btc=?, fee_usdt=? "
                        "WHERE client_id=?", (status, btc, cost, fee_btc, fee_usdt, cid))
        self.db.commit()
        self.reload()
