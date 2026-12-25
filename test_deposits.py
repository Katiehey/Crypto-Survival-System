"""
test_deposits.py — Deposits, fees and kill switch, checked against the real bot loop.

Usage: python test_deposits.py [--baseline bot_original.py] [--prices daily.csv]
Runs in a temp folder. Never reads .env, the network, Telegram or the real database.
"""
import argparse, importlib.util, os, random, sqlite3, subprocess, sys, tempfile, traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
cli = argparse.ArgumentParser(); cli.add_argument("--baseline", type=Path); cli.add_argument("--prices", type=Path); cli.add_argument("--only")
opts = cli.parse_args()
opts.baseline, opts.prices = (p and p.resolve() for p in (opts.baseline, opts.prices))
os.chdir(tempfile.mkdtemp(prefix="deposit_test_"))          # logs/, data/, ops/ all land here
import dotenv
dotenv.load_dotenv = lambda *a, **k: False                  # a parent folder may hold the real .env
for k in ("TRADING_MODE", "STRATEGY", "STARTING_CAPITAL", "TELEGRAM_BOT_TOKEN"):
    os.environ.pop(k, None)
sys.path.insert(0, str(ROOT))
import numpy as np, pandas as pd
import config, ledger, bot
assert not config.TELEGRAM_BOT_TOKEN and config.TRADING_MODE == "paper"
bot.logger.setLevel("ERROR"); import logging; logging.disable(logging.WARNING)
config.TREND_MAX_STALE_HOURS = 1e9
config.MAX_DRAWDOWN_KILL_SWITCH = 0.55
N = config.TREND_SMA_PERIOD


def fresh(mod=bot):
    d = Path(tempfile.mkdtemp(dir=".")).resolve()
    config.DB_PATH, config.TREND_STATE_FILE, config.KILL_SWITCH_FILE = str(d / "t.db"), str(d / "s.json"), str(d / "k.json")
    mod.init_db.__defaults__ = (config.DB_PATH,)
    return start(mod)


def start(mod=bot):
    mod.send_telegram = lambda *a, **k: None
    mod.build_exchange = lambda live: None
    b = mod.TradingBot(); b.db.execute("PRAGMA synchronous=OFF"); b.db.execute("PRAGMA journal_mode=MEMORY")   # skip disk flushes
    return b


def day(b, closes, i, mod=bot):
    """Run the bot's real daily tick with candle i as the newest closed one."""
    w = closes[i - N - 5:i + 1]
    ix = pd.date_range(end=pd.Timestamp("2018-01-01", tz="UTC") + pd.Timedelta(days=i + 1), periods=len(w) + 1, freq="D")
    mod.fetch_ohlcv_with_retry = lambda *a, **k: pd.DataFrame({"close": [*w, w[-1]]}, index=ix)
    b._tick()


def deposit(amount):
    c = sqlite3.connect(config.DB_PATH); ledger.add_deposit(c, amount); c.close()


def close(a, b, tol=1e-6): assert abs(a - b) < tol, (a, b)


def dd(r): return 1 - r.current_balance / r.peak_balance


FLAT, UP = [100.] * (N + 10), [100.] * (N + 10) + [110.]


def test_deposit_while_in_cash():
    b = fresh(); deposit(10); day(b, FLAT, N + 6)
    close(b.paper_eng.balance, 40); close(b.risk.peak_balance, 40); close(b.risk.daily_start_balance, 40)
    day(b, FLAT, N + 7); close(b.paper_eng.balance, 40)      # applied once only
    b = start(); close(b.risk.current_balance, 40)           # survives restart with zero trades


def test_deposit_tops_up_open_position():
    b = fresh(); p = UP + [120.]; day(b, p, N + 10); size = b.paper_eng.position["size_usdt"]
    btc = size / b.paper_eng.position["entry_price"]
    deposit(10); day(b, p, N + 11); pos = b.paper_eng.position
    assert 9.7 < pos["size_usdt"] - size < 9.8
    close(pos["size_usdt"] / pos["entry_price"], btc + (pos["size_usdt"] - size) / (120 * 1.0005))


def test_small_deposits_accumulate():
    b = fresh(); p = UP + [110.] * 3; day(b, p, N + 10); s0 = b.paper_eng.position["size_usdt"]
    deposit(3); day(b, p, N + 11); close(b.paper_eng.position["size_usdt"], s0)
    deposit(3); day(b, p, N + 12); assert b.paper_eng.position["size_usdt"] > s0 + 5


def test_deposit_on_exit_day_stays_in_cash():
    b = fresh(); p = UP + [50.]; day(b, p, N + 10); deposit(10); day(b, p, N + 11)
    assert not b.paper_eng.in_trade and ledger.pending(b.db) == []


def test_deposit_cannot_hide_a_loss():
    # Buy at 200, the average is ~100, fall to 101 (still long), deposit, then exit.
    p = [100.] * (N + 10) + [200., 101.5, 40.]
    b = fresh(); day(b, p, N + 10); deposit(30); day(b, p, N + 11)
    assert b.paper_eng.in_trade
    day(b, p, N + 12)
    assert dd(b.risk) > .75 and b.risk.kill_switch, dd(b.risk)   # real loss ~80%; naive peak 60 would show less
    live = dd(b.risk); config_peak = b.risk.peak_balance
    b = start(); close(b.risk.peak_balance, config_peak, .05); assert b.risk.kill_switch and abs(dd(b.risk) - live) < .01


def test_crash_after_ledger_commit():
    b = fresh(); p = UP + [120.]; day(b, p, N + 10); deposit(10)
    b._trend_top_up = lambda price: (_ for _ in ()).throw(RuntimeError("crash"))
    try: day(b, p, N + 11); raise AssertionError("no crash")
    except RuntimeError: pass
    b = start(); day(b, p, N + 11)
    assert 9.6 < b.paper_eng.position["size_usdt"] - 29.4 < 9.9; close(b.paper_eng.balance, 40, .05)
    close(b.risk.peak_balance / b.paper_eng.equity(120), 1, .001)          # peak was scaled despite the crash


def test_bad_amounts_and_cli():
    fresh()
    for bad in (0, -5, float("nan"), float("inf")):
        try: deposit(bad); raise AssertionError(bad)
        except ValueError: pass
    sys.argv = ["bot.py", "--deposit", "10"]; bot.main()
    c = sqlite3.connect(config.DB_PATH); assert [a for _, a in ledger.pending(c)] == [10.0]
    config.STRATEGY = "consensus"                            # the old engine does not handle deposits
    try: bot.main(); raise AssertionError("consensus accepted")
    except SystemExit: pass
    finally: config.STRATEGY = "trend_filter"


def test_old_database_without_deposits_table():
    b = fresh(); b.db.execute("DROP TABLE deposits"); b.db.commit()
    close(ledger.replay(b.db, 30)["balance"], 30)


def test_dashboard_peak_and_drawdown():
    """Same loss, with and without a deposit: money totals move, drawdown % must not."""
    import flask_dashboard as fd
    class Exchange:
        def fetch_ohlcv(self, *a, limit=300, **k):
            x = 100 + np.random.default_rng(0).normal(0, 1, limit).cumsum() * .1
            return [[i * 86_400_000, v, v + 1, v - 1, v, 10.] for i, v in enumerate(x)]
    fd._build_exchange = Exchange
    b = fresh(); p = UP + [70.] * 3; day(b, p, N + 10); day(b, p, N + 11)
    fd._cache_ts = -1e9; before = dict(fd.fetch_data()); assert before["drawdown_pct"] > 30, before.get("error")
    deposit(10); day(b, p, N + 12)
    fd._cache_ts = -1e9; after = fd.fetch_data()
    assert not after.get("error"), after["error"]
    close(after["balance"], before["balance"] + 10, 1e-3); close(after["drawdown_pct"], before["drawdown_pct"], 1e-2)
    close(after["peak"], b.risk.peak_balance, .1)


def test_long_run_matches_independent_sim():
    """Real price history, monthly deposits, random restarts, vs a separate cash/BTC simulator."""
    if not opts.prices: return "skipped, needs --prices"
    c = pd.read_csv(opts.prices)["close"].dropna().values
    config.MAX_DRAWDOWN_KILL_SWITCH = 9; rng = random.Random(1)
    b = fresh(); cash, btc, paid = 30., 0., 30.
    for i in range(N + 5, len(c)):
        px, long = c[i], c[i] > c[i - N + 1:i + 1].mean()
        if i % 30 == 0: deposit(10)
        if rng.random() < .02: b.db.close(); b = start()
        day(b, c, i)
        if not long and btc: cash, btc = cash + btc * px * .9995 * .999, 0.
        if i % 30 == 0: cash += 10; paid += 10
        if long and (not btc or i % 30 == 0):
            spend = cash * .98 if not btc else min(cash, 9.8); btc += spend / (px * 1.0005); cash -= spend * 1.001
    got, want = b.paper_eng.equity(c[-1]), cash + btc * c[-1]
    config.MAX_DRAWDOWN_KILL_SWITCH = .55
    assert abs(got / want - 1) < .03, (got, want)
    return f"paid in ${paid:.0f}, bot ${got:.0f}, independent sim ${want:.0f}"


def test_no_deposits_same_trades_as_original():
    """The fixes may change fees, never decisions."""
    if not (opts.baseline and opts.prices): return "skipped, needs --baseline and --prices"
    sp = importlib.util.spec_from_file_location("bot_original", opts.baseline); old = importlib.util.module_from_spec(sp); sp.loader.exec_module(old)
    old.logger.setLevel("ERROR"); c = pd.read_csv(opts.prices)["close"].dropna().values
    def run(mod):
        b, out, rng = fresh(mod), [], random.Random(2)
        for i in range(N + 5, len(c)):
            if rng.random() < .02: b.db.close(); b = start(mod)
            day(b, c, i, mod); out.append((b.paper_eng.in_trade, b.risk.kill_switch))
        return out, b
    (a, ob), (z, nb) = run(old), run(bot)
    assert a == z
    booked = 30 + nb.db.execute("SELECT SUM(pnl_usdt) FROM trades").fetchone()[0]
    close(nb.paper_eng.balance, booked, .01)
    return f"{len(a)} days, same positions; final ${ob.paper_eng.balance:.2f} -> ${nb.paper_eng.balance:.2f}"


def test_fees_charged_once_with_or_without_restart():
    p = UP + [110., 50.]; ends = []
    for restart in (False, True):
        b = fresh(); day(b, p, N + 10); day(b, p, N + 11)
        if restart: b.db.close(); b = start()
        held = b.paper_eng.balance; day(b, p, N + 12); ends.append((held, b.paper_eng.balance, b.risk.current_balance))
        close(b.paper_eng.balance, 30 + b.db.execute("SELECT pnl_usdt FROM trades").fetchone()[0], 1e-4)
        close(b.risk.current_balance, b.paper_eng.balance, 1e-4)
    for x, y in zip(*ends): close(x, y, 1e-4)


CRASH = UP + [400., 170., 170., 170., 170., 50., 120., 125., 500., 200., 200., 50., 130.]      # 170 is far above the average: the filter keeps holding


def test_kill_switch_sells_while_holding():
    b = fresh(); msgs = []; bot.send_telegram = lambda m, *a: msgs.append(m)
    day(b, CRASH, N + 10); day(b, CRASH, N + 11); assert b.paper_eng.in_trade and not b.risk.kill_switch
    b.db.close(); b = start(); bot.send_telegram = lambda m, *a: msgs.append(m)   # peak survives a restart
    day(b, CRASH, N + 12)
    assert b.risk.kill_switch and not b.paper_eng.in_trade and any("KILL SWITCH" in m for m in msgs)
    cash = b.paper_eng.balance; day(b, CRASH, N + 13); assert not b.paper_eng.in_trade and b.paper_eng.balance == cash
    b = start(); assert b.risk.kill_switch and not b.paper_eng.in_trade
    deposit(10); day(b, CRASH, N + 13); assert ledger.pending(b.db)              # waits while stopped
    # Manual reset still works, and does not trip again at once
    sys.argv = ["bot.py", "--toggle-kill-switch"]; bot.main(); b = start()
    day(b, CRASH, N + 14); assert b.paper_eng.in_trade
    day(b, CRASH, N + 15); assert b.paper_eng.in_trade and not b.risk.kill_switch


def test_auto_restart_every_time():
    b = fresh(); msgs = []; seen = []
    for i in range(10, len(CRASH) - N):
        if i == 14: deposit(10)
        b.db.close(); b = start(); bot.send_telegram = lambda m, *a: msgs.append(m)   # restart daily
        day(b, CRASH, N + i); seen.append((b.paper_eng.in_trade, b.risk.kill_switch))
        if i == 17: close(b.risk.peak_balance, b.paper_eng.balance, .1); assert not ledger.pending(b.db)
    H, S, OK = (True, False), (False, True), None
    # 110 buy, 400, 170 stop, 170 wait x3, 50 below, 120 restart, 125, 500, 200 stop AGAIN, wait, 50 below, 130 restart
    assert seen == [H, H, S, S, S, S, S, H, H, H, S, S, S, H], seen
    assert sum("KILL SWITCH" in m for m in msgs) == 2 and sum("trading again" in m for m in msgs) == 2


def test_manual_stop_never_restarts():
    b = fresh(); b.risk._engage_kill_switch("Manual activation via CLI")
    for restart in (False, True):
        if restart: b = start()
        for i in (16, 17): day(b, CRASH, N + i)
        assert b.risk.kill_switch and not b.paper_eng.in_trade


def test_crash_during_the_sale():
    for at in ("log_trade", "_persist_trend_state"):        # before / after the sale is booked
        b = fresh(); day(b, CRASH, N + 10); day(b, CRASH, N + 11)
        boom = lambda *a: (_ for _ in ()).throw(RuntimeError("crash")); keep = bot.log_trade
        if at == "log_trade": bot.log_trade = boom
        else: b._persist_trend_state = boom
        try: day(b, CRASH, N + 12); raise AssertionError("no crash")
        except RuntimeError: pass
        bot.log_trade = keep; b.db.close(); b = start(); day(b, CRASH, N + 12)
        assert not b.paper_eng.in_trade and b.risk.kill_switch, at
        assert b.db.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 1, at
        for i in range(13, 18): day(b, CRASH, N + i)
        assert b.paper_eng.in_trade and not b.risk.kill_switch, at


def test_auto_restart_on_real_prices():
    """A tight 20% limit forces many stops; positions must match separately written rules."""
    if not opts.prices: return "skipped, needs --prices"
    c = pd.read_csv(opts.prices)["close"].dropna().values; config.MAX_DRAWDOWN_KILL_SWITCH = .20
    rng = random.Random(3); b = fresh(); cash, btc, peak, stopped, below, stops, agree = 30., 0., 30., False, False, 0, 0
    days = range(N + 5, len(c))
    for i in days:
        px, long = c[i], c[i] > c[i - N + 1:i + 1].mean()
        if rng.random() < .02: b.db.close(); b = start()
        day(b, c, i)
        eq = cash + btc * px; peak = max(peak, eq)
        if btc and (not long or eq <= peak * .8):
            cash += btc * px * .9995 * .999; btc = 0.
            if cash <= peak * .8: stopped, below, stops = True, not long, stops + 1
        elif not btc:
            below |= not long
            if long and (not stopped or below):
                if stopped: stopped, peak = False, cash
                btc = cash * .98 / (px * 1.0005); cash *= 1 - .98 * 1.001
        agree += (bool(btc), stopped) == (b.paper_eng.in_trade, b.risk.kill_switch)
    config.MAX_DRAWDOWN_KILL_SWITCH = .55
    assert agree == len(days) and stops >= 3, (agree, len(days), stops)
    return f"{stops} stops and restarts, all {agree} days match"


def test_kill_switch_leaves_normal_drops_alone():
    b = fresh(); p = UP + [400., 200.]                                           # -50% from the top
    for i in (10, 11, 12): day(b, p, N + i)
    assert b.paper_eng.in_trade and not b.risk.kill_switch and .45 < b.risk.drawdown() < .55
    import flask_dashboard as fd                                                 # dashboard shows the same peak
    st = __import__("json").load(open(config.TREND_STATE_FILE)); close(st["peak_equity"], b.risk.peak_balance)


if __name__ == "__main__":
    tests = {k: v for k, v in globals().items() if k.startswith("test_")}
    if opts.only:
        failed = 0
        for name in opts.only.split(","):
            try: print("PASS", name, tests[name]() or "")
            except Exception: failed += 1; print("FAIL", name); traceback.print_exc(file=sys.stdout)
        sys.exit(failed)
    slow = ["test_no_deposits_same_trades_as_original", "test_long_run_matches_independent_sim", "test_auto_restart_on_real_prices"]
    def spawn(group):                                       # own process each: config is global
        extra = [x for k in ("baseline", "prices") if getattr(opts, k) for x in (f"--{k}", str(getattr(opts, k)))]
        return subprocess.run([sys.executable, str(ROOT / "test_deposits.py"), "--only", group, *extra], capture_output=True, text=True)
    with ThreadPoolExecutor(3) as pool:
        runs = list(pool.map(spawn, [*slow, ",".join(t for t in tests if t not in slow)]))
    for r in runs: print("\n".join(l for l in r.stdout.splitlines() if r.returncode or l.startswith("PASS")), r.stderr[-1500:] if r.returncode else "")
    sys.exit(any(r.returncode for r in runs))
