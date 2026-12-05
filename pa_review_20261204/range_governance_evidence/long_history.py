# -*- coding: utf-8 -*-
"""长历史代理面: OKX 15m 2020-2026 机械区间fade基线 + 治理构造配对Δ (成本B)"""
import csv, json, datetime
from pathlib import Path
import numpy as np
OUT=Path('/home/hatch/workspace/goals/goal-4/hidden_files/pa_range_governance_20261205')
DATA=Path('/home/hatch/workspace/trading-system/code/data')
COST=0.0011248

def load(coin):
    rows={}
    for suf in ('v5_201912_202303','v6_202304_202611'):
        p=DATA/f"{coin}-USDT-SWAP_15m_{suf}.csv"
        for r in csv.DictReader(open(p)):
            rows[int(r['ts'])]=(float(r['o']),float(r['h']),float(r['l']),float(r['c']),float(r['vol']))
    ts=sorted(rows)
    a=np.array([rows[t] for t in ts])
    return np.array(ts),a[:,0],a[:,1],a[:,2],a[:,3],a[:,4]

def settle(side,entry,stop,tp1,tp2,H,L,C,start,max_hold=48):
    dist=abs(entry-stop)
    if dist<=0: return None
    r1=(tp1-entry)/dist if side=='long' else (entry-tp1)/dist
    r2=(tp2-entry)/dist if side=='long' else (entry-tp2)/dist
    hit=False; sc=stop
    end=min(len(C),start+max_hold)
    for k in range(start,end):
        sl=(L[k]<=sc) if side=='long' else (H[k]>=sc)
        t1=(H[k]>=tp1) if side=='long' else (L[k]<=tp1)
        t2=(H[k]>=tp2) if side=='long' else (L[k]<=tp2)
        if sl:
            gross=(0.5*r1+0.5*((sc-entry)/dist if side=='long' else (entry-sc)/dist)) if hit else -1.0
            reason='trail_stop' if hit else 'stop'; kk=k; break
        if t2 and r2>0:
            gross=0.5*r1+0.5*r2 if r1>0 else r2; reason='tp2'; kk=k; break
        if t1 and not hit and r1>0: hit=True; sc=entry
    else:
        kk=end-1; rem=(C[kk]-entry)/dist if side=='long' else (entry-C[kk])/dist
        gross=(0.5*r1+0.5*rem) if hit else rem; reason='timeout'
    hold_h=(kk-start+1)*0.25
    cost=(COST+0.0001*hold_h/8)*entry/dist
    return dict(gross=float(gross),net=float(gross-cost),cost_r=float(cost),reason=reason,exit_k=int(kk),exit_ts=int(TS_CUR[kk]))

def gen(coin):
    global TS_CUR
    ts,O,H,L,C,V=load(coin); TS_CUR=ts
    n=len(C)
    pc=np.concatenate([[C[0]],C[:-1]])
    tr=np.maximum(H-L,np.maximum(np.abs(H-pc),np.abs(L-pc)))
    cs=np.concatenate([[0],np.cumsum(tr)]); atr=np.full(n,np.nan); atr[13:]=(cs[14:]-cs[:-14])/14
    trades=[]; busy_until=-1
    for i in range(720,n-50):
        if i<=busy_until: continue
        lo=L[i-48:i].min(); hi=H[i-48:i].max(); w=hi-lo; a=atr[i]
        if not (a>0) or w<1.5*a: continue
        seg=C[i-48:i]; path=np.abs(np.diff(seg)).sum(); er=abs(seg[-1]-seg[0])/path if path>0 else 1
        if er>0.30: continue
        side=None
        if L[i]<=lo+0.1*a and C[i]>lo and C[i]<lo+0.35*w: side='long'
        elif H[i]>=hi-0.1*a and C[i]<hi and C[i]>hi-0.35*w: side='short'
        if not side: continue
        entry=C[i]; mid=(hi+lo)/2
        if side=='long': stop=lo-0.35*a; tp1=mid; tp2=hi-0.1*a
        else: stop=hi+0.35*a; tp1=mid; tp2=lo+0.1*a
        base=settle(side,entry,stop,tp1,tp2,H,L,C,i+1)
        if not base: continue
        # context
        lo4=L[i-480:i].min(); hi4=H[i-480:i].max(); pos4=(entry-lo4)/(hi4-lo4) if hi4>lo4 else .5
        aligned=(side=='long' and pos4<0.35) or (side=='short' and pos4>0.65)
        conflict=(side=='long' and pos4>0.75) or (side=='short' and pos4<0.25)
        atrw=atr[i-720:i]; atrw=atrw[~np.isnan(atrw)]; volpct=float((atrw<=a).mean()) if len(atrw) else None
        exante_cost=COST*entry/abs(entry-stop)
        # G1 reclaim replacement: sweep beyond edge then close back >=lo (long) within 12
        g1=None
        edge=lo if side=='long' else hi; ext=None; sk=None
        for k in range(i+1,min(i+25,n)):
            swept=(L[k]<=edge) if side=='long' else (H[k]>=edge)
            if swept: ext=L[k] if side=='long' else H[k]; sk=k; break
        if sk is not None:
            for k in range(sk,min(sk+13,n)):
                ext=min(ext,L[k]) if side=='long' else max(ext,H[k])
                rec=(C[k]>=edge) if side=='long' else (C[k]<=edge)
                if rec:
                    e2=C[k]; s2=ext-0.1*a if side=='long' else ext+0.1*a
                    if abs(e2-s2)>0: g1=settle(side,e2,s2,tp1,tp2,H,L,C,k+1)
                    break
        # G1b widen 0.5ATR
        s_w=stop-0.5*a if side=='long' else stop+0.5*a
        g1b=settle(side,entry,s_w,tp1,tp2,H,L,C,i+1)
        # G1R re-entry after stop
        re_net=0.0
        if base['reason']=='stop':
            ext=stop
            for k in range(base['exit_k'],min(base['exit_k']+13,n)):
                ext=min(ext,L[k]) if side=='long' else max(ext,H[k])
                rec=(C[k]>=entry) if side=='long' else (C[k]<=entry)
                if rec and k>base['exit_k']:
                    e2=C[k]; s2=ext-0.1*a if side=='long' else ext+0.1*a
                    o=settle(side,e2,s2,tp1,tp2,H,L,C,k+1) if abs(e2-s2)>0 else None
                    if o: re_net=o['net']
                    break
        trades.append(dict(coin=coin,side=side,ts=int(ts[i]),year=datetime.datetime.utcfromtimestamp(ts[i]/1000).year,
            entry=float(entry),stop=float(stop),dist=float(abs(entry-stop)),atr=float(a),pos4=float(pos4),aligned=bool(aligned),conflict=bool(conflict),
            volpct=volpct,exante_cost=float(exante_cost),base=base,g1=g1,g1b=g1b,g1r_net=float(base['net']+re_net)))
        busy_until=base['exit_k']
    return trades

def metrics(items):
    taken=[x for x in items if x['taken']]; nets=[x['net'] for x in taken]
    wins=[x for x in nets if x>0]; losses=[x for x in nets if x<=0]
    eq=peak=mdd=0
    for x in sorted(items,key=lambda z:z['exit_ts']):
        eq+=x['net']; peak=max(peak,eq); mdd=min(mdd,eq-peak)
    return dict(n=len(taken),win_rate=len(wins)/len(nets) if nets else None,avg_win=sum(wins)/len(wins) if wins else None,
                avg_loss=sum(losses)/len(losses) if losses else None,net=sum(nets),exp=sum(nets)/len(nets) if nets else None,maxdd=mdd)
def boot(pairs,B=3000,seed=20261205):
    d=np.array(pairs,float); rng=np.random.default_rng(seed)
    s=d[rng.integers(0,len(d),size=(B,len(d)))].sum(axis=1)
    return dict(delta=float(d.sum()),ci95=[float(np.percentile(s,2.5)),float(np.percentile(s,97.5))],n=len(d))
def items(tr,kind):
    out=[]
    for t in tr:
        b=t['base']
        if kind=='base': out.append(dict(net=b['net'],taken=True,exit_ts=b['exit_ts']))
        elif kind=='g1':
            g=t['g1']; out.append(dict(net=g['net'] if g else 0.0,taken=g is not None,exit_ts=g['exit_ts'] if g else b['exit_ts']))
        elif kind=='g1b':
            g=t['g1b']; out.append(dict(net=g['net'],taken=True,exit_ts=g['exit_ts']))
        elif kind=='g1r': out.append(dict(net=t['g1r_net'],taken=True,exit_ts=b['exit_ts']))
        elif kind=='g2':
            g=t['g1']; out.append(dict(net=0.5*b['net']+(0.5*g['net'] if g else 0.0),taken=True,exit_ts=b['exit_ts']))
        elif kind=='g3_aligned': out.append(dict(net=b['net'] if t['aligned'] else 0.0,taken=t['aligned'],exit_ts=b['exit_ts']))
        elif kind=='g3_noconflict': out.append(dict(net=0.0 if t['conflict'] else b['net'],taken=not t['conflict'],exit_ts=b['exit_ts']))
        elif kind=='g4_scale':
            w=0.25 if (t['volpct'] is not None and t['volpct']>=0.75) else 1.0
            out.append(dict(net=b['net']*w,taken=True,exit_ts=b['exit_ts']))
        elif kind=='g5_cost35': out.append(dict(net=b['net'] if t['exante_cost']<=0.35 else 0.0,taken=t['exante_cost']<=0.35,exit_ts=b['exit_ts']))
        elif kind=='g5_cost50': out.append(dict(net=b['net'] if t['exante_cost']<=0.5 else 0.0,taken=t['exante_cost']<=0.5,exit_ts=b['exit_ts']))
        elif kind=='g7': 
            k=t['aligned'] and t['exante_cost']<=0.35; out.append(dict(net=b['net'] if k else 0.0,taken=k,exit_ts=b['exit_ts']))
    return out
KINDS=['g1','g1b','g1r','g2','g3_aligned','g3_noconflict','g4_scale','g5_cost35','g5_cost50','g7']
alltr=[]
for coin in ('BTC','ETH'):
    tr=gen(coin); print(coin,len(tr)); alltr+=tr
def paired(tr,k):
    bi=items(tr,'base'); gi=items(tr,k)
    return dict(metrics=metrics(gi),boot=boot([g['net']-b['net'] for g,b in zip(gi,bi)]))
res=dict(n=len(alltr),base=metrics(items(alltr,'base')),gov={k:paired(alltr,k) for k in KINDS},years={})
for y in sorted(set(t['year'] for t in alltr)):
    s=[t for t in alltr if t['year']==y]
    res['years'][str(y)]=dict(base=metrics(items(s,'base')),**{k:paired(s,k)['boot'] for k in KINDS})
for coin in ('BTC','ETH'):
    s=[t for t in alltr if t['coin']==coin]
    res['years'][coin]=dict(base=metrics(items(s,'base')),**{k:paired(s,k)['boot'] for k in KINDS})
(OUT/'results_long.json').write_text(json.dumps(res,ensure_ascii=False,indent=1))
with open(OUT/'trades_long.csv','w',newline='') as f:
    w=csv.writer(f); w.writerow(['coin','side','ts','year','entry','dist','exante_cost','pos4','aligned','volpct','base_reason','base_net','g1_net','g1b_net','g1r_net'])
    for t in alltr: w.writerow([t['coin'],t['side'],t['ts'],t['year'],t['entry'],round(t['dist'],4),round(t['exante_cost'],4),round(t['pos4'],3),t['aligned'],t['volpct'],t['base']['reason'],round(t['base']['net'],4),(round(t['g1']['net'],4) if t['g1'] else ''),round(t['g1b']['net'],4),round(t['g1r_net'],4)])
print(json.dumps(res['base'],ensure_ascii=False))
for k,v in res['gov'].items(): print(k,round(v['boot']['delta'],2),[round(x,2) for x in v['boot']['ci95']],v['metrics']['n'],round(v['metrics']['net'],2))
for y,v in res['years'].items(): print(y,'base',round(v['base']['net'],1),v['base']['n'],'g5',round(v['g5_cost35']['delta'],1),'g3a',round(v['g3_aligned']['delta'],1),'g1',round(v['g1']['delta'],1),'g1r',round(v['g1r']['delta'],1))
