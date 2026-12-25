# H16 / H17 - round 2 pre-registration, 2026-12-24 (final round on this history)

Written BEFORE round 2 results. Same data, windows, fees, baseline and five gates as PREREGISTRATION.md.

| id | rule |
|---|---|
| B1 behavioural | Baseline (ride the herd), or long when others panic: prospect-theory value of the last 60 daily returns is in the lowest 10% of its trailing 4y AND close > SMA20 (panic selling has paused). Prospect-theory constants are the published Tversky-Kahneman ones (0.88, 2.25, 0.61, 0.69), not fitted |
| B2 half-size recoupling | Baseline 100%; otherwise 50% BTC while MVRV < 1; otherwise cash |

Neighbours: B1 cut-off 5/10/15/20%, B2 MVRV 0.8/0.9/1.0/1.1, each x SMA 100/150/200.
Holm adjustment is over all 10 candidates of both rounds.

Not blind: round 1 showed vetoes losing and P2 gaining, and that shaped both rules. B2 has P2's timing, so
its placebo p should land near P2's 0.18 and it will probably fail gate 4; the open question is drawdown.
Extra check: B2 headline assumes a constant 50%; also simulate buying once and letting it drift.
