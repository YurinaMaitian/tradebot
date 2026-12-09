# Yuritrade TradeBot（QQ 桥 · Webhook 版）

按《Yuritrade Tradebot 实施规格 v1.0》实现的受托交付物，接收方式按项目方决策
由 WebSocket 改为 **Webhook**（caddy 已有 TLS，bot 侧零长连接、零 SDK 依赖）。
research_only——真实交易永远人工，本 bot 只收发消息与上报成交（手册 §7 红线）。

## 架构

```
QQ 平台 --POST /tradebot/callback(Ed25519 验签)--> caddy(443/TLS) --> tradebot(127.0.0.1:8791)
tradebot --30s 轮询--> 后端 /outbox/pending（qq:ops / qq:strategy）--> QQ 群（主动消息）
成交上报：QQ 消息(群at/私聊) --> 确定性正则解析 --> 后端 /real-trades（幂等）--> 复述回复
事件分流：QQ 事件统一进 tradebot —— 白名单成交句型本地消化(F4)；其余事件
          （对话/陌生人/其他事件）原样透传(带签名头) --> 后端 /callback（v140/v141 LLM 对话）
```

> 一个 QQ 机器人只能配一个回调地址。tradebot 是统一入口：回调地址保持
> `https://trade.mindmine.site/tradebot/callback` 不变，后端 LLM 通过
> `TRADEBOT_FORWARD_URL`（默认 `http://127.0.0.1:8899/callback`）接收透传事件，
> 验签逻辑复用原始签名头，无需改动平台配置。透传关闭（留空）则行为同纯 tradebot。

- 事件接收：webhook.py（验签、op=13 回调地址验证、msg_id 去重、成交/对话事件分流透传）
- 事件发送：qqapi.py（access_token 缓存刷新；带 msg_id=被动回复，免主动限额）
- 本地持久队列：store.py（sqlite，重启不丢；回写失败自动补写防后端重投）
- 成交解析：trade_parser.py（三句型确定性正则，无 LLM）

## 部署（项目方服务器，Ubuntu + systemd）

```bash
cd /home/minds
unzip yuritrade-tradebot.zip -d yuritrade-tradebot
cd yuritrade-tradebot
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
sudo mkdir -p /var/lib/yuritrade-tradebot && sudo chown minds:minds /var/lib/yuritrade-tradebot
cp .env.example .env   # 首跑只填 QQ_BOT_APPID / QQ_BOT_SECRET
.venv/bin/python -m unittest discover -s tests -v   # 13 项自检
sudo cp yuritrade-tradebot.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now yuritrade-tradebot
```

### caddy（merge 进 mindmine.top 现有站点块，勿覆盖）

```
@tradebot path /tradebot/callback
handle @tradebot {
    reverse_proxy 127.0.0.1:8791
}
```

`sudo caddy reload` 后，QQ 后台"开发设置 → 事件订阅与回调"接入方式选 **Webhook**，
回调地址填 `https://mindmine.top/tradebot/callback` 保存——平台会发 op=13 验证请求，
bot 自动用 Bot Secret 派生的 Ed25519 密钥应答（日志：`收到 op=13 回调地址验证请求`）。
路径可换：改 `.env` 的 `TRADEBOT_CALLBACK_PATH` + caddy 的 `path` + 后台地址，三处保持一致。

> 域名风险：平台保存时会校验域名（备案/归属）。`mindmine.top` 保存若被拒，
> 退回已验证的 `https://v2.mindminepro.top/tradebot/callback` 即可，bot 侧无需改代码。

## 首跑拿 openid（F7）

与 WS 模式不同：**必须先部署才能收消息**，顺序如下——

1. 上节部署完成、回调地址验证通过后，管理员 QQ **私聊**机器人发任意消息，
   日志打印 `recv c2c user=<openid>` → 填入 `QQ_WHITELIST_OPENIDS`
2. 把机器人拉进测试群 **at** 它发一条消息，日志打印 `group_openid=<...>`
   → 分别填入 `QQ_OPS_GROUP_OPENID` / `QQ_STRATEGY_GROUP_OPENID`
3. 填入 `TRADEBOT_API_KEY`，`systemctl restart yuritrade-tradebot`，开始联调

## 验收测试（手册 §6）

- F1/验签：伪造 POST（无签名头）→ 401；后台保存回调地址 → op=13 自动通过
- F2：项目方造一条测试 notification → 30s 内送达对应群，日志 `send notif_id=... ok`，后端状态 sent
- F4：私聊/群 at 依次发：
  `买入 600176 100股 10.10元 09:35:12 手续费5元`
  `卖出 600176 100股 10.50元 14:55:03`
  `买入 600176 100股 10.10元 关联信号 SIG-XXX`
  各应收到"已记录：…（待网页确认）"
- 幂等（REAL-001）：client_report_id=qq:<消息id>，本地 + 服务端双幂等；平台重复投递同一事件被 msg_id 去重拦截
- F3：把群 openid 改错 → 观察 30/60/120s 退避日志，第 5 次后 failed 并回写

## 注意事项

- **进程必须 7×24 在线**：webhook 投递失败平台只重试有限次，之后事件丢失（无 resume 语义）。
  systemd `Restart=always` 兜进程崩溃；服务器重启窗口期的漏投由 outbox 轮询与用户重发自然覆盖。
- **主动消息限额**：outbox 推送是主动群消息，受 QQ 官方限额；超限表现为发送失败 + F3 退避，需项目方评估。
- 日志每个发送/接收/上报一行，不含 secret；全部走 stdout + journald。
