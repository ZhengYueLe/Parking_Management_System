# -*- coding: utf-8 -*-
"""
智慧停车场监控系统 —— Web 端业务规则引擎（T2.2）
======================================================================

职责（严格按《AI开发总规范》§9.3 与 §11 仲裁表）：

1. **车牌事件去重**：维护 `last_plate_key = (plateNumber, eventTime)`，
   仅当指纹变化且 `plateNumber` 非空时才处理，避免 Jetson 60s 内重复上报导致重复抬杆 / 重复计费。

2. **入场放行**（该车牌无 `status='IN'` 的在场记录）：
   - 白名单 → 直接抬杆（`gear_OPEN`），计费标记 `is_whitelist=1`；
   - 非白名单且 `freeSpots > 0` → 抬杆放行，插入在场记录；
   - 非白名单且 `freeSpots == 0` → **不抬杆**，推送「车位已满，拒绝入场」。

3. **出场结算**（该车牌有在场记录）：
   - `duration_sec < reentry_min_gap_sec(15)` → 视为同一次入场抖动，**忽略**；
   - `duration_sec >= 15` → 判定出场，按 §9.3 公式计费，更新记录为 `OUT`，
     自动下发 `gear_OPEN` 放行并生成语音播报文本。

4. **告警生成**：检测 `fireStatus` / `smokeStatus` / `parkingRegular`
   的**状态跳变**（False→True 或违停车牌变化），生成去重告警并持久化到 SQLite。

5. **时序入库**：把温湿度 / 光照 / 空闲车位写入 `telemetry_history`，
   供 ECharts 折线图使用。

设计铁律：
- 本模块**不直接**依赖 FastAPI，可独立单元测试；
- 所有「下发命令」都通过注入的 `command_sender(service_id, command_name, paras) -> (ok, msg)` 回调完成，
  因此 `huawei_cloud` / `gateway_direct` / `local_mock` 三种模式都能无缝驱动规则；
- 任何异常都被捕获并记入 `self.last_error`，**绝不向上抛**，保证后台协程不会因单次脏数据而崩溃。
"""

import logging
import math
import os
import sqlite3
import threading
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"

# 与 rpi5_gateway/db_manager.py 的表结构保持一致（Web 端独立库）
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS whitelist_plates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plate_number TEXT NOT NULL UNIQUE,
    owner_name TEXT DEFAULT '',
    note TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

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
CREATE INDEX IF NOT EXISTS idx_web_records_status ON parking_records(status, id DESC);
CREATE INDEX IF NOT EXISTS idx_web_records_plate ON parking_records(plate_number, status);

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
CREATE INDEX IF NOT EXISTS idx_web_alarms_id ON alarm_logs(id DESC);

CREATE TABLE IF NOT EXISTS telemetry_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device TEXT NOT NULL,
    service_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    temperature REAL,
    humidity INTEGER,
    ambient_light INTEGER,
    free_spots INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_web_telemetry_id ON telemetry_history(id DESC);
"""

STATUS_IN = "IN"
STATUS_OUT = "OUT"

ALERT_FIRE = "FIRE"
ALERT_SMOKE = "SMOKE"
ALERT_ILLEGAL_PARKING = "ILLEGAL_PARKING"

SERVICE_LIGHT = "LightMonitor"
SERVICE_FIRE = "FireMonitor"
SERVICE_SMOKE = "SmokeMonitor"
SERVICE_VEHICLE = "VehicleMonitor"
SERVICE_ENV_PARKING = "EnvParkingMonitor"

COMMAND_GEAR_OPEN = "gear_OPEN"

# 告警中文文案（同时用于语音播报）
ALERT_MESSAGES = {
    ALERT_FIRE: "警告，检测到火焰！",
    ALERT_SMOKE: "警告，检测到烟雾！",
    ALERT_ILLEGAL_PARKING: "警告，车辆 %s 违停！",
}

# CommandSender: (service_id, command_name, paras) -> (ok, msg)
CommandSender = Callable[[str, str, Dict[str, Any]], Tuple[bool, str]]


def _now() -> datetime:
    return datetime.now()


def _now_str() -> str:
    return _now().strftime(TIME_FORMAT)


def _parse_time(text: str) -> Optional[datetime]:
    try:
        return datetime.strptime(str(text), TIME_FORMAT)
    except (ValueError, TypeError):
        return None


def _to_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class RuleEngine:
    """Web 端业务规则引擎。

    参数
    ----
    db_path:
        Web 端 SQLite 路径（默认 `./data/parking_web.db`）。
    rules_cfg:
        `config.yaml` 的 `parking_rules` 段。
    jetson_cfg:
        `config.yaml` 的 `jetson` 段（取 `reentry_min_gap_sec`）。
    command_sender:
        下发命令的回调 `(service_id, command_name, paras) -> (ok, msg)`。
        为 None 时规则引擎只记账、不抬杆（用于纯单元测试）。
    """

    def __init__(
        self,
        db_path: str = "./data/parking_web.db",
        rules_cfg: Optional[Dict[str, Any]] = None,
        jetson_cfg: Optional[Dict[str, Any]] = None,
        command_sender: Optional[CommandSender] = None,
    ) -> None:
        self.db_path = db_path
        self.rules = dict(rules_cfg or {})
        self.jetson = dict(jetson_cfg or {})
        self.command_sender = command_sender

        # 计费参数（§9.3）
        self.total_spots = _to_int(self.rules.get("total_spots"), 1)
        self.free_duration_sec = _to_int(self.rules.get("free_duration_sec"), 10)
        self.billing_unit_sec = max(1, _to_int(self.rules.get("billing_unit_sec"), 10))
        self.rate_per_unit = _to_float(self.rules.get("rate_per_unit"), 1.0)
        # 路线 C：true = 非白名单车辆一律拒绝抬杆（演示权限控制）
        self.reject_unknown_plate = bool(self.rules.get("reject_unknown_plate", False))
        self.reentry_min_gap_sec = _to_int(
            self.jetson.get("reentry_min_gap_sec"), 15)

        self._lock = threading.RLock()
        # 目录必须在 sqlite3.connect 之前建好，否则报 "unable to open database file"
        if self.db_path != ":memory:":
            parent = os.path.dirname(os.path.abspath(self.db_path))
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

        # 去重与跳变检测状态
        self.last_plate_key: Tuple[str, str] = ("", "")
        self._prev_flags: Dict[str, Any] = {
            "fire": False,
            "smoke": False,
            "illegal": False,
            "illegal_plate": "",
        }
        # 最近一次产生的新告警（供 WS 广播带出去）
        self.pending_alerts: List[Dict[str, Any]] = []
        # 最近一次产生的审核/播报日志
        self.pending_logs: List[Dict[str, Any]] = []
        self.last_error = ""

        self.seed_default_whitelist(self.rules.get("default_whitelist") or [])

    # ------------------------------------------------------------------ 初始化
    def _init_db(self) -> None:
        parent = os.path.dirname(os.path.abspath(self.db_path))
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        with self._lock:
            try:
                self._conn.execute("PRAGMA journal_mode=WAL;")
                self._conn.execute("PRAGMA synchronous=NORMAL;")
            except sqlite3.DatabaseError:
                pass
            self._conn.executescript(SCHEMA_SQL)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    # ------------------------------------------------------------------ 白名单
    def seed_default_whitelist(self, items: List[Dict[str, Any]]) -> None:
        """按 `config.yaml` 的 `parking_rules.default_whitelist` 预置白名单（幂等）。"""
        if not items:
            return
        with self._lock:
            for item in items:
                if not isinstance(item, dict):
                    continue
                plate = str(item.get("plate") or item.get("plate_number") or "").strip()
                if not plate:
                    continue
                try:
                    self._conn.execute(
                        "INSERT OR IGNORE INTO whitelist_plates"
                        " (plate_number, owner_name, note, created_at) VALUES (?,?,?,?)",
                        (plate, str(item.get("owner") or item.get("owner_name") or ""),
                         str(item.get("note") or ""), _now_str()),
                    )
                except sqlite3.DatabaseError as exc:
                    logger.warning("seed whitelist failed: %s", exc)
            self._conn.commit()

    def is_whitelisted(self, plate: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM whitelist_plates WHERE plate_number = ?", (plate,)
            ).fetchone()
        return row is not None

    def list_whitelist(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, plate_number, owner_name, note, created_at"
                " FROM whitelist_plates ORDER BY id DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def add_whitelist(self, plate: str, owner_name: str = "", note: str = "") -> Tuple[bool, str]:
        plate = (plate or "").strip()
        if not plate:
            return False, "plate_number 不能为空"
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO whitelist_plates (plate_number, owner_name, note, created_at)"
                    " VALUES (?,?,?,?)",
                    (plate, owner_name or "", note or "", _now_str()),
                )
                self._conn.commit()
                return True, "ok"
            except sqlite3.IntegrityError:
                return False, "车牌 %s 已在白名单中" % plate
            except sqlite3.DatabaseError as exc:
                return False, "写入白名单失败：%s" % exc

    def delete_whitelist(self, plate: str) -> Tuple[bool, str]:
        plate = (plate or "").strip()
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM whitelist_plates WHERE plate_number = ?", (plate,))
            self._conn.commit()
        if cur.rowcount:
            return True, "ok"
        return False, "白名单中不存在车牌 %s" % plate

    # ------------------------------------------------------------------ 查询
    def _find_active_record(self, plate: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM parking_records WHERE plate_number = ? AND status = ?"
                " ORDER BY id DESC LIMIT 1",
                (plate, STATUS_IN),
            ).fetchone()
        return dict(row) if row else None

    def list_records(self, limit: int = 50) -> List[Dict[str, Any]]:
        limit = max(1, min(_to_int(limit, 50), 500))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM parking_records ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def list_alarms(self, limit: int = 50) -> List[Dict[str, Any]]:
        limit = max(1, min(_to_int(limit, 50), 500))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM alarm_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        alarms = [dict(r) for r in rows]
        # 与 WS 广播里的 latest_alert 保持同一形状：补一个可直接用的图片地址，
        # 前端既可以读 snapshot 自己拼，也可以直接用 snapshot_url。
        for item in alarms:
            snap = item.get("snapshot") or ""
            item["snapshot_url"] = ("/api/proxy/snapshot/%s" % snap) if snap else ""
        return alarms

    def list_history(self, limit: int = 30) -> List[Dict[str, Any]]:
        """返回按时间**升序**的时序点，供 ECharts 直接使用。"""
        limit = max(1, min(_to_int(limit, 30), 500))
        with self._lock:
            rows = self._conn.execute(
                "SELECT created_at, temperature, humidity,"
                " ambient_light, free_spots FROM telemetry_history"
                " ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        points = [dict(r) for r in rows]
        points.reverse()
        return points

    # ------------------------------------------------------------------ 内部：命令下发
    def _open_gate(self) -> Tuple[bool, str]:
        """下发 `gear_OPEN`。无 sender 时视为"仅记账"成功。"""
        if self.command_sender is None:
            return True, "no command_sender (dry)"
        try:
            return self.command_sender(SERVICE_VEHICLE, COMMAND_GEAR_OPEN, {})
        except Exception as exc:  # noqa: BLE001
            logger.exception("open gate failed")
            return False, "抬杆命令异常：%s" % exc

    # ------------------------------------------------------------------ 内部：日志与告警
    def _push_log(self, text: str, level: str = "info", plate: str = "") -> None:
        entry = {"time": _now_str(), "level": level, "message": text, "plate": plate}
        self.pending_logs.append(entry)
        if len(self.pending_logs) > 50:
            self.pending_logs = self.pending_logs[-50:]
        logger.info("[rule] %s", text)

    def _push_alert(self, alarm_type: str, service_id: str, message: str,
                    plate: str = "", snapshot: str = "",
                    event_time: str = "") -> Dict[str, Any]:
        event_time = event_time or _now_str()
        created_at = _now_str()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO alarm_logs (alarm_type, service_id, message, plate_number,"
                " snapshot, event_time, created_at) VALUES (?,?,?,?,?,?,?)",
                (alarm_type, service_id, message, plate or "", snapshot or "",
                 event_time, created_at),
            )
            self._conn.commit()
            alert_id = cur.lastrowid
        alert = {
            "id": alert_id,
            "type": alarm_type,
            "message": message,
            "plate": plate or "",
            "snapshot_url": ("/api/proxy/snapshot/%s" % snapshot) if snapshot else "",
            "time": event_time,
        }
        self.pending_alerts.append(alert)
        if len(self.pending_alerts) > 50:
            self.pending_alerts = self.pending_alerts[-50:]
        logger.warning("[alert] %s %s", alarm_type, message)
        return alert

    def drain_alerts(self) -> List[Dict[str, Any]]:
        """取走并清空待广播告警。"""
        with self._lock:
            out = list(self.pending_alerts)
            self.pending_alerts = []
        return out

    def drain_logs(self) -> List[Dict[str, Any]]:
        with self._lock:
            out = list(self.pending_logs)
            self.pending_logs = []
        return out

    # ------------------------------------------------------------------ 核心：计费
    def calculate_fee(self, duration_sec: int, is_whitelist: bool) -> float:
        """§9.3 计费公式。

        `fee = 0.0`（白名单 或 `duration_sec <= free_duration_sec`），
        否则 `fee = ceil((duration_sec - free_duration_sec) / billing_unit_sec) * rate_per_unit`。
        """
        if is_whitelist or duration_sec <= self.free_duration_sec:
            return 0.0
        units = math.ceil((duration_sec - self.free_duration_sec) / float(self.billing_unit_sec))
        return round(units * self.rate_per_unit, 2)

    # ------------------------------------------------------------------ 核心：车牌事件
    def _resolve_free_spots(self, env: Dict[str, Any]) -> int:
        """从 EnvParkingMonitor 解析当前空闲车位数。

        路线 C（红外全部取消）下，车位数完全由 Jetson 的 YOLO 检测框反推后上报，
        因此 **`freeSpots` 缺失时必须按「车位已满」处理，不能回退成 `total_spots`**。

        历史 bug：原实现是 `_to_int(env.get("freeSpots"), self.total_spots)`，
        首帧还没收到 Jetson 上报时 `freeSpots` 为 None，被回退成 total_spots(=3)，
        于是「车位已满」被误判为「有 3 个空位」，临停车照样放行。

        兼容处理：若终端只给了 `totalSpots` 和 `usedSpots`，用两者相减。
        """
        raw = env.get("freeSpots")
        if raw is not None:
            return max(0, _to_int(raw, 0))

        # 部分终端可能上报「已占用数」而不是「空闲数」
        used = env.get("usedSpots")
        if used is not None:
            total = _to_int(env.get("totalSpots"), self.total_spots)
            return max(0, total - _to_int(used, total))

        # 拿不到可靠的车位数据时，保守判为「已满」，避免超卖车位
        return 0

    def handle_plate_event(self, plate: str, event_time: str,
                           free_spots: int) -> Dict[str, Any]:
        """处理一次车牌识别事件。返回处理结果字典（便于测试与前端展示）。"""
        result: Dict[str, Any] = {
            "plate": plate, "event_time": event_time,
            "action": "ignored", "gate_opened": False, "message": "",
            "fee": 0.0, "duration_sec": 0,
        }
        if not plate:
            result["message"] = "空车牌，忽略"
            return result

        record = self._find_active_record(plate)
        now = _now()

        # ---------------- 入场分支
        if record is None:
            is_wl = self.is_whitelisted(plate)
            # 路线 C：reject_unknown_plate=True 时，非白名单一律拒绝，
            # 不再"有空位就放行"。这是演示权限控制的关键开关。
            allow_stranger = (free_spots > 0) and not self.reject_unknown_plate

            if is_wl or allow_stranger:
                ok, msg = self._open_gate()
                with self._lock:
                    self._conn.execute(
                        "INSERT INTO parking_records (plate_number, status, entry_time,"
                        " is_whitelist, note) VALUES (?,?,?,?,?)",
                        (plate, STATUS_IN, now.strftime(TIME_FORMAT),
                         1 if is_wl else 0,
                         "白名单入场" if is_wl else "临停入场"),
                    )
                    self._conn.commit()
                result["action"] = "entry"
                result["gate_opened"] = ok
                result["is_whitelist"] = is_wl
                if is_wl:
                    result["message"] = "白名单车辆 %s 自动抬杆放行" % plate
                else:
                    result["message"] = "临停车 %s 入场，剩余车位 %d，自动抬杆放行" % (
                        plate, free_spots)
                if not ok:
                    result["message"] += "（抬杆失败：%s）" % msg
                self._push_log(result["message"], plate=plate)
            else:
                result["action"] = "rejected"
                # 拒绝原因要准确：两种拒绝条件可能同时成立，优先报更具体的那个
                if self.reject_unknown_plate:
                    result["message"] = "陌生车牌 %s，未授权，拒绝抬杆" % plate
                elif free_spots <= 0:
                    result["message"] = "车位已满（剩余 %d），临停车 %s 拒绝入场" % (
                        free_spots, plate)
                else:
                    result["message"] = "临停车 %s 拒绝入场" % plate
                self._push_log(result["message"], level="warn", plate=plate)
            return result

        # ---------------- 出场分支
        entry_dt = _parse_time(record.get("entry_time") or "")
        if entry_dt is None:
            # 入场时间损坏：按"立即出场、0 元"兜底，避免记录永久卡在 IN
            duration_sec = 0
        else:
            duration_sec = int((now - entry_dt).total_seconds())

        if duration_sec < self.reentry_min_gap_sec:
            result["action"] = "ignored"
            result["duration_sec"] = duration_sec
            result["message"] = ("车牌 %s 距入场仅 %d 秒（<%d 秒），视为同一次入场抖动，忽略"
                                 % (plate, duration_sec, self.reentry_min_gap_sec))
            return result

        is_wl = bool(record.get("is_whitelist"))
        fee = self.calculate_fee(duration_sec, is_wl)
        ok, msg = self._open_gate()
        with self._lock:
            self._conn.execute(
                "UPDATE parking_records SET status = ?, exit_time = ?, duration_sec = ?,"
                " fee = ?, note = ? WHERE id = ?",
                (STATUS_OUT, now.strftime(TIME_FORMAT), duration_sec, fee,
                 "白名单出场" if is_wl else "临停出场", record["id"]),
            )
            self._conn.commit()
        result["action"] = "exit"
        result["gate_opened"] = ok
        result["duration_sec"] = duration_sec
        result["fee"] = fee
        result["is_whitelist"] = is_wl
        result["message"] = ("车辆 %s 出场，停车 %d 秒，缴费 %.2f 元，祝您一路顺风"
                             % (plate, duration_sec, fee))
        if not ok:
            result["message"] += "（抬杆失败：%s）" % msg
        self._push_log(result["message"], plate=plate)
        return result

    # ------------------------------------------------------------------ 核心：一帧状态处理
    def process_state(self, services: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
        """处理一帧完整状态：车牌事件 + 告警跳变 + 时序入库。

        返回 `{"plate_result": {...} | None, "alerts": [...], "logs": [...]}`。
        """
        out: Dict[str, Any] = {"plate_result": None, "alerts": [], "logs": []}
        try:
            services = services or {}
            veh = services.get(SERVICE_VEHICLE) or {}
            fire = services.get(SERVICE_FIRE) or {}
            smoke = services.get(SERVICE_SMOKE) or {}
            light = services.get(SERVICE_LIGHT) or {}
            env = services.get(SERVICE_ENV_PARKING) or {}

            # ---------------- 1) 车牌事件去重（§9.3 第 1 条）
            plate = str(veh.get("plateNumber") or "").strip()
            event_time = str(veh.get("eventTime") or "").strip()
            key = (plate, event_time)
            if plate and key != self.last_plate_key:
                self.last_plate_key = key
                out["plate_result"] = self.handle_plate_event(
                    plate, event_time, self._resolve_free_spots(env))

            # ---------------- 2) 告警跳变检测
            self._detect_alerts(veh, fire, smoke)

            # ---------------- 3) 时序入库（供 ECharts）
            self._record_telemetry(env, light)

        except Exception as exc:  # noqa: BLE001 - 后台协程绝不能因脏数据崩掉
            self.last_error = "规则引擎处理异常：%s" % exc
            logger.exception("process_state failed")
        out["alerts"] = self.drain_alerts()
        out["logs"] = self.drain_logs()
        return out

    # ------------------------------------------------------------------ 告警跳变
    def _detect_alerts(self, veh: Dict[str, Any], fire: Dict[str, Any],
                       smoke: Dict[str, Any]) -> None:
        flags = self._prev_flags

        # 火警
        fire_now = _to_bool(fire.get("fireStatus"))
        if fire_now and not flags["fire"]:
            self._push_alert(ALERT_FIRE, SERVICE_FIRE, ALERT_MESSAGES[ALERT_FIRE])
        flags["fire"] = fire_now

        # 烟雾
        smoke_now = _to_bool(smoke.get("smokeStatus"))
        if smoke_now and not flags["smoke"]:
            self._push_alert(ALERT_SMOKE, SERVICE_SMOKE, ALERT_MESSAGES[ALERT_SMOKE])
        flags["smoke"] = smoke_now

        # 违停（parkingRegular False → 违停；同一车牌不重复告警）
        parking_regular = veh.get("parkingRegular")
        illegal_now = parking_regular is not None and not _to_bool(parking_regular)
        illegal_plate = str(veh.get("illegalPlate") or "").strip()
        if illegal_now and (not flags["illegal"] or illegal_plate != flags["illegal_plate"]):
            plate = illegal_plate or str(veh.get("plateNumber") or "").strip()
            self._push_alert(
                ALERT_ILLEGAL_PARKING, SERVICE_VEHICLE,
                ALERT_MESSAGES[ALERT_ILLEGAL_PARKING] % (plate or "未知车辆"),
                plate=plate,
                snapshot=str(veh.get("snapshot") or ""),
                event_time=str(veh.get("eventTime") or ""),
            )
        flags["illegal"] = illegal_now
        flags["illegal_plate"] = illegal_plate

    # ------------------------------------------------------------------ 时序入库
    def _record_telemetry(self, env: Dict[str, Any], light: Dict[str, Any]) -> None:
        temperature = _to_float(env.get("temperature"), 0.0)
        humidity = _to_int(env.get("humidity"), 0)
        free_spots = _to_int(env.get("freeSpots"), 0)
        ambient_light = _to_int(light.get("ambientLight"), 0)
        import json as _json
        payload = _json.dumps({
            "temperature": temperature, "humidity": humidity,
            "ambientLight": ambient_light,
            "freeSpots": free_spots,
        }, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                "INSERT INTO telemetry_history (device, service_id, payload_json,"
                " temperature, humidity, ambient_light, free_spots, created_at)"
                " VALUES (?,?,?,?,?,?,?,?)",
                ("gateway", SERVICE_ENV_PARKING, payload, temperature, humidity,
                 ambient_light, free_spots, _now_str()),
            )
            # 只保留最近 2000 行，避免演示环境无限增长
            self._conn.execute(
                "DELETE FROM telemetry_history WHERE id NOT IN"
                " (SELECT id FROM telemetry_history ORDER BY id DESC LIMIT 2000)"
            )
            self._conn.commit()
