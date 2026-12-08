import unittest

from tradebot.qqsign import answer_challenge, verify_event
from tradebot.store import Store

SECRET = "test-secret-123456"


class TestQQSign(unittest.TestCase):
    def test_challenge_roundtrip(self):
        """op=13 应答的签名必须能用派生公钥验过（自验）。"""
        ans = answer_challenge(SECRET, "1725442341", "Arq0D5A61EgUu4OxUvOp")
        self.assertEqual(ans["plain_token"], "Arq0D5A61EgUu4OxUvOp")
        # challenge 的签名对象 = event_ts + plain_token（官方文档）
        self.assertTrue(verify_event(SECRET, ans["signature"], "1725442341",
                                     b"Arq0D5A61EgUu4OxUvOp"))

    def test_wrong_secret_fails(self):
        ans = answer_challenge(SECRET, "1725442341", "tok")
        self.assertFalse(verify_event("other-secret", ans["signature"], "1725442341", b"x"))

    def test_tampered_body_fails(self):
        ans = answer_challenge(SECRET, "1725442341", "tok")
        self.assertFalse(verify_event(SECRET, ans["signature"], "1725442341", b"y"))

    def test_bad_hex(self):
        self.assertFalse(verify_event(SECRET, "zz", "1725442341", b"x"))
        self.assertFalse(verify_event(SECRET, "", "1725442341", b"x"))


class TestEventDedup(unittest.TestCase):
    def setUp(self):
        import tempfile, os
        fd, self.db = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.store = Store(self.db)

    def tearDown(self):
        import os
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(self.db + suffix):
                os.unlink(self.db + suffix)

    def test_dedup(self):
        self.assertFalse(self.store.event_processed("m1"))
        self.store.mark_event_processed("m1")
        self.assertTrue(self.store.event_processed("m1"))
        self.store.mark_event_processed("m1")  # 幂等
        self.assertTrue(self.store.event_processed("m1"))


if __name__ == "__main__":
    unittest.main()
