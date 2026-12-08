"""Webhook 接收端：POST /qq/callback。

- 每请求先验 Ed25519 签名，验不过一律 401（手册红线：不验签=伪造事件可触发上报）。
- op=13：回调地址验证，同步应答签名。
- op=0 事件：先进 msg_id 去重（平台会重复投递），命中即 200 不重复处理；
  未命中则后台异步处理并立即返回 200（平台要求快速应答）。
"""
from __future__ import annotations

import asyncio
import json
import logging

from aiohttp import web

from .qqsign import answer_challenge, verify_event

log = logging.getLogger("tradebot.webhook")


def make_app(secret: str, on_event, is_processed, mark_processed,
             callback_path: str = "/tradebot/callback") -> web.Application:
    if not callback_path.startswith("/"):
        callback_path = "/" + callback_path
    app = web.Application()
    app.router.add_post(callback_path, _handler(secret, on_event, is_processed, mark_processed))
    return app


def _handler(secret, on_event, is_processed, mark_processed):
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
            # 异步处理，快速 200；平台重复投递由 msg_id 去重兜底
            asyncio.create_task(_safe_dispatch(on_event, payload.get("t"), d))
            return web.Response(status=200, text="ok")
        return web.Response(status=200, text="ignored")

    return handle


async def _safe_dispatch(on_event, event_type: str, d: dict):
    try:
        await on_event(event_type, d)
    except Exception:
        log.exception("事件处理异常 type=%s", event_type)
