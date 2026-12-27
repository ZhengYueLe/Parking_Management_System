from fastapi import APIRouter, Depends, HTTPException
from fastapi.params import Query
from sqlalchemy.ext.asyncio import AsyncSession
from starlette import status

from crud import history
from config.db_conf import get_db
from models.users import User
from schemas.history import HistoryAddRequest, HistoryListResponse
from utils.auth import get_current_user
from utils.response import success_response

router = APIRouter(prefix="/api/history", tags=["history"])

@router.post("/add")
async def add_history(
    data: HistoryAddRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    result = await history.add_history(db, user.id, data.news_id)
    return success_response(message="添加成功", data=result)

@router.get("/list")
async def list_history(
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    total = await history.get_history_count(db, user.id)
    rows = await history.get_history_list(db, user.id, page, page_size)
    has_more = total > page * page_size
    history_list = [{
        **row.__dict__,
        "view_time": view_time,
        "history_id": history_id
    } for row, view_time, history_id in rows]

    data = HistoryListResponse(list=history_list, total=total, hasMore=has_more)
    return success_response(message="success", data=data)

@router.delete("/delete/{history_id}")
async def delete_history(
    history_id: int,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    result = await history.remove_news_history(db, user.id, history_id)
    if not result:
        raise HTTPException(status_code=status.status.HTTP_404_NOT_FOUND, detail="历史记录不存在")
    return success_response(message="删除成功")

@router.delete("/clear")
async def clear_history(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    await history.clear_history(db, user.id)
    return success_response(message="清空成功")











