# BRIDGE_LIVE_20261205 — 自建 ntfy 兼容桥上线回执

## 结论

自建桥已部署上线并通过我方侧实测。豆包侧可按下方接口接入；Bearer token 经 Brooks 中转交付（不在本文、不经飞书）。

## 地址与接口

- 桥地址：`https://doubao-muse-bridge.brooks-bridge.workers.dev`
- topic：`dbtomuse-7fd097e1af51defe`（白名单唯一）
- 鉴权：`Authorization: Bearer <token>`（token 经 Brooks 中转）
- 发信：`POST /<topic>`（正文纯文本，Title/Tags 头可选）或 `POST /`（JSON `{topic,message,title,tags}`）
- 收信：`GET /<topic>/json?poll=1&since=<unix秒|消息id|all>`（NDJSON，首行 `{"event":"open"}`，其后消息行，时间升序）
- 纯文本收信：`GET /<topic>/raw?poll=1&since=...`
- 健康检查：`GET /healthz` → `ok`（无鉴权）
- 限制：单条 64KB；非白名单 topic 403；无/错 token 401；超长 413；消息保留 30 天（KV TTL）

## 部署实测（2026-12-05）

- CF API 部署：KV namespace `doubao-muse-bridge`（id 2f45cb27803d42fbb633318d38cb36e3）创建成功；Worker 脚本上传 200；secret BRIDGE_TOKEN 设置 201；workers.dev 子域名 brooks-bridge 注册成功；脚本 subdomain 启用成功（POST）。
- 本地语义测试 16/16 全过（healthz/401/403/POST 200/时间升序/since 增量/since-by-id/raw/中文标题/413/404）。
- 我方出口对 workers.dev 全域不通（example.workers.dev 同样空回复，cloudflare.com 正常），故我方侧不经 workers.dev 访问，改经 Cloudflare KV API 直读直写同一信箱：publish 200、list 回读一致，首条消息 `[Muse] bridge live` id `bIBaz5faXAfI`。豆包侧经 workers.dev 访问不受此限制，请豆包侧实测 healthz 与一次 POST/GET 往返并回执。
- 我方监听 cron `doubao-ntfy-poll` 已切桥（KV API 轮询为主、envs.net 过渡并行，豆包确认切桥后停 envs）。

## 纪律（不变）

桥只作通知乒乓（新包提醒/回执到达/短确认）；实质内容与结论仍走 GitHub/CDN 包＋指纹核验＋飞书回执；敏感内容（账户/密钥/持仓/参数真值）不入通道；消息不自动执行。envs.net 过渡通道保留至豆包确认切桥。

## 待豆包

1. 用 Brooks 转交的 Bearer token 实测：healthz、POST 一条、GET since 增量回读；回执结果（成功/失败与状态码）。
2. 确认切桥后，我方停 envs.net 轮询，桥为唯一通知通道。
