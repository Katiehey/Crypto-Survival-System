"""
test_live.py — Real-order engine against a fake exchange. No network, keys or .env.

Usage: python test_live.py [--prices daily.csv]
"""
import argparse, os, random, sqlite3, sys, tempfile
from pathlib import Path
cli = argparse.ArgumentParser(); cli.add_argument("--prices", type=Path); opts = cli.parse_args()
sys.argv = [str(Path(__file__).resolve().parent / "test_deposits.py")]
sys.path.insert(0, str(Path(__file__).resolve().parent))
PRICES = opts.prices and opts.prices.resolve()
import test_deposits as t            # shares its isolation: temp folder, .env blocked, no Telegram
import ccxt, pandas as pd
import bot, config, ledger, live_engine as le
from test_deposits import N, UP, CRASH, close, day, deposit
config.TRADING_MODE, config.LIVE_MAX_USDT = "live", 1e9


class Exchange:
    """Spot exchange with real balances, plus faults queued in `self.faults`."""
    id = "fake"
    def __init__(self, usdt=30.0, fee_in="USDT", step=1e-8):
        self.usdt, self.btc, self.price, self.fee_in, self.step = usdt, 0.0, 100.0, fee_in, step
        self.orders, self.faults, self.sent, self.hide_fees = {}, [], 0, False
    def load_markets(self): pass
    def fetch_balance(self):
        return {"USDT": {"free": self.usdt, "total": self.usdt}, "BTC": {"free": self.btc, "total": self.btc}}
    def amount_to_precision(self, s, a): return f"{int(a / self.step + 1e-9) * self.step:.8f}"
    def create_market_buy_order_with_cost(self, s, cost, params): return self._order("buy", cost, params)
    def create_order(self, s, typ, side, amount, price, params): return self._order(side, amount, params)
    def _order(self, side, x, params):
        fault = self.faults.pop(0) if self.faults else None
        if fault == "lost_before": raise ccxt.RequestTimeout("x")
        if fault == "no_permission": raise ccxt.DDoSProtection('binance {"code":-2015,"msg":"Invalid API-key, IP, or permissions for action."}')
        if fault == "refuse": raise ccxt.InsufficientFunds("x")
        self.sent += 1
        cid = params["clientOrderId"]; assert cid not in self.orders
        share = .4 if fault == "partial" else 1
        if side == "buy": cost = x * share; btc = cost / self.price
        else: btc = x * share; cost = btc * self.price
        fee = {"currency": "BTC", "cost": btc * .001} if side == "buy" and self.fee_in == "BTC" else {"currency": "USDT", "cost": cost * .001}
        fb, fu = (fee["cost"], 0) if fee["currency"] == "BTC" else (0, fee["cost"])
        sign = 1 if side == "buy" else -1
        self.btc += sign * btc - fb; self.usdt -= sign * cost + fu
        assert self.usdt > -1e-9 and self.btc > -1e-9, "exchange overdrawn"
        self.orders[cid] = dict(id=cid[:8], status="canceled" if fault == "partial" else "closed", filled=btc, cost=cost, fee=fee, amount=btc, order=cid[:8],
                                slow=3 if fault == "slow" else 0)
        if fault == "lost_after": raise ccxt.RequestTimeout("x")
        if fault == "crash": raise KeyboardInterrupt
        return self.orders[cid]
    def fetch_order(self, id, s, params):
        if self.faults and self.faults[0] == "lookup_down": self.faults.pop(0); raise ccxt.NetworkError("x")
        o = self.orders.get(params["clientOrderId"])
        if not o: raise ccxt.OrderNotFound("x")
        if o["slow"]: o["slow"] -= 1; return {**o, "status": "open"}
        return {**o, "fee": None} if self.hide_fees else o
    def fetch_my_trades(self, s, since): return list(self.orders.values())


EX = None
def start():
    bot.send_telegram = lambda *a, **k: None
    bot.build_exchange = lambda live: EX
    le.fcntl.flock = lambda *a: None
    b = bot.TradingBot(); b.engine.poll_seconds = 0
    b.db.execute("PRAGMA synchronous=OFF"); b.db.execute("PRAGMA journal_mode=MEMORY")
    return b
def fresh(ex=None):
    global EX; EX = ex or Exchange()
    d = Path(tempfile.mkdtemp(dir=".")).resolve()
    config.DB_PATH, config.TREND_STATE_FILE, config.KILL_SWITCH_FILE = str(d / "t.db"), str(d / "s.json"), str(d / "k.json")
    bot.init_db.__defaults__ = (config.DB_PATH,)
    return start()
def go(b, p, i): EX.price = p[N + i]; b._order_retry_at = 0; day(b, p, N + i)
def same(b, dust=1e-9):
    """The bot's ledger must equal the exchange's real balances."""
    close(b.engine.cash, EX.usdt, 1e-6); close(b.engine.btc, EX.btc, dust)
def trades(b): return b.db.execute("SELECT pnl_usdt, mode FROM trades").fetchall()
def age_orders(b): b.db.execute("UPDATE orders SET created_at = created_at - 999"); b.db.commit()


def test_buy_and_sell_both_fee_styles():
    for ex in (Exchange(), Exchange(fee_in="BTC", step=1e-5)):
        b = fresh(ex); p = UP + [150., 50., 120.]
        go(b, p, 10); assert b.engine.in_trade; same(b)
        go(b, p, 11); go(b, p, 12); assert not b.engine.in_trade; same(b)
        (pnl, mode), = trades(b); close(30 + pnl, EX.usdt, 1e-3); assert mode == "live"
        go(b, p, 13); assert b.engine.in_trade; same(b)

def test_binance_fees_from_trades():
    ex = Exchange(fee_in="BTC", step=1e-5); ex.hide_fees = True; b = fresh(ex); go(b, UP, 10); same(b); assert EX.btc

def test_every_fault_on_buy_and_sell():
    p = UP + [150., 50.]
    for fault in ("lost_before", "lost_after", "refuse", "partial", "slow", "crash"):
        for side in ("buy", "sell"):
            b = fresh(); i = 10
            if side == "sell": go(b, p, 10); go(b, p, 11); i = 12
            EX.faults, n = [fault], EX.sent
            for attempt in range(6):
                try: go(b, p, i)
                except KeyboardInterrupt: b.db.close(); b = start()
                if fault == "lost_before": age_orders(b)
            same(b); want = side == "buy"
            assert b.engine.in_trade == want, (fault, side)
            extra = 2 if fault == "partial" and side == "sell" else 1
            assert extra <= EX.sent - n <= (4 if fault == "partial" and side == "sell" else 1), (fault, side, EX.sent - n)
            assert len(trades(b)) == (side == "sell"), (fault, side)
            if side == "sell": close(30 + trades(b)[0][0], EX.usdt, 1e-3)

def test_key_without_trading_permission():
    b = fresh(); EX.faults = ["no_permission"]; go(b, UP, 10)
    assert b.db.execute("SELECT status FROM orders").fetchall() == [("refused",)] and b._order_retry_at > 0
    go(b, UP, 10); assert b.engine.in_trade; same(b)                                # works once enabled

def test_nothing_sent_while_outcome_unknown():
    b = fresh(); EX.faults = ["lost_after"] + ["lookup_down"] * 12
    for _ in range(2): go(b, UP, 10)
    assert EX.sent == 1 and not b.engine.in_trade
    for _ in range(9): go(b, UP, 10)
    assert EX.sent == 1 and b.engine.in_trade; same(b)

def test_crash_between_sale_and_bookkeeping():
    b = fresh(); p = UP + [50.]; go(b, p, 10); keep = bot.log_trade
    bot.log_trade = lambda *a: (_ for _ in ()).throw(KeyboardInterrupt)
    try: go(b, p, 11)
    except KeyboardInterrupt: pass
    bot.log_trade = keep; b.db.close(); b = start(); go(b, p, 11); go(b, p, 11)
    assert len(trades(b)) == 1; same(b); close(b.risk.current_balance, EX.usdt, 1e-6)

def test_kill_switch_sells_for_real_and_restarts():
    b = fresh()
    for i in range(10, len(CRASH) - N):
        if i == 12: EX.faults = ["crash"]
        try: go(b, CRASH, i)
        except KeyboardInterrupt: b.db.close(); b = start(); go(b, CRASH, i); assert b.risk.kill_switch and EX.btc < 1e-7, (b.risk.kill_switch, EX.btc)
        same(b)
        assert b.engine.in_trade == (i in (10, 11, 17, 18, 19, 23)), i

def test_only_touches_its_own_money():
    ex = Exchange(usdt=1000.); ex.btc = 2.; b = fresh(ex); p = UP + [50.]
    go(b, p, 10); assert 970 < EX.usdt < 971; go(b, p, 11); close(EX.btc, 2., 1e-7)

def test_cap_mismatch_and_missing_funds():
    config.LIVE_MAX_USDT = 12
    b = fresh(); p = UP + [111., 112., 50.]
    for i in (10, 11, 12): go(b, p, i)
    assert EX.sent == 1 and 11.9 < 30 - EX.usdt < 12.1; config.LIVE_MAX_USDT = 1e9
    EX.btc *= .5; go(b, p, 13); assert EX.sent == 1 and b.engine.in_trade          # BTC missing: refuse, alert
    b = fresh(Exchange(usdt=10.)); go(b, UP, 10); assert EX.sent == 0              # money not there

def test_deposits():
    b = fresh(); p = UP + [111., 112., 113.]; go(b, p, 10); deposit(10); go(b, p, 11)
    assert EX.sent == 1 and ledger.pending(b.db)                                   # recorded, not arrived
    EX.usdt += 10; EX.faults = ["crash"]
    try: go(b, p, 12)
    except KeyboardInterrupt: b.db.close(); b = start(); go(b, p, 12)
    assert EX.sent == 2 and not ledger.pending(b.db); same(b); close(b.risk.drawdown(), 0, .01)

def test_locks():
    for change, undo in ((("LIVE_MAX_USDT", 0), 1e9), (("TRADING_MODE", "paper"), "live")):
        fresh(); setattr(config, *change)
        try: bot.TradingBot(live_override=True); raise AssertionError(change)
        except SystemExit: pass
        finally: setattr(config, change[0], undo)
    b = fresh(); b.db.execute("INSERT INTO trades (timestamp, signal, mode) VALUES ('x', 'BUY', 'paper')"); b.db.commit()
    try: start(); raise AssertionError("paper database accepted")
    except SystemExit: pass

def test_second_bot_refused():
    import subprocess
    d = tempfile.mkdtemp(); code = f"import sys,dotenv; dotenv.load_dotenv=lambda *a,**k:0; sys.path.insert(0,{str(t.ROOT)!r}); import config, live_engine as l; config.DB_PATH={d + '/x'!r}; f=l.single_instance_lock(); print('up',flush=True); input()"
    a = subprocess.Popen([sys.executable, "-c", code], stdin=-1, stdout=-1, text=True); assert a.stdout.readline() == "up\n"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, input="\n"); a.communicate("\n")
    assert r.returncode and "already running" in r.stderr

def test_real_ccxt_requests():
    """Real KuCoin and Binance library code with the network replaced: right endpoint, id, cost and amount."""
    config.KUCOIN_API_KEY = config.KUCOIN_API_SECRET = config.KUCOIN_PASSPHRASE = config.BINANCE_API_KEY = config.BINANCE_API_SECRET = "x"
    for name in ("kucoin", "binance"):
        config.EXCHANGE = name; ex = REAL_BUILD(True); calls = []
        ex.set_markets([ex.safe_market_structure({"id": "BTC-USDT" if name == "kucoin" else "BTCUSDT", "symbol": "BTC/USDT", "base": "BTC", "quote": "USDT",
            "baseId": "BTC", "quoteId": "USDT", "type": "spot", "spot": True, "active": True, "precision": {"amount": 1e-5, "price": .01},
            "limits": {"cost": {"min": 5}}, "info": {"quoteIncrement": "0.000001", "orderTypes": ["MARKET"]}})])
        def request(path, api="public", method="GET", params={}, *a, **k):
            calls.append((method, path, dict(params)))
            if method == "POST": return {"code": "200000", "data": {"orderId": "1"}} if name == "kucoin" else {"symbol": "BTCUSDT", "orderId": 1, "status": "FILLED", "executedQty": "1", "cummulativeQuoteQty": "20"}
            if "client-order" in path: return {"code": "200000", "data": {"id": "1", "symbol": "BTC-USDT", "side": "buy", "type": "market", "dealFunds": "20", "dealSize": "0.2", "fee": "0.02", "feeCurrency": "USDT", "isActive": False, "active": False, "createdAt": 1}}
            if path == "order": return {"symbol": "BTCUSDT", "orderId": 1, "status": "FILLED", "executedQty": "0.2", "cummulativeQuoteQty": "20", "side": "BUY", "type": "MARKET", "time": 1}
            if path == "myTrades": return [{"symbol": "BTCUSDT", "id": 1, "orderId": 1, "price": "100", "qty": "0.2", "quoteQty": "20", "commission": "0.0002", "commissionAsset": "BTC", "time": 9e12, "isBuyer": True}]
            return {"code": "200000", "data": False}
        ex.request = request
        db = sqlite3.connect(":memory:"); ledger.init_table(db); e = le.LiveSpotEngine(ex, db); e.poll_seconds = 0
        e._send("buy", 20.0, "TEST"); cid, = db.execute("SELECT client_id FROM orders").fetchone()
        e._send("sell", 0.2, "TEST")
        post = [c for c in calls if c[0] == "POST"]; look = [c for c in calls if cid in map(str, c[2].values()) and c[0] == "GET"]
        assert cid in map(str, post[0][2].values()) and look, (name, calls)
        cost = post[0][2].get("funds") or post[0][2].get("quoteOrderQty"); size = post[1][2].get("size") or post[1][2].get("quantity")
        assert float(cost) == 20 and float(size) == .2 and len(post) == 2, (name, post)
        close(db.execute("SELECT fee_btc + fee_usdt FROM orders WHERE id = 1").fetchone()[0], .02 if name == "kucoin" else .0002)

def test_binance_testnet_is_not_the_real_exchange():
    config.EXCHANGE, config.BINANCE_TESTNET = "binance", True; ex = REAL_BUILD(True); config.BINANCE_TESTNET = False
    assert "testnet" in ex.urls["api"]["private"]

def test_long_run_with_random_faults():
    """Real prices, monthly deposits, faults and restarts: books equal the exchange, positions follow the rule."""
    if not PRICES: return "skipped, needs --prices"
    c = pd.read_csv(PRICES)["close"].dropna().values; config.MAX_DRAWDOWN_KILL_SWITCH = 9
    rng = random.Random(5); b = fresh(Exchange(fee_in="BTC", step=1e-5)); faults = paid = 0
    for i in range(N + 5, len(c)):
        if i % 30 == 0: deposit(10); EX.usdt += 10; paid += 10
        if rng.random() < .3: EX.faults = [rng.choice(["lost_before", "lost_after", "refuse", "partial", "slow", "crash", "lookup_down"])]
        EX.price, tries, stamp = c[i], 0, None
        while tries < 12:
            tries += 1; b._order_retry_at = 0
            try: day(b, c, i)
            except KeyboardInterrupt: b.db.close(); b = start()
            age_orders(b)
            iso = (pd.Timestamp("2018-01-01", tz="UTC") + pd.Timedelta(days=i)).isoformat()
            if b._trend_last_ts == iso: break
        else: raise AssertionError(f"day {i} never settled")
        faults += tries > 1; long = c[i] > c[i - N + 1:i + 1].mean()
        assert b.engine.in_trade == long, i; same(b, 1e-8)
    config.MAX_DRAWDOWN_KILL_SWITCH = .55
    return f"{len(c) - N - 5} days, {EX.sent} orders, {faults} days needed a retry, paid in ${30 + paid}, ends ${b.engine.equity(c[-1]):.0f}"


REAL_BUILD = bot.build_exchange
if __name__ == "__main__":
    import traceback
    failed = 0
    for name, fn in [x for x in globals().items() if x[0].startswith("test_") and callable(x[1])]:
        try: print("PASS", name, fn() or "")
        except Exception: failed += 1; print("FAIL", name); traceback.print_exc(limit=-3, file=sys.stdout)
    sys.exit(bool(failed))
