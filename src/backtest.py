"""
src/backtest.py — paper-trade scorer for the system's signals
══════════════════════════════════════════════════════════════

Plays each recorded signal on hourly price bars from the moment it was
issued and reports what a trader following it would have got, in R
(multiples of the risk taken).

Usage:
    from src.backtest import score_signals, summarize
    results = score_signals(signals, prices_by_market, as_of_utc)
    stats = summarize(results)

    # one signal, old-style result dict (outcome, r_captured, ...)
    from src.backtest import backtest_signal
    result = backtest_signal(signal_dict, ticker, signal_timestamp, prices=bars)

signals are rows of trades.jsonl with a "market" key added (load_signals does
that); prices_by_market maps a market to hourly bars in UTC, as returned by
src/scoring_data.py. The same inputs always give the same results.
"""

import json
import re
import statistics
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pandas as pd

from .config import (
    HISTORY_DIR, STORE_DIR,
    BACKTEST_DEFAULT_MANAGEMENT, BACKTEST_DEFAULT_VALIDITY,
    BACKTEST_OHLCV_INTERVAL, BACKTEST_MAX_HOLD_HOURS, BACKTEST_BREAKOUT_TRIGGER,
    BACKTEST_PULLBACK_ENTRY, BACKTEST_COSTS, AS_OF_DAY_CLOSE, AS_OF_DAY_END_UTC,
    resolve_symbol,
)
from .data import resample
from .engine.validation import final_check, validate_rr
from .scoring_data import download_hourly, download_start_for, to_utc_bars
from .smc_conditions import (
    evaluate_entry_model,
    _extract_target_price,
    calculate_trailing_stop,
)


# ═══════════════════════════════════════════════════════════════
# SINGLE SIGNAL BACKTEST
# ═══════════════════════════════════════════════════════════════

class TradeState:
    """Tracks the lifecycle of a single trade during backtest."""

    def __init__(self, signal: dict, lots: list[tuple[float, float]], risk: float,
                 order_price: float):
        """lots: (fill price, size) of the orders filled so far, sizes as
        fractions of the planned position. risk: the planned risk (1R): every
        order filled at its own price and then stopped, which sets the
        position size; a fill at a better or worse price (a gap) then shows
        as more or less than the planned R. order_price: the planned average
        entry."""
        self.signal = signal
        self.direction = signal.get("direction", "LONG")
        self.stop = signal.get("stop_loss", signal.get("stop", 0))
        self.targets = [_extract_target_price(t) for t in signal.get("targets", []) if _extract_target_price(t) > 0]
        self.lots = []
        self.quantity = 0.0          # share of the planned position held
        self.entry_price = 0.0       # average price of the lots held
        for price, size in lots:
            self.add_lot(price, size)
        self.order_price = order_price
        self.risk = risk if self.stop else 0

        # Partial management
        mgmt = BACKTEST_DEFAULT_MANAGEMENT
        self.partials = []
        pcts = [mgmt["partial_1_pct"], mgmt["partial_2_pct"], mgmt["partial_3_pct"]]
        for i, t in enumerate(self.targets[:3]):
            pct = pcts[i] if i < len(pcts) else pcts[-1]
            self.partials.append({"target": t, "pct": pct, "filled": False, "fill_bar": None})

        # Trailing stop (kicks in after first target hit)
        self.trailing_active = False
        self.trail_distance = 0
        self.trail_basis = ""
        self.trail_stop = 0
        self.best_price = self.entry_price

        # Outcome tracking
        self.entry_bar = None
        self.exit_bar = None
        self.exit_price = 0
        self.exit_reason = ""
        self.bars_held = 0
        self.max_favorable = 0
        self.max_adverse = 0
        self.r_captured = 0
        self.partial_r = []

    def add_lot(self, price: float, size: float):
        """Another order filled: size more of the plan, at price."""
        self.lots.append((price, size))
        cost = self.entry_price * self.quantity + price * size
        self.quantity += size
        self.entry_price = cost / self.quantity

    def first_target_hit(self) -> bool:
        return any(p["filled"] for p in self.partials)

    def process_bar(self, bar, bar_idx: int) -> str | None:
        """
        Process one OHLCV bar. Returns outcome string if trade is done,
        None if still open.
        """
        o, h, l, c = float(bar["Open"]), float(bar["High"]), float(bar["Low"]), float(bar["Close"])
        self.bars_held += 1

        # Track max excursion
        if self.direction == "LONG":
            self.max_favorable = max(self.max_favorable, h - self.entry_price)
            self.max_adverse = max(self.max_adverse, self.entry_price - l)
        else:
            self.max_favorable = max(self.max_favorable, self.entry_price - l)
            self.max_adverse = max(self.max_adverse, h - self.entry_price)

        # ── Check stop hit (always check first — stop before target on same bar) ──
        # A bar that opens beyond the stop exits at its open: a stop order
        # fills at the first price there is, not at a level price jumped over.
        current_stop = self.trail_stop if self.trailing_active else self.stop

        if current_stop:
            if self.direction == "LONG" and l <= current_stop:
                self.exit_price = min(o, current_stop)
                self.exit_bar = bar_idx
                self.exit_reason = "TRAILING_STOP" if self.trailing_active else "STOP_LOSS"
                self._calc_r()
                return self.exit_reason

            if self.direction == "SHORT" and h >= current_stop:
                self.exit_price = max(o, current_stop)
                self.exit_bar = bar_idx
                self.exit_reason = "TRAILING_STOP" if self.trailing_active else "STOP_LOSS"
                self._calc_r()
                return self.exit_reason

        # ── Check target hits ──
        for p in self.partials:
            if p["filled"]:
                continue
            t = p["target"]
            if self.direction == "LONG" and h >= t:
                p["filled"] = True
                p["fill_bar"] = bar_idx
                r = (t - self.entry_price) / self.risk if self.risk > 0 else 0
                self.partial_r.append({"target": t, "r": r, "pct": p["pct"]})
            elif self.direction == "SHORT" and l <= t:
                p["filled"] = True
                p["fill_bar"] = bar_idx
                r = (self.entry_price - t) / self.risk if self.risk > 0 else 0
                self.partial_r.append({"target": t, "r": r, "pct": p["pct"]})

        # ── Activate trailing after first target ──
        filled_count = sum(1 for p in self.partials if p["filled"])
        if filled_count >= 1 and not self.trailing_active:
            self.trailing_active = True
            self.trail_distance = self.trail_distance or (self.risk * 0.75)
            if self.direction == "LONG":
                self.trail_stop = max(self.entry_price, h - self.trail_distance)
            else:
                self.trail_stop = min(self.entry_price, l + self.trail_distance)

        # ── Update trailing stop ──
        if self.trailing_active:
            if self.direction == "LONG":
                self.best_price = max(self.best_price, h)
                new_trail = self.best_price - self.trail_distance
                self.trail_stop = max(self.trail_stop, new_trail)
            else:
                self.best_price = min(self.best_price, l)
                new_trail = self.best_price + self.trail_distance
                self.trail_stop = min(self.trail_stop, new_trail)

        # ── All targets hit ──
        if all(p["filled"] for p in self.partials):
            self.exit_price = self.targets[-1] if self.targets else c
            self.exit_bar = bar_idx
            self.exit_reason = "ALL_TARGETS"
            self._calc_r()
            return "ALL_TARGETS"

        return None

    def check_fill_bar(self, bar) -> str | None:
        """The bar in which the order filled. Price may have reached the stop
        after the fill, so the stop counts; a target reached in this bar may
        have come before the fill, so it does not. Its adverse range counts
        for the MAE, its favourable range not for the MFE."""
        h, l = float(bar["High"]), float(bar["Low"])
        if self.direction == "LONG":
            self.max_adverse = max(self.max_adverse, self.entry_price - l)
            hit = l <= self.stop
        else:
            self.max_adverse = max(self.max_adverse, h - self.entry_price)
            hit = h >= self.stop
        if hit:
            self.exit_price = self.stop
            self.exit_bar = self.entry_bar
            self.exit_reason = "STOP_LOSS"
            self._calc_r()
            return "STOP_LOSS"
        return None

    def r_if_closed_at(self, price: float) -> float:
        """Total R of the trade if the rest of the position closed at price:
        the exits taken at targets plus the rest, per unit of position,
        times the share of the planned position held. Full precision; the
        old code rounded each target's R before weighting them."""
        if not self.risk:
            return 0.0
        total_r = 0.0
        remaining_pct = 1.0
        for pr in self.partial_r:
            total_r += pr["r"] * pr["pct"]
            remaining_pct -= pr["pct"]
        if remaining_pct > 1e-9 and price:
            move = price - self.entry_price if self.direction == "LONG" else self.entry_price - price
            total_r += move / self.risk * remaining_pct
        return total_r * self.quantity

    def _calc_r(self):
        """Calculate total R captured from partials + remaining position."""
        self.r_captured = round(self.r_if_closed_at(self.exit_price), 2)

    def to_result(self) -> dict:
        return {
            "signal_id": self.signal.get("signal_id", "?"),
            "direction": self.direction,
            "trade_horizon": self.signal.get("trade_horizon", "?"),
            "trade_context": self.signal.get("trade_context", ""),
            "entry_model": self.signal.get("entry_trigger", {}).get("entry_model", "legacy"),
            "entry_price": round(self.entry_price, 2),
            "order_price": round(self.order_price, 2),
            "filled_fraction": round(self.quantity, 4),
            "risk": self.risk,
            "lots": [{"price": round(p, 2), "size": z} for p, z in self.lots],
            "stop": self.stop,
            "targets": self.targets,
            "exit_price": round(self.exit_price, 2),
            "exit_reason": self.exit_reason,
            "r_captured": self.r_captured,
            "partial_r": [dict(pr, r=round(pr["r"], 2)) for pr in self.partial_r],
            "bars_held": self.bars_held,
            "max_favorable_excursion": round(self.max_favorable, 2),
            "max_adverse_excursion": round(self.max_adverse, 2),
            "mfe_r": round(self.max_favorable / self.risk, 2) if self.risk else 0,
            "mae_r": round(self.max_adverse / self.risk, 2) if self.risk else 0,
            "trail_distance": self.trail_distance,
            "trail_basis": self.trail_basis,
        }


def backtest_signal(signal: dict, ticker: str,
                     signal_timestamp: str,
                     prices: pd.DataFrame | None = None,
                     as_of=None) -> dict:
    """
    Backtest a single signal against historical OHLCV data.

    Flow:
      1. Load hourly OHLCV covering the signal's own time (and history before it)
      2. Walk the complete hourly bars after the signal until price enters
         the entry zone or the signal expires
      3. Track the stop, the targets and the trailing stop bar by bar, for at
         most BACKTEST_MAX_HOLD_HOURS after the signal
      4. Return outcome

    Args:
        signal: the signal dict (from store or history)
        ticker: yfinance ticker (used only when prices is None)
        signal_timestamp: ISO timestamp when signal was created
        prices: hourly bars to play the signal on (src/scoring_data.py shape).
            None downloads them from the signal's time minus history to now.
        as_of: the scoring cut-off (UTC). Only bars that had finished by then
            are used. None: the end of the last bar.

    Returns:
        Result dict with outcome, R-multiple, excursions, etc.
    """
    entry_zone = signal.get("entry_zone", [])
    direction = signal.get("direction", "LONG")
    stop = signal.get("stop_loss", signal.get("stop", 0))
    targets = signal.get("targets", [])

    if not entry_zone or not stop or not targets:
        return {
            "signal_id": signal.get("signal_id", "?"),
            "outcome": "INVALID",
            "reason": "Missing entry_zone, stop, or targets",
        }

    zone_low = min(entry_zone)
    zone_high = max(entry_zone)
    problem = geometry_problem(signal)
    if problem:
        return {
            "signal_id": signal.get("signal_id", "?"),
            "outcome": "INVALID_GEOMETRY",
            "reason": problem,
        }

    # ── Load OHLCV data covering the signal's own time ──
    try:
        # Hourly bars from the signal's time (minus history for indicators) to
        # now. The old fetch_ohlcv(ticker, "60d", ...) returned only the last 60
        # days, so every older signal was played from the start of that window.
        if prices is None:
            prices = download_hourly(ticker, download_start_for([signal_timestamp]))
    except Exception as e:
        return {
            "signal_id": signal.get("signal_id", "?"),
            "outcome": "ERROR",
            "reason": f"Data fetch error: {e}",
        }

    # Every time is compared in UTC. yfinance gives ^GSPC and GC=F bars in New
    # York time; the old code dropped the zone instead of converting it, which
    # moved those markets 4-5 hours against the signal's UTC time. Bars without
    # a zone are refused (ValueError): their hours cannot be placed.
    prices = to_utc_bars(prices)
    sig_dt = _utc_time(signal_timestamp)
    if sig_dt is None:
        return {
            "signal_id": signal.get("signal_id", "?"),
            "outcome": "INVALID",
            "reason": f"No usable signal time ({signal_timestamp!r})",
        }

    # Hourly bars, complete ones only: a bar that has not finished at the
    # scoring cut-off is left out (its high and low are not known yet). The
    # old scorer walked 4-hour bars, so a touch early in a 4-hour bar that
    # ended after the expiry did not count, and the order of events inside
    # four hours was guessed.
    bar_len = pd.Timedelta(BACKTEST_OHLCV_INTERVAL)
    if as_of is None:
        as_of = prices.index[-1] + bar_len if len(prices) else sig_dt
    as_of = _utc_time(as_of)
    prices = prices[prices.index + bar_len <= as_of]
    # A bar counts only if it starts at or after the signal: one that started
    # before may have made its high or low before the signal existed.
    df = prices[prices.index >= sig_dt]

    # ── Phase 1: Wait for the entry order to fill, until the signal expires ──
    # The order is good only for the signal's validity: a bar counts only if it
    # ENDS by then (a bar that spans the expiry may have touched the zone after
    # it, so it does not count).
    #
    # The order is the signal's own (entry_order): a limit order at the zone
    # middle for a pullback, a stop order at the break level for a breakout,
    # the next bar's open for an at-market signal. It fills at its price, or
    # at the bar's open when price gaps past it. The old scorer filled a LONG
    # on any bar whose low reached the zone's top (a SHORT: any high reaching
    # its bottom), at a price clipped into the zone: also on a bar entirely
    # beyond the zone, at a price that never traded.
    limit, _stated = validity_of(signal)
    valid_until = sig_dt + limit
    order = entry_order(signal)
    kind = order["type"]
    orders = [{"price": price, "size": size, "fill": None} for price, size in order["orders"]]
    is_long = direction == "LONG"
    entry_bar_idx = None
    expired = False
    scanned = 0

    def invalidated(why: str, i: int) -> dict:
        return {
            "signal_id": signal.get("signal_id", "?"),
            "outcome": "INVALIDATED_BEFORE_ENTRY",
            "reason": f"{why} before the order filled ({_iso(df.index[i])})",
            "bar_idx": i,
        }

    for i in range(len(df)):
        if df.index[i] + bar_len > valid_until:
            expired = True
            break
        scanned = i + 1
        bar = df.iloc[i]
        o, h, l = float(bar["Open"]), float(bar["High"]), float(bar["Low"])

        # A bar opening at or beyond the stop: the idea is void before any
        # fill, so the order is cancelled.
        if (o <= stop) if is_long else (o >= stop):
            return invalidated(f"Price opened at {o:g}, beyond the stop {stop:g},", i)

        if _fill_orders(orders, kind, is_long, o, h, l):
            entry_bar_idx = i
            break

        # Not filled, but the stop was touched: the order is cancelled.
        if (l <= stop) if is_long else (h >= stop):
            return invalidated(f"Price touched the stop {stop:g}", i)

    if entry_bar_idx is None:
        # Past the expiry at the cut-off it is expired, also when no bar came
        # after the expiry (a closed market); before it, it may still fill.
        if expired or as_of >= valid_until:
            return {
                "signal_id": signal.get("signal_id", "?"),
                "outcome": "EXPIRED",
                "reason": f"Price did not enter zone [{zone_low:g}-{zone_high:g}] "
                          f"before the signal expired ({_fmt_limit(limit)} after it was issued)",
                "bars_scanned": scanned,
            }
        return {
            "signal_id": signal.get("signal_id", "?"),
            "outcome": "PENDING",
            "reason": "Not entered yet; the signal is still valid at the scoring cut-off",
            "bars_scanned": scanned,
        }

    # ── Phase 2: Simulate trade from entry ──
    # 1R: every order filled at its own price (a market order at its fill)
    # and then stopped.
    planned = [(od["price"] if od["price"] is not None else od["fill"], od["size"]) for od in orders]
    trade = TradeState(signal, [(od["fill"], od["size"]) for od in orders if od["fill"] is not None],
                       risk=sum(size * abs(price - stop) for price, size in planned),
                       order_price=sum(price * size for price, size in planned))
    trade.entry_bar = entry_bar_idx

    # The trailing stop's distance: 1.5 x ATR(14) of the 4-hour bars that
    # finished before the fill. The old code looked only at bars after the
    # signal, so a trade filled within 14 bars of it (28 of 30) fell back to
    # 0.75 x risk.
    trade.trail_distance, trade.trail_basis = trail_distance_at(
        prices, df.index[entry_bar_idx], trade.risk)

    # The bar of the fill: the old scorer skipped it, so a stop reached after
    # the fill in that bar was never seen.
    if trade.check_fill_bar(df.iloc[entry_bar_idx]):
        return _closed(trade, "STOP_LOSS", df, entry_bar_idx, entry_bar_idx, signal_timestamp)

    # A trade is held at most BACKTEST_MAX_HOLD_HOURS after its signal (the
    # old limit of 500 four-hour bars). Still running then, it is closed at
    # the close of the last bar that ends inside the limit. The old scorer
    # reported it as open instead, valued at the last bar of all the data.
    hold_until = sig_dt + pd.Timedelta(hours=BACKTEST_MAX_HOLD_HOURS)
    last_idx = entry_bar_idx
    capped = False
    for bar_idx in range(entry_bar_idx + 1, len(df)):
        if df.index[bar_idx] + bar_len > hold_until:
            capped = True
            break
        last_idx = bar_idx
        bar = df.iloc[bar_idx]
        # Entry orders still working fill as price reaches them, while the
        # signal is valid and until the first target is taken. A bar opening
        # beyond the stop fills none of them: process_bar exits at its open.
        working = [od for od in orders if od["fill"] is None]
        new_lots = False
        if (working and not trade.first_target_hit()
                and df.index[bar_idx] + bar_len <= valid_until
                and not ((float(bar["Open"]) <= stop) if is_long else (float(bar["Open"]) >= stop))):
            for od in _fill_orders(working, kind, is_long,
                                   float(bar["Open"]), float(bar["High"]), float(bar["Low"])):
                trade.add_lot(od["fill"], od["size"])
                new_lots = True
        # A bar that filled more of the position is a fill bar for it: the
        # stop counts, targets do not (fix 6).
        outcome = trade.check_fill_bar(bar) if new_lots else trade.process_bar(bar, bar_idx)
        if outcome:
            return _closed(trade, outcome, df, entry_bar_idx, bar_idx, signal_timestamp)

    if capped or as_of >= hold_until:
        trade.exit_price = float(df["Close"].iloc[last_idx])
        trade.exit_bar = last_idx
        trade.exit_reason = "TIME_LIMIT"
        trade._calc_r()
        return _closed(trade, "TIME_LIMIT", df, entry_bar_idx, last_idx, signal_timestamp)

    # Still running at the cut-off: valued at the last complete bar.
    unrealized_r = trade.r_if_closed_at(float(df["Close"].iloc[last_idx]))

    result = trade.to_result()
    result["outcome"] = "STILL_OPEN"
    result["unrealized_r"] = round(unrealized_r, 2)
    result["entry_bar_idx"] = entry_bar_idx
    result["entry_date"] = _iso(df.index[entry_bar_idx])
    result["last_date"] = _iso(df.index[last_idx])
    result["signal_timestamp"] = signal_timestamp
    return result


def _closed(trade: "TradeState", outcome: str, df: pd.DataFrame,
            entry_bar_idx: int, bar_idx: int, signal_timestamp) -> dict:
    """The result of a trade that closed in bar bar_idx."""
    result = trade.to_result()
    result["outcome"] = outcome
    result["entry_bar_idx"] = entry_bar_idx
    result["entry_date"] = _iso(df.index[entry_bar_idx])
    result["exit_date"] = _iso(df.index[bar_idx])
    result["signal_timestamp"] = signal_timestamp
    return result


def trading_cost_r(market: str, entry_price: float, risk: float,
                   quantity: float) -> tuple[float, str]:
    """(cost in R, what it is based on) of one round trip of spread and fees
    (BACKTEST_COSTS) for `quantity` of the planned position, filled at
    entry_price, with the planned risk `risk` (1R)."""
    c = BACKTEST_COSTS.get(market)
    if not c or not risk:
        return 0.0, f"no cost set for {market}"
    if "pct_of_price" in c:
        cost = entry_price * c["pct_of_price"] / 100
        basis = f"{c['pct_of_price']:g}% of the price a round trip"
    else:
        cost = c["points"]
        basis = f"{c['points']:g} points a round trip"
    return quantity * cost / risk, basis


def _fill_orders(orders: list[dict], kind: str, is_long: bool,
                 o: float, h: float, l: float) -> list[dict]:
    """Fill the orders a bar (open o, high h, low l) reaches; return them.
    A limit order (pullback) fills at its price or better, a stop order
    (breakout) at its price or worse: at the bar's open when price opened
    beyond it. A market order fills at the open."""
    filled = []
    for od in orders:
        if od["fill"] is not None:
            continue
        price = od["price"]
        if kind == "market":
            fill = o
        elif kind == "pullback":
            if is_long:
                fill = o if o <= price else (price if l <= price else None)
            else:
                fill = o if o >= price else (price if h >= price else None)
        else:
            if is_long:
                fill = o if o >= price else (price if h >= price else None)
            else:
                fill = o if o <= price else (price if l <= price else None)
        if fill is not None:
            od["fill"] = fill
            filled.append(od)
    return filled


def _entry_levels(sig: dict, stop: float, direction: str) -> list[tuple[float, float]] | None:
    """The signal's own limit entries [(price, size)], sizes summing to 1;
    None when it names none, or any of them cannot be used."""
    levels = (sig.get("confirmation_levels") or {}).get("entry_levels")
    if not levels:
        return None
    out = []
    for lv in levels:
        try:
            price, size = float(lv.get("price")), float(lv.get("size_pct"))
        except (TypeError, ValueError, AttributeError):
            return None
        if size <= 0 or (price <= stop if direction == "LONG" else price >= stop):
            return None
        out.append((price, size))
    total = sum(size for _, size in out)
    if abs(total - 1.0) > 0.02:
        return None
    return [(price, size / total) for price, size in out]


def entry_order(sig: dict) -> dict:
    """How a trader following the signal would have entered.

    type: "pullback": a limit order at the zone middle (price is expected
              to come back into the zone);
          "breakout": a stop order at the break level (price is expected to
              break through it), or at the zone's near edge when the signal
              has no usable break level, or BACKTEST_BREAKOUT_TRIGGER says so;
          "market": at the open of the first bar after the signal.
    The type comes from the signal's entry model; only a signal without one
    is typed by where the price stood against the zone. price_vs_zone says
    where it stood, and agrees whether that fits the type.
    """
    direction = sig.get("direction")
    zone = [float(z) for z in sig.get("entry_zone") or []]
    lo, hi = min(zone), max(zone)
    stop = float(sig.get("stop_loss", sig.get("stop")))
    targets = [_extract_target_price(t) for t in sig.get("targets") or []]
    try:
        price = float(sig.get("price_at_signal"))
    except (TypeError, ValueError):
        price = None
    if price is None:
        where = None
    elif lo <= price <= hi:
        where = "inside"
    elif (price > hi) == (direction == "LONG"):
        where = "pullback"          # LONG above the zone, SHORT below it
    else:
        where = "breakout"          # LONG below the zone, SHORT above it

    model = str(sig.get("entry_model") or "")
    if "break_confirm" in model:
        kind, source = "breakout", "entry model"
    elif "at_market" in model:
        kind, source = "market", "entry model"
    elif model and model != "legacy":   # Fibonacci retrace, SMC point of interest
        kind, source = "pullback", "entry model"
    else:
        kind, source = ("breakout" if where == "breakout" else "pullback"), "price against the zone"
    agrees = (where is None or kind == "market"
              or (kind == "breakout" and where == "breakout")
              or (kind == "pullback" and where in ("pullback", "inside")))

    order_price, basis = None, "the open of the first bar after the signal"
    orders = [(None, 1.0)]
    if kind == "pullback":
        levels = (_entry_levels(sig, stop, direction)
                  if BACKTEST_PULLBACK_ENTRY == "entry_levels" else None)
        if levels:
            orders = levels
            order_price = sum(price * size for price, size in levels)
            basis = ("limit orders at the signal's entry levels ("
                     + ", ".join(f"{size:.0%} at {price:g}" for price, size in levels) + ")")
        else:
            order_price, basis = (lo + hi) / 2, "limit order at the zone middle"
            orders = [(order_price, 1.0)]
    elif kind == "breakout":
        level = (sig.get("confirmation_levels") or {}).get("break_level")
        try:
            level = float(level)
        except (TypeError, ValueError):
            level = None
        t1 = targets[0] if targets else None
        usable = level is not None and t1 is not None and (
            stop < level < t1 if direction == "LONG" else t1 < level < stop)
        if BACKTEST_BREAKOUT_TRIGGER == "break_level" and usable:
            order_price, basis = level, "stop order at the break level"
        else:
            order_price = lo if direction == "LONG" else hi
            basis = "stop order at the zone's near edge"
        orders = [(order_price, 1.0)]
    return {"type": kind, "source": source, "order_price": order_price, "basis": basis,
            "orders": orders, "price_vs_zone": where, "agrees": agrees}


def trail_distance_at(prices: pd.DataFrame, fill_time, risk: float) -> tuple[float, str]:
    """(distance, how it was set) for the trailing stop of a trade filled at fill_time.

    1.5 x ATR(14): the simple mean of the last 14 true ranges of the 4-hour
    bars (aligned to 00:00 UTC) that had finished before the bar of the fill.
    Only prices known at the fill are used. Without 15 such bars there is no
    ATR(14), and the distance is 0.75 x risk instead.
    """
    before = prices[prices.index < pd.Timestamp(fill_time).floor("4h")]
    bins = resample(before, "4h") if len(before) else before
    if len(bins) >= 15:
        dist = calculate_trailing_stop(bins.iloc[-20:], multiplier=1.5, atr_period=14)
        if dist > 0:
            return dist, f"1.5 x ATR(14) of the 4-hour bars before the fill (ATR {dist / 1.5:.4g})"
    return risk * 0.75, "0.75 x risk: fewer than 15 finished 4-hour bars before the fill"


# ═══════════════════════════════════════════════════════════════
# ALL SIGNALS — the interface later steps use
# ═══════════════════════════════════════════════════════════════

# Engine outcome -> status of the signal.
_STATUS = {
    "STOP_LOSS": "filled", "TRAILING_STOP": "filled", "ALL_TARGETS": "filled",
    "TIME_LIMIT": "filled",
    "STILL_OPEN": "open",
    "EXPIRED": "expired",
    "NEVER_REACHED": "expired",
    "PENDING": "pending",
    "INVALIDATED_BEFORE_ENTRY": "invalidated",
    "INVALID_GEOMETRY": "invalid_geometry",
    "REPEAT": "repeat",
    "INVALID": "invalid", "NO_DATA": "no_data", "ERROR": "no_data",
}


def score_signals(signals: list[dict], prices_by_market: dict,
                  as_of_utc=None, config: dict | None = None) -> list[dict]:
    """Score every signal; one result per input row, in input order.

    signals: dicts shaped like trades.jsonl rows, each with a "market" key.
    prices_by_market: {market: hourly bars in UTC} (src/scoring_data.py).
    as_of_utc: the scoring cut-off; only bars that had finished by then are used.
    config: reserved for scoring options.

    A row that repeats an earlier signal (see find_repeats) is reported with
    status "repeat" and not scored again.

    Every row is scored, also one the checks rejected when its run made it
    (issued false): it is a shadow trade, and summarize keeps it out of the
    totals of issued signals. Each result says whether the row was issued
    and whether it passes the checks (checks_of).

    Deterministic: nothing is downloaded and no clock is read here.
    """
    repeats = find_repeats(signals)
    out = []
    for i, sig in enumerate(signals):
        if i in repeats:
            first = repeats[i]
            res = _result(sig, {"outcome": "REPEAT",
                                "reason": f"repeats {_ref(signals[first], first)}"}, i)
            res["duplicate_of"] = _ref(signals[first], first)
            out.append(res)
            continue
        market = sig.get("market")
        prices = prices_by_market.get(market)
        if prices is None:
            raw = {"outcome": "NO_DATA", "reason": f"no prices for {market}"}
        else:
            raw = backtest_signal(sig, None, sig.get("issued_at") or sig.get("timestamp", ""),
                                  prices=prices, as_of=as_of_utc)
        out.append(_result(sig, raw, i))
    return out


# ═══════════════════════════════════════════════════════════════
# SIGNAL TIME, VALIDITY AND IDENTITY
# ═══════════════════════════════════════════════════════════════

_VALIDITY = re.compile(r"\s*(\d+(?:\.\d+)?)\s*(h|hrs?|hours?|d|days?|w|wks?|weeks?)\b", re.I)
_UNIT_HOURS = {"h": 1, "d": 24, "w": 168}


def parse_validity(text) -> timedelta | None:
    """The time limit a signal states, from the duration it starts with.

    '24h', '14d', '21d or until ...', '36h (expires 2026-08-29 12:00 UTC ...)'
    all start with one. Conditions and dates written after it are not used.
    None when the text does not start with a duration.
    """
    m = _VALIDITY.match(text or "")
    if not m:
        return None
    return timedelta(hours=float(m.group(1)) * _UNIT_HOURS[m.group(2)[0].lower()])


def _fmt_limit(limit: timedelta) -> str:
    hours = limit.total_seconds() / 3600
    return f"{hours / 24:g}d" if hours >= 48 and hours % 24 == 0 else f"{hours:g}h"


def validity_of(sig: dict) -> tuple[timedelta, bool]:
    """(time limit, stated?) — the signal's own, or its horizon's usual one."""
    v = parse_validity(sig.get("validity"))
    if v is not None:
        return v, True
    fallback = BACKTEST_DEFAULT_VALIDITY.get(sig.get("trade_horizon"),
                                             BACKTEST_DEFAULT_VALIDITY["swing"])
    return parse_validity(fallback), False


def _utc_time(value) -> pd.Timestamp | None:
    """A time as a UTC timestamp; None when it cannot be read.
    A time without a zone is read as UTC (the analyst writes UTC)."""
    try:
        ts = pd.Timestamp(value)
    except (ValueError, TypeError):
        return None
    if pd.isna(ts):
        return None
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def as_of_issue_time(market: str, as_of_date: str, saved_at=None) -> tuple[pd.Timestamp, str]:
    """(when, why): the moment, in UTC, a signal of an as-of run
    (historical_analysis.py) was issued.

    Such a run keeps the daily bar of its as-of day and takes that bar's
    close as the current price, so its data runs to the close of that bar
    (config.AS_OF_DAY_CLOSE): Bitcoin 24:00 UTC, the S&P 500 the 16:00 New
    York close, futures 17:00 New York; a market of no listed type, the end
    of the as-of day in UTC. The signal is issued then, or when the run saved
    it (saved_at) if that came first: a run made on the as-of day itself, as
    the monthly job does, saw only the prices up to then.

    Until 18 Dec 2026 these signals were stamped 16:00 UTC on the as-of day:
    for a run made later, up to 8 hours before its data ended, so the scorer
    could play a signal on prices its model had already seen; for a run made
    early on the as-of day, hours after the signal existed.
    """
    try:
        kind = resolve_symbol(market)["type"]
    except ValueError:
        kind = None
    zone, close_time, days_after = AS_OF_DAY_CLOSE.get(kind, AS_OF_DAY_END_UTC)
    hours, minutes = (int(x) for x in close_time.split(":"))
    day = pd.Timestamp(str(as_of_date)[:10])
    close = (day + pd.Timedelta(days=days_after, hours=hours, minutes=minutes)
             ).tz_localize(zone).tz_convert("UTC")
    saved = _utc_time(saved_at) if saved_at else None
    if saved is not None and saved < close:
        return saved, "run saved, before the as-of day's daily bar closed"
    if kind not in AS_OF_DAY_CLOSE:
        return close, "end of the as-of day in UTC (market of no known type)"
    return close, "close of the as-of day's daily bar"


def signal_time(sig: dict) -> pd.Timestamp | None:
    """When the signal was issued, in UTC (None when the row has no usable
    time): its issued_at (load_signals sets it from the run's own files),
    else the row's timestamp."""
    return _utc_time(sig.get("issued_at") or sig.get("timestamp"))


def signal_identity(sig: dict) -> tuple | None:
    """What makes two rows the same signal: market, horizon, direction,
    entry zone, stop and targets (prices to the cent). None for a row
    without a usable zone or stop (it is reported as invalid instead)."""
    try:
        zone = [float(z) for z in sig.get("entry_zone") or []]
        stop = float(sig.get("stop_loss", sig.get("stop")))
    except (ValueError, TypeError):
        return None
    if not zone:
        return None
    targets = tuple(round(_extract_target_price(t), 2) for t in sig.get("targets") or [])
    return (sig.get("market"), sig.get("trade_horizon"), sig.get("direction"),
            (round(min(zone), 2), round(max(zone), 2)), round(stop, 2), targets)


def geometry_problem(sig: dict) -> str | None:
    """Why a signal's levels cannot make a trade; None when they can.

    A LONG needs its stop below the entry zone and every target above it; a
    SHORT the other way round. A stop inside the zone sits between possible
    fills: the trade's risk (1R) could be almost nothing, and a few points of
    profit would count as many R. A target inside or behind the zone would
    be a loss, not a profit. Such a signal is reported, never scored.
    """
    zone = [float(z) for z in sig.get("entry_zone") or []]
    lo, hi = min(zone), max(zone)
    stop = float(sig.get("stop_loss", sig.get("stop")))
    targets = [_extract_target_price(t) for t in sig.get("targets") or []]
    if sig.get("direction") == "LONG":
        if stop >= lo:
            return f"LONG stop {stop:g} is not below the entry zone {lo:g}-{hi:g}"
        bad = [t for t in targets if t <= hi]
        if bad:
            return f"LONG target(s) {', '.join(f'{t:g}' for t in bad)} not above the entry zone {lo:g}-{hi:g}"
    elif sig.get("direction") == "SHORT":
        if stop <= hi:
            return f"SHORT stop {stop:g} is not above the entry zone {lo:g}-{hi:g}"
        bad = [t for t in targets if t >= lo]
        if bad:
            return f"SHORT target(s) {', '.join(f'{t:g}' for t in bad)} not below the entry zone {lo:g}-{hi:g}"
    else:
        return f"direction {sig.get('direction')!r} is neither LONG nor SHORT"
    return None


# ═══════════════════════════════════════════════════════════════
# ISSUED OR REJECTED, AND THE CHECKS
# ═══════════════════════════════════════════════════════════════

def is_issued(sig: dict) -> bool:
    """Whether a row was issued as a trade. Since 18 Dec 2026 a run also
    records the trades its checks rejected (issued false, with rejected_by;
    src/engine/history.py). Every row without that mark was issued."""
    return sig.get("issued") is not False and not sig.get("rejected_by")


def checks_of(sig: dict) -> dict:
    """Whether a row was issued, and whether it passes the checks.

    A row the checks rejected when its run made it keeps the check and the
    reasons recorded then. Every issued row is checked again here, on its
    own prices, by the final_check the runs apply (src/engine/validation.py):
    rows made before the 17 Dec 2026 checks were never held to them. The
    reward to risk is measured from the row's prices, never taken from the
    values stored in it: 26 of the 58 live rows of Aug-Nov 2026 store
    values that do not match their own prices.

    rr_zone_middle: reward to risk from the middle of the entry zone to the
    average target (the measure the minimum applies to); rr_best: from the
    best end of the zone to the farthest target (information only).
    """
    levels = {k: sig.get(k) for k in ("direction", "entry_zone", "stop_loss", "targets",
                                      "confirmation_levels")}
    try:
        rr = validate_rr(levels)
        failed, reasons = final_check(levels, rr)
    except (TypeError, ValueError) as e:
        rr, failed, reasons = {}, "unreadable_prices", [f"the row's prices cannot be read ({e})"]
    issued = is_issued(sig)
    if issued:
        source = "checked again on the row's prices"
    else:
        failed = sig.get("rejected_by") or failed or "rejected"
        reasons = sig.get("rejection_reasons") or reasons
        source = "recorded when the run made it"
    return {
        "issued": issued,
        "passes_checks": issued and failed is None,
        "failed_check": failed,
        "check_reasons": reasons,
        "check_source": source,
        "rr_zone_middle": rr.get("blended_rr"),
        "rr_best": rr.get("best_rr"),
    }


def find_repeats(signals: list[dict]) -> dict[int, int]:
    """{row index: index of the first signal it repeats}.

    trades.jsonl stores every run's signals, so a re-run that re-issues the
    same trade adds a row. A row is a repeat when an EARLIER row has the same
    identity (signal_identity) and this row was issued within that first
    row's validity. The first one is kept: it is the one a trader would have
    acted on, and its time is when the order went in. A row issued after the
    first one expired is a new signal.

    An issued row only ever repeats an issued one: no trader saw a rejected
    signal (is_issued). A rejected row repeats an earlier issued or rejected
    one, so the same trade is never counted twice among the shadow trades.
    """
    keyed = []
    for i, sig in enumerate(signals):
        when, key = signal_time(sig), signal_identity(sig)
        if when is not None and key is not None:
            keyed.append((when, i, key))
    keyed.sort(key=lambda x: (x[0], x[1]))      # by time, then input order
    open_firsts: dict[tuple, list[tuple[int, pd.Timestamp, bool]]] = {}
    repeats = {}
    for when, i, key in keyed:
        sig = signals[i]
        issued = is_issued(sig)
        for first, until, first_issued in open_firsts.get(key, []):
            if when <= until and (first_issued or not issued):
                repeats[i] = first
                break
        else:
            open_firsts.setdefault(key, []).append((i, when + validity_of(sig)[0], issued))
    return repeats


def _result(sig: dict, raw: dict, index: int) -> dict:
    """One signal's result in the published shape."""
    outcome = raw.get("outcome", "ERROR")
    status = _STATUS.get(outcome, "no_data")
    r = raw.get("r_captured") if status == "filled" else None
    cost_r, cost_basis = None, None
    if status in ("filled", "open") and raw.get("risk"):
        cost_r, cost_basis = trading_cost_r(sig.get("market"), raw.get("entry_price"),
                                            raw.get("risk"), raw.get("filled_fraction") or 1.0)
    limit, stated = validity_of(sig)
    issued = signal_time(sig)
    try:
        order = entry_order(sig)
    except (TypeError, ValueError):
        order = {}
    valid_until = issued + limit if issued is not None else None
    return {
        "market": sig.get("market"),
        "row": sig.get("row", index),
        "ref": _ref(sig, index),
        "signal_id": sig.get("signal_id"),
        "run_id": sig.get("run_id"),
        "signal_time_utc": sig.get("issued_at") or sig.get("timestamp"),
        "signal_time_source": sig.get("issued_at_source"),
        "row_timestamp_utc": sig.get("timestamp"),
        "horizon": sig.get("trade_horizon"),
        "direction": sig.get("direction"),
        "entry_model": sig.get("entry_model"),
        "entry_zone": sig.get("entry_zone"),
        "stop": sig.get("stop_loss"),
        "targets": [_extract_target_price(t) for t in sig.get("targets") or []],
        "validity": sig.get("validity"),
        "trade_context": sig.get("trade_context"),
        "lead_alignment": sig.get("lead_alignment"),
        # issued, passes_checks, failed_check, check_reasons, check_source,
        # rr_zone_middle, rr_best
        **checks_of(sig),
        "status": status,
        "status_detail": raw.get("reason", outcome),
        "duplicate_of": None,
        "valid_until_utc": _iso(valid_until),
        "validity_source": "stated" if stated else "horizon default",
        "entry_type": order.get("type"),
        "entry_type_source": order.get("source"),
        "order_basis": order.get("basis"),
        "order_price": raw.get("order_price", order.get("order_price")),
        "price_vs_zone": order.get("price_vs_zone"),
        "entry_type_agrees": order.get("agrees"),
        "fill_time_utc": raw.get("entry_date"),
        "fill_price": raw.get("entry_price"),
        "filled_fraction": raw.get("filled_fraction"),
        "lots": raw.get("lots"),
        "exit_time_utc": raw.get("exit_date"),
        "exit_price": raw.get("exit_price"),
        "exit_reason": outcome if status == "filled" else None,
        "exits": raw.get("partial_r", []),
        "r_gross": r,
        "r_net": round(r - cost_r, 2) if r is not None else None,
        "cost_r": round(cost_r, 2) if cost_r is not None else None,
        "cost_basis": cost_basis,
        "unrealized_r_gross": raw.get("unrealized_r") if status == "open" else None,
        "mfe_r": raw.get("mfe_r"),
        "mae_r": raw.get("mae_r"),
        "trail_distance": raw.get("trail_distance"),
        "trail_basis": raw.get("trail_basis"),
    }


def _iso(ts) -> str | None:
    """A UTC time as ISO text ('2026-02-01T10:30:00+00:00'); None stays None."""
    return None if ts is None else pd.Timestamp(ts).isoformat()


def _ref(sig: dict, index: int) -> str:
    """A unique name for a row: signal_id alone repeats across UPDATEs."""
    if sig.get("run_id") and sig.get("signal_id"):
        return f"{sig['run_id']}/{sig['signal_id']}"
    return f"{sig.get('market', '?')}#{sig.get('row', index)}"


# ═══════════════════════════════════════════════════════════════
# LOADING SIGNALS
# ═══════════════════════════════════════════════════════════════

def run_save_times(run_dir: Path) -> dict[str, tuple[str, str]]:
    """{run_id: (when the run saved its signals, where that comes from)}, from
    a market's run files: the saved output (<time>.json, _meta.saved_at) or,
    without it, the cascade file (<run_id>_cascade.json, its last finished
    step). A delta run copies the analysis time of the run before it, and its
    output is saved under that time, so it may replace the earlier run's file:
    the run_id inside a file is what counts, never the file's name."""
    times = {}
    for f in sorted(Path(run_dir).glob("*.json")):
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict) or not d.get("run_id"):
            continue
        if f.name.endswith("_cascade.json"):
            done = [_utc_time(st.get("completed_at")) for st in d.get("steps") or []]
            done = [x for x in done if x is not None]
            if done and d["run_id"] not in times:
                times[d["run_id"]] = (max(done).isoformat(), "cascade file, last finished step")
        else:
            saved = _utc_time((d.get("_meta") or {}).get("saved_at"))
            if saved is not None:
                times[d["run_id"]] = (saved.isoformat(), "run output, saved_at")
    return times


def as_of_run_saved_at(run_dir: Path, as_of_date: str) -> str | None:
    """When the as-of run of as_of_date saved its output: _backtest_meta.
    generated_at of <run_dir>/<YYYYMMDD>.json, the file historical_analysis.py
    writes for that date; None without it. A later run of the same date
    replaces that file, so it gives the last run's time."""
    f = Path(run_dir) / f"{str(as_of_date).replace('-', '').replace(':', '').replace('T', '_')}.json"
    try:
        meta = json.loads(f.read_text()).get("_backtest_meta") or {}
    except (OSError, ValueError, AttributeError):
        return None
    return meta.get("generated_at") if meta.get("as_of_date") == as_of_date else None


def load_signals(store_dir: Path, symbol: str) -> list[dict]:
    """Rows of <store_dir>/<SYMBOL>/trades.jsonl that describe a trade, each
    tagged with its market, its line number in that file, from 1 (its "row"),
    and when it was issued:
      - issued_at from the row itself (with its issued_at_source, if any);
      - a row of an as-of run (as_of_date, historical_analysis.py) without
        it: as_of_issue_time, with the save time of its run's file in the
        _backtest_store folder next to the store;
      - else from the run's own files (run_save_times), else the row's
        timestamp; never earlier than the row's timestamp.
    issued_at_source says which."""
    path = Path(store_dir) / symbol.upper() / "trades.jsonl"
    if not path.exists():
        return []
    times = run_save_times(path.parent)
    as_of_runs = Path(store_dir).parent / "_backtest_store" / symbol.upper()
    signals = []
    for n, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip():
            continue
        try:
            sig = json.loads(line)
        except json.JSONDecodeError:
            continue
        if sig.get("direction") and sig.get("entry_zone") and sig.get("stop_loss"):
            sig["market"] = symbol.upper()
            sig["row"] = n
            if sig.get("issued_at"):
                sig.setdefault("issued_at_source", "row issued_at")
            elif sig.get("as_of_date"):
                when, why = as_of_issue_time(symbol, sig["as_of_date"],
                                             as_of_run_saved_at(as_of_runs, sig["as_of_date"]))
                sig["issued_at"], sig["issued_at_source"] = when.isoformat(), why
            else:
                stamped = _utc_time(sig.get("timestamp"))
                found = times.get(sig.get("run_id"))
                if found and stamped is not None and _utc_time(found[0]) > stamped:
                    sig["issued_at"], sig["issued_at_source"] = found
                else:
                    sig["issued_at"], sig["issued_at_source"] = sig.get("timestamp"), "row timestamp"
            signals.append(sig)
    return signals


def load_historical_signals(symbol: str) -> list[dict]:
    """All live signals of one market (_history/<SYMBOL>/trades.jsonl)."""
    return load_signals(HISTORY_DIR, symbol)


# ═══════════════════════════════════════════════════════════════
# STATISTICS
# ═══════════════════════════════════════════════════════════════

CHECK_GROUPS = ("pass_checks", "fail_checks")


def summarize(results: list[dict]) -> dict:
    """Headline numbers per market and in total, plus where every row went.

    The top level (accounting, total, one entry per market) covers every
    signal that was issued as a trade, whatever today's checks say: what a
    trader following the system got. Its accounting also counts every row
    ("rows") and the rows never issued ("not_issued"); its statuses cover
    the issued rows. Two more groups (CHECK_GROUPS) have the same shape:
      - pass_checks: the issued signals that pass today's checks (checks_of),
        that is what the system as it stands would have issued;
      - fail_checks: the signals that fail them, scored as shadow trades:
        issued ones that today's checks would reject, and ones the checks
        rejected when they were made. It shows what the checks remove. Its
        accounting adds the failed checks (by_check) and how many of its
        rows were never issued (not_issued).

    Only closed trades (status "filled") count; open trades are listed by
    the caller, not averaged in.
    """
    issued = [r for r in results if r["issued"]]
    out = _group(issued)
    out["accounting"] = {"rows": len(results), "issued": len(issued),
                         "not_issued": len(results) - len(issued),
                         **{k: v for k, v in out["accounting"].items() if k != "rows"}}
    out["pass_checks"] = _group([r for r in issued if r["passes_checks"]])
    failing = [r for r in results if not r["passes_checks"]]
    fail = _group(failing)
    fail["accounting"]["not_issued"] = sum(1 for r in failing if not r["issued"])
    by_check: dict[str, int] = {}
    for r in failing:
        by_check[r["failed_check"]] = by_check.get(r["failed_check"], 0) + 1
    fail["accounting"]["by_check"] = by_check
    out["fail_checks"] = fail
    return out


def _group(results: list[dict]) -> dict:
    """accounting, total and one entry per market, for one group of rows."""
    out = {"accounting": _accounting(results), "total": _stats(results)}
    for m in sorted({r["market"] for r in results}):
        out[m] = _stats([r for r in results if r["market"] == m])
    return out


def _accounting(results: list[dict]) -> dict:
    acc = {"rows": len(results)}
    for r in results:
        acc[r["status"]] = acc.get(r["status"], 0) + 1
    return acc


def _stats(results: list[dict]) -> dict:
    closed = [r for r in results if r["status"] == "filled"]
    s = {"trades": len(closed)}
    if not closed:
        return s
    for kind in ("gross", "net"):
        rs = [r[f"r_{kind}"] for r in closed]
        wins = [x for x in rs if x > 0]
        losses = [x for x in rs if x <= 0]
        s[kind] = {
            "won": len(wins),
            "win_rate_pct": round(100 * len(wins) / len(rs), 1),
            "mean_r": round(statistics.mean(rs), 2),
            "median_r": round(statistics.median(rs), 2),
            "total_r": round(sum(rs), 2),
            "profit_factor": (round(sum(wins) / -sum(losses), 2)
                              if losses and sum(losses) < 0 else None),
            "avg_win_r": round(statistics.mean(wins), 2) if wins else None,
            "avg_loss_r": round(statistics.mean(losses), 2) if losses else None,
        }
    return s
