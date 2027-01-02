# -*- coding: utf-8 -*-
"""Web 端业务规则引擎。

职责：
1. 车牌事件去重（plateNumber + eventTime 指纹变化才处理）；
2. 白名单车辆自动下发 GEAR_OPEN 抬杆（拓展要求 2：资格校验后自动放行）；
3. 临停入场/出场与计费（有空位放行、车位已满拒绝、重复识别抖动忽略）；
4. 火焰 / 烟雾 / 违停状态跳变生成去重告警并落库；
5. 环境时序入库，供曲线图使用；
6. 记录网关↔设备 JSON 消息（严格按《说明.md》接口规范）。
"""

import logging
import math
import threading
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from config import protocol as pc
from crud.parking import ParkingCRUD

logger = logging.getLogger(__name__)

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
CommandSender = Callable[[str, str, Dict[str, Any]], Tuple[bool, str]]


def _to_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _parse_time(text: str) -> Optional[datetime]:
    try:
        return datetime.strptime(str(text), TIME_FORMAT)
    except (ValueError, TypeError):
        return None


class RuleEngine:
    def __init__(self, crud: ParkingCRUD, rules_cfg: Optional[Dict[str, Any]] = None,
                 jetson_cfg: Optional[Dict[str, Any]] = None,
                 command_sender: Optional[CommandSender] = None,
                 message_hook: Optional[Callable[[str, Dict[str, Any]], None]] = None) -> None:
        self.crud = crud
        self.rules = dict(rules_cfg or {})
        self.jetson = dict(jetson_cfg or {})
        self.command_sender = command_sender
        self.message_hook = message_hook

        self.total_spots = _to_int(self.rules.get("total_spots"), 12)
        self.free_duration_sec = _to_int(self.rules.get("free_duration_sec"), 600)
        self.billing_unit_sec = max(1, _to_int(self.rules.get("billing_unit_sec"), 1800))
        self.rate_per_unit = _to_float(self.rules.get("rate_per_unit"), 2.0)
        self.reject_unknown_plate = bool(self.rules.get("reject_unknown_plate", False))
        self.reentry_min_gap_sec = _to_int(self.jetson.get("reentry_min_gap_sec"), 15)

        self._lock = threading.RLock()
        self.last_plate_key: Tuple[str, str] = ("", "")
        self._prev_flags: Dict[str, Any] = {
            "fire": False, "smoke": False, "illegal": False, "illegal_plate": "",
        }
        self.pending_alerts: List[Dict[str, Any]] = []
        self.pending_logs: List[Dict[str, Any]] = []
        self.last_error = ""

        self.crud.seed_whitelist(self.rules.get("default_whitelist") or [])
        # 首次启动时记录设备端上报的职责清单（幂等，避免重复入库）
        if not self.crud.db.query_one(
                "SELECT 1 FROM gateway_messages WHERE msg_type = 'dev_duties' LIMIT 1"):
            self.crud.add_message("uplink", pc.make_dev_duties_msg())

    # ------------------------------------------------------------------ 命令 / 消息
    def _send_command(self, service_id: str, command_name: str,
                      paras: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
        paras = paras or {}
        msg = pc.make_command_msg(service_id, command_name, paras)
        if self.message_hook:
            self.message_hook("downlink", msg)
        if self.command_sender is None:
            return True, "no command_sender (dry)"
        try:
            return self.command_sender(service_id, command_name, paras)
        except Exception as exc:  # noqa: BLE001
            return False, "下发命令异常：%s" % exc

    def log_message(self, direction: str, payload: Dict[str, Any]) -> None:
        self.crud.add_message(direction, payload)
        if self.message_hook:
            self.message_hook(direction, payload)

    def _push_log(self, text: str, level: str = "info", plate: str = "") -> None:
        entry = {"time": pc.now_str(), "level": level, "message": text, "plate": plate}
        self.pending_logs.append(entry)
        if len(self.pending_logs) > 50:
            self.pending_logs = self.pending_logs[-50:]
        logger.info("[rule] %s", text)

    def _push_alert(self, alarm_type: str, service_id: str, message: str,
                    plate: str = "", event_time: str = "", snapshot: str = "") -> Dict[str, Any]:
        event_time = event_time or pc.now_str()
        alarm_id = self.crud.add_alarm(alarm_type, service_id, message, plate, event_time, snapshot)
        alert = {"id": alarm_id, "type": alarm_type, "message": message,
                 "plate": plate, "time": event_time, "snapshot": snapshot}
        self.pending_alerts.append(alert)
        if len(self.pending_alerts) > 50:
            self.pending_alerts = self.pending_alerts[-50:]
        logger.warning("[alert] %s %s", alarm_type, message)
        return alert

    def drain_alerts(self) -> List[Dict[str, Any]]:
        with self._lock:
            out = list(self.pending_alerts)
            self.pending_alerts = []
        return out

    def drain_logs(self) -> List[Dict[str, Any]]:
        with self._lock:
            out = list(self.pending_logs)
            self.pending_logs = []
        return out

    # ------------------------------------------------------------------ 授权校验与抬杆
    def handle_access_auth(self, plate: str, authorized: Optional[bool] = None) -> Dict[str, Any]:
        """拓展要求 2：收到人脸/车牌识别结果后校验进入资格，自动下发 GEAR_OPEN。"""
        plate = (plate or "").strip()
        eligible = self.crud.is_whitelisted(plate) if authorized is None else bool(authorized)
        result: Dict[str, Any] = {"plate": plate, "authorized": eligible,
                                  "gate_opened": False, "action": "rejected", "message": ""}
        if eligible:
            ok, msg = self._send_command(pc.SERVICE_ACCESS, pc.COMMAND_GEAR_OPEN, {})
            result["action"] = "auto_open"
            result["gate_opened"] = ok
            result["message"] = "资格校验通过，车牌 %s 自动抬杆放行" % plate
            if not ok:
                result["message"] += "（抬杆失败：%s）" % msg
            self._push_log(result["message"], plate=plate)
        else:
            result["message"] = "车牌 %s 未通过进入资格校验，拒绝抬杆" % plate
            self._push_log(result["message"], level="warn", plate=plate)
        return result

    # ------------------------------------------------------------------ 计费与车牌事件
    def calculate_fee(self, duration_sec: int, is_whitelist: bool) -> float:
        if is_whitelist or duration_sec <= self.free_duration_sec:
            return 0.0
        units = math.ceil((duration_sec - self.free_duration_sec) / float(self.billing_unit_sec))
        return round(units * self.rate_per_unit, 2)

    def handle_plate_event(self, plate: str, event_time: str,
                           free_spots: int) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "plate": plate, "event_time": event_time, "action": "ignored",
            "gate_opened": False, "message": "", "fee": 0.0, "duration_sec": 0,
        }
        if not plate:
            result["message"] = "空车牌，忽略"
            return result

        record = self.crud.find_active_record(plate)
        now = datetime.now()

        # ---- 入场分支（含白名单自动抬杆）
        if record is None:
            is_wl = self.crud.is_whitelisted(plate)
            allow_stranger = (free_spots > 0) and not self.reject_unknown_plate
            if is_wl or allow_stranger:
                ok, msg = self._send_command(pc.SERVICE_ACCESS, pc.COMMAND_GEAR_OPEN, {})
                self.crud.insert_record(plate, event_time or pc.now_str(), is_wl,
                                        "白名单自动抬杆" if is_wl else "临停入场")
                result.update({
                    "action": "entry", "gate_opened": ok, "is_whitelist": is_wl,
                    "message": ("白名单车辆 %s 自动抬杆放行" % plate) if is_wl
                    else ("临停车 %s 入场，剩余车位 %d，自动抬杆放行" % (plate, free_spots)),
                })
                if not ok:
                    result["message"] += "（抬杆失败：%s）" % msg
                self._push_log(result["message"], plate=plate)
            else:
                result["action"] = "rejected"
                result["message"] = ("陌生车牌 %s，未授权，拒绝抬杆" % plate
                                     if self.reject_unknown_plate else
                                     "车位已满（剩余 %d），临停车 %s 拒绝入场" % (free_spots, plate))
                self._push_log(result["message"], level="warn", plate=plate)
            return result

        # ---- 出场分支
        entry_dt = _parse_time(record.get("entry_time") or "")
        duration_sec = int((now - entry_dt).total_seconds()) if entry_dt else 0
        if duration_sec < self.reentry_min_gap_sec:
            result["duration_sec"] = duration_sec
            result["message"] = ("车牌 %s 距入场仅 %d 秒（<%d 秒），视为同一次识别抖动，忽略"
                                 % (plate, duration_sec, self.reentry_min_gap_sec))
            return result

        is_wl = bool(record.get("is_whitelist"))
        fee = self.calculate_fee(duration_sec, is_wl)
        ok, msg = self._send_command(pc.SERVICE_ACCESS, pc.COMMAND_GEAR_OPEN, {})
        self.crud.finish_record(record["id"], pc.now_str(), duration_sec, fee,
                                "白名单出场" if is_wl else "临停出场")
        result.update({
            "action": "exit", "gate_opened": ok, "duration_sec": duration_sec,
            "fee": fee, "is_whitelist": is_wl,
            "message": "车辆 %s 出场，停车 %d 秒，缴费 %.2f 元" % (plate, duration_sec, fee),
        })
        if not ok:
            result["message"] += "（抬杆失败：%s）" % msg
        self._push_log(result["message"], plate=plate)
        return result

    # ------------------------------------------------------------------ 一帧状态处理
    def process_state(self, services: Dict[str, Dict[str, Any]],
                      extra_event: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        out: Dict[str, Any] = {"plate_result": None, "alerts": [], "logs": []}
        try:
            services = services or {}
            access = services.get(pc.SERVICE_ACCESS) or {}
            veh = services.get(pc.SERVICE_VEHICLE) or {}
            fire = services.get(pc.SERVICE_FIRE) or {}
            smoke = services.get(pc.SERVICE_SMOKE) or {}
            light = services.get(pc.SERVICE_LIGHT) or {}
            env = services.get(pc.SERVICE_ENV) or {}

            # 1) 资格校验事件（拓展要求 2，优先于普通车牌事件）
            if extra_event and extra_event.get("kind") == "access_auth":
                out["plate_result"] = self.handle_access_auth(
                    str(extra_event.get("plate") or ""), extra_event.get("authorized"))
                self.last_plate_key = (str(access.get("plateNumber") or ""),
                                       str(access.get("eventTime") or ""))

            # 2) 车牌事件去重
            plate = str(access.get("plateNumber") or "").strip()
            event_time = str(access.get("eventTime") or "").strip()
            key = (plate, event_time)
            if plate and key != self.last_plate_key:
                self.last_plate_key = key
                free_spots = _resolve_free_spots(env, self.total_spots)
                out["plate_result"] = self.handle_plate_event(plate, event_time, free_spots)

            # 3) 告警跳变
            self._detect_alerts(veh, fire, smoke)

            # 4) 时序入库
            self._record_telemetry(env, light)
        except Exception as exc:  # noqa: BLE001
            self.last_error = "规则引擎处理异常：%s" % exc
            logger.exception("process_state failed")
        out["alerts"] = self.drain_alerts()
        out["logs"] = self.drain_logs()
        return out

    def _detect_alerts(self, veh: Dict[str, Any], fire: Dict[str, Any],
                       smoke: Dict[str, Any]) -> None:
        flags = self._prev_flags
        fire_now = _to_bool(fire.get("fireStatus"))
        if fire_now and not flags["fire"]:
            self._push_alert("FIRE", pc.SERVICE_FIRE, "警告，检测到火焰！")
        flags["fire"] = fire_now

        smoke_now = _to_bool(smoke.get("smokeStatus"))
        if smoke_now and not flags["smoke"]:
            self._push_alert("SMOKE", pc.SERVICE_SMOKE, "警告，检测到烟雾！")
        flags["smoke"] = smoke_now

        parking_regular = veh.get("parkingRegular")
        illegal_now = parking_regular is not None and not _to_bool(parking_regular)
        illegal_plate = str(veh.get("illegalPlate") or "").strip()
        if illegal_now and (not flags["illegal"] or illegal_plate != flags["illegal_plate"]):
            plate = illegal_plate or str(veh.get("plateNumber") or "").strip()
            snapshot = str(veh.get("snapshot") or "").strip()
            self._push_alert("ILLEGAL_PARKING", pc.SERVICE_VEHICLE,
                             "警告，车辆 %s 违停！" % (plate or "未知车辆"),
                             plate, str(veh.get("eventTime") or ""), snapshot)
        flags["illegal"] = illegal_now
        flags["illegal_plate"] = illegal_plate

    def _record_telemetry(self, env: Dict[str, Any], light: Dict[str, Any]) -> None:
        self.crud.add_telemetry(
            _to_float(env.get("temperature"), 0.0),
            _to_int(env.get("humid"), 0),
            _to_int(env.get("ambientLight"), 0),
            _to_int(light.get("lightBrightness"), 0),
            _to_int(env.get("freeSpots"), 0),
        )


def _resolve_free_spots(env: Dict[str, Any], total_spots: int) -> int:
    """freeSpots 缺失时按「已满」保守处理，避免超卖车位。"""
    raw = env.get("freeSpots")
    if raw is not None:
        return max(0, _to_int(raw, 0))
    used = env.get("usedSpots")
    if used is not None:
        total = _to_int(env.get("totalSpots"), total_spots)
        return max(0, total - _to_int(used, total))
    return 0
