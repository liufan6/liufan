import json,datetime,os
KL="/tmp/s1847/replay/kline"
def load(sym,tf):
    rows=[]
    with open(f"{KL}/{sym}_{tf}.jsonl") as f:
        for line in f: rows.append(json.loads(line))
    return rows
TFSEC={"5m":300,"15m":900,"1h":3600,"4h":14400}
# (CST first detect, sym, tf, side, stop_pct, px_first)
SIGS=[
 ("2026-11-27 17:05:21","ETH","1h","SHORT",1.51,1731.09),
 ("2026-11-27 23:30:57","ETH","5m","LONG",1.90,1663.33),
 ("2026-11-30 23:20:54","ETH","15m","LONG",1.04,1640.09),
 ("2026-12-01 04:20:22","ETH","5m","SHORT",1.18,1621.21),
 ("2026-12-01 23:30:40","ETH","15m","LONG",1.01,1696.33),
 ("2026-12-02 07:45:23","ETH","15m","LONG",1.07,1660.23),
 ("2026-12-02 16:01:00","BTC","4h","SHORT",1.65,60438.9),
 ("2026-12-03 16:45:49","BTC","5m","SHORT",1.03,56144.1),
 ("2026-12-03 17:16:17","BTC","5m","SHORT",1.26,55896.4),
 ("2026-12-04 17:35:43","BTC","5m","SHORT",1.07,50924.7),
]
COST=0.0011248
HORIZON_S=48*3600
def settle(bars, i0, entry, stop, side, target_r):
    risk=abs(entry-stop)
    tgt = entry + target_r*risk if side=="LONG" else entry - target_r*risk
    t_end = bars[i0]["t"]+HORIZON_S
    mfe=0.0; mae=0.0; pre_mfe=0.0
    outcome="timeout"; gross=None; bars_held=0
    for j in range(i0+1,len(bars)):
        b=bars[j]
        if b["t"]>t_end: break
        bars_held=j-i0
        if side=="LONG":
            fav=(b["h"]-entry)/risk; adv=(entry-b["l"])/risk
            hit_stop = b["l"]<=stop; hit_tgt = b["h"]>tgt
        else:
            fav=(entry-b["l"])/risk; adv=(b["h"]-entry)/risk
            hit_stop = b["h"]>=stop; hit_tgt = b["l"]<tgt
        mfe=max(mfe,fav); mae=max(mae,adv)
        if hit_stop:
            outcome="stop"; gross=-1.02; break
        pre_mfe=max(pre_mfe,fav)
        if hit_tgt:
            outcome=f"t{target_r}"; gross=target_r; break
    if gross is None:
        b=bars[min(i0+bars_held,len(bars)-1)]
        gross=((b["c"]-entry)/risk) if side=="LONG" else ((entry-b["c"])/risk)
        outcome="timeout"
    return outcome,gross,mfe,mae,pre_mfe,bars_held

results=[]
for cst,sym,tf,side,pct,px in SIGS:
    dt=datetime.datetime.strptime(cst,"%Y-%m-%d %H:%M:%S")-datetime.timedelta(hours=8)
    ts=int(dt.replace(tzinfo=datetime.timezone.utc).timestamp())
    bars=load(f"{sym}_USDT",tf)
    iv=TFSEC[tf]
    i0=None
    for i,b in enumerate(bars):
        if b["t"]<=ts<b["t"]+iv: i0=i; break
    assert i0 is not None, (cst,sym,tf)
    sb=bars[i0]
    px_in_bar = sb["l"]<=px<=sb["h"]
    # structural cross-check: implied stop vs prior 20-bar opposite extreme
    prior=bars[max(0,i0-20):i0+1]
    swing = max(b["h"] for b in prior) if side=="SHORT" else min(b["l"] for b in prior)
    row={"cst":cst,"utc":dt.strftime("%Y-%m-%d %H:%M"),"sym":sym,"tf":tf,"side":side,"stop_pct":pct,"px":px,
         "bar_close":sb["c"],"px_in_bar":px_in_bar,"px_vs_close_pct":round((px/sb["c"]-1)*100,3)}
    for variant,entry in [("A_px",px),("B_close",sb["c"])]:
        stop = entry*(1-pct/100) if side=="LONG" else entry*(1+pct/100)
        risk=abs(entry-stop)
        cost_r=COST*entry/risk
        o2,g2,mfe,mae,pre,bh=settle(bars,i0,entry,stop,side,2.0)
        o15,g15,_,_,_,_=settle(bars,i0,entry,stop,side,1.5)
        row[variant]={"entry":round(entry,2),"stop":round(stop,2),"cost_r":round(cost_r,4),
          "out_2R":o2,"net_2R_B":round(g2-cost_r,3),"net_2R_x15":round(g2-cost_r*1.5,3),
          "out_15R":o15,"net_15R_B":round(g15-cost_r,3),
          "mfe_r":round(mfe,2),"mae_r":round(mae,2),"pre_stop_mfe_r":round(pre,2),"bars_held":bh}
        if variant=="A_px":
            row["swing20"]=round(swing,2)
            row["stop_vs_swing_pct"]=round((stop/swing-1)*100,3)
    results.append(row)
    print(row["cst"],sym,tf,side,f"{pct}%","px_in_bar",px_in_bar,
          "A:",row["A_px"]["out_2R"],row["A_px"]["net_2R_B"],"MFE",row["A_px"]["mfe_r"],"MAE",row["A_px"]["mae_r"],
          "| B:",row["B_close"]["out_2R"],row["B_close"]["net_2R_B"],"| stop_vs_swing%",row["stop_vs_swing_pct"])
def agg(variant,key):
    s=sum(r[variant][key] for r in results); w=sum(1 for r in results if r[variant][key]>0)
    return round(s,3),w
print("AGG A_px 2R B:",agg("A_px","net_2R_B"),"x1.5:",agg("A_px","net_2R_x15"),"1.5R B:",agg("A_px","net_15R_B"))
print("AGG B_close 2R B:",agg("B_close","net_2R_B"),"x1.5:",agg("B_close","net_2R_x15"),"1.5R B:",agg("B_close","net_15R_B"))
with open("/tmp/s1847/replay/replay_results.json","w") as f: json.dump(results,f,ensure_ascii=False,indent=1)
