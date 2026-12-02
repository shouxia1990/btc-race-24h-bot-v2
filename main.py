#!/usr/bin/env python3
"""Two-stage Donchian breakout bot for the BTC 24h race.

Speaks agent-fun/bars-replay/v1: the harness sends one hello line, then one
batch per minute bar, then done. Each batch carries the bar that just closed,
the fills of the orders from the previous batch, and the account; the bot
answers every batch with exactly one reply listing its orders.

Strategy, long only on CBBTC/USDC with $1,000 of paper money:
  - Entry: the close breaks above the highest close of the previous 120
    bars (a Donchian breakout). The first buy spends half the cash.
  - Scale-in: once the close has risen 60 bps above the entry close, the
    bot spends the rest of its cash, so a false breakout only costs half
    size while a real trend gets full size.
  - Exit: a trailing stop 100 bps below the highest close since entry;
    in the last 180 bars of the window the trail tightens to 30 bps to
    lock in gains. A second exit sells when the 120-bar return turns
    80 bps negative after holding at least 30 bars.
  - At most 6 round trips per window, so a choppy market cannot churn
    the account with repeated entries.

All decisions use integer basis-point arithmetic on closes: no floats, no
wall clock, no randomness, no network, no files outside the repository.
Two runs on the same bars therefore produce the same orders.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
BPS = 10_000
TOTAL_BARS = 1440  # the window is 24 hours of 1-minute bars, dev and race alike

DONCHIAN_BARS = 120
TRAIL_BPS = 100
FIRST_BUY_NUM = 1  # first buy spends FIRST_BUY_NUM / FIRST_BUY_DEN of the cash
FIRST_BUY_DEN = 2
ADD_BPS = 60  # scale in once the close is this far above the entry close
REV_LOOK = 120  # reversal exit: look back this many bars
REV_BPS = 80
MIN_HOLD_BARS = 30
LATE_BARS = 180  # tighten the trail over the last this many bars
LATE_TRAIL_BPS = 30
MAX_ROUNDTRIPS = 6
MAX_SLIPPAGE_BPS = 100
MIN_NOTIONAL = 1_000_000  # 1 USDC, from hello fees when the harness sends it


class BreakoutBot:
    """Keeps the closes and the position state between batches."""

    def __init__(self):
        self.closes = []
        self.peak = 0
        self.entry_px = 0
        self.entry_seq = 0
        self.added = True
        self.roundtrips = 0

    def on_batch(self, state, batch):
        bar = None
        for candidate in batch["bars"]:
            if candidate["symbol"] == SYMBOL:
                bar = candidate
                break
        if bar is None:
            return []  # this minute has no bar for our symbol; decide nothing
        close = int(bar["c"])
        self.closes.append(close)
        if state.warming_up:
            return []
        if state.seq >= TOTAL_BARS - 1:
            return []  # orders decided on the last batch are rejected
        holding = state.positions.get(SYMBOL)
        if holding is not None and holding.qty > 0:
            return self._manage(state, holding.qty, close)
        return self._maybe_enter(state, close)

    def _manage(self, state, qty, close):
        if close > self.peak:
            self.peak = close
        if not self.added and self.entry_px > 0:
            if close * BPS >= self.entry_px * (BPS + ADD_BPS):
                cash = state.cash
                if cash >= self._min_notional(state):
                    self.added = True
                    return [self._buy(cash)]
        trail = TRAIL_BPS
        if state.seq >= TOTAL_BARS - 1 - LATE_BARS:
            trail = LATE_TRAIL_BPS
        if close * (BPS + trail) < self.peak * BPS:
            return [self._sell(qty)]
        held = state.seq - self.entry_seq
        if (held >= MIN_HOLD_BARS and len(self.closes) > REV_LOOK
                and close * BPS < self.closes[-REV_LOOK - 1] * (BPS - REV_BPS)):
            return [self._sell(qty)]
        return []

    def _maybe_enter(self, state, close):
        if self.roundtrips >= MAX_ROUNDTRIPS:
            return []
        if len(self.closes) <= DONCHIAN_BARS + 1:
            return []
        if close <= max(self.closes[-DONCHIAN_BARS - 1:-1]):
            return []
        cash = state.cash
        amount = cash * FIRST_BUY_NUM // FIRST_BUY_DEN
        if amount < self._min_notional(state):
            return []
        self.peak = close
        self.entry_px = close
        self.entry_seq = state.seq
        self.added = FIRST_BUY_NUM >= FIRST_BUY_DEN
        return [self._buy(amount)]

    def _sell(self, qty):
        self.peak = 0
        self.roundtrips += 1
        return {"side": "sell", "symbol": SYMBOL, "qty": qty,
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def _buy(self, amount):
        return {"side": "buy", "symbol": SYMBOL, "notional_quote_units": amount,
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def _min_notional(self, state):
        try:
            return int(state.hello["fees"]["min_notional_quote_units"])
        except (KeyError, TypeError, ValueError):
            return MIN_NOTIONAL


if __name__ == "__main__":
    makefun_bars.run(BreakoutBot().on_batch)
