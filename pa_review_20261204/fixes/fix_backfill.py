#!/usr/bin/env python3
"""Fixes for pa_shadow_backfill.py defects L1-E1/E2/E3/E4.

L1-E1: gate_bars returns the in-progress bar; exit simulation must only
       see closed bars. Fix: drop bars whose close time is in the future.
L1-E2: gap-through-stop filled at the stop price. Fix: fill at bar open
       when the bar opens beyond the stop (matches replay_engine_v1).
L1-E3: start_ts semantics: normalize to signal bar CLOSE so the signal
       bar itself is never exit-checked.
L1-E4: px track must be invalid when detection price is already beyond
       the stop (trade could not have been entered).
"""
import time

TF_SEC = {"5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400}


def closed_bars(bars, tf, now_ts=None):
    """Drop the in-progress last bar (and any future bars)."""
    now_ts = now_ts if now_ts is not None else time.time()
    sec = TF_SEC.get(tf, 300)
    return [b for b in bars if b["t"] + sec <= now_ts]


def normalize_start_ts(arm):
    """Signal bar close, derived from open + tf when close is absent."""
    if arm.get("signal_bar_close"):
        return arm["signal_bar_close"]
    ts = arm.get("signal_ts")
    if ts is None:
        return None
    return ts + TF_SEC.get(arm.get("tf"), 300)


def simulate_exit_fixed(bars, start_ts, side, stop, tp1, max_hold_bars):
    out = {"status": "immature", "reason": None, "exit_ts": None,
           "exit_price": None, "bars_held": 0}
    if not bars or stop is None or tp1 is None or side not in ("long", "short"):
        out["status"] = "bad_input"
        return out
    i0 = next((i for i, b in enumerate(bars) if b["t"] >= start_ts), len(bars))
    if i0 >= len(bars):
        return out
    end_i = min(len(bars), i0 + max_hold_bars)
    held = 0
    for i in range(i0, end_i):
        b = bars[i]
        held += 1
        if side == "long":
            sl_hit, tp_hit = b["l"] <= stop, b["h"] >= tp1
        else:
            sl_hit, tp_hit = b["h"] >= stop, b["l"] <= tp1
        if sl_hit:
            # gap-through: fill at open when open is beyond stop
            px = b["o"] if (side == "long" and b["o"] < stop) or \
                           (side == "short" and b["o"] > stop) else stop
            out.update(status="closed", reason="stop", exit_ts=b["t"],
                       exit_price=px, bars_held=held)
            return out
        if tp_hit:
            out.update(status="closed", reason="tp1", exit_ts=b["t"],
                       exit_price=tp1, bars_held=held)
            return out
    if held >= max_hold_bars:
        last = bars[end_i - 1]
        out.update(status="closed", reason="timeout", exit_ts=last["t"],
                   exit_price=last["c"], bars_held=held)
    out["bars_held"] = held
    return out


def px_track_valid(side, entry_px, stop):
    """Detection price must be on the entry side of the stop."""
    if entry_px is None or stop is None:
        return False
    return entry_px > stop if side == "long" else entry_px < stop


def _selftest():
    bars = [{"t": 0, "o": 100, "h": 101, "l": 99, "c": 100},
            {"t": 900, "o": 95, "h": 96, "l": 94, "c": 95},   # gap below stop 98
            {"t": 1800, "o": 95, "h": 97, "l": 94, "c": 96}]
    r = simulate_exit_fixed(bars, 0, "long", 98, 110, 10)
    assert r["reason"] == "stop" and r["exit_price"] == 95, r  # open, not 98
    assert closed_bars(bars, "15m", now_ts=1000) == bars[:1]
    assert normalize_start_ts({"signal_ts": 0, "tf": "15m"}) == 900
    assert px_track_valid("long", 97, 98) is False
    assert px_track_valid("long", 100, 98) is True
    print("fix_backfill selftest OK")


if __name__ == "__main__":
    _selftest()
