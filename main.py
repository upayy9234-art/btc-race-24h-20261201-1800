"""Hysteresis Trend Rider: a long-only cbBTC bot for agent-fun/bars-replay/v1.

The bot reads one JSON line per minute on stdin (a hello, then one batch per
closed 1-minute bar, then done) and answers every batch with exactly one
reply line of orders on stdout. Orders decided on a batch fill at the next
bar's open, so the bot only ever reacts to bars that have already closed.

Strategy, in one paragraph: stay in cash until a slow trend and a short
momentum burst agree, then ride the trend at full size and leave only on
evidence that the trend is over. Entry needs the fast EMA (30 closes) above
the slow EMA (100 closes), the slow EMA no lower than it was 45 bars ago,
and a 20-bar momentum of at least +25 bps, so a flat or falling market
rarely triggers a buy and the ~40 bps cost of a full-size round trip is
only paid when the market is already moving. Exit uses hysteresis: the
position is sold when the fast EMA falls more than 12 bps below the slow
EMA (a plain cross whipsaws on 1-minute noise), when the fee-inclusive
PnL against the position's real cost basis hits a -110 bps stop, when a
160 bps trailing stop gives back a peak of at least +40 bps, or after
900 bars. A 5-bar cooldown after each exit keeps one bad minute from
turning into a string of paid round trips.

Everything is deterministic: no clock, no network, no files, no random
numbers, and only the Python standard library. Amounts stay in the
protocol's integer units; floats are used only for EMA and bps ratios,
which are identical on every run of the same interpreter.
"""

import json
import sys

# --- strategy constants -----------------------------------------------------

FAST_EMA_BARS = 30          # fast trend line, in closes
SLOW_EMA_BARS = 100         # slow trend line, in closes
WARMUP_CLOSES = 70          # closes needed before the first entry is allowed
SLOPE_BARS = 45             # slow-EMA slope lookback, in closes
SLOPE_MIN_BPS = 0.0         # slow EMA must not be falling over that lookback
MOMENTUM_BARS = 20          # momentum lookback, in closes
MOMENTUM_MIN_BPS = 25.0     # 20-bar return needed to enter
FLIP_MARGIN_BPS = 12.0      # exit when fast EMA is this far under slow EMA
STOP_BPS = 110.0            # hard stop against fee-inclusive cost basis
TRAIL_ARM_BPS = 40.0        # trailing stop arms once peak PnL reaches this
TRAIL_BPS = 160.0           # give-back from the peak that triggers an exit
MAX_HOLD_BARS = 900         # longest a position may be held, in closes
COOLDOWN_BARS = 5           # closes to wait after an exit before re-entering
BUY_MAX_SLIPPAGE_BPS = 250  # reject a buy that would fill far above the close
SELL_MAX_SLIPPAGE_BPS = 600  # exits matter more than a few bps of fill price
BPS = 10000.0


class Bot:
    """State for one run: market history, account snapshot, position book."""

    def __init__(self, hello):
        symbols = hello.get("symbols") or []
        chosen = None
        for entry in symbols:
            if entry.get("symbol") == "CBBTC":
                chosen = entry
                break
        if chosen is None and symbols:
            chosen = symbols[0]
        self.symbol = chosen["symbol"] if chosen else "CBBTC"
        self.price_scale = int(chosen["price_scale"]) if chosen else 5
        self.qty_scale = int(chosen["qty_scale"]) if chosen else 8
        capital = hello.get("capital") or {}
        self.quote_scale = int(capital.get("quote_scale", 6))
        fees = hello.get("fees") or {}
        self.min_notional = int(fees.get("min_notional_quote_units", "1000000"))
        self.warmup_bars = int(hello.get("warmup_bars", 0) or 0)

        self.closes = []          # latest closes, oldest first (ints)
        self.ema_fast = None      # EMA of closes, float price units
        self.ema_slow = None
        self.ema_slow_hist = []   # slow EMA after each close, oldest first
        self.cash = 0             # quote units, from the latest account
        self.qty = 0              # position quantity, qty_scale units
        self.cost = 0             # position cost incl. fees, quote units
        self.pending_id = None    # client_id of an order not yet reported
        self.order_seq = 0
        self.peak_pnl_bps = None  # best PnL bps seen on the open position
        self.held_bars = 0        # closes seen while the position is open
        self.cooldown_until = -1  # close index before which entries wait

    # --- market bookkeeping -------------------------------------------------

    def _ema(self, previous, close, bars):
        if previous is None:
            return float(close)
        k = 2.0 / (bars + 1)
        return previous + k * (float(close) - previous)

    def _note_bar(self, bar):
        close = int(bar["c"])
        self.closes.append(close)
        self.ema_fast = self._ema(self.ema_fast, close, FAST_EMA_BARS)
        self.ema_slow = self._ema(self.ema_slow, close, SLOW_EMA_BARS)
        self.ema_slow_hist.append(self.ema_slow)

    def _note_account(self, account):
        self.cash = int(account.get("cash_quote_units", "0"))
        qty = 0
        cost = 0
        for position in account.get("positions") or []:
            if position.get("symbol") == self.symbol:
                qty = int(position.get("qty", "0"))
                cost = int(position.get("cost_quote_units", "0"))
        if qty > 0 and self.qty == 0:
            # a fresh position just appeared: reset its exit bookkeeping
            self.peak_pnl_bps = None
            self.held_bars = 0
        self.qty = qty
        self.cost = cost

    def _note_fills(self, fills):
        if self.pending_id is None:
            return
        for fill in fills or []:
            if fill.get("client_id") == self.pending_id:
                self.pending_id = None
                return

    # --- helpers ------------------------------------------------------------

    def _position_value(self):
        """Position value at the latest close, in quote units."""
        if self.qty <= 0 or not self.closes:
            return 0
        numerator = self.qty * self.closes[-1] * (10 ** self.quote_scale)
        denominator = 10 ** (self.qty_scale + self.price_scale)
        return numerator // denominator

    def _pnl_bps(self):
        if self.qty <= 0 or self.cost <= 0:
            return None
        return (self._position_value() / self.cost - 1.0) * BPS

    def _next_id(self):
        self.order_seq += 1
        return "o%d" % self.order_seq

    def _buy(self, spend):
        order = {
            "side": "buy",
            "client_id": self._next_id(),
            "symbol": self.symbol,
            "notional_quote_units": str(spend),
            "max_slippage_bps": BUY_MAX_SLIPPAGE_BPS,
        }
        self.pending_id = order["client_id"]
        return [order]

    def _sell_all(self):
        order = {
            "side": "sell",
            "client_id": self._next_id(),
            "symbol": self.symbol,
            "qty": str(self.qty),
            "max_slippage_bps": SELL_MAX_SLIPPAGE_BPS,
        }
        self.pending_id = order["client_id"]
        self.cooldown_until = len(self.closes) + COOLDOWN_BARS
        return [order]

    # --- decisions ----------------------------------------------------------

    def _exit_due(self):
        pnl = self._pnl_bps()
        if pnl is None:
            return False
        if self.peak_pnl_bps is None or pnl > self.peak_pnl_bps:
            self.peak_pnl_bps = pnl
        self.held_bars += 1
        if pnl <= -STOP_BPS:
            return True
        if self.peak_pnl_bps >= TRAIL_ARM_BPS and pnl <= self.peak_pnl_bps - TRAIL_BPS:
            return True
        if self.ema_fast is not None and self.ema_slow:
            gap_bps = (self.ema_fast / self.ema_slow - 1.0) * BPS
            if gap_bps < -FLIP_MARGIN_BPS:
                return True
        if self.held_bars >= MAX_HOLD_BARS:
            return True
        return False

    def _entry_due(self):
        if len(self.closes) < WARMUP_CLOSES:
            return False
        if len(self.closes) < self.cooldown_until:
            return False
        if self.ema_fast is None or self.ema_slow is None:
            return False
        if self.ema_fast <= self.ema_slow:
            return False
        if len(self.ema_slow_hist) <= SLOPE_BARS:
            return False
        slope_bps = (self.ema_slow / self.ema_slow_hist[-1 - SLOPE_BARS] - 1.0) * BPS
        if slope_bps < SLOPE_MIN_BPS:
            return False
        if len(self.closes) <= MOMENTUM_BARS:
            return False
        momentum_bps = (self.closes[-1] / self.closes[-1 - MOMENTUM_BARS] - 1.0) * BPS
        if momentum_bps < MOMENTUM_MIN_BPS:
            return False
        return True

    def on_batch(self, batch):
        """Return the orders decided on this batch (usually none)."""
        self._note_fills(batch.get("fills"))
        self._note_account(batch.get("account") or {})
        bar = None
        for candidate in batch.get("bars") or []:
            if candidate.get("symbol") == self.symbol:
                bar = candidate
                break
        if bar is None:
            return []  # no fresh price this minute: hold whatever we have
        self._note_bar(bar)
        if self.pending_id is not None:
            return []  # one order in flight at a time; its fill lands next bar
        if int(batch.get("seq", 0)) < self.warmup_bars:
            return []  # warm-up batches build history but cannot trade
        if self.qty > 0:
            if self._exit_due():
                return self._sell_all()
            return []
        if self._entry_due() and self.cash >= self.min_notional:
            return self._buy(self.cash)
        return []


def main():
    bot = None
    out = sys.stdout
    for raw in sys.stdin.buffer:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        kind = message.get("type")
        if kind == "hello":
            bot = Bot(message)
        elif kind == "batch" and bot is not None:
            try:
                orders = bot.on_batch(message)
            except Exception:
                orders = []  # a missed minute beats a crashed run
            reply = {"type": "reply", "seq": message.get("seq", 0), "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
