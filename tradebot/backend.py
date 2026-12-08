"""后端三端点客户端（已冻结，手册 §2）。认证：header X-API-Key。"""
from __future__ import annotations

import logging

import aiohttp

log = logging.getLogger("tradebot.backend")


class BackendError(RuntimeError):
    pass


class Backend:
    def __init__(self, base: str, api_key: str, timeout: int, session: aiohttp.ClientSession):
        self._base = base
        self._headers = {"X-API-Key": api_key}
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._session = session

    async def _request(self, method: str, path: str, **kw) -> dict:
        async with self._session.request(
            method, self._base + path, headers=self._headers,
            timeout=self._timeout, **kw,
        ) as resp:
            if resp.status != 200:
                raise BackendError(f"{method} {path} -> HTTP {resp.status}")
            data = await resp.json(content_type=None)
            if not isinstance(data, dict):
                raise BackendError(f"{method} {path} 返回非 JSON 对象")
            return data

    async def pending(self, channel: str, limit: int = 20) -> list[dict]:
        data = await self._request("GET", f"/outbox/pending",
                                   params={"channel": channel, "limit": limit})
        items = data.get("pending", [])
        if not isinstance(items, list):
            raise BackendError("pending 响应缺少 pending 列表")
        return items

    async def delivered(self, notif_id: str, ok: bool, error: str = "") -> dict:
        body = {"ok": True} if ok else {"ok": False, "error": error}
        return await self._request("POST", f"/outbox/{notif_id}/delivered", json=body)

    async def report_trade(self, payload: dict) -> dict:
        return await self._request("POST", "/real-trades", json=payload)
