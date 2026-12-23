"""Clean Momentum, Guarded Cash -- deterministic hourly paper-trading bot.

Strategy (long only, paper money, bars-replay/v1):
  * Observe the first 12 hourly bars; trade nothing while the window is
    still unknown. Buy-and-hold is fully invested from bar 1, so sitting
    out a falling open is the cheapest way to beat it, and the cash is
    still there if the open rises and momentum confirms.
  * Rebalance every 12 bars after that. Rank every symbol by a
    volatility-penalised momentum score:
        0.6 * (12-bar return) + 0.4 * (6-bar return) - 1.0 * (12-bar
        stdev of hourly log returns)
    The volatility penalty keeps jumpy meme bars from outranking a
    steadier climb of the same size.
  * Hold at most the top 4 symbols, and only while their score is
    positive; each gets the full 25% weight cap. Fewer positive scores
    means more cash, not bigger bets on weaker names -- exposure scales
    with breadth, which is what keeps drawdown far inside the 25%
    guardrail in a falling window.
  * Between rebalances, a position worth 5% less than its cost is sold
    outright at the next open; it can only come back at a later
    rebalance if its score earns it.
  * Trade-count guard: if by bar 48 the filled trades plus the open
    positions (which the harness flattens at the end) still total
    fewer than 8, the top 4 ranked symbols are held at a small 10%
    probe weight each, so the minimum-trades guardrail is met without
    committing real size to a window that never turned positive.
  * Slippage tolerance is 300 bps: wide enough that an hourly move
    between decision close and fill open does not reject the order,
    tight enough to refuse a genuinely broken print. Pool depth in
    this universe makes the impact of a 25% slice only a few bps.

Everything is a pure function of the bars received: no clock, no
environment, no randomness, fixed symbol order for ties. Two runs on
the same window produce byte-identical action logs.
"""

import math
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

OBSERVE_BARS = 12
REBALANCE_EVERY = 12
TOP_N = 4
WEIGHT_BPS = 2500  # the caps.max_weight_bps ceiling for this universe
PROBE_BPS = 1000
STOP_LOSS = 0.95  # sell when value falls to 95% of cost
MAX_SLIPPAGE_BPS = 300
MIN_TRADES = 8
PROBE_FROM_SEQ = 48

history = {}  # symbol -> [close, ...] in arrival order
filled_trades = 0
next_rebalance = None
pending_target = None


def score(closes):
    """Volatility-penalised momentum, or None without 12 bars of history."""
    if len(closes) <= OBSERVE_BARS:
        return None
    ret12 = closes[-1] / closes[-1 - OBSERVE_BARS] - 1.0
    ret6 = closes[-1] / closes[-7] - 1.0
    hourly = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - OBSERVE_BARS, len(closes))]
    vol = statistics.pstdev(hourly)
    return 0.6 * ret12 + 0.4 * ret6 - 1.0 * vol


def ranked(state):
    """[(score, symbol)] best first; ties keep universe order (stable sort)."""
    out = []
    for entry in state.hello["symbols"]:
        symbol = entry["symbol"]
        value = score(history.get(symbol, []))
        if value is not None and state.close(symbol) is not None:
            out.append((value, symbol))
    out.sort(key=lambda item: item[0], reverse=True)
    return out


def target_weights(state):
    """{symbol: weight_bps} for this rebalance."""
    ranking = ranked(state)
    target = {}
    for value, symbol in ranking[:TOP_N]:
        if value > 0:
            target[symbol] = WEIGHT_BPS
    # Minimum-trades guard: late in the window, guarantee the guardrail
    # with small probe positions in the least-bad names.
    if state.seq >= PROBE_FROM_SEQ and filled_trades + len(state.positions) < MIN_TRADES:
        for value, symbol in ranking[:TOP_N]:
            target.setdefault(symbol, PROBE_BPS)
    return target


def rebalance_orders(state, stored_target=None):
    """Sells first (whole positions leaving or shrinking), then buys.

    A sell's proceeds never fund a buy in the same reply, so buys are
    sized from the cash on hand; a name rotating in while another
    rotates out is bought at the next rebalance once the proceeds have
    landed, unless cash already covers it.
    """
    target = stored_target if stored_target is not None else target_weights(state)
    orders = []
    cash = state.cash
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    # Sell everything not in the target, and trim anything above target.
    for symbol in sorted(state.positions):
        holding = state.positions[symbol]
        want_bps = target.get(symbol, 0)
        want_value = state.equity * want_bps // 10000
        held_value = state.value(symbol, holding.qty)
        if want_bps == 0:
            orders.append({"side": "sell", "symbol": symbol, "qty": holding.qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
        elif held_value > want_value * 21 // 20 and held_value - want_value >= min_notional:
            excess_qty = holding.qty * (held_value - want_value) // held_value
            if excess_qty > 0:
                orders.append({"side": "sell", "symbol": symbol, "qty": excess_qty,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
    # Buy target names we do not hold (or hold far below target), best first.
    for value, symbol in ranked(state):
        want_bps = target.get(symbol)
        if not want_bps:
            continue
        want_value = state.equity * want_bps // 10000
        held = state.positions.get(symbol)
        held_value = state.value(symbol, held.qty) if held else 0
        deficit = want_value - held_value
        if held and deficit < want_value // 20:
            continue  # close enough; do not churn fees for a top-up
        spend = min(deficit, cash, state.weight_room(symbol))
        if spend >= min_notional:
            orders.append({"side": "buy", "symbol": symbol,
                           "notional_quote_units": spend,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            cash -= spend
    return orders[: state.hello["caps"]["max_orders_per_bar"]]


def stop_loss_orders(state):
    orders = []
    for symbol in sorted(state.positions):
        holding = state.positions[symbol]
        if holding.cost > 0 and state.value(symbol, holding.qty) <= holding.cost * STOP_LOSS:
            orders.append({"side": "sell", "symbol": symbol, "qty": holding.qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
    return orders


def on_batch(state, batch):
    global filled_trades, next_rebalance, pending_target
    for bar in batch["bars"]:
        history.setdefault(bar["symbol"], []).append(int(bar["c"]))
    filled_trades += sum(1 for fill in batch["fills"] if fill["status"] == "filled")
    if next_rebalance is None:
        next_rebalance = max(state.warmup_bars, OBSERVE_BARS)
    if state.warming_up:
        return []
    if pending_target is not None:
        # The rebalance bar's sells have filled at this bar's open, so
        # their proceeds are cash now: buy the names rotating in, at
        # the target decided on the rebalance bar (not recomputed).
        target, pending_target = pending_target, None
        return rebalance_orders(state, stored_target=target)
    if state.seq >= next_rebalance:
        next_rebalance = state.seq + REBALANCE_EVERY
        target = target_weights(state)
        orders = rebalance_orders(state, stored_target=target)
        if any(order["side"] == "sell" for order in orders):
            pending_target = target
        return orders
    return stop_loss_orders(state)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
