from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from starlette import status

from config.db_conf import get_db
from crud.users import get_user_by_username, create_user, create_token, authenticate_user, update_user, change_password
from models.users import User
from schemas.users import UserRequest, UserAuthResponse, UserInfoResponse, UserUpdateResponse, UserChangePasswordRequest
from utils.auth import get_current_user
from utils.response import success_response

router = APIRouter(prefix="/api/user", tags=["users"])

@router.post("/register")
async def register(user_data: UserRequest, db: AsyncSession = Depends(get_db)): # 用户信息和 db
    existing_user = await get_user_by_username(db, user_data.username)
    if existing_user:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="用户已存在")
    user = await create_user(db, user_data)
    token = await create_token(db, user.id)
    response_data = UserAuthResponse(token=token, userInfo=UserInfoResponse.model_validate(user))
    return success_response(message="注册成功", data = response_data)

@router.post("/login")
async def login(user_data: UserRequest, db: AsyncSession = Depends(get_db)):
    user = await authenticate_user(db, user_data.username, user_data.password)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户或密码名错误")
    token = await create_token(db, user.id)
    response_data = UserAuthResponse(token=token, userInfo=UserInfoResponse.model_validate(user))
    return success_response(message="登录成功", data = response_data)


# 获取用户信息 先检查 token -> 封装 crud -> 功能整合成一个工具函数 -> 路由导入使用
# 使用依赖注入的方式
@router.get("/info")
async def get_user_info(user: User = Depends(get_current_user)):
    return success_response(message="获取用户信息成功", data = UserInfoResponse.model_validate(user))


# 修改用户信息：验证token -> 更新 -> 请求体参数 -> 定义pydantic类 -> 响应结果
@router.put("/update")
async def update_user_info(
    user_data: UserUpdateResponse,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    updated_user = await update_user(db, user.username, user_data)
    return success_response(message="更新用户信息成功", data = UserInfoResponse.model_validate(updated_user))


# 修改用户密码
@router.put("/password")
async def update_password(
        password_data: UserChangePasswordRequest,
        user = Depends(get_current_user),
        db: AsyncSession = Depends(get_db),
):
    res_change_pwd = await change_password(db, user, password_data.old_password, password_data.new_password)
    if not res_change_pwd:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="修改密码失败，请稍后再试")
    return success_response(message="修改密码成功")









