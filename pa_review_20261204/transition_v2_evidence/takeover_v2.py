# -*- coding: utf-8 -*-
"""
PA 独立版接管腿 v2 四构造回测（双箱体、冻结成本口径 B、S2 闸门、12-03/04/05 case）
================================================================================
构造（15m、OKX BTC/ETH；DN 为例，UP 镜像）：
- V1 对照：TREND 确认根收盘入场，止损=回踩极值外 0.1ATR（ATR 取确认根），2R，
  TREND 退出根收盘 / 48 根超时（与 lag_sm_a settle_takeover 同定义，成本换 B、
  双触仲裁换统一规则，见下）。
- V2-A 回踩接管：首次回踩根收盘入场（可交易口径：所有出现首次回踩的事件均入场，
  不以未来 TREND 确认为过滤，避免未来函数）；止损=max(回踩根 h+0.1ATR, edge+0.35ATR)
  （ATR 取回踩根）；2R；事件终止根（TREND 退出/收回/过期首个 RANGE 根）收盘平仓；
  48 根超时（自入场根）。每事件一单。
- V2-B 二次确认接管：TREND 确认后挂单，入场价=prior_ext=min(l[i0..ti-1])；
  挂单窗 (ti, ti+48] 且 TREND 未退出；开盘已越止损（o>=stop）记 no_fill_gap_stop；
  h 触及入场价成交；成交根内止损触及按止损出场（入场价在止损内侧，先触入场）；
  止损=回踩极值+0.05ATR（ATR 取确认根）；2R；TREND 退出/ti+48 超时。
- V2-C 结构延续接管：TREND 后首个已确认摆动高（3,3 分形，确认滞后 3 根，摆动根>ti）
  且为 LH（低于前一已确认摆动高（摆动根>=i0），无前摆动高时以回踩极值为参照）；
  摆动段最低=min(l[ti..sh])；首根收盘破段最低（t>=sh+3、t<=ti+96、仍在 TREND）
  以段最低价成交（止损单触及价）；止损=摆动高+0.1ATR（ATR 取触发根）；
  成交根开盘越止损记 no_fill_gap_stop，成交根内止损触及按止损出场；
  2R / TREND 退出 / 入场+96 超时。每事件一单。
- V2-D 波动收缩扩张接管：TREND 态内 4 根段 [s..s+3]（s>=ti）平均振幅
  mean(h-l)<0.6*ATR[s+3] 记收缩段；触发根 t 取最近已完成收缩段（段末<=t-1），
  c[t]<段最低（t<=ti+96、仍在 TREND）收盘入场；止损=段最高+0.1ATR（ATR 取触发根）；
  2R / TREND 退出 / 入场+96 超时。每事件一单。

共同口径：
- 状态机 import 复用 lag_sm_a.run_sm / prep_arrays / load_csv / merge_bars / fetch_dec，
  原文件不改。双箱体 tr48（主）+ roll40（对照）。
- 成本 B：cost_R=(0.0011248+0.0001*hold_h/8)*entry/risk；止损毛 R=-1.0、目标 +2.0
  （滑点单次，不再叠加 0.02R）。hold_h：收盘入场=(exit_idx-entry_idx)*0.25；
  止损单入场=(exit_idx-fill_idx)*0.25（同根出场 0）。
- 双触仲裁（出场根）：DN 开盘 o<=target 按目标、o>=stop 按止损；根内 h>=stop
  止损优先于 l<=target。UP 镜像。触及用 >=/<=。
- 数据：CSV v5+v6 + fetch_dec 补拉；收盘上限 min(运行时刻, 2026-12-05T10:00Z)，
  未收盘根剔除。样本：入场收盘 >=2023-01-01。
- Bootstrap：按事件聚类，B=5000，种子 20261205，单 rng 流固定处理序
  （箱体 tr48->roll40；构造 V1,V2-A,V2-B,V2-C,V2-D；范围 full,y2023..y2026,w365,oos60）。
  宇宙=该构造合格事件（V2-A：有首次回踩事件，以回踩收盘归属；其余：TREND 事件，
  以确认收盘归属），含零成交事件（0,0）。
- S2：W365（入场收盘 > END-365d）n>=30 且均值 CI 下限>0；OOS60（>END-60d）均值>0。
- 变体登记：4 构造 x2 箱体=8 + V1 对照重算 1 = 9 项。
"""
import csv
import json
import os
import sys
from collections import Counter
from datetime import datetime, timezone

import numpy as np

LAG_DIR = os.path.expanduser(
    "~/workspace/goals/goal-4/hidden_files/pa_transition_20261204")
sys.path.insert(0, LAG_DIR)
import lag_sm_a as L  # noqa: E402  (import 复用，不改原文件)

OUT_DIR = os.path.expanduser(
    "~/workspace/goals/goal-4/hidden_files/pa_takeover_v2_20261205")
DATA_DIR = L.DATA_DIR
TF15 = L.TF15
BOOT_B, BOOT_SEED = 5000, 20261205
SAMPLE_START = L._ms(2023, 1, 1)
CAP_MS = L._ms(2026, 12, 5) + 10 * 3600 * 1000  # 2026-12-05T10:00Z
CASE_START = L._ms(2026, 12, 3)
BOXES = ("tr48", "roll40")
CONSTRUCTS = ("V1", "V2-A", "V2-B", "V2-C", "V2-D")
FAILURES = []


def iso(ms):
    return L.iso(ms)


def year_of(ms):
    return L.year_of(ms)


# ---------------- 出场引擎 ----------------

def _bar_exit(dn, o, h, l, stop, target):
    """单根止损/目标仲裁。返回 'stop'/'target'/None。"""
    if dn:
        if o <= target:
            return "target"
        if o >= stop:
            return "stop"
        if h >= stop:
            return "stop"
        if l <= target:
            return "target"
    else:
        if o >= target:
            return "target"
        if o <= stop:
            return "stop"
        if l <= stop:
            return "stop"
        if h >= target:
            return "target"
    return None


def settle_holding(bars, A, dn, entry_idx, entry_px, stop, target,
                   close_exit_idx, timeout_idx, same_bar=False):
    """持仓结算。entry_idx 为入场根（收盘入场时出场自 entry_idx+1 起；
    same_bar=True 时入场根内先做止损/目标仲裁（止损单入场）。
    close_exit_idx: 收盘平仓根（TREND 退出/事件终止），可为 None。
    timeout_idx: 超时收盘根。返回 (outcome, gross, exit_idx) 或 (None,None,None)=数据末端未结。"""
    o, h, l, c = A["o"], A["h"], A["l"], A["c"]
    risk = (stop - entry_px) if dn else (entry_px - stop)
    start = entry_idx if same_bar else entry_idx + 1
    last = len(bars) - 1
    j = start
    while j <= last:
        hit = _bar_exit(dn, float(o[j]), float(h[j]), float(l[j]), stop, target)
        if hit == "stop":
            return "stop", -1.0, j
        if hit == "target":
            return "target2R", 2.0, j
        if close_exit_idx is not None and j == close_exit_idx:
            gross = float((entry_px - c[j]) / risk) if dn else float((c[j] - entry_px) / risk)
            return "trend_exit", gross, j
        if j == timeout_idx:
            gross = float((entry_px - c[j]) / risk) if dn else float((c[j] - entry_px) / risk)
            return "timeout", gross, j
        if close_exit_idx is not None and j > close_exit_idx:
            break
        if j > timeout_idx:
            break
        j += 1
    return None, None, None


def make_rec(coin, box, construct, ev, dn, entry_idx, entry_px, stop,
             outcome, gross, exit_idx, bars, extra=None):
    risk = float((stop - entry_px) if dn else (entry_px - stop))
    target = float(entry_px - 2 * risk) if dn else float(entry_px + 2 * risk)
    rec = {"construct": construct, "coin": coin, "box": box,
           "sm_event_id": f"{coin}-{box}-SM{ev['seq']:05d}", "dir": ev["dir"],
           "event_outcome": ev["outcome"],
           "entry_idx": int(entry_idx),
           "entry_close_ms": bars[entry_idx]["ts"] + TF15,
           "entry": float(entry_px), "stop": float(stop), "target": target,
           "risk": risk, "outcome": outcome, "r_gross": gross,
           "year": year_of(bars[entry_idx]["ts"] + TF15)}
    if extra:
        rec.update(extra)
    if gross is None:
        rec.update({"exit_idx": None, "exit_close_ms": None,
                    "hold_hours": None, "net_b": None})
        return rec
    hold_h = (exit_idx - entry_idx) * 0.25
    rec.update({"exit_idx": int(exit_idx),
                "exit_close_ms": bars[exit_idx]["ts"] + TF15,
                "hold_hours": hold_h,
                "net_b": gross - (0.0011248 + 0.0001 * hold_h / 8.0) * float(entry_px) / risk})
    return rec


def trend_exit_idx(ev):
    return ev.get("exit_i")


# ---------------- 各构造 ----------------

def trade_v1(bars, A, ev, coin, box):
    ti = ev["trend_i"]
    if ti is None:
        return None
    dn = ev["dir"] == "DN"
    c, atr = A["c"], A["atr"]
    entry = float(c[ti])
    stop = ev["retest_extreme"] + 0.1 * float(atr[ti]) if dn \
        else ev["retest_extreme"] - 0.1 * float(atr[ti])
    risk = (stop - entry) if dn else (entry - stop)
    if risk <= 0:
        return make_rec(coin, box, "V1", ev, dn, ti, entry, stop,
                        "invalid_risk", None, None, bars)
    target = entry - 2 * risk if dn else entry + 2 * risk
    outcome, gross, xi = settle_holding(
        bars, A, dn, ti, entry, stop, target, trend_exit_idx(ev), ti + 48)
    if outcome is None:
        return make_rec(coin, box, "V1", ev, dn, ti, entry, stop,
                        "open_at_data_end", None, None, bars)
    return make_rec(coin, box, "V1", ev, dn, ti, entry, stop, outcome, gross, xi, bars)


def trade_v2a(bars, A, ev, coin, box):
    e = ev["retest_first_i"]
    if e is None:
        return None
    dn = ev["dir"] == "DN"
    c, h, l, atr = A["c"], A["h"], A["l"], A["atr"]
    entry = float(c[e])
    a = float(atr[e])
    if dn:
        stop = max(float(h[e]) + 0.1 * a, ev["edge"] + 0.35 * a)
    else:
        stop = min(float(l[e]) - 0.1 * a, ev["edge"] - 0.35 * a)
    risk = (stop - entry) if dn else (entry - stop)
    if risk <= 0:
        return make_rec(coin, box, "V2-A", ev, dn, e, entry, stop,
                        "invalid_risk", None, None, bars)
    target = entry - 2 * risk if dn else entry + 2 * risk
    # 事件终止根：首个 RANGE 根 = end_i+1（OPEN 事件无终止根）
    term_idx = ev["end_i"] + 1 if ev["outcome"] != "OPEN" else None
    if term_idx is not None and term_idx > len(bars) - 1:
        term_idx = None
    outcome, gross, xi = settle_holding(
        bars, A, dn, e, entry, stop, target, term_idx, e + 48)
    extra = {"event_trend_confirmed": ev["trend_i"] is not None}
    if outcome is None:
        return make_rec(coin, box, "V2-A", ev, dn, e, entry, stop,
                        "open_at_data_end", None, None, bars, extra)
    if outcome == "trend_exit":
        outcome = "event_end"
    return make_rec(coin, box, "V2-A", ev, dn, e, entry, stop, outcome, gross, xi, bars, extra)


def trade_v2b(bars, A, ev, coin, box):
    ti = ev["trend_i"]
    if ti is None:
        return None
    dn = ev["dir"] == "DN"
    o, h, l, atr = A["o"], A["h"], A["l"], A["atr"]
    i0 = ev["i0"]
    entry_px = float(l[i0:ti].min()) if dn else float(h[i0:ti].max())
    stop = ev["retest_extreme"] + 0.05 * float(atr[ti]) if dn \
        else ev["retest_extreme"] - 0.05 * float(atr[ti])
    risk = (stop - entry_px) if dn else (entry_px - stop)
    base = {"order_entry_px": entry_px}
    if risk <= 0:
        return make_rec(coin, box, "V2-B", ev, dn, ti, entry_px, stop,
                        "invalid_risk", None, None, bars, base)
    target = entry_px - 2 * risk if dn else entry_px + 2 * risk
    exit_i = trend_exit_idx(ev)
    order_last = ti + 48
    if exit_i is not None:
        order_last = min(order_last, exit_i - 1)
    order_last = min(order_last, len(bars) - 1)
    fill_idx = None
    nofill = None
    j = ti + 1
    while j <= order_last:
        if dn:
            if float(o[j]) >= stop:
                nofill = "no_fill_gap_stop"; break
            if float(h[j]) >= entry_px:
                fill_idx = j; break
        else:
            if float(o[j]) <= stop:
                nofill = "no_fill_gap_stop"; break
            if float(l[j]) <= entry_px:
                fill_idx = j; break
        j += 1
    if fill_idx is None:
        if nofill is None:
            if exit_i is not None and exit_i - 1 <= ti + 48 and exit_i - 1 < len(bars) - 1:
                nofill = "no_fill_trend_exit"
            elif ti + 48 <= len(bars) - 1:
                nofill = "no_fill_timeout"
            else:
                nofill = "open_at_data_end"
        rec = make_rec(coin, box, "V2-B", ev, dn, ti, entry_px, stop,
                       nofill, None, None, bars, base)
        rec["entry_close_ms"] = bars[ti]["ts"] + TF15  # 归属以确认根计
        return rec
    outcome, gross, xi = settle_holding(
        bars, A, dn, fill_idx, entry_px, stop, target, exit_i, ti + 48,
        same_bar=True)
    if outcome is None:
        return make_rec(coin, box, "V2-B", ev, dn, fill_idx, entry_px, stop,
                        "open_at_data_end", None, None, bars, base)
    return make_rec(coin, box, "V2-B", ev, dn, fill_idx, entry_px, stop,
                    outcome, gross, xi, bars, base)


def trade_v2c(bars, A, ev, coin, box):
    ti = ev["trend_i"]
    if ti is None:
        return None
    dn = ev["dir"] == "DN"
    o, h, l, c, atr = A["o"], A["h"], A["l"], A["c"], A["atr"]
    sw_h, sw_l = A["sw_h"], A["sw_l"]
    n = len(bars)
    exit_i = trend_exit_idx(ev)
    search_last = min(ti + 96, ev["end_i"], n - 1)
    # 已确认摆动高/低（摆动根>=i0），按摆动根排序
    if dn:
        swings = [j for j in range(max(3, ev["i0"]), n - 3) if sw_h[j]]
        swing_val = lambda j: float(h[j])  # noqa: E731
    else:
        swings = [j for j in range(max(3, ev["i0"]), n - 3) if sw_l[j]]
        swing_val = lambda j: float(l[j])  # noqa: E731
    trigger = None  # (t, sh, seg_ext, stop)
    for k, sh in enumerate(swings):
        if sh <= ti:
            continue
        confirm_i = sh + 3
        if confirm_i > search_last:
            break
        val = swing_val(sh)
        if k > 0:
            ref = swing_val(swings[k - 1])
        else:
            ref = float(ev["retest_extreme"])
        is_lh = (val < ref) if dn else (val > ref)
        if not is_lh:
            continue
        if dn:
            seg_ext = float(l[ti:sh + 1].min())
        else:
            seg_ext = float(h[ti:sh + 1].max())
        t = confirm_i
        while t <= search_last:
            if dn and float(c[t]) < seg_ext:
                trigger = (t, sh, seg_ext)
                break
            if (not dn) and float(c[t]) > seg_ext:
                trigger = (t, sh, seg_ext)
                break
            t += 1
        if trigger is not None:
            break
        # 本摆动段未破：继续看下一摆动（段最低以 ti..新 sh 重算）
    if trigger is None:
        rec = make_rec(coin, box, "V2-C", ev, dn, ti, float(c[ti]),
                       float(c[ti]), "no_trigger", None, None, bars,
                       {"order_entry_px": None})
        rec["entry_close_ms"] = bars[ti]["ts"] + TF15
        rec["risk"] = None
        return rec
    t, sh, seg_ext = trigger
    entry_px = seg_ext
    stop = swing_val(sh) + 0.1 * float(atr[t]) if dn \
        else swing_val(sh) - 0.1 * float(atr[t])
    risk = (stop - entry_px) if dn else (entry_px - stop)
    extra = {"swing_idx": int(sh), "swing_val": swing_val(sh),
             "seg_ext": seg_ext}
    if risk <= 0:
        return make_rec(coin, box, "V2-C", ev, dn, t, entry_px, stop,
                        "invalid_risk", None, None, bars, extra)
    # 成交根开盘越止损 -> no_fill
    if (dn and float(o[t]) >= stop) or ((not dn) and float(o[t]) <= stop):
        return make_rec(coin, box, "V2-C", ev, dn, t, entry_px, stop,
                        "no_fill_gap_stop", None, None, bars, extra)
    target = entry_px - 2 * risk if dn else entry_px + 2 * risk
    outcome, gross, xi = settle_holding(
        bars, A, dn, t, entry_px, stop, target, exit_i, t + 96, same_bar=True)
    if outcome is None:
        return make_rec(coin, box, "V2-C", ev, dn, t, entry_px, stop,
                        "open_at_data_end", None, None, bars, extra)
    return make_rec(coin, box, "V2-C", ev, dn, t, entry_px, stop,
                    outcome, gross, xi, bars, extra)


def trade_v2d(bars, A, ev, coin, box):
    ti = ev["trend_i"]
    if ti is None:
        return None
    dn = ev["dir"] == "DN"
    h, l, c, atr = A["h"], A["l"], A["c"], A["atr"]
    n = len(bars)
    exit_i = trend_exit_idx(ev)
    search_last = min(ti + 96, ev["end_i"], n - 1)
    rng = h - l
    # 收缩段：[s..s+3], s>=ti, 段末<=search_last
    segs = []  # (end_idx, seg_lo, seg_hi)
    s = ti
    while s + 3 <= search_last:
        end = s + 3
        if not np.isnan(atr[end]) and float(rng[s:end + 1].mean()) < 0.6 * float(atr[end]):
            segs.append((end, float(l[s:end + 1].min()), float(h[s:end + 1].max()), s))
        s += 1
    trigger = None
    for t in range(ti + 1, search_last + 1):
        cand = [sg for sg in segs if sg[0] <= t - 1]
        if not cand:
            continue
        end, seg_lo, seg_hi, s0 = cand[-1]  # 最近已完成收缩段
        if dn and float(c[t]) < seg_lo:
            trigger = (t, s0, end, seg_lo, seg_hi); break
        if (not dn) and float(c[t]) > seg_hi:
            trigger = (t, s0, end, seg_lo, seg_hi); break
    if trigger is None:
        rec = make_rec(coin, box, "V2-D", ev, dn, ti, float(c[ti]),
                       float(c[ti]), "no_trigger", None, None, bars)
        rec["entry_close_ms"] = bars[ti]["ts"] + TF15
        rec["risk"] = None
        return rec
    t, s0, end, seg_lo, seg_hi = trigger
    entry = float(c[t])
    stop = seg_hi + 0.1 * float(atr[t]) if dn else seg_lo - 0.1 * float(atr[t])
    risk = (stop - entry) if dn else (entry - stop)
    extra = {"seg_start_idx": int(s0), "seg_end_idx": int(end),
             "seg_lo": seg_lo, "seg_hi": seg_hi}
    if risk <= 0:
        return make_rec(coin, box, "V2-D", ev, dn, t, entry, stop,
                        "invalid_risk", None, None, bars, extra)
    target = entry - 2 * risk if dn else entry + 2 * risk
    outcome, gross, xi = settle_holding(
        bars, A, dn, t, entry, stop, target, exit_i, t + 96)
    if outcome is None:
        return make_rec(coin, box, "V2-D", ev, dn, t, entry, stop,
                        "open_at_data_end", None, None, bars, extra)
    return make_rec(coin, box, "V2-D", ev, dn, t, entry, stop,
                    outcome, gross, xi, bars, extra)


TRADE_FN = {"V1": trade_v1, "V2-A": trade_v2a, "V2-B": trade_v2b,
            "V2-C": trade_v2c, "V2-D": trade_v2d}


def eligible_ms(construct, ev, bars):
    """合格事件归属时点（宇宙与样本过滤用）。"""
    if construct == "V2-A":
        idx = ev["retest_first_i"]
    else:
        idx = ev["trend_i"]
    if idx is None:
        return None
    return bars[idx]["ts"] + TF15


# ---------------- 统计 ----------------

def boot_ci(per_event, rng):
    k = len(per_event)
    if k == 0:
        return {"n_clusters": 0, "sum_ci95": None, "mean_ci95": None}
    sums = np.array([x[0] for x in per_event], dtype=float)
    ns = np.array([x[1] for x in per_event], dtype=float)
    bs, bm = [], []
    done = 0
    while done < BOOT_B:
        m = min(500, BOOT_B - done)
        idx = rng.integers(0, k, size=(m, k))
        s = sums[idx].sum(axis=1); nn = ns[idx].sum(axis=1)
        bs.append(s); bm.append(s / np.maximum(nn, 1))
        done += m
    bs = np.concatenate(bs); bm = np.concatenate(bm)
    return {"n_clusters": k,
            "sum_ci95": [float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))],
            "mean_ci95": [float(np.percentile(bm, 2.5)), float(np.percentile(bm, 97.5))]}


def summarize(filled, universe_ids, rng):
    rs = [t["net_b"] for t in filled]
    n = len(rs)
    if n == 0:
        return {"n": 0, "sum": 0.0, "mean": None, "win_rate": None,
                "avg_win": None, "avg_loss": None,
                "bootstrap": boot_ci([(0.0, 0)] * len(universe_ids), rng)
                if universe_ids else {"n_clusters": 0, "sum_ci95": None, "mean_ci95": None}}
    wins = [r for r in rs if r > 0]; losses = [r for r in rs if r <= 0]
    agg = {eid: [0.0, 0] for eid in universe_ids}
    for t in filled:
        a = agg.setdefault(t["sm_event_id"], [0.0, 0])
        a[0] += t["net_b"]; a[1] += 1
    per_event = [(v[0], v[1]) for v in agg.values()]
    return {"n": n, "sum": float(sum(rs)), "mean": float(np.mean(rs)),
            "win_rate": len(wins) / n,
            "avg_win": float(np.mean(wins)) if wins else None,
            "avg_loss": float(np.mean(losses)) if losses else None,
            "bootstrap": boot_ci(per_event, rng)}


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    rng = np.random.default_rng(BOOT_SEED)
    coin_data, data_qa = {}, {}
    for coin in ("BTC", "ETH"):
        v5 = L.load_csv(os.path.join(DATA_DIR, f"{coin}-USDT-SWAP_15m_v5_201912_202303.csv"))
        v6 = L.load_csv(os.path.join(DATA_DIR, f"{coin}-USDT-SWAP_15m_v6_202304_202611.csv"))
        try:
            dec, fetch_qa = L.fetch_dec(coin)
        except Exception as e:  # noqa: BLE001
            FAILURES.append({"stage": f"fetch_dec:{coin}", "error": repr(e)})
            raise
        # 收盘上限 cap（10:00Z 前最新已收盘根；运行时刻更早时 cap 不生效）
        dec_capped = [b for b in dec if b["ts"] + TF15 <= CAP_MS]
        fetch_qa["cap_utc"] = iso(CAP_MS)
        fetch_qa["dropped_after_cap"] = len(dec) - len(dec_capped)
        bars, qa = L.merge_bars(v5, v6, dec_capped)
        qa.update(fetch_qa)
        data_qa[coin] = qa
        print(f"{coin}: bars={qa['n_bars']} {qa['first']}..{qa['last_close']} "
              f"gaps={qa['gap_count']} mm={qa['overlap_mismatch']}")
        A = L.prep_arrays(bars)
        sm = {}
        for box in ("roll40", "tr48"):
            states, events, evid, traces = L.run_sm(bars, A, box)
            sm[box] = {"states": states, "events": events, "ev_id_of_bar": evid}
            print(f"  {box}: events={len(events)}")
        coin_data[coin] = {"bars": bars, "A": A, "sm": sm}
    END_MS = max(cd["bars"][-1]["ts"] + TF15 for cd in coin_data.values())
    print(f"END={iso(END_MS)}")

    # ---- QA：复现 lag_sm_a V1 tr48 orig_pooled net_doubao ----
    qa_rep = {}
    try:
        ref = json.load(open(os.path.join(LAG_DIR, "lag_sm_a_results.json")))
        ref_sum = ref["tr48"]["takeover"]["orig_pooled"]["net_doubao"]["net_sum"]
        ref_n = ref["tr48"]["takeover"]["orig_pooled"]["net_doubao"]["n_filled"]
        ref_end = ref["meta"]["data_end_utc"]
        tk = []
        for coin in ("BTC", "ETH"):
            cd = coin_data[coin]
            for ev in cd["sm"]["tr48"]["events"]:
                if ev["trend_i"] is not None and \
                        cd["bars"][ev["trend_i"]]["ts"] + TF15 >= L.EXT_START:
                    t = L.settle_takeover(cd["bars"], cd["A"], ev, coin, "tr48")
                    if t:
                        tk.append(t)
        sub = [t for t in tk if t["trend_close_ms"] >= L.AN_START
               and t["r_gross"] is not None]
        rep_sum = float(sum(t["net_doubao"] for t in sub))
        qa_rep = {"ref_net_sum_doubao_tr48_orig": ref_sum, "ref_n": ref_n,
                  "ref_data_end_utc": ref_end,
                  "replicated_net_sum": rep_sum, "replicated_n": len(sub),
                  "diff_sum": rep_sum - ref_sum,
                  "note": "本轮数据末端晚于 lag_sm_a（其末端见 ref_data_end_utc），"
                          "orig_pooled 含新增尾部事件，差值应仅来自尾部新增；"
                          "另以 ref 末端截断复算见 replicated_truncated"}
        # 截断到 ref 末端复算（trend_close <= ref_end）
        ref_end_ms = int(datetime.strptime(ref_end, "%Y-%m-%dT%H:%M:%SZ")
                         .replace(tzinfo=timezone.utc).timestamp() * 1000)
        sub2 = [t for t in sub if t["trend_close_ms"] <= ref_end_ms]
        qa_rep["replicated_truncated_net_sum"] = float(sum(t["net_doubao"] for t in sub2))
        qa_rep["replicated_truncated_n"] = len(sub2)
        qa_rep["truncated_diff_sum"] = qa_rep["replicated_truncated_net_sum"] - ref_sum
    except Exception as e:  # noqa: BLE001
        FAILURES.append({"stage": "qa_replication", "error": repr(e)})
        qa_rep = {"error": repr(e)}
    print(f"QA replication: {qa_rep}")

    # ---- 构造回测 ----
    results = {}
    all_trades = {}  # (box, construct) -> list rec（样本内，含 no_fill/no_trigger/open）
    for box in BOXES:
        results[box] = {}
        for construct in CONSTRUCTS:
            fn = TRADE_FN[construct]
            recs = []
            universe = []  # (event_id, eligible_ms)
            for coin in ("BTC", "ETH"):
                cd = coin_data[coin]
                bars, A = cd["bars"], cd["A"]
                for ev in cd["sm"][box]["events"]:
                    ems = eligible_ms(construct, ev, bars)
                    if ems is None or ems < SAMPLE_START:
                        continue
                    eid = f"{coin}-{box}-SM{ev['seq']:05d}"
                    universe.append((eid, ems))
                    try:
                        rec = fn(bars, A, ev, coin, box)
                    except Exception as e:  # noqa: BLE001
                        FAILURES.append({"stage": f"trade:{box}:{construct}:{eid}",
                                         "error": repr(e)})
                        continue
                    if rec is None:
                        FAILURES.append({"stage": f"trade_none:{box}:{construct}:{eid}",
                                         "error": "fn returned None for eligible event"})
                        continue
                    recs.append(rec)
            all_trades[(box, construct)] = recs
            filled_all = [r for r in recs if r["net_b"] is not None]
            funnel = {
                "n_eligible_events": len(universe),
                "n_filled": len(filled_all),
                "outcome_mix_all": dict(Counter(r["outcome"] for r in recs)),
                "outcome_mix_filled": dict(Counter(r["outcome"] for r in filled_all)),
                "n_no_fill": sum(1 for r in recs if r["outcome"].startswith("no_fill")),
                "n_no_trigger": sum(1 for r in recs if r["outcome"] == "no_trigger"),
                "n_open_at_data_end": sum(1 for r in recs if r["outcome"] == "open_at_data_end"),
                "n_invalid_risk": sum(1 for r in recs if r["outcome"] == "invalid_risk"),
            }
            if construct == "V2-A":
                funnel["filled_by_event_trend_confirmed"] = {
                    "confirmed": sum(1 for r in filled_all if r.get("event_trend_confirmed")),
                    "not_confirmed": sum(1 for r in filled_all if not r.get("event_trend_confirmed")),
                }
                funnel["filled_sum_by_event_trend_confirmed"] = {
                    "confirmed": float(sum(r["net_b"] for r in filled_all if r.get("event_trend_confirmed"))),
                    "not_confirmed": float(sum(r["net_b"] for r in filled_all if not r.get("event_trend_confirmed"))),
                }
            scopes = {}
            def scope_filled(pred):
                return [r for r in filled_all if pred(r["entry_close_ms"])]
            def scope_universe(pred):
                return sorted(eid for eid, ems in universe if pred(ems))
            scope_defs = [
                ("full", lambda ms: True),
                ("y2023", lambda ms: year_of(ms) == 2023),
                ("y2024", lambda ms: year_of(ms) == 2024),
                ("y2025", lambda ms: year_of(ms) == 2025),
                ("y2026", lambda ms: year_of(ms) == 2026),
                ("w365", lambda ms: ms > END_MS - 365 * 86400000),
                ("oos60", lambda ms: ms > END_MS - 60 * 86400000),
            ]
            for name, pred in scope_defs:
                scopes[name] = summarize(scope_filled(pred), scope_universe(pred), rng)
            w = scopes["w365"]; o60 = scopes["oos60"]
            s2 = {
                "w365_window": f"entry_close > {iso(END_MS - 365 * 86400000)}",
                "oos60_window": f"entry_close > {iso(END_MS - 60 * 86400000)}",
                "item1_w365_n_ge_30": bool(w["n"] >= 30),
                "item1_w365_n": w["n"],
                "item2_w365_mean_ci_lower_gt_0": bool(
                    w["bootstrap"]["mean_ci95"] and w["bootstrap"]["mean_ci95"][0] > 0),
                "item2_w365_mean_ci95": w["bootstrap"]["mean_ci95"],
                "item3_oos60_mean_gt_0": bool(o60["mean"] is not None and o60["mean"] > 0),
                "item3_oos60_mean": o60["mean"],
                "item3_oos60_n": o60["n"],
            }
            s2["pass_all"] = bool(s2["item1_w365_n_ge_30"]
                                  and s2["item2_w365_mean_ci_lower_gt_0"]
                                  and s2["item3_oos60_mean_gt_0"])
            by_coin = {}
            for coin in ("BTC", "ETH"):
                cf = [r for r in filled_all if r["coin"] == coin]
                by_coin[coin] = {"n": len(cf),
                                 "sum": float(sum(r["net_b"] for r in cf)),
                                 "mean": float(np.mean([r["net_b"] for r in cf])) if cf else None}
            results[box][construct] = {"funnel": funnel, "scopes": scopes,
                                       "s2": s2, "by_coin_full": by_coin}
            print(f"{box} {construct}: n={scopes['full']['n']} "
                  f"sum={scopes['full']['sum']:.2f} mean={scopes['full']['mean']} "
                  f"S2={s2['pass_all']} (n365={w['n']}, ci={w['bootstrap']['mean_ci95']}, "
                  f"oos60mean={o60['mean']})")

    # ---- Case 2026-12-03 -> END ----
    case = {"window_start_utc": iso(CASE_START), "window_end_utc": iso(END_MS),
            "events": {}, "trades": {}}
    for box in BOXES:
        case["events"][box] = {}
        case["trades"][box] = {}
        for coin in ("BTC", "ETH"):
            cd = coin_data[coin]
            bars = cd["bars"]
            evs = []
            for ev in cd["sm"][box]["events"]:
                i0c = bars[ev["i0"]]["ts"] + TF15
                endc = bars[ev["end_i"]]["ts"] + TF15
                if endc < CASE_START or i0c > END_MS:
                    continue
                evs.append({
                    "sm_event_id": f"{coin}-{box}-SM{ev['seq']:05d}",
                    "dir": ev["dir"],
                    "bo_close_utc": iso(i0c),
                    "bo_open_utc": iso(bars[ev["i0"]]["ts"]),
                    "edge": ev["edge"], "other_edge": ev["other"],
                    "atr0": ev["atr0"],
                    "retest_first_close_utc": iso(bars[ev["retest_first_i"]]["ts"] + TF15)
                    if ev["retest_first_i"] is not None else None,
                    "trend_close_utc": iso(bars[ev["trend_i"]]["ts"] + TF15)
                    if ev["trend_i"] is not None else None,
                    "trend_open_utc": iso(bars[ev["trend_i"]]["ts"])
                    if ev["trend_i"] is not None else None,
                    "event_end_close_utc": iso(endc),
                    "exit_close_utc": iso(bars[ev["exit_i"]]["ts"] + TF15)
                    if ev.get("exit_i") is not None else None,
                    "outcome": ev["outcome"], "exit_reason": ev["exit_reason"],
                    "active_at_window_start": bool(i0c < CASE_START <= endc),
                })
            case["events"][box][coin] = evs
        for construct in CONSTRUCTS:
            recs = all_trades[(box, construct)]
            lst = []
            for r in recs:
                if CASE_START <= r["entry_close_ms"] <= END_MS:
                    lst.append({
                        "sm_event_id": r["sm_event_id"], "coin": r["coin"],
                        "dir": r["dir"],
                        "entry_close_utc": iso(r["entry_close_ms"]),
                        "entry": r["entry"], "stop": r["stop"],
                        "target": r["target"], "risk": r["risk"],
                        "outcome": r["outcome"],
                        "exit_close_utc": iso(r["exit_close_ms"]) if r["exit_close_ms"] else None,
                        "r_gross": r["r_gross"], "net_b": r["net_b"],
                        "hold_hours": r["hold_hours"],
                        "event_outcome": r["event_outcome"],
                    })
            filled_case = [x for x in lst if x["net_b"] is not None]
            case["trades"][box][construct] = {
                "n_records": len(lst), "n_filled": len(filled_case),
                "sum_net_b": float(sum(x["net_b"] for x in filled_case)),
                "trades": lst}
            print(f"case {box} {construct}: filled={len(filled_case)} "
                  f"sum={case['trades'][box][construct]['sum_net_b']:.3f}")

    out = {
        "meta": {
            "task": "PA 独立版接管腿 v2 四构造回测（双箱体、成本 B、S2、12-03/04/05 case）",
            "generated_utc": iso(int(datetime.now(timezone.utc).timestamp() * 1000)),
            "data_end_utc": iso(END_MS),
            "sample_start_utc": iso(SAMPLE_START),
            "cap_utc": iso(CAP_MS),
            "params": {
                "cost_b": "cost_R=(0.0011248+0.0001*hold_h/8)*entry/risk",
                "bootstrap_B": BOOT_B, "bootstrap_seed": BOOT_SEED,
                "bootstrap_cluster": "SM事件（构造合格事件宇宙，含零成交）",
                "rng_order": "box tr48->roll40; construct V1,V2-A,V2-B,V2-C,V2-D; "
                             "scope full,y2023,y2024,y2025,y2026,w365,oos60",
                "double_touch": "开盘越界先成交；根内双触止损优先；触及 >=/<=",
                "w365": "entry_close > END-365d", "oos60": "entry_close > END-60d",
            },
            "data_qa": data_qa,
        },
        "variant_count": 9,
        "variant_breakdown": "4 构造 x2 箱体=8 + V1 对照重算 1 = 9 项",
        "qa_replication_lag_sm_a": qa_rep,
        "results": results,
        "case_20261203": case,
        "failures": FAILURES + L.FAILURES,
    }
    with open(os.path.join(OUT_DIR, "takeover_v2_results.json"), "w") as f:
        json.dump(L.round_floats(out), f, ensure_ascii=False, indent=1)

    # ---- CSV ----
    for (box, construct), recs in sorted(all_trades.items()):
        path = os.path.join(OUT_DIR, f"trades_{box}_{construct}.csv")
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["construct", "box", "sm_event_id", "coin", "dir",
                        "event_outcome", "entry_close_utc", "entry", "stop",
                        "target", "risk", "outcome", "exit_close_utc",
                        "r_gross", "net_b", "hold_hours", "year"])
            for r in recs:
                w.writerow([construct, box, r["sm_event_id"], r["coin"], r["dir"],
                            r["event_outcome"], iso(r["entry_close_ms"]),
                            r["entry"], r["stop"], r["target"], r["risk"],
                            r["outcome"],
                            iso(r["exit_close_ms"]) if r["exit_close_ms"] else "",
                            r["r_gross"], r["net_b"], r["hold_hours"], r["year"]])
    with open(os.path.join(OUT_DIR, "case_events.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["box", "coin", "sm_event_id", "dir", "bo_close_utc",
                    "bo_open_utc", "edge", "other_edge", "atr0",
                    "retest_first_close_utc", "trend_close_utc", "trend_open_utc",
                    "event_end_close_utc", "exit_close_utc", "outcome",
                    "exit_reason", "active_at_window_start"])
        for box in BOXES:
            for coin in ("BTC", "ETH"):
                for e in case["events"][box][coin]:
                    w.writerow([box, coin, e["sm_event_id"], e["dir"],
                                e["bo_close_utc"], e["bo_open_utc"], e["edge"],
                                e["other_edge"], round(e["atr0"], 4),
                                e["retest_first_close_utc"], e["trend_close_utc"],
                                e["trend_open_utc"], e["event_end_close_utc"],
                                e["exit_close_utc"], e["outcome"],
                                e["exit_reason"], e["active_at_window_start"]])
    with open(os.path.join(OUT_DIR, "case_trades.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["box", "construct", "sm_event_id", "coin", "dir",
                    "entry_close_utc", "entry", "stop", "target", "risk",
                    "outcome", "exit_close_utc", "r_gross", "net_b", "hold_hours"])
        for box in BOXES:
            for construct in CONSTRUCTS:
                for x in case["trades"][box][construct]["trades"]:
                    w.writerow([box, construct, x["sm_event_id"], x["coin"],
                                x["dir"], x["entry_close_utc"], x["entry"],
                                x["stop"], x["target"], x["risk"], x["outcome"],
                                x["exit_close_utc"], x["r_gross"], x["net_b"],
                                x["hold_hours"]])
    print("DONE")


if __name__ == "__main__":
    main()
