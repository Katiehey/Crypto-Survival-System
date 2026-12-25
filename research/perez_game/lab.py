"""H14 (game theory) + H15 (Perez) overlays on the H12 trend filter.
Rules and gates: PREREGISTRATION.md. Run: python lab.py
Convention (same as H12): signal at close[t] earns the return t -> t+1; 0.10% per flip.
"""
import sys
from pathlib import Path
import numpy as np
import pandas as pd
sys.path.insert(0, str(Path(__file__).parent))
from data import load

FEE, MAIN, HOLD = 0.001, "2018-01-14", ("2012-01-01", "2018-01-13")
PRIMARY = dict(sma=150, q=0.90, eta=1.0, m=4, mvrv=1.0)
SWEEP = {"G1": ("eta", [.25, .5, 1, 2, 4]), "G2": ("q", [.80, .85, .90, .95]),
         "G3": ("q", [.80, .85, .90, .95]), "P1": ("q", [.80, .85, .90, .95]),
         "P2": ("mvrv", [.8, .9, 1.0, 1.1]), "P3": ("q", [.80, .85, .90, .95]),
         "P12": ("q", [.80, .85, .90, .95]), "ALL": ("q", [.80, .85, .90, .95])}
IDS = list(SWEEP)


def price(df):
    return df["close"].fillna(df["PriceUSD"])          # CoinMetrics before Binance existed


def trend(p, n):
    return p > p.rolling(n).mean()


def net_log(p, sig):
    """Daily net log return of a 0/1 signal decided at the previous close."""
    pos = sig.astype(float).shift(1, fill_value=0.0)
    r = p.pct_change().fillna(0.0)
    return np.log1p(pos * r - pos.diff().abs().fillna(0.0) * FEE)


_CACHE = {}


def cached(fn):
    """Price-only features do not depend on the SMA/threshold sweeps, so compute each once."""
    def wrap(p, x):
        key = (fn.__name__, len(p), p.index[-1], x)
        if key not in _CACHE:
            _CACHE[key] = fn(p, x)
        return _CACHE[key]
    return wrap


@cached
def hedge(p, eta):
    votes = pd.concat([trend(p, n) for n in (20, 50, 100, 150, 200, 250, 300)]
                      + [pd.Series(False, p.index), pd.Series(True, p.index)], axis=1).astype(float)
    wealth = pd.concat([net_log(p, votes.iloc[:, i]) for i in range(votes.shape[1])], axis=1).cumsum()
    w = np.exp(eta * (wealth.values - wealth.values.max(1, keepdims=True)))
    return pd.Series((w * votes.values).sum(1) / w.sum(1) > 0.5, p.index)


@cached
def minority_crowd(p, m, seeds=20, agents=301, memory=52):
    """Predicted net crowd buying for the coming week, from agents that seek the minority side."""
    wk = p[p.index.dayofweek == 6]
    s = np.sign(wk.pct_change().fillna(0).values)
    rng = np.random.default_rng(7)
    table = rng.choice([-1, 1], size=(seeds, agents, 2, 2 ** m))
    score = rng.random((seeds, agents, 2)) * 1e-6
    out, mu, act = np.full(len(s), np.nan), 0, None
    for t in range(1, len(s)):
        if act is not None:
            score = score * (1 - 1 / memory) - act * s[t]   # paid for being opposite the realised move
        mu = ((mu << 1) | int(s[t] > 0)) & (2 ** m - 1)
        act = table[..., mu]
        if t >= m:
            pick = score.argmax(-1)[..., None]
            out[t] = np.take_along_axis(act, pick, -1).mean()
    return pd.Series(out, wk.index)


def rank4y(x):
    return x.rolling(1460, min_periods=365).rank(pct=True)


def overlays(df, k):
    """(veto, entry, valid) boolean series per feature; on-chain inputs lagged one day."""
    p, ch = price(df), df[["CapMVRVCur", "AdrActCnt", "HashRate"]].shift(1)
    fr = df["funding"].rolling(30).mean().expanding(365).rank(pct=True)
    crowd = minority_crowd(p, k["m"]).expanding(52).rank(pct=True).reindex(p.index).ffill()
    grow = lambda x: np.log(x.rolling(30).mean()).diff(365)
    gap = np.log(p).diff(365) - (grow(ch["AdrActCnt"]) + grow(ch["HashRate"])) / 2
    return {"G2": fr > k["q"], "G3": crowd > k["q"], "P1": rank4y(ch["CapMVRVCur"]) > k["q"],
            "P3": rank4y(gap) > k["q"], "P2": ch["CapMVRVCur"] < k["mvrv"]}, fr.first_valid_index()


def signals(df, **kw):
    k = {**PRIMARY, **kw}
    p = price(df)
    base, (o, fstart) = trend(p, k["sma"]), overlays(df, k)
    g1 = hedge(p, k["eta"])
    return {"base": base, "G1": g1, "G2": base & ~o["G2"], "G3": base & ~o["G3"], "P1": base & ~o["P1"],
            "P2": base | o["P2"], "P3": base & ~o["P3"], "P12": (base & ~o["P1"]) | o["P2"],
            "ALL": (g1 & ~o["G2"] & ~o["P1"]) | o["P2"]}, fstart


def stats(lr):
    eq = np.exp(np.r_[0, lr.cumsum()])
    dd = (eq / np.maximum.accumulate(eq) - 1).min()
    cagr = eq[-1] ** (365.25 / len(lr)) - 1
    r = np.expm1(lr)
    return dict(cagr=cagr, dd=dd, calmar=cagr / -dd if dd < 0 else np.nan, sharpe=r.mean() / r.std() * 365 ** .5)


def placebo(p, base, cand, lo, step=1):
    """Share of circular date-shifts of the overlay that do at least as well as the real timing."""
    b, c = base[lo:].values, cand[lo:].values
    r = p.pct_change()[lo:].values[1:]
    veto, entry, T = b & ~c, ~b & c, len(b)

    def total(sig):                                     # sig: (n, T)
        pos = sig.astype(float)
        flips = np.abs(np.diff(pos, axis=1, prepend=0))[:, :-1]
        return np.log1p(pos[:, :-1] * r - flips * FEE).sum(1)
    real, res = total(c[None])[0], []
    for s in np.array_split(np.arange(30, T - 30, step), 12):
        ix = (np.arange(T)[None] - s[:, None]) % T
        res.append(total((b & ~veto[ix]) | entry[ix]))
    res = np.concatenate(res)
    return (1 + (res >= real - 1e-12).sum()) / (1 + len(res))


def evaluate(df, sig, fstart, name):
    p, start = price(df), pd.Timestamp(MAIN)
    if name == "G2":
        start = max(start, fstart)
    lb, lc = net_log(p, sig["base"]), net_log(p, sig[name])
    b, c, e = stats(lb[start:]), stats(lc[start:]), (lc - lb)[start:]
    yr = e.groupby(e.index.year).sum()
    h = np.nan if name == "G2" else stats(lc[HOLD[0]:HOLD[1]])["cagr"] - stats(lb[HOLD[0]:HOLD[1]])["cagr"]
    return dict(id=name, **c, b_cagr=b["cagr"], b_dd=b["dd"], b_calmar=b["calmar"], flips=int(sig[name][start:].astype(int).diff().abs().sum()),
                days_changed=int((sig[name] != sig["base"])[start:].sum()), ex_best=yr.sum() - yr.max(),
                best_year=int(yr.idxmax()), hold_edge=h, p=placebo(p, sig["base"], sig[name], start)), yr


def neighbours(df, name):
    key, vals = SWEEP[name]
    p, res = price(df), []
    for v in vals:
        for n in (100, 150, 200):
            s, f = signals(df, sma=n, **{key: v})
            st = max(pd.Timestamp(MAIN), f) if name == "G2" else pd.Timestamp(MAIN)
            res.append((net_log(p, s[name]) - net_log(p, s["base"]))[st:].sum())
    return np.array(res).reshape(len(vals), 3)


def main():
    from concurrent.futures import ProcessPoolExecutor
    df = load()
    sig, f = signals(df)
    p = price(df)
    print(f"data to {df.index[-1].date()}; main window from {MAIN}; funding rank valid from {f.date()}")
    bh = pd.Series(True, p.index)
    for nm, s in (("B&H", bh), ("base", sig["base"])):
        for w, (a, z) in {"main": (MAIN, None), "holdout": HOLD}.items():
            print(f"{nm:5}{w:8}", {k: round(v, 3) for k, v in stats(net_log(p, s)[a:z]).items()})
    with ProcessPoolExecutor(4) as ex:
        nb = dict(zip(IDS, ex.map(neighbours, [df] * 8, IDS)))
    rows, years = [], {}
    for i in IDS:
        r, years[i] = evaluate(df, sig, f, i)
        r["nbr"] = (nb[i] > 0).mean()
        rows.append(r)
    t = pd.DataFrame(rows).set_index("id")
    o = t["p"].sort_values()
    t["holm"] = (o * np.arange(8, 0, -1)).cummax().clip(upper=1)
    t["g1"] = (t.cagr > t.b_cagr) & (t.dd >= t.b_dd - .02)
    t["g2"], t["g3"] = t.ex_best > 0, t.nbr >= .75
    t["g4"], t["g5"] = t.p < .05, t.hold_edge > 0
    allbut = t.g1 & t.g2 & t.g3 & t.g5 & t.g4
    t["verdict"] = np.where(allbut & (t.holm < .05), "ADOPT", np.where(allbut, "PAPER-TEST", "REJECT"))
    pd.set_option("display.width", 220, "display.max_columns", 40)
    print(t.drop(columns=["verdict"] + [f"g{i}" for i in range(1, 6)]).round(3).to_string())
    print(t[[f"g{i}" for i in range(1, 6)] + ["verdict"]].to_string())
    print("\nlog-return edge vs baseline by year"); print(pd.DataFrame(years).round(2).to_string())
    print("\nneighbour edges (rows=param, cols=SMA100/150/200)")
    for i in IDS:
        print(i, SWEEP[i][0], dict(zip(SWEEP[i][1], nb[i].round(2).tolist())))
    print("\nsignal at latest close:", {k: int(s.iloc[-1]) for k, s in sig.items()})
    t.to_csv(Path(__file__).parent / "results.csv")


if __name__ == "__main__":
    main()
