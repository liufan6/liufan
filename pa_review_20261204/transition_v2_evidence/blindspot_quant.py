# -*- coding: utf-8 -*-
"""
PA 转换衔接盲点补遗量化（6 项）——供交付包「盲点补遗」节使用
================================================================
口径（与 takeover_v2 / lag_sm_a 一致）：
- OKX 15m BTC/ETH，tr48 箱体为主，状态机 k=0.10、v=1.5（lag_sm_a.run_sm 复用）。
- 成本 B：cost_R=(0.0011248+0.0001*hold_h/8)*entry/risk。
- 样本：事件/入场 close >= 2023-01-01（个别复算核对用 orig 口径 >=2023-04-01 并显名）。
- Bootstrap：按 SM 事件聚类 B=5000，种子 20261206（本脚本单 rng 流，处理序见各节）。
- 变体登记：本轮新增 E1/E2/E3 出场变体 +3（V2-C 基线为既有构造，不重复计数）；
  其余五项为测量口径，非搜索变体。

六项：
1 领先预备态 P1/P2（转化率/领先根数/假预备率）
2 多周期不共振选边权重（1D/4H 门状态分桶 + LC 门否决代价复算）
3 转换段成本面（跳空/振幅/止损穿越 overshoot + 成本放大敏感性）
4 误切代价不对称（whipsaw 均值复算 + A/V1 配对迟到代价 + 代价比）
5 V2-C 出场变体 E1/E2/E3 回测（TR48，口径 B）
6 引擎切换防抖动（驻留分布/再触发比例/最小驻留过滤影响）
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
OUT_DIR = os.path.expanduser(
    "~/workspace/goals/goal-4/hidden_files/pa_takeover_v2_20261205")
sys.path.insert(0, LAG_DIR)
sys.path.insert(0, OUT_DIR)
import lag_sm_a as L  # noqa: E402
import takeover_v2 as T  # noqa: E402

TF15 = L.TF15
SAMPLE_START = L._ms(2023, 1, 1)
ORIG_START = L.AN_START  # 2023-04-01
CAP_MS = L._ms(2026, 12, 5) + 10 * 3600 * 1000
BOOT_SEED = 20261206
FAILURES = []


def iso(ms):
    return L.iso(ms)


def pct(vals, q):
    v = [x for x in vals if x is not None]
    return float(np.percentile(np.array(v, dtype=float), q)) if v else None


def dist(vals):
    v = [float(x) for x in vals if x is not None]
    if not v:
        return {"n": 0, "mean": None, "median": None, "p10": None,
                "p25": None, "p75": None, "p90": None, "p99": None,
                "min": None, "max": None}
    a = np.array(v)
    return {"n": len(v), "mean": float(a.mean()),
            "median": float(np.percentile(a, 50)),
            "p10": float(np.percentile(a, 10)),
            "p25": float(np.percentile(a, 25)),
            "p75": float(np.percentile(a, 75)),
            "p90": float(np.percentile(a, 90)),
            "p99": float(np.percentile(a, 99)),
            "min": float(a.min()), "max": float(a.max())}


def three(rs):
    rs = [float(r) for r in rs]
    n = len(rs)
    if n == 0:
        return {"n": 0, "sum": 0.0, "mean": None, "win_rate": None,
                "avg_win": None, "avg_loss": None, "median": None}
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    return {"n": n, "sum": float(sum(rs)), "mean": float(np.mean(rs)),
            "win_rate": len(wins) / n,
            "avg_win": float(np.mean(wins)) if wins else None,
            "avg_loss": float(np.mean(losses)) if losses else None,
            "median": float(np.median(rs))}


def boot_mean_ci(vals, rng, B=5000):
    v = np.array([float(x) for x in vals], dtype=float)
    if len(v) == 0:
        return None
    idx = rng.integers(0, len(v), size=(B, len(v)))
    means = v[idx].mean(axis=1)
    return [float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))]


def load_5m(coin):
    bars = []
    for suf in ("5m_v5_201912_202303", "5m_v6_202304_202611"):
        bars += L.load_csv(os.path.join(L.DATA_DIR, f"{coin}-USDT-SWAP_{suf}.csv"))
    bars.sort(key=lambda b: b["ts"])
    return bars


def load_all():
    coin_data, data_qa = {}, {}
    for coin in ("BTC", "ETH"):
        v5 = L.load_csv(os.path.join(L.DATA_DIR, f"{coin}-USDT-SWAP_15m_v5_201912_202303.csv"))
        v6 = L.load_csv(os.path.join(L.DATA_DIR, f"{coin}-USDT-SWAP_15m_v6_202304_202611.csv"))
        try:
            dec, fetch_qa = L.fetch_dec(coin)
            src = "fetch_dec(OKX live, same as takeover_v2)"
        except Exception as e:  # noqa: BLE001
            FAILURES.append({"stage": f"fetch_dec:{coin}", "error": repr(e),
                             "fallback": "dec_fetch_15m.json"})
            dec = json.load(open(os.path.join(LAG_DIR, "dec_fetch_15m.json")))[coin]
            fetch_qa = {"fallback": "dec_fetch_15m.json"}
            src = "dec_fetch_15m.json fallback"
        dec_capped = [b for b in dec if b["ts"] + TF15 <= CAP_MS]
        fetch_qa["cap_utc"] = iso(CAP_MS)
        fetch_qa["dropped_after_cap"] = len(dec) - len(dec_capped)
        fetch_qa["dec_source"] = src
        bars, qa = L.merge_bars(v5, v6, dec_capped)
        qa.update(fetch_qa)
        data_qa[coin] = qa
        print(f"{coin}: bars={qa['n_bars']} {qa['first']}..{qa['last_close']} "
              f"gaps={qa['gap_count']} mm={qa['overlap_mismatch']}")
        A = L.prep_arrays(bars)
        states, events, evid, _ = L.run_sm(bars, A, "tr48")
        print(f"  tr48: events={len(events)}")
        d1 = L.aggregate(bars, 86400000)
        h4 = L.aggregate(bars, 14400000)
        t1d, t4h, block_long, block_short = L.trend_sequences(bars, d1, h4)
        bars5 = load_5m(coin)
        coin_data[coin] = {"bars": bars, "A": A, "states": states,
                           "events": events, "ev_id_of_bar": evid,
                           "t1d": t1d, "t4h": t4h,
                           "block_long": block_long, "block_short": block_short,
                           "bars5": bars5}
        print(f"  5m bars={len(bars5)} last_close={iso(bars5[-1]['ts'] + 300000)}")
    END_MS = max(cd["bars"][-1]["ts"] + TF15 for cd in coin_data.values())
    print(f"END={iso(END_MS)}")
    return coin_data, data_qa, END_MS


def ev_id(coin, ev):
    return f"{coin}-tr48-SM{ev['seq']:05d}"


def build_trades(coin_data):
    """V1 / V2-A / V2-C 逐笔（样本内），与 takeover_v2 同函数同口径。"""
    out = {"V1": [], "V2-A": [], "V2-C": []}
    ev_by_id = {}
    for coin in ("BTC", "ETH"):
        cd = coin_data[coin]
        bars, A = cd["bars"], cd["A"]
        for ev in cd["events"]:
            ev_by_id[ev_id(coin, ev)] = (coin, ev)
            for construct, fn in (("V1", T.trade_v1), ("V2-A", T.trade_v2a),
                                  ("V2-C", T.trade_v2c)):
                ems = T.eligible_ms(construct, ev, bars)
                if ems is None or ems < SAMPLE_START:
                    continue
                try:
                    rec = fn(bars, A, ev, coin, "tr48")
                except Exception as e:  # noqa: BLE001
                    FAILURES.append({"stage": f"trade:{construct}:{ev_id(coin, ev)}",
                                     "error": repr(e)})
                    continue
                if rec is None:
                    FAILURES.append({"stage": f"trade_none:{construct}:{ev_id(coin, ev)}",
                                     "error": "fn returned None"})
                    continue
                out[construct].append(rec)
    return out, ev_by_id


def trend_universe(coin_data):
    """TREND 事件宇宙（确认 close>=样本起）：[(event_id, trend_close_ms)]"""
    uni = []
    for coin in ("BTC", "ETH"):
        cd = coin_data[coin]
        for ev in cd["events"]:
            if ev["trend_i"] is not None:
                ms = cd["bars"][ev["trend_i"]]["ts"] + TF15
                if ms >= SAMPLE_START:
                    uni.append((ev_id(coin, ev), ms))
    return uni


def scope_summarize(filled, universe, END_MS, rng):
    """与 takeover_v2 相同 scope 口径：filled 按 entry_close、宇宙按合格时点。"""
    defs = [("full", lambda ms: True),
            ("w365", lambda ms: ms > END_MS - 365 * 86400000),
            ("oos60", lambda ms: ms > END_MS - 60 * 86400000)]
    scopes = {}
    for name, pred in defs:
        f = [r for r in filled if pred(r["entry_close_ms"])]
        u = sorted(eid for eid, ms in universe if pred(ms))
        scopes[name] = T.summarize(f, u, rng)
    return scopes


# ================= 项 1：领先预备态 =================

def prep_episodes_coin(coin, cd):
    bars, A = cd["bars"], cd["A"]
    c, atr = A["c"], A["atr"]
    elo, ehi, valid = A["tlo"], A["thi"], A["tvalid"]
    ev_by_i0 = {ev["i0"]: ev for ev in cd["events"]}
    eps = []
    active = None
    n = len(bars)
    for i in range(n):
        if active is not None:
            ev = ev_by_i0.get(i)
            if ev is not None:
                if ev["dir"] == active["dir"]:
                    active.update({"outcome": "converted_breakout",
                                   "res_i": i, "lead_bars": i - active["prep_i"],
                                   "ev_seq": ev["seq"],
                                   "trend_i": ev["trend_i"]})
                else:
                    active.update({"outcome": "false_opposite_breakout",
                                   "res_i": i, "ev_seq": ev["seq"]})
                eps.append(active); active = None
                continue
            inside = c[i] >= active["edge"] if active["dir"] == "DN" else c[i] <= active["edge"]
            if inside:
                active.update({"outcome": "false_reclaim", "res_i": i})
                eps.append(active); active = None
                continue
            if i - active["prep_i"] >= 40:
                active.update({"outcome": "expire40", "res_i": i})
                eps.append(active); active = None
                continue
            continue
        # 无活跃预备：RANGE 根（或事件 i0 根）可触发 P1
        if valid[i] and not np.isnan(atr[i]):
            ev = ev_by_i0.get(i)
            if ev is None and cd["ev_id_of_bar"][i] is not None:
                continue  # 事件内部根（理论上不应在无活跃预备时出现）
            dn = c[i] < elo[i]
            up = c[i] > ehi[i]
            if dn or up:
                active = {"coin": coin, "dir": "DN" if dn else "UP",
                          "prep_i": i,
                          "prep_close_ms": bars[i]["ts"] + TF15,
                          "edge": float(elo[i]) if dn else float(ehi[i]),
                          "atr_prep": float(atr[i])}
                if ev is not None:
                    if ev["dir"] == active["dir"]:
                        active.update({"outcome": "converted_breakout",
                                       "res_i": i, "lead_bars": 0,
                                       "ev_seq": ev["seq"],
                                       "trend_i": ev["trend_i"]})
                    else:
                        active.update({"outcome": "false_opposite_breakout",
                                       "res_i": i, "ev_seq": ev["seq"]})
                    eps.append(active); active = None
    if active is not None:
        active.update({"outcome": "open_at_data_end", "res_i": n - 1})
        eps.append(active)
    return [e for e in eps if e["prep_close_ms"] >= SAMPLE_START]


def prep_stats(eps):
    n = len(eps)
    conv = [e for e in eps if e["outcome"] == "converted_breakout"]
    leads = [e["lead_bars"] for e in conv]
    leads_pos = [x for x in leads if x > 0]
    trend_conv = [e for e in conv if e.get("trend_i") is not None]
    out = {
        "n_prep_episodes": n,
        "outcome_mix": dict(Counter(e["outcome"] for e in eps)),
        "conversion_rate": len(conv) / n if n else None,
        "false_reclaim_rate": sum(1 for e in eps if e["outcome"] == "false_reclaim") / n if n else None,
        "false_opposite_rate": sum(1 for e in eps if e["outcome"] == "false_opposite_breakout") / n if n else None,
        "expire40_rate": sum(1 for e in eps if e["outcome"] == "expire40") / n if n else None,
        "lead_bars_dist": dist(leads),
        "lead_bars_dist_positive_only": dist(leads_pos),
        "lead_zero_share": (sum(1 for x in leads if x == 0) / len(leads)) if leads else None,
        "lead_ge1_share": (sum(1 for x in leads if x >= 1) / len(leads)) if leads else None,
        "lead_ge4_share": (sum(1 for x in leads if x >= 4) / len(leads)) if leads else None,
        "lead_minutes_median": (pct(leads, 50) * 15) if leads else None,
        "lead_minutes_p90": (pct(leads, 90) * 15) if leads else None,
        "lead_minutes_mean": (float(np.mean(leads)) * 15) if leads else None,
        "converted_to_trend_rate": (len(trend_conv) / len(conv)) if conv else None,
        "nontrivial_episodes": {
            "note": "剔除 lead=0（预备触发根即 BREAKOUT 根、按构造必然转化）后的真正预警子集",
            "n": n - sum(1 for x in leads if x == 0),
            "conversion_rate": (len(leads_pos) / (n - sum(1 for x in leads if x == 0))) if n else None,
            "false_reclaim_rate": (sum(1 for e in eps if e["outcome"] == "false_reclaim")
                                   / (n - sum(1 for x in leads if x == 0))) if n else None},
        "lead_to_trend_bars_dist_exploratory": dist(
            [e["trend_i"] - e["prep_i"] for e in trend_conv]),
        "by_coin": {},
        "by_dir": {},
    }
    for coin in ("BTC", "ETH"):
        sub = [e for e in eps if e["coin"] == coin]
        cv = [e for e in sub if e["outcome"] == "converted_breakout"]
        out["by_coin"][coin] = {
            "n": len(sub), "conversion_rate": len(cv) / len(sub) if sub else None,
            "false_reclaim_rate": sum(1 for e in sub if e["outcome"] == "false_reclaim") / len(sub) if sub else None,
            "lead_median_bars": pct([e["lead_bars"] for e in cv], 50),
            "lead_p90_bars": pct([e["lead_bars"] for e in cv], 90)}
    for d in ("DN", "UP"):
        sub = [e for e in eps if e["dir"] == d]
        cv = [e for e in sub if e["outcome"] == "converted_breakout"]
        out["by_dir"][d] = {
            "n": len(sub), "conversion_rate": len(cv) / len(sub) if sub else None,
            "lead_median_bars": pct([e["lead_bars"] for e in cv], 50)}
    return out


def p2_confirm(coin_data, eps):
    """P2：P1 触发后，两根连续 5m 收盘在冻结箱外才确认。返回带 p2 字段的 episodes。"""
    p2_end_ms = min(cd["bars5"][-1]["ts"] + 300000 for cd in coin_data.values())
    out = []
    for e in eps:
        if e["prep_close_ms"] > p2_end_ms:
            continue
        cd = coin_data[e["coin"]]
        bars5 = cd["bars5"]
        # 5m close 序列（close_ms, c）
        # 二分定位 prep_close 附近：找 close_ms<=prep_close 的最后两根 + 之后序列
        import bisect
        closes5 = cd.get("_closes5")
        if closes5 is None:
            closes5 = [b["ts"] + 300000 for b in bars5]
            cd["_closes5"] = closes5
            cd["_c5"] = [b["c"] for b in bars5]
        c5 = cd["_c5"]
        res_close_ms = cd["bars"][e["res_i"]]["ts"] + TF15
        edge, dn = e["edge"], e["dir"] == "DN"

        def outside(px):
            return px < edge if dn else px > edge

        k = bisect.bisect_right(closes5, e["prep_close_ms"]) - 1  # prep 时刻最近 5m 收盘
        confirm_ms = None
        if k >= 1 and outside(c5[k]) and outside(c5[k - 1]):
            confirm_ms = e["prep_close_ms"]
        else:
            run = 1 if (k >= 0 and outside(c5[k])) else 0
            j = k + 1
            while j < len(closes5) and closes5[j] <= min(res_close_ms, p2_end_ms):
                if outside(c5[j]):
                    run += 1
                    if run >= 2:
                        confirm_ms = closes5[j]
                        break
                else:
                    run = 0
                j += 1
        ee = dict(e)
        ee["p2_confirmed"] = confirm_ms is not None
        ee["p2_confirm_ms"] = confirm_ms
        ee["p2_delay_min"] = (confirm_ms - e["prep_close_ms"]) / 60000.0 if confirm_ms else None
        if confirm_ms is not None and e["outcome"] == "converted_breakout":
            ee["p2_lead_min"] = (res_close_ms - confirm_ms) / 60000.0
        else:
            ee["p2_lead_min"] = None
        out.append(ee)
    return out, p2_end_ms


def item1(coin_data):
    eps = []
    for coin in ("BTC", "ETH"):
        eps += prep_episodes_coin(coin, coin_data[coin])
    p1 = prep_stats(eps)
    eps2, p2_end_ms = p2_confirm(coin_data, eps)
    p1_trunc = prep_stats(eps2)
    trig = [e for e in eps2 if e["p2_confirmed"]]
    conv2 = [e for e in trig if e["outcome"] == "converted_breakout"]
    p2 = {
        "sample_end_utc": iso(p2_end_ms),
        "sample_note": "5m 数据止于 2026-11-09（末根 5m 收盘见 sample_end_utc），P2 样本截到该日；转化判定仍用 15m FSM 全程事件结果",
        "n_p1_episodes_in_window": len(eps2),
        "n_p2_triggered": len(trig),
        "p2_trigger_rate_of_p1": len(trig) / len(eps2) if eps2 else None,
        "outcome_mix_triggered": dict(Counter(e["outcome"] for e in trig)),
        "conversion_rate": len(conv2) / len(trig) if trig else None,
        "false_reclaim_rate": sum(1 for e in trig if e["outcome"] == "false_reclaim") / len(trig) if trig else None,
        "confirm_delay_min_dist": dist([e["p2_delay_min"] for e in trig]),
        "lead_min_dist": dist([e["p2_lead_min"] for e in conv2]),
        "p1_same_window_for_comparison": {
            "conversion_rate": p1_trunc["conversion_rate"],
            "false_reclaim_rate": p1_trunc["false_reclaim_rate"],
            "lead_minutes_median": p1_trunc["lead_minutes_median"],
            "lead_minutes_p90": p1_trunc["lead_minutes_p90"],
            "lead_minutes_mean": p1_trunc["lead_minutes_mean"]},
    }
    return {"definition": {
                "P1": "RANGE 态内 15m 收盘越 tr48 箱体边缘（DN c<tlo / UP c>thi），无量能要求、无 0.10ATR 缓冲；边缘在触发根冻结；预备段以同向 FSM BREAKOUT（转化）/ 收盘回冻结边缘内（假预备）/ 反向 BREAKOUT / 40 根过期四者之一终结；同根触发同根 BREAKOUT 记 lead=0",
                "P2": "P1 触发后，两根连续 5m 收盘在冻结边缘外才确认（触发时刻已满足则延迟 0）；确认须在预备段终结前；样本截到 5m 数据末端",
                "background_4h_lag": "现役式 4H 摆动确认滞后约 12h 为背景值（只引不算）：摆动确认需右侧 3 根 4H ≈12h，与预备态的分钟级领先不在同一量级"},
            "P1_full_sample": p1, "P2": p2,
            "n_episodes_total": len(eps)}


# ================= 项 2：多周期权重 =================

def align_of(state, direction):
    if direction == "DN":
        return "aligned" if state == "down" else ("opposite" if state == "up" else "mixed")
    return "aligned" if state == "up" else ("opposite" if state == "down" else "mixed")


def class3(a1, a4):
    if a1 == "aligned" and a4 == "aligned":
        return "resonance"
    if a1 == "opposite" and a4 == "opposite":
        return "reverse"
    return "nonresonance"


def item2(coin_data, trades, rng):
    # 事件级门状态（i0 时刻 1D/4H 趋势门，trend_sequences as-of）
    ev_rows = []
    for coin in ("BTC", "ETH"):
        cd = coin_data[coin]
        for ev in cd["events"]:
            i0c = cd["bars"][ev["i0"]]["ts"] + TF15
            if i0c < SAMPLE_START:
                continue
            a1 = align_of(cd["t1d"][ev["i0"]], ev["dir"])
            a4 = align_of(cd["t4h"][ev["i0"]], ev["dir"])
            ev_rows.append({"event_id": ev_id(coin, ev), "coin": coin,
                            "dir": ev["dir"], "i0": ev["i0"],
                            "i0_close_ms": i0c, "outcome": ev["outcome"],
                            "trend": ev["trend_i"] is not None,
                            "t1d": cd["t1d"][ev["i0"]], "t4h": cd["t4h"][ev["i0"]],
                            "a1d": a1, "a4h": a4, "class3": class3(a1, a4),
                            "sub": f"{a1}|{a4}"})
    # 几何 fade（复算，成本 B 补算）
    fades = []
    for coin in ("BTC", "ETH"):
        cd = coin_data[coin]
        fl = L.geometric_fades(cd["bars"], cd["A"], cd["events"], coin, "tr48")
        for f in fl:
            if f["r_gross"] is not None and f["entry_close_ms"] >= SAMPLE_START:
                f["net_b"] = f["r_gross"] - (0.0011248 + 0.0001 * f["hold_hours"] / 8.0) * f["entry"] / f["risk"]
                fades.append(f)
    fade_by_ev = {}
    for f in fades:
        fade_by_ev.setdefault(f["sm_event_id"], []).append(f)
    v1_by_ev = {r["sm_event_id"]: r for r in trades["V1"] if r["net_b"] is not None}
    v2c_by_ev = {r["sm_event_id"]: r for r in trades["V2-C"] if r["net_b"] is not None}

    def bucket(rows):
        ids = [r["event_id"] for r in rows]
        fd = [f for eid in ids for f in fade_by_ev.get(eid, [])]
        v1 = [v1_by_ev[eid] for eid in ids if eid in v1_by_ev]
        v2c = [v2c_by_ev[eid] for eid in ids if eid in v2c_by_ev]
        return {"n_events": len(rows),
                "trend_conversion_rate": (sum(1 for r in rows if r["trend"]) / len(rows)) if rows else None,
                "outcome_mix": dict(Counter(r["outcome"] for r in rows)),
                "fade_net_b": three([f["net_b"] for f in fd]),
                "fade_net_doubao": three([f["net_doubao"] for f in fd]),
                "v1_net_b": three([r["net_b"] for r in v1]),
                "v2c_net_b_exploratory": three([r["net_b"] for r in v2c])}

    classes = {}
    for cl in ("resonance", "nonresonance", "reverse"):
        classes[cl] = bucket([r for r in ev_rows if r["class3"] == cl])
    subs = {}
    for sub in sorted({r["sub"] for r in ev_rows}):
        subs[sub] = bucket([r for r in ev_rows if r["sub"] == sub])
    total = len(ev_rows)
    class_share = {cl: (classes[cl]["n_events"] / total if total else None)
                   for cl in classes}

    # LC 门响应复算（compute_lags）：全样本 + orig 口径核对
    lags = []
    for coin in ("BTC", "ETH"):
        cd = coin_data[coin]
        lags += L.compute_lags(coin, cd["bars"], cd["events"],
                               cd["block_long"], cd["block_short"], "tr48")
    lag_ref = json.load(open(os.path.join(LAG_DIR, "lag_sm_a_results.json")))["tr48"]["lag"]["orig_pooled"]

    def lag_summary(recs):
        n = len(recs)
        cen = [r for r in recs if r["lag_cat"] == "censored_event_end"]
        pre = [r for r in recs if r["lag_cat"] == "pre_blocked"]
        l0 = [r for r in recs if r["lag_cat"] == "lag0_new"]
        obs = [r for r in recs if r["lag_cat"] == "observed"]
        return {"n_events": n,
                "censored_event_end_rate": len(cen) / n if n else None,
                "pre_blocked_rate": len(pre) / n if n else None,
                "covered_at_i0_rate": (len(pre) + len(l0)) / n if n else None,
                "observed_pos_rate": len(obs) / n if n else None,
                "lag_bars_wait_excl_pre": dist([r["lag_bars"] for r in l0 + obs]),
                "trend_conversion_by_lag_cat": {
                    cat: {"n": len([r for r in recs if r["lag_cat"] == cat]),
                          "trend_rate": (sum(1 for r in recs if r["lag_cat"] == cat and r["trend_i"] is not None)
                                         / max(1, len([r for r in recs if r["lag_cat"] == cat])))}
                    for cat in ("pre_blocked", "lag0_new", "observed", "censored_event_end")}}

    lag_full = lag_summary([r for r in lags if r["entry_close_ms"] >= SAMPLE_START])
    lag_orig = lag_summary([r for r in lags if r["entry_close_ms"] >= ORIG_START])
    lag_orig_check = {
        "ref_censored_rate": lag_ref["censored_rate"],
        "recomputed_censored_rate": lag_orig["censored_event_end_rate"],
        "ref_pre_blocked_rate": lag_ref["pre_blocked_rate"],
        "recomputed_pre_blocked_rate": lag_orig["pre_blocked_rate"],
        "ref_n_events": lag_ref["n_events"],
        "recomputed_n_events": lag_orig["n_events"],
        "note": "orig 口径=事件 close>=2023-04-01；复算用当前数据（末端晚于 lag_sm_a 约 14.5h），尾部新增事件可致微差"}

    # 滞后窗逆势单复算（几何代理 fade，entry_idx<=win_end）
    win_end_by_ev = {r["sm_event_id"]: r["win_end"] for r in lags}
    coin_idx = {}
    for coin in ("BTC", "ETH"):
        coin_idx[coin] = {b["ts"] + TF15: i for i, b in enumerate(coin_data[coin]["bars"])}
    lw_fades = []
    for f in fades:
        we = win_end_by_ev.get(f["sm_event_id"])
        if we is None:
            continue
        ei = coin_idx[f["coin"]].get(f["entry_close_ms"])
        if ei is not None and ei <= we:
            lw_fades.append(f)
    lagwin_recompute = {
        "geometric_proxy_net_b": three([f["net_b"] for f in lw_fades]),
        "geometric_proxy_net_doubao": three([f["net_doubao"] for f in lw_fades]),
        "note": "几何代理 fade（回踩边缘逆势、目标中线）非 LC 真实单；LC 门控真实单引 lag_sm_a 结果（orig 口径）"}
    lw_ref = json.load(open(os.path.join(LAG_DIR, "lag_sm_a_results.json")))["tr48"]["lag_window"]["orig_pooled"]
    lagwin_cited = {
        "lc_gated_net_doubao": lw_ref["gated_net_doubao"],
        "lc_detector_net_doubao": lw_ref["detector_net_doubao"],
        "scope": "orig_pooled（close>=2023-04-01），豆包成本口径 net_doubao"}

    # 否决代价：门在 i0 已覆盖（pre_blocked/lag0） vs 未覆盖
    lag_by_ev = {r["sm_event_id"]: r for r in lags if r["entry_close_ms"] >= SAMPLE_START}
    covered_ids = {eid for eid, r in lag_by_ev.items() if r["lag_cat"] in ("pre_blocked", "lag0_new")}
    uncovered_ids = set(lag_by_ev) - covered_ids
    trend_ids = {r["event_id"] for r in ev_rows if r["trend"]}

    def sums(ids):
        fd = [f for eid in ids for f in fade_by_ev.get(eid, [])]
        v2c = [v2c_by_ev[eid] for eid in ids if eid in v2c_by_ev]
        return {"n_events": len(ids),
                "n_trend_events": len(ids & trend_ids),
                "trend_rate": (len(ids & trend_ids) / len(ids)) if ids else None,
                "fade_net_b": three([f["net_b"] for f in fd]),
                "v2c_net_b": three([r["net_b"] for r in v2c])}

    veto = {"covered_at_i0": sums(covered_ids),
            "not_covered_at_i0": sums(uncovered_ids),
            "definition": "LC 门式否决=i0 时刻 1D/4H 门未挡逆势方向（非 pre_blocked 且非 lag0）则不静默/不接管；covered=门在 i0 已挡"}
    return {"definition": {
                "gate": "trend_sequences：1D/4H 各取最近 6 根已收盘判 up/down/mixed（lc1 trend_state）；aligned=与事件方向一致，opposite=反向",
                "class3": "resonance=1D 与 4H 均 aligned；reverse=均 opposite；nonresonance=其余",
                "fade": "几何代理 fade 复算（lag_sm_a.geometric_fades，成本 B 补算）；LC 真实单引 lag 结果并复算核对门响应统计"},
            "n_events": total, "class_share": class_share,
            "classes": classes, "subclasses_1dx4h": subs,
            "lc_gate_response_full_sample": lag_full,
            "lc_gate_response_orig_check": lag_orig_check,
            "lag_window_counter_trades": {"recomputed_geometric": lagwin_recompute,
                                          "cited_lc": lagwin_cited},
            "veto_cost": veto}


# ================= 项 3：转换段成本面 =================

def item3(coin_data, trades, ev_by_id, universe, END_MS, rng):
    trans_gap, ctrl_gap, nontrans_gap = [], [], []
    trans_rng, ctrl_rng, nontrans_rng = [], [], []
    trans_body, ctrl_body = [], []
    for coin in ("BTC", "ETH"):
        cd = coin_data[coin]
        bars, A = cd["bars"], cd["A"]
        o, h, l, c, atr = A["o"], A["h"], A["l"], A["c"], A["atr"]
        n = len(bars)
        trans = np.zeros(n, dtype=bool)
        for ev in cd["events"]:
            if bars[ev["i0"]]["ts"] + TF15 < SAMPLE_START:
                continue
            trans[ev["i0"]:min(ev["i0"] + 16, n)] = True
        for i in range(1, n):
            if bars[i]["ts"] + TF15 < SAMPLE_START:
                continue
            if np.isnan(atr[i]) or np.isnan(atr[i - 1]) or atr[i - 1] <= 0:
                continue
            gap = abs(float(o[i]) - float(c[i - 1])) / float(atr[i - 1])
            rngv = float(h[i] - l[i]) / float(atr[i])
            body = abs(float(c[i] - o[i])) / float(atr[i])
            ctrl_gap.append(gap); ctrl_rng.append(rngv); ctrl_body.append(body)
            if trans[i]:
                trans_gap.append(gap); trans_rng.append(rngv); trans_body.append(body)
            else:
                nontrans_gap.append(gap); nontrans_rng.append(rngv)

    def ratio(a, b, key):
        return (a[key] / b[key]) if (a.get(key) and b.get(key)) else None

    gap_t, gap_c, gap_nt = dist(trans_gap), dist(ctrl_gap), dist(nontrans_gap)
    rng_t, rng_c, rng_nt = dist(trans_rng), dist(ctrl_rng), dist(nontrans_rng)

    # 止损穿越 overshoot（V1+V2-A+V2-C stop 出场）
    over_t, over_nt, gapover_t, gapover_nt = [], [], [], []
    gapthrough_t, gapthrough_nt = 0, 0
    n_stop_t, n_stop_nt = 0, 0
    for construct in ("V1", "V2-A", "V2-C"):
        for r in trades[construct]:
            if r["outcome"] != "stop" or r["net_b"] is None:
                continue
            coin, ev = ev_by_id[r["sm_event_id"]]
            cd = coin_data[coin]
            A = cd["A"]
            j = r["exit_idx"]
            dn = r["dir"] == "DN"
            stop, risk = r["stop"], r["risk"]
            over = (float(A["h"][j]) - stop) / risk if dn else (stop - float(A["l"][j])) / risk
            gthru = float(A["o"][j]) >= stop if dn else float(A["o"][j]) <= stop
            gover = ((float(A["o"][j]) - stop) / risk if dn else (stop - float(A["o"][j])) / risk) if gthru else 0.0
            in_trans = ev["i0"] <= j <= ev["i0"] + 15
            if in_trans:
                over_t.append(over); gapover_t.append(gover)
                gapthrough_t += int(gthru); n_stop_t += 1
            else:
                over_nt.append(over); gapover_nt.append(gover)
                gapthrough_nt += int(gthru); n_stop_nt += 1

    # V2-C 入场根开盘越入场价（止损单入场不利代理）
    entry_gap = []
    v2c_filled = [r for r in trades["V2-C"] if r["net_b"] is not None]
    for r in v2c_filled:
        cd = coin_data[r["coin"]]
        j = r["entry_idx"]
        dn = r["dir"] == "DN"
        o = float(cd["A"]["o"][j])
        adv = max(0.0, (r["entry"] - o) / r["risk"]) if dn else max(0.0, (o - r["entry"]) / r["risk"])
        entry_gap.append(adv)

    costb_vals = [r["r_gross"] - r["net_b"] for r in v2c_filled]
    costb_mean = float(np.mean(costb_vals)) if costb_vals else None
    stop_share = (sum(1 for r in v2c_filled if r["outcome"] == "stop") / len(v2c_filled)) if v2c_filled else None
    d_over = (float(np.mean(over_t)) - float(np.mean(over_nt))) if over_t and over_nt else None
    d_gover = (float(np.mean(gapover_t)) - float(np.mean(gapover_nt))) if gapover_t and gapover_nt else None
    entry_gap_mean = float(np.mean(entry_gap)) if entry_gap else None
    extra_r = None
    mult_implied = None
    if None not in (stop_share, d_gover, entry_gap_mean, costb_mean):
        extra_r = stop_share * max(d_gover, 0.0) + entry_gap_mean
        mult_implied = 1.0 + extra_r / costb_mean
    mult_range = ratio(rng_t, rng_nt, "median")
    mult_gap_p90 = ratio(gap_t, gap_nt, "p90")
    mult_rec = None
    cands = [x for x in (mult_implied, mult_range, mult_gap_p90) if x]
    if cands:
        mult_rec = float(min(2.0, max(1.25, max(cands))))

    sens = {}
    for mult in (1.0, 1.5, 2.0):
        adj = []
        for r in v2c_filled:
            rr = dict(r)
            rr["net_b"] = r["r_gross"] - mult * (r["r_gross"] - r["net_b"])
            adj.append(rr)
        sens[f"x{mult}"] = scope_summarize(adj, universe, END_MS, rng)["full"]
    if mult_rec:
        adj = []
        for r in v2c_filled:
            rr = dict(r)
            rr["net_b"] = r["r_gross"] - mult_rec * (r["r_gross"] - r["net_b"])
            adj.append(rr)
        sens["x_recommended"] = scope_summarize(adj, universe, END_MS, rng)["full"]

    return {"definition": {
                "transition_segment": "BREAKOUT 事件 i0..i0+15（开启后 16 根，含 i0 根）；对照=全部样本根；非转换段=样本根减转换段",
                "gap_atr": "|open[i]-close[i-1]|/ATR[i-1]（前根 ATR，防当根 TR 污染分母）",
                "range_atr": "(high-low)/ATR[i]",
                "overshoot": "stop 出场根内价格越过 stop 的最大距离/risk（R 单位）；gap_over=开盘已越 stop 时的开盘越界距离/risk（更接近真实止损滑点）",
                "entry_gap": "V2-C 止损单入场根开盘已越入场价的不利距离/risk（开盘未越记 0）"},
            "gap_atr": {"transition": gap_t, "control_all": gap_c, "non_transition": gap_nt,
                        "ratio_median_t_over_nt": ratio(gap_t, gap_nt, "median"),
                        "ratio_p90_t_over_nt": mult_gap_p90,
                        "share_gt_0.25atr_transition": float(np.mean([g > 0.25 for g in trans_gap])),
                        "share_gt_0.25atr_nontransition": float(np.mean([g > 0.25 for g in nontrans_gap]))},
            "range_atr": {"transition": rng_t, "control_all": rng_c, "non_transition": rng_nt,
                          "ratio_median_t_over_nt": mult_range,
                          "ratio_p90_t_over_nt": ratio(rng_t, rng_nt, "p90")},
            "body_atr_median": {"transition": pct(trans_body, 50), "control_all": pct(ctrl_body, 50)},
            "stop_overshoot_R": {"transition": dist(over_t), "non_transition": dist(over_nt),
                                 "n_stop_transition": n_stop_t, "n_stop_nontransition": n_stop_nt,
                                 "gap_through_share_transition": gapthrough_t / n_stop_t if n_stop_t else None,
                                 "gap_through_share_nontransition": gapthrough_nt / n_stop_nt if n_stop_nt else None,
                                 "gap_over_R_transition": dist(gapover_t),
                                 "gap_over_R_nontransition": dist(gapover_nt),
                                 "mean_diff_overshoot": d_over,
                                 "mean_diff_gap_over": d_gover},
            "v2c_entry_gap_R": {"dist": dist(entry_gap), "mean": entry_gap_mean,
                                "share_positive": float(np.mean([x > 0 for x in entry_gap])) if entry_gap else None},
            "cost_multiplier": {"v2c_cost_b_mean_R": costb_mean,
                                "v2c_stop_share": stop_share,
                                "extra_R_per_trade_implied": extra_r,
                                "mult_implied_from_gap_over": mult_implied,
                                "mult_from_range_median_ratio": mult_range,
                                "mult_from_gap_p90_ratio": mult_gap_p90,
                                "recommended_multiplier": mult_rec,
                                "method": "implied=1+(stop_share*max(Δgap_over均值,0)+入场gap均值)/costB均值；推荐值取 implied/range中位比/gap p90比三者最大并夹在[1.25,2.0]（探索性建议，非冻结参数）"},
            "v2c_cost_sensitivity_full": sens}


# ================= 项 4：误切代价不对称 =================

def segment_of(coin, cd, ev, rec):
    A = cd["A"]
    ti, end_i = ev["trend_i"], ev["end_i"]
    entry, atr0 = rec["entry"], ev["atr0"]
    dn = ev["dir"] == "DN"
    if end_i > ti:
        cont_px = entry - float(A["l"][ti + 1:end_i + 1].min()) if dn else float(A["h"][ti + 1:end_i + 1].max()) - entry
    else:
        cont_px = 0.0
    cont_atr = cont_px / atr0
    exit_i = ev.get("exit_i")
    duration = (exit_i - ti) if exit_i is not None else None
    is_crash = cont_atr >= 6.0
    is_whipsaw = (not is_crash) and ((duration is not None and duration <= 16) or cont_atr < 1.5)
    is_trend = (not is_crash and not is_whipsaw and ev["outcome"] == "TREND_EXIT" and cont_atr >= 3.0)
    seg = "crash" if is_crash else "whipsaw" if is_whipsaw else "trend" if is_trend else "mid"
    return seg, cont_atr, duration


def item4(coin_data, trades, ev_by_id, rng):
    seg_rows = []
    for r in trades["V1"]:
        if r["net_b"] is None:
            continue
        coin, ev = ev_by_id[r["sm_event_id"]]
        seg, cont, dur = segment_of(coin, coin_data[coin], ev, r)
        seg_rows.append({**r, "segment": seg, "cont_atr": cont, "duration": dur})

    def seg_block(rows):
        out = {}
        for seg in ("crash", "trend", "mid", "whipsaw"):
            sub = [r["net_b"] for r in rows if r["segment"] == seg]
            out[seg] = three(sub)
        out["whipsaw_share"] = (out["whipsaw"]["n"] / len(rows)) if rows else None
        out["n_total"] = len(rows)
        return out

    seg_orig = seg_block([r for r in seg_rows if r["entry_close_ms"] >= ORIG_START])
    seg_full = seg_block(seg_rows)
    ref = json.load(open(os.path.join(OUT_DIR, "takeover_v1_decompose.json")))["tr48"]["segments_exclusive"]
    ref_whip = [x for x in ref if x["bucket"] == "whipsaw"][0]

    # 配对迟到代价：V2-A 确认子集 vs V1（同 TREND 事件）
    v1_by_ev = {r["sm_event_id"]: r for r in trades["V1"] if r["net_b"] is not None}
    pairs = []
    for r in trades["V2-A"]:
        if r["net_b"] is None or not r.get("event_trend_confirmed"):
            continue
        v1 = v1_by_ev.get(r["sm_event_id"])
        if v1 is None:
            continue
        coin, ev = ev_by_id[r["sm_event_id"]]
        dn = r["dir"] == "DN"
        improve_atr = ((r["entry"] - v1["entry"]) / ev["atr0"]) if dn else ((v1["entry"] - r["entry"]) / ev["atr0"])
        delay = ev["trend_i"] - ev["retest_first_i"]
        pairs.append({"event_id": r["sm_event_id"], "coin": coin,
                      "net_a": r["net_b"], "net_v1": v1["net_b"],
                      "delta_net": r["net_b"] - v1["net_b"],
                      "delta_gross": r["r_gross"] - v1["r_gross"],
                      "entry_improve_atr0": float(improve_atr),
                      "delay_bars": int(delay),
                      "risk_a": r["risk"], "risk_v1": v1["risk"]})
    deltas = [p["delta_net"] for p in pairs]
    late = {"n_pairs": len(pairs),
            "delta_net_R": {**three(deltas), "mean_ci95": boot_mean_ci(deltas, rng)},
            "delta_gross_R": three([p["delta_gross"] for p in pairs]),
            "entry_improve_atr0": dist([p["entry_improve_atr0"] for p in pairs]),
            "delay_bars_retest_to_trend": dist([p["delay_bars"] for p in pairs]),
            "per_bar_late_cost_R": None,
            "future_function_boundary": "V2-A 确认子集以未来 TREND 确认作过滤（诊断口径）：配对 Δ 只作迟到代价比估计，不作落产证据；且 A/V1 止损距离不同，R 分母不同，Δ 混合价格改善与风险重标定（entry_improve_atr0 单列价格面）"}
    if pairs:
        md = float(np.mean([p["delay_bars"] for p in pairs]))
        late["per_bar_late_cost_R"] = float(np.mean(deltas)) / md if md else None
        late["per_bar_median_of_ratios"] = float(np.median(
            [p["delta_net"] / p["delay_bars"] for p in pairs if p["delay_bars"] > 0]))
    miscut_mean = seg_full["whipsaw"]["mean"]
    late_mean = late["delta_net_R"]["mean"]
    ratio = (abs(miscut_mean) / late_mean) if (miscut_mean is not None and late_mean and late_mean > 0) else None
    ratio_orig = (abs(seg_orig["whipsaw"]["mean"]) / late_mean) if late_mean and late_mean > 0 else None
    breakeven = {}
    if late["per_bar_late_cost_R"] and miscut_mean:
        for d in (2, 4, 8):
            breakeven[f"delay_{d}_bars"] = {
                "late_cost_R_per_true_trend_trade": late["per_bar_late_cost_R"] * d,
                "required_miscut_rate_reduction_pp": (late["per_bar_late_cost_R"] * d) / abs(miscut_mean) * 100}
    return {"miscut_cost": {
                "definition": "v1 震荡误切段（互斥分段：非崩盘且 TREND 持续<=16 根或 cont<1.5ATR；cont 为事后量，只作归因）",
                "orig_scope_recompute": seg_orig,
                "full_sample": seg_full,
                "reference_decompose_whipsaw": {"n": ref_whip["n"], "net_mean": ref_whip["net_mean"],
                                                "net_sum": ref_whip["net_sum"]},
                "recompute_diff_mean_orig": (seg_orig["whipsaw"]["mean"] - ref_whip["net_mean"]) if seg_orig["whipsaw"]["mean"] is not None else None},
            "late_cost_paired": late,
            "cost_ratio_miscut_over_late": ratio,
            "cost_ratio_orig_miscut": ratio_orig,
            "hysteresis_breakeven_exploratory": breakeven}


# ================= 项 5：V2-C 出场变体 =================

def settle_e1(bars, A, dn, t, entry, stop0, risk0, exit_i, sh0):
    o, h, l, c, atr = A["o"], A["h"], A["l"], A["c"], A["atr"]
    sw = A["sw_h"] if dn else A["sw_l"]
    n = len(bars)
    # trail 更新表：confirm_i -> candidate stop（下一根生效）
    updates = {}
    for j in range(max(3, sh0 + 1), n - 3):
        if sw[j]:
            ci = j + 3
            val = float(h[j]) + 0.1 * float(atr[ci]) if dn else float(l[j]) - 0.1 * float(atr[ci])
            if ci not in updates or (val < updates[ci] if dn else val > updates[ci]):
                updates[ci] = val
    stop_cur = stop0
    timeout = t + 96
    j = t
    while j <= n - 1:
        hit = (float(o[j]) >= stop_cur or float(h[j]) >= stop_cur) if dn else \
              (float(o[j]) <= stop_cur or float(l[j]) <= stop_cur)
        if hit:
            gross = (entry - stop_cur) / risk0 if dn else (stop_cur - entry) / risk0
            return ("trail_stop" if stop_cur != stop0 else "stop"), float(gross), j
        if exit_i is not None and j == exit_i:
            gross = (entry - float(c[j])) / risk0 if dn else (float(c[j]) - entry) / risk0
            return "trend_exit", float(gross), j
        if j == timeout:
            gross = (entry - float(c[j])) / risk0 if dn else (float(c[j]) - entry) / risk0
            return "timeout", float(gross), j
        if j in updates:
            v = updates[j]
            stop_cur = min(stop_cur, v) if dn else max(stop_cur, v)
        j += 1
    return None, None, None


def settle_e2(bars, A, dn, t, entry, stop, risk, exit_i):
    o, h, l, c = A["o"], A["h"], A["l"], A["c"]
    n = len(bars)
    t1 = entry - risk if dn else entry + risk
    t2 = entry - 2 * risk if dn else entry + 2 * risk
    timeout = t + 96
    half_locked = False
    hold1 = None
    j = t
    while j <= n - 1:
        if dn:
            hit_stop = float(o[j]) >= stop or float(h[j]) >= stop
            hit_t2 = float(o[j]) <= t2 or float(l[j]) <= t2
            hit_t1 = float(o[j]) <= t1 or float(l[j]) <= t1
        else:
            hit_stop = float(o[j]) <= stop or float(l[j]) <= stop
            hit_t2 = float(o[j]) >= t2 or float(h[j]) >= t2
            hit_t1 = float(o[j]) >= t1 or float(h[j]) >= t1
        if hit_stop:
            if half_locked:
                return "stop_after_1r", 0.5 * 1.0 + 0.5 * (-1.0), j, hold1
            return "stop", -1.0, j, None
        if hit_t2:
            return "target2R", 1.5, j, (hold1 if half_locked else (j - t) * 0.25)
        if hit_t1 and not half_locked:
            half_locked = True
            hold1 = (j - t) * 0.25
        if exit_i is not None and j == exit_i:
            cr = (entry - float(c[j])) / risk if dn else (float(c[j]) - entry) / risk
            gross = 0.5 * 1.0 + 0.5 * cr if half_locked else cr
            return "trend_exit", float(gross), j, hold1
        if j == timeout:
            cr = (entry - float(c[j])) / risk if dn else (float(c[j]) - entry) / risk
            gross = 0.5 * 1.0 + 0.5 * cr if half_locked else cr
            return "timeout", float(gross), j, hold1
        j += 1
    return None, None, None, None


def settle_e3(bars, A, dn, t, entry, stop, risk, exit_i):
    o, h, l, c = A["o"], A["h"], A["l"], A["c"]
    n = len(bars)
    target = entry - 2 * risk if dn else entry + 2 * risk
    lvl05 = entry - 0.5 * risk if dn else entry + 0.5 * risk
    timeout = t + 96
    window_end = t + 11
    reached = False
    j = t
    while j <= n - 1:
        hit = T._bar_exit(dn, float(o[j]), float(h[j]), float(l[j]), stop, target)
        if hit == "stop":
            return "stop", -1.0, j
        if hit == "target":
            return "target2R", 2.0, j
        if not reached:
            reached = (float(l[j]) <= lvl05) if dn else (float(h[j]) >= lvl05)
        if exit_i is not None and j == exit_i:
            gross = (entry - float(c[j])) / risk if dn else (float(c[j]) - entry) / risk
            return "trend_exit", float(gross), j
        if j == window_end and not reached:
            gross = (entry - float(c[j])) / risk if dn else (float(c[j]) - entry) / risk
            return "window_exit", float(gross), j
        if j == timeout:
            gross = (entry - float(c[j])) / risk if dn else (float(c[j]) - entry) / risk
            return "timeout", float(gross), j
        j += 1
    return None, None, None


def item5(coin_data, trades, ev_by_id, universe, END_MS, rng):
    base_filled = [r for r in trades["V2-C"] if r["net_b"] is not None]
    baseline = scope_summarize(base_filled, universe, END_MS, rng)
    variants = {}
    variant_trades = {}
    for name in ("E1", "E2", "E3"):
        recs = []
        for r in base_filled:
            coin, ev = ev_by_id[r["sm_event_id"]]
            cd = coin_data[coin]
            bars, A = cd["bars"], cd["A"]
            dn = r["dir"] == "DN"
            t, entry, stop, risk = r["entry_idx"], r["entry"], r["stop"], r["risk"]
            exit_i = ev.get("exit_i")
            try:
                if name == "E1":
                    outcome, gross, xi = settle_e1(bars, A, dn, t, entry, stop, risk, exit_i, r["swing_idx"])
                    hold_h = (xi - t) * 0.25 if xi is not None else None
                elif name == "E2":
                    outcome, gross, xi, hold1 = settle_e2(bars, A, dn, t, entry, stop, risk, exit_i)
                    if xi is not None:
                        hold_h = 0.5 * hold1 + 0.5 * (xi - t) * 0.25 if hold1 is not None else (xi - t) * 0.25
                    else:
                        hold_h = None
                else:
                    outcome, gross, xi = settle_e3(bars, A, dn, t, entry, stop, risk, exit_i)
                    hold_h = (xi - t) * 0.25 if xi is not None else None
            except Exception as e:  # noqa: BLE001
                FAILURES.append({"stage": f"variant:{name}:{r['sm_event_id']}", "error": repr(e)})
                continue
            if gross is None:
                FAILURES.append({"stage": f"variant_open:{name}:{r['sm_event_id']}",
                                 "error": "open_at_data_end"})
                continue
            net = gross - (0.0011248 + 0.0001 * hold_h / 8.0) * entry / risk
            recs.append({"sm_event_id": r["sm_event_id"], "coin": coin, "dir": r["dir"],
                         "entry_close_ms": r["entry_close_ms"], "entry_idx": t,
                         "outcome": outcome, "r_gross": float(gross), "net_b": float(net),
                         "exit_idx": int(xi), "hold_hours": hold_h,
                         "baseline_net_b": r["net_b"], "baseline_outcome": r["outcome"]})
        variant_trades[name] = recs
        scopes = scope_summarize(recs, universe, END_MS, rng)
        variants[name] = {"scopes": scopes,
                          "outcome_mix": dict(Counter(x["outcome"] for x in recs)),
                          "n": len(recs)}
    # E3 窗口退出诊断
    e3w = [x for x in variant_trades["E3"] if x["outcome"] == "window_exit"]
    e3_diag = {"n_window_exits": len(e3w),
               "window_exit_net_b": three([x["net_b"] for x in e3w]),
               "same_trades_baseline_net_b": three([x["baseline_net_b"] for x in e3w]),
               "same_trades_baseline_outcome_mix": dict(Counter(x["baseline_outcome"] for x in e3w))}
    e1_diag = {"trail_stop_n": sum(1 for x in variant_trades["E1"] if x["outcome"] == "trail_stop"),
               "trail_stop_net_b": three([x["net_b"] for x in variant_trades["E1"] if x["outcome"] == "trail_stop"])}
    return {"definition": {
                "baseline": "V2-C 原构造：2R 目标 / TREND 退出根收盘 / 入场+96 根超时；止损=摆动极值外 0.1ATR；R 分母=初始 risk",
                "E1": "摆动 trail：目标取消；新确认顺势摆动极值（3,3 分形，摆动根>初始摆动根）外 0.1ATR（ATR 取确认根）移动止损，只向有利方向，确认根收盘后下一根生效；TREND 退出/96 根超时同基线；R 分母固定初始 risk，trail 止损出场 gross=(entry-stop_cur)/risk0",
                "E2": "分批：1R 平半仓（gross 锁定 +0.5R），余仓 2R 或 TREND 退出或超时；止损不变（余仓不移保本）；同根双触止损优先（与基线仲裁一致）；成本 hold_h 取两半仓加权",
                "E3": "延续确认窗：入场后 12 根（含入场根）内未达 +0.5R 浮盈（根内极值触及 entry∓0.5risk）则第 12 根收盘退出；止损/目标/TREND 退出优先于窗口退出；达标后同基线"},
            "variant_registration_plus": 3,
            "baseline_V2C": {"scopes": baseline,
                             "outcome_mix": dict(Counter(r["outcome"] for r in base_filled)),
                             "n": len(base_filled)},
            "variants": variants,
            "E3_diagnostic": e3_diag, "E1_diagnostic": e1_diag}


# ================= 项 6：防抖动 =================

def item6(coin_data, trades, ev_by_id):
    bo_durs, trend_durs, total_durs = [], [], []
    expire_next10, expire_n = 0, 0
    reclaim_next10_opp, reclaim_n = 0, 0
    reclaim_only_next10_opp, reclaim_only_n = 0, 0
    gaps_after = []
    per_year_events, per_year_trend = Counter(), Counter()
    sample_years = None
    for coin in ("BTC", "ETH"):
        cd = coin_data[coin]
        evs = [ev for ev in cd["events"] if cd["bars"][ev["i0"]]["ts"] + TF15 >= SAMPLE_START]
        for k, ev in enumerate(evs):
            y = L.year_of(cd["bars"][ev["i0"]]["ts"] + TF15)
            per_year_events[y] += 1
            bo_end = ev["trend_i"] if ev["trend_i"] is not None else ev["end_i"]
            bo_durs.append(bo_end - ev["i0"] + 1)
            total_durs.append(ev["end_i"] - ev["i0"] + 1)
            if ev["trend_i"] is not None:
                trend_durs.append(ev["end_i"] - ev["trend_i"] + 1)
                per_year_trend[y] += 1
            nxt = evs[k + 1] if k + 1 < len(evs) else None
            if nxt is not None:
                gap = nxt["i0"] - ev["end_i"]
                gaps_after.append(gap)
                if ev["outcome"] == "EXPIRE":
                    expire_n += 1
                    expire_next10 += int(gap <= 10)
                if ev["outcome"] in ("RECLAIM", "LATE_RECLAIM"):
                    reclaim_n += 1
                    reclaim_next10_opp += int(gap <= 10 and nxt["dir"] != ev["dir"])
                if ev["outcome"] == "RECLAIM":
                    reclaim_only_n += 1
                    reclaim_only_next10_opp += int(gap <= 10 and nxt["dir"] != ev["dir"])
    END_MS = max(cd["bars"][-1]["ts"] + TF15 for cd in coin_data.values())
    sample_years = (END_MS - SAMPLE_START) / (365.25 * 86400000)
    n_events = sum(per_year_events.values())
    n_trend = sum(per_year_trend.values())

    # 最小驻留过滤：TREND 退出后 8 根内不新开接管（V2-C 入场）
    exits_by_coin = {}
    for coin in ("BTC", "ETH"):
        cd = coin_data[coin]
        exits_by_coin[coin] = sorted(ev["exit_i"] for ev in cd["events"]
                                     if ev.get("exit_i") is not None)
    import bisect
    filtered, kept = [], []
    entry_minus_prev_exit = []
    for r in trades["V2-C"]:
        if r["net_b"] is None:
            continue
        ex = exits_by_coin[r["coin"]]
        k = bisect.bisect_right(ex, r["entry_idx"]) - 1
        prev_exit = ex[k] if k >= 0 else None
        if prev_exit is not None:
            entry_minus_prev_exit.append(r["entry_idx"] - prev_exit)
        if prev_exit is not None and 1 <= r["entry_idx"] - prev_exit <= 8:
            filtered.append(r)
        else:
            kept.append(r)
    # 次级：事件在前 TREND 退出后 8 根内开启的计数
    ev_after_exit8 = 0
    ev_total = 0
    for coin in ("BTC", "ETH"):
        cd = coin_data[coin]
        ex = exits_by_coin[coin]
        for ev in cd["events"]:
            if cd["bars"][ev["i0"]]["ts"] + TF15 < SAMPLE_START:
                continue
            ev_total += 1
            k = bisect.bisect_right(ex, ev["i0"]) - 1
            if k >= 0 and 1 <= ev["i0"] - ex[k] <= 8:
                ev_after_exit8 += 1
    return {"definition": {
                "breakout_dwell": "BREAKOUT 相位根数=(trend_i 或 end_i)-i0+1；TREND 驻留=end_i-trend_i+1；事件总长=end_i-i0+1",
                "within10": "下一事件 i0 - 本事件 end_i <=10（根）",
                "dwell_filter": "V2-C 入场根距同币前一 TREND 退出根（exit_i，首个 RANGE 根）1..8 根者被滤（TREND 退出后 8 根内不新开接管）"},
            "dwell": {"breakout_phase_bars": dist(bo_durs),
                      "trend_bars": dist(trend_durs),
                      "total_event_bars": dist(total_durs),
                      "gap_to_next_event_bars": dist(gaps_after)},
            "retrigger": {"expire_n": expire_n,
                          "expire_next_breakout_within10_rate": expire_next10 / expire_n if expire_n else None,
                          "reclaim_family_n": reclaim_n,
                          "reclaim_family_next_opposite_within10_rate": reclaim_next10_opp / reclaim_n if reclaim_n else None,
                          "reclaim_only_n": reclaim_only_n,
                          "reclaim_only_next_opposite_within10_rate": reclaim_only_next10_opp / reclaim_only_n if reclaim_only_n else None},
            "switches": {"sample_years": sample_years,
                         "n_events": n_events, "n_trend_entries": n_trend,
                         "breakout_switches_per_year": n_events / sample_years,
                         "trend_entries_per_year": n_trend / sample_years,
                         "events_by_year": dict(sorted(per_year_events.items())),
                         "trend_by_year": dict(sorted(per_year_trend.items())),
                         "events_starting_within8_after_trend_exit": ev_after_exit8,
                         "events_starting_within8_share": ev_after_exit8 / ev_total if ev_total else None},
            "dwell_filter_impact_v2c": {
                "entry_minus_prev_trend_exit_bars": dist(entry_minus_prev_exit),
                "n_filtered": len(filtered),
                "filtered_net_b": three([r["net_b"] for r in filtered]),
                "kept_net_b": three([r["net_b"] for r in kept]),
                "v2c_total_before": float(sum(r["net_b"] for r in filtered + kept)),
                "v2c_total_after": float(sum(r["net_b"] for r in kept)),
                "takeover_opens_per_year_before": (len(filtered) + len(kept)) / sample_years,
                "takeover_opens_per_year_after": len(kept) / sample_years}}


# ================= 主流程 =================

def main():
    rng = np.random.default_rng(BOOT_SEED)
    coin_data, data_qa, END_MS = load_all()
    trades, ev_by_id = build_trades(coin_data)
    universe = trend_universe(coin_data)

    # QA：V2-C 基线复现 takeover_v2
    ref = json.load(open(os.path.join(OUT_DIR, "takeover_v2_results.json")))["results"]["tr48"]["V2-C"]["scopes"]["full"]
    v2c_filled = [r for r in trades["V2-C"] if r["net_b"] is not None]
    qa = {"ref_v2c_n": ref["n"], "recomputed_v2c_n": len(v2c_filled),
          "ref_v2c_sum": ref["sum"],
          "recomputed_v2c_sum": float(sum(r["net_b"] for r in v2c_filled)),
          "diff_sum": float(sum(r["net_b"] for r in v2c_filled)) - ref["sum"]}
    print(f"QA V2-C: {qa}")

    print("item1...")
    i1 = item1(coin_data)
    print("item2...")
    i2 = item2(coin_data, trades, rng)
    print("item3...")
    i3 = item3(coin_data, trades, ev_by_id, universe, END_MS, rng)
    print("item4...")
    i4 = item4(coin_data, trades, ev_by_id, rng)
    print("item5...")
    i5 = item5(coin_data, trades, ev_by_id, universe, END_MS, rng)
    print("item6...")
    i6 = item6(coin_data, trades, ev_by_id)

    out = {"meta": {"task": "PA 转换衔接盲点补遗量化（6 项）",
                    "generated_utc": iso(int(datetime.now(timezone.utc).timestamp() * 1000)),
                    "data_end_utc": iso(END_MS),
                    "sample_start_utc": iso(SAMPLE_START),
                    "box": "tr48（主箱体；roll40 未在本轮范围）",
                    "cost_b": "cost_R=(0.0011248+0.0001*hold_h/8)*entry/risk",
                    "bootstrap": f"按 SM 事件聚类 B=5000，种子 {BOOT_SEED}（配对 Δ 用逐对 bootstrap）",
                    "variant_registration": "本轮新增变体 +3（E1/E2/E3 出场变体）；其余为测量口径",
                    "exploratory_label": "全部读数为探索性量化（同一样本内测量，未留未见段），不作落产判定",
                    "data_qa": data_qa},
           "qa_replication_v2c": qa,
           "item1_prep_state": i1,
           "item2_multitf_weight": i2,
           "item3_transition_cost": i3,
           "item4_miscut_asymmetry": i4,
           "item5_v2c_exit_variants": i5,
           "item6_anti_jitter": i6,
           "failures": FAILURES + L.FAILURES}
    with open(os.path.join(OUT_DIR, "blindspot_results.json"), "w") as f:
        json.dump(L.round_floats(out), f, ensure_ascii=False, indent=1)
    write_report(out)
    print("DONE")


def f2(x):
    return "—" if x is None else f"{x:+.2f}"


def f3(x):
    return "—" if x is None else f"{x:+.3f}"


def fp(x, nd=1):
    return "—" if x is None else f"{x * 100:.{nd}f}%"


def ci_s(ci):
    return "—" if not ci else f"[{ci[0]:+.3f}, {ci[1]:+.3f}]"


def write_report(R):
    i1, i2, i3, i4, i5, i6 = (R["item1_prep_state"], R["item2_multitf_weight"],
                              R["item3_transition_cost"], R["item4_miscut_asymmetry"],
                              R["item5_v2c_exit_variants"], R["item6_anti_jitter"])
    qa = R["qa_replication_v2c"]
    p1, p2 = i1["P1_full_sample"], i1["P2"]
    lines = []
    lines.append("# PA 转换衔接盲点补遗量化报告（6 项）")
    lines.append("")
    lines.append(f"生成：{R['meta']['generated_utc']}｜数据末端：{R['meta']['data_end_utc']}｜样本：close≥2023-01-01，OKX 15m BTC/ETH，tr48 箱体，成本口径 B。")
    lines.append("")
    lines.append(f"复现核对：V2-C 基线复算 n={qa['recomputed_v2c_n']}、合计 {f2(qa['recomputed_v2c_sum'])}R，与 takeover_v2 登记值 n={qa['ref_v2c_n']}、{f2(qa['ref_v2c_sum'])}R 差 {qa['diff_sum']:+.6f}R。")
    lines.append("")
    lines.append("> 定位：全部读数为探索性量化（同一样本内测量、未留未见段），供交付包盲点补遗节引用，不作落产判定。变体登记：本轮 +3（E1/E2/E3）。")
    lines.append("")

    # ---- 项 1 ----
    lines.append("## 1. 领先预备态：真预警子集领先中位 15 分钟、假预备过半，P2 双根确认无增量")
    lines.append("")
    nt = p1["nontrivial_episodes"]
    lp = p1["lead_bars_dist_positive_only"]
    lines.append(f"结论：P1（15m 收盘越箱体边缘、无量能要求）共触发 {p1['n_prep_episodes']} 个预备段，表面转化率 {fp(p1['conversion_rate'])}、假预备率 {fp(p1['false_reclaim_rate'])}——但其中 {fp(p1['lead_zero_share'])} 的转化段 lead=0（预备触发根即 BREAKOUT 根，按构造必然转化、不构成预警）。剔除 lead=0 后的真预警子集 n={nt['n']}：转化率 {fp(nt['conversion_rate'])}，假预备率 {fp(nt['false_reclaim_rate'])}；领先根数中位 {lp['median']:.0f} 根（{lp['median'] * 15:.0f} 分钟）、p75 {lp['p75']:.0f} 根、p90 {lp['p90']:.0f} 根（{lp['p90'] * 15:.0f} 分钟）、均值 {lp['mean']:.2f} 根（{lp['mean'] * 15:.0f} 分钟），lead≥4 根（≥1 小时）仅占全部转化段 {fp(p1['lead_ge4_share'])}。即预备态对「等量能+0.10ATR 缓冲」的压缩量级为中位约 15 分钟、尾部约 1.5 小时（相对现役式 4H 摆动确认约 12 小时背景值仍快一个数量级以上），但真预警过半最终收回箱内——预备态只宜作低成本预备动作（预挂单准备、收紧逆势新开、提前唤醒接管监视），不宜直接作接管触发；其价值在把 TREND 确认前的等待窗（预备→TREND 领先中位 {p1['lead_to_trend_bars_dist_exploratory']['median']:.0f} 根≈{p1['lead_to_trend_bars_dist_exploratory']['median'] * 15:.0f} 分钟）提前暴露给静默层。")
    lines.append("")
    lines.append(f"P2（P1＋两根连续 5m 收盘在箱外；5m 数据止于 2026-11-09，样本截到 {p2['sample_end_utc']}）：窗口内 P1 段 {p2['n_p1_episodes_in_window']} 个，P2 确认 {p2['n_p2_triggered']} 个（触发率 {fp(p2['p2_trigger_rate_of_p1'])}）；P2 转化率 {fp(p2['conversion_rate'])}（同窗口 P1 {fp(p2['p1_same_window_for_comparison']['conversion_rate'])}），假预备率 {fp(p2['false_reclaim_rate'])}（P1 {fp(p2['p1_same_window_for_comparison']['false_reclaim_rate'])}）——几乎无差异。原因在结构：15m 收盘即第三根 5m 收盘，P1 触发时双根条件多已同刻满足（确认延迟中位 {p2['confirm_delay_min_dist']['median']:.0f} 分钟、p90 {p2['confirm_delay_min_dist']['p90']:.0f} 分钟）。P2 双根确认不构成有效的升级确认，预备态的假预备过滤须另找判别量（如越边幅度/量能预热），5m 双根此路不通。")
    lines.append("")
    lines.append(f"细节：P1 结局分布 {p1['outcome_mix']}；转化段进而确认 TREND 的比例 {fp(p1['converted_to_trend_rate'])}，预备→TREND 领先根数中位 {p1['lead_to_trend_bars_dist_exploratory']['median']:.0f} 根（探索性）。分币：BTC 转化率 {fp(p1['by_coin']['BTC']['conversion_rate'])}（领先中位 {p1['by_coin']['BTC']['lead_median_bars']:.0f} 根），ETH {fp(p1['by_coin']['ETH']['conversion_rate'])}（{p1['by_coin']['ETH']['lead_median_bars']:.0f} 根）。定义：P1 边缘在触发根冻结，预备段以同向 BREAKOUT/回箱/反向 BREAKOUT/40 根过期终结；P2 确认须在预备段终结前达成。")
    lines.append("")

    # ---- 项 2 ----
    cl = i2["classes"]
    gate = i2["lc_gate_response_full_sample"]
    veto = i2["veto_cost"]
    lines.append("## 2. 多周期不共振：15m 定触发、1D/4H 作权重获支持，门式否决代价高")
    lines.append("")
    lines.append(f"结论：FSM BREAKOUT 时刻 1D/4H 门状态分布——共振（双 aligned）{fp(i2['class_share']['resonance'])}（n={cl['resonance']['n_events']}）、不共振 {fp(i2['class_share']['nonresonance'])}（n={cl['nonresonance']['n_events']}）、双反向 {fp(i2['class_share']['reverse'])}（n={cl['reverse']['n_events']}）。TREND 转化率：共振 {fp(cl['resonance']['trend_conversion_rate'])}、不共振 {fp(cl['nonresonance']['trend_conversion_rate'])}、双反向 {fp(cl['reverse']['trend_conversion_rate'])}；被静默 fade（几何代理，成本 B）均值：共振 {f3(cl['resonance']['fade_net_b']['mean'])}R（n={cl['resonance']['fade_net_b']['n']}）、不共振 {f3(cl['nonresonance']['fade_net_b']['mean'])}R（n={cl['nonresonance']['fade_net_b']['n']}）、双反向 {f3(cl['reverse']['fade_net_b']['mean'])}R（n={cl['reverse']['fade_net_b']['n']}）。三类下 fade 均值为负（静默均有价值）、双反向类仍有 {fp(cl['reverse']['trend_conversion_rate'])} 的事件确认 TREND（转化率甚至不低于共振类，转化≠盈利）。接管面 V2-C 均值（探索性）：共振 {f3(cl['resonance']['v2c_net_b_exploratory']['mean'])}R（n={cl['resonance']['v2c_net_b_exploratory']['n']}）、不共振 {f3(cl['nonresonance']['v2c_net_b_exploratory']['mean'])}R（n={cl['nonresonance']['v2c_net_b_exploratory']['n']}）、双反向 {f3(cl['reverse']['v2c_net_b_exploratory']['mean'])}R（n={cl['reverse']['v2c_net_b_exploratory']['n']}）——权重梯度存在但双反向类只是归零量级而非深度为负，否决它在接管面几乎省不下什么、在静默面却要放弃该类 fade 合计 {f2(cl['reverse']['fade_net_b']['sum'])}R 的保护。1D/4H 状态改变的是先验与权重，不是可否决的开关；「15m FSM 定触发、1D/4H 只作权重不作否决」获数据支持，权重方向为共振/不共振正常、双反向降权（具体权重须前向影子定标，子类 1D×4H 九格读数见 JSON，格间噪声大、不宜逐格定权）。")
    lines.append("")
    lw_c = i2["lag_window_counter_trades"]["cited_lc"]["lc_gated_net_doubao"]
    lw_r = i2["lag_window_counter_trades"]["recomputed_geometric"]["geometric_proxy_net_b"]
    lines.append(f"LC 门式否决的代价（复算核对）：全样本 {gate['n_events']} 个事件中，门在事件期内从未挡住逆势方向（censored）占 {fp(gate['censored_event_end_rate'])}，i0 时刻已挡（pre_blocked+lag0）仅 {fp(gate['covered_at_i0_rate'])}；非预挡事件的等门根数中位 {gate['lag_bars_wait_excl_pre']['median']:.0f} 根、p90 {gate['lag_bars_wait_excl_pre']['p90']:.0f} 根。orig 口径复算与 lag_sm_a 登记值核对：censored 率复算 {fp(i2['lc_gate_response_orig_check']['recomputed_censored_rate'])} vs 登记 {fp(i2['lc_gate_response_orig_check']['ref_censored_rate'])}，pre_blocked 复算 {fp(i2['lc_gate_response_orig_check']['recomputed_pre_blocked_rate'])} vs 登记 {fp(i2['lc_gate_response_orig_check']['ref_pre_blocked_rate'])}。滞后窗内逆势单合计：LC 门控真实单（引 lag 结果，orig 口径，豆包成本）n={lw_c['n_filled']}、{f2(lw_c['net_sum'])}R（均值 {f3(lw_c['mean'])}R）；几何代理复算（成本 B）n={lw_r['n']}、{f2(lw_r['sum'])}R（均值 {f3(lw_r['mean'])}R；代理 fade 对每次回踩触边都出单、规模远大于 LC 选择性门控单，合计只作暴露上界、与 LC 真实单不可直接比规模，均值方向一致）——门未响应期间的逆势单是系统性负期望，这正是 15m FSM 静默层要补的窗。若按 LC 门式否决（i0 门未挡则不静默/不接管）：未覆盖事件 {veto['not_covered_at_i0']['n_events']} 个（TREND 确认 {veto['not_covered_at_i0']['n_trend_events']} 个，转化率 {fp(veto['not_covered_at_i0']['trend_rate'])}），其 fade 合计 {f2(veto['not_covered_at_i0']['fade_net_b']['sum'])}R 的静默保护将被放弃，V2-C 合计 {f2(veto['not_covered_at_i0']['v2c_net_b']['sum'])}R（n={veto['not_covered_at_i0']['v2c_net_b']['n']}）的接管收益亦被一并否决；已覆盖事件 fade 合计 {f2(veto['covered_at_i0']['fade_net_b']['sum'])}R、V2-C 合计 {f2(veto['covered_at_i0']['v2c_net_b']['sum'])}R。权重用法建议（探索性）：共振类可放大接管风险权重、双反向类只降权不归零，具体权重须前向影子验证。")
    lines.append("")

    # ---- 项 3 ----
    cm = i3["cost_multiplier"]
    so = i3["stop_overshoot_R"]
    sens = i3["v2c_cost_sensitivity_full"]
    lines.append("## 3. 转换段成本面：放大主因是入场确认滞后 gap，建议压力系数 ×1.5，×1.5 即抹去显著性")
    lines.append("")
    lines.append(f"结论：转换段（BREAKOUT 后 16 根）的根级成本面仅温和恶化——跳空 |open−prev_close|/ATR 中位 {i3['gap_atr']['transition']['median']:.4f}（非转换段 {i3['gap_atr']['non_transition']['median']:.4f}，24/7 连续交易下根间跳空近乎为零，p90 比 {i3['gap_atr']['ratio_p90_t_over_nt']:.2f}×）；单根振幅/ATR 中位 {i3['range_atr']['transition']['median']:.3f}（非转换段 {i3['range_atr']['non_transition']['median']:.3f}，比 {i3['range_atr']['ratio_median_t_over_nt']:.2f}×）。止损穿越 overshoot/risk：转换段 stop 出场（n={so['n_stop_transition']}）均值 {so['transition']['mean']:.3f}R、中位 {so['transition']['median']:.3f}R、p90 {so['transition']['p90']:.3f}R、p99 {so['transition']['p99']:.2f}R；非转换段（n={so['n_stop_nontransition']}）均值 {so['non_transition']['mean']:.3f}R——转换段仅高约 {so['mean_diff_overshoot']:+.3f}R。开盘跳越止损占比两段均为 {fp(so['gap_through_share_transition'])}：根数据下 open=prev_close、止损在前根已触及即已出场，gap-through 在根级结构上近乎为零，overshoot 是根内穿越幅度的上界代理而非已实现滑点。真正的放大项在入场侧：V2-C 入场根开盘已越入场价（摆动确认滞后使止损单激活时价格已越 seg_ext）占比 {fp(i3['v2c_entry_gap_R']['share_positive'])}、不利代理均值 {i3['v2c_entry_gap_R']['mean']:.3f}R/笔、p99 {i3['v2c_entry_gap_R']['dist']['p99']:.2f}R。")
    lines.append("")
    lines.append(f"放大系数：V2-C 成本 B 均值 {cm['v2c_cost_b_mean_R']:.3f}R/笔，stop 占比 {fp(cm['v2c_stop_share'])}；隐含放大 ×{cm['mult_implied_from_gap_over']:.2f} 几乎全部由入场 gap 分量贡献（{i3['v2c_entry_gap_R']['mean']:.3f}/{cm['v2c_cost_b_mean_R']:.3f}），振幅中位比 ×{cm['mult_from_range_median_ratio']:.2f}、跳空 p90 比 ×{cm['mult_from_gap_p90_ratio']:.2f}。建议转换段成本压力系数取 ×1.5（隐含值 {cm['recommended_multiplier']:.2f} 向上取整的压力档，探索性建议、非冻结参数）。敏感性（V2-C 全样本）：成本 ×1.0 合计 {f2(sens['x1.0']['sum'])}R、均值 {f3(sens['x1.0']['mean'])}R {ci_s(sens['x1.0']['bootstrap']['mean_ci95'])}；×1.5 合计 {f2(sens['x1.5']['sum'])}R、均值 {f3(sens['x1.5']['mean'])}R {ci_s(sens['x1.5']['bootstrap']['mean_ci95'])}；×2.0 合计 {f2(sens['x2.0']['sum'])}R、均值 {f3(sens['x2.0']['mean'])}R {ci_s(sens['x2.0']['bootstrap']['mean_ci95'])}。点估计在 ×2.0 仍为正，但 ×1.5 时均值 CI 已跨零——成本放大 1.5 倍即足以抹去 V2-C 的统计显著性，与 S2 的 W365 CI 败因同向，成本面是 V2-C 的实质脆弱点之一；交付包应把 ×1.5 压力读数与基线读数并列，并单列入场确认滞后 gap 的尾部预算（p99 {i3['v2c_entry_gap_R']['dist']['p99']:.2f}R）。")
    lines.append("")

    # ---- 项 4 ----
    mc, lc = i4["miscut_cost"], i4["late_cost_paired"]
    lines.append("## 4. 误切代价不对称：代价比 ≈ " + (f"{i4['cost_ratio_miscut_over_late']:.1f}:1" if i4["cost_ratio_miscut_over_late"] else "—") + " 近对称——慢认并不便宜，须换触发而非加等待")
    lines.append("")
    lines.append(f"结论：假突破接逆势代价（v1 震荡误切段均值）复算确认——orig 口径（≥2023-04-01）n={mc['orig_scope_recompute']['whipsaw']['n']}、均值 {f3(mc['orig_scope_recompute']['whipsaw']['mean'])}R，与 decompose 登记 −1.024R 差 {mc['recompute_diff_mean_orig']:+.4f}R；全样本（≥2023-01-01）n={mc['full_sample']['whipsaw']['n']}、均值 {f3(mc['full_sample']['whipsaw']['mean'])}R、合计 {f2(mc['full_sample']['whipsaw']['sum'])}R，误切段占 V1 交易 {fp(mc['full_sample']['whipsaw_share'])}（现行确认机制下仍有近半 TREND 入场落在误切段）。真趋势迟到代价（同一 TREND 事件集，V2-A 回踩入场诊断口径 vs V1 确认后入场配对）：n={lc['n_pairs']} 对，ΔR/笔均值 {f3(lc['delta_net_R']['mean'])}R {ci_s(lc['delta_net_R']['mean_ci95'])}、中位 {f3(lc['delta_net_R']['median'])}R；入场价改善中位 {lc['entry_improve_atr0']['median']:.2f} ATR0，回踩→确认延迟中位 {lc['delay_bars_retest_to_trend']['median']:.0f} 根、均值 {lc['delay_bars_retest_to_trend']['mean']:.1f} 根，折合迟到成本约 {lc['per_bar_late_cost_R']:.3f}R/根。代价比（误切:迟到）≈ {i4['cost_ratio_miscut_over_late']:.1f}:1（orig 误切口径 {i4['cost_ratio_orig_miscut']:.1f}:1）——近对称，不存在「慢认便宜」的免费区。")
    lines.append("")
    be = i4["hysteresis_breakeven_exploratory"]
    lines.append(f"迟滞方向（修正直觉）：每多等 1 根确认的迟到成本约 {lc['per_bar_late_cost_R']:.3f}R/笔真趋势单，须把误切概率压低约 {be['delay_2_bars']['required_miscut_rate_reduction_pp'] / 2:.0f} 个百分点才回本；多等 4 根需压低约 {be['delay_4_bars']['required_miscut_rate_reduction_pp']:.0f} 个百分点——在现行误切占比 {fp(mc['full_sample']['whipsaw_share'])} 下靠加长等待回本不现实。量化结论是：接管侧不靠「慢认」加等待、靠换触发（V2-C 以结构延续触发替代确认后追价，绕开 {f3(lc['delta_net_R']['mean'])}R/笔的迟到成本主体）；静默侧「快关」的依据不在本代价比、而在项 2 的 fade 期望（转换段逆势单均值约 −2R 量级、滞后窗 LC 门控单 {f3(i2['lag_window_counter_trades']['cited_lc']['lc_gated_net_doubao']['mean'])}R/笔），关慢一根的暴露按逆势单期望计、远大于接管侧认慢一根的 {lc['per_bar_late_cost_R']:.3f}R。快关慢认的不对称成立，但慢认的正确形态是「换触发」而非「加等待」。边界声明：配对 Δ 的 A 侧以未来 TREND 确认为过滤（诊断口径），且 A/V1 止损距离不同（R 分母不同），Δ 只作代价比估计、不作落产证据；价格面改善（ATR0 单位）已单列。")
    lines.append("")

    # ---- 项 5 ----
    lines.append("## 5. V2-C 出场管理变体（TR48，口径 B；变体登记 +3）")
    lines.append("")
    lines.append("| 构造 | n | 合计R | 均值R [95%CI] | 胜率 | 均盈R | 均亏R | W365 n/均值 [CI] | OOS60 n/均值 |")
    lines.append("|---|---|---|---|---|---|---|---|---|")

    def row(name, scopes):
        f_, w_, o_ = scopes["full"], scopes["w365"], scopes["oos60"]
        return (f"| {name} | {f_['n']} | {f2(f_['sum'])} | {f3(f_['mean'])} {ci_s(f_['bootstrap']['mean_ci95'])} "
                f"| {fp(f_['win_rate'])} | {f3(f_['avg_win'])} | {f3(f_['avg_loss'])} "
                f"| {w_['n']}/{f3(w_['mean'])} {ci_s(w_['bootstrap']['mean_ci95'])} | {o_['n']}/{f3(o_['mean'])} |")

    lines.append(row("基线 V2-C（2R/趋势退出/96根）", i5["baseline_V2C"]["scopes"]))
    lines.append(row("E1 摆动 trail", i5["variants"]["E1"]["scopes"]))
    lines.append(row("E2 分批 1R/2R", i5["variants"]["E2"]["scopes"]))
    lines.append(row("E3 12根延续窗失效退出", i5["variants"]["E3"]["scopes"]))
    lines.append("")
    b = i5["baseline_V2C"]["scopes"]["full"]
    e1, e2, e3 = (i5["variants"][k]["scopes"]["full"] for k in ("E1", "E2", "E3"))
    lines.append(f"结论：基线合计 {f2(b['sum'])}R、均值 {f3(b['mean'])}R。E1（trail）全样本合计最高（{f2(e1['sum'])}R、均值 {f3(e1['mean'])}R，trail 止损出场 {i5['E1_diagnostic']['trail_stop_n']} 笔、均值 {f3(i5['E1_diagnostic']['trail_stop_net_b']['mean'])}R，取消 2R 目标后尾部由 trail 承接），但其 W365 均值 {f3(i5['variants']['E1']['scopes']['w365']['mean'])}R 低于基线 {f3(i5['baseline_V2C']['scopes']['w365']['mean'])}R 且 CI 跨零——E1 的增量集中在较早年份、近一年不占优。E2（分批）合计 {f2(e2['sum'])}R 与基线接近，但分布更稳：胜率 {fp(e2['win_rate'])}（基线 {fp(b['win_rate'])}）、均亏收窄至 {f3(e2['avg_loss'])}R，全样本 CI {ci_s(e2['bootstrap']['mean_ci95'])} 为四者最紧，且 W365 均值 CI 下限 {i5['variants']['E2']['scopes']['w365']['bootstrap']['mean_ci95'][0]:+.3f}R>0、OOS60 均值 {f3(i5['variants']['E2']['scopes']['oos60']['mean'])}R>0——E2 是本轮唯一在同一样本上同时满足 S2 三项读数形态的变体（探索性观察：同一样本选变体不构成 S2 证据，须前向影子裁决）。E3（延续窗）合计 {f2(e3['sum'])}R，增量仅 {f2(e3['sum'] - b['sum'])}R：窗口退出 {i5['E3_diagnostic']['n_window_exits']} 笔，E3 口径合计 {f2(i5['E3_diagnostic']['window_exit_net_b']['sum'])}R vs 同批交易基线口径 {f2(i5['E3_diagnostic']['same_trades_baseline_net_b']['sum'])}R（基线结局 {i5['E3_diagnostic']['same_trades_baseline_outcome_mix']}）——12 根/0.5R 窗口对 V2-C 近乎中性，被截断的慢热单在基线下本就多以小亏收场。排序建议（探索性）：E2 优先进前向影子（稳定性与 W365 形态），E1 次之（尾部价值待近一年数据验证），E3 不单独推进。结局分布：E1 {i5['variants']['E1']['outcome_mix']}；E2 {i5['variants']['E2']['outcome_mix']}；E3 {i5['variants']['E3']['outcome_mix']}。")
    lines.append("")

    # ---- 项 6 ----
    dw, rt, sw, df_ = i6["dwell"], i6["retrigger"], i6["switches"], i6["dwell_filter_impact_v2c"]
    lines.append("## 6. 引擎切换防抖动：接管层天然驻留（8 根约束不绑定），抖动在静默层")
    lines.append("")
    lines.append(f"结论：状态驻留——BREAKOUT 相位中位 {dw['breakout_phase_bars']['median']:.0f} 根、p10 {dw['breakout_phase_bars']['p10']:.0f} 根；TREND 驻留中位 {dw['trend_bars']['median']:.0f} 根、p10 {dw['trend_bars']['p10']:.0f} 根、p90 {dw['trend_bars']['p90']:.0f} 根；事件总长中位 {dw['total_event_bars']['median']:.0f} 根。再触发：EXPIRE 后 10 根内再 BREAKOUT 占 {fp(rt['expire_next_breakout_within10_rate'])}（n={rt['expire_n']}）；RECLAIM 家族后 10 根内反向 BREAKOUT 占 {fp(rt['reclaim_family_next_opposite_within10_rate'])}（n={rt['reclaim_family_n']}，RECLAIM-only {fp(rt['reclaim_only_next_opposite_within10_rate'])}）。无驻留约束时切换频率：BREAKOUT 切换约 {sw['breakout_switches_per_year']:.0f} 次/年、TREND 进入约 {sw['trend_entries_per_year']:.0f} 次/年（样本 {sw['sample_years']:.2f} 年，事件 {sw['n_events']} 个）；在前一 TREND 退出后 8 根内开启的事件占 {fp(sw['events_starting_within8_share'])}。")
    lines.append("")
    lines.append(f"最小驻留（TREND 退出后 8 根内不新开接管）对 V2-C 的影响：被滤 {df_['n_filtered']} 笔——8 根驻留对 V2-C 不构成约束。原因在触发结构：V2-C 入场距前一 TREND 退出根的距离中位 {df_['entry_minus_prev_trend_exit_bars']['median']:.0f} 根、p10 {df_['entry_minus_prev_trend_exit_bars']['p10']:.0f} 根、最小 {df_['entry_minus_prev_trend_exit_bars']['min']:.0f} 根（新事件开启→回踩确认 TREND→LH 摆动确认→破段极值的链条本身即内置 ≥8 根量级的天然驻留）。即接管层防抖动已由触发结构免费达成，8 根驻留零代价也零作用；抖动风险实际位于 BREAKOUT/静默层（约 {sw['breakout_switches_per_year']:.0f} 次/年切换、{fp(sw['events_starting_within8_share'])} 的事件在前 TREND 退出后 8 根内开启、RECLAIM 后反向再触发 {fp(rt['reclaim_family_next_opposite_within10_rate'])}），驻留约束应加在静默层切换与逆势新开上，而非接管层。驻留窗长度（4/12 根）未在本轮搜索（防过拟合，留前向影子）。")
    lines.append("")

    lines.append("## 附：口径与失败登记")
    lines.append("")
    lines.append("- 箱体 tr48；状态机 k=0.10、v=1.5（lag_sm_a.run_sm）；成本 B=(0.0011248+0.0001×hold_h/8)×entry/risk；双触仲裁同 takeover_v2（开盘越界先行、根内止损优先）。")
    lines.append("- Bootstrap：按 SM 事件聚类 B=5000、种子 20261206；项 4 配对 Δ 用逐对 bootstrap。W365/OOS60 按入场 close 切分（宇宙按合格时点），与 takeover_v2 一致。")
    lines.append("- 项 2 的 fade 为几何代理复算，LC 门控真实单引 lag_sm_a_results.json（orig 口径）并以 compute_lags 复算门响应统计核对；项 4 误切分段含事后量 cont，只作归因。")
    lines.append("- 项 5 变体登记 +3（E1/E2/E3）；E1 的 R 分母固定初始 risk，E2 余仓止损不移保本，E3 的 +0.5R 达标以根内极值触及计——三处口径选择已在 JSON definition 中显名。")
    fails = R["failures"]
    lines.append(f"- 失败登记：{len(fails)} 项" + (f"（{json.dumps(fails, ensure_ascii=False)[:800]}）" if fails else "（无）") + "。")
    lines.append("- 全部读数为探索性量化：同一样本内测量、未留未见段；任何落产动作须另行预注册＋前向影子。")
    with open(os.path.join(OUT_DIR, "blindspot_quant_report.md"), "w") as f:
        f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
