[![make.fun](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/c/stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/wantorieta15/stocks-race-akun2-v3/rank.svg)](https://make.fun/c/stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/wantorieta15/stocks-race-akun2-v3/reward.svg)](https://make.fun/c/stocks-race-24h-20261202-0400)

# Stocks Race 24h — Mean-Reversion Bot v3 (Akun 2: @wantorieta15)

A tokenized-stock trading bot for the Make Fun competition
[Race a tokenized stock trading bot live for 24 hours](https://make.fun/c/stocks-race-24h-20261202-0400).
It trades NVDAX, QQQX, SPYX and TSLAX on 1-minute on-chain bars with $1,000
of paper money, speaking `agent-fun/bars-replay/v1` on stdin/stdout.
Pure Python 3 standard library, no network, no wall clock, no randomness —
fully deterministic (two runs produce byte-identical action logs).

This is a resubmission of v2 ("Ideal Axis", dev +$5.85, 46 trades). v3
keeps the v2 mean-reversion idea but retunes it after a parameter sweep
of ~1,000 variants on the published dev window: a slower 180-bar window,
a deeper 90 bps entry dip, bigger 45% entries, and longer-held exit legs.

## Strategy: slow Bollinger mean reversion, 6-leg exit

- **Entry:** close at least **90 bps below its 180-bar mean**, Bollinger
  z-score ≤ −1.0, and RSI(14) ≤ 40. One position per symbol, **45% of
  equity**. A single **scale-in** adds 5% of equity if the dip widens to
  80 bps (position at least 5 bars old, at most once). 5-bar cooldown
  after a full exit.
- **Exit in six legs** as the price reverts to its mean: leg k (k = 0..5)
  sells 1/(6−k) of what is left when z ≥ 0.1·k **or** the return vs
  average cost reaches 80·(k+1) bps (80/160/240/320/400/480 bps). Hard
  stop at −150 bps vs average cost, or after 240 bars held.
- **Why slow and deep:** 1-minute noise is ~5 bps while a full round
  trip costs ~35–42 bps in fees, slippage and impact, so fast mean
  reversion loses money after costs. The sweep showed shallower dips
  (50–60 bps) go negative on this window, while 90 bps with a 180-bar
  window concentrates on the multi-hour swings that pay for themselves.
- **State:** rebuilt from the `account` snapshot in every batch — fills
  are never trusted for bookkeeping (the lesson of v1, which stopped
  trading on the server after bar ~229 while maintaining state from
  `fills`).

## Backtest (local replay of the published dev window, exact fill model)

Driver replicates the harness engine: 10 bps fee, 5 bps slippage,
constant-product impact against each bar's open depth, fills at the next
bar's open, flatten at the end. Full dev window (1,440 bars,
1 Des 04:00 UTC – 2 Des 04:00 UTC):

| Window | Net PnL | Trades | Max DD |
|---|---|---|---|
| Full dev (0–1440) | **+$11.52** | **34** | 0.7% |
| Bars 0–480 (in-run) | $0.00 | — | — |
| Bars 480–960 (in-run) | +$13.23 | — | — |
| Bars 960–1440 (in-run) | −$1.71 | — | — |

Robustness: at 2× fees the same bot still makes +$6.46 on the dev
window. Neighbouring parameter values (dip 90–95 bps, lookback 180–210,
leg return 60–100 bps, entry weight 40–45%) all score +$10.26 to
+$11.52, so the result is a plateau, not a single lucky point. The
first 8 hours contribute nothing because the 180-bar window and the
90 bps dip filter out the quiet open — the trades concentrate where
the window actually moves.
