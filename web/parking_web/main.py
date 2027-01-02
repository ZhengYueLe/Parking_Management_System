# -*- coding: utf-8 -*-
"""智慧停车场监控系统 —— Web 监控大屏后端 (FastAPI)

启动：
    python main.py                                  # 本地模拟模式（默认）
    python main.py --mode gateway_direct            # 直连树莓派网关 :8087
    python main.py --mode huawei_cloud              # 华为云 IoTDA 应用侧 SDK
    python main.py --config config/config.yaml --port 8000

分层结构参考 FastAPI结构参考/toutiao_backend：
    config/    配置与物模型契约
    models/    SQLite 数据模型
    schemas/   请求体 Pydantic 模型
    crud/      数据访问层
    utils/     统一响应 + 华为云/网关/模拟数据客户端
    services/  应用状态与业务规则引擎
    routers/   REST 与 WebSocket 路由
    static/    零构建静态前端
"""

import argparse
import asyncio
import logging
import os

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from config.settings import BASE_DIR, load_config
from routers import dashboard, device, records
from services.app_state import AppState
from utils.response import CODE_NOT_FOUND, CODE_SERVER_ERROR, fail

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("parking_web")

STATIC_DIR = os.path.join(BASE_DIR, "static")


def create_app(config: dict = None) -> FastAPI:
    app = FastAPI(
        title="智慧停车场监控系统 Web 端",
        version="1.0.0",
        description="FastAPI + 物模型契约 + 三模式数据源（华为云 / 网关直连 / 本地模拟）",
    )
    state = AppState(config)
    app.state.park = state

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    if os.path.isdir(STATIC_DIR):
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.exception_handler(Exception)
    async def _unhandled(_request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error")
        return fail("服务器内部错误：%s" % exc, CODE_SERVER_ERROR)

    async def poller() -> None:
        """定时拉状态 → 跑规则引擎 → WS 广播。"""
        logger.info("poller started (interval=%.2fs, mode=%s)",
                    state.poll_interval, state.client.app_mode)
        # 首帧基线：云端/网关模式启动时影子中可能残留上一次的车牌事件，
        # 跳过首帧的车牌处理，等终端产生新 eventTime 再入场/出场，避免误放行或误计费。
        baseline_pending = state.client.app_mode != "local_mock"
        while True:
            try:
                async with state.cycle_lock:
                    status = await asyncio.to_thread(state.client.get_status)
                    services = status.get("services") or {}
                    result = {}
                    if services:
                        result = await asyncio.to_thread(
                            state.rules.process_state, services,
                            accept_plate_event=not baseline_pending)
                        baseline_pending = False
                    alerts = result.get("alerts") or []
                    logs = result.get("logs") or []
                    if logs:
                        state.latest_logs = (state.latest_logs + logs)[-60:]
                    payload = state.build_payload(alerts, status=status)
                await state.ws.broadcast(payload)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 轮询绝不能因单次异常退出
                logger.exception("poll loop error: %s", exc)
            # AMQP/属性查询有新数据时立即唤醒，否则按 1.5s 兜底刷新。
            await state.wait_for_state_change(state.poll_interval)

    async def snapshot_sync() -> None:
        """把 Jetson 上的违规抓拍图同步到 Web 本地 data/snapshots 目录。"""
        logger.info("snapshot sync started (dir=%s, interval=%.1fs)",
                    state.snapshots.local_dir, state.snapshots.sync_interval)
        while True:
            try:
                names = state.crud.list_snapshot_names()
                for name in names:
                    if state.snapshots.exists(name):
                        continue
                    ok = await asyncio.to_thread(state.snapshots.download, name)
                    if not ok:
                        # Jetson 当前离线，下一轮再试，避免一次卡住很久
                        break
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning("snapshot sync error: %s", exc)
            await asyncio.sleep(state.snapshots.sync_interval)

    @app.on_event("startup")
    async def _startup() -> None:
        state.start_amqp()
        state.start_live_query()
        app.state.poll_task = asyncio.create_task(poller())
        app.state.snapshot_task = asyncio.create_task(snapshot_sync())

    @app.on_event("shutdown")
    async def _shutdown() -> None:
        for attr in ("poll_task", "snapshot_task"):
            task = getattr(app.state, attr, None)
            if task:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
        state.close()

    app.include_router(dashboard.router)
    app.include_router(device.router)
    app.include_router(records.router)

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(os.path.join(STATIC_DIR, "index.html"))

    @app.get("/health")
    async def health():
        return {"status": "ok", "mode": state.client.app_mode}

    return app


app = create_app()


def main() -> None:
    parser = argparse.ArgumentParser(description="智慧停车场 Web 监控大屏")
    parser.add_argument("--config", default=None, help="配置文件路径")
    parser.add_argument("--mode", default=None,
                        choices=["huawei_cloud", "gateway_direct", "local_mock"],
                        help="覆盖 config.yaml 的 huawei_app.app_mode")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()

    config = load_config(args.config)
    if args.mode:
        config.setdefault("huawei_app", {})["app_mode"] = args.mode
    web_cfg = config.setdefault("web", {})
    if args.host:
        web_cfg["host"] = args.host
    if args.port:
        web_cfg["port"] = args.port

    # 模块级 app 已创建过一个 AppState；有命令行覆盖时先释放它，避免双轮询器
    app.state.park.close()
    application = create_app(config)
    state: AppState = application.state.park
    logger.info("启动 Web 大屏：http://%s:%d  (mode=%s, db=%s)",
                state.host, state.port, state.client.app_mode, state.db_path)
    if state.client.describe().get("last_error"):
        logger.warning("数据源提示：%s", state.client.describe()["last_error"])

    import uvicorn
    uvicorn.run(application, host=state.host, port=state.port, log_level="info")


if __name__ == "__main__":
    main()
