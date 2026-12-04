#!/usr/bin/env python3
"""Fixes for pa_live_v19.py defects L1-D1/D2/D4.

L1-D1: _cfg hardcoded swing params override the params file. Fix: apply
       hardcoded values only as defaults (setdefault), params file wins.
L1-D2: _engines/_disabled_engines swallow all exceptions and return
       empty, silently disabling every engine. Fix: fail loud — raise
       ParamLoadError so the caller can alarm instead of going dark.
L1-D4: candidate construction indexes t["a1"]/t["r"]/t["tp1"]/t["stop"]
       directly; a malformed engine trade crashes the whole detector.
       Fix: validate fields per engine and skip only that engine.
"""
import json


class ParamLoadError(RuntimeError):
    pass


def load_engines(param_path):
    try:
        with open(param_path) as f:
            return json.load(f).get("authoritative", {}).get("engines", {})
    except FileNotFoundError:
        return {}
    except Exception as e:
        raise ParamLoadError(f"params file unreadable: {param_path}: {e}") from e


def load_disabled(param_path):
    try:
        with open(param_path) as f:
            return set(json.load(f).get("authoritative", {}).get("disabled_engines") or [])
    except FileNotFoundError:
        return set()
    except Exception as e:
        raise ParamLoadError(f"params file unreadable: {param_path}: {e}") from e


SW_DEFAULTS = {
    "1h": {"sw_l": 2, "sw_r": 2, "sw_fb": 15, "sw_age": 25, "stop_min": 4},
    "15m": {"sw_l": 5, "sw_r": 5, "sw_fb": 30, "sw_age": 60, "stop_min": 5},
    "5m": {"sw_l": 8, "sw_r": 8, "sw_fb": 50, "sw_age": 100, "stop_min": 2},
    "4h": {"sw_l": 2, "sw_r": 2, "sw_fb": 15, "sw_age": 25, "stop_min": 4},
}


def cfg_fixed(blk, tf, run_base):
    c = dict(run_base)
    for k, v in (blk or {}).items():
        if k in ("stats", "model", "range_only", "trend_only", "risk_eth", "risk_btc"):
            continue
        c[k] = v
    for k, v in SW_DEFAULTS.get(tf, {}).items():
        c.setdefault(k, v)          # params file wins; hardcoded is fallback only
    return c


def trade_ok(t):
    """Per-engine trade validation; malformed trades skip one engine only."""
    if not isinstance(t, dict):
        return False
    for k in ("t_epoch", "side", "entry", "stop", "tp1", "a1", "r"):
        if t.get(k) is None:
            return False
    return t["side"] in ("long", "short") and t["a1"] > 0 and t["entry"] != t["stop"]


def _selftest():
    import os, tempfile
    d = tempfile.mkdtemp()
    p = os.path.join(d, "params.json")
    open(p, "w").write("{broken json")
    try:
        load_engines(p)
        raise AssertionError("should have raised")
    except ParamLoadError:
        pass
    assert load_engines(os.path.join(d, "missing.json")) == {}
    c = cfg_fixed({"sw_l": 9}, "1h", {})
    assert c["sw_l"] == 9 and c["sw_r"] == 2
    assert trade_ok({"t_epoch": 1, "side": "long", "entry": 10, "stop": 9,
                     "tp1": 12, "a1": 1.0, "r": 1.0})
    assert not trade_ok({"t_epoch": 1, "side": "long", "entry": 10})
    print("fix_v19_guards selftest OK")


if __name__ == "__main__":
    _selftest()

def pick_fresh_candidate(fresh_hits_desc, gate_fn):
    """修复（Sol B2-5 核实成立）：原逻辑只看最新一笔，被拒即放弃；
    改为按时间降序逐笔过门，首笔合格即取。gate_fn(t)->bool。"""
    for t in fresh_hits_desc:
        if gate_fn(t):
            return t
    return None
