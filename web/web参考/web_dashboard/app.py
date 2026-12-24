# -*- coding: utf-8 -*-
"""
智慧停车场监控系统 —— Web 监控大屏后端（T2.3）
======================================================================

技术栈：FastAPI + uvicorn（零构建工具，前端纯静态托管）。

严格实现《AI开发总规范》§9：
- §9.1 所有 REST 统一返回 `{"code": 0, "msg": "ok", "data": ...}`，**绝不抛 500 白屏**；
- §9.1 `WS /ws/live` 每 `1.5s` 或新事件触发推送，结构与规范示例逐字段一致；
- §9.2 全部 11 类端点；
- §9.3 车牌白名单自动抬杆与自动计费（由 `rule_engine.RuleEngine` 实现）。

启动：
    cd work/smart_parking_project
    python web_dashboard/app.py --config config/config.example.yaml
    # 或指定模式
    python web_dashboard/app.py --mode local_mock

三种数据模式由 `config.yaml` 的 `huawei_app.app_mode` 决定：
`huawei_cloud`（真实云）/ `gateway_direct`（直连树莓派 :8087）/ `local_mock`（内置模拟）。
"""

import argparse
import asyncio
import json
import logging
import os
import sys
from typing import Any, Dict, List, Optional

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_DIR = os.path.dirname(_THIS_DIR)
if _PROJECT_DIR not in sys.path:
    sys.path.insert(0, _PROJECT_DIR)

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, Response  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from web_dashboard.huawei_app_client import (  # noqa: E402
    HuaweiAppClient, load_config,
)
from web_dashboard.rule_engine import RuleEngine  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("web_dashboard")

STATIC_DIR = os.path.join(_THIS_DIR, "static")

CODE_OK = 0
CODE_BAD_REQUEST = 400
CODE_NOT_FOUND = 404
CODE_SERVER_ERROR = 500


# --------------------------------------------------------------------------- 统一响应
def ok(data: Any = None, msg: str = "ok") -> JSONResponse:
    return JSONResponse({"code": CODE_OK, "msg": msg, "data": data})


def fail(msg: str, code: int = CODE_BAD_REQUEST, data: Any = None) -> JSONResponse:
    """HTTP 状态恒为 200，业务错误只在 `code` 里体现（§9.1 铁律）。"""
    return JSONResponse({"code": code, "msg": msg, "data": data})


# --------------------------------------------------------------------------- 请求体模型
class CommandBody(BaseModel):
    service_id: str = Field(..., description="物模型服务 ID")
    command_name: str = Field(..., description="物模型命令名")
    paras: Dict[str, Any] = Field(default_factory=dict, description="命令参数")


class WhitelistBody(BaseModel):
    plate_number: str
    owner_name: str = ""
    note: str = ""


class SwitchSourceBody(BaseModel):
    source: str = Field(default="camera", description="camera | test_video")


class DemoEventBody(BaseModel):
    kind: str = Field(..., description="plate|exit|fire|smoke|illegal|clear|spots")
    plate: Optional[str] = None
    value: Optional[int] = None
    status: Optional[str] = None
    snapshot: Optional[str] = None


# --------------------------------------------------------------------------- WS 连接管理
class ConnectionManager:
    def __init__(self) -> None:
        self._conns: List[WebSocket] = []
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._conns.append(ws)
        logger.info("WS client connected (total=%d)", len(self._conns))

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            if ws in self._conns:
                self._conns.remove(ws)
        logger.info("WS client disconnected (total=%d)", len(self._conns))

    async def broadcast(self, payload: Dict[str, Any]) -> None:
        async with self._lock:
            targets = list(self._conns)
        if not targets:
            return
        text = json.dumps(payload, ensure_ascii=False)
        dead: List[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_text(text)
            except Exception:  # noqa: BLE001 - 客户端已断开
                dead.append(ws)
        if dead:
            async with self._lock:
                for ws in dead:
                    if ws in self._conns:
                        self._conns.remove(ws)

    @property
    def count(self) -> int:
        return len(self._conns)


# --------------------------------------------------------------------------- 应用状态
class AppState:
    """把配置 / 数据客户端 / 规则引擎 / WS 管理器收在一起，便于测试注入。"""

    def __init__(self, config: Dict[str, Any]) -> None:
        self.config = config or {}
        web_cfg = dict(self.config.get("web_dashboard") or {})
        self.host = str(web_cfg.get("host") or "0.0.0.0")
        self.port = int(web_cfg.get("port") or 8000)
        self.poll_interval = float(
            (self.config.get("huawei_app") or {}).get("shadow_poll_interval_sec") or 1.5)

        db_path = str(web_cfg.get("sqlite_path") or "./data/parking_web.db")
        if not os.path.isabs(db_path):
            db_path = os.path.join(_PROJECT_DIR, db_path)
        self.db_path = db_path

        self.client = HuaweiAppClient(self.config)
        self.rules = RuleEngine(
            db_path=self.db_path,
            rules_cfg=self.config.get("parking_rules"),
            jetson_cfg=self.config.get("jetson"),
            command_sender=self._send_command,
        )
        self.ws = ConnectionManager()
        self.latest_payload: Dict[str, Any] = {}
        self.latest_logs: List[Dict[str, Any]] = []

    # 规则引擎的下发回调
    def _send_command(self, service_id: str, command_name: str,
                      paras: Dict[str, Any]):
        okc, msg, _data = self.client.create_command(service_id, command_name, paras)
        return okc, msg

    # ------------------------------------------------------------------ 组装 WS 载荷
    def build_payload(self, alerts: Optional[List[Dict[str, Any]]] = None, *,
                      status: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload = status if status is not None else self.client.get_status()
        payload["latest_alert"] = (alerts or [None])[-1] if alerts else None
        payload["mode"] = self.client.describe()
        payload["logs"] = self.latest_logs[-12:]
        self.latest_payload = payload
        return payload


def create_app(config: Optional[Dict[str, Any]] = None) -> FastAPI:
    """工厂函数：测试时可用自定义 config 造一个独立 app。"""
    app = FastAPI(
        title="智慧停车场监控系统 Web 大屏",
        version="1.0.0",
        description="Stage 2 —— FastAPI + 应用侧 SDK / 网关直连 / 本地模拟 三模式",
    )
    state = AppState(config or load_config())
    app.state.park = state

    if os.path.isdir(STATIC_DIR):
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    # ---------------------------------------------------------------- 全局异常兜底
    @app.exception_handler(Exception)
    async def _unhandled(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error")
        return fail("服务器内部错误：%s" % exc, CODE_SERVER_ERROR)

    # ---------------------------------------------------------------- 后台轮询协程
    async def poller() -> None:
        """每 `shadow_poll_interval_sec` 拉一次状态 → 跑规则引擎 → WS 广播。"""
        logger.info("poller started (interval=%.2fs, mode=%s)",
                    state.poll_interval, state.client.app_mode)
        while True:
            try:
                status = state.client.get_status()
                # 规则引擎是同步阻塞的（SQLite），放线程池避免卡住事件循环
                services = status.get("services")
                result = await asyncio.to_thread(state.rules.process_state, services) if services else {}
                alerts = result.get("alerts") or []
                logs = result.get("logs") or []
                if logs:
                    state.latest_logs = (state.latest_logs + logs)[-60:]
                payload = state.build_payload(alerts, status=status)
                await state.ws.broadcast(payload)
            except asyncio.CancelledError:
                logger.info("poller cancelled")
                raise
            except Exception as exc:  # noqa: BLE001 - 轮询绝不能因单次异常退出
                logger.exception("poll loop error: %s", exc)
            await asyncio.sleep(state.poll_interval)

    @app.on_event("startup")
    async def _startup() -> None:
        app.state.poll_task = asyncio.create_task(poller())

    @app.on_event("shutdown")
    async def _shutdown() -> None:
        task = getattr(app.state, "poll_task", None)
        if task:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        state.rules.close()

    # =================================================================== REST 端点
    @app.get("/")
    async def index() -> Response:
        index_path = os.path.join(STATIC_DIR, "index.html")
        if not os.path.isfile(index_path):
            return fail("前端文件 static/index.html 缺失", CODE_NOT_FOUND)
        return FileResponse(index_path)

    @app.get("/api/status")
    async def api_status() -> JSONResponse:
        return ok(state.build_payload())

    @app.post("/api/query/{service_id}")
    async def api_query(service_id: str) -> JSONResponse:
        okc, msg, data = state.client.query_properties(service_id)
        if not okc:
            return fail(msg, CODE_BAD_REQUEST)
        # 主动刷新缓存后立刻广播一帧，前端无需等下一个 1.5s
        await state.ws.broadcast(state.build_payload())
        return ok(data, msg)

    @app.post("/api/command")
    async def api_command(body: CommandBody) -> JSONResponse:
        okc, msg, data = state.client.create_command(
            body.service_id, body.command_name, body.paras)
        if not okc:
            return fail(msg, CODE_BAD_REQUEST)
        command_state = "华为云已受理命令" if data.get("command_id") else "已下发命令"
        state.latest_logs = (state.latest_logs + [{
            "time": state.latest_payload.get("timestamp", ""),
            "level": "info",
            "message": "%s %s / %s %s" % (
                command_state, body.service_id, body.command_name, json.dumps(body.paras, ensure_ascii=False)),
            "plate": "",
        }])[-60:]
        await state.ws.broadcast(state.build_payload())
        return ok(data, msg)

    @app.get("/api/whitelist")
    async def api_whitelist_list() -> JSONResponse:
        return ok(state.rules.list_whitelist())

    @app.post("/api/whitelist")
    async def api_whitelist_add(body: WhitelistBody) -> JSONResponse:
        okc, msg = state.rules.add_whitelist(
            body.plate_number, body.owner_name, body.note)
        if not okc:
            return fail(msg, CODE_BAD_REQUEST)
        return ok(state.rules.list_whitelist(), msg)

    @app.delete("/api/whitelist/{plate}")
    async def api_whitelist_delete(plate: str) -> JSONResponse:
        okc, msg = state.rules.delete_whitelist(plate)
        if not okc:
            return fail(msg, CODE_NOT_FOUND)
        return ok(state.rules.list_whitelist(), msg)

    @app.get("/api/records")
    async def api_records(limit: int = 50) -> JSONResponse:
        return ok(state.rules.list_records(limit))

    @app.get("/api/alarms")
    async def api_alarms(limit: int = 50) -> JSONResponse:
        return ok(state.rules.list_alarms(limit))

    @app.get("/api/history")
    async def api_history(limit: int = 30) -> JSONResponse:
        return ok(state.rules.list_history(limit))

    @app.get("/api/proxy/snapshot/{filename}")
    async def api_proxy_snapshot(filename: str) -> Response:
        okc, msg, content, content_type = state.client.fetch_jetson_snapshot(filename)
        if not okc:
            return fail(msg, CODE_NOT_FOUND)
        return Response(content=content, media_type=content_type or "image/jpeg")

    @app.post("/api/jetson/switch_lot_source")
    async def api_switch_lot_source(body: SwitchSourceBody) -> JSONResponse:
        okc, msg, data = state.client.switch_jetson_lot_source(
            body.model_dump() if hasattr(body, "model_dump") else body.dict())
        if not okc:
            return fail(msg, CODE_BAD_REQUEST)
        return ok(data, msg)

    @app.post("/api/demo/event")
    async def api_demo_event(body: DemoEventBody) -> JSONResponse:
        okc, msg, data = state.client.inject_demo_event(
            body.kind, plate=body.plate, value=body.value,
            status=body.status, snapshot=body.snapshot)
        if not okc:
            return fail(msg, CODE_BAD_REQUEST)
        # 立刻跑一次规则引擎，让注入的事件马上产生告警/抬杆
        status = state.client.get_status()
        result = await asyncio.to_thread(
            state.rules.process_state, status.get("services") or {})
        logs = result.get("logs") or []
        if logs:
            state.latest_logs = (state.latest_logs + logs)[-60:]
        await state.ws.broadcast(state.build_payload(result.get("alerts") or []))
        return ok({"event": data, "plate_result": result.get("plate_result"),
                   "alerts": result.get("alerts")}, msg)

    # =================================================================== WebSocket
    @app.websocket("/ws/live")
    async def ws_live(ws: WebSocket) -> None:
        await state.ws.connect(ws)
        try:
            # 连上先推一帧当前状态，前端无需空等 1.5s
            await ws.send_text(json.dumps(state.build_payload(), ensure_ascii=False))
            while True:
                # 客户端可发心跳文本；这里只读不处理业务
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.info("WS closed: %s", exc)
        finally:
            await state.ws.disconnect(ws)

    return app


# --------------------------------------------------------------------------- CLI
def main() -> None:
    parser = argparse.ArgumentParser(description="智慧停车场 Web 监控大屏")
    parser.add_argument("--config", default=None, help="配置文件路径（默认找 config/config.yaml）")
    parser.add_argument("--mode", default=None,
                        choices=["huawei_cloud", "gateway_direct", "local_mock"],
                        help="覆盖 config.yaml 里的 huawei_app.app_mode")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()

    config = load_config(args.config)
    if args.mode:
        config.setdefault("huawei_app", {})["app_mode"] = args.mode
    web_cfg = config.setdefault("web_dashboard", {})
    if args.host:
        web_cfg["host"] = args.host
    if args.port:
        web_cfg["port"] = args.port

    app = create_app(config)
    state: AppState = app.state.park
    logger.info("启动 Web 大屏：http://%s:%d  (mode=%s)",
                state.host, state.port, state.client.app_mode)
    if state.client.mode_fallback_reason:
        logger.warning("模式回退原因：%s", state.client.mode_fallback_reason)

    import uvicorn
    uvicorn.run(app, host=state.host, port=state.port, log_level="info")


if __name__ == "__main__":
    main()
