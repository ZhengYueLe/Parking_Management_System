# -*- coding: utf-8 -*-
"""Jetson Nano 与网关的通信层。

on_Received_Gateway_Message(message)
jetson_nano_propset_process(request_id, service_id, properties)
jetson_nano_propget_process(request_id, service_id, props)
jetson_nano_command_process(request_id, service_id, command_name, paras)
jetson_nano_property_post_to_gateway(service_id, props)

通信方式按 Gateway_Parking_System 的实际接收逻辑实现：
TCP 原始 JSON，不带换行；每条报文一次发送，长度不超过网关当前接收上限 4096 字节。
"""

import codecs
import json
import socket
import threading
import time
from typing import Any, Callable, Dict, List, Optional

MAX_MESSAGE_BYTES = 4096
SEND_GAP_SEC = 1.0

# Jetson 端职责声明：服务名和属性名直接使用《说明.md》/STM32 中的原始字符串。
JETSON_NANO_DUTIES = {
    "VehicleAccessMonitorControl": {
        "props": ["plateNumber", "eventTime"],
        "commands": [],
    },
    "VehicleMonitorControl": {
        "props": ["parkingRegular", "illegalPlate", "snapshot"],
        "commands": [],
    },
    "EnvironmentMonitorControl": {
        "props": ["totalSpots", "freeSpots"],
        "commands": [],
    },
}

_sock: Optional[socket.socket] = None
_recv_thread: Optional[threading.Thread] = None
_stop_event = threading.Event()
_send_lock = threading.Lock()
_prop_get_provider: Optional[Callable[[str], Dict[str, Any]]] = None
_command_provider: Optional[Callable[[str, str, Any], Any]] = None


def _dump_json(payload: Dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def jetson_nano_device_send(message: str) -> bool:
    """对应 STM32 的 STM32_Device_Send，发送一条完整 JSON 报文。"""
    if not isinstance(message, str):
        message = _dump_json(message)
    message = message.strip()
    if not message or message[0] != "{" or message[-1] != "}":
        print("[网关] 发送失败：报文不是完整的 JSON 对象")
        return False

    data = message.encode("utf-8")
    if len(data) > MAX_MESSAGE_BYTES:
        print("[网关] 发送失败：报文长度 %d 超过网关 4096 字节限制" % len(data))
        return False

    sock = _sock
    if sock is None:
        print("[网关] 发送失败：尚未连接网关")
        return False

    with _send_lock:
        try:
            sock.sendall(data)
            # 网关按 recv(4096) 收完整 JSON，无换行分隔。每条发送后至少间隔 1 秒，
            # 避免两条报文被合并到同一次 recv 中。
            time.sleep(SEND_GAP_SEC)
            return True
        except OSError as exc:
            print("[网关] 发送失败: %s" % exc)
            return False


def _send_dev_duties(duties: Dict[str, Any]) -> bool:
    payload: Dict[str, Any] = {"msg_type": "dev_duties"}
    payload.update(duties)
    text = _dump_json(payload)
    if len(text.encode("utf-8")) <= MAX_MESSAGE_BYTES:
        return jetson_nano_device_send(text)

    # 正常情况下 Jetson 的三个服务远小于 4096 字节；若以后服务增多，
    # 则按服务拆分 dev_duties，网关会把它们合并到职责总表。
    ok = True
    for service_id, spec in duties.items():
        one = {"msg_type": "dev_duties", service_id: spec}
        ok = jetson_nano_device_send(_dump_json(one)) and ok
    return ok


def jetson_nano_gateway_connect(host: str, port: int,
                                prop_get_provider: Optional[Callable[[str], Dict[str, Any]]] = None,
                                command_provider: Optional[Callable[[str, str, Any], Any]] = None) -> None:
    """连接网关并发送 dev_duties。

    prop_get_provider 用于属性查询时读取当前业务状态；Jetson 的识别逻辑
    通过这个回调向通信层提供属性值。
    """
    global _sock, _recv_thread, _prop_get_provider, _command_provider

    jetson_nano_gateway_close()
    sock = socket.create_connection((host, int(port)), timeout=5.0)
    sock.settimeout(None)
    try:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass

    _sock = sock
    _stop_event.clear()
    _prop_get_provider = prop_get_provider
    _command_provider = command_provider
    _recv_thread = threading.Thread(target=_recv_loop, name="gateway-recv", daemon=True)
    _recv_thread.start()

    _send_dev_duties(JETSON_NANO_DUTIES)


def jetson_nano_gateway_close() -> None:
    """关闭与网关的连接。"""
    global _sock, _recv_thread
    _stop_event.set()
    sock = _sock
    _sock = None
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass
    thread = _recv_thread
    _recv_thread = None
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=1.0)


def _recv_loop() -> None:
    sock = _sock
    if sock is None:
        return

    decoder = codecs.getincrementaldecoder("utf-8")()
    buffer = ""
    json_decoder = json.JSONDecoder()

    while not _stop_event.is_set():
        try:
            chunk = sock.recv(4096)
        except OSError:
            break
        if not chunk:
            break
        try:
            buffer += decoder.decode(chunk)
        except UnicodeDecodeError:
            print("[网关] UTF-8 解码失败")
            break

        while True:
            text = buffer.lstrip()
            if not text:
                buffer = ""
                break
            if not text.startswith("{"):
                pos = text.find("{")
                if pos < 0:
                    buffer = ""
                    break
                buffer = text[pos:]
                continue
            try:
                obj, end = json_decoder.raw_decode(text)
            except json.JSONDecodeError:
                buffer = text
                if len(buffer) > 65536:
                    buffer = ""
                break
            buffer = text[end:]
            try:
                on_Received_Gateway_Message(_dump_json(obj))
            except Exception as exc:
                print("[网关] 消息处理失败: %s" % exc)
    print("[网关] 接收线程结束")


def on_Received_Gateway_Message(message: str) -> None:
    """对应 STM32 同名函数：解析网关下发消息并按 msg_type 分发。"""
    if isinstance(message, str):
        try:
            msg = json.loads(message)
        except (TypeError, ValueError) as exc:
            print("[网关] JSON 解析失败: %s" % exc)
            return
    else:
        msg = message

    if not isinstance(msg, dict):
        print("[网关] 消息不是 JSON 对象")
        return

    msg_type = msg.get("msg_type", "")
    request_id = msg.get("request_id", "")
    service_id = msg.get("service_id", "")

    if msg_type == "command":
        command_name = msg.get("command_name", "")
        paras = msg.get("paras") or {}
        jetson_nano_command_process(request_id, service_id, command_name, paras)
    elif msg_type == "prop_set":
        properties = msg.get("properties") or {}
        jetson_nano_propset_process(request_id, service_id, properties)
    elif msg_type == "prop_get":
        props = msg.get("props") or []
        jetson_nano_propget_process(request_id, service_id, props)
    else:
        print("[网关] 忽略未知消息类型: %s" % msg_type)


def jetson_nano_propset_process(request_id: str, service_id: str,
                                properties: Dict[str, Any]) -> None:
    """对应 STM32 的 stm32_propset_process。

    《说明.md》中 Jetson 负责的属性都是只读的，没有可写属性；
    收到设置请求时仍然按网关要求返回 prop_set_rsp 回执。
    """
    print("[网关] prop_set: service=%s properties=%s" % (service_id, properties))
    response = {
        "msg_type": "prop_set_rsp",
        "request_id": request_id,
        "service_id": service_id,
    }
    jetson_nano_device_send(_dump_json(response))


def jetson_nano_propget_process(request_id: str, service_id: str,
                                props: List[str]) -> None:
    """对应 STM32 的 stm32_propget_process：读取当前状态并返回 prop_get_rsp。"""
    state: Dict[str, Any] = {}
    if _prop_get_provider is not None:
        try:
            state = _prop_get_provider(service_id) or {}
        except Exception as exc:
            print("[网关] 读取属性状态失败: %s" % exc)
            state = {}

    result: Dict[str, Any] = {}
    if isinstance(props, list):
        for name in props:
            if name in state:
                result[name] = state[name]
    elif isinstance(state, dict):
        result = dict(state)

    response = {
        "msg_type": "prop_get_rsp",
        "request_id": request_id,
        "service_id": service_id,
        "properties": result,
    }
    jetson_nano_device_send(_dump_json(response))


def jetson_nano_command_process(request_id: str, service_id: str,
                                command_name: str, paras: Dict[str, Any]) -> None:
    """对应 STM32 的 stm32_command_process。

    Jetson 当前没有声明命令；GEAR_OPEN、LIGHT_SWITCH 等命令由 STM32 执行。
    这里按网关要求返回 command_rsp，后续如需 Jetson 自己的命令可在此扩展。
    """
    print("[网关] command: service=%s command=%s paras=%s" % (
        service_id, command_name, paras))
    if _command_provider is not None:
        try:
            _command_provider(service_id, command_name, paras)
        except Exception as exc:
            print("[网关] 命令处理失败: %s" % exc)

    response = {
        "msg_type": "command_rsp",
        "request_id": request_id,
        "service_id": service_id,
    }
    jetson_nano_device_send(_dump_json(response))


def jetson_nano_property_post_to_gateway(service_id: str,
                                         props: Dict[str, Any]) -> bool:
    """对应 STM32 的 stm32_property_post_to_gateway，主动上报属性。

    Gateway_Parking_System 的 property_post_relay 会去掉 msg_type 和
    service_id，再把剩余字段整体当作 ServiceProperty.properties，
    因此这里按网关实际解析把属性平铺到与 service_id 同级。
    """
    payload: Dict[str, Any] = {
        "msg_type": "prop_post",
        "service_id": service_id,
    }
    if isinstance(props, dict):
        payload.update(props)

    ok = jetson_nano_device_send(_dump_json(payload))
    if ok:
        print("[%s] → %s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"),
                                service_id, props))
    return ok
