# -*- coding: utf-8 -*-
"""业务记录：白名单、进出场账单、告警、环境时序。"""

import asyncio
import math
import re
import urllib.request

from fastapi import APIRouter, Request
from fastapi.responses import Response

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
    alarms = _state(request).crud.list_alarms(limit)
    for alarm in alarms:
        snapshot = str(alarm.get("snapshot") or "").strip()
        if snapshot:
            alarm["snapshot_url"] = "/api/snapshots/" + snapshot
    return ok(alarms)


_SNAPSHOT_NAME = re.compile(r"illegal_\d{8}_\d{6}\.jpg\Z")


def _fetch_snapshot(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=4) as resp:
        return resp.read()


@router.get("/snapshot-gallery")
async def api_snapshot_gallery(request: Request, page: int = 1, page_size: int = 6):
    """违规抓拍相册分页接口。"""
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 6), 64))
    total = _state(request).crud.count_snapshot_alarms()
    pages = max(1, math.ceil(total / float(page_size)))
    page = min(page, pages)
    items = _state(request).crud.list_snapshot_alarms(page_size, (page - 1) * page_size)
    for item in items:
        snapshot = str(item.get("snapshot") or "").strip()
        if snapshot:
            item["snapshot_url"] = "/api/snapshots/" + snapshot
    return ok({"items": items, "total": total, "page": page,
               "page_size": page_size, "pages": pages})


@router.get("/snapshots/{name}")
async def api_snapshot(request: Request, name: str):
    """优先读取 Web 本地抓拍缓存；本地没有时再尝试从 Jetson 拉取并缓存。"""
    if not _SNAPSHOT_NAME.match(name):
        return fail("抓拍文件名不合法", CODE_BAD_REQUEST)
    store = _state(request).snapshots
    data = await asyncio.to_thread(store.read_or_download, name)
    if not data:
        return fail("抓拍图片获取失败", CODE_NOT_FOUND)
    return Response(content=data, media_type="image/jpeg")


@router.get("/history")
async def api_history(request: Request, limit: int = 30):
    return ok(_state(request).crud.list_history(limit))
