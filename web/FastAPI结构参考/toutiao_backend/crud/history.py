from datetime import datetime

from sqlalchemy import select, func, delete
from sqlalchemy.ext.asyncio import AsyncSession

from models.history import History
from models.news import News
from models.users import User


async def add_history(db: AsyncSession, user_id: int, news_id: int):
    query = select(History).where(History.news_id == news_id, History.user_id == user_id)
    result = await db.execute(query)
    existing_history = result.scalar_one_or_none()
    if existing_history:
        existing_history.view_time = datetime.now()
        await db.commit()
        await db.refresh(existing_history)
        return existing_history
    else:
        history = History(news_id=news_id, user_id=user_id)
        db.add(history)
        await db.commit()
        await db.refresh(history)
        return history

async def get_history_list(db: AsyncSession, user_id: int, page: int, page_size: int):
    offset = (page - 1) * page_size
    # 只有select主体的信息，没有history信息，需要自己加
    query = (select(News, History.view_time, History.id.label("history_id"))
             .join(History, History.news_id == News.id)
             .where(History.user_id == user_id)
             .offset(offset)
             .limit(page_size)
             .order_by(History.view_time.desc())
             )
    result = await db.execute(query)
    rows = result.all()
    return rows

async def get_history_count(db: AsyncSession, user_id: int):
    stmt = select(func.count()).where(History.user_id == user_id)
    result = await db.execute(stmt)
    return result.scalar_one()

async def remove_news_history(db: AsyncSession, user_id: int, news_id: int):
    stmt = delete(History).where(History.news_id == news_id, History.user_id == user_id)
    result = await db.execute(stmt)
    await db.commit()
    return result.rowcount > 0

async def clear_history(db: AsyncSession, user_id: int):
    stmt = delete(History).where(History.user_id == user_id)
    result = await db.execute(stmt)
    await db.commit()
    return result.rowcount or 0
