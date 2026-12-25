"""
test_deposits.py — Deposits, fees and kill switch, checked against the real bot loop.

Usage: python test_deposits.py [--baseline bot_original.py] [--prices daily.csv]
Runs in a temp folder. Never reads .env, the network, Telegram or the real database.
"""
import argparse, importlib.util, os, random, sqlite3, subprocess, sys, tempfile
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
    config.TRADING_MODE = "live"
    try: bot.main(); raise AssertionError("live accepted")
    except SystemExit: pass
    finally: config.TRADING_MODE = "paper"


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


CRASH = UP + [400., 170., 170., 170., 50., 50.]      # 170 is far above the average: the filter keeps holding


def test_kill_switch_sells_while_holding():
    b = fresh(); msgs = []; bot.send_telegram = lambda m, *a: msgs.append(m)
    day(b, CRASH, N + 10); day(b, CRASH, N + 11); assert b.paper_eng.in_trade and not b.risk.kill_switch
    b.db.close(); b = start(); bot.send_telegram = lambda m, *a: msgs.append(m)   # peak survives a restart
    day(b, CRASH, N + 12)
    assert b.risk.kill_switch and not b.paper_eng.in_trade and any("KILL SWITCH" in m for m in msgs)
    cash = b.paper_eng.balance; day(b, CRASH, N + 13); assert not b.paper_eng.in_trade and b.paper_eng.balance == cash
    b = start(); assert b.risk.kill_switch and not b.paper_eng.in_trade
    deposit(10); day(b, CRASH, N + 13); assert ledger.pending(b.db)              # waits while stopped
    # Reset: trading resumes and does not trip again at once
    sys.argv = ["bot.py", "--toggle-kill-switch"]; bot.main(); b = start()
    day(b, CRASH, N + 13); assert b.paper_eng.in_trade
    day(b, CRASH, N + 14); assert b.paper_eng.in_trade and not b.risk.kill_switch


def test_kill_switch_leaves_normal_drops_alone():
    b = fresh(); p = UP + [400., 200.]                                           # -50% from the top
    for i in (10, 11, 12): day(b, p, N + i)
    assert b.paper_eng.in_trade and not b.risk.kill_switch and .45 < b.risk.drawdown() < .55
    import flask_dashboard as fd                                                 # dashboard shows the same peak
    st = __import__("json").load(open(config.TREND_STATE_FILE)); close(st["peak_equity"], b.risk.peak_balance)


if __name__ == "__main__":
    tests = {k: v for k, v in globals().items() if k.startswith("test_")}
    if opts.only:                                           # one test per process: config is global
        print("PASS", opts.only, tests[opts.only]() or ""); sys.exit()
    def spawn(name):
        extra = [x for k in ("baseline", "prices") if getattr(opts, k) for x in (f"--{k}", str(getattr(opts, k)))]
        return name, subprocess.run([sys.executable, str(ROOT / "test_deposits.py"), "--only", name, *extra],
                                    capture_output=True, text=True)
    failed = 0
    with ThreadPoolExecutor(3) as pool:
        for name, r in pool.map(spawn, sorted(tests, key=lambda n: n not in ("test_no_deposits_same_trades_as_original", "test_long_run_matches_independent_sim"))):
            failed += r.returncode != 0
            print(r.stdout.strip().splitlines()[-1] if r.returncode == 0 else f"FAIL {name}\n{r.stderr[-1500:]}")
    sys.exit(failed)
