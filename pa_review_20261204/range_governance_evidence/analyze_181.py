# -*- coding: utf-8 -*-
"""PA独立版震荡损耗归因 + 治理构造配对回测（181账本, Gate K线, 成本口径B）"""
import json, bisect, math, random
from pathlib import Path
from collections import Counter, defaultdict
import numpy as np

ROOT=Path('/home/hatch/workspace/goals/goal-4/hidden_files/pa_review_20261204')
OUT=Path('/home/hatch/workspace/goals/goal-4/hidden_files/pa_range_governance_20261205')
LEDGER=ROOT/'section4_reflow/pkg/inbox/track_main/pa_signal_track.jsonl'
CACHE=ROOT/'section3_recalc/kline_cache'
COST=0.0011248
PER_H={'5m':5/60,'15m':0.25,'1h':1.0}

def load_bars(sym,tf):
    p=CACHE/f"{sym}_{tf}.jsonl"; bars=[]
    for ln in p.read_text().splitlines():
        if ln.strip(): bars.append(json.loads(ln))
    bars.sort(key=lambda b:b['t']); return bars
BARS={(s,t):load_bars(s,t) for s in ('BTC_USDT','ETH_USDT') for t in ('5m','15m','1h')}
TS={k:[b['t'] for b in v] for k,v in BARS.items()}

def atr14(bars,i):
    if i<14: return None
    trs=[]
    for j in range(i-13,i+1):
        h,l,pc=bars[j]['h'],bars[j]['l'],bars[j-1]['c']
        trs.append(max(h-l,abs(h-pc),abs(l-pc)))
    return sum(trs)/len(trs)

def swing_lo(bars,i,left=2,right=2,fb=15):
    for j in range(i-right,max(0,left)-1,-1):
        w=bars[j-left:j+right+1]
        if len(w)==left+right+1 and bars[j]['l']==min(x['l'] for x in w): return j
    lo=max(0,i-fb); seg=bars[lo:i+1]
    return lo+min(range(len(seg)),key=lambda k:seg[k]['l']) if seg else None
def swing_hi(bars,i,left=2,right=2,fb=15):
    for j in range(i-right,max(0,left)-1,-1):
        w=bars[j-left:j+right+1]
        if len(w)==left+right+1 and bars[j]['h']==max(x['h'] for x in w): return j
    lo=max(0,i-fb); seg=bars[lo:i+1]
    return lo+max(range(len(seg)),key=lambda k:seg[k]['h']) if seg else None

def trail_stop(cur,seq,side):
    a=atr14(seq,len(seq)-1)
    if not a: return cur,False
    buf=max(0.5*a,4.0)
    if side=='long':
        j=swing_lo(seq,len(seq)-1)
        if j is not None:
            ns=seq[j]['l']-buf
            if ns>cur: return ns,True
    else:
        j=swing_hi(seq,len(seq)-1)
        if j is not None:
            ns=seq[j]['h']+buf
            if ns<cur: return ns,True
    return cur,False

def settle(side,entry,stop,tp1,tp2,bars,period,splt=0.5):
    """bars: entry bar起的序列. 返回 gross/net(B)/reason/exit_idx/stop_idx"""
    dist=abs(entry-stop)
    if dist<=0 or not bars: return None
    r1=(tp1-entry)/dist if side=='long' else (entry-tp1)/dist
    r2=(tp2-entry)/dist if side=='long' else (entry-tp2)/dist
    tp1_hit=False; stop_cur=stop; seq=[]
    for k,b in enumerate(bars):
        seq.append(b)
        if tp1_hit:
            ns,mv=trail_stop(stop_cur,seq,side)
            if mv: stop_cur=ns
        sl=(b['l']<=stop_cur) if side=='long' else (b['h']>=stop_cur)
        t1=(b['h']>=tp1) if side=='long' else (b['l']<=tp1)
        t2=(b['h']>=tp2) if side=='long' else (b['l']<=tp2)
        if sl:
            if tp1_hit:
                rx=(stop_cur-entry)/dist if side=='long' else (entry-stop_cur)/dist
                gross=splt*r1+(1-splt)*rx; reason='trail_stop'
            else:
                gross=-1.0; reason='stop'
            return fin(gross,reason,k,b,entry,dist,period)
        if t2 and r2>0:
            gross=splt*r1+(1-splt)*r2 if r1>0 else r2
            return fin(gross,'tp2',k,b,entry,dist,period)
        if t1 and not tp1_hit and r1>0:
            tp1_hit=True; stop_cur=entry
    last=bars[-1]; rem=(last['c']-entry)/dist if side=='long' else (entry-last['c'])/dist
    gross=(splt*r1+(1-splt)*rem) if tp1_hit else rem
    return fin(gross,'timeout',len(bars)-1,last,entry,dist,period)

def fin(gross,reason,k,b,entry,dist,period):
    hold_h=(k+1)*PER_H[period]
    cost=(COST+0.0001*hold_h/8.0)*entry/dist
    return dict(gross_r=gross,net_r=gross-cost,cost_r=cost,reason=reason,exit_k=k,exit_ts=b['t'],hold_h=hold_h)

def ctx_1h(sym,entry_ts,side,entry):
    bars=BARS[(sym,'1h')]; ts=TS[(sym,'1h')]
    i=bisect.bisect_left(ts,int(entry_ts))-1  # last closed 1h before entry bar
    if i<180: return None
    seg=bars[i-47:i+1]; closes=[b['c'] for b in seg]
    path=sum(abs(closes[j]-closes[j-1]) for j in range(1,len(closes)))
    er=abs(closes[-1]-closes[0])/path if path>0 else 0
    hi=max(b['h'] for b in seg); lo=min(b['l'] for b in seg)
    pos=(entry-lo)/(hi-lo) if hi>lo else 0.5
    # 4h box: last 120 1h bars
    seg4=bars[i-119:i+1]; hi4=max(b['h'] for b in seg4); lo4=min(b['l'] for b in seg4)
    pos4=(entry-lo4)/(hi4-lo4) if hi4>lo4 else 0.5
    closes4=[b['c'] for b in seg4]; path4=sum(abs(closes4[j]-closes4[j-1]) for j in range(1,len(closes4)))
    er4=abs(closes4[-1]-closes4[0])/path4 if path4>0 else 0
    a=atr14(bars,i)
    atrs=[atr14(bars,j) for j in range(i-179,i+1)]; atrs=[x for x in atrs if x]
    volpct=sum(1 for x in atrs if x<=a)/len(atrs) if atrs and a else None
    edge_dist_atr=((entry-lo)/a if side=='long' else (hi-entry)/a) if a else None
    conflict=(side=='long' and pos4>0.75) or (side=='short' and pos4<0.25)
    aligned=(side=='long' and pos4<0.35) or (side=='short' and pos4>0.65)
    return dict(er48=er,pos48=pos,pos4=pos4,er4=er4,atr1h=a,volpct=volpct,edge_dist_atr=edge_dist_atr,
                is_range=er<=0.30,conflict=conflict,aligned=aligned,box_hi=hi,box_lo=lo)

def post_stop_attr(row,bars,idx0,base,atr_entry=None):
    side=row['side']; entry=float(row['entry']); stop=float(row['stop']); tp1=float(row['tp1']); tp2=float(row['tp2'])
    dist=abs(entry-stop); kstop=base['exit_k']
    a=atr_entry
    res=dict(sweep_r=None,sweep_atr=None,reclaim_k=None,reclaim_entry_k=None,inval_k=None,tp1_after=None,tp2_after=None,cls='na')
    if base['reason']!='stop': return res
    extreme=stop; reclaim_entry=None; inval=None; t1a=None; t2a=None
    for k in range(kstop, min(len(bars), kstop+49)):
        b=bars[k]
        if side=='long':
            extreme=min(extreme,b['l'])
            if inval is None and b['l']<=stop-dist: inval=k-kstop
            if reclaim_entry is None and b['c']>=entry: reclaim_entry=k-kstop
            if t1a is None and b['h']>=tp1: t1a=k-kstop
            if t2a is None and b['h']>=tp2: t2a=k-kstop
        else:
            extreme=max(extreme,b['h'])
            if inval is None and b['h']>=stop+dist: inval=k-kstop
            if reclaim_entry is None and b['c']<=entry: reclaim_entry=k-kstop
            if t1a is None and b['l']<=tp1: t1a=k-kstop
            if t2a is None and b['l']<=tp2: t2a=k-kstop
    sweep_r=abs(extreme-stop)/dist
    res.update(sweep_r=sweep_r,sweep_atr=(abs(extreme-stop)/a if a else None),reclaim_entry_k=reclaim_entry,inval_k=inval,tp1_after=t1a,tp2_after=t2a)
    if reclaim_entry is not None and reclaim_entry<=24 and (inval is None or reclaim_entry<inval):
        res['cls']='fake_sweep_reclaim'
    elif inval is not None and (reclaim_entry is None or inval<reclaim_entry):
        res['cls']='true_break'
    elif reclaim_entry is not None:
        res['cls']='late_reclaim'
    else:
        res['cls']='no_reclaim_48'
    return res

def reclaim_entry_trade(row,bars,idx0,win=12,reclaim_win=6,buf_atr=0.1,atr_entry=None):
    side=row['side']; entry=float(row['entry']); stop=float(row['stop']); tp1=float(row['tp1']); tp2=float(row['tp2'])
    period=row['period']; max_hold=int(row.get('max_hold') or 80)
    a=atr_entry or abs(entry-stop)*0.2
    sweep_ext=None; sweep_k=None
    for k in range(0,min(win,len(bars))):
        b=bars[k]
        swept=(b['l']<=stop) if side=='long' else (b['h']>=stop)
        if swept:
            sweep_ext=b['l'] if side=='long' else b['h']; sweep_k=k; break
    if sweep_k is None: return None
    for k in range(sweep_k, min(sweep_k+reclaim_win+1,len(bars))):
        b=bars[k]
        if side=='long': sweep_ext=min(sweep_ext,b['l'])
        else: sweep_ext=max(sweep_ext,b['h'])
        rec=(b['c']>=entry) if side=='long' else (b['c']<=entry)
        if rec:
            e2=b['c']; s2=(sweep_ext-buf_atr*a) if side=='long' else (sweep_ext+buf_atr*a)
            if abs(e2-s2)<=0: return None
            t1=tp1 if ((tp1>e2) if side=='long' else (tp1<e2)) else e2+(abs(e2-s2) if side=='long' else -abs(e2-s2))
            t2=tp2 if ((tp2>e2) if side=='long' else (tp2<e2)) else e2+(2*abs(e2-s2) if side=='long' else -2*abs(e2-s2))
            out=settle(side,e2,s2,t1,t2,bars[k:k+max_hold],period)
            if out: out.update(entry_k=k,entry_px=e2,stop_px=s2)
            return out
    return None

def metrics(items):
    # items: list of dict net (weighted contribution), taken bool, exit_ts
    taken=[x for x in items if x['taken']]
    nets=[x['net'] for x in taken]
    wins=[x for x in nets if x>0]; losses=[x for x in nets if x<=0]
    # maxDD by exit time on contributions (all items incl zeros ordered)
    eq=0; peak=0; mdd=0
    for x in sorted(items,key=lambda z:(z['exit_ts'] or 0)):
        eq+=x['net']; peak=max(peak,eq); mdd=min(mdd,eq-peak)
    return dict(n_taken=len(taken),win_rate=(len(wins)/len(nets) if nets else None),
        avg_win=(sum(wins)/len(wins) if wins else None),avg_loss=(sum(losses)/len(losses) if losses else None),
        net=sum(nets),exp=(sum(nets)/len(nets) if nets else None),maxdd=mdd)

def boot_delta(pairs,B=4000,seed=20261205):
    # pairs: (gov_net - base_net) per universe trade
    d=np.array(pairs,dtype=float)
    if len(d)==0: return None
    rng=np.random.default_rng(seed)
    idx=rng.integers(0,len(d),size=(B,len(d)))
    sums=d[idx].sum(axis=1)
    return dict(delta=float(d.sum()),ci95=[float(np.percentile(sums,2.5)),float(np.percentile(sums,97.5))],
                mean=float(d.mean()),n=len(d))

rows=[json.loads(l) for l in LEDGER.read_text().splitlines() if l.strip()]
trades=[]
for ri,row in enumerate(rows):
    sym='BTC_USDT' if row['sym']=='BTCUSDT' else 'ETH_USDT'
    period=row['period']; bars_all=BARS[(sym,period)]; ts=TS[(sym,period)]
    ets=row.get('entry_ts')
    rec=dict(idx=ri,sym=row['sym'],side=row['side'],period=period,engine=row.get('engine'),verdict=row.get('verdict'),
             entry_ts=ets,ledger_r=row.get('r'),ledger_r_net=row.get('r_net'),ledger_reason=row.get('close_reason'),
             entry=float(row['entry']),stop=float(row['stop']),tp1=float(row['tp1']),tp2=float(row['tp2']),
             delay_s=(float(ets)-float(row['ts'])) if ets and row.get('ts') else None)
    if not ets:
        rec['avail']=False; trades.append(rec); continue
    i0=bisect.bisect_left(ts,int(ets))
    if i0>=len(bars_all):
        rec['avail']=False; trades.append(rec); continue
    max_hold=int(row.get('max_hold') or 80)
    bars=bars_all[i0:i0+max_hold+60]
    base=settle(row['side'],rec['entry'],rec['stop'],rec['tp1'],rec['tp2'],bars[:max_hold],period)
    rec['avail']=base is not None
    if base:
        rec['base']=base
        rec['ctx']=ctx_1h(sym,ets,row['side'],rec['entry'])
        rec['attr']=post_stop_attr(row,bars,i0,base,atr14(bars_all,i0)) if base['reason']=='stop' else None
        # G1 reclaim
        g1=reclaim_entry_trade(row,bars,i0,atr_entry=atr14(bars_all,i0))
        rec['g1']=g1
        # G1b buffer widen 0.5ATR
        a=atr14(bars_all,i0) or abs(rec['entry']-rec['stop'])*0.2
        s_w=(rec['stop']-0.5*a) if row['side']=='long' else (rec['stop']+0.5*a)
        rec['g1b']=settle(row['side'],rec['entry'],s_w,rec['tp1'],rec['tp2'],bars[:max_hold],period)
        # G2 split: 50% base + 50% (reclaim else momentum confirm +0.5R close within 12)
        t2net=None; t2taken=False; t2exit=None
        if g1:
            t2net=g1['net_r']; t2taken=True; t2exit=g1['exit_ts']
        else:
            dist=abs(rec['entry']-rec['stop'])
            for k in range(0,min(12,len(bars))):
                b=bars[k]
                conf=(b['c']>=rec['entry']+0.5*dist) if row['side']=='long' else (b['c']<=rec['entry']-0.5*dist)
                if conf:
                    o=settle(row['side'],b['c'],rec['stop'],rec['tp1'],rec['tp2'],bars[k:k+max_hold],period)
                    if o: t2net=o['net_r']; t2taken=True; t2exit=o['exit_ts']
                    break
        rec['g2']=dict(net_r=0.5*base['net_r']+(0.5*t2net if t2taken else 0.0),taken=True,
                       exit_ts=max(base['exit_ts'],t2exit or 0),t2taken=t2taken)
        # G1 sensitivity: wider reclaim window
        rec['g1w12']=reclaim_entry_trade(row,bars,i0,win=24,reclaim_win=12,atr_entry=atr14(bars_all,i0))
        # G1R re-entry: base trade; if stopped, reclaim within 12 bars after stop -> re-enter once at reclaim close, stop=sweep extreme-0.1ATR, targets original
        re_net=None; re_exit=None
        if base['reason']=='stop':
            a2=atr14(bars_all,i0) or abs(rec['entry']-rec['stop'])*0.2
            kstop=base['exit_k']; ext=rec['stop']
            for k in range(kstop, min(len(bars),kstop+13)):
                b=bars[k]
                ext=min(ext,b['l']) if row['side']=='long' else max(ext,b['h'])
                rec_ok=(b['c']>=rec['entry']) if row['side']=='long' else (b['c']<=rec['entry'])
                if rec_ok and k>kstop:
                    e2=b['c']; s2=(ext-0.1*a2) if row['side']=='long' else (ext+0.1*a2)
                    if abs(e2-s2)>0:
                        t1=rec['tp1'] if ((rec['tp1']>e2) if row['side']=='long' else (rec['tp1']<e2)) else e2+(abs(e2-s2) if row['side']=='long' else -abs(e2-s2))
                        t2=rec['tp2'] if ((rec['tp2']>e2) if row['side']=='long' else (rec['tp2']<e2)) else e2+(2*abs(e2-s2) if row['side']=='long' else -2*abs(e2-s2))
                        o=settle(row['side'],e2,s2,t1,t2,bars[k:k+max_hold],period)
                        if o: re_net=o['net_r']; re_exit=o['exit_ts']
                    break
        rec['g1r']=dict(net_r=base['net_r']+(re_net if re_net is not None else 0.0),taken=True,
                        exit_ts=max(base['exit_ts'],re_exit or 0),re_taken=re_net is not None)
    trades.append(rec)

avail=[t for t in trades if t.get('avail') and t.get('base')]
def universe(sub):
    return sub
def items_for(sub,kind):
    out=[]
    for t in sub:
        b=t['base']; ctx=t.get('ctx') or {}
        if kind=='base': out.append(dict(net=b['net_r'],taken=True,exit_ts=b['exit_ts']))
        elif kind=='g1':
            g=t.get('g1'); out.append(dict(net=(g['net_r'] if g else 0.0),taken=g is not None,exit_ts=(g['exit_ts'] if g else b['exit_ts'])))
        elif kind=='g1b':
            g=t.get('g1b'); out.append(dict(net=(g['net_r'] if g else 0.0),taken=g is not None,exit_ts=(g['exit_ts'] if g else b['exit_ts'])))
        elif kind=='g2':
            g=t['g2']; out.append(dict(net=g['net_r'],taken=True,exit_ts=g['exit_ts']))
        elif kind=='g3_noconflict':
            keep=not ctx.get('conflict',False)
            out.append(dict(net=(b['net_r'] if keep else 0.0),taken=keep,exit_ts=b['exit_ts']))
        elif kind=='g3_aligned':
            keep=bool(ctx.get('aligned',False))
            out.append(dict(net=(b['net_r'] if keep else 0.0),taken=keep,exit_ts=b['exit_ts']))
        elif kind=='g4_scale':
            vp=ctx.get('volpct'); w=0.25 if (vp is not None and vp>=0.75) else 1.0
            out.append(dict(net=b['net_r']*w,taken=True,exit_ts=b['exit_ts'],w=w))
        elif kind=='g4_silence':
            vp=ctx.get('volpct'); keep=not (vp is not None and vp>=0.85)
            out.append(dict(net=(b['net_r'] if keep else 0.0),taken=keep,exit_ts=b['exit_ts']))
        elif kind=='g1w12':
            g=t.get('g1w12'); out.append(dict(net=(g['net_r'] if g else 0.0),taken=g is not None,exit_ts=(g['exit_ts'] if g else b['exit_ts'])))
        elif kind=='g1r':
            g=t['g1r']; out.append(dict(net=g['net_r'],taken=True,exit_ts=g['exit_ts']))
        elif kind=='g5_costskip':
            keep=b['cost_r']<=0.5
            out.append(dict(net=(b['net_r'] if keep else 0.0),taken=keep,exit_ts=b['exit_ts']))
        elif kind=='g5_costskip35':
            keep=b['cost_r']<=0.35
            out.append(dict(net=(b['net_r'] if keep else 0.0),taken=keep,exit_ts=b['exit_ts']))
        elif kind=='g6_aligned_reentry':
            keep=bool(ctx.get('aligned',False)); g=t['g1r']
            out.append(dict(net=(g['net_r'] if keep else 0.0),taken=keep,exit_ts=g['exit_ts']))
        elif kind=='g7_aligned_cost':
            keep=bool(ctx.get('aligned',False)) and b['cost_r']<=0.5
            out.append(dict(net=(b['net_r'] if keep else 0.0),taken=keep,exit_ts=b['exit_ts']))
    return out

def paired(sub,kind):
    bi=items_for(sub,'base'); gi=items_for(sub,kind)
    pairs=[g['net']-b['net'] for g,b in zip(gi,bi)]
    return dict(metrics=metrics(gi),boot=boot_delta(pairs))

range_sub=[t for t in avail if (t.get('ctx') or {}).get('is_range')]
KINDS=['g1','g1b','g1w12','g1r','g2','g3_noconflict','g3_aligned','g4_scale','g4_silence','g5_costskip','g5_costskip35','g6_aligned_reentry','g7_aligned_cost']
res=dict(
  n_total=len(rows),n_avail=len(avail),n_range=len(range_sub),
  ledger_net_all=sum(t['ledger_r_net'] or 0 for t in trades),
  ledger_net_avail=sum(t['ledger_r_net'] or 0 for t in avail),
  base_all=metrics(items_for(avail,'base')),base_range=metrics(items_for(range_sub,'base')),
  gov_all={k:paired(avail,k) for k in KINDS},gov_range={k:paired(range_sub,k) for k in KINDS},
)
# buckets
def month(t):
    import datetime; return datetime.datetime.utcfromtimestamp(t['entry_ts']).strftime('%Y-%m')
res['buckets']={}
for name,sub in [('range',range_sub),('all',avail)]:
    res['buckets'][name]={}
    for m in sorted(set(month(t) for t in sub)):
        s=[t for t in sub if month(t)==m]
        res['buckets'][name][m]=dict(base=metrics(items_for(s,'base')),**{k:paired(s,k)['boot'] for k in KINDS})
    for coin in ('BTCUSDT','ETHUSDT'):
        s=[t for t in sub if t['sym']==coin]
        res['buckets'][name][coin]=dict(base=metrics(items_for(s,'base')),**{k:paired(s,k)['boot'] for k in KINDS})
    for sd in ('long','short'):
        s=[t for t in sub if t['side']==sd]
        res['buckets'][name][sd]=dict(base=metrics(items_for(s,'base')),**{k:paired(s,k)['boot'] for k in KINDS})

# attribution
stops=[t for t in avail if t['base']['reason']=='stop']
stops_r=[t for t in stops if (t.get('ctx') or {}).get('is_range')]
def attr_summary(sub):
    cls=Counter(t['attr']['cls'] for t in sub)
    sw=[t['attr']['sweep_r'] for t in sub if t['attr']['sweep_r'] is not None]
    swa=[t['attr']['sweep_atr'] for t in sub if t['attr']['sweep_atr'] is not None]
    rec=[t['attr']['reclaim_entry_k'] for t in sub if t['attr']['reclaim_entry_k'] is not None]
    def q(v,p): return float(np.percentile(v,p)) if v else None
    return dict(n=len(sub),cls=dict(cls),
      sweep_r=dict(p25=q(sw,25),med=q(sw,50),p75=q(sw,75),p90=q(sw,90)),
      sweep_atr=dict(med=q(swa,50),p75=q(swa,75),p90=q(swa,90)),
      reclaim_k=dict(med=q(rec,50),p75=q(rec,75),n=len(rec)),
      tp2_after_n=sum(1 for t in sub if t['attr']['tp2_after'] is not None),
      edge_dist_atr_med=q([t['ctx']['edge_dist_atr'] for t in sub if t.get('ctx') and t['ctx']['edge_dist_atr'] is not None],50),
      delay_s_med=q([t['delay_s'] for t in sub if t['delay_s'] is not None],50),
      conflict_n=sum(1 for t in sub if (t.get('ctx') or {}).get('conflict')),
      net_ledger=sum(t['ledger_r_net'] or 0 for t in sub),net_base=sum(t['base']['net_r'] for t in sub))
res['attr_all_stops']=attr_summary(stops); res['attr_range_stops']=attr_summary(stops_r)
res['ledger_stop_n']=sum(1 for t in trades if t['ledger_reason']=='stop')
res['sim_vs_ledger_reason']={f"{k[0]}|{k[1]}":v for k,v in Counter((t['ledger_reason'],t['base']['reason']) for t in avail).items()}
# cost decomposition range
res['range_cost']=dict(gross=sum(t['base']['gross_r'] for t in range_sub),cost=sum(t['base']['cost_r'] for t in range_sub),
                       net=sum(t['base']['net_r'] for t in range_sub))
res['all_cost']=dict(gross=sum(t['base']['gross_r'] for t in avail),cost=sum(t['base']['cost_r'] for t in avail),
                     net=sum(t['base']['net_r'] for t in avail))
(OUT/'results_181.json').write_text(json.dumps(res,ensure_ascii=False,indent=1,default=str))
# per-trade csv
import csv
with open(OUT/'trades_181.csv','w',newline='') as f:
    w=csv.writer(f); w.writerow(['idx','sym','side','period','entry_ts','is_range','er48','pos4','volpct','conflict','aligned','edge_dist_atr','delay_s','ledger_reason','ledger_r_net','base_reason','base_gross','base_cost','base_net','attr_cls','sweep_r','reclaim_k','g1_net','g1b_net','g2_net'])
    for t in avail:
        c=t.get('ctx') or {}; a=t.get('attr') or {}
        w.writerow([t['idx'],t['sym'],t['side'],t['period'],t['entry_ts'],c.get('is_range'),c.get('er48'),c.get('pos4'),c.get('volpct'),c.get('conflict'),c.get('aligned'),c.get('edge_dist_atr'),t['delay_s'],t['ledger_reason'],t['ledger_r_net'],t['base']['reason'],round(t['base']['gross_r'],4),round(t['base']['cost_r'],4),round(t['base']['net_r'],4),a.get('cls'),a.get('sweep_r'),a.get('reclaim_entry_k'),(round(t['g1']['net_r'],4) if t.get('g1') else ''),round(t['g1b']['net_r'],4),round(t['g2']['net_r'],4)])
print(json.dumps({k:res[k] for k in ('n_total','n_avail','n_range','base_all','base_range','attr_all_stops','attr_range_stops','range_cost','all_cost')},ensure_ascii=False,indent=1))
for scope in ('gov_range','gov_all'):
    print(scope)
    for k,v in res[scope].items(): print(k, round(v['boot']['delta'],2), [round(x,2) for x in v['boot']['ci95']], v['metrics']['n_taken'], round(v['metrics']['net'],2))
