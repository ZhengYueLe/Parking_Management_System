# -*- coding: utf-8 -*-
"""
智慧停车场监控系统 —— Web 大屏应用侧数据客户端（T2.1）
======================================================================

本模块是 Web 后端（`app.py`）与「数据来源」之间的**唯一适配层**。
上层永远只调用下面三个方法，不关心数据究竟来自华为云、树莓派网关还是内置模拟：

    client.get_status()                              -> dict   （WS 广播 / GET /api/status 的数据体）
    client.query_properties(service_id)              -> (ok, msg, data)
    client.create_command(service_id, command_name, paras) -> (ok, msg, data)

三种模式（`huawei_app.app_mode`）：

| 模式             | 数据来源                                        | 用途 |
| :--------------- | :---------------------------------------------- | :--- |
| `huawei_cloud`   | 华为云 IoTDA 应用侧 HTTPS SDK（v5）             | 真实部署（T2.7），需 AK/SK/project_id/app_endpoint |
| `gateway_direct` | 树莓派 5 网关本地兜底 API `http://<gw>:8087`    | 华为云不可用 / 局域网联调（T2.6） |
| `local_mock`     | 本文件内置的完整模拟状态机                      | 离线开发与界面验收（T2.5），零外部依赖 |

设计铁律：
1. **绝不抛异常给上层**：任何网络 / SDK / 解析错误都被捕获，转成 `ok=False` + 可读 `msg`，
   保证 FastAPI 层永远返回 `{"code":..., "msg":..., "data":...}` 而不是 500 白屏。
2. **华为云模式报告真实错误**：SDK 或配置不可用时，仍保持 `huawei_cloud`，
   并通过 `last_error` 与查询、命令响应报告原因。
3. **物模型契约来自 `config/protocol_constants.py`**，本文件不硬编码任何服务名 / 属性名 / 命令名。
"""

import json
import logging
import math
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------- 路径与常量
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_DIR = os.path.dirname(_THIS_DIR)                 # smart_parking_project/
if _PROJECT_DIR not in sys.path:
    sys.path.insert(0, _PROJECT_DIR)

from config import protocol_constants as pc  # noqa: E402

MODE_HUAWEI_CLOUD = "huawei_cloud"
MODE_GATEWAY_DIRECT = "gateway_direct"
MODE_LOCAL_MOCK = "local_mock"
VALID_MODES = (MODE_HUAWEI_CLOUD, MODE_GATEWAY_DIRECT, MODE_LOCAL_MOCK)

# 统一返回码（与总规范 §9.1 的 {"code","msg","data"} 一致）
CODE_OK = 0
CODE_BAD_REQUEST = 400
CODE_SERVER_ERROR = 500

# 树莓派网关本地兜底 API 端口（对应 config.yaml 的 gateway.local_api_port）
DEFAULT_LOCAL_API_PORT = 8087

# 道闸状态字面量（protocol_constants 未导出常量，直接用物模型约定值）
GATE_STATUS_OPEN = "OPEN"
GATE_STATUS_CLOSED = "CLOSED"

# 占位凭据（config.example.yaml 里的默认值）——命中即视为"未配置"
_PLACEHOLDER_TOKENS = (
    "", "YOUR_HUAWEI_AK", "YOUR_HUAWEI_SK", "YOUR_PROJECT_ID",
    "YOUR_DEVICE_ID", "your_ak", "your_sk", "your_project_id",
    "YOUR_DEVICE_SECRET",
)

# HTTP 超时（秒）
HTTP_TIMEOUT_SEC = 4.0
CLOUD_DEVICE_STATUS_INTERVAL_SEC = 10.0


# --------------------------------------------------------------------------- 小工具
def _is_placeholder(value: Any) -> bool:
    """判断配置项是否仍是占位符 / 空值。"""
    if value is None:
        return True
    text = str(value).strip()
    if not text:
        return True
    return text in _PLACEHOLDER_TOKENS or text.upper().startswith("YOUR_")


def _now_str() -> str:
    import datetime
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def validate_command(service_id: str, command_name: str,
                     paras: Any) -> Tuple[bool, str]:
    """校验命令是否在物模型契约内。返回 (ok, msg)。

    契约来源：`config/protocol_constants.py` 的 `SERVICE_COMMANDS`，
    本文件不硬编码任何命令名。
    """
    if service_id not in pc.SERVICE_COMMANDS:
        return False, "unknown service_id: %s" % service_id
    if command_name not in pc.SERVICE_COMMANDS[service_id]:
        return False, "unknown command_name: %s for service %s" % (
            command_name, service_id)
    if not isinstance(paras, dict):
        return False, "paras must be a JSON object"
    return True, "ok"


def _obj_to_dict(obj: Any) -> Dict[str, Any]:
    """把 SDK 返回的对象安全地转成 dict（兼容 to_dict / __dict__ / 已是 dict）。"""
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    for attr in ("to_dict", "to_str"):
        fn = getattr(obj, attr, None)
        if callable(fn):
            try:
                out = fn()
                if isinstance(out, dict):
                    return out
            except Exception:  # noqa: BLE001 - SDK 序列化异常一律降级
                pass
    if hasattr(obj, "__dict__"):
        return {k: v for k, v in vars(obj).items() if not k.startswith("_")}
    return {}


# =========================================================================== 模式 3：local_mock
class LocalMockState:
    """内置模拟状态机：不需要任何外部进程即可完整驱动大屏。

    - 属性值随时间缓慢漂移（温度 / 湿度 / 光照 / 车位），让折线图"活"起来；
    - `apply_command()` 真实改变内部状态（例如 `LIGHT_SWITCH` 会把 `lightMode` 置为
      `manual`，与《AI开发总规范》§11 仲裁表一致）；
    - `inject_event()` 供 `POST /api/demo/event` 注入演示事件（车牌 / 火警 / 烟雾 / 违停）。
    """

    def __init__(self, total_spots: int = 3) -> None:
        self._lock = threading.RLock()
        self._total_spots = max(1, int(total_spots or 3))
        self._free_spots = self._total_spots
        self._tick = 0
        self._state = pc.make_default_state()
        self._state[pc.SERVICE_ENV_PARKING]["totalSpots"] = self._total_spots
        self._state[pc.SERVICE_ENV_PARKING]["freeSpots"] = self._free_spots
        self._state[pc.SERVICE_VEHICLE]["gateStatus"] = GATE_STATUS_CLOSED

    # ------------------------------------------------------------------ 内部推进
    def _drift(self) -> None:
        """让模拟数据随时间轻微漂移。"""
        self._tick += 1
        env = self._state[pc.SERVICE_ENV_PARKING]
        light = self._state[pc.SERVICE_LIGHT]

        # 温度围绕 24.6±1.5 缓慢正弦漂移
        env["temperature"] = round(
            24.6 + 1.5 * math.sin(self._tick / 9.0) + random.uniform(-0.15, 0.15), 1)
        # 湿度围绕 52±6
        env["humidity"] = int(max(20, min(95,
            52 + 6 * math.sin(self._tick / 13.0) + random.uniform(-1.0, 1.0))))
        # 光敏 ADC 围绕 38±12
        light["ambientLight"] = int(max(0, min(4095,
            38 + 12 * math.sin(self._tick / 11.0) + random.uniform(-3, 3))))

        # auto 模式下光照决定灯状态（与 STM32 行为一致）
        if light.get("lightMode") == "auto":
            light["lightStatus"] = bool(light["ambientLight"] < 60)

        # 车位数量由最近一次事件/默认值保持
        env["totalSpots"] = self._total_spots
        env["freeSpots"] = self._free_spots

    # ------------------------------------------------------------------ 对外接口
    def snapshot(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            self._drift()
            return {sid: dict(props) for sid, props in self._state.items()}

    def query(self, service_id: str) -> Dict[str, Any]:
        """模拟"实时穿透查询"：重新推进一次漂移后返回该服务属性。"""
        with self._lock:
            self._drift()
            return dict(self._state.get(service_id, {}))

    def apply_command(self, service_id: str, command_name: str,
                      paras: Dict[str, Any]) -> Tuple[bool, str, Dict[str, Any]]:
        with self._lock:
            ok, msg = validate_command(service_id, command_name, paras or {})
            if not ok:
                return False, msg, {}
            paras = paras or {}
            result: Dict[str, Any] = {}

            if command_name == pc.COMMAND_LIGHT_SWITCH:
                switch = paras.get("switch")
                if isinstance(switch, str):
                    switch = switch.strip().lower() in ("1", "true", "yes", "on")
                light = self._state[pc.SERVICE_LIGHT]
                light["lightStatus"] = bool(switch)
                # §11 仲裁：下发开关灯时必须强制切 manual，防止光敏 1 秒后把灯改回去
                light["lightMode"] = "manual"
                result = {"switch": bool(switch), "lightMode": "manual"}

            elif command_name == pc.COMMAND_SET_LIGHT_MODE:
                mode = str(paras.get("mode", "")).strip().lower()
                if mode not in ("auto", "manual"):
                    return False, "mode must be 'auto' or 'manual'", {}
                self._state[pc.SERVICE_LIGHT]["lightMode"] = mode
                result = {"mode": mode}

            elif command_name == pc.COMMAND_ALARM_RESET:
                self._state[pc.SERVICE_FIRE]["alarmActive"] = False
                self._state[pc.SERVICE_FIRE]["fireStatus"] = False
                self._state[pc.SERVICE_SMOKE]["smokeStatus"] = False
                result = {"alarmActive": False}

            elif command_name == pc.COMMAND_GEAR_OPEN:
                self._state[pc.SERVICE_VEHICLE]["gateStatus"] = GATE_STATUS_OPEN
                result = {"gateStatus": GATE_STATUS_OPEN}

            else:  # pragma: no cover - validate_command 已拦截
                return False, "unhandled command: %s" % command_name, {}

            return True, "ok", result

    def inject_event(self, kind: str, **kwargs: Any) -> Tuple[bool, str, Dict[str, Any]]:
        """注入演示事件。kind ∈ {plate, exit, fire, smoke, illegal, clear, spots}。"""
        with self._lock:
            kind = (kind or "").strip().lower()
            veh = self._state[pc.SERVICE_VEHICLE]
            fire = self._state[pc.SERVICE_FIRE]
            smoke = self._state[pc.SERVICE_SMOKE]

            if kind in ("plate", "entry"):
                plate = str(kwargs.get("plate") or "浙A88888")
                veh["plateNumber"] = plate
                veh["eventTime"] = _now_str()
                return True, "ok", {"plateNumber": plate, "eventTime": veh["eventTime"]}

            if kind == "exit":
                plate = str(kwargs.get("plate") or veh.get("plateNumber") or "浙A88888")
                veh["plateNumber"] = plate
                veh["eventTime"] = _now_str()
                return True, "ok", {"plateNumber": plate, "eventTime": veh["eventTime"]}

            if kind == "fire":
                fire["fireStatus"] = True
                fire["alarmActive"] = True
                return True, "ok", {"fireStatus": True, "alarmActive": True}

            if kind == "smoke":
                smoke["smokeStatus"] = True
                fire["alarmActive"] = True
                return True, "ok", {"smokeStatus": True}

            if kind == "illegal":
                plate = str(kwargs.get("plate") or "浙A66666")
                snapshot = str(kwargs.get("snapshot") or "")
                veh["parkingRegular"] = False
                veh["illegalPlate"] = plate
                veh["eventTime"] = _now_str()
                # snapshot 属于 LOCAL_ONLY_PROPERTIES，只留在本地供 Web 代理展示，
                # 不会随 filter_cloud_properties 上报华为云。
                if snapshot:
                    veh["snapshot"] = snapshot
                return True, "ok", {"illegalPlate": plate, "snapshot": snapshot}

            if kind in ("clear", "reset"):
                fire["fireStatus"] = False
                fire["alarmActive"] = False
                smoke["smokeStatus"] = False
                veh["parkingRegular"] = True
                veh["illegalPlate"] = ""
                veh.pop("snapshot", None)
                return True, "ok", {"cleared": True}

            if kind == "spots":
                if "free" in kwargs and kwargs["free"] is not None:
                    free = max(0, min(self._total_spots, int(kwargs["free"])))
                else:
                    status = str(kwargs.get("status") or "100")
                    occupied = min(self._total_spots, sum(1 for c in status if c == "1"))
                    free = max(0, self._total_spots - occupied)
                self._free_spots = free
                self._state[pc.SERVICE_ENV_PARKING]["freeSpots"] = free
                return True, "ok", {"totalSpots": self._total_spots, "freeSpots": free}

            return False, "unknown demo event kind: %s" % kind, {}


# =========================================================================== 模式 1：huawei_cloud
class _HuaweiCloudBackend:
    """华为云 IoTDA 应用侧 SDK（v5）薄封装。

    严格按《AI开发总规范》§9 使用：
      - `BasicCredentials` + `DerivedCredentials`（派生 project_id）
      - 端点为 `iotda-app` 域名（不是 `iotda-device`）
      - `ShowDeviceShadow` 取影子、`ListProperties` 实时穿透、`CreateCommand` 下发命令
    """

    def __init__(self, app_cfg: Dict[str, Any]) -> None:
        self.cfg = app_cfg or {}
        self.available = False
        self.error = ""
        self._client = None
        self._req_mod = None
        self._types_mod = None
        self._init_client()

    # ------------------------------------------------------------------ 初始化
    def _init_client(self) -> None:
        ak = self.cfg.get("ak")
        sk = self.cfg.get("sk")
        project_id = self.cfg.get("project_id")
        endpoint = (self.cfg.get("app_endpoint") or "").strip()

        if _is_placeholder(ak) or _is_placeholder(sk):
            self.error = "huawei_app.ak / sk 仍是占位符，请填写 config.yaml"
            return
        if _is_placeholder(endpoint):
            self.error = "huawei_app.app_endpoint 仍是占位符（应为 iotda-app 域名）"
            return
        if "iotda-app" not in endpoint:
            self.error = ("huawei_app.app_endpoint 必须是应用侧 iotda-app 域名，"
                          "当前值不含 'iotda-app'（注意不要填成设备侧 iotda-device）")
            return

        try:
            from huaweicloudsdkcore.auth.credentials import (  # type: ignore
                BasicCredentials, DerivedCredentials,
            )
            from huaweicloudsdkcore.region.region import Region  # type: ignore
            from huaweicloudsdkiotda.v5 import (  # type: ignore
                IoTDAClient, ShowDeviceRequest, ShowDeviceShadowRequest, ListPropertiesRequest,
                CreateCommandRequest, DeviceCommandRequest,
            )
        except Exception as exc:  # noqa: BLE001
            self.error = ("huaweicloudsdkiotda 未安装或版本不兼容：%s。"
                          "请执行 pip install huaweicloudsdkiotda" % exc)
            return

        try:
            credentials = BasicCredentials(ak, sk)
            # 派生 project_id：SDK 会按 region/endpoint 自动派生
            try:
                predicate = DerivedCredentials.get_default_derived_predicate()
                credentials = credentials.with_derived_predicate(predicate)
            except Exception:  # noqa: BLE001 - 老版本 SDK 无该方法时退化为显式 project_id
                if not _is_placeholder(project_id):
                    credentials = credentials.with_project_id(project_id)

            builder = IoTDAClient.new_builder().with_credentials(credentials)
            builder = builder.with_region(Region(id=self._region_id(), endpoint=endpoint))
            if not _is_placeholder(project_id):
                try:
                    builder = builder.with_project_id(project_id)
                except Exception:  # noqa: BLE001
                    pass
            self._client = builder.build()
            self._req = {
                "device": ShowDeviceRequest,
                "shadow": ShowDeviceShadowRequest,
                "list": ListPropertiesRequest,
                "command": CreateCommandRequest,
            }
            self._device_command_request = DeviceCommandRequest
            self.available = True
            logger.info("huawei_cloud backend ready (endpoint=%s)", endpoint)
        except Exception as exc:  # noqa: BLE001
            self.error = "初始化华为云 SDK 客户端失败：%s" % exc
            self._client = None

    @staticmethod
    def _region_id() -> str:
        """从 app_endpoint 推断 region id；推断不出用 cn-east-3。"""
        endpoint = os.environ.get("HUAWEI_REGION_ID", "").strip()
        if endpoint:
            return endpoint
        return "cn-east-3"

    # ------------------------------------------------------------------ 请求构造
    def _with_instance(self, request: Any) -> Any:
        instance_id = (self.cfg.get("instance_id") or "").strip()
        if instance_id:
            try:
                request.instance_id = instance_id
            except Exception:  # noqa: BLE001
                pass
        return request

    @property
    def device_id(self) -> str:
        return str(self.cfg.get("device_id") or "").strip()

    # ------------------------------------------------------------------ IoTDA 调用
    def fetch_device_status(self) -> Optional[str]:
        """用 IoTDA 上的设备状态确认网关是否在线。"""
        try:
            req = self._with_instance(self._req["device"](device_id=self.device_id))
            status = self._client.show_device(req).status
            return status if status in ("ONLINE", "OFFLINE", "ABNORMAL", "INACTIVE", "FROZEN") else None
        except Exception as exc:  # noqa: BLE001
            logger.warning("ShowDevice 失败：%s", exc)
            return None

    def fetch_shadow(self) -> Tuple[bool, str, Dict[str, Dict[str, Any]]]:
        """ShowDeviceShadow → {service_id: {prop: value}}。"""
        if not self.available:
            return False, self.error or "huawei_cloud backend unavailable", {}
        try:
            req = self._with_instance(self._req["shadow"](device_id=self.device_id))
            rsp = self._client.show_device_shadow(req)
            return True, "ok", self._parse_shadow(rsp)
        except Exception as exc:  # noqa: BLE001
            return False, "ShowDeviceShadow 失败：%s" % exc, {}

    def list_properties(self, service_id: str) -> Tuple[bool, str, Dict[str, Any]]:
        """ListProperties → 实时穿透查询单个服务的属性。"""
        if not self.available:
            return False, self.error or "huawei_cloud backend unavailable", {}
        try:
            req = self._with_instance(self._req["list"](
                device_id=self.device_id, service_id=service_id))
            rsp = self._client.list_properties(req)
            data = _obj_to_dict(rsp)
            props: Dict[str, Any] = {}
            for item in (data.get("properties") or []):
                item_d = _obj_to_dict(item)
                name = item_d.get("property_name")
                if name:
                    props[name] = item_d.get("property_value")
            return True, "ok", props
        except Exception as exc:  # noqa: BLE001
            return False, "ListProperties 失败：%s" % exc, {}

    def create_command(self, service_id: str, command_name: str,
                       paras: Dict[str, Any]) -> Tuple[bool, str, Dict[str, Any]]:
        """CreateCommand → 下发命令到网关（网关再按职责表路由到终端）。"""
        if not self.available:
            return False, self.error or "huawei_cloud backend unavailable", {}
        try:
            body = self._device_command_request(
                service_id=service_id,
                command_name=command_name,
                paras=paras or {},
            )
            req = self._with_instance(self._req["command"](
                device_id=self.device_id, body=body))
            rsp = self._client.create_command(req)
            data = _obj_to_dict(rsp)
            return True, "ok", {
                "command_id": data.get("command_id", ""),
                "service_id": service_id,
                "command_name": command_name,
            }
        except Exception as exc:  # noqa: BLE001
            return False, "CreateCommand 失败：%s" % exc, {}

    # ------------------------------------------------------------------ 影子解析
    @staticmethod
    def _parse_shadow(rsp: Any) -> Dict[str, Dict[str, Any]]:
        """把 ShowDeviceShadow 的响应压成 {service_id: {prop: value}}。

        华为云返回结构：`{"shadow": [{"service_id": "...", "reported": {"properties": {...}}}]}`
        只取 `reported`（设备实际上报值），`desired` 是云端期望值，大屏不展示。
        """
        data = _obj_to_dict(rsp)
        out: Dict[str, Dict[str, Any]] = {}
        shadow = data.get("shadow") or []
        if not isinstance(shadow, (list, tuple)):
            shadow = [shadow]
        for entry in shadow:
            entry_d = _obj_to_dict(entry)
            service_id = entry_d.get("service_id") or entry_d.get("serviceId")
            if not service_id:
                continue
            reported = _obj_to_dict(entry_d.get("reported"))
            props = reported.get("properties")
            if props is None:
                props = entry_d.get("properties") or {}
            out[str(service_id)] = _obj_to_dict(props) if not isinstance(props, dict) else dict(props)
        return out


# =========================================================================== 模式 2：gateway_direct
class _GatewayDirectBackend:
    """直连树莓派 5 网关的本地兜底 API（`rpi5_gateway/local_api.py`）。

    端点：
      GET  /health
      GET  /local/status              -> data 含 services / timestamp / clients / meta / duties
      POST /local/command             -> Body {service_id, command_name, paras}
      GET|POST /local/query/{sid}     -> data {service_id, realtime, properties}
    """

    def __init__(self, jetson_cfg: Dict[str, Any], local_api_port: int = DEFAULT_LOCAL_API_PORT) -> None:
        cfg = jetson_cfg or {}
        host = str(cfg.get("gateway_ip") or "127.0.0.1").strip()
        port = int(local_api_port or DEFAULT_LOCAL_API_PORT)
        self.base = "http://%s:%d" % (host, port)
        self.error = ""

    # ------------------------------------------------------------------ HTTP
    def _request(self, path: str, method: str = "GET",
                 payload: Optional[dict] = None) -> Tuple[bool, str, Any]:
        url = self.base + path
        body = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return False, "网关 HTTP %s：%s" % (exc.code, exc.reason), None
        except urllib.error.URLError as exc:
            self.error = "无法连接树莓派网关 %s：%s" % (self.base, exc.reason)
            return False, self.error, None
        except Exception as exc:  # noqa: BLE001
            return False, "请求网关异常：%s" % exc, None

        try:
            parsed = json.loads(raw)
        except ValueError:
            return False, "网关返回的不是 JSON：%s" % raw[:200], None
        if not isinstance(parsed, dict):
            return False, "网关返回结构异常", None
        if parsed.get("code") not in (0, None):
            return False, str(parsed.get("msg") or "网关返回错误"), parsed.get("data")
        return True, "ok", parsed.get("data")

    # ------------------------------------------------------------------ 三个能力
    def fetch_status(self) -> Tuple[bool, str, Dict[str, Any]]:
        ok, msg, data = self._request("/local/status")
        if not ok:
            return False, msg, {}
        return True, "ok", data if isinstance(data, dict) else {}

    def list_properties(self, service_id: str) -> Tuple[bool, str, Dict[str, Any]]:
        ok, msg, data = self._request("/local/query/%s" % service_id, method="GET")
        if not ok:
            return False, msg, {}
        if not isinstance(data, dict):
            return False, "网关查询返回结构异常", {}
        return True, "ok", {
            "service_id": service_id,
            "realtime": bool(data.get("realtime")),
            "properties": data.get("properties") or {},
        }

    def create_command(self, service_id: str, command_name: str,
                       paras: Dict[str, Any]) -> Tuple[bool, str, Dict[str, Any]]:
        ok, msg, data = self._request("/local/command", method="POST", payload={
            "service_id": service_id, "command_name": command_name, "paras": paras or {},
        })
        if not ok:
            return False, msg, {}
        return True, "ok", data if isinstance(data, dict) else {}


# =========================================================================== 对外门面
class HuaweiAppClient:
    """Web 大屏统一数据门面。

    用法：
        client = HuaweiAppClient(config_dict)
        status = client.get_status()
        ok, msg, data = client.create_command("LightMonitor", "LIGHT_SWITCH", {"switch": True})
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config = config or {}
        self._app_cfg = dict(self.config.get("huawei_app") or {})
        self._jetson_cfg = dict(self.config.get("jetson") or {})
        self._rules_cfg = dict(self.config.get("parking_rules") or {})
        self._gateway_cfg = dict(self.config.get("gateway") or {})

        self.requested_mode = str(self._app_cfg.get("app_mode") or MODE_LOCAL_MOCK).strip()
        if self.requested_mode not in VALID_MODES:
            logger.warning("未知 app_mode=%r，回退 local_mock", self.requested_mode)
            self.requested_mode = MODE_LOCAL_MOCK

        self.mode_fallback_reason = ""
        self._lock = threading.RLock()
        self._last_services: Dict[str, Dict[str, Any]] = (
            {} if self.requested_mode == MODE_HUAWEI_CLOUD else pc.make_default_state()
        )
        self._last_ok_ts = 0.0
        self._last_error = ""
        self._device_status: Optional[str] = None
        self._next_device_status_check = 0.0

        self._cloud: Optional[_HuaweiCloudBackend] = None
        self._gateway: Optional[_GatewayDirectBackend] = None
        self._mock = LocalMockState(
            total_spots=int(self._rules_cfg.get("total_spots") or 3))

        self._activate()

    # ------------------------------------------------------------------ 模式激活
    def _activate(self) -> None:
        if self.requested_mode == MODE_HUAWEI_CLOUD:
            self.mode = MODE_HUAWEI_CLOUD
            self._cloud = _HuaweiCloudBackend(self._app_cfg)
            if not self._cloud.available:
                self._last_error = self._cloud.error
                logger.warning("huawei_cloud 不可用：%s", self._last_error)
        elif self.requested_mode == MODE_GATEWAY_DIRECT:
            self._gateway = _GatewayDirectBackend(
                self._jetson_cfg,
                local_api_port=int(self._gateway_cfg.get("local_api_port")
                                   or DEFAULT_LOCAL_API_PORT))
            self.mode = MODE_GATEWAY_DIRECT
        else:
            self.mode = MODE_LOCAL_MOCK
        logger.info("HuaweiAppClient mode=%s (requested=%s)", self.mode, self.requested_mode)

    # ------------------------------------------------------------------ 属性
    @property
    def app_mode(self) -> str:
        return self.mode

    @property
    def cloud_connected(self) -> bool:
        if self.mode == MODE_LOCAL_MOCK:
            return True
        if self.mode == MODE_GATEWAY_DIRECT:
            return bool(self._last_ok_ts and (time.time() - self._last_ok_ts) < 10.0)
        return bool(not self._last_error and self._last_ok_ts and (time.time() - self._last_ok_ts) < 30.0)

    @property
    def streams(self) -> Dict[str, str]:
        j = self._jetson_cfg
        jetson_ip = str(j.get("jetson_ip") or "127.0.0.1")
        return {
            "gate_url": "http://%s:%s/video_feed" % (jetson_ip, j.get("gate_stream_port") or 5001),
            "lot_url": "http://%s:%s/video_feed" % (jetson_ip, j.get("lot_stream_port") or 5002),
        }

    @property
    def jetson_base(self) -> str:
        j = self._jetson_cfg
        return "http://%s:%s" % (j.get("jetson_ip") or "127.0.0.1",
                                 j.get("lot_stream_port") or 5002)

    def describe(self) -> Dict[str, Any]:
        return {
            "requested_mode": self.requested_mode,
            "active_mode": self.mode,
            "fallback_reason": self.mode_fallback_reason,
            "cloud_connected": self.cloud_connected,
            "device_online": self._device_status == "ONLINE" if self._device_status else None,
            "device_status": self._device_status,
            "last_error": self._last_error,
        }

    # ------------------------------------------------------------------ 核心 1：全量状态
    def get_status(self) -> Dict[str, Any]:
        """返回与《AI开发总规范》§9.1 WS 广播结构一致的数据体（不含 latest_alert）。"""
        services, meta = self._collect_services()
        with self._lock:
            self._last_services = services
        return {
            "timestamp": _now_str(),
            "app_mode": self.mode,
            "cloud_connected": self.cloud_connected,
            "streams": self.streams,
            "services": services,
            "meta": meta,
        }

    def _collect_services(self) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
        """按当前模式取全量服务状态；失败时用上一次的缓存兜底，绝不抛异常。"""
        meta: Dict[str, Any] = {}
        try:
            if self.mode == MODE_HUAWEI_CLOUD and self._cloud:
                if self._cloud.available:
                    ok, msg, shadow = self._cloud.fetch_shadow()
                    if ok:
                        self._last_ok_ts = time.time()
                        self._last_error = ""
                        now = time.monotonic()
                        if now >= self._next_device_status_check:
                            self._next_device_status_check = now + CLOUD_DEVICE_STATUS_INTERVAL_SEC
                            self._device_status = self._cloud.fetch_device_status()
                        services = {}
                        for sid, props in shadow.items():
                            if sid in pc.SERVICE_PROPERTIES:
                                reported = {key: value for key, value in props.items() if value is not None}
                                if reported:
                                    services[sid] = pc.normalize_properties(sid, reported)
                        return services, meta
                    self._last_error = msg
                    self._device_status = None
                    self._next_device_status_check = 0.0
                    logger.warning("huawei_cloud 取影子失败：%s", msg)

            elif self.mode == MODE_GATEWAY_DIRECT and self._gateway:
                ok, msg, data = self._gateway.fetch_status()
                if ok:
                    self._last_ok_ts = time.time()
                    self._last_error = ""
                    raw_services = data.get("services") or {}
                    merged = pc.make_default_state()
                    for sid, props in raw_services.items():
                        if sid in merged and isinstance(props, dict):
                            merged[sid].update(pc.normalize_properties(sid, props))
                    meta = {
                        "clients": data.get("clients") or {},
                        "duties": data.get("duties") or {},
                        "offline_queue_count": data.get("offline_queue_count", 0),
                        "dry_run": data.get("dry_run", False),
                    }
                    return merged, meta
                self._last_error = msg
                logger.warning("gateway_direct 取状态失败：%s", msg)

            else:  # local_mock
                self._last_ok_ts = time.time()
                return self._mock.snapshot(), meta

        except Exception as exc:  # noqa: BLE001 - 兜底中的兜底
            self._last_error = "采集状态异常：%s" % exc
            logger.exception("collect services failed")

        # 华为云模式的缓存从空状态开始，失败时沿用已获取的数据。
        with self._lock:
            cached = {sid: dict(props) for sid, props in self._last_services.items()}
        return cached, meta

    # ------------------------------------------------------------------ 核心 2：实时查询
    def query_properties(self, service_id: str) -> Tuple[bool, str, Dict[str, Any]]:
        """实时穿透查询单个服务属性（对应 `POST /api/query/{service_id}`）。"""
        if service_id not in pc.SERVICE_PROPERTIES:
            return False, "unknown service_id: %s" % service_id, {}
        try:
            if self.mode == MODE_HUAWEI_CLOUD and self._cloud:
                ok, msg, props = self._cloud.list_properties(service_id)
                if ok:
                    self._last_ok_ts = time.time()
                    props = pc.normalize_properties(service_id, props)
                    self._merge_into_cache(service_id, props)
                    return True, "ok", {"service_id": service_id, "realtime": True,
                                        "properties": props}
                return False, msg, {}

            if self.mode == MODE_GATEWAY_DIRECT and self._gateway:
                ok, msg, data = self._gateway.list_properties(service_id)
                if ok:
                    self._last_ok_ts = time.time()
                    props = pc.normalize_properties(service_id, data.get("properties") or {})
                    self._merge_into_cache(service_id, props)
                    return True, "ok", {"service_id": service_id,
                                        "realtime": bool(data.get("realtime")),
                                        "properties": props}
                return False, msg, {}

            props = self._mock.query(service_id)
            self._merge_into_cache(service_id, props)
            return True, "ok", {"service_id": service_id, "realtime": True, "properties": props}
        except Exception as exc:  # noqa: BLE001
            logger.exception("query_properties failed")
            return False, "实时查询异常：%s" % exc, {}

    def _merge_into_cache(self, service_id: str, props: Dict[str, Any]) -> None:
        with self._lock:
            if service_id not in self._last_services:
                self._last_services[service_id] = {}
            self._last_services[service_id].update(props or {})

    # ------------------------------------------------------------------ 核心 3：下发命令
    def create_command(self, service_id: str, command_name: str,
                       paras: Optional[Dict[str, Any]] = None) -> Tuple[bool, str, Dict[str, Any]]:
        """下发命令（对应 `POST /api/command`）。返回 (ok, msg, data)。"""
        paras = paras if isinstance(paras, dict) else {}
        ok, msg = validate_command(service_id, command_name, paras)
        if not ok:
            return False, msg, {}
        try:
            if self.mode == MODE_HUAWEI_CLOUD and self._cloud:
                ok2, msg2, data = self._cloud.create_command(service_id, command_name, paras)
                if ok2:
                    self._last_ok_ts = time.time()
                return ok2, msg2, data

            if self.mode == MODE_GATEWAY_DIRECT and self._gateway:
                ok2, msg2, data = self._gateway.create_command(service_id, command_name, paras)
                if ok2:
                    self._last_ok_ts = time.time()
                return ok2, msg2, data

            ok2, msg2, data = self._mock.apply_command(service_id, command_name, paras)
            return ok2, msg2, data
        except Exception as exc:  # noqa: BLE001
            logger.exception("create_command failed")
            return False, "下发命令异常：%s" % exc, {}

    # ------------------------------------------------------------------ 演示事件（仅 local_mock）
    def inject_demo_event(self, kind: str, **kwargs: Any) -> Tuple[bool, str, Dict[str, Any]]:
        if self.mode != MODE_LOCAL_MOCK:
            return False, "演示事件仅在 local_mock 模式下可用（当前 %s）" % self.mode, {}
        return self._mock.inject_event(kind, **kwargs)

    # ------------------------------------------------------------------ Jetson 代理辅助
    def fetch_jetson_snapshot(self, filename: str) -> Tuple[bool, str, bytes, str]:
        """从 Jetson `:5002/snapshots/{filename}` 拉原图，返回 (ok, msg, bytes, content_type)。"""
        safe = os.path.basename(filename or "")
        if not safe or safe != (filename or ""):
            return False, "非法文件名", b"", ""
        url = "%s/snapshots/%s" % (self.jetson_base, safe)
        try:
            with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT_SEC) as resp:
                return True, "ok", resp.read(), resp.headers.get("Content-Type", "image/jpeg")
        except Exception as exc:  # noqa: BLE001
            return False, "拉取抓拍图失败：%s" % exc, b"", ""

    def switch_jetson_lot_source(self, payload: Dict[str, Any]) -> Tuple[bool, str, Dict[str, Any]]:
        """转发 `POST /switch_source` 到 Jetson 场内进程。"""
        url = "%s/switch_source" % self.jetson_base
        body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json; charset=utf-8"})
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as resp:
                raw = resp.read().decode("utf-8", "replace")
            try:
                return True, "ok", json.loads(raw)
            except ValueError:
                return True, "ok", {"raw": raw[:200]}
        except Exception as exc:  # noqa: BLE001
            return False, "切换 Jetson 视频源失败：%s" % exc, {}


# --------------------------------------------------------------------------- 便捷工厂
def load_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    """加载 config.yaml；找不到时回退 config.example.yaml。"""
    import yaml  # PyYAML 已是网关侧依赖

    candidates = []
    if config_path:
        candidates.append(config_path)
    candidates.append(os.path.join(_PROJECT_DIR, "config", "config.yaml"))
    candidates.append(os.path.join(_PROJECT_DIR, "config", "config.example.yaml"))
    for path in candidates:
        if path and os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as fh:
                data = yaml.safe_load(fh) or {}
            logger.info("loaded config from %s", path)
            return data
    logger.warning("未找到任何配置文件，使用内置默认值")
    return {}
