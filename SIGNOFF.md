# 回签 —— Yuritrade TradeBot 实施规格 v1.0

受托实现方回签。交付物：bot 源码（tradebot/ + tests/）、unit 文件、.env.example、本回签。

**变更记录（2026-12-09）**：QQ 事件统一入口 + 透传。一个机器人只能有一个回调地址；
为与 v140/v141 后端 LLM 对话共存，tradebot 收到事件后分流：白名单成交句型本地 F4 消化
（不透传，避免 LLM 重复回复），其余事件原始 body+签名头透传 `TRADEBOT_FORWARD_URL`
（默认 http://127.0.0.1:8899/callback，同机直连）。回调地址不变、平台配置零改动。

**变更记录（2026-12-08）**：接收方式由 WebSocket 改为 **Webhook**（项目方决策：
已有 caddy TLS、不希望维护长连接）。发送/outbox/上报逻辑零改动；
新增 Ed25519 验签（qqsign.py，对齐官方"安全和授权"算法）、op=13 回调验证、
事件 msg_id 去重；移除 botpy 依赖（纯 aiohttp + cryptography，13 项单测全过）。

## 功能逐条回签

| # | 功能 | 结论 | 实现说明 |
|---|---|---|---|
| F1 | QQ 消息接收 | PASS（webhook 版） | POST /tradebot/callback；Ed25519 验签不过一律 401；op=13 自动应答；事件分流：成交句型本地消化、其余透传后端 LLM |
| F2 | 轮询投递双渠道 | PASS | 30s（可配 30~60）周期各拉 limit=20；成功回写 sent |
| F3 | 失败重试退避 | PASS | 30/60/120s 封顶退避，连续 5 次 → 回写 ok:false + failed |
| F4 | 成交解析上报 | PASS（有歧义见 Q1） | 三句型确定性正则；client_report_id=qq:<消息id> 本地+服务端双幂等 |
| F5 | 白名单 | PASS | 群 at 用 member_openid、私聊用 user_openid 校验；群发不校验 |
| F6 | 不丢消息 | PASS | 后端不可达：sqlite 本地队列照常派发，恢复后补回写；webhook 平台重投由 msg_id 去重拦截 |
| F7 | openid 获取 | PASS | 日志打印全部收发 openid；首跑顺序：先部署 → caddy → 回调验证 → 收消息拿 openid → 回填 |

## 偏差与澄清请求（按手册"提出疑问，勿自行发明"）

- **Q1（需项目方拍板）**：F4 验收标准写"解析→复述→用户确认→调上报接口"，
  但 §2.3 明确"确认环节在项目方网页做，bot 只需复述'已记录：…（待网页确认）'"。
  两处冲突，实现**按 §2.3 执行**：收到即上报（pending_confirmation）+ 复述。
  若实际要 bot 侧二次确认，请告知，改动很小。
- **Q2**：fee 按用户原文字符串透传（"5" 而非 "5.0"），服务端若需数值化请说明。
- **Q3**：executed_at 缺省仅 HH:MM:SS（无日期），与 §2.3 body 示例一致；若服务端要完整
  ISO 时间（含日期），请告知格式。
- **webhook 特性提醒**：进程离线期间平台投递只重试有限次，事件可能丢失（与 WS 的
  resume 语义不同）；已用 systemd Restart=always 兜底进程崩溃，服务器重启窗口期的
  漏投由 outbox 轮询与用户重发覆盖，项目方知悉即可。

## 红线自查

- secret / API_KEY 仅读自 .env，不落日志、不进仓库 ✓
- 不直连 assistant.db，一切走后端接口 ✓
- 无任何交易执行逻辑 ✓
- 回调端点强制验签，伪造事件无法触发回复/上报 ✓
