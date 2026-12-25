"""Public, key-free data for H14/H15. Cached in data/perez_game (gitignored)."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import time
import pandas as pd
import requests

CACHE = Path(__file__).resolve().parents[2] / "data" / "perez_game"
DAY = 86_400_000


def _get(url, **params):
    r = requests.get(url, params=params, timeout=30)
    r.raise_for_status()
    return r.json()


def spot():
    rows, since = [], 1501545600000
    while True:
        b = _get("https://api.binance.com/api/v3/klines", symbol="BTCUSDT", interval="1d",
                 startTime=since, limit=1000)
        rows += b
        if len(b) < 1000:
            break
        since = b[-1][0] + DAY
    rows = [r for r in rows if r[6] < time.time() * 1000]  # closed candles only
    return pd.Series([float(r[4]) for r in rows], pd.to_datetime([r[0] for r in rows], unit="ms"), name="close")


def funding():
    rows, since = [], 1567900000000
    while True:
        b = _get("https://fapi.binance.com/fapi/v1/fundingRate", symbol="BTCUSDT", startTime=since, limit=1000)
        rows += b
        if len(b) < 1000:
            break
        since = b[-1]["fundingTime"] + 1
    s = pd.Series([float(r["fundingRate"]) for r in rows], pd.to_datetime([r["fundingTime"] for r in rows], unit="ms"))
    return s.resample("1D").mean().rename("funding")


def chain():
    j = _get("https://community-api.coinmetrics.io/v4/timeseries/asset-metrics", assets="btc", frequency="1d",
             metrics="PriceUSD,CapMVRVCur,AdrActCnt,HashRate", start_time="2010-07-18", page_size=10000)
    assert "next_page_token" not in j, "unexpected second page"
    d = pd.DataFrame(j["data"])
    d.index = pd.to_datetime(d.pop("time")).dt.tz_localize(None)
    return d.drop(columns="asset").astype(float)


def load():
    f = CACHE / "daily.csv"
    if not f.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        with ThreadPoolExecutor(3) as ex:
            a, b, c = [ex.submit(fn) for fn in (spot, funding, chain)]
            df = pd.concat([c.result(), a.result(), b.result()], axis=1)
        df.loc[:max(a.result().index[-1], pd.Timestamp(0))].to_csv(f)
    df = pd.read_csv(f, index_col=0, parse_dates=True)
    assert (df.index.to_series().diff().dropna() == pd.Timedelta("1D")).all(), "gap in dates"
    return df
