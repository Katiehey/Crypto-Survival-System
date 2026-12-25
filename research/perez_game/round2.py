"""Round 2: H16 behavioural (B1), H17 half-size recoupling (B2). Rules: PREREGISTRATION_2.md"""
from concurrent.futures import ProcessPoolExecutor
import numpy as np, pandas as pd
import lab

df = lab.load(); P = lab.price(df)
VALS = {"B1": [.05, .10, .15, .20], "B2": [.8, .9, 1.0, 1.1]}
PRIM = {"B1": .10, "B2": 1.0}
SIZE = {"B1": 1.0, "B2": 0.5}


def prospect_value(p, n=60, a=.88, lam=2.25, g=.61, d=.69):
    r = p.pct_change().fillna(0).values
    x = np.sort(np.lib.stride_tricks.sliding_window_view(r, n), axis=1)
    w = lambda q, c: q ** c / (q ** c + (1 - q) ** c) ** (1 / c)
    i = np.arange(n)
    loss = w((i + 1) / n, d) - w(i / n, d)
    gain = w((n - i) / n, g) - w((n - i - 1) / n, g)
    m = np.abs(x) ** a
    return pd.Series(np.r_[np.full(n - 1, np.nan), np.where(x < 0, -lam * m * loss, m * gain).sum(1)], p.index)


def entry(d, name, v):
    p = lab.price(d)
    if name == "B1":
        return (lab.rank4y(prospect_value(p)) <= v) & lab.trend(p, 20)
    return d["CapMVRVCur"].shift(1) < v


def position(d, name, v=None, sma=150):
    b = lab.trend(lab.price(d), sma).astype(float)
    return b, np.maximum(b, SIZE[name] * entry(d, name, PRIM[name] if v is None else v))


def edge(name, v, sma):
    b, c = position(df, name, v, sma)
    return (lab.net_log(P, c) - lab.net_log(P, b))[lab.MAIN:].sum()


def placebo(name):
    b, c = (x[lab.MAIN:].values for x in position(df, name))
    e = entry(df, name, PRIM[name])[lab.MAIN:].values * SIZE[name]
    r, T = P.pct_change()[lab.MAIN:].values[1:], len(b)
    def total(pos):
        return np.log1p(pos[:, :-1] * r - np.abs(np.diff(pos, axis=1, prepend=0))[:, :-1] * lab.FEE).sum(1)
    real = total(c[None])[0]
    res = np.concatenate([total(np.maximum(b, e[(np.arange(T)[None] - s[:, None]) % T]))
                          for s in np.array_split(np.arange(30, T - 30), 12)])
    return (1 + (res >= real - 1e-12).sum()) / (1 + len(res))


def drift(pos, start):
    """Trade only when the target changes; let the holding drift in between."""
    x, r = pos.shift(1, fill_value=0.)[start:].values, P.pct_change()[start:].values
    cash, coin, last, out = 1., 0., 0., []
    for t, ret in zip(x, r):
        v0 = cash + coin
        if t != last:
            trade = t * v0 - coin
            cash, coin, last = cash - trade - abs(trade) * lab.FEE, coin + trade, t
        coin *= 1 + ret
        out.append(np.log((cash + coin) / v0))
    return lab.stats(np.array(out))


def mismatches(cut):
    return sum(int((position(df.iloc[:cut], n)[1] != position(df, n)[1].iloc[:cut]).sum()) for n in VALS)


def main():
    f = lambda s: f"CAGR {s['cagr']:.3f} DD {s['dd']:.3f} Calmar {s['calmar']:.2f}"
    with ProcessPoolExecutor(3) as ex:
        ps = dict(zip(VALS, ex.map(placebo, VALS)))
        bad = sum(ex.map(mismatches, np.linspace(2500, len(df) - 2, 15).astype(int)))
    print("look-ahead mismatches:", bad); assert bad == 0
    old = pd.read_csv(lab.Path(__file__).parent / "results.csv", index_col="id")["p"]
    o = pd.concat([old, pd.Series(ps)]).sort_values()
    holm = (o * np.arange(len(o), 0, -1)).cummax().clip(upper=1)
    for n in VALS:
        b, c = position(df, n); lb, lc = lab.net_log(P, b), lab.net_log(P, c)
        sb, sc = lab.stats(lb[lab.MAIN:]), lab.stats(lc[lab.MAIN:])
        e = (lc - lb)[lab.MAIN:]; yr = e.groupby(e.index.year).sum()
        nb = pd.DataFrame({s: {v: edge(n, v, s) for v in VALS[n]} for s in (100, 150, 200)})
        a, z = lab.HOLD; hb, hc = lab.stats(lb[a:z]), lab.stats(lc[a:z])
        g = [sc["cagr"] > sb["cagr"] and sc["dd"] >= sb["dd"] - .02, yr.sum() - yr.max() > 0,
             (nb.values > 0).mean() >= .75, ps[n] < .05, hc["cagr"] > hb["cagr"]]
        verdict = "REJECT" if not all(g) else "ADOPT" if holm[n] < .05 else "PAPER-TEST"
        print(f"\n== {n}: {f(sc)} | baseline {f(sb)}\n gates {g} p={ps[n]:.4f} holm={holm[n]:.3f} -> {verdict}")
        print(" holdout", f(hc), "| baseline", f(hb)); print(" drift version", f(drift(c, lab.MAIN)))
        print(" edge by year", yr.round(2).to_dict()); print(" neighbours\n", nb.round(2).to_string())
        print(" days changed", int((b != c)[lab.MAIN:].sum()), "| position now", c.iloc[-1])
        for s in ("2017-01-01", "2017-08-17", "2019-01-01", "2020-01-01", "2022-01-01"):
            print("  from", s, f(lab.stats(lc[s:])), "| base", f(lab.stats(lb[s:])))
    b, c = position(df, "B2"); d = c != b
    ep = pd.DataFrame({"s": d[d].index})
    ep["g"] = (ep.s.diff() > pd.Timedelta("90D")).cumsum()
    print("\ncrash periods where B2 differs (gaps under 90d merged):")
    print(ep.groupby("g").s.agg(["min", "max", "count"]).to_string())


if __name__ == "__main__":
    main()
