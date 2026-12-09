"""主程序：QQ Webhook 收事件 + outbox 轮询投递 + 成交上报（手册 F1-F7）。

形态：单进程常驻（systemd），内部两块：
- aiohttp webhook 服务（127.0.0.1:8791，caddy 反代 /qq/callback 到公网 443）
- outbox 轮询循环（30s，双渠道）

运行：python -m tradebot.bot   （依赖 .env，见 .env.example）
日志：每个发送/接收/上报一行，严禁打印 secret（手册 §6）。
"""
from __future__ import annotations

import asyncio
import logging
import re
import sys
import time

import aiohttp
from aiohttp import web

from .backend import Backend
from .config import Config
from .qqapi import QQApi
from .store import Store
from .trade_parser import HELP_TEXT, parse_trade
from .webhook import make_app

log = logging.getLogger("tradebot")

AT_MENTION = re.compile(r"<@![^>]+>\s*")
CHANNELS = ("qq:ops", "qq:strategy")


def _echo(trade) -> str:
    """上报成功后的复述模板（手册 §2.3）。"""
    fee = f" 手续费{trade.fee}元" if trade.fee else ""
    return f"已记录：{'买入' if trade.side == 'buy' else '卖出'} {trade.symbol} " \
           f"{trade.quantity}股 @{trade.price}{fee}（待网页确认）"


class TradeBot:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.store = Store(cfg.OUTBOX_DB_PATH)
        self._http: aiohttp.ClientSession | None = None
        self._backend: Backend | None = None
        self._qq: QQApi | None = None
        self._runner: web.AppRunner | None = None

    # ---------- 启动 ----------
    async def run(self):
        self._http = aiohttp.ClientSession()
        self._backend = Backend(self.cfg.YURI_API_BASE, self.cfg.TRADEBOT_API_KEY,
                                self.cfg.HTTP_TIMEOUT, self._http)
        self._qq = QQApi(self._http, self.cfg.QQ_BOT_APPID, self.cfg.QQ_BOT_SECRET,
                         self.cfg.QQ_API_BASE)
        app = make_app(self.cfg.QQ_BOT_SECRET, self._on_event,
                       self.store.event_processed, self.store.mark_event_processed,
                       callback_path=self.cfg.CALLBACK_PATH,
                       forward_url=self.cfg.FORWARD_URL,
                       forward_session=self._http,
                       should_consume=self._should_consume)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.cfg.WEBHOOK_HOST, self.cfg.WEBHOOK_PORT)
        await site.start()
        public = (f"{self.cfg.PUBLIC_BASE_URL}{self.cfg.CALLBACK_PATH}"
                  if self.cfg.PUBLIC_BASE_URL else "（未配置 PUBLIC_BASE_URL）")
        log.info("webhook 监听 %s:%s 回调路径 %s 公网入口 %s",
                 self.cfg.WEBHOOK_HOST, self.cfg.WEBHOOK_PORT, self.cfg.CALLBACK_PATH, public)
        if not self.cfg.QQ_WHITELIST_OPENIDS:
            log.warning("QQ_WHITELIST_OPENIDS 为空：成交上报将被全部拒绝")
        if not self.cfg.TRADEBOT_API_KEY:
            log.warning("TRADEBOT_API_KEY 未配置：outbox 轮询暂停（首跑拿 openid 阶段）")
        outbox_task = asyncio.create_task(self._outbox_loop())
        await outbox_task  # 常驻

    # ---------- F2/F3：轮询 + 重试 + 回写 ----------
    async def _outbox_loop(self):
        while True:
            try:
                await self._poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("outbox 轮询异常，继续下一轮")  # 后端不可达不丢消息（F6）
            await asyncio.sleep(self.cfg.POLL_INTERVAL)

    async def _poll_once(self):
        if not self.cfg.TRADEBOT_API_KEY:
            return  # 首跑未配置 API key：跳过轮询（日志由启动时提示）
        now = time.time()
        for channel in CHANNELS:
            try:
                items = await self._backend.pending(channel)
            except Exception as e:
                log.warning("拉取 %s 待投递失败：%s", channel, e)
                continue
            for item in items:
                item.setdefault("channel", channel)
                if self.store.upsert_pending(item):
                    log.info("recv notif_id=%s channel=%s title=%s",
                             item.get("notif_id"), channel, item.get("title"))
        # 补回写：已发/已败但回写失败的，恢复后补写，防后端重投（§2.2）
        for row in self.store.unacked_items():
            try:
                if row["status"] == 1:  # sent_unacked
                    await self._backend.delivered(row["notif_id"], ok=True)
                    self.store.mark_sent(row["notif_id"])
                else:                   # failed_unacked
                    await self._backend.delivered(row["notif_id"], ok=False,
                                                  error="send failed after retries")
                    self.store.mark_failed(row["notif_id"])
                log.info("ack notif_id=%s", row["notif_id"])
            except Exception as e:
                log.warning("补回写 notif_id=%s 失败：%s", row["notif_id"], e)
        # 派发到期消息
        for row in self.store.due_items(now):
            await self._dispatch(row, now)

    async def _dispatch(self, row, now: float):
        notif_id = row["notif_id"]
        content = row["body"] if not row["title"] else f"{row['title']}\n{row['body']}"
        msg_seq = row["attempts"] + 1  # 同一 notif 重试使用不同 msg_seq，QQ 侧重试去重
        try:
            await self._send_to_group(row["channel"], content, msg_seq=msg_seq)
        except Exception as e:
            attempts = row["attempts"] + 1
            delay = self.store.schedule_retry(notif_id, attempts, now)
            if delay is None:
                self.store.mark_failed_unacked(notif_id)
                log.error("send notif_id=%s 连续失败 %d 次，标记 failed", notif_id, attempts)
                try:
                    await self._backend.delivered(notif_id, ok=False, error=str(e)[:200])
                    self.store.mark_failed(notif_id)
                except Exception:
                    log.warning("failed 回写失败，进入补回写队列 notif_id=%s", notif_id)
            else:
                log.warning("send notif_id=%s 第 %d 次失败，%ss 后重试：%s",
                            notif_id, attempts, delay, e)
            return
        self.store.mark_sent_unacked(notif_id)
        log.info("send notif_id=%s channel=%s ok", notif_id, row["channel"])
        try:
            await self._backend.delivered(notif_id, ok=True)
            self.store.mark_sent(notif_id)
        except Exception:
            log.warning("delivered 回写失败，进入补回写队列 notif_id=%s", notif_id)

    async def _send_to_group(self, channel: str, content: str, msg_seq: int):
        group_openid = (self.cfg.QQ_OPS_GROUP_OPENID if channel == "qq:ops"
                        else self.cfg.QQ_STRATEGY_GROUP_OPENID)
        if not group_openid:
            raise RuntimeError(f"channel {channel} 未配置群 openid")
        return await self._qq.post_group_message(group_openid, content, msg_seq=msg_seq)

    # ---------- 事件分流：白名单成交句型本地消化，其余透传后端 LLM ----------
    def _should_consume(self, event_type: str, d: dict) -> bool:
        if event_type not in ("GROUP_AT_MESSAGE_CREATE", "C2C_MESSAGE_CREATE"):
            return False
        if event_type == "GROUP_AT_MESSAGE_CREATE":
            text = AT_MENTION.sub("", d.get("content") or "").strip()
            author = (d.get("author") or {}).get("member_openid", "")
        else:
            text = (d.get("content") or "").strip()
            author = (d.get("author") or {}).get("user_openid", "")
        if author not in self.cfg.QQ_WHITELIST_OPENIDS:
            return False
        return parse_trade(text) is not None

    # ---------- F1/F7：事件分发（webhook op=0） ----------
    async def _on_event(self, event_type: str, d: dict):
        if event_type == "GROUP_AT_MESSAGE_CREATE":
            text = AT_MENTION.sub("", d.get("content") or "").strip()
            log.info("recv group_openid=%s member=%s msg_id=%s text=%s",
                     d.get("group_openid"), (d.get("author") or {}).get("member_openid"),
                     d.get("id"), text)
            if parse_trade(text) is not None:
                await self._handle_trade(
                    text, (d.get("author") or {}).get("member_openid", ""),
                    str(d.get("id", "")), group_openid=d.get("group_openid"))
        elif event_type == "C2C_MESSAGE_CREATE":
            text = (d.get("content") or "").strip()
            author = (d.get("author") or {}).get("user_openid", "")
            log.info("recv c2c user=%s msg_id=%s text=%s", author, d.get("id"), text)
            if parse_trade(text) is not None:
                await self._handle_trade(text, author, str(d.get("id", "")),
                                         c2c_openid=author)

    # ---------- F4/F5：成交上报 ----------
    async def _handle_trade(self, text: str, author_openid: str, msg_id: str,
                            group_openid: str | None = None, c2c_openid: str | None = None):
        if author_openid not in self.cfg.QQ_WHITELIST_OPENIDS:
            log.info("deny openid=%s 非白名单", author_openid)
            await self._reply("无上报权限", msg_id, group_openid=group_openid, c2c_openid=c2c_openid)
            return
        trade = parse_trade(text)  # 二次解析拿完整字段
        if trade is None:  # 理论不可达；防御
            await self._reply(HELP_TEXT, msg_id, group_openid=group_openid, c2c_openid=c2c_openid)
            return
        client_report_id = f"qq:{msg_id}"  # REAL-001：同一条 QQ 消息重发不产生两笔
        prev = self.store.already_reported(client_report_id)
        if prev is not None:
            await self._reply(f"该成交已上报过（幂等忽略）report_id={prev}",
                              msg_id, group_openid=group_openid, c2c_openid=c2c_openid)
            return
        payload = {
            "client_report_id": client_report_id,
            "symbol": trade.symbol,
            "side": trade.side,
            "quantity": trade.quantity,
            "price": trade.price,
            "executed_at": trade.executed_at,
            "fee": trade.fee,
            "note": trade.note,
        }
        try:
            resp = await self._backend.report_trade(payload)
        except Exception as e:
            log.error("report client_report_id=%s 失败：%s", client_report_id, e)
            await self._reply(f"上报失败：{e}，请稍后重发本条", msg_id,
                              group_openid=group_openid, c2c_openid=c2c_openid)
            return
        if resp.get("dedup"):
            await self._reply("该成交已上报过（服务端幂等忽略）", msg_id,
                              group_openid=group_openid, c2c_openid=c2c_openid)
            return
        self.store.mark_reported(client_report_id, resp.get("report_id", ""))
        log.info("report client_report_id=%s report_id=%s %s %s %s股 @%s",
                 client_report_id, resp.get("report_id"), trade.side, trade.symbol,
                 trade.quantity, trade.price)
        await self._reply(_echo(trade), msg_id, group_openid=group_openid, c2c_openid=c2c_openid)

    async def _reply(self, content: str, msg_id: str,
                     group_openid: str | None = None, c2c_openid: str | None = None):
        try:
            if c2c_openid is not None:
                await self._qq.post_c2c_message(c2c_openid, content, msg_id=msg_id, msg_seq=1)
            else:
                await self._qq.post_group_message(group_openid, content,
                                                  msg_id=msg_id, msg_seq=1)
            log.info("send reply msg_id=%s", msg_id)
        except Exception:
            log.exception("send reply 失败 msg_id=%s", msg_id)


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stdout,  # systemd + PYTHONUNBUFFERED=1（项目方铁律）
    )
    from dotenv import load_dotenv  # noqa: E402
    load_dotenv()
    cfg = Config.load()
    try:
        asyncio.run(TradeBot(cfg).run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
