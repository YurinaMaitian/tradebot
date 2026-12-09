"""Webhook 接收端：POST /tradebot/callback。tradebot 是 QQ 事件的统一入口。

- 每请求先验 Ed25519 签名，验不过一律 401（手册红线：不验签=伪造事件可触发上报）。
- op=13：回调地址验证，同步应答签名。
- op=0 事件分流（一个机器人只能有一个回调地址，后端 LLM 对话也从这里进）：
  * should_consume() 为真（白名单成交句型）→ 本地 F4 处理，不透传
  * 其余事件 → 原始 body + 签名头原样透传给 Yuritrade 后端（TRADEBOT_FORWARD_URL）
- 事件先进 msg_id 去重（平台会重复投递），命中即 200；未命中后台异步处理并立即返回 200。
"""
from __future__ import annotations

import asyncio
import json
import logging

import aiohttp
from aiohttp import web

from .qqsign import answer_challenge, verify_event

log = logging.getLogger("tradebot.webhook")


def make_app(secret: str, on_event, is_processed, mark_processed,
             callback_path: str = "/tradebot/callback",
             forward_url: str = "", forward_session: aiohttp.ClientSession | None = None,
             should_consume=None) -> web.Application:
    if not callback_path.startswith("/"):
        callback_path = "/" + callback_path
    app = web.Application()
    app.router.add_post(callback_path, _handler(secret, on_event, is_processed, mark_processed,
                                                forward_url, forward_session, should_consume))
    return app


def _handler(secret, on_event, is_processed, mark_processed,
             forward_url, forward_session, should_consume):
    async def handle(request: web.Request) -> web.Response:
        body = await request.read()  # 原始字节，验签用
        ok = verify_event(secret,
                          request.headers.get("X-Signature-Ed25519", ""),
                          request.headers.get("X-Signature-Timestamp", ""),
                          body)
        if not ok:
            log.warning("验签失败，已拒绝（可能为伪造请求）")
            return web.Response(status=401, text="invalid signature")
        try:
            payload = json.loads(body)
        except ValueError:
            return web.Response(status=400, text="bad json")
        op = payload.get("op")
        if op == 13:  # 回调地址验证
            d = payload.get("d") or {}
            log.info("收到 op=13 回调地址验证请求")
            return web.json_response(answer_challenge(secret, str(d.get("event_ts", "")),
                                                      str(d.get("plain_token", ""))))
        if op == 0:
            d = payload.get("d") or {}
            msg_id = str(d.get("id", ""))
            if msg_id and is_processed(msg_id):
                return web.Response(status=200, text="duplicated event")
            if msg_id:
                mark_processed(msg_id)
            event_type = payload.get("t")
            if should_consume is not None and should_consume(event_type, d):
                # 白名单成交句型：本地 F4 消化，不透传（避免后端 LLM 重复回复）
                asyncio.create_task(_safe_dispatch(on_event, event_type, d))
                return web.Response(status=200, text="ok")
            if forward_url:
                # 其余事件原样透传后端 LLM（带原始签名头，后端照常验签处理）
                headers = {
                    "Content-Type": "application/json",
                    "X-Signature-Ed25519": request.headers.get("X-Signature-Ed25519", ""),
                    "X-Signature-Timestamp": request.headers.get("X-Signature-Timestamp", ""),
                }
                asyncio.create_task(_safe_forward(forward_session, forward_url, body, headers))
            else:
                asyncio.create_task(_safe_dispatch(on_event, event_type, d))
            return web.Response(status=200, text="ok")
        return web.Response(status=200, text="ignored")

    return handle


async def _safe_dispatch(on_event, event_type: str, d: dict):
    try:
        await on_event(event_type, d)
    except Exception:
        log.exception("事件处理异常 type=%s", event_type)


async def _safe_forward(session, url: str, body: bytes, headers: dict):
    try:
        async with session.post(url, data=body, headers=headers,
                                timeout=aiohttp.ClientTimeout(total=10)) as resp:
            await resp.read()
        log.info("forward event -> %s (%s)", url, resp.status)
    except Exception:
        log.exception("透传事件失败 %s", url)
