# -*- coding: utf-8 -*-
"""业务数据访问层：白名单 / 进出场记录 / 告警 / 时序 / 网关消息。"""

import json
import time
from typing import Any, Dict, List, Optional, Tuple

from config.protocol import now_str
from models.database import Database

STATUS_IN = "IN"
STATUS_OUT = "OUT"


class ParkingCRUD:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._telemetry_writes = 0

    # ------------------------------------------------------------------ 白名单
    def list_whitelist(self) -> List[Dict[str, Any]]:
        return self.db.query_all(
            "SELECT id, plate_number, owner_name, note, created_at"
            " FROM whitelist_plates ORDER BY id DESC")

    def seed_whitelist(self, items: List[Any]) -> None:
        """预置默认白名单（幂等）；已手动删除的车牌跳过，重启不复活。"""
        for item in items or []:
            if isinstance(item, str):
                plate, owner, note = item.strip(), "", ""
            elif isinstance(item, dict):
                plate = str(item.get("plate") or item.get("plate_number") or "").strip()
                owner = str(item.get("owner") or item.get("owner_name") or "")
                note = str(item.get("note") or "")
            else:
                continue
            if not plate:
                continue
            try:
                self.db.execute(
                    "INSERT OR IGNORE INTO whitelist_plates"
                    " (plate_number, owner_name, note, created_at)"
                    " SELECT ?,?,?,? WHERE NOT EXISTS"
                    " (SELECT 1 FROM whitelist_removals WHERE plate_number = ?)",
                    (plate, owner, note, now_str(), plate),
                )
            except Exception:  # noqa: BLE001
                pass

    def is_whitelisted(self, plate: str) -> bool:
        return self.db.query_one(
            "SELECT 1 FROM whitelist_plates WHERE plate_number = ?", (plate,)) is not None

    def add_whitelist(self, plate: str, owner: str = "", note: str = "") -> Tuple[bool, str]:
        plate = (plate or "").strip()
        if not plate:
            return False, "车牌号不能为空"
        try:
            self.db.execute(
                "INSERT INTO whitelist_plates (plate_number, owner_name, note, created_at)"
                " VALUES (?,?,?,?)", (plate, owner or "", note or "", now_str()))
            # 重新加入时清除移除记录，避免下次重启又被跳过
            self.db.execute(
                "DELETE FROM whitelist_removals WHERE plate_number = ?", (plate,))
            return True, "ok"
        except Exception as exc:  # noqa: BLE001
            if "UNIQUE" in str(exc).upper():
                return False, "车牌 %s 已在白名单中" % plate
            return False, "写入白名单失败：%s" % exc

    def delete_whitelist(self, plate: str) -> Tuple[bool, str]:
        plate = (plate or "").strip()
        cur = self.db.execute(
            "DELETE FROM whitelist_plates WHERE plate_number = ?", (plate,))
        if cur.rowcount:
            self.db.execute(
                "INSERT OR IGNORE INTO whitelist_removals (plate_number) VALUES (?)", (plate,))
            return True, "ok"
        return False, "白名单中不存在 %s" % plate

    # ------------------------------------------------------------------ 抬杆命令去重（持久化）
    def has_gate_attempt(self, plate: str, event_key: str) -> bool:
        if not event_key:
            return False
        return self.db.query_one(
            "SELECT 1 FROM gate_command_attempts"
            " WHERE plate_number = ? AND event_key = ? LIMIT 1",
            (plate, event_key)) is not None

    def latest_gate_attempt(self, plate: str) -> Optional[Dict[str, Any]]:
        return self.db.query_one(
            "SELECT event_key, event_time FROM gate_command_attempts"
            " WHERE plate_number = ? ORDER BY id DESC LIMIT 1", (plate,))

    def add_gate_attempt(self, plate: str, event_key: str, event_time: str,
                         action: str, command_status: str = "pending",
                         command_id: str = "", detail: str = "") -> int:
        cur = self.db.execute(
            "INSERT INTO gate_command_attempts (plate_number, event_key, event_time,"
            " action, command_status, command_id, detail, created_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (plate, event_key, event_time, action, command_status,
             command_id, detail, now_str()))
        return int(cur.lastrowid or 0)

    def update_gate_attempt(self, attempt_id: int, command_status: str,
                            command_id: str = "", detail: str = "") -> None:
        self.db.execute(
            "UPDATE gate_command_attempts SET command_status = ?, command_id = ?,"
            " detail = ? WHERE id = ?",
            (command_status, command_id, detail, attempt_id))

    # ------------------------------------------------------------------ 进出场记录
    def find_active_record(self, plate: str) -> Optional[Dict[str, Any]]:
        return self.db.query_one(
            "SELECT * FROM parking_records WHERE plate_number = ? AND status = ?"
            " ORDER BY id DESC LIMIT 1", (plate, STATUS_IN))

    def insert_record(self, plate: str, entry_time: str, is_wl: bool, note: str) -> None:
        self.db.execute(
            "INSERT INTO parking_records (plate_number, status, entry_time,"
            " is_whitelist, note) VALUES (?,?,?,?,?)",
            (plate, STATUS_IN, entry_time, 1 if is_wl else 0, note))

    def finish_record(self, record_id: int, exit_time: str,
                      duration_sec: int, fee: float, note: str) -> None:
        self.db.execute(
            "UPDATE parking_records SET status = ?, exit_time = ?, duration_sec = ?,"
            " fee = ?, note = ? WHERE id = ?",
            (STATUS_OUT, exit_time, duration_sec, fee, note, record_id))

    def list_records(self, limit: int = 50) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit or 50), 500))
        return self.db.query_all(
            "SELECT * FROM parking_records ORDER BY id DESC LIMIT ?", (limit,))

    # ------------------------------------------------------------------ 告警
    def add_alarm(self, alarm_type: str, service_id: str, message: str,
                  plate: str = "", event_time: str = "", snapshot: str = "") -> int:
        ts = now_str()
        cur = self.db.execute(
            "INSERT INTO alarm_logs (alarm_type, service_id, message, plate_number,"
            " snapshot, event_time, created_at) VALUES (?,?,?,?,?,?,?)",
            (alarm_type, service_id, message, plate or "", snapshot or "", event_time or ts, ts))
        return int(cur.lastrowid or 0)

    def list_alarms(self, limit: int = 50) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit or 50), 500))
        return self.db.query_all(
            "SELECT * FROM alarm_logs ORDER BY id DESC LIMIT ?", (limit,))

    def list_snapshot_alarms(self, limit: int = 6, offset: int = 0) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit or 6), 64))
        offset = max(0, int(offset or 0))
        return self.db.query_all(
            "SELECT * FROM alarm_logs WHERE alarm_type = 'ILLEGAL_PARKING'"
            " AND snapshot IS NOT NULL AND snapshot <> ''"
            " ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset))

    def count_snapshot_alarms(self) -> int:
        row = self.db.query_one(
            "SELECT COUNT(*) AS n FROM alarm_logs WHERE alarm_type = 'ILLEGAL_PARKING'"
            " AND snapshot IS NOT NULL AND snapshot <> ''")
        return int(row["n"]) if row else 0

    def list_snapshot_names(self, limit: int = 2000) -> List[str]:
        limit = max(1, min(int(limit or 2000), 5000))
        rows = self.db.query_all(
            "SELECT snapshot FROM alarm_logs WHERE alarm_type = 'ILLEGAL_PARKING'"
            " AND snapshot IS NOT NULL AND snapshot <> ''"
            " ORDER BY id DESC LIMIT ?", (limit,))
        return [str(r.get("snapshot") or "").strip() for r in rows
                if str(r.get("snapshot") or "").strip()]

    # ------------------------------------------------------------------ 时序
    def add_telemetry(self, temperature: float, humidity: int, ambient_light: int,
                      light_brightness: int, free_spots: int) -> None:
        self.db.execute(
            "INSERT INTO telemetry_history (temperature, humidity, ambient_light,"
            " light_brightness, free_spots, created_at) VALUES (?,?,?,?,?,?)",
            (temperature, humidity, ambient_light, light_brightness, free_spots, now_str()))
        # 每 100 次有效写入做一次按主键范围清理，避免每条都全表扫描删除。
        self._telemetry_writes += 1
        if self._telemetry_writes % 100 == 0:
            self.db.execute(
                "DELETE FROM telemetry_history WHERE id <= ("
                " SELECT id FROM telemetry_history ORDER BY id DESC LIMIT 1 OFFSET 2000)")

    def list_history(self, limit: int = 30) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit or 30), 500))
        points = self.db.query_all(
            "SELECT created_at, temperature, humidity, ambient_light,"
            " light_brightness, free_spots FROM telemetry_history"
            " ORDER BY id DESC LIMIT ?", (limit,))
        points.reverse()
        return points

    # ------------------------------------------------------------------ 网关消息
    def add_message(self, direction: str, payload: Dict[str, Any]) -> None:
        if not isinstance(payload, dict):
            return
        self.db.execute(
            "INSERT INTO gateway_messages (direction, msg_type, service_id,"
            " payload_json, created_at) VALUES (?,?,?,?,?)",
            (direction, str(payload.get("msg_type") or ""),
             str(payload.get("service_id") or ""),
             json.dumps(payload, ensure_ascii=False), now_str()))
        self.db.execute(
            "DELETE FROM gateway_messages WHERE id NOT IN"
            " (SELECT id FROM gateway_messages ORDER BY id DESC LIMIT 300)")

    def list_messages(self, limit: int = 40) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit or 40), 300))
        rows = self.db.query_all(
            "SELECT id, direction, msg_type, service_id, payload_json, created_at"
            " FROM gateway_messages ORDER BY id DESC LIMIT ?", (limit,))
        for row in rows:
            try:
                row["payload"] = json.loads(row.pop("payload_json"))
            except Exception:  # noqa: BLE001
                row["payload"] = {}
        rows.reverse()
        return rows

    def recent_alarm_count(self, seconds: int = 300) -> int:
        cutoff = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - seconds))
        row = self.db.query_one(
            "SELECT COUNT(*) AS n FROM alarm_logs WHERE created_at >= ?", (cutoff,))
        return int(row["n"]) if row else 0
