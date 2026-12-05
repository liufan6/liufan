#!/usr/bin/env python3
"""趋势 V2 对表对齐复算（豆包 §18.42）：
1) v1 三口径桥接 -403.13 / -259.60 / -275.34
2) E1/E2/E3 多重比较修正（Bonferroni）+ 配对 Δ
3) 多周期双反向 V2-C n/CI 补齐 + 门式否决代价复核
输出 transition_align_summary.json。种子 20261205，事件聚类 bootstrap B=5000。
"""
import csv, json, os, sys
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import blindspot_quant as BQ

rng = np.random.default_rng(20261205)
B = 5000

def boot(per_event_vals, alphas=(0.05,)):
    """per_event_vals: list over clusters (0 for no-fill). 返回 mean 与各 alpha CI。"""
    arr = np.asarray(per_event_vals, dtype=float)
    n = len(arr)
    idx = rng.integers(0, n, size=(B, n))
    means = arr[idx].mean(axis=1) * (n / max(1, int((arr != 0).sum()))) if False else None
    # mean over filled trades: cluster bootstrap on event sums / filled count resampled jointly
    filled = (arr != 0).astype(float)
    sums = arr[idx].sum(axis=1)
    cnts = filled[idx].sum(axis=1)
    m = sums / np.maximum(cnts, 1)
    out = {"mean": float(arr.sum() / max(1, int(filled.sum()))), "n_filled": int(filled.sum()), "n_clusters": n}
    for a in alphas:
        lo, hi = np.percentile(m, [100 * a / 2, 100 * (1 - a / 2)])
        out[f"ci_{a}"] = [float(lo), float(hi)]
    return out

def boot_paired(per_event_a, per_event_b, alphas=(0.05,)):
    a = np.asarray(per_event_a, dtype=float); b = np.asarray(per_event_b, dtype=float)
    d = a - b
    n = len(d)
    idx = rng.integers(0, n, size=(B, n))
    filled = ((a != 0) | (b != 0)).astype(float)
    m = d[idx].sum(axis=1) / np.maximum(filled[idx].sum(axis=1), 1)
    out = {"mean_diff": float(d.sum() / max(1, int(filled.sum()))), "sum_diff": float(d.sum()), "n_filled": int(filled.sum())}
    for al in alphas:
        lo, hi = np.percentile(m, [100 * al / 2, 100 * (1 - al / 2)])
        out[f"ci_{al}"] = [float(lo), float(hi)]
    return out

# ---------- 1) v1 三口径桥接 ----------
def read_csv(path):
    with open(path) as f:
        return list(csv.DictReader(f))

enr = read_csv(os.path.join(HERE, "takeover_trades_tr48_enriched.csv"))
orig = [r for r in enr if r["trend_entry_utc"] >= "2023-04-01" and r["trend_entry_utc"] <= "2026-12-04T11:30:00Z"]
# enriched 本身即 orig 窗（trend>=2023-04-01, 数据终点 2026-12-04T11:30Z）；以全表为准并核对
def s(rows, col): return float(sum(float(r[col]) for r in rows))
bridge = {
    "enriched_n": len(enr),
    "orig_filter_n": len(orig),
    "net_doubao_sum": s(enr, "net_doubao"),
    "net_b_sum": s(enr, "net_b"),
    "gross_sum": s(enr, "r_gross"),
    "cost_b_sum": s(enr, "cost_b"),
    "cost_doubao_implied": s(enr, "r_gross") - s(enr, "net_doubao"),
}
v1 = read_csv(os.path.join(HERE, "trades_tr48_V1.csv"))
bridge["v1_csv_n"] = len(v1)
bridge["v1_csv_net_b"] = s(v1, "net_b")
sub = [r for r in v1 if r["entry_close_utc"] >= "2023-04-01" and r["entry_close_utc"] <= "2026-12-04T11:30:00Z"]
pre = [r for r in v1 if r["entry_close_utc"] < "2023-04-01"]
tail = [r for r in v1 if r["entry_close_utc"] > "2026-12-04T11:30:00Z"]
bridge["v1_subset_orig_window"] = {"n": len(sub), "net_b": s(sub, "net_b")}
bridge["v1_pre_2023_04"] = {"n": len(pre), "net_b": s(pre, "net_b")}
bridge["v1_tail_after_1204_1130"] = {"n": len(tail), "net_b": s(tail, "net_b")}
bridge["cost_diff_143"] = bridge["cost_doubao_implied"] - bridge["cost_b_sum"]
bridge["sample_diff"] = bridge["v1_csv_net_b"] - bridge["net_b_sum"]
print("BRIDGE", json.dumps(bridge, ensure_ascii=False, indent=1))

# ---------- 2) E 变体多重比较 ----------
coin_data, _qa, END_MS = BQ.load_all()
trades, ev_by_id = BQ.build_trades(coin_data)
universe = BQ.trend_universe(coin_data)

# 复刻 item5 的逐笔结算，取 per-trade R
filled_c = [r for r in trades["V2-C"] if r["net_b"] is not None]
per_trade = {}
for r in filled_c:
    coin, ev = ev_by_id[r["sm_event_id"]]
    cd = coin_data[coin]; bars, A = cd["bars"], cd["A"]
    dn = r["dir"] == "DN"
    t = r["entry_idx"]; entry, stop, risk = r["entry"], r["stop"], r["risk"]
    exit_i = ev.get("exit_i")
    oc1, g1, x1 = BQ.settle_e1(bars, A, dn, t, entry, stop, risk, exit_i, r["swing_idx"])
    oc2, g2, x2, hold1 = BQ.settle_e2(bars, A, dn, t, entry, stop, risk, exit_i)
    oc3, g3, x3 = BQ.settle_e3(bars, A, dn, t, entry, stop, risk, exit_i)
    def net(g, xi, hold_h=None):
        if hold_h is None:
            hold_h = (xi - t) * 0.25
        return g - (0.0011248 + 0.0001 * hold_h / 8.0) * entry / risk
    e1 = (g1, x1); e3 = (g3, x3)
    hold2 = 0.5 * hold1 + 0.5 * (x2 - t) * 0.25 if hold1 is not None else (x2 - t) * 0.25
    e2 = (g2, x2, hold2)
    per_trade[r["sm_event_id"]] = {
        "entry_close_ms": r["entry_close_ms"], "base": r["net_b"],
        "E1": net(e1[0], e1[1]), "E2": net(e2[0], e2[1], e2[2]), "E3": net(e3[0], e3[1]),
    }

# 与登记值核对
for k in ("base", "E1", "E2", "E3"):
    tot = sum(v[k] for v in per_trade.values())
    print(f"CHECK {k} sum={tot:.4f} n={len(per_trade)}")

W365 = END_MS - 365 * 86400_000
OOS60 = END_MS - 60 * 86400_000
def per_event(scope_pred, key):
    vals = []
    for eid, tms in universe:
        if not scope_pred(tms):
            continue
        v = per_trade.get(eid)
        if v is not None and scope_pred(v["entry_close_ms"]):
            vals.append(v[key])
        else:
            vals.append(0.0)
    return vals

alphas = (0.05, 0.05/3, 0.05/4, 0.05/8)
with open(os.path.join(HERE, "per_trade_e_variants.csv"), "w", newline="") as f:
    w = csv.writer(f); w.writerow(["sm_event_id", "entry_close_ms", "base", "E1", "E2", "E3"])
    for eid in sorted(per_trade):
        v = per_trade[eid]
        w.writerow([eid, v["entry_close_ms"], v["base"], v["E1"], v["E2"], v["E3"]])
e_out = {}
for scope, pred in (("full", lambda ms: True), ("w365", lambda ms: ms > W365), ("oos60", lambda ms: ms > OOS60)):
    e_out[scope] = {}
    base_pe = per_event(pred, "base")
    for k in ("base", "E1", "E2", "E3"):
        pe = per_event(pred, k)
        e_out[scope][k] = boot(pe, alphas)
        if k != "base":
            e_out[scope][k + "_paired_vs_base"] = boot_paired(pe, base_pe, alphas)
print("E_OUT", json.dumps(e_out, ensure_ascii=False, indent=1))

# ---------- 3) 多周期双反向 CI + 否决代价复核 ----------
ev_class = {}
for coin in ("BTC", "ETH"):
    cd = coin_data[coin]
    for ev in cd["events"]:
        i0c = cd["bars"][ev["i0"]]["ts"] + BQ.TF15
        if i0c < BQ.SAMPLE_START:
            continue
        a1 = BQ.align_of(cd["t1d"][ev["i0"]], ev["dir"])
        a4 = BQ.align_of(cd["t4h"][ev["i0"]], ev["dir"])
        ev_class[BQ.ev_id(coin, ev)] = {"class3": BQ.class3(a1, a4), "trend": ev["trend_i"] is not None, "coin": coin}
mt = {}
for cl in ("resonance", "nonresonance", "reverse"):
    ids = [eid for eid, v in ev_class.items() if v["class3"] == cl]
    vals = [per_trade[eid]["base"] if eid in per_trade else 0.0 for eid in ids]
    mt[cl] = {"n_events": len(ids), "n_trend": sum(1 for eid in ids if ev_class[eid]["trend"]), **boot(vals, (0.05,))}
    mt[cl]["v2c_sum"] = float(sum(vals))
print("MT", json.dumps(mt, ensure_ascii=False, indent=1))

# 否决代价：LC 门未覆盖事件（lag_cat in observed/censored）复核 6941/+34.91
lags = []
for coin in ("BTC", "ETH"):
    cd = coin_data[coin]
    lags += BQ.L.compute_lags(coin, cd["bars"], cd["events"], cd["block_long"], cd["block_short"], "tr48")
lags = [r for r in lags if r["entry_close_ms"] >= BQ.SAMPLE_START]
unc = [r for r in lags if r["lag_cat"] in ("observed", "censored_event_end")]
unc_ids = {r["sm_event_id"] for r in unc}
veto = {
    "n_events_total": len(lags),
    "n_uncovered": len(unc),
    "n_uncovered_trend": sum(1 for r in unc if r["trend_i"] is not None),
    "v2c_sum_uncovered": float(sum(per_trade[e]["base"] for e in unc_ids if e in per_trade)),
    "v2c_n_uncovered": sum(1 for e in unc_ids if e in per_trade),
    "lag_cat_counts": {c: sum(1 for r in lags if r["lag_cat"] == c) for c in sorted({r["lag_cat"] for r in lags})},
}
print("VETO", json.dumps(veto, ensure_ascii=False, indent=1))

out = {"v1_bridge": bridge, "e_variants": e_out, "multitf": mt, "veto_cost": veto,
       "meta": {"B": B, "seed": 20261205, "end_ms": END_MS}}
json.dump(out, open(os.path.join(HERE, "transition_align_summary.json"), "w"), ensure_ascii=False, indent=1)
print("DONE")
