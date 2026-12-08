"""QQ 开放平台 OpenAPI v2 客户端（纯 HTTP，无 SDK 依赖）。

- access_token：POST /app/getAppAccessToken（appid+secret），7200s，
  提前 300s 自动刷新（线程/协程安全靠 asyncio 单循环 + 一把锁）。
- 发消息：群 POST /v2/groups/{group_openid}/messages，私聊 /v2/users/{openid}/messages
  带 msg_id = 被动回复（快速、免主动限额）；不带 msg_id 则必须带 msg_seq（去重）。
"""
from __future__ import annotations

import asyncio
import logging
import time

import aiohttp

log = logging.getLogger("tradebot.qqapi")


class QQApiError(RuntimeError):
    pass


class QQApi:
    def __init__(self, session: aiohttp.ClientSession, appid: str, secret: str,
                 api_base: str = "https://api.bot.qq.com"):
        self._session = session
        self._appid = appid
        self._secret = secret
        self._base = api_base.rstrip("/")
        self._token: str | None = None
        self._token_expire_at = 0.0
        self._lock = asyncio.Lock()

    async def _access_token(self) -> str:
        if self._token and time.time() < self._token_expire_at - 300:
            return self._token
        async with self._lock:
            if self._token and time.time() < self._token_expire_at - 300:
                return self._token
            async with self._session.post(
                "https://bots.qq.com/app/getAppAccessToken",
                json={"appId": self._appid, "clientSecret": self._secret},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                data = await resp.json(content_type=None)
            if resp.status != 200 or "access_token" not in data:
                raise QQApiError(f"获取 access_token 失败 HTTP {resp.status}: {data}")
            self._token = data["access_token"]
            self._token_expire_at = time.time() + int(data.get("expires_in", "7200"))
            log.info("access_token 已刷新，%ss 有效", data.get("expires_in"))
            return self._token

    async def _post_message(self, path: str, content: str,
                            msg_id: str | None, msg_seq: int) -> dict:
        token = await self._access_token()
        body = {"content": content, "msg_type": 0, "msg_seq": msg_seq}
        if msg_id:
            body["msg_id"] = msg_id
        async with self._session.post(
            f"{self._base}{path}", json=body,
            headers={"Authorization": f"QQBot {token}"},
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            data = await resp.json(content_type=None)
        if resp.status != 200 or (isinstance(data, dict) and data.get("code") not in (None, 0)):
            raise QQApiError(f"POST {path} 失败 HTTP {resp.status}: {data}")
        return data

    async def post_group_message(self, group_openid: str, content: str,
                                 msg_id: str | None = None, msg_seq: int = 1) -> dict:
        return await self._post_message(f"/v2/groups/{group_openid}/messages",
                                        content, msg_id, msg_seq)

    async def post_c2c_message(self, openid: str, content: str,
                               msg_id: str | None = None, msg_seq: int = 1) -> dict:
        return await self._post_message(f"/v2/users/{openid}/messages",
                                        content, msg_id, msg_seq)
