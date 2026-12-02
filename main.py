#!/usr/bin/env python3
"""Stocks Race 24h -- Akun 2 v3 (@wantorieta15).

Mean-reversion bot for NVDAX / QQQX / SPYX / TSLAX on 1-minute bars,
$1,000 paper money, long only. Speaks agent-fun/bars-replay/v1 over
stdin/stdout: one JSON line in per batch, one reply out.

How it trades
-------------
* Entry: close at least 90 bps below its 180-bar mean, Bollinger
  z-score at or under -1.0, and Wilder RSI(14) at or under 40. One
  entry per symbol, 45% of equity.
* Scale-in once: a further 5% of equity when the dip widens to 80 bps
  and the position is at least 5 bars old.
* Exit in six legs: leg k sells 1/(6-k) of what is left when the
  z-score has climbed back to 0.1*k or the gain from average cost has
  reached 80*(k+1) bps. A leg's trigger is checked once per batch and
  only one order is sent per symbol per batch.
* Safety: the whole position is sold if it falls 150 bps under average
  cost, or after 240 bars held. Five quiet bars follow a full close
  before the symbol can enter again.
* Position state is rebuilt from the `account` snapshot in every
  batch: cash, quantities and cost basis come from the exchange, and
  the small helpers (entry bar, legs sold, scaled-in flag) are derived
  only from how quantities move between two snapshots. Fills are
  never trusted for bookkeeping.

Only the standard library, no clock, no randomness, no network, no
environment reads: the same bars always produce the same orders.
"""

import json
import math
import sys

LOOKBACK = 180        # SMA / Bollinger window (bars)
RSI_LEN = 14          # Wilder RSI length
DIP_IN_BPS = 90       # dip below the mean needed to enter
DIP_ADD_BPS = 80      # dip needed for the one scale-in
Z_IN = -1.0           # z-score ceiling to enter
RSI_IN = 40.0         # RSI ceiling to enter
WEIGHT_IN_BPS = 4_500  # equity share of one entry
WEIGHT_ADD_BPS = 500   # equity share of the scale-in
SCALE_AGE = 5         # bars before a scale-in is allowed
COOL_BARS = 5         # quiet bars after a full close
HOLD_BARS = 240       # maximum bars to hold a position
STOP_BPS = -150       # stop loss vs average cost
LEGS = 6              # exit legs
Z_STEP = 0.1          # z-score step per leg
LEG_RET_BPS = 80      # return step per leg (bps)
SLIPPAGE_BPS = 200    # per-order slippage cap


class Tape:
    """Close history of one symbol, with Wilder RSI running on it."""

    __slots__ = ("closes", "prev", "moves", "avg_gain", "avg_loss")

    def __init__(self):
        self.closes = []
        self.prev = None
        self.moves = []
        self.avg_gain = None
        self.avg_loss = None

    def add(self, close):
        self.closes.append(close)
        if self.prev is not None:
            move = close - self.prev
            if self.avg_gain is None:
                self.moves.append(move)
                if len(self.moves) == RSI_LEN:
                    self.avg_gain = sum(m for m in self.moves if m > 0) / RSI_LEN
                    self.avg_loss = sum(-m for m in self.moves if m < 0) / RSI_LEN
            else:
                up = move if move > 0 else 0
                down = -move if move < 0 else 0
                self.avg_gain = (self.avg_gain * (RSI_LEN - 1) + up) / RSI_LEN
                self.avg_loss = (self.avg_loss * (RSI_LEN - 1) + down) / RSI_LEN
        self.prev = close

    @property
    def last(self):
        return self.closes[-1]

    def stats(self):
        """(mean, z-score, dip in bps) over the last LOOKBACK closes."""
        window = self.closes[-LOOKBACK:]
        mean = sum(window) / len(window)
        var = sum((x - mean) * (x - mean) for x in window) / len(window)
        sd = math.sqrt(var)
        z = (self.closes[-1] - mean) / sd if sd else 0.0
        dip = (mean - self.closes[-1]) / mean * 10_000.0
        return mean, z, dip

    def rsi(self):
        if self.avg_gain is None or self.avg_loss is None:
            return None
        total = self.avg_gain + self.avg_loss
        if total == 0:
            return 50.0
        return 100.0 * self.avg_gain / total

    def ready(self):
        return len(self.closes) >= LOOKBACK and self.rsi() is not None


class Slot:
    """One position, derived from account snapshots."""

    __slots__ = ("qty", "cost", "entry_bar", "legs", "scaled", "last_exit")

    def __init__(self):
        self.qty = 0
        self.cost = 0
        self.entry_bar = None
        self.legs = 0
        self.scaled = False
        self.last_exit = None


class Trader:
    """One Trader: a tape and a slot per symbol, one order each max."""

    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.tapes = {s: Tape() for s in self.symbols}
        self.slots = {s: Slot() for s in self.symbols}
        first = hello["symbols"][0]
        self.qty_scale = first["qty_scale"]
        self.price_scale = first["price_scale"]
        self.quote_scale = hello["capital"]["quote_scale"]
        self.next_id = 0

    def sync(self, account, seq):
        seen = {}
        for p in account["positions"]:
            seen[p["symbol"]] = (int(p["qty"]), int(p["cost_quote_units"]))
        for name, slot in self.slots.items():
            qty, cost = seen.get(name, (0, 0))
            before = slot.qty
            if before == 0 and qty > 0:
                slot.entry_bar = seq
                slot.legs = 0
                slot.scaled = False
            elif before > 0 and qty == 0:
                slot.last_exit = seq
                slot.entry_bar = None
                slot.legs = 0
                slot.scaled = False
            elif before > 0 and qty > before:
                slot.scaled = True
            elif before > 0 and qty < before:
                slot.legs += 1
            slot.qty = qty
            slot.cost = cost

    def _buy(self, symbol, notional):
        self.next_id += 1
        return {"side": "buy", "client_id": "w3-b%d" % self.next_id,
                "symbol": symbol, "notional_quote_units": str(notional),
                "max_slippage_bps": SLIPPAGE_BPS}

    def _sell(self, symbol, qty):
        self.next_id += 1
        return {"side": "sell", "client_id": "w3-s%d" % self.next_id,
                "symbol": symbol, "qty": str(qty),
                "max_slippage_bps": SLIPPAGE_BPS}

    def decide(self, name, seq, equity):
        """At most one order for one symbol in this batch."""
        tape = self.tapes[name]
        slot = self.slots[name]
        close = tape.last
        if slot.qty == 0:
            if slot.last_exit is not None and seq - slot.last_exit < COOL_BARS:
                return None
            if not tape.ready():
                return None
            _, z, dip = tape.stats()
            if dip >= DIP_IN_BPS and z <= Z_IN and tape.rsi() <= RSI_IN:
                amount = equity * WEIGHT_IN_BPS // 10_000
                if amount > 0:
                    return self._buy(name, amount)
            return None
        avg = slot.cost * 10 ** (self.qty_scale + self.price_scale) / (
            slot.qty * 10 ** self.quote_scale)
        ret_bps = (close - avg) / avg * 10_000.0
        if ret_bps <= STOP_BPS or seq - slot.entry_bar >= HOLD_BARS:
            return self._sell(name, slot.qty)
        _, z, dip = tape.stats()
        if slot.legs < LEGS and (z >= Z_STEP * slot.legs
                                 or ret_bps >= LEG_RET_BPS * (slot.legs + 1)):
            return self._sell(name, slot.qty // (LEGS - slot.legs))
        if (not slot.scaled and dip >= DIP_ADD_BPS
                and seq - slot.entry_bar >= SCALE_AGE):
            amount = equity * WEIGHT_ADD_BPS // 10_000
            if amount > 0:
                return self._buy(name, amount)
        return None

    def on_batch(self, msg):
        seq = msg["seq"]
        present = set()
        for bar in msg["bars"]:
            present.add(bar["symbol"])
            self.tapes[bar["symbol"]].add(int(bar["c"]))
        self.sync(msg["account"], seq)
        equity = int(msg["account"]["equity_quote_units"])
        orders = []
        for name in self.symbols:
            if name not in present:
                continue
            order = self.decide(name, seq, equity)
            if order is not None:
                orders.append(order)
        return orders


def main():
    trader = None
    for raw in sys.stdin.buffer:
        line = raw.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            trader = Trader(msg)
        elif kind == "batch":
            reply = {"type": "reply", "seq": msg["seq"],
                     "orders": trader.on_batch(msg)}
            sys.stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
