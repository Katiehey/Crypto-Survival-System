"""Post-hoc diagnostics (not gates): where do the P2/P3 edges come from?"""
import pandas as pd, lab
df = lab.load(); p = lab.price(df); s, _ = lab.signals(df)
B = lab.net_log(p, s["base"])
for k in ("P3", "P2"):
    e = lab.net_log(p, s[k]) - B
    print(k, "edge by year 2012+:", e["2012":].groupby(e["2012":].index.year).sum().round(2).to_dict())
    d = s[k] != s["base"]; g = (d != d.shift()).cumsum()[d]
    eps = pd.DataFrame([(x.index[0].date(), x.index[-1].date(), len(x), round(e.shift(-1)[x.index].sum(), 2)) for _, x in d[d].groupby(g)],
                       columns=["from", "to", "days", "edge"])
    m = eps[pd.to_datetime(eps["from"]) >= "2017-01-01"]
    print(len(m), "episodes since 2017; largest by |edge|:"); print(m.reindex(m.edge.abs().sort_values(ascending=False).index).head(8).to_string(index=False))
print("\nstart-date sensitivity (CAGR / maxDD)")
for a in ("2012-01-01", "2017-01-01", "2017-08-17", "2018-01-14", "2019-01-01", "2020-01-01", "2022-01-01"):
    print(a, {k: tuple(round(lab.stats(lab.net_log(p, s[k])[a:])[m], 3) for m in ("cagr", "dd")) for k in ("base", "P3", "P2")})
print("MVRV now", df.CapMVRVCur.iloc[-1])
