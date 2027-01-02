# -*- coding: utf-8 -*-
"""设备交互：属性查询（prop_get）、命令下发（command）、设备上报模拟（prop_post）。"""

import asyncio
from fastapi import APIRouter, Request

from config import protocol as pc
from schemas.api import CommandBody, DemoEventBody
from utils.response import CODE_BAD_REQUEST, fail, ok

router = APIRouter(prefix="/api", tags=["device"])


def _state(request: Request):
    return request.app.state.park


@router.post("/query/{service_id}")
async def api_query(request: Request, service_id: str):
    state = _state(request)
    schema = pc.SERVICE_PROPERTIES.get(service_id)
    if schema is None:
        return fail("未知服务 service_id: %s" % service_id, CODE_BAD_REQUEST)
    msg = pc.make_prop_get_msg(service_id, list(schema.keys()))
    state.rules.log_message("downlink", msg)
    okc, msg_text, data = await asyncio.to_thread(state.client.query_properties, service_id)
    if not okc:
        return fail(msg_text, CODE_BAD_REQUEST)
    rsp = pc.make_rsp_msg("prop_get_rsp", msg["request_id"],
                          service_id, data.get("properties") or {})
    state.rules.log_message("uplink", rsp)
    await state.ws.broadcast(state.build_payload())
    return ok(data, msg_text)


@router.post("/command")
async def api_command(request: Request, body: CommandBody):
    state = _state(request)
    okc, msg, data = await asyncio.to_thread(
        state.client.create_command, body.service_id, body.command_name, body.paras)
    if not okc:
        return fail(msg, CODE_BAD_REQUEST)
    # 人工下发命令按接口规范记录 command / command_rsp 消息
    cmd_msg = pc.make_command_msg(body.service_id, body.command_name, body.paras)
    state.rules.log_message("downlink", cmd_msg)
    state.rules.log_message("uplink", pc.make_rsp_msg(
        "command_rsp", cmd_msg["request_id"], body.service_id))
    state.latest_logs = (state.latest_logs + [{
        "time": state.latest_payload.get("timestamp", pc.now_str()),
        "level": "info",
        "message": "已下发 %s / %s %s" % (
            body.service_id, body.command_name,
            "" if not body.paras else str(body.paras)),
        "plate": "",
    }])[-60:]
    await state.ws.broadcast(state.build_payload())
    label = "华为云已受理命令" if (data or {}).get("command_id") else "已下发命令"
    return ok(data, label)


@router.post("/demo/event")
async def api_demo_event(request: Request, body: DemoEventBody):
    """模拟设备端主动上报（prop_post），仅 local_mock 模式可用。"""
    state = _state(request)
    kwargs = {}
    for key in ("plate", "owner", "authorized", "value", "status", "snapshot"):
        val = getattr(body, key, None)
        if val is not None:
            kwargs[key] = val
    async with state.cycle_lock:
        okc, msg, data = await asyncio.to_thread(
            state.client.inject_demo_event, body.kind, **kwargs)
        if not okc:
            return fail(msg, CODE_BAD_REQUEST)

        # 按接口规范记录设备端属性提交消息
        sid_map = {
            "plate": pc.SERVICE_ACCESS, "entry": pc.SERVICE_ACCESS,
            "exit": pc.SERVICE_ACCESS, "access_auth": pc.SERVICE_ACCESS,
            "fire": pc.SERVICE_FIRE, "smoke": pc.SERVICE_SMOKE,
            "illegal": pc.SERVICE_VEHICLE, "clear": pc.SERVICE_ALARM,
            "spots": pc.SERVICE_ENV, "light": pc.SERVICE_LIGHT,
            "reset": pc.SERVICE_ALARM,
        }
        state.rules.log_message("uplink", pc.make_prop_post_msg(
            sid_map.get(body.kind, pc.SERVICE_ACCESS), data))

        status = state.client.get_status()
        result = await asyncio.to_thread(
            state.rules.process_state, status.get("services") or {},
            {"kind": body.kind, **kwargs} if body.kind == "access_auth" else None)
        logs = result.get("logs") or []
        if logs:
            state.latest_logs = (state.latest_logs + logs)[-60:]
        alerts = result.get("alerts") or []
        payload = state.build_payload(alerts, status=status)
    await state.ws.broadcast(payload)
    return ok({
        "event": data,
        "plate_result": result.get("plate_result"),
        "alerts": alerts,
    }, msg)
