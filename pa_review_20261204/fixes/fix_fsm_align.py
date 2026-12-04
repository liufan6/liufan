#!/usr/bin/env python3
"""Fixes for p0d1_fsm_proto.py defects L1-F1 (bg alignment lookahead) and
L1-F2 (vacuous hold test). Drop-in replacements; run selftest to verify.

L1-F1: align_bg picked the background bar whose OPEN time <= t15, but the
struct value was computed from that bar's CLOSE, leaking up to one bg bar
of future data. Fix: pick the last bg bar that has CLOSED by the 15m bar's
close time.

L1-F2: the BREAKOUT hold test compared the recent low window against an
anchor that ratchets to the minimum low since breakout entry, making the
test always true. Fix: anchor the hold reference to the breakout edge
(the box boundary that was broken) instead of the running minimum.
"""
import bisect


def align_bg_fixed(bg, t15_open, bg_sec, tf_sec=900):
    """bg: {bar_open_ts: struct}. Return struct of last bg bar closed by
    the close of the 15m bar opening at t15_open."""
    keys = sorted(bg.keys())
    if not keys:
        return "range"
    decision_ts = t15_open + tf_sec          # 15m bar close
    # last bg bar with open + bg_sec <= decision_ts
    k = bisect.bisect_right(keys, decision_ts - bg_sec) - 1
    return bg[keys[k]] if k >= 0 else "range"


def hold_fixed(direction, lows_window, highs_window, edge, hold_buf):
    """Pullback-hold test anchored at the broken box edge.

    direction up: pullback low must stay >= edge - hold_buf.
    direction down: rebound high must stay <= edge + hold_buf.
    edge: box hi (up breakout) or box lo (down breakout) at entry.
    """
    if direction == "up":
        return min(lows_window) >= edge - hold_buf
    return max(highs_window) <= edge + hold_buf


def _selftest():
    # L1-F1: 4h bars open at 0, 14400, 28800; structs computed at their closes.
    bg = {0: "range", 14400: "bull", 28800: "bear"}
    # 15m bar opening at 14400+3600 (inside the bull 4h bar): old code would
    # already see "bull"; fixed code must still see "range" (bar not closed).
    assert align_bg_fixed(bg, 14400 + 3600, 14400) == "range"
    # 15m bar opening at 28800-900 closes exactly at 28800: bull bar closed.
    assert align_bg_fixed(bg, 28800 - 900, 14400) == "bull"
    # L1-F2: breakout up through edge=100, hold_buf=1.5; pullback low 97
    # breaks the hold (old ratchet-anchor test would pass it).
    assert hold_fixed("up", [101, 99.5, 97.0], [], 100.0, 1.5) is False
    assert hold_fixed("up", [101, 99.0, 98.6], [], 100.0, 1.5) is True
    assert hold_fixed("down", [], [99, 100.5, 103.0], 100.0, 1.5) is False
    print("fix_fsm_align selftest OK")


if __name__ == "__main__":
    _selftest()
