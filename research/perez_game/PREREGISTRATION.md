# H14 (game theory) and H15 (Perez) - pre-registration, 2026-12-24

Written BEFORE any result was seen. Isolated research: imports nothing from the bot.

Baseline: deployed H12 rule (long if daily close > SMA150, else cash; 0.10% per flip).
All candidates are all-in/all-out long/flat, decided on closed candles, applied next day.
On-chain data is lagged one extra day because it is published after the close.

## Candidates (primary parameters fixed here)
| id | idea | rule |
|---|---|---|
| G1 | Repeated game vs nature (Hedge / multiplicative weights) | experts = SMA 20..300, cash, B&H; weight = exp(eta * log wealth), eta=1; long if weighted vote > 0.5 |
| G2 | Crowding game | baseline, but cash when 30d mean perp funding > 90th pct of its own past (from 2019) |
| G3 | Minority game (Challet-Zhang) | agents play weekly up/down history; baseline, but cash when simulated crowd buying > 90th pct of past |
| P1 | Perez Frenzy | baseline, but cash when MVRV > 90th pct of trailing 4y (financial value decoupled from capital invested) |
| P2 | Perez recoupling after the crash | baseline, or long when MVRV < 1 |
| P3 | Perez decoupling from production | baseline, but cash when 1y price growth minus 1y network growth (addresses, hash rate) > 90th pct of trailing 4y |
| P12 | Perez phases | P1 veto + P2 entry (entry wins) |
| ALL | Combined | G1 signal, G2 + P1 vetoes, P2 entry |

## Gates (all vs baseline on the identical window)
1. CAGR higher, and max drawdown no more than 2pp worse
2. Edge still positive after deleting its single best year
3. At least 75% of neighbouring settings (parameter x SMA 100/150/200) have a positive edge
4. Beats the same overlay shifted to random dates: p < 0.05 = promising; Holm-adjusted over 8 = adopt
5. Positive edge on the 2012-2017 holdout, where the data exists

All 5 with Holm = ADOPT. 1,2,3,5 with raw p<0.05 = FORWARD-TEST ON PAPER. Otherwise REJECT.

## Known limit
Perez describes ~50-year surges. BTC has about 16 years of data: at most part of ONE surge.
This tests crypto-scale proxies of her mechanism, not her theory.
