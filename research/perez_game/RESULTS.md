# H14 / H15 results - 2026-12-24 (data to 2026-12-23)

**Verdict: all 8 candidates REJECTED under the gates in PREREGISTRATION.md. Keep H12 as is.**

Main window 2018-01-14 onward, fees on. Edge = CAGR minus the plain H12 filter on the same dates.

| id | CAGR | H12 | maxDD | H12 | placebo p | holdout edge | failed gates |
|---|---|---|---|---|---|---|---|
| G1 Hedge | 33.6% | 32.7% | -56.4% | -48.7% | 0.17 | negative | 1 2 4 5 |
| G2 Funding crowding (from 2020-10) | 35.0% | 47.6% | -44.1% | -44.1% | 0.95 | no data | 1 2 3 4 |
| G3 Minority game | 28.2% | 32.7% | -46.6% | -48.7% | 0.74 | positive | 1 2 3 4 |
| P1 Frenzy veto | 23.6% | 32.7% | -48.7% | -48.7% | 0.94 | negative | 1 2 3 4 5 |
| P2 Recoupling entry | 35.7% | 32.7% | -63.9% | -48.7% | 0.18 | positive | 1 4 |
| P3 Production decoupling | 41.4% | 32.7% | -44.8% | -48.7% | 0.014 (Holm 0.11) | negative | 5, Holm |
| P12 Perez phases | 26.4% | 32.7% | -63.9% | -48.7% | 0.71 | negative | 1 2 3 4 5 |
| ALL Combined | 26.3% | 32.7% | -61.2% | -48.7% | 0.39 | negative | 1 2 3 4 5 |

- P3 looks best only because the main window opens just after the Dec 2017 top. It had already
  been in cash through most of the 2017 rally. From 2017-01-01: 47.8% vs 68.7% CAGR. Since 2022: identical to H12.
- P2 raised CAGR from all seven start dates tried (overlapping, so not independent evidence), but by
  buying falling markets. Its -63.9% drawdown would trip the bot's 55% kill switch.
- Selling because the market looks euphoric or crowded was the consistent loser (G2, P1).

Checks: matches original H12 code (33.5% CAGR, -46.2% DD on its window); 0 look-ahead mismatches over 15
truncations; placebo false-positive rate 5.75% on 400 random overlays; planted edge detected.
Limits: daily closes, no slippage; holdout run to 2018-01-13; on-chain history as published today, not
point-in-time; Perez describes ~50-year surges, so this tests crypto-scale proxies, not her theory.

Reproduce: `python lab.py`, `python checks.py <path to trend_filter.py>`, `python diagnose.py`
