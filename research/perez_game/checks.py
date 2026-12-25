"""Harness checks: parity with original H12 code, no look-ahead, placebo calibration."""
import importlib.util, sys
from concurrent.futures import ProcessPoolExecutor
import numpy as np, pandas as pd
import lab
df = lab.load(); p = lab.price(df); base = lab.trend(p, 150)


def parity(path):
    sp = importlib.util.spec_from_file_location("tf", path); tf = importlib.util.module_from_spec(sp); sp.loader.exec_module(tf)
    d = df["close"].dropna().rename_axis("date").reset_index()
    o, c = tf.run_filter(d, 150), d.set_index("date")["close"]
    m = lab.stats(lab.net_log(c, lab.trend(c, 150)).iloc[151:])
    print("parity  original", round(o["cagr"], 4), round(o["maxdd"], 4), "| lab", round(m["cagr"], 4), round(m["dd"], 4))
    assert abs(o["cagr"] - m["cagr"]) < .002 and abs(o["maxdd"] - m["dd"]) < .002


def truncated(cut):
    full, _ = lab.signals(df); s, _ = lab.signals(df.iloc[:cut])
    return sum(int((s[k] != full[k].iloc[:cut]).sum()) for k in full)


def null_p(seed):
    """A meaningless overlay: random 20-day vetoes covering ~10% of days."""
    rng = np.random.default_rng(seed)
    blk = np.repeat(rng.random(len(p) // 20 + 1) < .1, 20)[:len(p)]
    return lab.placebo(p, base, base & ~blk, lab.MAIN, step=7)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        parity(sys.argv[1])
    with ProcessPoolExecutor(3) as ex:
        bad = sum(ex.map(truncated, np.linspace(2500, len(df) - 2, 15).astype(int)))
        ps = np.array(list(ex.map(null_p, range(400), chunksize=20)))
    print("look-ahead mismatches over 15 truncations:", bad); assert bad == 0
    good = base & ~((p.pct_change().shift(-1) < -.03) & (np.random.default_rng(0).random(len(p)) < .3))
    print("placebo p, overlay with planted edge:", round(lab.placebo(p, base, good, lab.MAIN), 4))
    print("placebo false-positive rate, 400 random overlays:", (ps < .05).mean(), "(target ~0.05)")
