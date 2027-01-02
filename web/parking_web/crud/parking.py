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

    # ------------------------------------------------------------------ 白名单
    def list_whitelist(self) -> List[Dict[str, Any]]:
        return self.db.query_all(
            "SELECT id, plate_number, owner_name, note, created_at"
            " FROM whitelist_plates ORDER BY id DESC")

    def seed_whitelist(self, items: List[Dict[str, Any]]) -> None:
        for item in items or []:
            if not isinstance(item, dict):
                continue
            plate = str(item.get("plate") or item.get("plate_number") or "").strip()
            if not plate:
                continue
            try:
                self.db.execute(
                    "INSERT OR IGNORE INTO whitelist_plates"
                    " (plate_number, owner_name, note, created_at) VALUES (?,?,?,?)",
                    (plate, str(item.get("owner") or item.get("owner_name") or ""),
                     str(item.get("note") or ""), now_str()),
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
            return True, "ok"
        except Exception as exc:  # noqa: BLE001
            if "UNIQUE" in str(exc).upper():
                return False, "车牌 %s 已在白名单中" % plate
            return False, "写入白名单失败：%s" % exc

    def delete_whitelist(self, plate: str) -> Tuple[bool, str]:
        cur = self.db.execute(
            "DELETE FROM whitelist_plates WHERE plate_number = ?", ((plate or "").strip(),))
        if cur.rowcount:
            return True, "ok"
        return False, "白名单中不存在 %s" % plate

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
        self.db.execute(
            "DELETE FROM telemetry_history WHERE id NOT IN"
            " (SELECT id FROM telemetry_history ORDER BY id DESC LIMIT 2000)")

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
