#!/usr/bin/env python3
"""Fixes for fill_shadow_eval.py L1-E5 and passive_maker_arm.py L1-E6.

L1-E5: G1 span was computed over all rows (including pending), and G4
       passed on any positive OOS mean with no minimum sample.
       Fix: span over filled days only; G4 requires oos_n >= MIN_OOS_N.
L1-E6: append_passive had no file lock and no status/field consistency
       validation. Fix: flock-guarded append; validate combinations.
"""
import fcntl
import json
import os

MIN_OOS_N = 20


def gates_fixed(filled, net_pairs, ci, m6, oos, min_n, min_days, markout_floor):
    filled_days = {r["day"] for r in filled if r.get("day") is not None}
    span = (max(filled_days) - min(filled_days) + 1) if filled_days else 0
    oos_mean = (sum(oos) / len(oos)) if oos else None
    g1 = len(filled) >= min_n and span >= min_days
    g2 = bool(ci and ci[0] > 0)
    g3 = bool(m6 is not None and m6 >= markout_floor)
    g4 = bool(oos_mean is not None and oos_mean > 0 and len(oos) >= MIN_OOS_N)
    return {"G1": g1, "G2": g2, "G3": g3, "G4": g4,
            "span_filled_days": span, "oos_n": len(oos)}


def validate_passive(status, cancel_reason, fill_ts, fill_px, fill_qty_frac):
    """Return error string or None."""
    if status in ("filled", "partial"):
        if fill_ts is None or fill_px is None:
            return f"{status} requires fill_ts and fill_px"
    if status == "partial" and not (fill_qty_frac and 0 < fill_qty_frac < 1):
        return "partial requires 0 < fill_qty_frac < 1"
    if status == "cancelled" and not cancel_reason:
        return "cancelled requires cancel_reason"
    if status in ("pending", "unfilled", "expired", "no_fill") and fill_px is not None:
        return f"{status} must not carry fill_px"
    return None


def append_passive_locked(ledger_dir, rec, ledger_file="shadow_passive_maker.jsonl"):
    if not ledger_dir or not isinstance(rec, dict):
        return 0
    err = validate_passive(rec.get("status"), rec.get("cancel_reason"),
                           rec.get("fill_ts"), rec.get("fill_px"),
                           rec.get("fill_qty_frac"))
    if err:
        return 0
    try:
        os.makedirs(ledger_dir, exist_ok=True)
        path = os.path.join(ledger_dir, ledger_file)
        with open(path, "a", encoding="utf-8") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return 1
    except Exception:
        return 0


def _selftest():
    filled = [{"day": 100}, {"day": 101}]
    g = gates_fixed(filled, [], [0.1, 0.2], 0.0, [0.5], 80, 60, -0.05)
    assert g["span_filled_days"] == 2 and g["G1"] is False
    assert g["G4"] is False                      # oos_n=1 must not pass
    assert validate_passive("filled", None, None, None, None)
    assert validate_passive("cancelled", None, None, None, None)
    assert validate_passive("filled", None, 1, 100.0, 1.0) is None
    import tempfile
    d = tempfile.mkdtemp()
    assert append_passive_locked(d, {"status": "pending"}) == 1
    assert append_passive_locked(d, {"status": "filled"}) == 0
    print("fix_shadow_gates selftest OK")


if __name__ == "__main__":
    _selftest()
