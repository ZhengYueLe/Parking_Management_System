# -*- coding: utf-8 -*-
"""总览与实时推送：/api/status、/api/protocol、/api/messages、/ws/live。"""

import asyncio
import json
from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect

from config import protocol as pc
from utils.response import ok

router = APIRouter(tags=["dashboard"])


def _state(request: Request):
    return request.app.state.park


@router.get("/api/status")
async def api_status(request: Request):
    state = _state(request)
    status = await asyncio.to_thread(state.client.get_status) if not state.latest_payload else None
    return ok(state.build_payload(status=status))


@router.get("/api/protocol")
async def api_protocol(request: Request):
    return ok(pc.describe_protocol())


@router.get("/api/messages")
async def api_messages(request: Request, limit: int = 40):
    return ok(_state(request).crud.list_messages(limit))


@router.websocket("/ws/live")
async def ws_live(ws: WebSocket):
    state = ws.app.state.park
    await state.ws.connect(ws)
    try:
        status = await asyncio.to_thread(state.client.get_status) if not state.latest_payload else None
        await ws.send_text(json.dumps(state.build_payload(status=status), ensure_ascii=False))
        while True:
            await ws.receive_text()  # 客户端心跳，只读不处理
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # noqa: BLE001
        from services.app_state import logger
        logger.info("WS closed: %s", exc)
    finally:
        await state.ws.disconnect(ws)
