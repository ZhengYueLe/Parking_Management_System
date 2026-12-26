# -*- coding: utf-8 -*-
"""Jetson Nano 网关通信包。

对外统一导出：
  - 报文/服务常量（protocol_constants.py）
  - 网关连接、收发以及与 STM32 对齐的通信处理函数（jetson_nano_gateway.py）
"""

from .protocol_constants import (
    COMMAND_ALARM_RESET,
    COMMAND_GEAR_OPEN,
    COMMAND_LIGHT_SWITCH,
    COMMAND_LIGHT_SWITCH_BRIGHTNESS,
    DEVICE_NAME,
    JETSON_NANO_DUTIES,
    MSG_COMMAND,
    MSG_COMMAND_RSP,
    MSG_DEV_DUTIES,
    MSG_PROP_GET,
    MSG_PROP_GET_RSP,
    MSG_PROP_POST,
    MSG_PROP_SET,
    MSG_PROP_SET_RSP,
    SERVICE_ALARM,
    SERVICE_ENVIRONMENT,
    SERVICE_FIRE,
    SERVICE_LIGHT,
    SERVICE_SMOKE,
    SERVICE_VEHICLE_ACCESS,
    SERVICE_VEHICLE_MONITOR,
)
from .jetson_nano_gateway import (
    jetson_nano_command_process,
    jetson_nano_device_send,
    jetson_nano_gateway_close,
    jetson_nano_gateway_connect,
    jetson_nano_property_post_to_gateway,
    jetson_nano_propget_process,
    jetson_nano_propset_process,
    on_Received_Gateway_Message,
)

__all__ = [
    "DEVICE_NAME",
    "JETSON_NANO_DUTIES",
    "MSG_COMMAND",
    "MSG_COMMAND_RSP",
    "MSG_DEV_DUTIES",
    "MSG_PROP_GET",
    "MSG_PROP_GET_RSP",
    "MSG_PROP_POST",
    "MSG_PROP_SET",
    "MSG_PROP_SET_RSP",
    "SERVICE_ALARM",
    "SERVICE_ENVIRONMENT",
    "SERVICE_FIRE",
    "SERVICE_LIGHT",
    "SERVICE_SMOKE",
    "SERVICE_VEHICLE_ACCESS",
    "SERVICE_VEHICLE_MONITOR",
    "COMMAND_ALARM_RESET",
    "COMMAND_GEAR_OPEN",
    "COMMAND_LIGHT_SWITCH",
    "COMMAND_LIGHT_SWITCH_BRIGHTNESS",
    "jetson_nano_command_process",
    "jetson_nano_device_send",
    "jetson_nano_gateway_close",
    "jetson_nano_gateway_connect",
    "jetson_nano_property_post_to_gateway",
    "jetson_nano_propget_process",
    "jetson_nano_propset_process",
    "on_Received_Gateway_Message",
]
