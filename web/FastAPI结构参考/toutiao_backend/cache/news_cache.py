# 新闻相关的缓存方法：新闻分类的读取和写入
from typing import Dict, Any, Optional

from config.cache_conf import get_json_cache, set_cache

CATEGORIES_KEY = "news:categories"
NEWS_LIST_KEY = "news_list:"

# 获取新闻分类的方法
async def get_cached_categories():
    return await get_json_cache(CATEGORIES_KEY)

# 写入新闻分类的方法
# 分类、配置 7200；列表：600；详情：1800；验证码：120 -- 数据越稳定，缓存越持久
async def set_cache_categories(data: list[Dict[str, Any]], expire: int = 7200):
    return await set_cache(CATEGORIES_KEY, data, expire)

# 写入缓存-新闻列表 key = news_list:分类id:页码:每页数量 + 列表数据 + 过期时间
async def set_cache_news_list(category_id: Optional[int], page: int, page_size: int, data: list[Dict[str, Any]], expire: int = 1800):
    category_part = category_id if category_id is not None else "all"
    key = f"{NEWS_LIST_KEY}{category_part}:{page}:{page_size}"
    return await set_cache(key, data, expire)



# 读取缓存-新闻列表
async def get_cached_news_list(category_id: Optional[int], page: int, page_size: int):
    category_part = category_id if category_id is not None else "all"
    key = f"{NEWS_LIST_KEY}{category_part}:{page}:{page_size}"
    return await get_json_cache(key)










