# -*- coding: utf-8 -*-
"""应用状态容器：集中持有配置、数据客户端、规则引擎、WS 连接管理器。"""

import asyncio
import json
import logging
import os
from typing import Any, Dict, List, Optional

from fastapi import WebSocket

from config import protocol as pc
from config.settings import BASE_DIR, load_config
from crud.parking import ParkingCRUD
from models.database import Database
from services.rule_engine import RuleEngine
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


class AppState:
    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config = config or load_config()
        web_cfg = dict(self.config.get("web") or {})
        self.host = str(web_cfg.get("host") or "0.0.0.0")
        self.port = int(web_cfg.get("port") or 8000)
        self.poll_interval = float(web_cfg.get("poll_interval_sec") or 1.5)

        db_path = str(web_cfg.get("sqlite_path") or "./data/parking_web.db")
        if db_path != ":memory:" and not os.path.isabs(db_path):
            db_path = os.path.join(BASE_DIR, db_path)
        self.db_path = db_path if db_path == ":memory:" else os.path.normpath(db_path)

        self.db = Database(self.db_path)
        self.crud = ParkingCRUD(self.db)
        self.client = HuaweiAppClient(self.config)
        self.ws = ConnectionManager()
        self.rules = RuleEngine(
            crud=self.crud,
            rules_cfg=self.config.get("parking_rules"),
            jetson_cfg=self.config.get("jetson"),
            command_sender=self._send_command,
        )
        self.latest_payload: Dict[str, Any] = {}
        self.latest_logs: List[Dict[str, Any]] = []
        self.poll_task: Optional[asyncio.Task] = None

    def _send_command(self, service_id: str, command_name: str,
                      paras: Dict[str, Any]) -> (bool, str):
        ok, msg, _data = self.client.create_command(service_id, command_name, paras)
        return ok, msg

    def build_payload(self, alerts: Optional[List[Dict[str, Any]]] = None, *,
                      status: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload = status if status is not None else self.client.get_status()
        payload["latest_alert"] = (alerts or [None])[-1] if alerts else None
        payload["mode"] = self.client.describe()
        payload["logs"] = self.latest_logs[-12:]
        self.latest_payload = payload
        return payload

    def close(self) -> None:
        self.db.close()
