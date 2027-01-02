# -*- coding: utf-8 -*-
"""SQLite 数据库：白名单、进出场记录、告警、时序、网关消息日志。"""

import os
import sqlite3
import threading
from typing import Any, Dict, List, Optional

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS whitelist_plates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plate_number TEXT NOT NULL UNIQUE,
    owner_name TEXT DEFAULT '',
    note TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

-- 记录被手动删除的默认白名单车牌，避免重启后 seed_whitelist 又将其加回。
CREATE TABLE IF NOT EXISTS whitelist_removals (
    plate_number TEXT NOT NULL PRIMARY KEY
);

-- 每个车牌事件 (plate_number, event_key) 只提交一次抬杆命令，持久化去重，
-- 避免 Web 重启后影子/AMQP 中的历史事件被重复放行或重复计费。
CREATE TABLE IF NOT EXISTS gate_command_attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plate_number TEXT NOT NULL,
    event_key TEXT NOT NULL,
    event_time TEXT NOT NULL,
    action TEXT NOT NULL,
    command_status TEXT NOT NULL,
    command_id TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gate_attempt_event
    ON gate_command_attempts(plate_number, event_key);
CREATE INDEX IF NOT EXISTS idx_gate_attempt_plate
    ON gate_command_attempts(plate_number, id DESC);

CREATE TABLE IF NOT EXISTS parking_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plate_number TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'IN',
    entry_time TEXT NOT NULL,
    exit_time TEXT DEFAULT '',
    duration_sec INTEGER DEFAULT 0,
    fee REAL DEFAULT 0.0,
    is_whitelist INTEGER DEFAULT 0,
    note TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_records_status ON parking_records(status, id DESC);
CREATE INDEX IF NOT EXISTS idx_records_plate ON parking_records(plate_number, status);

CREATE TABLE IF NOT EXISTS alarm_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alarm_type TEXT NOT NULL,
    service_id TEXT NOT NULL,
    message TEXT NOT NULL,
    plate_number TEXT DEFAULT '',
    snapshot TEXT DEFAULT '',
    event_time TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alarms_id ON alarm_logs(id DESC);

CREATE TABLE IF NOT EXISTS telemetry_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    temperature REAL,
    humidity INTEGER,
    ambient_light INTEGER,
    light_brightness INTEGER,
    free_spots INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_telemetry_id ON telemetry_history(id DESC);

CREATE TABLE IF NOT EXISTS gateway_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    direction TEXT NOT NULL,
    msg_type TEXT NOT NULL,
    service_id TEXT DEFAULT '',
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_id ON gateway_messages(id DESC);
"""


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.RLock()
        if path != ":memory:":
            parent = os.path.dirname(os.path.abspath(path))
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=10.0)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL;")
            self.conn.execute("PRAGMA synchronous=NORMAL;")
            self.conn.executescript(SCHEMA_SQL)
            # 旧数据库升级：告警表增加违规抓拍文件名。
            try:
                columns = {r[1] for r in self.conn.execute("PRAGMA table_info(alarm_logs)").fetchall()}
                if "snapshot" not in columns:
                    self.conn.execute("ALTER TABLE alarm_logs ADD COLUMN snapshot TEXT DEFAULT ''")
            except sqlite3.Error:
                pass
            self.conn.commit()

    def execute(self, sql: str, params: tuple = ()) -> Any:
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur

    def query_all(self, sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def query_one(self, sql: str, params: tuple = ()) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self.conn.execute(sql, params).fetchone()
        return dict(row) if row else None

    def close(self) -> None:
        with self._lock:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass
