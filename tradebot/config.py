"""配置加载：全部键来自 .env，禁止硬编码（手册 §5）。"""
from __future__ import annotations

import os


def _require(key: str) -> str:
    val = os.environ.get(key, "").strip()
    if not val:
        raise RuntimeError(f"缺少环境变量 {key}（见 .env.example，向项目方索取）")
    return val


class Config:
    QQ_BOT_APPID: str
    QQ_BOT_SECRET: str
    QQ_OPS_GROUP_OPENID: str
    QQ_STRATEGY_GROUP_OPENID: str
    QQ_WHITELIST_OPENIDS: frozenset
    QQ_API_BASE: str
    TRADEBOT_API_KEY: str
    YURI_API_BASE: str
    POLL_INTERVAL: int          # 轮询周期（秒），手册要求 30~60
    OUTBOX_DB_PATH: str         # 本地持久队列（后端不可达时不丢消息，F6）
    HTTP_TIMEOUT: int
    WEBHOOK_HOST: str           # 监听地址（caddy 反代 127.0.0.1，不直接暴露公网）
    WEBHOOK_PORT: int
    CALLBACK_PATH: str          # webhook 路径（caddy 反代同一路径进来）
    PUBLIC_BASE_URL: str        # 仅用于日志打印完整回调地址
    FORWARD_URL: str            # 非成交事件透传给 Yuritrade 后端的地址（空=关闭透传）

    @classmethod
    def load(cls) -> "Config":
        cfg = cls()
        cfg.QQ_BOT_APPID = _require("QQ_BOT_APPID")
        cfg.QQ_BOT_SECRET = _require("QQ_BOT_SECRET")
        # webhook 模式首跑顺序：先部署拿 openid，后回填——故允许为空（发送时才报错）
        cfg.QQ_OPS_GROUP_OPENID = os.environ.get("QQ_OPS_GROUP_OPENID", "").strip()
        cfg.QQ_STRATEGY_GROUP_OPENID = os.environ.get("QQ_STRATEGY_GROUP_OPENID", "").strip()
        cfg.QQ_WHITELIST_OPENIDS = frozenset(
            x.strip() for x in os.environ.get("QQ_WHITELIST_OPENIDS", "").split(",") if x.strip()
        )
        cfg.QQ_API_BASE = os.environ.get("QQ_API_BASE", "https://api.bot.qq.com").rstrip("/")
        cfg.TRADEBOT_API_KEY = os.environ.get("TRADEBOT_API_KEY", "").strip()  # 首跑可空，outbox 跳过
        cfg.YURI_API_BASE = os.environ.get(
            "YURI_API_BASE", "https://v2.mindminepro.top/api/assistant"
        ).rstrip("/")
        cfg.POLL_INTERVAL = int(os.environ.get("TRADEBOT_POLL_INTERVAL", "30"))
        cfg.OUTBOX_DB_PATH = os.environ.get("TRADEBOT_OUTBOX_DB", "outbox.db")
        cfg.HTTP_TIMEOUT = int(os.environ.get("TRADEBOT_HTTP_TIMEOUT", "10"))
        cfg.WEBHOOK_HOST = os.environ.get("TRADEBOT_WEBHOOK_HOST", "127.0.0.1")
        cfg.WEBHOOK_PORT = int(os.environ.get("TRADEBOT_WEBHOOK_PORT", "8791"))
        cfg.CALLBACK_PATH = os.environ.get("TRADEBOT_CALLBACK_PATH", "/tradebot/callback")
        cfg.PUBLIC_BASE_URL = os.environ.get("TRADEBOT_PUBLIC_BASE_URL", "").rstrip("/")
        # 透传目标：Yuritrade 后端 QQ 回调（同机直连，如 http://127.0.0.1:8899/callback）
        cfg.FORWARD_URL = os.environ.get("TRADEBOT_FORWARD_URL", "").strip()
        return cfg
