# 复算校验：1pct 备忘逐笔表（14 唯一信号）→ 被拦/放行子集汇总
# 原始重构脚本未留存；本脚本以备忘逐笔表为输入，复算汇总数字供对表。
# 备忘原文：1pct闸风险反推对照_20261205.md（sha256 729cf5be…），重构校验 17/17 见备忘「方法与校验」。
ROWS=[
 # (触发UTC, 币/级别, 止损距%, 结果, R口径B, 硬闸)
 ("12-03 00:00","ETH 1H",0.776,"stop",-1.165,"放行"),
 ("12-03 04:30","BTC 15m",0.238,"t1",2.564,"放行"),
 ("12-03 05:00","ETH 15m",0.392,"t1",1.462,"放行"),
 ("12-03 05:00","BTC 1H",0.988,"no_fill",None,"—"),
 ("12-03 05:30","BTC 15m",1.838,"t1",1.939,"拦"),
 ("12-03 06:00","ETH 15m",1.349,"t1",1.917,"拦"),
 ("12-03 06:00","ETH 1H",4.010,"stop",-1.048,"拦"),
 ("12-03 06:00","BTC 1H",2.865,"t1",1.961,"拦"),  # 反推+保证金门口径下 margin_gated
 ("12-04 08:00","BTC 15m",1.141,"stop",-1.119,"拦"),
 ("12-04 18:15","BTC 15m",0.931,"t1",1.879,"放行"),
 ("12-04 19:00","BTC 1H",1.832,"t1",1.939,"拦"),
 ("12-04 20:30","ETH 15m",1.212,"stop",-1.113,"拦"),
 ("12-04 22:45","ETH 15m",2.308,"no_fill",None,"—"),
 ("12-04 23:00","ETH 1H",6.235,"在仓未结",None,"—"),
]
filled=[r for r in ROWS if r[4] is not None]
blocked=[r for r in filled if r[5]=="拦"]
passed=[r for r in filled if r[5]=="放行"]
def s(rows): return round(sum(r[4] for r in rows),3)
print(f"唯一信号 {len(ROWS)}，成交 {len(filled)}，no_fill {sum(1 for r in ROWS if r[3]=='no_fill')}，在仓 {sum(1 for r in ROWS if r[3]=='在仓未结')}")
print(f"被拦成交 n={len(blocked)} 合计 {s(blocked):+.3f}R 均值 {s(blocked)/len(blocked):+.3f}R/笔 胜 {sum(1 for r in blocked if r[4]>0)}")
print(f"放行成交 n={len(passed)} 合计 {s(passed):+.3f}R")
print(f"反推总 n={len(filled)} 合计 {s(filled):+.3f}R")
assert len(blocked)==7 and abs(s(blocked)-4.475)<0.002
assert len(passed)==4 and abs(s(passed)-4.740)<0.002
assert len(filled)==11 and abs(s(filled)-9.216)<0.002
print("校验通过：被拦 n=7/+4.475R，放行 n=4/+4.740R，反推 n=11/+9.216R")
