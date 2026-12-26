# -*- coding: utf-8 -*-
"""Jetson Nano 网关通信常量。

服务名、属性名和命令名按项目《说明.md》的 ...MonitorControl 命名，
与 STM32 侧保持一致。Jetson 只声明自己负责的三个服务。
"""

# 设备身份：用于日志和 /health，不写入网关报文。
DEVICE_NAME = "jetson_gate"

# 报文类型：与 STM32 及 Gateway_Parking_System 保持一致。
MSG_DEV_DUTIES = "dev_duties"
MSG_PROP_POST = "prop_post"
MSG_PROP_SET = "prop_set"
MSG_PROP_SET_RSP = "prop_set_rsp"
MSG_PROP_GET = "prop_get"
MSG_PROP_GET_RSP = "prop_get_rsp"
MSG_COMMAND = "command"
MSG_COMMAND_RSP = "command_rsp"

# 服务名：与 STM32、《说明.md》保持一致。
SERVICE_LIGHT = "LightMonitorControl"
SERVICE_FIRE = "FireMonitorControl"
SERVICE_SMOKE = "SmokeMonitorControl"
SERVICE_VEHICLE_ACCESS = "VehicleAccessMonitorControl"
SERVICE_VEHICLE_MONITOR = "VehicleMonitorControl"
SERVICE_ENVIRONMENT = "EnvironmentMonitorControl"
SERVICE_ALARM = "AlarmMonitorControl"

# 命令名：供对齐参考；Jetson 目前不声明命令。
COMMAND_LIGHT_SWITCH = "LIGHT_SWITCH"
COMMAND_LIGHT_SWITCH_BRIGHTNESS = "LIGHT_SWITCH_BRIGHTNESS"
COMMAND_GEAR_OPEN = "GEAR_OPEN"
COMMAND_ALARM_RESET = "ALARM_RESET"

# Jetson 端职责：网关根据这份声明路由属性查询和命令。
JETSON_NANO_DUTIES = {
    SERVICE_VEHICLE_ACCESS: {
        "props": ["plateNumber", "eventTime"],
        "commands": [],
    },
    SERVICE_VEHICLE_MONITOR: {
        "props": ["parkingRegular", "illegalPlate"],
        "commands": [],
    },
    SERVICE_ENVIRONMENT: {
        "props": ["totalSpots", "freeSpots"],
        "commands": [],
    },
}
