# -*- coding: utf-8 -*-
"""业务记录：白名单、进出场账单、告警、环境时序。"""

from fastapi import APIRouter, Request

from schemas.api import WhitelistBody
from utils.response import CODE_BAD_REQUEST, CODE_NOT_FOUND, fail, ok

router = APIRouter(prefix="/api", tags=["records"])


def _state(request: Request):
    return request.app.state.park


@router.get("/whitelist")
async def api_whitelist_list(request: Request):
    return ok(_state(request).crud.list_whitelist())


@router.post("/whitelist")
async def api_whitelist_add(request: Request, body: WhitelistBody):
    okc, msg = _state(request).crud.add_whitelist(
        body.plate_number, body.owner_name, body.note)
    if not okc:
        return fail(msg, CODE_BAD_REQUEST)
    return ok(_state(request).crud.list_whitelist(), msg)


@router.delete("/whitelist/{plate}")
async def api_whitelist_delete(request: Request, plate: str):
    okc, msg = _state(request).crud.delete_whitelist(plate)
    if not okc:
        return fail(msg, CODE_NOT_FOUND)
    return ok(_state(request).crud.list_whitelist(), msg)


@router.get("/records")
async def api_records(request: Request, limit: int = 50):
    return ok(_state(request).crud.list_records(limit))


@router.get("/alarms")
async def api_alarms(request: Request, limit: int = 50):
    return ok(_state(request).crud.list_alarms(limit))


@router.get("/history")
async def api_history(request: Request, limit: int = 30):
    return ok(_state(request).crud.list_history(limit))
