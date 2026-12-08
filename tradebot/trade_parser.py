"""F4 成交自然语言解析——确定性正则，不调用 LLM（手册 §4）。

句型：
    买入 600176 100股 10.10元 09:35:12 手续费5元
    卖出 600176 100股 10.50元 14:55:03
    买入 600176 100股 10.10元 关联信号 SIG-XXX
解析失败一律返回 None，由调用方回复固定格式说明，绝不猜测（手册 §4）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

TRADE_PATTERN = re.compile(
    r"^\s*(买入|卖出)\s+"               # 1 方向
    r"(\d{6})\s+"                       # 2 代码
    r"(\d+(?:\.\d+)?)\s*股\s+"        # 3 数量
    r"(\d+(?:\.\d+)?)\s*元"           # 4 价格
    r"(?:\s+(\d{1,2}:\d{2}(?::\d{2})?))?"          # 5 时间（可选）
    r"(?:\s+(?:手续费|费率)\s*(\d+(?:\.\d+)?)\s*元?)?"  # 6 手续费（可选）
    r"(?:\s+关联信号\s*([A-Za-z0-9_-]+))?"          # 7 信号（可选）
    r"\s*$"
)

HELP_TEXT = "格式：买入/卖出 代码 数量股 价格元 [时间] [手续费N元]"

SIDE_MAP = {"买入": "buy", "卖出": "sell"}


@dataclass
class Trade:
    side: str
    symbol: str
    quantity: int
    price: str
    executed_at: str   # HH:MM:SS
    fee: str           # 缺省为 ""
    note: str          # 有关联信号记信号，否则留档原始消息


def _symbol_suffix(code: str) -> str:
    if code.startswith(("4", "8")):
        raise ValueError("北交所代码暂不支持")
    return code + (".SH" if code.startswith(("5", "6")) else ".SZ")


def _normalize_time(t: str | None, now: datetime) -> str:
    if not t:
        return now.strftime("%H:%M:%S")
    parts = t.split(":")
    parts += ["00"] * (3 - len(parts))
    return ":".join(p.zfill(2) for p in parts)


def parse_trade(text: str, now: datetime | None = None) -> Trade | None:
    """解析成功返回 Trade；失败返回 None（调用方回复 HELP_TEXT）。"""
    now = now or datetime.now()
    m = TRADE_PATTERN.match(text)
    if not m:
        return None
    side_raw, code, qty, price, t, fee, sig = m.groups()
    try:
        symbol = _symbol_suffix(code)
    except ValueError:
        return None
    try:
        quantity = int(qty)
    except ValueError:
        return None
    if quantity <= 0:
        return None
    note = f"关联信号 {sig}" if sig else text.strip()
    return Trade(
        side=SIDE_MAP[side_raw],
        symbol=symbol,
        quantity=quantity,
        price=price,
        executed_at=_normalize_time(t, now),
        fee=fee or "",
        note=note,
    )
