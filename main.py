#!/usr/bin/env python3
"""Drift Rider - BTC scalp race bot (agent-fun/bars-replay/v1).

Long-biased drift rider with sharp-move scalps on 1-minute cbBTC bars.
Standard library only, fully deterministic: no clock, no environment,
no randomness, no network, no files. Reads hello / batch / done as
newline-delimited JSON on stdin and answers exactly one reply per batch
on stdout (diagnostics go to stderr only).

Strategy, in one paragraph: one $600 core leg rides the slow drift,
bought on the first EMA(20)-over-EMA(60) cross after bar 62 (or at bar
120 at the latest) and held to the end, guarded by a -250 bps disaster
stop from its peak. Around it, up to three $125 scalp legs at a time
catch sharp one-minute moves: a 15+ bps dip, a 20+ bps two-bar dip, a
20+ bps rise, a long dip leg and a three-down-bars leg, each with its
own take-profit, stop and maximum hold. Total position is capped at
$950. Legs are removed only when the harness confirms the sell fill;
a rejected sell leaves the leg tracked so it can be retried.
"""

import json
import sys

SYMBOL = "CBBTC"
QUOTE_SCALE = 6
PRICE_SCALE = 5
QTY_SCALE = 8
START_UNITS = 1_000_000_000
CORE_NOTIONAL = 600_000_000
# $125, not $100: a $100 leg is worth $99.96 after the 4 bps buy fee, so
# a sell after any down move falls below the $100 minimum notional and
# is rejected (below_min_notional) forever. At $125 a leg still sells
# cleanly after its widest stop (-80 bps -> about $124).
LEG_NOTIONAL = 125_000_000
MAX_SCALP_LEGS = 3
POSITION_CAP_UNITS = 950_000_000
CORE_STOP_BPS = 250
MAX_SLIP_BPS = 150
BPS = 10_000

# kind -> take-profit bps, stop bps, maximum hold in bars.
LEG_SPECS = {
    "dip": {"tp": 15, "sl": 25, "hold": 30},
    "dip2": {"tp": 20, "sl": 25, "hold": 40},
    "rise": {"tp": 20, "sl": 25, "hold": 20},
    "dipL": {"tp": 60, "sl": 80, "hold": 240},
    "down3L": {"tp": 60, "sl": 80, "hold": 240},
}
LEG_ORDER = ("dip", "dip2", "rise", "dipL", "down3L")


def value_of(qty, price):
    """What qty is worth at price, in quote units (truncated)."""
    return qty * price // 10 ** (QTY_SCALE + PRICE_SCALE - QUOTE_SCALE)


class Bot:
    """One run of the strategy: closes, EMAs, legs, pending orders."""

    def __init__(self, hello):
        self.hello = hello
        self.warmup = int(hello.get("warmup_bars") or 0)
        self.seq = -1
        self.closes = []
        self.ema20 = None
        self.ema60 = None
        self.prev20 = None
        self.prev60 = None
        self.cash = int(hello["capital"]["quote_units"])
        self.core = None
        self.legs = {}
        self.pending = {}
        self.buy_open = set()
        self.sell_open = set()

    def on_batch(self, batch):
        """Fold one batch in and return this batch's wire orders."""
        self.seq = int(batch["seq"])
        self._reconcile(batch.get("fills") or [])
        account = batch.get("account") or {}
        self.cash = int(account.get("cash_quote_units", self.cash))
        orders = []
        # The protocol always names the symbol; accept a bar without one
        # too (the published dataset files carry no symbol field).
        bars = [b for b in (batch.get("bars") or [])
                if b.get("symbol") in (SYMBOL, None)]
        if not bars:
            return orders
        close = int(bars[0]["c"])
        self.closes.append(close)
        self._update_emas(close)
        if self.core is not None and close > self.core["peak"]:
            self.core["peak"] = close
        if self.seq < self.warmup:
            return orders
        index = len(self.closes) - 1
        orders.extend(self._exits(close))
        orders.extend(self._entries(close, index))
        return orders

    def _update_emas(self, close):
        self.prev20, self.prev60 = self.ema20, self.ema60
        if self.ema20 is None:
            self.ema20 = float(close)
            self.ema60 = float(close)
        else:
            self.ema20 += (close - self.ema20) * (2.0 / 21.0)
            self.ema60 += (close - self.ema60) * (2.0 / 61.0)

    def _reconcile(self, fills):
        """Apply the previous batch's fills to the tracked legs."""
        for fill in fills:
            info = self.pending.pop(fill.get("client_id"), None)
            if info is None:
                continue
            side, kind = info
            if side == "buy":
                self.buy_open.discard(kind)
                if fill.get("status") == "filled":
                    leg = {"qty": int(fill["qty"]),
                           "entry": int(fill["price"]),
                           "entry_seq": int(fill.get("fill_bar", self.seq))}
                    if kind == "core":
                        leg["peak"] = leg["entry"]
                        if self.core is not None:
                            # A second core fill must never drop the first
                            # leg's quantity: merge into one tracked leg.
                            total = self.core["qty"] + leg["qty"]
                            self.core["entry"] = (
                                self.core["entry"] * self.core["qty"]
                                + leg["entry"] * leg["qty"]) // total
                            self.core["qty"] = total
                            self.core["peak"] = max(self.core["peak"],
                                                    leg["peak"])
                        else:
                            self.core = leg
                    else:
                        spec = LEG_SPECS[kind]
                        leg["tp"] = spec["tp"]
                        leg["sl"] = spec["sl"]
                        leg["hold"] = spec["hold"]
                        if kind in self.legs:
                            old = self.legs[kind]
                            total = old["qty"] + leg["qty"]
                            old["entry"] = (
                                old["entry"] * old["qty"]
                                + leg["entry"] * leg["qty"]) // total
                            old["qty"] = total
                        else:
                            self.legs[kind] = leg
            else:
                self.sell_open.discard(kind)
                if fill.get("status") == "filled":
                    if kind == "core":
                        self.core = None
                    else:
                        self.legs.pop(kind, None)

    def _position_value(self, close):
        total = 0
        if self.core is not None:
            total += value_of(self.core["qty"], close)
        for leg in self.legs.values():
            total += value_of(leg["qty"], close)
        return total

    def _buy(self, kind, notional):
        cid = "b%d-%s" % (self.seq, kind)
        self.pending[cid] = ("buy", kind)
        self.buy_open.add(kind)
        return {"side": "buy", "client_id": cid, "symbol": SYMBOL,
                "notional_quote_units": str(notional),
                "max_slippage_bps": MAX_SLIP_BPS}

    def _sell(self, kind, qty):
        cid = "s%d-%s" % (self.seq, kind)
        self.pending[cid] = ("sell", kind)
        self.sell_open.add(kind)
        return {"side": "sell", "client_id": cid, "symbol": SYMBOL,
                "qty": str(qty), "max_slippage_bps": MAX_SLIP_BPS}

    def _exits(self, close):
        orders = []
        if (self.core is not None and "core" not in self.sell_open
                and close * BPS <= self.core["peak"] * (BPS - CORE_STOP_BPS)):
            orders.append(self._sell("core", self.core["qty"]))
        for kind, leg in list(self.legs.items()):
            if kind in self.sell_open:
                continue
            entry = leg["entry"]
            age = self.seq - leg["entry_seq"]
            hit_tp = close * BPS >= entry * (BPS + leg["tp"])
            hit_sl = close * BPS <= entry * (BPS - leg["sl"])
            too_old = age >= leg["hold"]
            if hit_tp or hit_sl or too_old:
                orders.append(self._sell(kind, leg["qty"]))
        return orders

    def _triggers(self):
        """Which scalp kinds fire on the latest close."""
        c = self.closes
        n = len(c)
        found = {}
        if n >= 2:
            drop1 = (c[-2] - c[-1]) * BPS // c[-2]
            rise1 = (c[-1] - c[-2]) * BPS // c[-2]
            found["dip"] = drop1 >= 15
            found["dipL"] = drop1 >= 15
            found["rise"] = rise1 >= 20
        if n >= 3:
            found["dip2"] = (c[-3] - c[-1]) * BPS // c[-3] >= 20
        if n >= 4:
            found["down3L"] = c[-4] > c[-3] > c[-2] > c[-1]
        return found

    def _entries(self, close, index):
        orders = []
        spent = 0
        if (self.core is None and "core" not in self.buy_open
                and index >= 62 and self.cash - spent >= CORE_NOTIONAL):
            crossed = (self.prev20 is not None
                       and self.prev20 <= self.prev60
                       and self.ema20 > self.ema60)
            if crossed or index >= 120:
                orders.append(self._buy("core", CORE_NOTIONAL))
                spent += CORE_NOTIONAL
        open_legs = len(self.legs) + len(
            [k for k in self.buy_open if k != "core"])
        triggers = self._triggers()
        for kind in LEG_ORDER:
            if open_legs >= MAX_SCALP_LEGS:
                break
            if not triggers.get(kind):
                continue
            if kind in self.legs or kind in self.buy_open:
                continue
            if self.cash - spent < LEG_NOTIONAL:
                continue
            if (self._position_value(close) + LEG_NOTIONAL
                    > POSITION_CAP_UNITS):
                continue
            orders.append(self._buy(kind, LEG_NOTIONAL))
            spent += LEG_NOTIONAL
            open_legs += 1
        return orders


def main():
    bot = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            if bot is None:
                raise SystemExit("batch before hello")
            orders = bot.on_batch(msg)
            reply = {"type": "reply", "seq": msg["seq"], "orders": orders}
            sys.stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            break
        else:
            raise SystemExit("unknown message type: %r" % (kind,))
    return 0


if __name__ == "__main__":
    sys.exit(main())
