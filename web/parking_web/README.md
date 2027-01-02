# 智慧停车场监控系统 · Web 端

基于 **FastAPI** 的停车场监控大屏，物模型与接口规范严格对齐《说明.md》中的 7 个服务（LightMonitorControl / FireMonitorControl / SmokeMonitorControl / VehicleAccessMonitorControl / VehicleMonitorControl / EnvironmentMonitorControl / AlarmMonitorControl）。

## 启动

```bash
pip install -r requirements.txt
python main.py                         # 读取 config.yaml（当前为 huawei_cloud）
python main.py --mode huawei_cloud     # 华为云 IoTDA 应用侧 HTTPS + AMQP
python main.py --mode local_mock       # 无网络时离线演示
python main.py --mode gateway_direct   # 直连树莓派网关 http://<gateway_ip>:8087
```

浏览器打开 `http://127.0.0.1:8000`。`config/config.yaml` 可配置模式、设备 ID、应用侧 endpoint、AMQP 队列、网关与 Jetson 地址、计费及白名单。

## 华为云参数（按第 8 章）

IAM 用户的 HTTPS 密钥不写入仓库，启动前在 Windows 用户环境变量中配置：

```text
HW_CLOUD_HTTPS_SDK_AK
HW_CLOUD_HTTPS_SDK_SK
HW_CLOUD_AMQPS_SDK_AK
HW_CLOUD_AMQPS_SDK_AC
```

`config/config.yaml` 中填写：

- `huawei_app.app_mode: huawei_cloud`
- `huawei_app.device_id`：华为云 IoTDA 设备 ID，当前为 `6b23a717e094d615928d2482_parkingIot_controller_1`
- `huawei_app.app_endpoint`：实例详情页“应用接入 HTTPS”域名
- `huawei_app.instance_id` / `project_id`：单实例/基础版可留空
- `amqp.host`、`amqp.queue_name`：实例详情页 AMQPS 域名和 AMQP 队列名

AMQP 默认从环境变量读取接入凭证；`amqp.access_key` / `amqp.access_code` 留空即可。AMQP 只负责接收云端推送，下发命令和属性查询仍走 HTTPS 应用侧 SDK，后端保持 FastAPI。

## 实时数据更新

- STM32/Jetson 主动上报的属性通过 AMQP 实时接收，并立即唤醒 WebSocket 推送；
- Web 每 1.5 秒读取设备影子作为兜底数据；
- 自动属性查询默认关闭（`web.query_enabled: false`）；只有点击页面的“实时查询”按钮时才调用 `ListProperties`，查询结果立即覆盖到页面；
- 若以后需要后台自动查询，可把 `web.query_enabled` 改为 `true`，并配置 `web.query_interval_sec`。

云端需先在 IoTDA 实例中创建 AMQP 队列和数据转发规则（第 8 章 3.1~3.2 节），并启动规则；否则 AMQP 客户端能连上队列但收不到设备属性推送。

## 数据来源模式

| 模式 | 说明 |
| --- | --- |
| `local_mock` | 内置模拟状态机，支持演示事件注入、命令执行与实时查询，零外部依赖 |
| `gateway_direct` | 请求网关 `/local/status`、`/local/query/{sid}`、`/local/command` |
| `huawei_cloud` | 调用华为云 IoTDA 应用侧 SDK（`ShowDeviceShadow` / `ListProperties` / `CreateCommand`），并用 AMQP 接收属性推送 |

## 违规抓拍

- 设备上报的 VehicleMonitorControl.snapshot 保存到 larm_logs.snapshot；
- 告警接口 /api/alarms 返回 snapshot 和 snapshot_url；
- 图片通过 Web 代理 /api/snapshots/{name} 读取 Jetson 的 /snapshots/{name}；
- 大屏“违规抓拍”卡片显示抓拍图、车牌和违规时间。

## 主要接口

统一返回 `{"code": 0, "msg": "ok", "data": ...}`。

- `GET /` 监控大屏；`WS /ws/live` 1.5s 实时推送
- `GET /api/status` 全量状态；`GET /api/protocol` 物模型契约；`GET /api/messages` 网关 JSON 消息
- `POST /api/query/{service_id}` 实时属性查询（对应 `prop_get` / `prop_get_rsp`）
- `POST /api/command` 下发命令（`LIGHT_SWITCH`、`LIGHT_SWITCH_BRIGHTNESS`、`GEAR_OPEN`、`ALARM_RESET`）
- `POST /api/demo/event` 模拟设备 `prop_post`（仅 local_mock）
- `GET/POST/DELETE /api/whitelist` 白名单；`GET /api/records`、`/api/alarms`、`/api/history`

## 放行与计费规则（与终端 LotStateMachine 对齐）

- **入场**：第一次识别到车牌记为入场并下发 `GEAR_OPEN`。白名单车辆直接放行、车费恒为 0；非白名单临停车在有空位时放行并登记在场，车位已满时拒绝。
- **离场**：终端以「摄像头连续 `plate_leave_reset_sec` 秒看不到车牌」判定离场，重发同一车牌 + 新 `eventTime`；Web 端据此走出场结算分支，用设备上报的入场/离场时刻计算时长：白名单 0 元，非白名单按 `(时长 - free_duration_sec) / billing_unit_sec` 向上取整乘 `rate_per_unit` 计费。
- **一致性**：抬杆命令下发成功才推进进出场账本；每个 `(车牌, eventTime)` 事件持久化去重（`gate_command_attempts`），重启不重放；手动删除的默认白名单记入 `whitelist_removals`，重启不复活。

## 与报告的对应关系

- 基本要求：大屏展示照明灯、温湿度、环境光、烟雾/火焰、进出场车牌、违停记录；支持属性查询与 `LIGHT_SWITCH` / `GEAR_OPEN` 命令下发。
- 拓展要求（1）：通过华为云应用侧 SDK 远程查询、下发命令，并显示设备主动上报的数据。
- 拓展要求（2）：白名单车牌（或授权校验事件）自动下发 `GEAR_OPEN` 抬杆；非白名单按离场时长计费。

