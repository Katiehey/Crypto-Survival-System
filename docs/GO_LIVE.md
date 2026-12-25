# Picking this up later (written 2026-12-25)

Nothing here is merged or deployed. The bot still runs `main` on paper.

## Review order (each branch contains the ones above it)
| Branch | What to review |
|---|---|
| `fix/binance-testnet` | `BINANCE_TESTNET` was ignored, so test orders would have gone to the real exchange |
| `feature/deposits` | `--deposit`; new money never counts as profit or hides a drawdown |
| `feature/kill-switch-while-holding` | Kill switch checks open positions daily and sells; buying fee charged once |
| `feature/auto-restart` | After a drawdown stop, trading restarts on a fresh buy signal, every time |
| `feature/live-orders` | Real spot orders for the trend filter, locked by default |

Separate: `research/perez-game-theory`, 10 tested ideas, all rejected.

## Step 1 - deploy on paper
1. Run `python test_deposits.py` and `python test_live.py`. Check `main` for changes made since.
2. Back up the server's `data/trading.db`, `ops/trend_state.json` and `.env`.
3. Merge, update the server, restart the bot AND the dashboard. Easiest while the filter is in cash.
4. Leave it until it has completed at least one buy and one sell correctly.

## Step 2 - before real money
1. The API key must belong to the exchange the server uses: spot trading on, withdrawals OFF, limited to the
   server's IP address. `--live-check` can only verify key permissions on Binance.
2. In `.env`: `TRADING_MODE=live`, `STARTING_CAPITAL` = the USDT set aside, `LIVE_MAX_USDT` = the most to invest.
   On KuCoin, money must be in the Trading account, not Funding.
3. `python bot.py --live-check`. It places no orders.
4. One tiny real buy and sell, approved by the owner. Needs a small command that does not exist yet.

Never tested: an order that fills on a real exchange, or anything on real KuCoin.

## Know before starting
- 55% is not the most that can be lost: the kill switch restarts itself.
- A kill switch engaged by hand stops new decisions after a restart; it does not sell.
