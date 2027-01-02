# -*- coding: utf-8 -*-
"""Web 端业务规则引擎。

业务规则（与 Jetson 终端 LotStateMachine 对齐）：
1. 车牌事件去重：以 (plateNumber, eventTime) 为指纹，并持久化到
   gate_command_attempts，避免 Web 重启后影子/AMQP 中的历史事件被重放；
2. 第一次识别到车牌记为入场：白名单直接放行且车费恒为 0；非白名单在有空位时
   放行并登记在场，离场时按公式计费；车位已满时拒绝临停入场；
3. 离场由「摄像头连续看不到车牌」触发：终端重发同一车牌 + 新 eventTime，
   Web 端走出场结算分支，用设备上报的离场时刻计算停车时长与费用；
4. 抬杆命令下发成功才写进出场账本，失败只记账不登记，避免账实不符；
5. 火焰 / 烟雾 / 违停状态跳变生成去重告警并落库；
6. 环境时序入库（字段完整 + 相同样本节流），供曲线图使用；
7. 记录网关↔设备 JSON 消息（严格按《说明.md》接口规范）。
"""

import logging
import math
import threading
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from config import protocol as pc
from crud.parking import ParkingCRUD

logger = logging.getLogger(__name__)

TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
CommandSender = Callable[..., tuple]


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
    """兼容终端的 `%Y-%m-%d %H:%M:%S` 与云端的 ISO 8601 时间字符串。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, TIME_FORMAT)
    except ValueError:
        pass
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return value.astimezone().replace(tzinfo=None) if value.tzinfo is not None else value
    except (ValueError, TypeError):
        return None


class RuleEngine:
    def __init__(self, crud: ParkingCRUD, rules_cfg: Optional[Dict[str, Any]] = None,
                 jetson_cfg: Optional[Dict[str, Any]] = None,
                 command_sender: Optional[CommandSender] = None,
                 message_hook: Optional[Callable[[str, Dict[str, Any]], None]] = None,
                 telemetry_interval_sec: float = 20.0) -> None:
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

        self._lock = threading.RLock()
        self._event_lock = threading.Lock()
        self.last_plate_key: Tuple[str, str] = ("", "")
        self._prev_flags: Dict[str, Any] = {
            "fire": False, "smoke": False, "illegal": False, "illegal_plate": "",
        }
        self.pending_alerts: List[Dict[str, Any]] = []
        self.pending_logs: List[Dict[str, Any]] = []
        self.last_error = ""

        # 时序入库节流：相同样本在窗口期内只写一次，字段不齐不写。
        self._telemetry_interval = max(10.0, min(float(telemetry_interval_sec), 30.0))
        self._last_telemetry: Optional[tuple] = None
        self._last_telemetry_at = 0.0

        self.crud.seed_whitelist(self.rules.get("default_whitelist") or [])
        # 首次启动时记录设备端上报的职责清单（幂等，避免重复入库）
        if not self.crud.db.query_one(
                "SELECT 1 FROM gateway_messages WHERE msg_type = 'dev_duties' LIMIT 1"):
            self.crud.add_message("uplink", pc.make_dev_duties_msg())

    # ------------------------------------------------------------------ 命令 / 消息
    def _send_command(self, service_id: str, command_name: str,
                      paras: Optional[Dict[str, Any]] = None) -> Tuple[bool, str, str, str]:
        """下发命令，返回 (ok, detail, command_status, command_id)。"""
        paras = paras or {}
        msg = pc.make_command_msg(service_id, command_name, paras)
        if self.message_hook:
            self.message_hook("downlink", msg)
        if self.command_sender is None:
            return True, "no command_sender (dry)", "simulated", ""
        try:
            res = self.command_sender(service_id, command_name, paras)
            ok, detail = bool(res[0]), str(res[1]) if len(res) > 1 else ""
            status = res[2] if len(res) > 2 else ("confirmed" if ok else "failed")
            command_id = str(res[3]) if len(res) > 3 else ""
            return ok, detail, status, command_id
        except Exception as exc:  # noqa: BLE001
            return False, "下发命令异常：%s" % exc, "failed", ""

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
            ok, msg, _status, _cid = self._send_command(
                pc.SERVICE_ACCESS, pc.COMMAND_GEAR_OPEN, {})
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
        """白名单恒为 0；非白名单按 (时长 - 免费时长) / 计费单元向上取整计费。"""
        if is_whitelist or duration_sec <= self.free_duration_sec:
            return 0.0
        units = math.ceil((duration_sec - self.free_duration_sec) / float(self.billing_unit_sec))
        return round(units * self.rate_per_unit, 2)

    def handle_plate_event(self, plate: str, event_time: str,
                           free_spots: int, *, manual_entry: bool = False) -> Dict[str, Any]:
        """处理一次车牌事件：首次识别入场，摄像头看不到（新 eventTime）后离场结算。

        抬杆命令成功才写进出场账本；同一 (plate, event_key) 只提交一次命令。
        """
        with self._event_lock:
            return self._handle_plate_event(plate, event_time, free_spots,
                                            manual_entry=manual_entry)

    def _handle_plate_event(self, plate: str, event_time: str, free_spots: int, *,
                            manual_entry: bool = False) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "plate": plate, "event_time": event_time, "action": "ignored",
            "gate_opened": False, "message": "", "fee": 0.0, "duration_sec": 0,
        }
        if not plate:
            result["message"] = "空车牌，忽略"
            return result

        event_dt = _parse_time(event_time)
        observed_at = (event_dt or datetime.now()).strftime(TIME_FORMAT)
        event_key = observed_at

        # 持久化去重：同一事件（含重启后影子/AMQP 重放）只处理一次。
        if self.crud.has_gate_attempt(plate, event_key):
            result["message"] = "该车牌事件已处理，忽略"
            return result
        previous = self.crud.latest_gate_attempt(plate)
        if (event_dt and previous and previous.get("event_time")
                and observed_at <= str(previous["event_time"])):
            result["message"] = "过期的车牌事件，忽略"
            return result

        record = self.crud.find_active_record(plate)
        if manual_entry and record is not None:
            result.update(action="already_in", message="车辆 %s 已有在场记录" % plate)
            return result

        # ---- 入场分支（第一次识别，含白名单自动抬杆）
        if record is None:
            action = "entry"
            is_wl = self.crud.is_whitelisted(plate)
            allow_stranger = (free_spots > 0) and not self.reject_unknown_plate
            if not (is_wl or manual_entry or allow_stranger):
                result["action"] = "rejected"
                result["message"] = ("陌生车牌 %s，未授权，拒绝抬杆" % plate
                                     if self.reject_unknown_plate else
                                     "车位已满（剩余 %d），临停车 %s 拒绝入场" % (free_spots, plate))
                self._push_log(result["message"], level="warn", plate=plate)
                return result
            duration_sec = 0
            fee = 0.0
        # ---- 出场分支（摄像头看不到 → 终端上送新 eventTime → 结算）
        else:
            action = "exit"
            is_wl = bool(record.get("is_whitelist"))
            entry_dt = _parse_time(record.get("entry_time") or "")
            end_dt = event_dt or datetime.now()
            # 统一使用设备上报的入场/离场时刻计算时长，避免服务器与设备时钟不一致。
            duration_sec = max(0, int((end_dt - entry_dt).total_seconds())) if entry_dt else 0
            fee = self.calculate_fee(duration_sec, is_wl)

        # 先记录本次尝试，再下发抬杆；只有命令成功时才推进账本。
        attempt_id = self.crud.add_gate_attempt(
            plate, event_key, observed_at, action, "pending")
        ok, msg, status, command_id = self._send_command(
            pc.SERVICE_ACCESS, pc.COMMAND_GEAR_OPEN, {})
        self.crud.update_gate_attempt(attempt_id, status, command_id, msg)

        result.update(gate_command_status=status, gate_command_id=command_id)
        if not ok:
            result.update(action="command_failed",
                          message="车辆 %s 抬杆命令失败（%s），未登记账本" % (plate, msg))
            self._push_log(result["message"], level="warn", plate=plate)
            return result

        state_text = {"confirmed": "终端已应答", "accepted": "华为云已受理",
                      "simulated": "模拟记账"}.get(status, "已下发")
        if action == "entry":
            label = "白名单入场" if is_wl else "临停入场"
            if manual_entry:
                label = "人工放行（%s）" % label
            self.crud.insert_record(plate, observed_at, is_wl, label + " · " + state_text)
            message = "车辆 %s %s，%s" % (plate, label, state_text)
        else:
            label = "白名单出场" if is_wl else "临停出场"
            self.crud.finish_record(record["id"], observed_at, duration_sec, fee,
                                    label + " · " + state_text)
            message = "车辆 %s 出场，停车 %d 秒，缴费 %.2f 元，%s" % (
                plate, duration_sec, fee, state_text)

        result.update(action=action, gate_opened=True, duration_sec=duration_sec,
                      fee=fee, is_whitelist=is_wl, message=message)
        self._push_log(message, plate=plate)
        return result

    def register_manual_entry(self, plate: str) -> Dict[str, Any]:
        """按操作员确认的车牌放行并登记入场。"""
        return self.handle_plate_event(plate, pc.now_str(), 0, manual_entry=True)

    # ------------------------------------------------------------------ 一帧状态处理
    def process_state(self, services: Dict[str, Dict[str, Any]],
                      extra_event: Optional[Dict[str, Any]] = None,
                      accept_plate_event: bool = True) -> Dict[str, Any]:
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

            # 2) 车牌事件去重；首帧基线尚未建立时只记录指纹、不处理历史事件
            plate = str(access.get("plateNumber") or "").strip()
            event_time = str(access.get("eventTime") or "").strip()
            key = (plate, event_time)
            if plate and key != self.last_plate_key:
                self.last_plate_key = key
                if accept_plate_event:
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
            snapshot = str(veh.get("snapshot") or "").strip()
            self._push_alert("ILLEGAL_PARKING", pc.SERVICE_VEHICLE,
                             "警告，车辆 %s 违停！" % (illegal_plate or "未知车辆"),
                             illegal_plate, str(veh.get("eventTime") or ""), snapshot)
        flags["illegal"] = illegal_now
        flags["illegal_plate"] = illegal_plate

    def _record_telemetry(self, env: Dict[str, Any], light: Dict[str, Any]) -> None:
        # 字段不齐不写，避免云端断线/影子缺服务时把曲线拉成 0。
        required = ("temperature", "humid", "ambientLight", "freeSpots")
        if not all(key in env and env[key] is not None for key in required):
            return
        sample = (_to_float(env["temperature"]), _to_int(env["humid"]),
                  _to_int(env["ambientLight"]), int(_to_int(light.get("lightBrightness"), 0)),
                  _to_int(env["freeSpots"]))
        now = time.monotonic()
        if (sample == self._last_telemetry
                and now - self._last_telemetry_at < self._telemetry_interval):
            return
        self.crud.add_telemetry(*sample)
        self._last_telemetry = sample
        self._last_telemetry_at = now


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
