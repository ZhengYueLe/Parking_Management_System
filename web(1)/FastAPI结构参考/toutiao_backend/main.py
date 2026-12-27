from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

from routers import news, users, favorite, history
from utils.exception_handler import register_exception_handler

app = FastAPI()

register_exception_handler(app)

# 上线要加授权列表
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],    # 允许的源，开发阶段允许所有源
    allow_credentials=True, # 允许携带cookie
    allow_methods=["*"],    # 允许的请求方法
    allow_headers=["*"],    # 允许的请求头
)

# 挂载路由
app.include_router(news.router)
app.include_router(users.router)
app.include_router(favorite.router)
app.include_router(history.router)

