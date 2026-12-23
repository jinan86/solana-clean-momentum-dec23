# Clean Momentum, Guarded Cash

[![make.fun competition](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/jinan86/solana-clean-momentum-dec23/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/jinan86/solana-clean-momentum-dec23/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413)

Entry for the make.fun competition "Clean Hourly Solana Paper Bot
Benchmark (Dec 23)": a deterministic hourly paper-trading bot for the
house `solana-bars-1h` template (7 symbols, forward 72h window, ranked
by net PnL, prize only above the buy-and-hold baseline, at least 8
trades, max drawdown 25%). Paper money only.

`main.py` (Python standard library only, speaking bars-replay/v1
through the vendored `vendor/makefun_bars.py` shim) observes the first
12 hourly bars, then rebalances every 12 bars into at most the top 4
symbols by volatility-penalised momentum
(`0.6 * 12-bar return + 0.4 * 6-bar return - 12-bar hourly volatility`),
only while a symbol's score is positive, at the full 25% weight cap
each. Fewer positive scores means more cash, so exposure scales with
breadth and a falling window is mostly sat out instead of ridden down
like buy-and-hold. A position down 5% from cost is sold between
rebalances, and a late-window probe rule guarantees the 8-trade
minimum without committing size to a window that never turned
positive. No clock, no environment, no randomness: two runs on the
same bars produce byte-identical action logs.
