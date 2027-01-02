# -*- coding: utf-8 -*-
"""应用状态容器：集中持有配置、数据客户端、规则引擎、WS 连接管理器。"""

import asyncio
import json
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional

from fastapi import WebSocket

from config import protocol as pc
from config.settings import BASE_DIR, load_config
from crud.parking import ParkingCRUD
from models.database import Database
from services.rule_engine import RuleEngine
from services.snapshot_store import SnapshotStore
from utils.huawei_amqp import HuaweiAmqpListener
from utils.huawei_client import HuaweiAppClient

logger = logging.getLogger(__name__)


class ConnectionManager:
    def __init__(self) -> None:
        self._conns: List[WebSocket] = []
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            self._conns.append(ws)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            if ws in self._conns:
                self._conns.remove(ws)

    async def broadcast(self, payload: Dict[str, Any]) -> None:
        async with self._lock:
            targets = list(self._conns)
        if not targets:
            return
        text = json.dumps(payload, ensure_ascii=False)
        outcomes = await asyncio.gather(
            *(asyncio.wait_for(ws.send_text(text), timeout=1) for ws in targets),
            return_exceptions=True,
        )
        dead = [ws for ws, outcome in zip(targets, outcomes)
                if isinstance(outcome, Exception)]
        if dead:
            async with self._lock:
                for ws in dead:
                    if ws in self._conns:
                        self._conns.remove(ws)

    @property
    def count(self) -> int:
        return len(self._conns)


class AppState:
    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config = config or load_config()
        web_cfg = dict(self.config.get("web") or {})
        self.host = str(web_cfg.get("host") or "0.0.0.0")
        self.port = int(web_cfg.get("port") or 8000)
        self.poll_interval = float(web_cfg.get("poll_interval_sec") or 1.5)
        # 与 config.yaml/README 保持一致：自动属性查询默认关闭，仅手动点击时查询。
        self.live_query_enabled = bool(web_cfg.get("query_enabled", False))
        self.live_query_interval = float(web_cfg.get("query_interval_sec") or 2.0)
        self.live_query_backoff = float(web_cfg.get("query_fail_backoff_sec") or 60.0)

        db_path = str(web_cfg.get("sqlite_path") or "./data/parking_web.db")
        if db_path != ":memory:" and not os.path.isabs(db_path):
            db_path = os.path.join(BASE_DIR, db_path)
        self.db_path = db_path if db_path == ":memory:" else os.path.normpath(db_path)

        self.db = Database(self.db_path)
        self.crud = ParkingCRUD(self.db)
        self.client = HuaweiAppClient(self.config)
        self.amqp = HuaweiAmqpListener(self.config, self._on_amqp_payload)
        self.snapshots = SnapshotStore(self.config)
        self.ws = ConnectionManager()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._wake_event: Optional[asyncio.Event] = None
        # 串行化后台轮询与演示事件注入，避免两者并发跑规则引擎导致重复处理/广播乱序。
        self.cycle_lock = asyncio.Lock()
        self.rules = RuleEngine(
            crud=self.crud,
            rules_cfg=self.config.get("parking_rules"),
            jetson_cfg=self.config.get("jetson"),
            command_sender=self._send_command,
            telemetry_interval_sec=web_cfg.get("telemetry_interval_sec", 20.0),
        )
        self.latest_payload: Dict[str, Any] = {}
        self.latest_logs: List[Dict[str, Any]] = []
        self.poll_task: Optional[asyncio.Task] = None
        self._query_stop = threading.Event()
        self._query_thread: Optional[threading.Thread] = None

    def start_amqp(self) -> None:
        """由 FastAPI startup 事件调用，避免 import 阶段连接云端。"""
        self._loop = asyncio.get_running_loop()
        self._wake_event = asyncio.Event()
        self.amqp.start()

    def _on_amqp_payload(self, payload: Dict[str, Any]) -> None:
        """AMQP 线程收到数据后更新缓存，并唤醒主轮询立即广播。"""
        self.client.ingest_amqp_payload(payload)
        self._wakeup_poller()

    def _wakeup_poller(self) -> None:
        loop, event = self._loop, self._wake_event
        if loop is not None and event is not None and loop.is_running():
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass

    async def wait_for_state_change(self, timeout: float) -> None:
        event = self._wake_event
        if event is None:
            await asyncio.sleep(timeout)
            return
        # 先清后等：避免等待结束后清掉刚到达、尚未被消费的唤醒信号。
        event.clear()
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass

    def start_live_query(self) -> None:
        """后台定时调用应用侧属性查询，保证属性值不依赖设备主动上报。"""
        if not self.live_query_enabled or self.client.app_mode != "huawei_cloud":
            return
        if self._query_thread is not None and self._query_thread.is_alive():
            return
        self._query_stop.clear()
        self._query_thread = threading.Thread(
            target=self._live_query_loop, name="live-property-query", daemon=True)
        self._query_thread.start()
        logger.info("属性查询轮询已启动 (interval=%.2fs, backoff=%.0fs)",
                    self.live_query_interval, self.live_query_backoff)

    def _live_query_loop(self) -> None:
        next_allowed: Dict[str, float] = {}
        while not self._query_stop.is_set():
            started = time.time()
            for sid in list(pc.SERVICE_PROPERTIES):
                if self._query_stop.is_set():
                    break
                if time.time() < next_allowed.get(sid, 0.0):
                    continue
                t0 = time.time()
                try:
                    self.client.query_properties(sid)
                except Exception:  # noqa: BLE001
                    logger.exception("自动属性查询失败: %s", sid)
                    next_allowed[sid] = time.time() + self.live_query_backoff
                    continue
                elapsed = time.time() - t0
                # 查询慢说明终端没有及时回复 prop_get，先退避，避免持续阻塞网关。
                if elapsed > 5.0:
                    next_allowed[sid] = time.time() + self.live_query_backoff
            self._wakeup_poller()
            wait = self.live_query_interval - (time.time() - started)
            if wait > 0:
                self._query_stop.wait(wait)

    def _send_command(self, service_id: str, command_name: str,
                      paras: Dict[str, Any]) -> tuple:
        """规则引擎下发命令回调，返回 (ok, msg, status, command_id)。"""
        ok, msg, data = self.client.create_command(service_id, command_name, paras)
        status = {
            "huawei_cloud": "accepted",
            "local_mock": "simulated",
        }.get(self.client.app_mode, "confirmed")
        return ok, msg, status if ok else "failed", (data or {}).get("command_id", "")

    def build_payload(self, alerts: Optional[List[Dict[str, Any]]] = None, *,
                      status: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        # 无参时复用已缓存的 status，绝不在事件循环里同步调用云端 SDK。
        payload = dict(status if status is not None else (self.latest_payload or {}))
        payload["latest_alert"] = alerts[-1] if alerts else None
        payload["mode"] = self.client.describe()
        payload["amqp"] = self.amqp.status()
        payload["logs"] = self.latest_logs[-12:]
        self.latest_payload = payload
        return payload

    def close(self) -> None:
        self._query_stop.set()
        if self._query_thread is not None and self._query_thread.is_alive():
            self._query_thread.join(timeout=2.0)
        self._query_thread = None
        self.amqp.stop()
        self.db.close()
