# -*- coding: utf-8 -*-
"""D0/D1/D2 三口径 G5 双基线 Δ 复算（回应豆包 §18.44 ②）"""
import csv, json, bisect, random, statistics
from pathlib import Path

ROOT=Path('/home/hatch/workspace/goals/goal-4/hidden_files/pa_review_20261204')
CACHE=ROOT/'section3_recalc/kline_cache'
COST=0.0011248

def load(sym):
    bars=[json.loads(l) for l in (CACHE/f"{sym}_1h.jsonl").read_text().splitlines() if l.strip()]
    bars.sort(key=lambda b:b['t']); return bars
B={s:load(s) for s in ('BTC_USDT','ETH_USDT')}
TS={k:[b['t'] for b in v] for k,v in B.items()}

def er_canonical(sym, entry_ts):
    bars=B[sym]; ts=TS[sym]
    hour=int(entry_ts)-(int(entry_ts)%3600)
    i=bisect.bisect_left(ts,hour)-1
    if i+1<48: return None
    seg=bars[i+1-48:i+1]; closes=[b['c'] for b in seg]
    path=sum(abs(closes[j]-closes[j-1]) for j in range(1,len(closes)))
    return abs(closes[-1]-closes[0])/path if path>0 else 0.0

led=[json.loads(l) for l in (ROOT/'section4_reflow/pkg/inbox/track_main/pa_signal_track.jsonl').read_text().splitlines() if l.strip()]
trades={int(r['idx']):r for r in csv.DictReader(open("/home/hatch/workspace/goals/goal-4/hidden_files/pa_range_governance_20261205/trades_181.csv"))}

recs=[]
for idx,x in enumerate(led):
    if idx not in trades: continue
    t=trades[idx]
    e=float(x['entry_fill'] or x['entry']); st=float(x['stop']); ts=float(x['entry_ts'])
    sym=x['sym'].replace('USDT','_USDT')
    er=er_canonical(sym,ts)
    dist=abs(e-st); pre=COST*e/dist
    recs.append(dict(idx=idx,sym=x['sym'],period=x['period'],er=er,
        is_range=(er is not None and er<=0.30),
        ledger_net=float(x['r_net']), ledger_reason=x['close_reason'],
        base_net=float(t['base_net']), base_reason=t['base_reason'],
        pre_cost=pre, dist_pct=dist/e*100))

rng=[z for z in recs if z['is_range']]
print(f"range n={len(rng)} all n={len(recs)}")
for i in (0,2,133,134):
    z=[r for r in recs if r['idx']==i]
    if z:
        z=z[0]
        print(f"idx{i}: in_range={z['is_range']} er={z['er'] if z['er'] is None else round(z['er'],3)} pre_cost={z['pre_cost']:.3f} dist%={z['dist_pct']:.3f} ledger {z['ledger_reason']} net{z['ledger_net']:+.3f} | replica {z['base_reason']} net{z['base_net']:+.3f} blocked035={z['pre_cost']>0.35}")
    else:
        print(f"idx{i}: not in settled set")

def boot(pairs,seed=20261205,B=4000):
    random.seed(seed); n=len(pairs); tots=[]
    for _ in range(B):
        tots.append(sum(pairs[random.randrange(n)] for _ in range(n)))
    tots.sort()
    return round(tots[int(0.025*B)],2), round(tots[int(0.975*B)],2)

D={'D0':set(),'D1':{2},'D2':{2,134}}
for name,drop in D.items():
    sub=[z for z in rng if z['idx'] not in drop]
    blk=[z for z in sub if z['pre_cost']>0.35]
    pR=[(-z['base_net'] if z['pre_cost']>0.35 else 0.0) for z in sub]
    pL=[(-z['ledger_net'] if z['pre_cost']>0.35 else 0.0) for z in sub]
    print(f"\n{name} (drop {sorted(drop) or 'none'}): range n={len(sub)} blocked={len(blk)}")
    print(f"  replica Δ={sum(pR):+.2f} CI{boot(pR)} | ledger Δ={sum(pL):+.2f} CI{boot(pL)}")
    print(f"  range net: replica {sum(z['base_net'] for z in sub):+.3f} ledger {sum(z['ledger_net'] for z in sub):+.3f}")

# D2 blocked list detail
sub=[z for z in rng if z['idx'] not in {2,134}]
print("\nD2 blocked list:")
for z in sorted([z for z in sub if z['pre_cost']>0.35], key=lambda z:z['idx']):
    print(f" idx{z['idx']} {z['sym']} {z['period']} pre={z['pre_cost']:.3f} ledger net{z['ledger_net']:+.3f} replica net{z['base_net']:+.3f}")
