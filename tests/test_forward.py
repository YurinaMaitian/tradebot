import asyncio
import json
import unittest

try:
    import aiohttp
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from tradebot.bot import TradeBot
    from tradebot.webhook import make_app
    HAVE_AIOHTTP = True
except ImportError:
    HAVE_AIOHTTP = False  # 服务器部署环境已装 aiohttp，无网沙箱可跳过

from tradebot.config import Config
from tradebot.qqsign import _derive

SECRET = "fw-test-secret"
MEMBER = "D302793F1E683214175CC24EC272436F"


def signed_headers(body: bytes, ts: str = "1700000000") -> dict:
    sig = _derive(SECRET).sign(ts.encode() + body).hex()
    return {"X-Signature-Ed25519": sig, "X-Signature-Timestamp": ts,
            "Content-Type": "application/json"}


class FakeStore:
    def __init__(self):
        self.seen = set()

    def event_processed(self, msg_id):
        return msg_id in self.seen

    def mark_event_processed(self, msg_id):
        self.seen.add(msg_id)


@unittest.skipUnless(HAVE_AIOHTTP, "需要 aiohttp（服务器环境已装）")
class TestShouldConsume(unittest.TestCase):
    """白名单成交句型本地消化，其余（对话/陌生人/其他事件）透传后端。"""

    def setUp(self):
        cfg = Config.__new__(Config)
        cfg.QQ_WHITELIST_OPENIDS = frozenset({MEMBER})
        bot = TradeBot.__new__(TradeBot)
        bot.cfg = cfg
        self.f = TradeBot._should_consume.__get__(bot)

    def test_group_at_trade(self):
        d = {"content": "<@!bot> 买入 600176 100股 10.10元", "author": {"member_openid": MEMBER}}
        self.assertTrue(self.f("GROUP_AT_MESSAGE_CREATE", d))

    def test_c2c_trade(self):
        d = {"content": "卖出 600176 100股 10.50元 14:55:03", "author": {"user_openid": MEMBER}}
        self.assertTrue(self.f("C2C_MESSAGE_CREATE", d))

    def test_chat_message_forwarded(self):
        d = {"content": "我在11.30号买了科创半导体etf", "author": {"member_openid": MEMBER}}
        self.assertFalse(self.f("GROUP_AT_MESSAGE_CREATE", d))

    def test_stranger_trade_forwarded(self):
        d = {"content": "买入 600176 100股 10.10元", "author": {"member_openid": "STRANGER"}}
        self.assertFalse(self.f("GROUP_AT_MESSAGE_CREATE", d))

    def test_other_events_forwarded(self):
        self.assertFalse(self.f("GROUP_ADD_ROBOT", {"id": "e1"}))


@unittest.skipUnless(HAVE_AIOHTTP, "需要 aiohttp（服务器环境已装）")
class TestForwardRouting(unittest.IsolatedAsyncioTestCase):
    """成交句型本地消化不透传；对话原样透传（body+签名头到后端）。"""

    async def _setup(self, should_consume):
        self.received = {}
        self.consumed = []

        async def backend(request):
            self.received["body"] = await request.read()
            self.received["sig"] = request.headers.get("X-Signature-Ed25519")
            self.received["ts"] = request.headers.get("X-Signature-Timestamp")
            return web.Response(text="ok")

        backend_app = web.Application()
        backend_app.router.add_post("/callback", backend)
        self.bs = TestServer(backend_app)
        await self.bs.start()

        async def on_event(t, d):
            self.consumed.append((t, d.get("id")))

        store = FakeStore()
        session = aiohttp.ClientSession()
        app = make_app(SECRET, on_event, store.event_processed, store.mark_event_processed,
                       forward_url=str(self.bs.make_url("/callback")),
                       forward_session=session, should_consume=should_consume)
        self.ts = TestServer(app)
        await self.ts.start()
        self.tc = TestClient(self.ts)
        await self.tc.start_server()
        self.session = session

    async def _teardown(self):
        await self.tc.close()
        await self.ts.cleanup()
        await self.bs.cleanup()
        await self.session.close()

    async def _post(self, content):
        payload = json.dumps({
            "op": 0, "t": "GROUP_AT_MESSAGE_CREATE",
            "d": {"id": "m1", "content": content, "author": {"member_openid": MEMBER}},
        }).encode()
        resp = await self.tc.post("/tradebot/callback", data=payload,
                                  headers=signed_headers(payload))
        return resp.status

    async def test_trade_consumed_locally(self):
        await self._setup(lambda t, d: True)
        try:
            self.assertEqual(await self._post("买入 600176 100股 10.10元"), 200)
            await asyncio.sleep(0.2)
            self.assertEqual(self.consumed, [("GROUP_AT_MESSAGE_CREATE", "m1")])
            self.assertNotIn("body", self.received)
        finally:
            await self._teardown()

    async def test_chat_forwarded(self):
        await self._setup(lambda t, d: False)
        try:
            self.assertEqual(await self._post("你好，在吗"), 200)
            await asyncio.sleep(0.2)
            self.assertEqual(self.consumed, [])
            self.assertIn("body", self.received)
            self.assertEqual(json.loads(self.received["body"].decode())["d"]["id"], "m1")
            self.assertTrue(self.received["sig"])
            self.assertTrue(self.received["ts"])
        finally:
            await self._teardown()

    async def test_duplicate_not_forwarded(self):
        await self._setup(lambda t, d: False)
        try:
            await self._post("你好")
            await self._post("你好")
            await asyncio.sleep(0.2)
            self.assertNotIn("body", self.received)
        finally:
            await self._teardown()


if __name__ == "__main__":
    unittest.main()
