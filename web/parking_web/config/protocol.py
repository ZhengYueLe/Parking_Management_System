# -*- coding: utf-8 -*-
"""智慧停车场物模型契约与网关接口规范（依据《说明.md》）。

本模块是 Web 端唯一的物模型定义来源，服务名 / 属性名 / 命令名均与华为云
物模型及《说明.md》「接口规范」逐字一致，其它模块不得硬编码。
"""

import datetime
import itertools
import re
import threading
from typing import Any, Dict, List, Optional

# --------------------------------------------------------------------------- 服务定义
SERVICE_LIGHT = "LightMonitorControl"
SERVICE_FIRE = "FireMonitorControl"
SERVICE_SMOKE = "SmokeMonitorControl"
SERVICE_ACCESS = "VehicleAccessMonitorControl"
SERVICE_VEHICLE = "VehicleMonitorControl"
SERVICE_ENV = "EnvironmentMonitorControl"
SERVICE_ALARM = "AlarmMonitorControl"

# 物模型：{服务名: {"props": {属性名: 类型}, "commands": {命令名: {参数名: 类型}}}}
SERVICE_CONTRACT: Dict[str, Dict[str, Any]] = {
    SERVICE_LIGHT: {
        "title": "照明灯监控",
        "props": {"lightStatus": "bool", "lightBrightness": "int(0-100)"},
        "commands": {
            "LIGHT_SWITCH": {"switch": "bool"},
            "LIGHT_SWITCH_BRIGHTNESS": {"brightness": "int(0-100)"},
        },
        "duty": "STM32",
    },
    SERVICE_FIRE: {
        "title": "火焰监控",
        "props": {"fireStatus": "bool"},
        "commands": {},
        "duty": "STM32",
    },
    SERVICE_SMOKE: {
        "title": "烟雾监控",
        "props": {"smokeStatus": "bool"},
        "commands": {},
        "duty": "STM32",
    },
    SERVICE_ACCESS: {
        "title": "车辆进出监控",
        "props": {"plateNumber": "str(16)", "eventTime": "Datetime", "gateStatus": "bool"},
        "commands": {"GEAR_OPEN": {}},
        "duty": "STM32 / JetsonNano",
    },
    SERVICE_VEHICLE: {
        "title": "车辆违规监控",
        "props": {"parkingRegular": "bool", "illegalPlate": "str(16)", "snapshot": "str(64)"},
        "commands": {},
        "duty": "JetsonNano",
    },
    SERVICE_ENV: {
        "title": "环境监控",
        "props": {
            "temperature": "decimal", "humid": "int(0-100)",
            "ambientLight": "int(0-100)", "totalSpots": "int(0-100)",
            "freeSpots": "int(0-100)",
        },
        "commands": {},
        "duty": "STM32",
    },
    SERVICE_ALARM: {
        "title": "报警监控",
        "props": {"alarmActive": "bool"},
        "commands": {"ALARM_RESET": {}},
        "duty": "STM32",
    },
}

SERVICE_PROPERTIES: Dict[str, Dict[str, str]] = {
    sid: info["props"] for sid, info in SERVICE_CONTRACT.items()
}
SERVICE_COMMANDS: Dict[str, Dict[str, Dict[str, str]]] = {
    sid: info["commands"] for sid, info in SERVICE_CONTRACT.items()
}

COMMAND_LIGHT_SWITCH = "LIGHT_SWITCH"
COMMAND_LIGHT_BRIGHTNESS = "LIGHT_SWITCH_BRIGHTNESS"
COMMAND_GEAR_OPEN = "GEAR_OPEN"
COMMAND_ALARM_RESET = "ALARM_RESET"

# --------------------------------------------------------------------------- 默认状态
def make_default_state(total_spots: int = 12) -> Dict[str, Dict[str, Any]]:
    """返回一份与物模型完全对齐的默认状态快照。"""
    spots = max(1, min(100, int(total_spots or 12)))
    return {
        SERVICE_LIGHT: {"lightStatus": False, "lightBrightness": 0},
        SERVICE_FIRE: {"fireStatus": False},
        SERVICE_SMOKE: {"smokeStatus": False},
        SERVICE_ACCESS: {"plateNumber": "", "eventTime": "", "gateStatus": False},
        SERVICE_VEHICLE: {"parkingRegular": True, "illegalPlate": "", "snapshot": ""},
        SERVICE_ENV: {
            "temperature": 24.6, "humid": 52, "ambientLight": 38,
            "totalSpots": spots, "freeSpots": spots - 3,
        },
        SERVICE_ALARM: {"alarmActive": False},
    }


def normalize_properties(service_id: str, props: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """只保留物模型内声明的属性并做类型归一，避免云端脏数据污染前端。"""
    schema = SERVICE_PROPERTIES.get(service_id, {})
    source = props if isinstance(props, dict) else {}
    out: Dict[str, Any] = {}
    for name, type_hint in schema.items():
        if name not in source or source[name] is None:
            continue
        val = source[name]
        if type_hint.startswith("bool"):
            out[name] = _to_bool(val)
        elif type_hint.startswith("int"):
            out[name] = _to_int(val, 0)
        elif type_hint.startswith("decimal"):
            out[name] = _to_float(val, 0.0)
        elif type_hint.startswith("str"):
            m = re.match(r"str\((\d+)\)", type_hint)
            limit = int(m.group(1)) if m else 16
            out[name] = str(val)[:limit]
        else:
            out[name] = val
    return out


def validate_command(service_id: str, command_name: str,
                     paras: Optional[Dict[str, Any]]) -> (bool, str):
    """按物模型契约校验命令。"""
    cmds = SERVICE_COMMANDS.get(service_id)
    if cmds is None:
        return False, "未知服务 service_id: %s" % service_id
    if command_name not in cmds:
        return False, "服务 %s 不支持命令 %s（可用：%s）" % (
            service_id, command_name, ", ".join(cmds.keys()) or "无")
    if not isinstance(paras, dict):
        return False, "paras 必须是 JSON 对象"
    return True, "ok"


def validate_properties(service_id: str, props: Optional[Dict[str, Any]]) -> (bool, str):
    if service_id not in SERVICE_PROPERTIES:
        return False, "未知服务 service_id: %s" % service_id
    if not isinstance(props, dict):
        return False, "properties 必须是 JSON 对象"
    return True, "ok"


def _to_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "是")
    return bool(value)


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        return round(float(value), 1)
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------- 接口规范消息
_req_counter = itertools.count(1)
_req_lock = threading.Lock()


def next_request_id() -> int:
    with _req_lock:
        return next(_req_counter)


def now_str() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def make_command_msg(service_id: str, command_name: str,
                     paras: Optional[Dict[str, Any]] = None,
                     request_id: Optional[int] = None) -> Dict[str, Any]:
    """1.1 网关发给设备端的命令消息。"""
    return {
        "msg_type": "command",
        "request_id": request_id or next_request_id(),
        "service_id": service_id,
        "command_name": command_name,
        "paras": paras or {},
    }


def make_prop_set_msg(service_id: str, properties: Dict[str, Any],
                      request_id: Optional[int] = None) -> Dict[str, Any]:
    """1.2 属性设置消息。"""
    return {
        "msg_type": "prop_set",
        "request_id": request_id or next_request_id(),
        "service_id": service_id,
        "properties": properties,
    }


def make_prop_get_msg(service_id: str, props: List[str],
                      request_id: Optional[int] = None) -> Dict[str, Any]:
    """1.3 属性查询消息。"""
    return {
        "msg_type": "prop_get",
        "request_id": request_id or next_request_id(),
        "service_id": service_id,
        "props": props,
    }


def make_dev_duties_msg() -> Dict[str, Any]:
    """2.1 设备端上报职责。"""
    msg: Dict[str, Any] = {"msg_type": "dev_duties"}
    for sid, info in SERVICE_CONTRACT.items():
        msg[sid] = {
            "props": list(info["props"].keys()),
            "commands": list(info["commands"].keys()),
        }
    return msg


def make_prop_post_msg(service_id: str, properties: Dict[str, Any]) -> Dict[str, Any]:
    """2.5 属性提交消息。"""
    return {
        "msg_type": "prop_post",
        "service_id": service_id,
        "properties": properties,
    }


def make_rsp_msg(msg_type: str, request_id: int, service_id: str,
                 properties: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """2.2 / 2.3 / 2.4 应答消息。"""
    msg = {
        "msg_type": msg_type,
        "request_id": request_id,
        "service_id": service_id,
    }
    if msg_type == "prop_get_rsp":
        msg["properties"] = properties or {}
    return msg


def describe_protocol() -> Dict[str, Any]:
    """供前端展示的物模型契约摘要。"""
    return {
        "services": SERVICE_CONTRACT,
        "device_duties": make_dev_duties_msg(),
        "message_types": {
            "downlink": ["command", "prop_set", "prop_get"],
            "uplink": ["dev_duties", "prop_set_rsp", "command_rsp",
                       "prop_get_rsp", "prop_post"],
        },
    }
