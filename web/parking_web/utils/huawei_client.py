# -*- coding: utf-8 -*-
"""Web 后端与「数据来源」之间的唯一适配层。

上层只调用三个方法，不关心数据来自华为云、树莓派网关还是内置模拟：
    client.get_status()                                  -> dict
    client.query_properties(service_id)                  -> (ok, msg, data)
    client.create_command(service_id, command_name, paras)-> (ok, msg, data)

铁律：任何异常都被捕获并转为 (False, 可读 msg, {})，绝不向上抛 500。
"""

import json
import logging
import math
import os
import random
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Tuple

from config import protocol as pc

logger = logging.getLogger(__name__)

MODE_HUAWEI_CLOUD = "huawei_cloud"
MODE_GATEWAY_DIRECT = "gateway_direct"
MODE_LOCAL_MOCK = "local_mock"
VALID_MODES = (MODE_HUAWEI_CLOUD, MODE_GATEWAY_DIRECT, MODE_LOCAL_MOCK)

HTTP_TIMEOUT_SEC = 4.0
GATE_OPEN_HOLD_SEC = 10.0  # 说明.md / 需求：GEAR_OPEN 控制挡杆抬起 10s

_PLACEHOLDERS = ("", "YOUR_HUAWEI_AK", "YOUR_HUAWEI_SK", "YOUR_PROJECT_ID",
                 "YOUR_DEVICE_ID", "YOUR_DEVICE_SECRET")


def _is_placeholder(value: Any) -> bool:
    if value is None:
        return True
    text = str(value).strip()
    return text in _PLACEHOLDERS or text.upper().startswith("YOUR_")


def _cfg_or_env(cfg: Dict[str, Any], key: str, env_names: Tuple[str, ...]) -> str:
    """配置文件优先；占位符或空值时回退到环境变量（密钥不写进仓库）。"""
    value = (cfg or {}).get(key)
    if not _is_placeholder(value):
        return str(value).strip()
    for name in env_names:
        value = os.environ.get(name)
        if not _is_placeholder(value):
            return str(value).strip()
    return ""


def _flatten_properties(props: Any) -> Dict[str, Any]:
    """把华为云影子/AMQP 中的嵌套 properties 展开成一层属性字典。

    网关历史上把 DeviceProperty 的 properties 字段再次包了一层，云端影子
    会保存为 {"properties": {"fireStatus": false}}；AMQP 推送也沿用这个结构。
    前端与物模型只认扁平属性，因此在这里统一兼容。
    """
    if not isinstance(props, dict):
        return {}
    out = dict(props)
    while isinstance(out.get("properties"), dict):
        nested = out.pop("properties")
        merged = dict(out)
        merged.update(nested)
        out = merged
    return out


def _obj_to_dict(obj: Any) -> Dict[str, Any]:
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
            except Exception:  # noqa: BLE001
                pass
    if hasattr(obj, "__dict__"):
        return {k: v for k, v in vars(obj).items() if not k.startswith("_")}
    return {}


# =========================================================================== 模式 3：local_mock
class LocalMockState:
    """内置模拟状态机：零外部依赖即可驱动全部界面与规则。"""

    def __init__(self, total_spots: int = 12) -> None:
        self._lock = threading.RLock()
        self._total_spots = max(1, min(100, int(total_spots or 12)))
        self._tick = 0
        self._gate_opened_at = 0.0
        self._state = pc.make_default_state(self._total_spots)
        self._state[pc.SERVICE_ENV]["freeSpots"] = max(0, self._total_spots - 3)

    def _drift(self) -> None:
        self._tick += 1
        env = self._state[pc.SERVICE_ENV]
        env["temperature"] = round(
            24.6 + 1.5 * math.sin(self._tick / 9.0) + random.uniform(-0.15, 0.15), 1)
        env["humid"] = int(max(20, min(95,
            52 + 6 * math.sin(self._tick / 13.0) + random.uniform(-1.0, 1.0))))
        env["ambientLight"] = int(max(0, min(100,
            38 + 12 * math.sin(self._tick / 11.0) + random.uniform(-3, 3))))
        env["totalSpots"] = self._total_spots
        # 道闸抬起 10 秒后自动落杆
        if self._state[pc.SERVICE_ACCESS]["gateStatus"] and self._gate_opened_at:
            if time.time() - self._gate_opened_at >= GATE_OPEN_HOLD_SEC:
                self._state[pc.SERVICE_ACCESS]["gateStatus"] = False
                self._gate_opened_at = 0.0

    def snapshot(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            self._drift()
            return {sid: dict(props) for sid, props in self._state.items()}

    def query(self, service_id: str) -> Dict[str, Any]:
        with self._lock:
            self._drift()
            return dict(self._state.get(service_id, {}))

    def apply_command(self, service_id: str, command_name: str,
                      paras: Dict[str, Any]) -> Tuple[bool, str, Dict[str, Any]]:
        with self._lock:
            ok, msg = pc.validate_command(service_id, command_name, paras or {})
            if not ok:
                return False, msg, {}
            paras = paras or {}
            result: Dict[str, Any] = {}

            if command_name == pc.COMMAND_LIGHT_SWITCH:
                raw = paras.get("switch")
                switch = raw.strip().lower() in ("1", "true", "yes", "on") if isinstance(raw, str) else bool(raw)
                light = self._state[pc.SERVICE_LIGHT]
                light["lightStatus"] = switch
                light["lightBrightness"] = 60 if switch else 0
                result = dict(light)

            elif command_name == pc.COMMAND_LIGHT_BRIGHTNESS:
                try:
                    brightness = max(0, min(100, int(paras.get("brightness", 0))))
                except (TypeError, ValueError):
                    return False, "brightness 必须是 0~100 的整数", {}
                light = self._state[pc.SERVICE_LIGHT]
                light["lightBrightness"] = brightness
                light["lightStatus"] = brightness > 0
                result = dict(light)

            elif command_name == pc.COMMAND_GEAR_OPEN:
                self._state[pc.SERVICE_ACCESS]["gateStatus"] = True
                self._gate_opened_at = time.time()
                result = {"gateStatus": True, "hold_sec": GATE_OPEN_HOLD_SEC}

            elif command_name == pc.COMMAND_ALARM_RESET:
                self._state[pc.SERVICE_FIRE]["fireStatus"] = False
                self._state[pc.SERVICE_SMOKE]["smokeStatus"] = False
                self._state[pc.SERVICE_ALARM]["alarmActive"] = False
                self._state[pc.SERVICE_VEHICLE]["parkingRegular"] = True
                self._state[pc.SERVICE_VEHICLE]["illegalPlate"] = ""
                result = {"alarmActive": False}

            return True, "ok", result

    def inject_event(self, kind: str, **kwargs: Any) -> Tuple[bool, str, Dict[str, Any]]:
        """模拟设备端主动上报（prop_post）。"""
        with self._lock:
            kind = (kind or "").strip().lower()
            access = self._state[pc.SERVICE_ACCESS]
            veh = self._state[pc.SERVICE_VEHICLE]
            fire = self._state[pc.SERVICE_FIRE]
            smoke = self._state[pc.SERVICE_SMOKE]
            alarm = self._state[pc.SERVICE_ALARM]
            env = self._state[pc.SERVICE_ENV]
            light = self._state[pc.SERVICE_LIGHT]

            if kind in ("plate", "entry", "exit", "access_auth"):
                plate = str(kwargs.get("plate") or "浙A88888").strip()
                access["plateNumber"] = plate[:16]
                access["eventTime"] = pc.now_str()
                result: Dict[str, Any] = {
                    "plateNumber": access["plateNumber"],
                    "eventTime": access["eventTime"],
                }
                if kind == "access_auth":
                    result["authorized"] = kwargs.get("authorized")
                return True, "ok", result

            if kind == "fire":
                fire["fireStatus"] = True
                alarm["alarmActive"] = True
                return True, "ok", {"fireStatus": True, "alarmActive": True}

            if kind == "smoke":
                smoke["smokeStatus"] = True
                alarm["alarmActive"] = True
                return True, "ok", {"smokeStatus": True, "alarmActive": True}

            if kind == "illegal":
                plate = str(kwargs.get("plate") or "浙A66666").strip()
                veh["parkingRegular"] = False
                veh["illegalPlate"] = plate[:16]
                access["eventTime"] = pc.now_str()
                return True, "ok", {"parkingRegular": False, "illegalPlate": plate}

            if kind in ("clear", "reset"):
                fire["fireStatus"] = False
                smoke["smokeStatus"] = False
                alarm["alarmActive"] = False
                veh["parkingRegular"] = True
                veh["illegalPlate"] = ""
                return True, "ok", {"cleared": True}

            if kind == "spots":
                raw = kwargs.get("value")
                if raw is not None:
                    free = max(0, min(self._total_spots, int(raw)))
                else:
                    status = str(kwargs.get("status") or "100")
                    free = max(0, self._total_spots - sum(1 for c in status if c == "1"))
                env["freeSpots"] = free
                return True, "ok", {"totalSpots": self._total_spots, "freeSpots": free}

            if kind == "light":
                on = bool(kwargs.get("value", 1))
                light["lightStatus"] = on
                light["lightBrightness"] = 60 if on else 0
                return True, "ok", dict(light)

            return False, "未知演示事件类型：%s" % kind, {}


# =========================================================================== 模式 1：huawei_cloud
class _HuaweiCloudBackend:
    """华为云 IoTDA 应用侧 SDK (v5) 薄封装。"""

    def __init__(self, app_cfg: Dict[str, Any]) -> None:
        self.cfg = app_cfg or {}
        self.available = False
        self.error = ""
        self._client = None
        self._req: Dict[str, Any] = {}
        self._device_command_request: Any = None
        self._init_client()

    def _init_client(self) -> None:
        # 按第 8 章：IAM 用户 AK/SK 放在环境变量中，不硬编码进仓库。
        ak = _cfg_or_env(self.cfg, "ak", (
            "HW_CLOUD_HTTPS_SDK_AK", "CLOUD_SDK_AK", "HW_CLOUD_SDK_AK"))
        sk = _cfg_or_env(self.cfg, "sk", (
            "HW_CLOUD_HTTPS_SDK_SK", "CLOUD_SDK_SK", "HW_CLOUD_SDK_SK"))
        endpoint = str(self.cfg.get("app_endpoint") or "").strip()
        project_id = self.cfg.get("project_id")
        if not ak or not sk:
            self.error = ("缺少应用侧 AK/SK：请在 config.yaml 填写，或设置环境变量 "
                          "HW_CLOUD_HTTPS_SDK_AK / HW_CLOUD_HTTPS_SDK_SK")
            return
        if not endpoint or "iotda-app" not in endpoint:
            self.error = "huawei_app.app_endpoint 应为应用侧 iotda-app 域名"
            return
        try:
            from huaweicloudsdkcore.auth.credentials import (  # type: ignore
                BasicCredentials, DerivedCredentials,
            )
            from huaweicloudsdkcore.region.region import Region  # type: ignore
            from huaweicloudsdkiotda.v5 import (  # type: ignore
                IoTDAClient, ShowDeviceRequest, ShowDeviceShadowRequest,
                ListPropertiesRequest, CreateCommandRequest, DeviceCommandRequest,
            )
        except Exception as exc:  # noqa: BLE001
            self.error = ("未安装 huaweicloudsdkiotda：%s，"
                          "请执行 pip install huaweicloudsdkiotda" % exc)
            return
        try:
            credentials = BasicCredentials(ak, sk)
            try:
                credentials = credentials.with_derived_predicate(
                    DerivedCredentials.get_default_derived_predicate())
            except Exception:  # noqa: BLE001
                if not _is_placeholder(project_id):
                    credentials = credentials.with_project_id(project_id)
            region = os.environ.get("HUAWEI_REGION_ID", "cn-east-3").strip()
            builder = (IoTDAClient.new_builder()
                       .with_credentials(credentials)
                       .with_region(Region(id=region, endpoint=endpoint)))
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
        except Exception as exc:  # noqa: BLE001
            self.error = "初始化华为云 SDK 失败：%s" % exc

    def _with_instance(self, request: Any) -> Any:
        instance_id = str(self.cfg.get("instance_id") or "").strip()
        if instance_id:
            try:
                request.instance_id = instance_id
            except Exception:  # noqa: BLE001
                pass
        return request

    @property
    def device_id(self) -> str:
        return str(self.cfg.get("device_id") or "").strip()

    def fetch_device_status(self) -> Optional[str]:
        try:
            req = self._with_instance(self._req["device"](device_id=self.device_id))
            status = self._client.show_device(req).status
            return status if status in ("ONLINE", "OFFLINE", "ABNORMAL", "INACTIVE", "FROZEN") else None
        except Exception as exc:  # noqa: BLE001
            logger.warning("ShowDevice 失败：%s", exc)
            return None

    def fetch_shadow(self) -> Tuple[bool, str, Dict[str, Dict[str, Any]]]:
        if not self.available:
            return False, self.error or "huawei_cloud backend unavailable", {}
        try:
            req = self._with_instance(self._req["shadow"](device_id=self.device_id))
            return True, "ok", self._parse_shadow(self._client.show_device_shadow(req))
        except Exception as exc:  # noqa: BLE001
            return False, "ShowDeviceShadow 失败：%s" % exc, {}

    def list_properties(self, service_id: str) -> Tuple[bool, str, Dict[str, Any]]:
        if not self.available:
            return False, self.error or "huawei_cloud backend unavailable", {}
        try:
            req = self._with_instance(self._req["list"](
                device_id=self.device_id, service_id=service_id))
            data = _obj_to_dict(self._client.list_properties(req))
            props: Dict[str, Any] = {}
            # SDK 的真实返回结构是 response.services[i].properties，不是顶层 properties。
            services = (data.get("response") or {}).get("services") or []
            for item in services:
                item_d = _obj_to_dict(item)
                props.update(_flatten_properties(item_d.get("properties")))
            return True, "ok", props
        except Exception as exc:  # noqa: BLE001
            return False, "ListProperties 失败：%s" % exc, {}

    def create_command(self, service_id: str, command_name: str,
                       paras: Dict[str, Any]) -> Tuple[bool, str, Dict[str, Any]]:
        if not self.available:
            return False, self.error or "huawei_cloud backend unavailable", {}
        try:
            body = self._device_command_request(
                service_id=service_id, command_name=command_name, paras=paras or {})
            req = self._with_instance(self._req["command"](
                device_id=self.device_id, body=body))
            data = _obj_to_dict(self._client.create_command(req))
            result = {
                "command_id": data.get("command_id", ""),
                "service_id": service_id,
                "command_name": command_name,
            }
            # 第 8 章命令下发的同步返回里包含设备应答，保留给前端显示。
            response = _obj_to_dict(data.get("response"))
            if response:
                result["response"] = response
            return True, "ok", result
        except Exception as exc:  # noqa: BLE001
            return False, "CreateCommand 失败：%s" % exc, {}

    @staticmethod
    def _parse_shadow(rsp: Any) -> Dict[str, Dict[str, Any]]:
        data = _obj_to_dict(rsp)
        out: Dict[str, Dict[str, Any]] = {}
        shadow = data.get("shadow") or []
        if not isinstance(shadow, (list, tuple)):
            shadow = [shadow]
        for entry in shadow:
            entry_d = _obj_to_dict(entry)
            sid = entry_d.get("service_id") or entry_d.get("serviceId")
            if not sid:
                continue
            reported = _obj_to_dict(entry_d.get("reported"))
            props = reported if reported else (entry_d.get("properties") or {})
            out[str(sid)] = _flatten_properties(props)
        return out


# =========================================================================== 模式 2：gateway_direct
class _GatewayDirectBackend:
    """直连树莓派网关本地兜底 API（:8087）。"""

    def __init__(self, cfg: Dict[str, Any], local_api_port: int = 8087) -> None:
        cfg = cfg or {}
        host = str(cfg.get("ip") or "127.0.0.1").strip()
        self.base = "http://%s:%d" % (host, int(local_api_port or 8087))
        self.error = ""

    def _request(self, path: str, method: str = "GET",
                 payload: Optional[dict] = None) -> Tuple[bool, str, Any]:
        body = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(self.base + path, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SEC) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return False, "网关 HTTP %s：%s" % (exc.code, exc.reason), None
        except urllib.error.URLError as exc:
            self.error = "无法连接网关 %s：%s" % (self.base, exc.reason)
            return False, self.error, None
        except Exception as exc:  # noqa: BLE001
            return False, "请求网关异常：%s" % exc, None
        try:
            parsed = json.loads(raw)
        except ValueError:
            return False, "网关返回非 JSON：%s" % raw[:160], None
        if not isinstance(parsed, dict):
            return False, "网关返回结构异常", None
        if parsed.get("code") not in (0, None):
            return False, str(parsed.get("msg") or "网关返回错误"), parsed.get("data")
        return True, "ok", parsed.get("data")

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
        return True, "ok", {"service_id": service_id,
                            "realtime": bool(data.get("realtime")),
                            "properties": data.get("properties") or {}}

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
    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config = config or {}
        self._app_cfg = dict(self.config.get("huawei_app") or {})
        self._gw_cfg = dict(self.config.get("gateway") or {})
        self._jetson_cfg = dict(self.config.get("jetson") or {})
        self._rules_cfg = dict(self.config.get("parking_rules") or {})

        self.requested_mode = str(self._app_cfg.get("app_mode") or MODE_LOCAL_MOCK).strip()
        if self.requested_mode not in VALID_MODES:
            self.requested_mode = MODE_LOCAL_MOCK
        self.mode_fallback_reason = ""
        self._lock = threading.RLock()
        self._last_services: Dict[str, Dict[str, Any]] = (
            {} if self.requested_mode == MODE_HUAWEI_CLOUD else pc.make_default_state())
        self._amqp_services: Dict[str, Dict[str, Any]] = {}
        self._amqp_seen_at: Dict[str, float] = {}
        self._query_services: Dict[str, Dict[str, Any]] = {}
        self._query_seen_at: Dict[str, float] = {}
        self._last_ok_ts = 0.0
        self._last_error = ""
        self._device_status: Optional[str] = None
        self._next_device_status_check = 0.0

        self._cloud: Optional[_HuaweiCloudBackend] = None
        self._gateway: Optional[_GatewayDirectBackend] = None
        self._mock = LocalMockState(int(self._rules_cfg.get("total_spots") or 12))
        self._activate()

    def _activate(self) -> None:
        if self.requested_mode == MODE_HUAWEI_CLOUD:
            self.mode = MODE_HUAWEI_CLOUD
            self._cloud = _HuaweiCloudBackend(self._app_cfg)
            self._last_error = self._cloud.error
        elif self.requested_mode == MODE_GATEWAY_DIRECT:
            self.mode = MODE_GATEWAY_DIRECT
            self._gateway = _GatewayDirectBackend(
                self._gw_cfg, int(self._gw_cfg.get("local_api_port") or 8087))
        else:
            self.mode = MODE_LOCAL_MOCK
        logger.info("HuaweiAppClient mode=%s (requested=%s)", self.mode, self.requested_mode)

    @property
    def app_mode(self) -> str:
        return self.mode

    @property
    def cloud_connected(self) -> bool:
        if self.mode == MODE_LOCAL_MOCK:
            return True
        if self.mode == MODE_GATEWAY_DIRECT:
            return bool(self._last_ok_ts and time.time() - self._last_ok_ts < 10.0)
        return bool(not self._last_error and self._last_ok_ts
                    and time.time() - self._last_ok_ts < 30.0)

    @property
    def streams(self) -> Dict[str, str]:
        j = self._jetson_cfg
        ip = str(j.get("ip") or "127.0.0.1")
        port = j.get("stream_port") or j.get("lot_stream_port") or 5002
        return {
            "camera_url": "http://%s:%s/video_feed" % (ip, port),
        }

    def describe(self) -> Dict[str, Any]:
        return {
            "requested_mode": self.requested_mode,
            "active_mode": self.mode,
            "fallback_reason": self.mode_fallback_reason,
            "cloud_connected": self.cloud_connected,
            "device_status": self._device_status,
            "last_error": self._last_error,
        }

    # ------------------------------------------------------------------ 核心 1：全量状态
    def get_status(self) -> Dict[str, Any]:
        services, meta = self._collect_services()
        with self._lock:
            self._last_services = services
        return {
            "timestamp": pc.now_str(),
            "app_mode": self.mode,
            "cloud_connected": self.cloud_connected,
            "streams": self.streams,
            "services": services,
            "meta": meta,
        }

    def _collect_services(self) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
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
                            self._next_device_status_check = now + 10.0
                            self._device_status = self._cloud.fetch_device_status()
                        services: Dict[str, Dict[str, Any]] = {}
                        for sid, props in shadow.items():
                            if sid in pc.SERVICE_PROPERTIES:
                                reported = pc.normalize_properties(sid, props)
                                if reported:
                                    services[sid] = reported
                        # 按“观测时间”合并 AMQP 推送和属性查询，避免旧的查询结果
                        # 覆盖刚到达的实时推送（例如 smokeStatus=true 被旧 false 覆盖）。
                        with self._lock:
                            amqp_snapshot = {
                                sid: (dict(props), self._amqp_seen_at.get(sid, 0.0))
                                for sid, props in self._amqp_services.items()
                            }
                            query_snapshot = {
                                sid: (dict(props), self._query_seen_at.get(sid, 0.0))
                                for sid, props in self._query_services.items()
                            }
                        for sid in set(amqp_snapshot) | set(query_snapshot):
                            if sid not in pc.SERVICE_PROPERTIES:
                                continue
                            sources = []
                            if sid in query_snapshot:
                                sources.append(query_snapshot[sid])
                            if sid in amqp_snapshot:
                                sources.append(amqp_snapshot[sid])
                            sources.sort(key=lambda item: item[1])
                            for props, _seen_at in sources:
                                reported = pc.normalize_properties(sid, props)
                                if reported:
                                    services.setdefault(sid, {}).update(reported)
                        return services, meta
                    self._last_error = msg
                    self._device_status = None
                    self._next_device_status_check = 0.0

            elif self.mode == MODE_GATEWAY_DIRECT and self._gateway:
                ok, msg, data = self._gateway.fetch_status()
                if ok:
                    self._last_ok_ts = time.time()
                    self._last_error = ""
                    merged = pc.make_default_state()
                    for sid, props in (data.get("services") or {}).items():
                        if sid in merged and isinstance(props, dict):
                            merged[sid].update(pc.normalize_properties(sid, props))
                    meta = {
                        "clients": data.get("clients") or {},
                        "duties": data.get("duties") or {},
                        "offline_queue_count": data.get("offline_queue_count", 0),
                    }
                    return merged, meta
                self._last_error = msg

            else:
                self._last_ok_ts = time.time()
                return self._mock.snapshot(), meta
        except Exception as exc:  # noqa: BLE001
            self._last_error = "采集状态异常：%s" % exc
            logger.exception("collect services failed")
        with self._lock:
            return ({sid: dict(props) for sid, props in self._last_services.items()}, meta)

    # ------------------------------------------------------------------ 核心 2：实时查询
    def query_properties(self, service_id: str) -> Tuple[bool, str, Dict[str, Any]]:
        if service_id not in pc.SERVICE_PROPERTIES:
            return False, "未知服务 service_id: %s" % service_id, {}
        query_started = time.time()
        try:
            if self.mode == MODE_HUAWEI_CLOUD and self._cloud:
                ok, msg, props = self._cloud.list_properties(service_id)
                if not ok:
                    return False, msg, {}
                self._last_ok_ts = time.time()
                props = pc.normalize_properties(service_id, props)
                if not props:
                    # ListProperties 某些情况下返回空，退回设备影子读取当前值。
                    ok_shadow, _msg_shadow, shadow = self._cloud.fetch_shadow()
                    if ok_shadow:
                        props = pc.normalize_properties(
                            service_id, shadow.get(service_id, {}))
            elif self.mode == MODE_GATEWAY_DIRECT and self._gateway:
                ok, msg, data = self._gateway.list_properties(service_id)
                if not ok:
                    return False, msg, {}
                self._last_ok_ts = time.time()
                props = pc.normalize_properties(service_id, data.get("properties") or {})
            else:
                props = self._mock.query(service_id)
            self._merge_into_cache(service_id, props, seen_at=query_started)
            return True, "ok", {"service_id": service_id, "realtime": True,
                                "properties": props}
        except Exception as exc:  # noqa: BLE001
            return False, "实时查询异常：%s" % exc, {}

    def _merge_into_cache(self, service_id: str, props: Dict[str, Any],
                          seen_at: Optional[float] = None) -> None:
        with self._lock:
            self._last_services.setdefault(service_id, {}).update(props or {})
            if self.mode == MODE_HUAWEI_CLOUD:
                self._query_services.setdefault(service_id, {}).update(props or {})
                # 查询结果按“发起查询时刻”计龄；查询过程中到达的 AMQP 推送更晚、胜出。
                self._query_seen_at[service_id] = seen_at or time.time()

    # ------------------------------------------------------------------ 核心 3：下发命令
    def create_command(self, service_id: str, command_name: str,
                       paras: Optional[Dict[str, Any]] = None) -> Tuple[bool, str, Dict[str, Any]]:
        paras = paras if isinstance(paras, dict) else {}
        ok, msg = pc.validate_command(service_id, command_name, paras)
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
            if ok2:
                self._merge_into_cache(service_id, data)
            return ok2, msg2, data
        except Exception as exc:  # noqa: BLE001
            return False, "下发命令异常：%s" % exc, {}

    def ingest_amqp_payload(self, payload: Dict[str, Any]) -> Tuple[int, int]:
        """把 AMQP 推送的 device.property 消息合并进状态缓存。

        返回 (解析到的服务数, 实际更新属性数)。线程安全，供 AMQP 线程调用。
        """
        if not isinstance(payload, dict):
            return 0, 0
        body = ((payload.get("notify_data") or {}).get("body") or {})
        services = body.get("services") or []
        if not isinstance(services, list):
            return 0, 0
        merged: Dict[str, Dict[str, Any]] = {}
        for item in services:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("service_id") or "")
            if sid not in pc.SERVICE_PROPERTIES:
                continue
            props = _flatten_properties(item.get("properties"))
            normalized = pc.normalize_properties(sid, props)
            if normalized:
                merged.setdefault(sid, {}).update(normalized)
        if not merged:
            return 0, 0
        observed_at = time.time()
        with self._lock:
            for sid, props in merged.items():
                self._amqp_services.setdefault(sid, {}).update(props)
                self._amqp_seen_at[sid] = observed_at
                self._last_services.setdefault(sid, {}).update(props)
        self._last_ok_ts = observed_at
        self._last_error = ""
        return len(merged), sum(len(v) for v in merged.values())

    def inject_demo_event(self, kind: str, **kwargs: Any) -> Tuple[bool, str, Dict[str, Any]]:
        if self.mode != MODE_LOCAL_MOCK:
            return False, "演示事件仅在 local_mock 模式下可用（当前 %s）" % self.mode, {}
        return self._mock.inject_event(kind, **kwargs)
