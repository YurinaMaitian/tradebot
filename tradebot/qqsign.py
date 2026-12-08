"""QQ webhook 的 Ed25519 签名（官方算法，无任何长连接依赖）。

密钥派生（官方文档"安全和授权"）：seed = BotSecret 循环填充(repeat)至 32 字节，
由 seed 确定性地生成 Ed25519 密钥对——因此公钥无需配置，从同一 secret 派生即可。

两个用途：
1. 回调地址验证（op=13）：对 event_ts + plain_token 签名，回 {"plain_token","signature"}
2. 事件推送验签：验 header X-Signature-Ed25519 / X-Signature-Timestamp
"""
from __future__ import annotations

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

_SEED_SIZE = 32


def _derive(secret: str) -> Ed25519PrivateKey:
    b = secret.encode("utf-8")
    # 等价 Go 官方 demo 的 repeat 循环：长度不足 32 则翻倍，直到 >=32，再取前 32 字节
    seed = (b * (_SEED_SIZE // len(b) + 1))[:_SEED_SIZE]
    return Ed25519PrivateKey.from_private_bytes(seed)


def answer_challenge(secret: str, event_ts: str, plain_token: str) -> dict:
    """回调地址验证（op=13）的应答体。"""
    priv = _derive(secret)
    sig = priv.sign(f"{event_ts}{plain_token}".encode("utf-8"))
    return {"plain_token": plain_token, "signature": sig.hex()}


def verify_event(secret: str, signature_hex: str, timestamp: str, body: bytes) -> bool:
    """事件推送验签：签名体 = X-Signature-Timestamp + 原始 HTTP Body。"""
    if not signature_hex or not timestamp:
        return False
    try:
        signature = bytes.fromhex(signature_hex)
    except ValueError:
        return False
    pub = _derive(secret).public_key()
    try:
        pub.verify(signature, timestamp.encode("utf-8") + body)
        return True
    except Exception:
        return False
