# 智慧停车场监控系统 · Web 端

基于 **FastAPI** 的停车场监控大屏，物模型与接口规范严格对齐《说明.md》中的 7 个服务（LightMonitor / FireMonitor / SmokeMonitor / VehicleAccessMonitor / VehicleMonitor / EnvironmentMonitor / AlarmMonitor）。

## 启动

```bash
pip install -r requirements.txt
python main.py                    # 默认 local_mock，离线即可演示全部功能
python main.py --mode gateway_direct   # 直连树莓派网关 http://<gateway_ip>:8087
python main.py --mode huawei_cloud     # 华为云 IoTDA 应用侧 SDK
```

浏览器打开 `http://127.0.0.1:8000`。`config/config.yaml` 可配置模式、AK/SK、网关与 Jetson 地址、计费及白名单。

## 数据来源模式

| 模式 | 说明 |
| --- | --- |
| `local_mock` | 内置模拟状态机，支持演示事件注入、命令执行与实时查询，零外部依赖 |
| `gateway_direct` | 请求网关 `/local/status`、`/local/query/{sid}`、`/local/command` |
| `huawei_cloud` | 调用华为云 IoTDA 应用侧 SDK（`ShowDeviceShadow` / `ListProperties` / `CreateCommand`） |

## 主要接口

统一返回 `{"code": 0, "msg": "ok", "data": ...}`。

- `GET /` 监控大屏；`WS /ws/live` 1.5s 实时推送
- `GET /api/status` 全量状态；`GET /api/protocol` 物模型契约；`GET /api/messages` 网关 JSON 消息
- `POST /api/query/{service_id}` 实时属性查询（对应 `prop_get` / `prop_get_rsp`）
- `POST /api/command` 下发命令（`LIGHT_SWITCH`、`LIGHT_SWITCH_BRIGHTNESS`、`GEAR_OPEN`、`ALARM_RESET`）
- `POST /api/demo/event` 模拟设备 `prop_post`（仅 local_mock）
- `GET/POST/DELETE /api/whitelist` 白名单；`GET /api/records`、`/api/alarms`、`/api/history`

## 与报告的对应关系

- 基本要求：大屏展示照明灯、温湿度、环境光、烟雾/火焰、进出场车牌、违停记录；支持属性查询与 `LIGHT_SWITCH` / `GEAR_OPEN` 命令下发。
- 拓展要求（1）：通过华为云应用侧 SDK 远程查询、下发命令，并显示设备主动上报的数据。
- 拓展要求（2）：白名单车牌（或授权校验事件）自动下发 `GEAR_OPEN` 抬杆。
