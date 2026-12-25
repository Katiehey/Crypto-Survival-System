"""
ledger.py — Deposits, and account history rebuilt from trades + deposits.

A deposit is not profit. When money arrives the peak is scaled by
(equity + deposit) / equity, which leaves the drawdown percentage unchanged.
Adding the deposit to the balance alone would make a losing account look
recovered and hide the loss from the kill switch.
"""

import math
import sqlite3
from datetime import datetime, timezone


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def init_table(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS deposits (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            requested_at  TEXT NOT NULL,
            amount_usdt   REAL NOT NULL CHECK (amount_usdt > 0),
            applied_at    TEXT,
            equity_before REAL
        )
    """)
    conn.commit()


def add_deposit(conn: sqlite3.Connection, amount: float) -> int:
    """Queue a deposit. The bot applies it at its next daily decision."""
    if not math.isfinite(amount) or amount <= 0:
        raise ValueError(f"Deposit must be a positive amount, got {amount}")
    init_table(conn)
    cur = conn.execute("INSERT INTO deposits (requested_at, amount_usdt) VALUES (?, ?)", (_now(), amount))
    conn.commit()
    return cur.lastrowid


def pending(conn: sqlite3.Connection) -> list[tuple[int, float]]:
    return conn.execute(
        "SELECT id, amount_usdt FROM deposits WHERE applied_at IS NULL ORDER BY id").fetchall()


def mark_applied(conn: sqlite3.Connection, items: list[tuple[int, float]], equity: float) -> None:
    """Mark queued deposits as applied in one transaction. `equity` is the value before the first."""
    with conn:
        for dep_id, amount in items:
            conn.execute("UPDATE deposits SET applied_at = ?, equity_before = ? WHERE id = ?",
                         (_now(), equity, dep_id))
            equity += amount


def applied_total(conn: sqlite3.Connection) -> float:
    return conn.execute("SELECT COALESCE(SUM(amount_usdt), 0) FROM deposits WHERE applied_at IS NOT NULL").fetchone()[0]


def peak_scale_since(conn: sqlite3.Connection, ts: str) -> float:
    """Peak scaling owed for deposits applied after `ts` (a crash before the state was saved)."""
    scale = 1.0
    for amount, equity in conn.execute(
            "SELECT amount_usdt, equity_before FROM deposits WHERE applied_at > ?", (ts,)):
        scale *= (equity + amount) / equity
    return scale


def replay(conn: sqlite3.Connection, start: float) -> dict:
    """Rebuild balance, peak and today's starting balance from trades and applied deposits."""
    events = [(ts, "trade", pnl, None) for ts, pnl in
              conn.execute("SELECT timestamp, pnl_usdt FROM trades WHERE pnl_usdt IS NOT NULL")]
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'deposits'").fetchone():
        events += [(ts, "deposit", amt, eq) for ts, amt, eq in conn.execute(
            "SELECT applied_at, amount_usdt, equity_before FROM deposits WHERE applied_at IS NOT NULL")]
    today = datetime.now(timezone.utc).date().isoformat()
    balance = peak = daily_start = start
    deposited = 0.0
    for ts, kind, amount, equity in sorted(events, key=lambda e: e[0]):
        balance += amount
        if kind == "deposit":
            peak *= (equity + amount) / equity
            deposited += amount
            daily_start += amount          # a deposit made today is not today's PnL
        else:
            peak = max(peak, balance)
            if ts[:10] < today:
                daily_start += amount
    return {"balance": balance, "peak_balance": peak, "daily_start_balance": daily_start,
            "deposited": deposited}
