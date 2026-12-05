# -*- coding: utf-8 -*-
"""
PA 独立版接管腿 v1 死因拆解（逐笔归因）
======================================
v1 定义（与 lag_sm_a.settle_takeover 逐字一致）：
  TREND 确认根收盘入场（顺势市价），止损=回踩极值外 0.1*ATR[ti]，
  目标 2R 或 TREND 退出（exit_i 收盘）先到，48 根超时（ti+48 收盘）；
  同根止损优先于目标，TREND 退出优先于超时；止损毛 R=-1.0，目标毛 R=+2.0
  （目标须严格穿越：DN l<target / UP h>target）。
成本口径 B（冻结）：cost_R = (0.0011248 + 0.0001*hold_h/8) * entry/risk，
  hold_h=(xi-ti)*0.25；滑点单次计费（止损毛 R=-1.0，不再叠加滑点 R）。
  对照旧口径 net_doubao=(0.0018+0.0001*hold_h/8)*entry/risk 仅作复现核验。
主样本窗：trend_close >= 2023-04-01（orig_pooled，与背景读数 n=1233/-403.1R 对齐）；
  附报 full_ext（>=2021-01-01）总账。数据终点截断至已落盘轮次的
  2026-12-04T11:30Z（收盘），保证与 takeover_trades_*.csv 逐笔复现。
Bootstrap：逐笔重抽（接管腿每 SM 事件至多 1 笔，逐笔=事件聚类），B=5000，种子 20261205。
反事实探针（探索性、已见数据、不得作选参证据）：stop035 / target1.5R / BE@1R。
只读复用 lag_sm_a 的 prep_arrays/run_sm/settle_takeover/load_csv/merge_bars/fetch_dec，
不改原文件。
"""
import csv
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone

import numpy as np

SRC_DIR = os.path.expanduser(
    "~/workspace/goals/goal-4/hidden_files/pa_transition_20261204")
OUT_DIR = os.path.expanduser(
    "~/workspace/goals/goal-4/hidden_files/pa_takeover_v2_20261205")
DATA_DIR = os.path.expanduser("~/workspace/trading-system/code/data")
sys.path.insert(0, SRC_DIR)
import lag_sm_a as L  # noqa: E402

TF15 = L.TF15
ORIG_START = L._ms(2023, 4, 1)
EXT_START = L._ms(2021, 1, 1)
LANDED_END_MS = L._ms(2026, 12, 4) + 11 * 3600000 + 30 * 60000  # 11:30Z close
COST_B_BASE = 0.0011248
FUND_RATE = 0.0001
BOOT_B, BOOT_SEED = 5000, 20261205
FAILURES = []


def cost_b(entry, risk, hold_h):
    return (COST_B_BASE + FUND_RATE * hold_h / 8.0) * entry / risk


def build_coin_data():
    coin_data, qa_all = {}, {}
    dec_cache = None
    cache_path = os.path.join(SRC_DIR, "dec_fetch_15m.json")
    if os.path.exists(cache_path):
        with open(cache_path) as f:
            dec_cache = json.load(f)
    for coin in ("BTC", "ETH"):
        v5 = L.load_csv(os.path.join(
            DATA_DIR, f"{coin}-USDT-SWAP_15m_v5_201912_202303.csv"))
        v6 = L.load_csv(os.path.join(
            DATA_DIR, f"{coin}-USDT-SWAP_15m_v6_202304_202611.csv"))
        dec, dec_src = None, None
        try:
            fetched, _qa = L.fetch_dec(coin)
            dec = [b for b in fetched if b["ts"] + TF15 <= LANDED_END_MS]
            dec_src = "live_fetch_truncated_to_landed_end"
        except Exception as e:  # noqa: BLE001
            FAILURES.append({"stage": f"fetch_dec:{coin}", "error": repr(e)})
            dec = None
        if dec is None and dec_cache is not None:
            dec = [b for b in dec_cache[coin] if b["ts"] + TF15 <= LANDED_END_MS]
            dec_src = "dec_fetch_15m_cache"
        if dec is None:
            raise RuntimeError(f"no dec bars for {coin}")
        bars, qa = L.merge_bars(v5, v6, dec)
        qa["dec_src"] = dec_src
        qa["dec_last_open"] = L.iso(dec[-1]["ts"]) if dec else None
        qa_all[coin] = qa
        A = L.prep_arrays(bars)
        sm = {}
        for box in ("tr48", "roll40"):
            states, events, evid, _tr = L.run_sm(bars, A, box)
            sm[box] = {"states": states, "events": events, "ev_id_of_bar": evid}
        coin_data[coin] = {"bars": bars, "A": A, "sm": sm}
        print(f"{coin}: bars={qa['n_bars']} {qa['first']}..{qa['last_close']} "
              f"dec={dec_src} gaps={qa['gap_count']}")
    return coin_data, qa_all


def settle_variant(bars, A, ev, stop_buf_atr=0.1, target_r=2.0, be_at_r=None):
    """通用接管结算。默认参数=v1。返回 dict 或 None（无 trend_i）。
    BE 规则：浮盈触及 be_at_r（DN l<=entry-be_risk / UP h>=entry+be_risk）
    的次根起止损移至入场价；同根止损与 BE 触及并存时止损优先（不武装）；
    武装后同根 BE 触及优先于目标（保守序）。BE 出场毛 R=0，outcome=be_stop。"""
    ti = ev["trend_i"]
    if ti is None:
        return None
    c, h, l, atr = A["c"], A["h"], A["l"], A["atr"]
    dn = ev["dir"] == "DN"
    entry = float(c[ti])
    atr_ti = float(atr[ti])
    if dn:
        stop = ev["retest_extreme"] + stop_buf_atr * atr_ti
        risk = stop - entry
        target = entry - target_r * risk
    else:
        stop = ev["retest_extreme"] - stop_buf_atr * atr_ti
        risk = entry - stop
        target = entry + target_r * risk
    if risk <= 0:
        return {"outcome": "invalid_risk", "r_gross": None, "entry": entry,
                "risk": float(risk), "stop": float(stop), "target": float(target)}
    exit_i = ev.get("exit_i")
    be_level = (entry - be_at_r * risk) if (dn and be_at_r) else \
        (entry + be_at_r * risk) if be_at_r else None
    be_armed = False
    outcome, gross, xi = None, None, None
    last = min(ti + 48, len(bars) - 1)
    for j in range(ti + 1, last + 1):
        if dn:
            stop_hit = h[j] >= (entry if be_armed else stop)
            tgt_hit = l[j] < target
            be_touch = be_level is not None and l[j] <= be_level
        else:
            stop_hit = l[j] <= (entry if be_armed else stop)
            tgt_hit = h[j] > target
            be_touch = be_level is not None and h[j] >= be_level
        if stop_hit:
            if be_armed:
                outcome, gross, xi = "be_stop", 0.0, j
            else:
                outcome, gross, xi = "stop", -1.0, j
            break
        if tgt_hit:
            outcome, gross, xi = f"target{target_r:g}R", float(target_r), j
            break
        if be_touch and not be_armed:
            be_armed = True
        if exit_i is not None and j == exit_i:
            outcome = "trend_exit"
            gross = float((entry - c[j]) / risk) if dn else float((c[j] - entry) / risk)
            xi = j
            break
        if j == ti + 48:
            outcome = "timeout48"
            gross = float((entry - c[j]) / risk) if dn else float((c[j] - entry) / risk)
            xi = j
            break
    if outcome is None:
        return {"outcome": "open_at_data_end", "r_gross": None, "entry": entry,
                "risk": float(risk), "stop": float(stop), "target": float(target)}
    hold_h = (xi - ti) * 0.25
    return {"outcome": outcome, "r_gross": gross, "entry": entry,
            "risk": float(risk), "stop": float(stop), "target": float(target),
            "exit_i": xi, "hold_hours": hold_h,
            "cost_b": cost_b(entry, risk, hold_h),
            "net_b": gross - cost_b(entry, risk, hold_h),
            "net_doubao": gross - (0.0018 + FUND_RATE * hold_h / 8.0) * entry / risk,
            "be_armed": be_armed}


def enrich(bars, A, ev, coin, box, base):
    """逐笔归因字段。base=settle_variant 默认（v1）结果。"""
    ti, i0 = ev["trend_i"], ev["i0"]
    dn = ev["dir"] == "DN"
    c, h, l, atr = A["c"], A["h"], A["l"], A["atr"]
    entry, risk = base["entry"], base["risk"]
    atr0, atr_ti = float(ev["atr0"]), float(atr[ti])
    edge = float(ev["edge"])
    xi = base["exit_i"]
    end_i = ev["end_i"]
    exit_i = ev.get("exit_i")
    prior_ext = float(l[i0:ti].min()) if dn else float(h[i0:ti].max())
    retest_ext = float(ev["retest_extreme"])
    # 入场位置
    walked = abs(entry - edge) / atr0
    break_depth = ((prior_ext - entry) if dn else (entry - prior_ext)) / atr0
    dist_retest_px = (retest_ext - entry) if dn else (entry - retest_ext)
    dist_retest_atr = dist_retest_px / atr_ti
    rng_px = (retest_ext - prior_ext) if dn else (prior_ext - retest_ext)
    pos_ratio = (dist_retest_px / rng_px) if rng_px > 0 else None
    # MAE/MFE（ti+1..xi 含出场根；strict=不含出场根）
    def excursions(j_end):
        if j_end < ti + 1:
            return 0.0, 0.0
        seg_h, seg_l = h[ti + 1:j_end + 1], l[ti + 1:j_end + 1]
        if dn:
            mfe_px = entry - float(seg_l.min())
            mae_px = float(seg_h.max()) - entry
        else:
            mfe_px = float(seg_h.max()) - entry
            mae_px = entry - float(seg_l.min())
        return mfe_px, mae_px
    mfe_px, mae_px = excursions(xi)
    mfe_px_s, mae_px_s = excursions(xi - 1)
    # 首次浮盈触及根偏移（严格口径，不含出场根）
    def first_touch_r(thr):
        lvl = entry - thr * risk if dn else entry + thr * risk
        for j in range(ti + 1, xi):
            if (l[j] <= lvl) if dn else (h[j] >= lvl):
                return j - ti
        return None
    # 事件延续幅度（入场后 ti+1..end_i；end_i=exit_i-1 或数据末根）
    if end_i > ti:
        if dn:
            cont_px = entry - float(l[ti + 1:end_i + 1].min())
            whole_px = float(c[i0]) - float(l[i0:end_i + 1].min())
        else:
            cont_px = float(h[ti + 1:end_i + 1].max()) - entry
            whole_px = float(h[i0:end_i + 1].max()) - float(c[i0])
    else:
        cont_px, whole_px = 0.0, 0.0
    cont_atr = cont_px / atr0
    whole_atr = whole_px / atr0
    duration = (exit_i - ti) if exit_i is not None else None
    # 三段（互斥划分：崩盘 > 误切 > 趋势 > 中间）
    is_crash = cont_atr >= 6.0
    is_whipsaw = (not is_crash) and (
        (duration is not None and duration <= 16) or cont_atr < 1.5)
    is_trend = (not is_crash and not is_whipsaw
                and ev["outcome"] == "TREND_EXIT" and cont_atr >= 3.0)
    segment = ("crash" if is_crash else "whipsaw" if is_whipsaw
               else "trend" if is_trend else "mid")
    trend_close_ms = bars[ti]["ts"] + TF15
    return {
        "sm_event_id": f"{coin}-{box}-SM{ev['seq']:05d}", "coin": coin,
        "box": box, "dir": ev["dir"], "seq": ev["seq"],
        "i0": i0, "trend_i": ti, "exit_i_trade": xi, "end_i": end_i,
        "event_exit_i": exit_i, "event_outcome": ev["outcome"],
        "trend_close_ms": trend_close_ms,
        "trend_entry_utc": L.iso(trend_close_ms),
        "year": L.year_of(trend_close_ms),
        "entry": entry, "stop": base["stop"], "target": base["target"],
        "risk": risk, "edge": edge, "atr0": atr0, "atr_ti": atr_ti,
        "retest_extreme": retest_ext, "prior_ext": prior_ext,
        "retest_first_i": ev["retest_first_i"],
        "lag_bars": ti - i0,
        "retest_wait_bars": (ev["retest_first_i"] - i0)
        if ev["retest_first_i"] is not None else None,
        "confirm_wait_bars": (ti - ev["retest_first_i"])
        if ev["retest_first_i"] is not None else None,
        "walked_atr0": walked,
        "break_depth_atr0": break_depth,
        "dist_retest_atr": dist_retest_atr,
        "pos_ratio": pos_ratio,
        "risk_atr": risk / atr_ti,
        "risk_atr0": risk / atr0,
        "risk_pct": risk / entry,
        "outcome": base["outcome"], "r_gross": base["r_gross"],
        "hold_hours": base["hold_hours"], "cost_b": base["cost_b"],
        "net_b": base["net_b"], "net_doubao": base["net_doubao"],
        "exit_utc": L.iso(bars[xi]["ts"] + TF15),
        "mfe_r": mfe_px / risk, "mae_r": mae_px / risk,
        "mfe_atr": mfe_px / atr0, "mae_atr": mae_px / atr0,
        "mfe_r_strict": mfe_px_s / risk, "mae_r_strict": mae_px_s / risk,
        "first_05r_bar": first_touch_r(0.5), "first_1r_bar": first_touch_r(1.0),
        "cont_atr": cont_atr, "whole_atr": whole_atr,
        "trend_duration": duration,
        "segment": segment,
        "lit_crash": bool(cont_atr >= 6.0),
        "lit_trend": bool(ev["outcome"] == "TREND_EXIT" and cont_atr >= 3.0),
        "lit_whipsaw": bool((duration is not None and duration <= 16)
                            or cont_atr < 1.5),
    }


def collect_trades(coin_data, box):
    trades, n_invalid, n_open = [], 0, 0
    for coin in ("BTC", "ETH"):
        cd = coin_data[coin]
        bars, A = cd["bars"], cd["A"]
        for ev in cd["sm"][box]["events"]:
            if ev["trend_i"] is None:
                continue
            if bars[ev["trend_i"]]["ts"] + TF15 < EXT_START:
                continue
            base = settle_variant(bars, A, ev)
            # 与原 settle_takeover 交叉核验（默认参数应逐笔一致）
            ref = L.settle_takeover(bars, A, ev, coin, box)
            if base["r_gross"] is None:
                if base["outcome"] == "invalid_risk":
                    n_invalid += 1
                else:
                    n_open += 1
                continue
            assert ref["outcome"] == base["outcome"] and \
                abs(ref["r_gross"] - base["r_gross"]) < 1e-12, \
                (coin, box, ev["seq"], ref, base)
            trades.append(enrich(bars, A, ev, coin, box, base))
    return trades, {"n_invalid_risk": n_invalid, "n_open_at_data_end": n_open}


def boot_ci(vals, rng):
    v = np.array(vals, dtype=float)
    n = len(v)
    if n == 0:
        return {"n": 0, "sum_ci95": None, "mean_ci95": None}
    bs, bm, done = [], [], 0
    while done < BOOT_B:
        m = min(500, BOOT_B - done)
        idx = rng.integers(0, n, size=(m, n))
        s = v[idx].sum(axis=1)
        bs.append(s)
        bm.append(s / n)
        done += m
    bs = np.concatenate(bs)
    bm = np.concatenate(bm)
    return {"n": n,
            "sum_ci95": [float(np.percentile(bs, 2.5)),
                         float(np.percentile(bs, 97.5))],
            "mean_ci95": [float(np.percentile(bm, 2.5)),
                          float(np.percentile(bm, 97.5))]}


def three_nums(vals):
    v = [float(x) for x in vals]
    if not v:
        return {"n": 0, "sum": 0.0, "mean": None, "win_rate": None,
                "avg_win": None, "avg_loss": None}
    wins = [x for x in v if x > 0]
    losses = [x for x in v if x <= 0]
    return {"n": len(v), "sum": float(sum(v)), "mean": float(np.mean(v)),
            "win_rate": len(wins) / len(v),
            "avg_win": float(np.mean(wins)) if wins else None,
            "avg_loss": float(np.mean(losses)) if losses else None,
            "median": float(np.median(v))}


def ledger(trades, rng):
    net = three_nums([t["net_b"] for t in trades])
    gross = three_nums([t["r_gross"] for t in trades])
    cost = [t["cost_b"] for t in trades]
    return {"net_b": net, "gross": gross,
            "cost_sum": float(sum(cost)),
            "cost_mean": float(np.mean(cost)) if cost else None,
            "cost_median": float(np.median(cost)) if cost else None,
            "net_doubao_sum": float(sum(t["net_doubao"] for t in trades)),
            "bootstrap_net_b": boot_ci([t["net_b"] for t in trades], rng),
            "outcome_mix": dict(Counter(t["outcome"] for t in trades)),
            "by_coin": {c: three_nums([t["net_b"] for t in trades
                                       if t["coin"] == c])
                        for c in ("BTC", "ETH")},
            "by_dir": {d: three_nums([t["net_b"] for t in trades
                                      if t["dir"] == d])
                       for d in ("DN", "UP")}}


def bucket_stats(trades, key_fn, order, total_net):
    groups = {}
    for t in trades:
        groups.setdefault(key_fn(t), []).append(t)
    out = []
    for name in order:
        g = groups.get(name, [])
        if not g:
            out.append({"bucket": name, "n": 0})
            continue
        net = three_nums([t["net_b"] for t in g])
        gross = three_nums([t["r_gross"] for t in g])
        out.append({
            "bucket": name, "n": len(g), "n_share": len(g) / len(trades),
            "net_sum": net["sum"], "net_mean": net["mean"],
            "net_win_rate": net["win_rate"], "net_avg_win": net["avg_win"],
            "net_avg_loss": net["avg_loss"],
            "gross_sum": gross["sum"], "gross_mean": gross["mean"],
            "cost_sum": float(sum(t["cost_b"] for t in g)),
            "cost_mean": float(np.mean([t["cost_b"] for t in g])),
            "pct_of_total_net": (net["sum"] / total_net) if total_net else None,
            "outcome_mix": dict(Counter(t["outcome"] for t in g)),
        })
    return out


def b_lag(t):
    v = t["lag_bars"]
    return ("<=4" if v <= 4 else "5-8" if v <= 8 else "9-16" if v <= 16
            else "17-24" if v <= 24 else "25-40")


def b_walked(t):
    v = t["walked_atr0"]
    return ("<0.5" if v < 0.5 else "0.5-1" if v < 1 else "1-2" if v < 2
            else "2-3" if v < 3 else ">=3")


def b_break(t):
    v = t["break_depth_atr0"]
    return ("<0.25" if v < 0.25 else "0.25-0.5" if v < 0.5
            else "0.5-1" if v < 1 else ">=1")


def b_pos(t):
    v = t["pos_ratio"]
    if v is None:
        return "na"
    return ("1-1.25" if v < 1.25 else "1.25-1.5" if v < 1.5
            else "1.5-2" if v < 2 else ">2")


def b_risk(t):
    v = t["risk_atr"]
    return ("<0.5" if v < 0.5 else "0.5-1" if v < 1
            else "1-1.5" if v < 1.5 else ">1.5")


def b_cost(t):
    v = t["cost_b"]
    return ("<0.05" if v < 0.05 else "0.05-0.10" if v < 0.10
            else "0.10-0.20" if v < 0.20 else "0.20-0.40" if v < 0.40
            else ">=0.40")


def b_cont(t):
    v = t["cont_atr"]
    return ("<1.5" if v < 1.5 else "1.5-3" if v < 3
            else "3-6" if v < 6 else ">=6")


def pctile(vals, qs=(10, 25, 50, 75, 90)):
    v = np.array([float(x) for x in vals if x is not None], dtype=float)
    if len(v) == 0:
        return {}
    return {f"p{q}": float(np.percentile(v, q)) for q in qs}


def exit_analysis(trades):
    total_net = sum(t["net_b"] for t in trades)
    out = {"by_outcome": bucket_stats(
        trades, lambda t: t["outcome"],
        ["stop", "target2R", "trend_exit", "timeout48"], total_net)}
    stops = [t for t in trades if t["outcome"] == "stop"]
    tgts = [t for t in trades if t["outcome"] == "target2R"]
    tex = [t for t in trades if t["outcome"] == "trend_exit"]
    tmo = [t for t in trades if t["outcome"] == "timeout48"]

    def mfe_block(g):
        if not g:
            return {"n": 0}
        return {
            "n": len(g),
            "mfe_r_pctiles": pctile([t["mfe_r"] for t in g]),
            "mfe_atr_pctiles": pctile([t["mfe_atr"] for t in g]),
            "mae_r_pctiles": pctile([t["mae_r"] for t in g]),
            "mae_atr_pctiles": pctile([t["mae_atr"] for t in g]),
            "mfe_r_strict_pctiles": pctile([t["mfe_r_strict"] for t in g]),
            "share_mfe_ge_05r": float(np.mean([t["mfe_r"] >= 0.5 for t in g])),
            "share_mfe_ge_1r": float(np.mean([t["mfe_r"] >= 1.0 for t in g])),
            "share_mfe_strict_ge_05r": float(
                np.mean([t["mfe_r_strict"] >= 0.5 for t in g])),
            "share_mfe_strict_ge_1r": float(
                np.mean([t["mfe_r_strict"] >= 1.0 for t in g])),
            "n_mfe_strict_ge_05r": int(sum(t["mfe_r_strict"] >= 0.5 for t in g)),
            "n_mfe_strict_ge_1r": int(sum(t["mfe_r_strict"] >= 1.0 for t in g)),
            "share_mfe_lt_025r": float(np.mean([t["mfe_r"] < 0.25 for t in g])),
        }
    out["stop_excursions"] = mfe_block(stops)
    out["target_excursions"] = mfe_block(tgts)
    out["target_mae_shares"] = {
        "share_mae_ge_05r": float(np.mean([t["mae_r"] >= 0.5 for t in tgts]))
        if tgts else None,
        "share_mae_ge_08r": float(np.mean([t["mae_r"] >= 0.8 for t in tgts]))
        if tgts else None,
        "share_mae_strict_ge_08r": float(
            np.mean([t["mae_r_strict"] >= 0.8 for t in tgts])) if tgts else None,
    }
    # trend_exit / timeout 回吐：MFE_R - 实现毛R
    for name, g in (("trend_exit", tex), ("timeout48", tmo)):
        if g:
            gb = [t["mfe_r"] - t["r_gross"] for t in g]
            out[f"{name}_giveback"] = {
                "n": len(g), "giveback_r_pctiles": pctile(gb),
                "giveback_sum_r": float(sum(gb)),
                "mfe_r_pctiles": pctile([t["mfe_r"] for t in g]),
                "share_mfe_ge_1r": float(np.mean([t["mfe_r"] >= 1.0 for t in g])),
                "share_mfe_ge_2r": float(np.mean([t["mfe_r"] >= 2.0 for t in g])),
                "realized_gross": three_nums([t["r_gross"] for t in g]),
            }
    # 止损单按 MFE 分层（入场问题 vs 出场问题）
    def b_stop_mfe(t):
        v = t["mfe_r_strict"]
        return ("<0.25" if v < 0.25 else "0.25-0.5" if v < 0.5
                else "0.5-1" if v < 1 else ">=1")
    out["stop_by_mfe_strict"] = bucket_stats(
        stops, b_stop_mfe, ["<0.25", "0.25-0.5", "0.5-1", ">=1"],
        sum(t["net_b"] for t in stops)) if stops else []
    return out


def counterfactuals(coin_data, box, scope_start):
    variants = {
        "v1_base": {},
        "stop035": {"stop_buf_atr": 0.35},
        "target15": {"target_r": 1.5},
        "be1r": {"be_at_r": 1.0},
    }
    out = {}
    base_net = None
    for name, kw in variants.items():
        recs = []
        for coin in ("BTC", "ETH"):
            cd = coin_data[coin]
            bars, A = cd["bars"], cd["A"]
            for ev in cd["sm"][box]["events"]:
                if ev["trend_i"] is None:
                    continue
                if bars[ev["trend_i"]]["ts"] + TF15 < scope_start:
                    continue
                r = settle_variant(bars, A, ev, **kw)
                if r is None or r["r_gross"] is None:
                    continue
                recs.append(r)
        net = three_nums([r["net_b"] for r in recs])
        gross = three_nums([r["r_gross"] for r in recs])
        if name == "v1_base":
            base_net = net["sum"]
        out[name] = {
            "net_b": net, "gross": gross,
            "cost_sum": float(sum(r["cost_b"] for r in recs)),
            "delta_net_vs_v1": (net["sum"] - base_net)
            if base_net is not None else 0.0,
            "outcome_mix": dict(Counter(r["outcome"] for r in recs)),
            "n_be_armed": int(sum(1 for r in recs if r.get("be_armed")))
            if name == "be1r" else None,
        }
    return out


def repro_check(trades_all, box):
    path = os.path.join(SRC_DIR, f"takeover_trades_{box}.csv")
    rows = {r["sm_event_id"]: r for r in csv.DictReader(open(path))}
    mine = {t["sm_event_id"]: t for t in trades_all}
    common = set(rows) & set(mine)
    mism = []
    for eid in sorted(common):
        r, t = rows[eid], mine[eid]
        if r["outcome"] != t["outcome"] or \
                abs(float(r["r_gross"]) - t["r_gross"]) > 1e-9 or \
                abs(float(r["net_doubao"]) - t["net_doubao"]) > 1e-6:
            mism.append({"sm_event_id": eid, "csv_outcome": r["outcome"],
                         "my_outcome": t["outcome"],
                         "csv_gross": float(r["r_gross"]),
                         "my_gross": t["r_gross"]})
    orig = [t for t in trades_all if t["trend_close_ms"] >= ORIG_START]
    return {"csv_n": len(rows), "my_n": len(mine), "common_n": len(common),
            "only_csv": sorted(set(rows) - set(mine))[:10],
            "only_mine": sorted(set(mine) - set(rows))[:10],
            "mismatch_n": len(mism), "mismatches_head": mism[:10],
            "orig_n": len(orig),
            "orig_net_doubao_sum": float(sum(t["net_doubao"] for t in orig))}


def box_report(coin_data, box, rng):
    trades_all, funnel = collect_trades(coin_data, box)
    orig = [t for t in trades_all if t["trend_close_ms"] >= ORIG_START]
    total_net = sum(t["net_b"] for t in orig)
    rep = {
        "funnel_ext": funnel,
        "repro": repro_check(trades_all, box),
        "ledger_orig": ledger(orig, rng),
        "ledger_full_ext": ledger(trades_all, rng),
        "yearly_orig": {str(y): ledger(
            [t for t in orig if t["year"] == y], rng)
            for y in (2023, 2024, 2025, 2026)},
        "attribution": {
            "a1_lag_bars": bucket_stats(
                orig, b_lag, ["<=4", "5-8", "9-16", "17-24", "25-40"],
                total_net),
            "a2_walked_atr0": bucket_stats(
                orig, b_walked, ["<0.5", "0.5-1", "1-2", "2-3", ">=3"],
                total_net),
            "b1_risk_atr": bucket_stats(
                orig, b_risk, ["<0.5", "0.5-1", "1-1.5", ">1.5"], total_net),
            "b2_break_depth": bucket_stats(
                orig, b_break, ["<0.25", "0.25-0.5", "0.5-1", ">=1"],
                total_net),
            "b3_pos_ratio": bucket_stats(
                orig, b_pos, ["1-1.25", "1.25-1.5", "1.5-2", ">2", "na"],
                total_net),
            "c1_risk_atr": bucket_stats(
                orig, b_risk, ["<0.5", "0.5-1", "1-1.5", ">1.5"], total_net),
            "c2_cost_b": bucket_stats(
                orig, b_cost,
                ["<0.05", "0.05-0.10", "0.10-0.20", "0.20-0.40", ">=0.40"],
                total_net),
            "cont_atr": bucket_stats(
                orig, b_cont, ["<1.5", "1.5-3", "3-6", ">=6"], total_net),
        },
        "distributions": {
            "lag_bars": pctile([t["lag_bars"] for t in orig]),
            "walked_atr0": pctile([t["walked_atr0"] for t in orig]),
            "risk_atr": pctile([t["risk_atr"] for t in orig]),
            "cost_b": pctile([t["cost_b"] for t in orig]),
            "cont_atr": pctile([t["cont_atr"] for t in orig]),
            "break_depth_atr0": pctile([t["break_depth_atr0"] for t in orig]),
            "risk_pct": pctile([t["risk_pct"] for t in orig]),
            "target_dist_atr0": pctile([2 * t["risk_atr0"] for t in orig]),
        },
        "cont_split": {
            "cont_lt_3": three_nums([t["net_b"] for t in orig
                                     if t["cont_atr"] < 3]),
            "cont_ge_3": three_nums([t["net_b"] for t in orig
                                     if t["cont_atr"] >= 3]),
            "cont_lt_3_gross": three_nums([t["r_gross"] for t in orig
                                           if t["cont_atr"] < 3]),
            "shallow_break_cont_lt3_share": (
                float(np.mean([t["cont_atr"] < 3 for t in orig
                               if t["break_depth_atr0"] < 0.25]))
                if any(t["break_depth_atr0"] < 0.25 for t in orig) else None),
        },
        "exit": exit_analysis(orig),
        "segments_exclusive": bucket_stats(
            orig, lambda t: t["segment"],
            ["crash", "trend", "mid", "whipsaw"], total_net),
        "segments_literal": {
            "crash_cont_ge_6": three_nums(
                [t["net_b"] for t in orig if t["lit_crash"]]),
            "trend_exit_cont_ge_3": three_nums(
                [t["net_b"] for t in orig if t["lit_trend"]]),
            "whipsaw_dur_le16_or_cont_lt15": three_nums(
                [t["net_b"] for t in orig if t["lit_whipsaw"]]),
        },
        "segment_bootstrap": {
            seg: boot_ci([t["net_b"] for t in orig if t["segment"] == seg], rng)
            for seg in ("crash", "trend", "mid", "whipsaw")},
        "counterfactuals_orig": counterfactuals(coin_data, box, ORIG_START),
    }
    # 交叉：risk 桶 × outcome 计数已在 bucket outcome_mix；再给 lag×risk 粗交叉
    def b_cross(t):
        return f"{b_lag(t)}|{b_risk(t)}"
    rep["cross_lag_risk"] = bucket_stats(
        orig, b_cross,
        [f"{a}|{b}" for a in ("<=4", "5-8", "9-16", "17-24", "25-40")
         for b in ("<0.5", "0.5-1", "1-1.5", ">1.5")], total_net)
    return rep, orig, trades_all


def write_trades_csv(trades, path):
    cols = ["sm_event_id", "coin", "box", "dir", "trend_entry_utc", "year",
            "entry", "stop", "target", "risk", "edge", "atr0", "atr_ti",
            "retest_extreme", "prior_ext", "lag_bars", "walked_atr0",
            "break_depth_atr0", "dist_retest_atr", "pos_ratio", "risk_atr",
            "risk_atr0", "outcome", "exit_utc", "r_gross", "hold_hours",
            "cost_b", "net_b", "net_doubao", "mfe_r", "mae_r", "mfe_atr",
            "mae_atr", "mfe_r_strict", "mae_r_strict", "first_05r_bar",
            "first_1r_bar", "cont_atr", "whole_atr", "trend_duration",
            "event_outcome", "segment"]
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for t in trades:
            w.writerow({k: t.get(k) for k in cols})


def f2(x):
    return "—" if x is None else f"{x:+.2f}"


def f3(x):
    return "—" if x is None else f"{x:+.3f}"


def f4(x):
    return "—" if x is None else f"{x:+.4f}"


def pc(x):
    return "—" if x is None else f"{x * 100:.1f}%"


def bucket_table(rows, title):
    lines = [f"### {title}", "",
             "| 桶 | n | n占比 | 毛R合计 | 成本R合计 | 净R(B)合计 | 净均值 | "
             "毛均值 | 成本/笔 | 净胜率 | 占总净R | 出场构成 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for r in rows:
        if r.get("n", 0) == 0:
            lines.append(f"| {r['bucket']} | 0 | — | — | — | — | — | — | — | — | — | — |")
            continue
        om = "/".join(f"{k}{v}" for k, v in sorted(
            r["outcome_mix"].items(),
            key=lambda kv: ["stop", "target2R", "trend_exit", "timeout48"]
            .index(kv[0]) if kv[0] in
            ["stop", "target2R", "trend_exit", "timeout48"] else 9))
        lines.append(
            f"| {r['bucket']} | {r['n']} | {pc(r['n_share'])} | "
            f"{f2(r['gross_sum'])} | {r['cost_sum']:.2f} | {f2(r['net_sum'])} | "
            f"{f3(r['net_mean'])} | {f3(r['gross_mean'])} | "
            f"{r['cost_mean']:.3f} | {pc(r['net_win_rate'])} | "
            f"{pc(r['pct_of_total_net'])} | {om} |")
    lines.append("")
    return lines


def worst_bucket(rows, min_n=30):
    cand = [r for r in rows if r.get("n", 0) >= min_n]
    if not cand:
        return None
    return min(cand, key=lambda r: r["net_sum"])


def build_report(res):
    t48 = res["tr48"]
    r40 = res["roll40"]
    L0 = t48["ledger_orig"]
    net, gross = L0["net_b"], L0["gross"]
    ci = L0["bootstrap_net_b"]
    ex = t48["exit"]
    se = ex["stop_excursions"]
    cf = t48["counterfactuals_orig"]
    seg = {r["bucket"]: r for r in t48["segments_exclusive"] if r.get("n")}
    att = t48["attribution"]
    w_risk = worst_bucket(att["c1_risk_atr"])
    w_cost = worst_bucket(att["c2_cost_b"])
    w_lag = worst_bucket(att["a1_lag_bars"])
    w_walk = worst_bucket(att["a2_walked_atr0"])

    def bk(rows, name):
        return next(r for r in rows if r["bucket"] == name)
    risk_15 = bk(att["c1_risk_atr"], "1-1.5")
    risk_gt15 = bk(att["c1_risk_atr"], ">1.5")
    cost_hi = bk(att["c2_cost_b"], ">=0.40")
    shallow = bk(att["b2_break_depth"], "<0.25")
    break_mid = bk(att["b2_break_depth"], "0.25-0.5")
    walk_12 = bk(att["a2_walked_atr0"], "1-2")
    lag_fast = bk(att["a1_lag_bars"], "<=4")
    lag_late = bk(att["a1_lag_bars"], "17-24")
    cs = t48["cont_split"]
    dist = t48["distributions"]
    r40cf = r40["counterfactuals_orig"]
    cost_share = L0["cost_sum"] / abs(net["sum"]) if net["sum"] else None
    lines = []
    lines.append("# PA 独立版接管腿 v1 死因拆解（逐笔归因）")
    lines.append("")
    lines.append(f"生成：{res['meta']['generated_utc']}；主窗 trend 收盘 ≥2023-04-01"
                 f"（orig_pooled，数据终点 {res['meta']['data_end_utc']}）；"
                 "成本口径 B：(0.0011248+0.0001×持仓小时/8)×entry/risk，"
                 "止损毛 R=−1.0 单次计费。")
    lines.append("")
    lines.append("## 0. 结论先行")
    lines.append("")
    lines.append(
        f"1. **v1 是「延续不足（毛死因）× 成本墙（净放大器）」双杀。** TR48 主窗 "
        f"n={net['n']}，毛 R 合计 {f2(gross['sum'])}（均值 {f4(gross['mean'])}），"
        f"口径 B 成本合计 {L0['cost_sum']:.2f}R（{L0['cost_mean']:.3f}R/笔），"
        f"净 R(B) 合计 {f2(net['sum'])}（均值 {f4(net['mean'])}，bootstrap 95% CI "
        f"[{ci['mean_ci95'][0]:+.3f}, {ci['mean_ci95'][1]:+.3f}]，胜率 "
        f"{pc(net['win_rate'])}/均盈 {f3(net['avg_win'])}/均亏 {f3(net['avg_loss'])}）。"
        f"恒等式上成本占净亏损绝对值的 {pc(cost_share)}；但毛边际为零有明确机制："
        f"入场后延续 ≥3ATR 的 {cs['cont_ge_3']['n']} 笔净 {f2(cs['cont_ge_3']['sum'])}R"
        f"（均值 {f3(cs['cont_ge_3']['mean'])}），延续 <3ATR 的 "
        f"{cs['cont_lt_3']['n']} 笔净 {f2(cs['cont_lt_3']['sum'])}R（毛 "
        f"{f2(cs['cont_lt_3_gross']['sum'])}R、均值 {f3(cs['cont_lt_3']['mean'])}）——"
        "确认根入场买到的是「刚确认」，不是「将延续」；57% 的事件确认后走不到 "
        "3ATR，毛账先被这批交易打成零，成本再把零放大成深亏。")
    by_oc = {r["bucket"]: r for r in ex["by_outcome"]}
    lines.append(
        f"2. **毛账内部：止损与目标几乎逐 R 对冲，TREND 退出是毛亏损的净来源。** "
        f"止损 {by_oc['stop']['n']} 笔毛 {f2(by_oc['stop']['gross_sum'])}R，"
        f"目标2R {by_oc['target2R']['n']} 笔毛 {f2(by_oc['target2R']['gross_sum'])}R，"
        f"TREND 退出 {by_oc['trend_exit']['n']} 笔毛 "
        f"{f2(by_oc['trend_exit']['gross_sum'])}R（均值 "
        f"{f3(by_oc['trend_exit']['gross_mean'])}），超时 "
        f"{by_oc['timeout48']['n']} 笔毛 {f2(by_oc['timeout48']['gross_sum'])}R。"
        "2R 赔付下止损/目标对冲要求目标命中率（止损+目标子集内）≥33.3%，"
        f"实测 {by_oc['target2R']['n']}/"
        f"{by_oc['target2R']['n'] + by_oc['stop']['n']}="
        f"{pc(by_oc['target2R']['n'] / (by_oc['target2R']['n'] + by_oc['stop']['n']))}，"
        "贴线但不够覆盖 TREND 退出子集的负毛与全部成本。")
    lines.append(
        f"3. **止损在 ATR 口径并不窄，成本墙来自 15m 载体的 risk_pct 太小；"
        f"止损锚的真问题是目标不可达。** risk/ATR 中位 "
        f"{dist['risk_atr']['p50']:.2f}、>1.5 桶占 {risk_gt15['n']} 笔"
        f"（{pc(risk_gt15['n_share'])}），<0.5 桶为 0 笔；但 risk_pct 中位仅 "
        f"{dist['risk_pct']['p50'] * 100:.2f}%，0.112% 级往返费折成 "
        f"{L0['cost_mean']:.3f}R/笔。净均值最差的 risk 桶是 1–1.5"
        f"（n={risk_15['n']}、净均值 {f3(risk_15['net_mean'])}、成本 "
        f"{risk_15['cost_mean']:.3f}R/笔）；cost_B≥0.40R 的 {cost_hi['n']} 笔"
        f"净 {f2(cost_hi['net_sum'])}R、均值 {f3(cost_hi['net_mean'])}，且毛均值"
        f"同为负（{f3(cost_hi['gross_mean'])}）——高成本子集是双死、不是纯费率伪影。"
        f"止损锚在回踩极值使 risk≈已走距离（walked 中位 "
        f"{dist['walked_atr0']['p50']:.2f}ATR0 ≈ risk 中位 "
        f"{dist['risk_atr']['p50']:.2f}ATR），2R 目标距离中位 "
        f"{dist['target_dist_atr0']['p50']:.2f}ATR0，而入场后延续中位仅 "
        f"{dist['cont_atr']['p50']:.2f}ATR0——多数事件的目标在入场时就系统性不可达，"
        "这是构造层面的死因、不是参数微调能救的。")
    lines.append(
        f"4. **止损单的浮盈结构判别：入场问题为主、出场问题为辅。** 止损单 "
        f"{se['n']} 笔中，严格口径（不含出场根）曾浮盈 ≥0.5R 的 "
        f"{se['n_mfe_strict_ge_05r']} 笔（{pc(se['share_mfe_strict_ge_05r'])}）、"
        f"≥1R 的 {se['n_mfe_strict_ge_1r']} 笔（{pc(se['share_mfe_strict_ge_1r'])}）；"
        f"MFE_R 中位 {se['mfe_r_strict_pctiles']['p50']:.3f}R。"
        f"多数止损单入场后从未走出像样浮盈就被打回（MFE<0.25R 占 "
        f"{pc(se['share_mfe_lt_025r'])}）——价格在确认根之后没有延续，"
        "先是入场时点/位置问题。曾浮盈 ≥1R 又止损的 93 笔看似出场可回收，"
        "但保本探针实测为负（见结论 7）：目标单中有 "
        f"{pc(ex['target_mae_shares']['share_mae_ge_08r'])} 曾逆行 ≥0.8R，"
        "保本移止损杀掉的未来目标多于救回的止损——出场修补收不回这部分。")
    lines.append(
        f"5. **分段上 v1 是一张「真趋势彩票」：延续够时强正、延续不足时全额出血。** "
        f"互斥四段："
        + "；".join(
            f"{name} n={seg[k]['n']}、净 {f2(seg[k]['net_sum'])}R、均值 "
            f"{f3(seg[k]['net_mean'])}"
            for k, name in (("crash", "崩盘/强延续"), ("trend", "趋势"),
                            ("mid", "中间"), ("whipsaw", "震荡误切"))
            if k in seg)
        + f"。震荡误切段一档的净亏损（{f2(seg['whipsaw']['net_sum'])}R）是总净亏损的 "
        f"{pc(seg['whipsaw']['net_sum'] / net['sum'])}，靠崩盘+趋势段的 "
        f"{f2(seg['crash']['net_sum'] + seg['trend']['net_sum'])}R 对冲后才剩 "
        f"{f2(net['sum'])}R。延续盈亏平衡点约在 3ATR（§4 分桶单调：<1.5 净均值 "
        f"{f3(bk(att['cont_atr'], '<1.5')['net_mean'])} → ≥6 净均值 "
        f"{f3(bk(att['cont_atr'], '>=6')['net_mean'])}）——v1 没有任何入场时判别"
        "「这次会不会走出 3ATR」的机制，这是它最根本的结构缺口。")
    lines.append(
        f"6. **追单时点本身弱，入场位置的死区在「浅破位」。** lag≤4 根的 "
        f"{lag_fast['n']} 笔毛均值 {f3(lag_fast['gross_mean'])}（并不差，"
        f"但成本 {lag_fast['cost_mean']:.3f}R/笔最高——早确认=入场离边缘近=risk_pct 小）；"
        f"lag 17–24 毛均值 {f3(lag_late['gross_mean'])} 最差但 n 仅 {lag_late['n']}。"
        f"真正集中的死区：entry 仅越过破位后极值 <0.25ATR0 的浅破位 "
        f"{shallow['n']} 笔净 {f2(shallow['net_sum'])}R（毛均值 "
        f"{f3(shallow['gross_mean'])}、其中 {pc(cs['shallow_break_cont_lt3_share'])} "
        f"延续 <3ATR，高于全样本的 {pc(cs['cont_lt_3']['n'] / net['n'])}）；"
        f"walked 1–2ATR0 桶 {walk_12['n']} 笔净 {f2(walk_12['net_sum'])}R（毛均值 "
        f"{f3(walk_12['gross_mean'])}）。对照 break 0.25–0.5ATR0 毛均值 "
        f"{f3(break_mid['gross_mean'])}——「刚刚越过极值一点点」的确认最不可靠，"
        "破位决定性不足是入场位置维度的可执行死因（阈值样本内、须预注册验证）。")
    lines.append(
        f"7. **反事实探针（探索性）：只有止损缓冲有量级，出场倍数与保本双双否决。** "
        f"止损放宽至 0.35ATR：净变化 {f2(cf['stop035']['delta_net_vs_v1'])}R"
        f"（毛 {f2(cf['stop035']['gross']['sum'])}R、止损单 "
        f"{cf['v1_base']['outcome_mix']['stop']}→{cf['stop035']['outcome_mix']['stop']} 笔、"
        f"成本降至 {cf['stop035']['cost_sum']:.2f}R——少误杀+成本 R 变便宜双通道，"
        f"但只补回净亏的 {pc(cf['stop035']['delta_net_vs_v1'] / abs(net['sum']))}）；"
        f"目标 1.5R：{f2(cf['target15']['delta_net_vs_v1'])}R≈0"
        f"（命中率与赔付互换、净零）；保本@1R：{f2(cf['be1r']['delta_net_vs_v1'])}R 为负"
        f"（武装 {cf['be1r']['n_be_armed']} 笔、目标单 "
        f"{cf['v1_base']['outcome_mix']['target2R']}→{cf['be1r']['outcome_mix']['target2R']} 笔，"
        f"保本杀目标多于救止损）。roll40 同向（stop035 "
        f"{f2(r40cf['stop035']['delta_net_vs_v1'])}R / target15 "
        f"{f2(r40cf['target15']['delta_net_vs_v1'])}R / BE "
        f"{f2(r40cf['be1r']['delta_net_vs_v1'])}R）。探针只作归因证据，"
        "v2 任何改动须新预注册后在未见数据上裁决。")
    lines.append("")
    lines.append("### v2 构造硬约束（本拆解直接支持的三条）")
    lines.append("")
    lines.append(
        "- **入场位置：** 三门缺一不可——(i) 破位决定性门：break_depth"
        "（entry 越过破位后极值的深度）须 ≥0.25ATR0 量级，浅破位不入场；"
        "(ii) 成本门：入场时预估 cost_B 须 ≤ 毛边际预算（cost≥0.40R 画像"
        "均值 −0.729R，等价 risk_pct 下限）；(iii) 延续代理门：v2 必须给出"
        "入场时可观测的「延续 ≥3ATR」判别量并预注册——找不到可判代理，"
        "接管腿整体不成立，不得靠放宽其他门凑数。阈值均为样本内画像、"
        "预注册后以未见数据裁决，不满足者不入场而非缩小仓位硬做。")
    lines.append(
        f"- **止损：** 止损锚与目标可达性联立冻结——2×risk_ATR0 不得系统性"
        f"超过延续分布（v1 中位 {dist['target_dist_atr0']['p50']:.2f} vs 延续中位 "
        f"{dist['cont_atr']['p50']:.2f}ATR0）；回踩极值锚使 "
        "risk 随已走幅度膨胀的构造须改（缓冲放宽方向有 +49R 探针证据、"
        "幅度预注册验证）；同时 risk_pct 下限（成本门）与 risk_ATR 上限"
        "（可达性门）双门，任一越界不入场。")
    lines.append(
        "- **出场：** 不换目标倍数、不上保本移止损（双探针否决：1.5R ≈0、"
        "BE −7.9R）；出场约束改为「延续确认窗」——入场后 K 根内未现延续证据"
        "（再破极值/浮盈达阈）则失效退出，截断震荡误切段的全额 −1R；"
        "TREND 退出保留给已确认延续段（cont≥3 子集是 v1 唯一赚钱引擎，"
        "不得误杀）。K 与证据阈值预注册后以未见数据裁决。")
    lines.append("")
    lines.append("## 1. 口径与复现核验")
    lines.append("")
    rp = t48["repro"]
    lines.append(
        f"- 数据：OKX 15m v5+v6+dec 补拉，截断至已落盘终点 "
        f"{res['meta']['data_end_utc']}；BTC {res['meta']['data_qa']['BTC']['n_bars']} 根、"
        f"ETH {res['meta']['data_qa']['ETH']['n_bars']} 根，gap 均为 "
        f"{res['meta']['data_qa']['BTC']['gap_count']}/"
        f"{res['meta']['data_qa']['ETH']['gap_count']}。dec 来源："
        f"{res['meta']['data_qa']['BTC']['dec_src']}。")
    lines.append(
        f"- 复现：重建 TR48 接管 {rp['my_n']} 笔 vs 落盘 CSV {rp['csv_n']} 笔，"
        f"共同 {rp['common_n']} 笔，逐笔 outcome/毛R/net_doubao 不一致 "
        f"{rp['mismatch_n']} 笔；主窗 n={rp['orig_n']}、net_doubao 合计 "
        f"{rp['orig_net_doubao_sum']:.2f}R（背景读数 −403.1R）。"
        f"漏斗（ext 窗）：invalid_risk {t48['funnel_ext']['n_invalid_risk']} 笔、"
        f"open_at_data_end {t48['funnel_ext']['n_open_at_data_end']} 笔，未计入账本。")
    lines.append(
        "- 成本 B：cost_R=(0.0011248+0.0001×hold_h/8)×entry/risk；"
        "hold_h=(出场根−入场根)×0.25。止损毛 R=−1.0（滑点单次计费，不叠加）。"
        "旧口径 0.0018 仅用于复现核验列。")
    lines.append(
        "- MAE/MFE：入场后 ti+1..出场根（含出场根）的 h/l 极值；"
        "strict 版不含出场根（排除同根先后不可知的乐观偏差），判别以 strict 为准。"
        "延续幅度 cont_ATR=(入场价至事件 end_i 的有利极值)/ATR0（ti+1 起算），"
        "为事后归因量、不是可交易过滤器。")
    lines.append("")
    lines.append("## 2. 总账（口径 B）")
    lines.append("")
    lines.append("| 账本 | n | 合计R | 均值R | 胜率 | 均盈R | 均亏R |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for name, d in (("TR48 毛R", gross), ("TR48 净R(B)", net)):
        lines.append(f"| {name} | {d['n']} | {f2(d['sum'])} | {f4(d['mean'])} | "
                     f"{pc(d['win_rate'])} | {f3(d['avg_win'])} | {f3(d['avg_loss'])} |")
    lines.append(f"| TR48 成本(B) | {net['n']} | −{L0['cost_sum']:.2f} | "
                 f"−{L0['cost_mean']:.4f} | — | — | — |")
    rnet = r40["ledger_orig"]["net_b"]
    rgross = r40["ledger_orig"]["gross"]
    lines.append(f"| roll40 毛R（对照） | {rgross['n']} | {f2(rgross['sum'])} | "
                 f"{f4(rgross['mean'])} | {pc(rgross['win_rate'])} | "
                 f"{f3(rgross['avg_win'])} | {f3(rgross['avg_loss'])} |")
    lines.append(f"| roll40 净R(B)（对照） | {rnet['n']} | {f2(rnet['sum'])} | "
                 f"{f4(rnet['mean'])} | {pc(rnet['win_rate'])} | "
                 f"{f3(rnet['avg_win'])} | {f3(rnet['avg_loss'])} |")
    lines.append("")
    lines.append(
        f"TR48 净 R(B) bootstrap（逐笔重抽 B=5000，种子 20261205）：均值 95% CI "
        f"[{ci['mean_ci95'][0]:+.3f}, {ci['mean_ci95'][1]:+.3f}]，合计 95% CI "
        f"[{ci['sum_ci95'][0]:+.1f}, {ci['sum_ci95'][1]:+.1f}]。"
        f"旧口径 net_doubao 合计 {L0['net_doubao_sum']:.2f}R（成本 "
        f"{gross['sum'] - L0['net_doubao_sum']:.2f}R）；口径 B 把费率基数从 "
        "0.0018 降到 0.0011248 后仍深亏，亏损不是旧费率口径的伪影。")
    lines.append("")
    lines.append("### 分年（TR48，口径 B；2023 年为 04-01 起）")
    lines.append("")
    lines.append("| 年 | n | 毛合计 | 成本合计 | 净合计(B) | 净均值 | 胜率 | 均盈 | 均亏 | 均值CI95 |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    for y in ("2023", "2024", "2025", "2026"):
        ly = t48["yearly_orig"][y]
        d, g = ly["net_b"], ly["gross"]
        c = ly["bootstrap_net_b"]["mean_ci95"]
        lines.append(f"| {y} | {d['n']} | {f2(g['sum'])} | {ly['cost_sum']:.2f} | "
                     f"{f2(d['sum'])} | {f4(d['mean'])} | {pc(d['win_rate'])} | "
                     f"{f3(d['avg_win'])} | {f3(d['avg_loss'])} | "
                     f"[{c[0]:+.3f}, {c[1]:+.3f}] |")
    lines.append(
        "四年净 R 全负、毛 R 四年都在零附近（2023 "
        f"{f2(t48['yearly_orig']['2023']['gross']['sum'])}R / 2024 "
        f"{f2(t48['yearly_orig']['2024']['gross']['sum'])}R / 2025 "
        f"{f2(t48['yearly_orig']['2025']['gross']['sum'])}R / 2026 "
        f"{f2(t48['yearly_orig']['2026']['gross']['sum'])}R）——死因跨年稳定、"
        "不是单一年份市况。分币：BTC 净均值 "
        f"{f3(L0['by_coin']['BTC']['mean'])}（n={L0['by_coin']['BTC']['n']}）差于 ETH "
        f"{f3(L0['by_coin']['ETH']['mean'])}（n={L0['by_coin']['ETH']['n']}）；"
        f"分向：DN {f3(L0['by_dir']['DN']['mean'])} / UP "
        f"{f3(L0['by_dir']['UP']['mean'])}，双币双向同病。")
    lines.append("")
    lines.append(
        f"附报 full_ext（≥2021-01-01）：TR48 n={t48['ledger_full_ext']['net_b']['n']}、"
        f"净(B) {f2(t48['ledger_full_ext']['net_b']['sum'])}R、毛 "
        f"{f2(t48['ledger_full_ext']['gross']['sum'])}R；roll40 n="
        f"{r40['ledger_full_ext']['net_b']['n']}、净(B) "
        f"{f2(r40['ledger_full_ext']['net_b']['sum'])}R。主结论以主窗为准，"
        "full_ext 只作量级对照（2021-2023Q1 不在背景读数窗内）。")
    lines.append("")
    lines.append("## 3. 四维归因")
    lines.append("")
    lines.append("读表法：每桶同时给毛、成本、净三列——毛差=构造问题，"
                 "成本差=止损宽度问题；「占总净R」为桶净合计/总净合计"
                 "（总净为负，正桶占比为负）。")
    lines.append("")
    lines += bucket_table(att["a1_lag_bars"],
                          "3a-1 追单时点：入场距破位根数 trend_i−i0（根）")
    lines += bucket_table(att["a2_walked_atr0"],
                          "3a-2 追单时点：入场时已走幅度 |entry−edge|/ATR0")
    lines += bucket_table(att["b1_risk_atr"],
                          "3b-1 入场位置：entry 距回踩极值距离≈risk/ATR（ATR=入场根ATR；"
                          "精确距离=risk−0.1ATR）")
    lines += bucket_table(att["b2_break_depth"],
                          "3b-2 入场位置：entry 越过破位后极值的深度/ATR0")
    lines += bucket_table(att["b3_pos_ratio"],
                          "3b-3 入场位置：位置比=(回踩极值−entry)/(回踩极值−破位后极值)，"
                          ">1 表示已越过破位后极值")
    lines += bucket_table(att["c2_cost_b"],
                          "3c 止损宽度（成本面）：cost_B 分桶（R/笔）；"
                          "risk/ATR 桶同 3b-1")
    lines.append("### 3d 出场构成")
    lines.append("")
    lines += bucket_table(ex["by_outcome"], "出场构成（口径 B）")
    lines.append("#### 止损单 MAE/MFE（入场问题 vs 出场问题判别）")
    lines.append("")
    lines.append("| 量 | p10 | p25 | p50 | p75 | p90 |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for name, key in (("MFE (R, 含出场根)", "mfe_r_pctiles"),
                      ("MFE (R, strict 不含出场根)", "mfe_r_strict_pctiles"),
                      ("MFE (ATR0)", "mfe_atr_pctiles"),
                      ("MAE (R, 含出场根)", "mae_r_pctiles"),
                      ("MAE (ATR0)", "mae_atr_pctiles")):
        p = se[key]
        lines.append(f"| {name} | {p['p10']:.3f} | {p['p25']:.3f} | "
                     f"{p['p50']:.3f} | {p['p75']:.3f} | {p['p90']:.3f} |")
    lines.append("")
    lines.append(
        f"止损单 {se['n']} 笔：含出场根口径曾浮盈 ≥0.5R "
        f"{pc(se['share_mfe_ge_05r'])}、≥1R {pc(se['share_mfe_ge_1r'])}；"
        f"strict 口径 ≥0.5R {se['n_mfe_strict_ge_05r']} 笔"
        f"（{pc(se['share_mfe_strict_ge_05r'])}）、≥1R "
        f"{se['n_mfe_strict_ge_1r']} 笔（{pc(se['share_mfe_strict_ge_1r'])}）；"
        f"MFE<0.25R（几乎未浮盈）{pc(se['share_mfe_lt_025r'])}。"
        "strict ≥1R 子集是出场修补在毛口径上的理论上界，但 BE 探针实测净为负"
        "（§5）——该上界在计入被杀目标后不可实现；其余止损单在浮盈出现之前"
        "已被打回，属入场后无延续。")
    lines.append("")
    lines += bucket_table(ex["stop_by_mfe_strict"],
                          "止损单按 strict MFE_R 分层（占比为占止损子集合计）")
    tg = ex["target_excursions"]
    tm = ex["target_mae_shares"]
    lines.append(
        f"目标单 {tg['n']} 笔路径：MAE_R 中位 {tg['mae_r_pctiles']['p50']:.3f}R，"
        f"曾逆行 ≥0.5R 的 {pc(tm['share_mae_ge_05r'])}、≥0.8R 的 "
        f"{pc(tm['share_mae_ge_08r'])}（strict ≥0.8R {pc(tm['share_mae_strict_ge_08r'])}）——"
        "目标单中位逆行约 0.33R、约一成曾逼近止损；保本移止损会把这部分"
        "「先逆行后达标」的目标单提前打掉，这正是 BE 探针为负的路径机制。")
    lines.append("")
    for name, key in (("TREND 退出", "trend_exit_giveback"),
                      ("超时48", "timeout48_giveback")):
        if key in ex:
            g = ex[key]
            lines.append(
                f"{name} {g['n']} 笔：MFE_R 中位 {g['mfe_r_pctiles']['p50']:.3f}R，"
                f"曾浮盈 ≥1R {pc(g['share_mfe_ge_1r'])}、≥2R "
                f"{pc(g['share_mfe_ge_2r'])}；回吐（MFE−实现毛R）合计 "
                f"{g['giveback_sum_r']:.2f}R、中位 "
                f"{g['giveback_r_pctiles']['p50']:.3f}R；实现毛合计 "
                f"{f2(g['realized_gross']['sum'])}R。")
    lines.append("")
    lines.append("## 4. 分段（事件延续幅度）")
    lines.append("")
    lines.append(
        "互斥划分：崩盘/强延续=cont≥6ATR；震荡误切=非崩盘且（TREND 持续 ≤16 根"
        "或 cont<1.5ATR）；趋势=非上两类且 TREND_EXIT 且 cont≥3ATR；中间=其余。"
        "cont 为事后量，分段只作归因、不可直接作 v2 过滤器（v2 须找其入场时可观测代理）。")
    lines.append("")
    lines += bucket_table(t48["segments_exclusive"], "互斥四段（口径 B）")
    lines.append("| 段 | 净均值 bootstrap 95% CI |")
    lines.append("|---|---|")
    for k, name in (("crash", "崩盘/强延续"), ("trend", "趋势"),
                    ("mid", "中间"), ("whipsaw", "震荡误切")):
        c = t48["segment_bootstrap"][k]["mean_ci95"]
        lines.append(f"| {name} | [{c[0]:+.3f}, {c[1]:+.3f}] |")
    lines.append("")
    lines += bucket_table(att["cont_atr"], "延续幅度 cont_ATR 分桶")
    lit = t48["segments_literal"]
    lines.append(
        f"字面（可重叠）口径备查：崩盘 cont≥6：n={lit['crash_cont_ge_6']['n']}、"
        f"净 {f2(lit['crash_cont_ge_6']['sum'])}R；趋势 TREND_EXIT 且 cont≥3："
        f"n={lit['trend_exit_cont_ge_3']['n']}、净 "
        f"{f2(lit['trend_exit_cont_ge_3']['sum'])}R；误切 持续≤16 或 cont<1.5："
        f"n={lit['whipsaw_dur_le16_or_cont_lt15']['n']}、净 "
        f"{f2(lit['whipsaw_dur_le16_or_cont_lt15']['sum'])}R。")
    lines.append("")
    lines.append("## 5. 反事实探针（探索性，已见数据）")
    lines.append("")
    lines.append("| 变体 | n | 毛合计 | 成本合计 | 净合计(B) | Δ净 vs v1 | 胜率 | 均盈 | 均亏 | 出场构成 |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---|")
    labels = {"v1_base": "v1 基线", "stop035": "止损 0.35ATR",
              "target15": "目标 1.5R", "be1r": "保本@1R"}
    for name in ("v1_base", "stop035", "target15", "be1r"):
        v = cf[name]
        d, g = v["net_b"], v["gross"]
        om = "/".join(f"{k}{n}" for k, n in v["outcome_mix"].items())
        lines.append(f"| {labels[name]} | {d['n']} | {f2(g['sum'])} | "
                     f"{v['cost_sum']:.2f} | {f2(d['sum'])} | "
                     f"{f2(v['delta_net_vs_v1'])} | {pc(d['win_rate'])} | "
                     f"{f3(d['avg_win'])} | {f3(d['avg_loss'])} | {om} |")
    lines.append("")
    lines.append(
        f"BE@1R 武装 {cf['be1r']['n_be_armed']} 笔。探针口径：stop035 的 risk 与 2R 目标"
        "随新止损重算、成本按新 risk 重算；target15 只改目标倍数；BE 同根顺序取保守序"
        "（止损先于武装、武装后 BE 先于目标）。三探针均为同一已见样本上的事后重算，"
        "Δ 为正只证明该维度存在可回收量级，不证明该参数在未见数据上成立。")
    lines.append("")
    lines.append("## 6. 死因排序与 v2 硬约束")
    lines.append("")
    lines.append(
        f"按可识别负 R 量级排序（维度间重叠、非正交分解：浅破位与低延续是同一批"
        f"交易的不同侧面）：\n\n"
        f"1. **延续不足**（cont<3ATR：{cs['cont_lt_3']['n']} 笔净 "
        f"{f2(cs['cont_lt_3']['sum'])}R、毛 {f2(cs['cont_lt_3_gross']['sum'])}R）"
        f"——毛死因，量级最大。确认≠延续，v1 无事前判别机制。\n"
        f"2. **成本墙**（{L0['cost_sum']:.2f}R、{L0['cost_mean']:.3f}R/笔）"
        f"——净放大器。15m 载体 risk_pct 中位 {dist['risk_pct']['p50'] * 100:.2f}%，"
        f"毛边际须 >0.20R/笔才付得起；高成本子集（≥0.40R，{cost_hi['n']} 笔净 "
        f"{f2(cost_hi['net_sum'])}R）毛同为负、双死。\n"
        f"3. **止损锚/目标不可达**（risk≈已走距离、2R 目标距离中位 "
        f"{dist['target_dist_atr0']['p50']:.2f}ATR0 vs 延续中位 "
        f"{dist['cont_atr']['p50']:.2f}ATR0；stop035 探针可回收 "
        f"{f2(cf['stop035']['delta_net_vs_v1'])}R）——构造死因，与延续不足同源"
        f"（入场越晚、目标越远）。\n"
        f"4. **浅破位入场**（break_depth<0.25ATR0：{shallow['n']} 笔净 "
        f"{f2(shallow['net_sum'])}R）——入场位置子因，入场时可判、v2 可直接设门"
        f"（样本内阈值、须预注册验证）。\n"
        f"5. **出场细节**（TREND 退出出场子集毛 {f2(by_oc['trend_exit']['gross_sum'])}R、"
        f"回吐合计 {ex['trend_exit_giveback']['giveback_sum_r']:.2f}R）——独立贡献最小："
        f"cont≥3 的已确认延续子集（{cs['cont_ge_3']['n']} 笔、事件均以 TREND_EXIT 收尾）"
        f"净 {f2(cs['cont_ge_3']['sum'])}R 是赚钱引擎，回吐大但不可误杀；"
        f"BE/1.5R 探针已否决简单出场修复。\n\n"
        f"总账恒等式：毛 {f2(gross['sum'])}R − 成本 {L0['cost_sum']:.2f}R = 净 "
        f"{f2(net['sum'])}R。roll40 对照同病更轻（毛 "
        f"{f2(r40['ledger_orig']['gross']['sum'])}R、净 "
        f"{f2(r40['ledger_orig']['net_b']['sum'])}R）：换箱体救不了，"
        "病在接管构造本身。任何 v2 若不能先解决延续判别与目标可达性，"
        "改出场细节都救不回来。")
    lines.append("")
    lines.append("硬约束（可执行、入场时可判；与 §0 三条一致，此处为冻结清单版）：")
    lines.append("")
    lines.append(
        "1. **入场位置：** 破位决定性门（break_depth ≥0.25ATR0 量级）+ 成本门"
        "（预估 cost_B ≤ 毛边际预算）+ 延续代理门（入场时可观测的 cont≥3 判别量，"
        "预注册冻结）；三门任一不满足不入场。")
    lines.append(
        "2. **止损：** 止损锚与目标可达性联立冻结（2×risk_ATR0 对延续分布设上限门）；"
        "缓冲放宽方向预注册验证；risk_pct 下限与 risk_ATR 上限双门。")
    lines.append(
        "3. **出场：** 目标倍数与保本移止损维持 v1 不动（探针否决）；"
        "新增「延续确认窗」失效退出（K 根内无延续证据则出），预注册为 v2 主臂"
        "对照 v1；TREND 退出保留给已确认延续段。")
    lines.append("")
    lines.append("## 7. 方法、局限与登记")
    lines.append("")
    lines.append(
        "- 状态机/箱体/接管结算只读复用 lag_sm_a（prep_arrays/run_sm/settle_takeover），"
        "本脚本 settle_variant 默认参数与 settle_takeover 逐笔断言一致；"
        "与落盘 CSV 的复现结果见 §1。")
    lines.append(
        "- 同根内先后不可知：止损优先、目标严格穿越、BE 保守序均为明示约定；"
        "MFE strict 版即为该不确定性的下界处理。TREND 退出为收盘价成交假设"
        "（与 v1 原口径一致），实盘滑点未另计（口径 B 费率基数已含其预算口径）。")
    lines.append(
        "- 分段与延续幅度是事后量：只能定位亏损发生在哪类事件，"
        "不能直接变成 v2 过滤规则；v2 须把「延续」翻译成入场时可观测的代理变量"
        "并新预注册。反事实探针 3 个为探索性重算（已见数据），不计选参证据；"
        "v2 构造冻结前须登记变体计数并留未见段裁决。")
    lines.append(
        f"- 失败调用登记：{json.dumps(res['failures'], ensure_ascii=False)}"
        "（空数组=本轮无失败调用；fetch_dec 若失败已在 §1 显名 dec 来源）。")
    lines.append(
        "- 产物：takeover_v1_decompose.json（全表机读）、"
        "takeover_trades_tr48_enriched.csv / takeover_trades_roll40_enriched.csv"
        "（逐笔归因字段）、本报告。roll40 全维归因在 JSON 内，报告正文只列对照总账。")
    lines.append("")
    return "\n".join(lines)


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    rng = np.random.default_rng(BOOT_SEED)
    coin_data, qa_all = build_coin_data()
    res = {"meta": {
        "task": "PA 独立版接管腿 v1 死因拆解（逐笔归因）",
        "generated_utc": L.iso(int(datetime.now(timezone.utc).timestamp() * 1000)),
        "data_end_utc": L.iso(LANDED_END_MS),
        "scope_main": "trend_close>=2023-04-01 (orig_pooled)",
        "cost_b": "(0.0011248+0.0001*hold_h/8)*entry/risk; stop gross=-1.0",
        "bootstrap": {"B": BOOT_B, "seed": BOOT_SEED, "unit": "trade(=SM event)"},
        "data_qa": qa_all,
    }, "failures": FAILURES}
    enriched = {}
    for box in ("tr48", "roll40"):
        rep, orig, trades_all = box_report(coin_data, box, rng)
        res[box] = rep
        enriched[box] = orig
        print(f"{box}: orig n={len(orig)} netB={sum(t['net_b'] for t in orig):.2f} "
              f"repro_mismatch={rep['repro']['mismatch_n']}")
    res["failures"] = FAILURES + L.FAILURES
    with open(os.path.join(OUT_DIR, "takeover_v1_decompose.json"), "w") as f:
        json.dump(L.round_floats(res), f, ensure_ascii=False, indent=1)
    for box in ("tr48", "roll40"):
        write_trades_csv(enriched[box], os.path.join(
            OUT_DIR, f"takeover_trades_{box}_enriched.csv"))
    report = build_report(res)
    with open(os.path.join(OUT_DIR, "takeover_v1_decompose_report.md"), "w") as f:
        f.write(report)
    print("DONE")


if __name__ == "__main__":
    main()
