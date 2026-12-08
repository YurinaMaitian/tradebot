"""本地持久化：outbox 队列（F3/F6）+ 已上报幂等记录（REAL-001）。

- 后端不可达时，已拉取的消息留在本地队列，进程重启不丢（手册 F6）。
- 已发送但回写 delivered 失败的消息保留 unacked 状态，恢复后补回写，
  避免后端重投导致 QQ 重复发送（手册 §2.2 红线）。
状态机：
  queued(0) --发送成功--> sent_unacked(1) --回写ok--> sent(2)
  queued    --发送失败--> queued(attempts+1, 退避) 或 failed_unacked(3) --回写--> failed(4)
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time

# 发送失败退避：第 1/2/3 次失败后分别等 30/60/120 秒（手册 F3），之后封顶 120
BACKOFF_SECONDS = (30, 60, 120)
MAX_ATTEMPTS = 5  # 连续 5 次失败标记 failed 并回写

QUEUED, SENT_UNACKED, SENT, FAILED_UNACKED, FAILED = range(5)


class Store:
    def __init__(self, path: str):
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS outbox (
                notif_id TEXT PRIMARY KEY,
                channel TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                body TEXT NOT NULL DEFAULT '',
                priority INTEGER NOT NULL DEFAULT 0,
                dedup_key TEXT,
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at REAL NOT NULL DEFAULT 0,
                status INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS processed_event (
                msg_id TEXT PRIMARY KEY,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reported (
                client_report_id TEXT PRIMARY KEY,
                report_id TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            );
            """
        )

    # ---------- outbox ----------
    def upsert_pending(self, item: dict) -> bool:
        """新消息入队；已有记录（含终态）不覆盖。返回是否新入队。"""
        with self._lock, self._db:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO outbox (notif_id, channel, title, body, priority, dedup_key)"
                " VALUES (?,?,?,?,?,?)",
                (item["notif_id"], item["channel"], item.get("title", ""),
                 item.get("body", ""), item.get("priority", 0), item.get("dedup_key")),
            )
            return cur.rowcount > 0

    def due_items(self, now: float, limit: int = 20) -> list[sqlite3.Row]:
        with self._lock:
            self._db.row_factory = sqlite3.Row
            return self._db.execute(
                "SELECT * FROM outbox WHERE status=? AND next_attempt_at<=? ORDER BY priority DESC, notif_id LIMIT ?",
                (QUEUED, now, limit),
            ).fetchall()

    def unacked_items(self) -> list[sqlite3.Row]:
        with self._lock:
            self._db.row_factory = sqlite3.Row
            return self._db.execute(
                "SELECT * FROM outbox WHERE status IN (?,?)", (SENT_UNACKED, FAILED_UNACKED)
            ).fetchall()

    def mark_sent_unacked(self, notif_id: str) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE outbox SET status=? WHERE notif_id=?",
                             (SENT_UNACKED, notif_id))

    def mark_sent(self, notif_id: str) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE outbox SET status=? WHERE notif_id=?",
                             (SENT, notif_id))

    def mark_failed_unacked(self, notif_id: str) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE outbox SET status=? WHERE notif_id=?",
                             (FAILED_UNACKED, notif_id))

    def mark_failed(self, notif_id: str) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE outbox SET status=? WHERE notif_id=?",
                             (FAILED, notif_id))

    def schedule_retry(self, notif_id: str, attempts: int, now: float) -> int | None:
        """失败一次：还在次数内返回退避秒数，超过 MAX_ATTEMPTS 返回 None（应转 failed）。"""
        if attempts >= MAX_ATTEMPTS:
            return None
        delay = BACKOFF_SECONDS[min(attempts, len(BACKOFF_SECONDS) - 1)]
        with self._lock, self._db:
            self._db.execute(
                "UPDATE outbox SET attempts=?, next_attempt_at=? WHERE notif_id=?",
                (attempts, now + delay, notif_id),
            )
        return delay

    # ---------- QQ 事件去重（webhook 平台重复投递） ----------
    def event_processed(self, msg_id: str) -> bool:
        with self._lock:
            return self._db.execute(
                "SELECT 1 FROM processed_event WHERE msg_id=?", (msg_id,)
            ).fetchone() is not None

    def mark_event_processed(self, msg_id: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR IGNORE INTO processed_event (msg_id, created_at) VALUES (?,?)",
                (msg_id, time.time()),
            )

    # ---------- 成交上报幂等（REAL-001） ----------
    def already_reported(self, client_report_id: str) -> str | None:
        with self._lock:
            row = self._db.execute(
                "SELECT report_id FROM reported WHERE client_report_id=?",
                (client_report_id,),
            ).fetchone()
            return row[0] if row else None

    def mark_reported(self, client_report_id: str, report_id: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR IGNORE INTO reported (client_report_id, report_id, created_at)"
                " VALUES (?,?,?)",
                (client_report_id, report_id, time.time()),
            )
