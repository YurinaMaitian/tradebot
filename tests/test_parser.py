import unittest
from datetime import datetime

from tradebot.trade_parser import HELP_TEXT, Trade, parse_trade

NOW = datetime(2026, 12, 8, 10, 0, 0)


class TestParser(unittest.TestCase):
    def test_full_form(self):
        t = parse_trade("买入 600176 100股 10.10元 09:35:12 手续费5元", NOW)
        self.assertEqual(t.side, "buy")
        self.assertEqual(t.symbol, "600176.SH")
        self.assertEqual(t.quantity, 100)
        self.assertEqual(t.price, "10.10")
        self.assertEqual(t.executed_at, "09:35:12")
        self.assertEqual(t.fee, "5")
        self.assertIsNotNone(t)

    def test_sell_no_fee(self):
        t = parse_trade("卖出 600176 100股 10.50元 14:55:03", NOW)
        self.assertEqual(t.side, "sell")
        self.assertEqual(t.fee, "")

    def test_signal(self):
        t = parse_trade("买入 000001 200股 12.34元 关联信号 SIG-XXX", NOW)
        self.assertEqual(t.symbol, "000001.SZ")
        self.assertEqual(t.note, "关联信号 SIG-XXX")
        self.assertEqual(t.executed_at, "10:00:00")  # 时间缺省=收到时刻

    def test_sz_suffix(self):
        self.assertEqual(parse_trade("买入 000001 100股 10.00元", NOW).symbol, "000001.SZ")
        self.assertEqual(parse_trade("买入 300750 100股 10.00元", NOW).symbol, "300750.SZ")
        self.assertEqual(parse_trade("买入 510500 100股 5.00元", NOW).symbol, "510500.SH")

    def test_bj_rejected(self):
        self.assertIsNone(parse_trade("买入 430047 100股 10.00元", NOW))
        self.assertIsNone(parse_trade("买入 830799 100股 10.00元", NOW))

    def test_time_hhmm(self):
        t = parse_trade("买入 600176 100股 10.10元 9:35", NOW)
        self.assertEqual(t.executed_at, "09:35:00")

    def test_invalid(self):
        for s in ["", "买入 600176 100股", "买入 60017 100股 10.10元",
                  "买入 600176 0股 10.10元", "持仓 600176 100股 10.10元",
                  "买入 abc 100股 10.10元"]:
            self.assertIsNone(parse_trade(s, NOW), s)

    def test_no_guess(self):
        # 解析失败不猜测，HELP_TEXT 固定
        self.assertEqual(HELP_TEXT, "格式：买入/卖出 代码 数量股 价格元 [时间] [手续费N元]")


if __name__ == "__main__":
    unittest.main()
