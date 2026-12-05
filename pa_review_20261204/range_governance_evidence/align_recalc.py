# -*- coding: utf-8 -*-
"""震荡治理包对齐复算: canonical ER (strictly closed 48x1h) + 双结算基线桥 + G5 双口径"""
import csv, json, bisect, random, statistics
from pathlib import Path
from collections import defaultdict

ROOT=Path('/home/hatch/workspace/goals/goal-4/hidden_files/pa_review_20261204')
CACHE=ROOT/'section3_recalc/kline_cache'
COST=0.0011248

def load(sym):
    bars=[json.loads(l) for l in (CACHE/f"{sym}_1h.jsonl").read_text().splitlines() if l.strip()]
    bars.sort(key=lambda b:b['t']); return bars
B={s:load(s) for s in ('BTC_USDT','ETH_USDT')}
TS={k:[b['t'] for b in v] for k,v in B.items()}

def er_canonical(sym, entry_ts):
    """入场小时之前已收盘48根1h: t < floor(entry_ts/3600)*3600 的最后48根"""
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
    dist=abs(e-st)
    pre=COST*e/dist
    import datetime
    month=datetime.datetime.fromtimestamp(ts, datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m")
    recs.append(dict(idx=idx,sym=x['sym'],period=x['period'],month=month,entry_ts=ts,
        er=er,is_range=(er is not None and er<=0.30),
        ledger_gross=float(x['r']),ledger_net=float(x['r_net']),ledger_cost=float(x['r'])-float(x['r_net']),
        ledger_reason=x['close_reason'],
        base_gross=float(t['base_gross']),base_cost=float(t['base_cost']),base_net=float(t['base_net']),
        base_reason=t['base_reason'],pre_cost=pre,dist_pct=dist/e*100,
        delay_s=float(t['delay_s']) if t['delay_s'] else None))

def agg(sub,prefix):
    g=sum(z[f'{prefix}_gross'] for z in sub); c=sum(z[f'{prefix}_cost'] for z in sub); n=sum(z[f'{prefix}_net'] for z in sub)
    return dict(n=len(sub),gross=round(g,3),cost=round(c,3),net=round(n,3))

rng=[z for z in recs if z['is_range']]
print("== canonical ER ==")
print("range n", len(rng), "all n", len(recs))
print("ledger range", agg(rng,'ledger'), " ledger all", agg(recs,'ledger'))
print("replica range", agg(rng,'base'), " replica all", agg(recs,'base'))
# win rates
for name,sub in [("range133",rng),("all154",recs)]:
    for p in ('ledger','base'):
        nets=[z[f'{p}_net'] for z in sub]
        w=[v for v in nets if v>0]; l=[v for v in nets if v<=0]
        print(name,p,f"winrate {len(w)/len(nets):.3f} avgwin {sum(w)/len(w):+.3f} avgloss {sum(l)/len(l):+.3f} exp {sum(nets)/len(nets):+.4f}")

print("\n== net bridge: replica - ledger ==")
diffs=[z for z in recs if z['ledger_reason']!=z['base_reason']]
same=[z for z in recs if z['ledger_reason']==z['base_reason']]
print(f"reason diff n={len(diffs)} sum(base_net-ledger_net)={sum(z['base_net']-z['ledger_net'] for z in diffs):+.3f}")
print(f"same reason n={len(same)} sum={sum(z['base_net']-z['ledger_net'] for z in same):+.3f}  (cost-formula/rounding only)")
print(f"total {sum(z['base_net']-z['ledger_net'] for z in recs):+.3f}")
# same-reason cost comparison: base_cost vs ledger_cost
cd=[z['base_cost']-z['ledger_cost'] for z in same]
print(f"same-reason cost diff (replica-ledger): mean {statistics.mean(cd):+.4f} median {statistics.median(cd):+.4f} min {min(cd):+.4f} max {max(cd):+.4f}")
# classify 30 diffs
from collections import Counter
print(Counter((z['ledger_reason'],z['base_reason']) for z in diffs))
for z in sorted(diffs,key=lambda z:z['idx']):
    print(f" idx{z['idx']} {z['month']} {z['sym']} {z['period']} ledger {z['ledger_reason']} net{z['ledger_net']:+.3f} -> replica {z['base_reason']} net{z['base_net']:+.3f} d={z['base_net']-z['ledger_net']:+.3f} range={z['is_range']}")

print("\n== G5 blocked (pre_cost>0.35) ==")
for name,sub in [("range133",rng),("all154",recs)]:
    blk=[z for z in sub if z['pre_cost']>0.35]
    print(name, f"blocked n={len(blk)} ledger gross {sum(z['ledger_gross'] for z in blk):+.3f} net {sum(z['ledger_net'] for z in blk):+.3f} | replica gross {sum(z['base_gross'] for z in blk):+.3f} cost {sum(z['base_cost'] for z in blk):.3f} net {sum(z['base_net'] for z in blk):+.3f}")
    print(f"  Delta(ledger basis)={-sum(z['ledger_net'] for z in blk):+.3f}  Delta(replica basis)={-sum(z['base_net'] for z in blk):+.3f}")
    for z in sorted(blk,key=lambda z:z['idx']):
        print(f"   idx{z['idx']} {z['month']} {z['sym']} {z['period']} dist%={z['dist_pct']:.3f} pre={z['pre_cost']:.3f} ledger {z['ledger_reason']} g{z['ledger_gross']:+.2f} n{z['ledger_net']:+.3f} | replica {z['base_reason']} g{z['base_gross']:+.2f} n{z['base_net']:+.3f}")

# bootstrap CI for G5 delta on replica range133 (paired: kept net - base net per trade, blocked contributes -base_net)
random.seed(20261205)
pairs=[(-z['base_net'] if z['pre_cost']>0.35 else 0.0) for z in rng]
def boot(pairs,B=4000):
    n=len(pairs); tots=[]
    for _ in range(B):
        tots.append(sum(pairs[random.randrange(n)] for _ in range(n)))
    tots.sort()
    return tots[int(0.025*B)], tots[int(0.975*B)]
print("\nG5 replica range133 delta", round(sum(pairs),3), "CI", [round(v,2) for v in boot(pairs)])
pairsL=[(-z['ledger_net'] if z['pre_cost']>0.35 else 0.0) for z in rng]
print("G5 ledger range133 delta", round(sum(pairsL),3), "CI", [round(v,2) for v in boot(pairsL)])
# dedup sensitivity: drop idx2 (dup of idx0 economics)
pairsD=[p for z,p in zip(rng,pairs) if z['idx']!=2]
print("G5 replica range133 dedup(drop idx2) delta", round(sum(pairsD),3), "CI", [round(v,2) for v in boot(pairsD)])

print("\n== monthly pre_cost distribution (all154) ==")
bym=defaultdict(list)
for z in recs: bym[z['month']].append(z)
for m in sorted(bym):
    sub=bym[m]; pres=sorted(z['pre_cost'] for z in sub); dists=sorted(z['dist_pct'] for z in sub)
    def q(v,p): return v[min(len(v)-1,int(p*len(v)))]
    print(f"{m} n={len(sub)} pre_cost max={pres[-1]:.3f} p90={q(pres,0.9):.3f} median={statistics.median(pres):.3f} | dist% min={dists[0]:.3f} median={statistics.median(dists):.3f} | blocked035={sum(1 for z in sub if z['pre_cost']>0.35)} blocked025={sum(1 for z in sub if z['pre_cost']>0.25)} blocked05={sum(1 for z in sub if z['pre_cost']>0.5)}")

print("\n== current-distribution recalibration candidates (Nov+Dec, range133) ==")
cur=[z for z in rng if z['month'] in ('2026-11','2026-12')]
print(f"n={len(cur)} ledger net {sum(z['ledger_net'] for z in cur):+.3f} replica net {sum(z['base_net'] for z in cur):+.3f}")
for th in (0.15,0.20,0.25,0.30,0.35):
    blk=[z for z in cur if z['pre_cost']>th]
    print(f" th={th}: blocked {len(blk)} ledgerDelta={-sum(z['ledger_net'] for z in blk):+.3f} replicaDelta={-sum(z['base_net'] for z in blk):+.3f}")

print("\n== delay_s ==")
ds=sorted(z['delay_s'] for z in recs if z['delay_s'] is not None)
print(f"n={len(ds)} median={statistics.median(ds):.1f} p90={ds[int(0.9*len(ds))]:.1f} max={ds[-1]:.1f} min={ds[0]:.1f}")
dsr=sorted(z['delay_s'] for z in rng if z['delay_s'] is not None)
print(f"range133 median={statistics.median(dsr):.1f} p90={dsr[int(0.9*len(dsr))]:.1f}")

# save
out=dict(range_n=len(rng),
  ledger_range=agg(rng,'ledger'), ledger_all=agg(recs,'ledger'),
  replica_range=agg(rng,'base'), replica_all=agg(recs,'base'),
  bridge_reason_diff_n=len(diffs),
  bridge_reason_diff_sum=round(sum(z['base_net']-z['ledger_net'] for z in diffs),3),
  bridge_same_sum=round(sum(z['base_net']-z['ledger_net'] for z in same),3))
json.dump(out, open('/tmp/range_align/align_summary.json','w'), indent=2, ensure_ascii=False)
print("\nsaved align_summary.json")
